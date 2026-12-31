const bridge = window.api;
const $ = (id) => document.getElementById(id);

const state = {
  info: null,
  disks: [],
  disk: null,
  localImage: null,
  busy: false,
  lastWrite: { t: 0, bytes: 0 },
};

const PAGES = ['welcome', 'drive', 'settings', 'confirm', 'progress', 'done'];
const STEP_ORDER = ['drive', 'settings', 'confirm', 'progress'];

/* ── окно ─────────────────────────────────────────────────────────────── */
$('btn-min').addEventListener('click', () => bridge.minimize());
$('btn-close').addEventListener('click', () => bridge.close());
$('relaunch').addEventListener('click', () => bridge.relaunchElevated());
$('close-app').addEventListener('click', () => bridge.close());

/* ── навигация ────────────────────────────────────────────────────────── */
function showPage(name) {
  PAGES.forEach((p) => {
    const el = $('page-' + p);
    if (el) el.classList.toggle('active', p === name);
  });
  const idx = STEP_ORDER.indexOf(name);
  document.querySelectorAll('.step').forEach((el) => {
    const i = STEP_ORDER.indexOf(el.dataset.step);
    el.classList.toggle('active', i >= 0 && i === idx);
    el.classList.toggle('done', i >= 0 && idx >= 0 && i < idx);
  });
  document.querySelector('.content').scrollTop = 0;
}

function setStepForPage(name) {
  const idx = STEP_ORDER.indexOf(name);
  document.querySelectorAll('.step').forEach((el) => {
    const i = STEP_ORDER.indexOf(el.dataset.step);
    el.classList.toggle('active', i === idx);
    el.classList.toggle('done', i < idx && idx >= 0);
  });
}

/* ── форматирование ───────────────────────────────────────────────────── */
function fmtBytes(n) {
  n = Number(n) || 0;
  if (n < 1024) return n + ' Б';
  const units = ['КБ', 'МБ', 'ГБ', 'ТБ'];
  let i = -1;
  do { n /= 1024; i++; } while (n >= 1024 && i < units.length - 1);
  return (n >= 10 ? Math.round(n) : n.toFixed(1)) + ' ' + units[i];
}
function fmtSpeed(n) { return fmtBytes(n) + '/с'; }
function esc(s) { return String(s == null ? '' : s); }

/* ── старт ────────────────────────────────────────────────────────────── */
async function init() {
  try {
    state.info = await bridge.info();
  } catch (err) {
    state.info = { version: '1.2', elevated: false, imageUrl: '' };
  }
  const v = 'v' + state.info.version;
  $('tb-ver').textContent = v;
  $('welcome-ver').textContent = v;
  if (!state.info.elevated) $('elevate-banner').classList.remove('hidden');
  await loadDisks();
}

async function loadDisks() {
  const list = $('disk-list');
  const errBox = $('disk-error');
  errBox.classList.add('hidden');
  list.innerHTML = '<div class="loading">Получаю список дисков…</div>';
  try {
    state.disks = await bridge.disks();
    renderDisks();
  } catch (err) {
    state.disks = [];
    list.innerHTML = '<div class="empty">Диски не найдены</div>';
    errBox.textContent = err.message;
    errBox.classList.remove('hidden');
  }
}

function renderDisks() {
  const list = $('disk-list');
  list.innerHTML = '';
  if (!state.disks.length) {
    list.innerHTML = '<div class="empty">Подключите SD-карту, флешку или внешний диск</div>';
    return;
  }
  state.disks.forEach((d) => {
    const blocked = !!(d.system || d.isSystem || d.isBoot || d.isReadOnly || d.isOffline);
    const card = document.createElement('div');
    card.className = 'disk' + (blocked ? ' blocked' : '');
    if (state.disk && state.disk.number === d.number) card.classList.add('selected');

    const icon = document.createElement('div');
    icon.className = 'disk-ic';
    icon.textContent = /USB|SD|MMC/i.test(d.bus || '') ? '⏶' : '▤';

    const body = document.createElement('div');
    body.className = 'disk-body';
    const name = document.createElement('div');
    name.className = 'disk-name';
    name.textContent = d.name || ('Диск ' + d.number);
    if (blocked) {
      const pill = document.createElement('span');
      pill.className = 'pill sys';
      pill.textContent = d.system || d.isSystem || d.isBoot ? 'системный диск Windows' : 'недоступен';
      name.appendChild(pill);
    }
    const meta = document.createElement('div');
    meta.className = 'disk-meta';
    const parts = [
      'Диск ' + d.number,
      fmtBytes(d.size),
      d.bus || '',
      d.media || '',
      d.letters ? 'буквы: ' + d.letters : '',
    ].filter(Boolean);
    meta.textContent = parts.join(' · ');
    body.appendChild(name);
    body.appendChild(meta);

    const check = document.createElement('div');
    check.className = 'disk-check';
    check.textContent = '✓';

    card.appendChild(icon);
    card.appendChild(body);
    card.appendChild(check);

    if (!blocked) {
      card.addEventListener('click', () => {
        state.disk = d;
        renderDisks();
        $('to-settings').disabled = false;
      });
    }
    list.appendChild(card);
  });
}

$('refresh-disks').addEventListener('click', loadDisks);
$('start').addEventListener('click', () => { showPage('drive'); loadDisks(); });
$('to-settings').addEventListener('click', () => { if (state.disk) showPage('settings'); });
document.querySelectorAll('[data-back]').forEach((btn) => {
  btn.addEventListener('click', () => showPage(btn.dataset.back));
});

/* ── настройки ────────────────────────────────────────────────────────── */
$('toggle-pass').addEventListener('click', () => {
  const input = $('panel-password');
  const shown = input.type === 'text';
  input.type = shown ? 'password' : 'text';
  $('toggle-pass').textContent = shown ? 'Показать' : 'Скрыть';
});

function readSettings() {
  return {
    panel_password: $('panel-password').value,
    wifi_ssid: $('wifi-ssid').value.trim(),
    wifi_password: $('wifi-pass').value,
    bot_token: $('bot-token').value.trim(),
    bot_proxy: $('bot-proxy').value.trim(),
    bot_api_url: $('bot-api').value.trim(),
    watchdog_token: $('watchdog-token').value.trim(),
    watchdog_chat_id: $('watchdog-chat').value.trim(),
  };
}

function validateSettings() {
  const errBox = $('settings-error');
  const s = readSettings();
  const problems = [];
  if (s.panel_password.length < 10) problems.push('Пароль панели — не короче 10 символов.');
  if (s.wifi_ssid && s.wifi_password && (s.wifi_password.length < 8 || s.wifi_password.length > 63)) {
    problems.push('Пароль Wi-Fi должен быть 8–63 символа.');
  }
  if (!s.wifi_ssid && s.wifi_password) problems.push('Укажите имя Wi-Fi сети или очистите пароль.');
  if (s.bot_token && !/^\d{5,12}:[A-Za-z0-9_-]{20,}$/.test(s.bot_token)) {
    problems.push('Токен Telegram выглядит некорректно (формат 123456789:AA…).');
  }
  if (s.watchdog_token && !/^\d{5,12}:[A-Za-z0-9_-]{20,}$/.test(s.watchdog_token)) {
    problems.push('Токен сторожа выглядит некорректно (формат 123456789:AA…).');
  }
  if (s.watchdog_chat_id && !/^-?\d{5,20}$/.test(s.watchdog_chat_id)) {
    problems.push('chat_id сторожа должен быть числом.');
  }
  if (!!s.watchdog_token !== !!s.watchdog_chat_id) {
    problems.push('Для сторожа укажите и токен, и chat_id — или оставьте оба поля пустыми.');
  }
  if (problems.length) {
    errBox.textContent = problems.join('\n');
    errBox.classList.remove('hidden');
    return false;
  }
  errBox.classList.add('hidden');
  return true;
}

$('to-confirm').addEventListener('click', () => {
  if (!validateSettings()) return;
  const s = readSettings();
  $('sum-disk').textContent = state.disk ? (state.disk.name || 'Диск ' + state.disk.number) : '—';
  $('sum-disk-sub').textContent = state.disk
    ? `Диск ${state.disk.number} · ${fmtBytes(state.disk.size)} · ${state.disk.bus || ''}`
    : '';
  $('sum-version').textContent = 'v' + state.info.version;
  $('sum-wifi').textContent = s.wifi_ssid || 'не задано';
  $('sum-wifi-sub').textContent = s.wifi_ssid
    ? 'Pi подключится к этой сети при первом запуске'
    : 'при первом запуске поднимется точка доступа PlayerokOS';
  $('sum-bot').textContent = s.bot_token ? 'токен задан' : 'настроить позже';
  $('sum-watchdog').textContent = s.watchdog_token ? 'бот и chat_id заданы' : 'настроить позже';
  $('confirm-check').checked = false;
  $('install').disabled = true;
  $('confirm-error').classList.add('hidden');
  showPage('confirm');
  setStepForPage('confirm');
});

$('confirm-check').addEventListener('change', (e) => {
  $('install').disabled = !e.target.checked;
});

/* ── прогресс ─────────────────────────────────────────────────────────── */
function resetProgress() {
  $('bar-fill').style.width = '0%';
  $('percent').textContent = '0%';
  $('stage-label').textContent = 'Подготовка…';
  $('stage-detail').textContent = '';
  $('speed').textContent = '';
  $('bytes').textContent = '';
  $('install-log').textContent = '';
  $('progress-error').classList.add('hidden');
  $('back-from-error').classList.add('hidden');
  $('cancel').classList.remove('hidden');
  state.lastWrite = { t: 0, bytes: 0 };
}

function setStage(label, detail) {
  $('stage-label').textContent = label;
  $('stage-detail').textContent = detail || '';
}
function setPercent(v) {
  if (v == null || Number.isNaN(v)) {
    $('percent').textContent = '…';
    return;
  }
  const p = Math.max(0, Math.min(100, v));
  $('bar-fill').style.width = p + '%';
  $('percent').textContent = p.toFixed(p < 10 ? 1 : 0) + '%';
}
function appendLog(message) {
  const box = $('install-log');
  const line = document.createElement('div');
  line.textContent = message;
  box.appendChild(line);
  box.scrollTop = box.scrollHeight;
  while (box.childElementCount > 300) box.removeChild(box.firstElementChild);
}

bridge.onProgress((p) => {
  if (p.stage === 'download') {
    setStage('Скачивание образа', 'Получаю образ версии v' + state.info.version);
    setPercent(p.percent);
    $('speed').textContent = p.speed ? fmtSpeed(p.speed) : '';
    $('bytes').textContent = p.total ? `${fmtBytes(p.bytes)} из ${fmtBytes(p.total)}` : fmtBytes(p.bytes);
  } else if (p.stage === 'clean') {
    setStage('Очистка диска', 'Удаляю старую таблицу разделов…');
    setPercent(null);
  } else if (p.stage === 'write') {
    setStage('Запись образа', 'Не выключайте компьютер и не вынимайте носитель');
    setPercent(p.percent);
    const now = Date.now();
    if (state.lastWrite.t && now > state.lastWrite.t) {
      const speed = (p.bytes - state.lastWrite.bytes) / ((now - state.lastWrite.t) / 1000);
      if (speed > 0) $('speed').textContent = fmtSpeed(speed);
    }
    state.lastWrite = { t: now, bytes: p.bytes };
    $('bytes').textContent = p.total ? `${fmtBytes(p.bytes)} из ${fmtBytes(p.total)}` : fmtBytes(p.bytes);
  } else if (p.stage === 'rescan') {
    setStage('Обновление разделов', 'Windows перечитывает носитель…');
    setPercent(100);
    $('speed').textContent = '';
  } else if (p.stage === 'finalize') {
    setStage('Сохранение настроек', 'Записываю профиль первичной настройки…');
    setPercent(null);
  }
});

bridge.onLog((message) => appendLog(message));

function showProgressError(message) {
  setStage('Ошибка', '');
  $('progress-error').textContent = message;
  $('progress-error').classList.remove('hidden');
  $('cancel').classList.add('hidden');
  $('back-from-error').classList.remove('hidden');
}

function showDone(profileNote) {
  $('done-icon').textContent = '✓';
  $('done-icon').classList.remove('err');
  $('done-title').textContent = 'Готово';
  $('done-text').textContent = 'Образ записан. Вставьте носитель в Raspberry Pi 3/4/5 и включите питание. Для обычного ПК образ не подходит — там система ставится скриптом install.sh на уже установленный Linux.';
  $('done-note').textContent = profileNote || '';
  $('done-note').classList.toggle('hidden', !profileNote);
  showPage('done');
}

$('back-from-error').addEventListener('click', () => showPage('confirm'));
$('cancel').addEventListener('click', async () => {
  if (!state.busy) return;
  if (!window.confirm('Отменить? Диск может остаться частично записанным.')) return;
  try { await bridge.cancel(); } catch { /* ignore */ }
  showProgressError('Отменено пользователем.');
});

async function startInstall() {
  if (state.busy || !state.disk) return;
  state.busy = true;
  resetProgress();
  showPage('progress');
  setStepForPage('progress');
  const settings = readSettings();

  try {
    let image = null;
    if (!state.info.hasImage) {
      setStage('Выбор образа', 'В этом установщике нет встроенного образа — выберите файл вручную');
      image = state.localImage;
      if (!image) {
        image = await bridge.chooseImage();
        if (!image) throw new Error('Образ не выбран');
        state.localImage = image;
      }
    }

    setStage('Подготовка', 'Проверяю встроенный образ и носитель…');
    await bridge.flash({
      disk: state.disk.number,
      image,
      profile: settings,
      confirm: true,
    });

    showDone('Если Wi-Fi не подключится, подключитесь к точке доступа PlayerokOS (10.42.0.1) и завершите настройку в панели.');
  } catch (err) {
    showProgressError(err.message || String(err));
  } finally {
    state.busy = false;
  }
}

$('install').addEventListener('click', () => {
  if (!$('confirm-check').checked) return;
  startInstall();
});

init();
