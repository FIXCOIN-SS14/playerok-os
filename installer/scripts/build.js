const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const { spawnSync } = require('child_process');

const args = process.argv.slice(2);
const arg = (name, def) => {
  const i = args.indexOf('--' + name);
  return i >= 0 && args[i + 1] ? args[i + 1] : def;
};

const root = path.resolve(__dirname, '..');
const version = arg('version', '1.0.1');

function parseBuildInfo() {
  try {
    const text = fs.readFileSync(path.resolve(root, '..', 'output', 'BUILD-INFO.txt'), 'utf8');
    const size = Number((text.match(/Размер образа \(несжатый\):\s*(\d+)/i) || [])[1] || 0);
    return { size };
  } catch {
    return { size: 0 };
  }
}

function sha256File(file) {
  const hash = crypto.createHash('sha256');
  const fd = fs.openSync(file, 'r');
  const buf = Buffer.alloc(4 * 1024 * 1024);
  let n;
  while ((n = fs.readSync(fd, buf, 0, buf.length, null)) > 0) {
    hash.update(buf.subarray(0, n));
  }
  fs.closeSync(fd);
  return hash.digest('hex');
}

const info = parseBuildInfo();
const sourceImage = arg('image', path.resolve(
  root, '..', 'output', `playerok-os-pi3-arm64-v${version}.img.xz`,
));
if (!fs.existsSync(sourceImage)) {
  console.error(`Образ не найден: ${sourceImage}`);
  console.error('Соберите образ этой версии или укажите --image <путь>.');
  process.exit(1);
}

const assetsDir = path.join(root, 'assets');
fs.mkdirSync(assetsDir, { recursive: true });
const embedded = path.join(assetsDir, 'image.img.xz');
fs.copyFileSync(sourceImage, embedded);
const sha = sha256File(embedded);
const size = Number(arg('size', info.size || 0));
const embeddedBytes = fs.statSync(embedded).size;

const data = {
  version,
  embedded: true,
  image_url: `https://github.com/FIXCOIN-SS14/playerok-os/releases/download/v${version}/playerok-os-pi3-arm64-v${version}.img.xz`,
  sha256: sha,
  image_size: size,
  release_url: `https://github.com/FIXCOIN-SS14/playerok-os/releases/tag/v${version}`,
};
fs.writeFileSync(path.join(root, 'version.json'), JSON.stringify(data, null, 2) + '\n');
console.log(`Вшит образ: ${embedded} (${(embeddedBytes / 1024 / 1024 / 1024).toFixed(2)} ГБ)`);
console.log('SHA-256:', sha);

const helper = path.join(root, 'helper', 'dist', 'playerok-flash.exe');
if (!fs.existsSync(helper)) {
  console.log('Собираю помощник записи...');
  const build = spawnSync(
    'powershell',
    ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', path.join(root, 'scripts', 'build-helper.ps1')],
    { stdio: 'inherit', windowsHide: true, cwd: root },
  );
  if (build.status !== 0) process.exit(build.status || 1);
}

const parts = version.split('.');
const semver = parts.length === 2 ? version + '.0' : version;
console.log(`Собираю установщик v${version} (${semver})...`);
const build = spawnSync(
  'npx',
  ['electron-builder', '--win', 'portable', `-c.extraMetadata.version=${semver}`],
  { stdio: 'inherit', shell: true, cwd: root },
);
if (build.status !== 0) process.exit(build.status || 1);

const dist = path.join(root, 'dist');
for (const file of fs.readdirSync(dist)) {
  if (file.endsWith('.exe') && file.includes('v' + semver)) {
    const target = file.replace('v' + semver, 'v' + version);
    fs.renameSync(path.join(dist, file), path.join(dist, target));
    console.log('Готово:', path.join(dist, target));
  }
}
