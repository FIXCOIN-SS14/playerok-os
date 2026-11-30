const { app, BrowserWindow, ipcMain, dialog } = require('electron');
const path = require('path');
const fs = require('fs');
const os = require('os');
const crypto = require('crypto');
const { execFile, execFileSync, spawn } = require('child_process');
const { Readable } = require('stream');

let win = null;
let flashProc = null;
let downloadController = null;

const INFO = JSON.parse(fs.readFileSync(path.join(__dirname, 'version.json'), 'utf8'));

function createWindow() {
  win = new BrowserWindow({
    width: 1060,
    height: 740,
    minWidth: 900,
    minHeight: 640,
    frame: false,
    backgroundColor: '#070b10',
    show: false,
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: false,
    },
  });
  win.loadFile(path.join(__dirname, 'ui', 'index.html'));
  win.once('ready-to-show', () => win.show());
  win.on('closed', () => { win = null; });
}

if (process.env.PLAYEROK_SMOKE === '1') {
  app.whenReady().then(() => {
    createWindow();
    win.webContents.once('did-finish-load', () => {
      setTimeout(async () => {
        try {
          const text = await win.webContents.executeJavaScript(
            'document.getElementById("disk-list") ? document.getElementById("disk-list").innerText : "(no list)"',
          );
          console.log('SMOKE_UI=' + JSON.stringify(text));
        } catch (err) {
          console.error('SMOKE_UI_ERROR=' + err.message);
        }
        app.quit();
      }, 3000);
    });
  });
} else {
  app.whenReady().then(createWindow);
}
app.on('window-all-closed', () => app.quit());
app.on('activate', () => { if (!win) createWindow(); });

function send(channel, payload) {
  if (win && !win.isDestroyed()) win.webContents.send(channel, payload);
}

function isElevated() {
  try {
    execFileSync('net', ['session'], { stdio: 'ignore', windowsHide: true });
    return true;
  } catch {
    return false;
  }
}

function ps(script, timeout = 90000) {
  return new Promise((resolve, reject) => {
    const full = '$ErrorActionPreference="SilentlyContinue"; ' +
      '[Console]::OutputEncoding=[Text.Encoding]::UTF8; ' +
      '$OutputEncoding=[Console]::OutputEncoding; ' + script;
    execFile(
      'powershell.exe',
      ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-Command', full],
      { windowsHide: true, maxBuffer: 8 * 1024 * 1024, timeout },
      (err, stdout, stderr) => {
        const text = (stdout || '').trim().replace(/^﻿/, '');
        if (err && !text) reject(new Error((stderr || stdout || err.message).trim()));
        else resolve(text);
      },
    );
  });
}

async function listDisks() {
  const script = `
    $sys = (Get-Partition -DriveLetter ($env:SystemDrive.TrimEnd(':')) -ErrorAction SilentlyContinue).DiskNumber
    Get-Disk | ForEach-Object {
      $d = $_
      $letters = (Get-Partition -DiskNumber $d.Number -ErrorAction SilentlyContinue |
        Where-Object DriveLetter | ForEach-Object { [string]$_.DriveLetter }) -join ','
      [pscustomobject]@{
        number=$d.Number; name=$d.FriendlyName; size=$d.Size; bus=[string]$d.BusType;
        media=[string]$d.MediaType; isSystem=[bool]$d.IsSystem; isBoot=[bool]$d.IsBoot;
        isReadOnly=[bool]$d.IsReadOnly; isOffline=[bool]$d.IsOffline;
        system=($d.Number -eq $sys); letters=$letters
      }
    } | ConvertTo-Json -Compress
  `;
  const out = await ps(script).catch(async () => {
    await new Promise((r) => setTimeout(r, 900));
    return ps(script);
  });
  if (!out) return [];
  const data = JSON.parse(out);
  const list = Array.isArray(data) ? data : [data];
  return list.sort((a, b) => Number(a.system) - Number(b.system) || a.number - b.number);
}

function helperPath() {
  return app.isPackaged
    ? path.join(process.resourcesPath, 'helper', 'playerok-flash.exe')
    : path.join(__dirname, 'helper', 'dist', 'playerok-flash.exe');
}

function embeddedImagePath() {
  return app.isPackaged
    ? path.join(process.resourcesPath, 'image.img.xz')
    : path.join(__dirname, 'assets', 'image.img.xz');
}

function hasEmbeddedImage() {
  try {
    return fs.statSync(embeddedImagePath()).size > 0;
  } catch {
    return false;
  }
}

ipcMain.handle('app:info', () => ({
  version: INFO.version,
  imageUrl: INFO.image_url || '',
  sha256: INFO.sha256 || '',
  imageSize: INFO.image_size || 0,
  releaseUrl: INFO.release_url || '',
  embedded: INFO.embedded !== false,
  hasImage: hasEmbeddedImage(),
  elevated: isElevated(),
  packaged: app.isPackaged,
}));

ipcMain.handle('app:relaunch', () => {
  const exe = process.execPath;
  const args = process.argv.slice(1);
  const quoted = args.map((a) => `'${String(a).replace(/'/g, "''")}'`).join(',');
  spawn('powershell.exe', ['-NoProfile', '-Command',
    `Start-Process -FilePath '${exe.replace(/'/g, "''")}' -ArgumentList ${quoted} -Verb RunAs`],
  { detached: true, stdio: 'ignore', windowsHide: true }).unref();
  app.quit();
});

ipcMain.on('window:minimize', () => { if (win) win.minimize(); });
ipcMain.on('window:close', () => {
  if (flashProc) {
    send('log', 'Нельзя закрыть установщик во время записи на диск.');
    return;
  }
  if (win) win.close();
});

ipcMain.handle('disks:list', async () => {
  try {
    return await listDisks();
  } catch (err) {
    throw new Error('Не удалось получить список дисков: ' + err.message);
  }
});

ipcMain.handle('image:choose', async () => {
  const res = await dialog.showOpenDialog(win, {
    title: 'Выберите образ Playerok OS',
    properties: ['openFile'],
    filters: [{ name: 'Образ', extensions: ['xz', 'img'] }],
  });
  if (res.canceled || !res.filePaths.length) return null;
  return res.filePaths[0];
});

async function downloadImage(url, expectedSha, totalHint) {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'playerok-os-'));
  const dest = path.join(tmpDir, 'playerok-os.img.xz');
  downloadController = new AbortController();
  let res;
  try {
    res = await fetch(url, { redirect: 'follow', signal: downloadController.signal });
  } catch (err) {
    throw new Error('Не удалось скачать образ: ' + err.message);
  }
  if (!res.ok) throw new Error(`Сервер вернул HTTP ${res.status}`);
  const headerTotal = Number(res.headers.get('content-length')) || 0;
  const total = headerTotal || Number(totalHint) || 0;
  const file = fs.createWriteStream(dest);
  const hash = crypto.createHash('sha256');
  let done = 0;
  let lastAt = Date.now();
  let lastBytes = 0;
  const body = Readable.fromWeb(res.body);
  for await (const chunk of body) {
    if (!file.write(chunk)) {
      await new Promise((resolve) => file.once('drain', resolve));
    }
    hash.update(chunk);
    done += chunk.length;
    const now = Date.now();
    if (now - lastAt > 400) {
      const speed = (done - lastBytes) / ((now - lastAt) / 1000);
      lastAt = now;
      lastBytes = done;
      send('progress', {
        stage: 'download',
        bytes: done,
        total,
        percent: total ? (done / total) * 100 : null,
        speed,
      });
    }
  }
  await new Promise((resolve, reject) => file.end((err) => (err ? reject(err) : resolve())));
  if (expectedSha) {
    const actual = hash.digest('hex');
    if (actual.toLowerCase() !== expectedSha.toLowerCase()) {
      throw new Error('SHA-256 скачанного образа не совпадает');
    }
  }
  send('progress', { stage: 'download', bytes: done, total, percent: 100, speed: 0 });
  return dest;
}

ipcMain.handle('image:download', async (_e, url) => {
  if (!url) throw new Error('Не указан адрес образа');
  try {
    return await downloadImage(url, INFO.sha256, INFO.image_size);
  } catch (err) {
    if (err.name === 'AbortError') throw new Error('Загрузка отменена');
    throw err;
  } finally {
    downloadController = null;
  }
});

ipcMain.handle('flash:start', async (_e, opts) => {
  if (!opts || opts.confirm !== true) throw new Error('Нужно подтверждение записи');
  const diskNumber = Number(opts.disk);
  if (!Number.isInteger(diskNumber) || diskNumber < 0) throw new Error('Некорректный номер диска');

  const embedded = embeddedImagePath();
  const useEmbedded = app.isPackaged ? hasEmbeddedImage() : (!opts.image && hasEmbeddedImage());
  const image = app.isPackaged ? embedded : (opts.image || embedded);
  if (!image || !fs.existsSync(image)) {
    throw new Error('Образ не найден: соберите установщик со вшитым образом или укажите файл');
  }

  const disks = await listDisks();
  const target = disks.find((d) => Number(d.number) === diskNumber);
  if (!target) throw new Error('Выбранный диск не найден');
  if (target.system || target.isSystem || target.isBoot) {
    throw new Error('Системный диск Windows — запись запрещена');
  }
  const sysDisk = disks.find((d) => d.system || d.isSystem || d.isBoot);

  const helper = helperPath();
  if (!fs.existsSync(helper)) throw new Error('Помощник записи не найден');

  let profilePath = '';
  if (opts.profile) {
    profilePath = path.join(os.tmpdir(), `playerok-profile-${Date.now()}.json`);
    fs.writeFileSync(profilePath, JSON.stringify(opts.profile, null, 2), { mode: 0o600 });
  }

  const args = ['--disk', String(diskNumber), '--image', image];
  if (sysDisk) args.push('--system-disk', String(sysDisk.number));
  if (useEmbedded && INFO.sha256) args.push('--sha256', String(INFO.sha256));
  if (useEmbedded && INFO.image_size) args.push('--total', String(INFO.image_size));
  if (profilePath) args.push('--profile', profilePath);
  if (opts.dryRun) args.push('--dry-run');

  return new Promise((resolve, reject) => {
    let lastError = '';
    let buffer = '';
    flashProc = spawn(helper, args, { windowsHide: true });
    flashProc.stdout.setEncoding('utf8');
    flashProc.stdout.on('data', (chunk) => {
      buffer += chunk;
      let idx;
      while ((idx = buffer.indexOf('\n')) >= 0) {
        const line = buffer.slice(0, idx).trim();
        buffer = buffer.slice(idx + 1);
        if (!line) continue;
        try {
          const ev = JSON.parse(line);
          if (ev.type === 'progress') send('progress', ev);
          else if (ev.type === 'log') send('log', ev.message);
          else if (ev.type === 'error') lastError = ev.message;
        } catch {
          send('log', line);
        }
      }
    });
    let stderr = '';
    flashProc.stderr.setEncoding('utf8');
    flashProc.stderr.on('data', (chunk) => { stderr += chunk; });
    flashProc.on('error', (err) => {
      flashProc = null;
      if (profilePath) { try { fs.unlinkSync(profilePath); } catch { /* ignore */ } }
      reject(new Error('Не удалось запустить помощник записи: ' + err.message));
    });
    flashProc.on('close', (code) => {
      flashProc = null;
      if (profilePath) { try { fs.unlinkSync(profilePath); } catch { /* ignore */ } }
      if (code === 0) resolve({ ok: true });
      else reject(new Error(lastError || stderr.trim() || `Ошибка записи (код ${code})`));
    });
  });
});

ipcMain.handle('flash:cancel', () => {
  if (downloadController) downloadController.abort();
  if (flashProc) {
    try { flashProc.kill(); } catch { /* ignore */ }
  }
  return { ok: true };
});
