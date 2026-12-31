#!/bin/bash
# ============================================================
#  Playerok OS — сборка образов
#
#    TARGET=pi  — Raspberry Pi 3 / 4 / 5 / Zero 2 W / CM (arm64)
#    TARGET=pc  — обычный ПК, мини-ПК, сервер, ВМ (amd64, Debian 13)
#
#  Запускать в WSL (Ubuntu) от root:
#     wsl -u root -e bash /path/to/build.sh
#     TARGET=pc wsl -u root -e bash /path/to/build.sh
# ============================================================
set -Eeuo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT="$(dirname "$HERE")"
BUILD_ROOT="${BUILD_ROOT:-/root/playerok-os-build}"
CACHE="$BUILD_ROOT/cache"
WORK="$BUILD_ROOT/work"
OUT="${OUT:-$BUILD_ROOT/output}"
DEST="${DEST:-$PROJECT/output}"

TARGET="${TARGET:-pi}"

# ── платформенные параметры ─────────────────────────────────
case "$TARGET" in
    pi)
        TARGET_ARCH=arm64
        PLATFORM_LABEL="Raspberry Pi 3 / 4 / 5 / Zero 2 W"
        BOOT_MNT=/boot/firmware
        BASE_FORMAT=xz
        IMG_URL="${IMG_URL:-https://downloads.raspberrypi.com/raspios_lite_arm64/images/raspios_lite_arm64-2026-10-06/2026-10-06-raspios-trixie-arm64-lite.img.xz}"
        GROW="${GROW:-3G}"
        CLOUDFLARED_ASSET=cloudflared-linux-arm64
        UV_ASSET=uv-aarch64-unknown-linux-gnu.tar.gz
        BOT_PYTHON_CHECK="aiogram, requests, lxml, curl_cffi"
        EXTRA_PACKAGES="build-essential libxml2-dev libxslt1-dev libssl-dev libffi-dev zlib1g-dev wireless-regdb iw rfkill dnsmasq-base fake-hwclock"
        ;;
    pc)
        TARGET_ARCH=amd64
        PLATFORM_LABEL="ПК / мини-ПК / сервер (amd64)"
        BOOT_MNT=/boot/efi
        BASE_FORMAT=qcow2
        IMG_URL="${IMG_URL:-https://cloud.debian.org/images/cloud/trixie/latest/debian-13-genericcloud-amd64.qcow2}"
        GROW="${GROW:-2G}"
        CLOUDFLARED_ASSET=cloudflared-linux-amd64
        UV_ASSET=uv-x86_64-unknown-linux-gnu.tar.gz
        BOT_PYTHON_CHECK="aiogram, requests, lxml, curl_cffi"
        EXTRA_PACKAGES="network-manager cloud-guest-utils wireless-regdb iw rfkill dnsmasq-base"
        ;;
    *)
        echo "Неизвестный TARGET=$TARGET (нужно pi или pc)" >&2
        exit 2
        ;;
esac

case "$(uname -m)" in
    aarch64|arm64) HOST_ARCH=arm64 ;;
    x86_64|amd64)  HOST_ARCH=amd64 ;;
    *)             HOST_ARCH=other ;;
esac
case "$TARGET_ARCH" in
    arm64)
        case "$HOST_ARCH" in
            arm64) USE_QEMU=0 ;;
            amd64) USE_QEMU=1 ;;
            *) echo "Для arm64-образа нужен хост arm64 или amd64 (WSL2)" >&2; exit 2 ;;
        esac
        ;;
    amd64)
        [ "$HOST_ARCH" = amd64 ] || { echo "Для ПК-образа нужен хост x86_64" >&2; exit 2; }
        USE_QEMU=0
        ;;
esac

HOSTNAME_OS="${HOSTNAME_OS:-playerok-os}"
TZ_NAME="${TZ_NAME:-Europe/Moscow}"
WIFI_COUNTRY="${WIFI_COUNTRY:-RU}"
BOT_SRC="${BOT_SRC:-$PROJECT/src/playerok-universal}"
BOT_BACKUP="${BOT_BACKUP:-}"          # пусто = публичная сборка без личных данных
OS_VERSION="${OS_VERSION:-$(cat "$PROJECT/VERSION" 2>/dev/null | tr -d '[:space:]')}"
OS_VERSION="${OS_VERSION:-1.1.0}"
COMPRESS="${COMPRESS:-1}"
# Доп. аргументы curl (например, --resolve для CDN при сломанном DNS в WSL).
CURL_EXTRA_ARGS="${CURL_EXTRA_ARGS:-}"

MNT="$WORK/mnt"
IMG="$WORK/playerok-os-${TARGET}.img"
LOOP=""
ROOT_PART=""
BOOT_PART=""

G=$'\033[0;32m'; R=$'\033[0;31m'; Y=$'\033[0;33m'; C=$'\033[0;36m'; B=$'\033[1m'; M=$'\033[0;90m'; N=$'\033[0m'
log()  { echo -e "${C}${B}▸${N} $*"; }
ok()   { echo -e "  ${G}✔${N} $*"; }
warn() { echo -e "  ${Y}⚠${N} $*"; }
die()  { echo -e "\n  ${R}${B}✘ $*${N}\n"; exit 1; }

# Секреты не должны попадать ни в исходники сборки, ни в образ.
scan_secrets() {
    local hits=0 f
    while IFS= read -r f; do
        if grep -IqE '[0-9]{8,12}:[A-Za-z0-9_-]{30,}' "$f"; then
            echo -e "  ${R}✘${N} похоже на токен Telegram: $f"
            hits=1
        fi
        if grep -IqiE 'playerok[_-]?(session|token|cookie)[[:space:]]*[=:]' "$f"; then
            echo -e "  ${R}✘${N} похоже на cookies/токен Playerok: $f"
            hits=1
        fi
    done < <(find "$@" -type f -size -4M \
             ! -path '*/__pycache__/*' ! -path '*/venv/*' ! -path '*/.git/*' 2>/dev/null)
    [ "$hits" -eq 0 ] || die "Найдены личные секреты — сборка остановлена"
}

download() { # url dest
    local url="$1" dest="$2" i
    for i in 1 2 3; do
        if curl $CURL_EXTRA_ARGS -fL --retry 5 --retry-all-errors --progress-bar -o "$dest.part" "$url"; then
            mv -f "$dest.part" "$dest"
            return 0
        fi
        rm -f "$dest.part"
        sleep 5
    done
    return 1
}

[ "$EUID" -eq 0 ] || die "Запустите от root: sudo bash $0"
[ -f "$BOT_SRC/bot.py" ] || die "Не найден исходник бота в $BOT_SRC"
[ -f "$HERE/hub/app.py" ] || die "Не найден hub/app.py"

mkdir -p "$CACHE" "$WORK" "$OUT"

log "Проверяю исходники на личные секреты"
scan_secrets "$HERE/hub" "$HERE/overlay" "$HERE/plugins" "$BOT_SRC"
ok "Секретов в исходниках нет"

cleanup() {
    set +e
    if [ -f "$WORK/hosts.orig" ] && mountpoint -q "$MNT" 2>/dev/null; then
        cp -f "$WORK/hosts.orig" "$MNT/etc/hosts" 2>/dev/null
    fi
    umount "$MNT/boot/firmware" 2>/dev/null
    umount -R "$MNT/dev" 2>/dev/null
    umount "$MNT/proc" 2>/dev/null
    umount -R "$MNT/sys" 2>/dev/null
    umount -R "$MNT" 2>/dev/null
    [ -n "$LOOP" ] && losetup -d "$LOOP" 2>/dev/null
}
trap cleanup EXIT

# ── 1. инструменты хоста ─────────────────────────────────────
log "Проверяю инструменты сборки"
export DEBIAN_FRONTEND=noninteractive
HOST_TOOLS="curl xz parted growpart mkfs.fat mkfs.ext4 e2fsck rsync file openssl blkid blockdev"
HOST_PACKAGES="curl ca-certificates xz-utils parted cloud-guest-utils dosfstools e2fsprogs rsync file openssl util-linux"
if [ "$BASE_FORMAT" = qcow2 ]; then
    HOST_TOOLS="$HOST_TOOLS qemu-img"
    HOST_PACKAGES="$HOST_PACKAGES qemu-utils"
fi
MISSING_TOOLS=""
for tool in $HOST_TOOLS; do
    command -v "$tool" >/dev/null 2>&1 || MISSING_TOOLS="$MISSING_TOOLS $tool"
done
if [ -z "$MISSING_TOOLS" ]; then
    ok "Все инструменты уже установлены"
else
    log "Устанавливаю:$MISSING_TOOLS"
    apt-get update -qq
    apt-get install -y -qq --no-install-recommends $HOST_PACKAGES >/dev/null
fi
ok "Инструменты готовы"

# ── 2. qemu-user + binfmt (нужен, если хост ≠ образ) ─────────
QEMU=/usr/bin/qemu-aarch64-static
if [ "$USE_QEMU" = 1 ]; then
log "Настраиваю qemu-user для arm64"
if [ ! -x "$QEMU" ]; then
    download https://github.com/multiarch/qemu-user-static/releases/latest/download/qemu-aarch64-static \
        "$WORK/qemu-static.tmp" \
        || die "Не удалось скачать qemu-aarch64-static"
    install -m 0755 "$WORK/qemu-static.tmp" "$QEMU"
    rm -f "$WORK/qemu-static.tmp"
fi

if [ ! -e /proc/sys/fs/binfmt_misc/register ]; then
    mountpoint -q /proc/sys/fs/binfmt_misc || mount -t binfmt_misc binfmt_misc /proc/sys/fs/binfmt_misc
fi
if [ -e /proc/sys/fs/binfmt_misc/qemu-aarch64 ]; then
    echo -1 > /proc/sys/fs/binfmt_misc/qemu-aarch64 2>/dev/null || true
fi
# В WSL магия binfmt обрезается по NUL-байту, поэтому стандартная 20-байтная
# маска ELF не работает (все 64-битные ELF начинают матчиться → рекурсия → ELOOP).
# Используем смещение 18 (e_machine): один байт 0xb7 = AArch64.
if ! python3 - <<'PYEOF'
line = b":qemu-aarch64:M:18:\xb7:\xff:/usr/bin/qemu-aarch64-static:F"
with open("/proc/sys/fs/binfmt_misc/register", "wb") as f:
    f.write(line)
PYEOF
then
    die "Не удалось включить binfmt_misc для aarch64 (нужен WSL2)"
fi
[ -e /proc/sys/fs/binfmt_misc/qemu-aarch64 ] || die "binfmt для aarch64 не активировался"
ok "binfmt зарегистрирован (aarch64, fix-binary)"
else
    ok "Хост $HOST_ARCH совпадает с образом — qemu не нужен"
fi

# ── 3. базовый образ ────────────────────────────────────────
log "Скачиваю базовый образ: $PLATFORM_LABEL"
if [ "$BASE_FORMAT" = xz ]; then
    BASE_FILE="${BASE_IMG:-$CACHE/base.img.xz}"
else
    BASE_FILE="${BASE_IMG:-$CACHE/base.qcow2}"
fi
if [ ! -f "$BASE_FILE" ]; then
    download "$IMG_URL" "$BASE_FILE" || die "Ошибка скачивания образа"
fi
if [ -n "${EXPECTED_SHA:-}" ]; then
    ACTUAL=$(sha256sum "$BASE_FILE" | awk '{print $1}')
    [ "$EXPECTED_SHA" = "$ACTUAL" ] || die "sha256 базового образа не совпал"
    ok "Базовый образ проверен по EXPECTED_SHA"
elif [ "$BASE_FORMAT" = xz ]; then
    EXPECTED=$(curl $CURL_EXTRA_ARGS -fsSL "$IMG_URL.sha256" | awk '{print $1}')
    ACTUAL=$(sha256sum "$BASE_FILE" | awk '{print $1}')
    [ -n "$EXPECTED" ] || die "Не удалось получить sha256 базового образа"
    [ "$EXPECTED" = "$ACTUAL" ] || die "sha256 базового образа не совпал"
    ok "Базовый образ проверен ($(du -h "$BASE_FILE" | cut -f1))"
else
    ok "Базовый образ скачан ($(du -h "$BASE_FILE" | cut -f1))"
fi

log "Распаковываю"
if [ "${REUSE_IMG:-0}" = "1" ] && [ -f "$IMG" ]; then
    ok "Использую уже распакованный образ (REUSE_IMG=1)"
else
    rm -f "$IMG"
    if [ "$BASE_FORMAT" = xz ]; then
        xz -dc "$BASE_FILE" > "$IMG"
    else
        qemu-img convert -f qcow2 -O raw "$BASE_FILE" "$IMG" \
            || die "qemu-img convert не сработал"
    fi
fi

# ── 4. расширяем корневой раздел ────────────────────────────
if [ "${REUSE_IMG:-0}" = "1" ] && [ -f "$IMG" ]; then
    ok "Раздел уже расширен (REUSE_IMG=1)"
else
    log "Расширяю образ на $GROW"
    truncate -s "+$GROW" "$IMG"
fi
LOOP=$(losetup -f --show -P "$IMG") || die "losetup не сработал"
partx -u "$LOOP" 2>/dev/null || true
sleep 1
# Раскладка различается: Pi — p1 (boot, FAT) + p2 (root, ext4);
# Debian cloud — p1 (BIOS boot) + p2 (EFI, FAT) + p3 (root, ext4).
# Поэтому разделы ищем по типу ФС, а не по номерам.
detect_parts() {
    local p fs n size best=0
    for p in "$LOOP"p*; do
        [ -b "$p" ] || continue
        n="${p##*p}"
        fs="$(blkid -o value -s TYPE "$p" 2>/dev/null || true)"
        case "$fs" in
            vfat|fat|msdos)
                [ -n "$BOOT_PART" ] || BOOT_PART="$n" ;;
            ext4|xfs|btrfs)
                size=$(blockdev --getsize64 "$p")
                if [ "$size" -gt "$best" ]; then best="$size"; ROOT_PART="$n"; fi ;;
        esac
    done
    [ -n "$ROOT_PART" ] || die "Не найден корневой раздел в $LOOP"
    [ -n "$BOOT_PART" ] || die "Не найден загрузочный раздел в $LOOP"
}
detect_parts
ok "Разделы: root=p$ROOT_PART, boot=p$BOOT_PART"
if [ "${REUSE_IMG:-0}" != "1" ]; then
    # growpart сам переносит резервную таблицу GPT на новый конец диска
    # (parted на Debian-образе этого не делает и падает).
    if command -v growpart >/dev/null 2>&1; then
        growpart "$LOOP" "$ROOT_PART" || die "growpart не сработал"
    else
        parted -s "$LOOP" resizepart "$ROOT_PART" 100% || die "parted resizepart не сработал"
    fi
    partx -u "$LOOP" 2>/dev/null || true
    sleep 1
    e2fsck -f -y "${LOOP}p$ROOT_PART" >/dev/null 2>&1 || true
    resize2fs "${LOOP}p$ROOT_PART" || die "resize2fs не сработал"
fi

# ── 5. монтирование ─────────────────────────────────────────
mkdir -p "$MNT"
mount "${LOOP}p$ROOT_PART" "$MNT" || die "Не удалось смонтировать корень"
mkdir -p "$MNT$BOOT_MNT"
mount "${LOOP}p$BOOT_PART" "$MNT$BOOT_MNT" || die "Не удалось смонтировать boot"
ok "Образ смонтирован"

if [ "$USE_QEMU" = 1 ]; then
    cp -a "$QEMU" "$MNT/usr/bin/qemu-aarch64-static"
fi
# Временные записи для сборки: в WSL DNS может не резолвить CDN-хосты.
# В готовый образ они не попадают (восстанавливаем hosts в cleanup).
cp -a "$MNT/etc/hosts" "$WORK/hosts.orig" 2>/dev/null || true
if [ "$TARGET" = pi ]; then
cat >> "$MNT/etc/hosts" <<'EOF'

# playerok-build-cache
93.93.135.117 downloads.raspberrypi.com
199.232.42.132 deb.debian.org
151.101.2.132 security.debian.org
46.235.231.145 archive.raspberrypi.com
EOF
fi
if [ -n "${BUILD_HOSTS_FILE:-}" ] && [ -f "$BUILD_HOSTS_FILE" ]; then
    cat "$BUILD_HOSTS_FILE" >> "$MNT/etc/hosts"
fi
mount --rbind /dev "$MNT/dev"
mount --bind /dev/pts "$MNT/dev/pts" 2>/dev/null || true
mount -t proc proc "$MNT/proc"
mount --rbind /sys "$MNT/sys"

RESOLV_TARGET=$(readlink "$MNT/etc/resolv.conf" 2>/dev/null || true)
rm -f "$MNT/etc/resolv.conf"
cp /etc/resolv.conf "$MNT/etc/resolv.conf"

cat > "$MNT/usr/sbin/policy-rc.d" <<'EOF'
#!/bin/sh
exit 101
EOF
chmod +x "$MNT/usr/sbin/policy-rc.d"

chroot_exec() {
    chroot "$MNT" /usr/bin/env -i \
        PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
        HOME=/root LANG=C.UTF-8 LC_ALL=C.UTF-8 TERM=dumb \
        DEBIAN_FRONTEND=noninteractive APT_LISTCHANGES_FRONTEND=none \
        "$@"
}

if ! chroot_exec /bin/true; then
    die "Бинарники образа не запускаются в chroot (qemu/binfmt). Проверьте WSL2."
fi
ok "chroot работает: окружение образа готово"

# ── 6. пакеты ───────────────────────────────────────────────
if [ "${SKIP_PACKAGES:-0}" = "1" ] && [ -x "$MNT/usr/local/bin/uv" ]; then
    ok "Системные пакеты уже установлены (SKIP_PACKAGES=1)"
else
log "Устанавливаю системные пакеты (несколько минут)"
chroot_exec dpkg --configure -a || die "dpkg --configure -a завершился ошибкой"
chroot_exec apt-get update -qq
chroot_exec apt-get -y -qq \
    -o Dpkg::Options::=--force-confdef \
    -o Dpkg::Options::=--force-confold \
    install --no-install-recommends \
    python3 ca-certificates curl unzip wget jq git nano htop sudo openssh-server \
    python3-cryptography avahi-daemon libnss-mdns systemd-timesyncd \
    $EXTRA_PACKAGES \
    || die "apt-get install завершился ошибкой"
chroot_exec systemctl disable dnsmasq >/dev/null 2>&1 || true
ok "Пакеты установлены"
fi

# ── 7.5 cloudflared (внешний адрес панели) ─────────────────
log "Ставлю cloudflared ($TARGET_ARCH)"
CLOUDFLARED_URL="${CLOUDFLARED_URL:-https://github.com/cloudflare/cloudflared/releases/latest/download/$CLOUDFLARED_ASSET}"
download "$CLOUDFLARED_URL" "$WORK/cloudflared" \
    || die "Не удалось скачать cloudflared"
FILE_DESC=$(file -b "$WORK/cloudflared" 2>/dev/null || true)
case "$TARGET_ARCH:$FILE_DESC" in
    arm64:*aarch64*|arm64:*ARM\ aarch64*|amd64:*x86-64*|amd64:*x86_64*) : ;;
    *) die "cloudflared: неожиданный формат ($FILE_DESC)" ;;
esac
install -m 0755 "$WORK/cloudflared" "$MNT/usr/local/bin/cloudflared"
ok "cloudflared установлен"

# ── 7. пароль ───────────────────────────────────────────────
# Для публичной сборки пароль не задаётся здесь: при первом запуске
# playerok-firstrun сгенерирует его или возьмёт из профиля установщика.
PASSWORD="${PLAYEROK_PASSWORD:-}"
if [ -n "$PASSWORD" ]; then
    [ ${#PASSWORD} -ge 10 ] || die "Пароль должен быть не короче 10 символов"
fi
SECRET=$(head -c 48 /dev/urandom | sha256sum | cut -d' ' -f1)

# ── 8. бот ──────────────────────────────────────────────────
log "Копирую Playerok Universal"
mkdir -p "$MNT/root/playerokuniversal"
rsync -a --exclude .git --exclude venv --exclude bot_settings \
      --exclude __pycache__ --exclude logs --exclude .temp_update \
      "$BOT_SRC/" "$MNT/root/playerokuniversal/"
rm -rf "$MNT/root/playerokuniversal/bot_settings"

if [ -n "${BOT_BACKUP:-}" ]; then
    die "BOT_BACKUP запрещён: ни одна сборка не должна содержать аккаунт Playerok и личных ботов"
fi
ok "Публичная сборка: личные настройки бота не вшиваются (бот потребует токен)"

log "Ставлю uv ($TARGET_ARCH)"
if [ -n "${UV_TARBALL:-}" ] && [ -f "$UV_TARBALL" ]; then
    cp -f "$UV_TARBALL" "$WORK/uv.tar.gz"
    ok "uv взят из $UV_TARBALL"
else
    download "https://github.com/astral-sh/uv/releases/latest/download/$UV_ASSET" \
        "$WORK/uv.tar.gz" \
        || die "Не удалось скачать uv"
fi
rm -rf "$WORK/uv-extract"; mkdir -p "$WORK/uv-extract"
tar -xzf "$WORK/uv.tar.gz" -C "$WORK/uv-extract"
UVBIN=$(find "$WORK/uv-extract" -maxdepth 2 -type f -name uv | head -1)
[ -n "$UVBIN" ] || die "uv не найден в архиве"
install -m 0755 "$UVBIN" "$MNT/usr/local/bin/uv"
UVX=$(find "$WORK/uv-extract" -maxdepth 2 -type f -name uvx | head -1)
[ -n "$UVX" ] && install -m 0755 "$UVX" "$MNT/usr/local/bin/uvx" || true

UVENV="UV_PYTHON_INSTALL_DIR=/opt/python UV_CACHE_DIR=/root/.cache/uv"
log "Ставлю Python 3.12 в образ (это долго)"
chroot_exec env $UVENV uv python install 3.12 || die "uv python install не сработал"
if [ "${BOT_VENV_RESET:-0}" = "1" ]; then
    chroot_exec rm -rf /root/playerokuniversal/venv /root/.cache/uv
fi
if chroot_exec test -x /root/playerokuniversal/venv/bin/python; then
    ok "venv бота уже создан"
else
    chroot_exec env $UVENV uv venv --python 3.12 /root/playerokuniversal/venv \
        || die "Не удалось создать venv бота"
fi
log "Устанавливаю зависимости бота"
chroot_exec env $UVENV uv pip install \
    --python /root/playerokuniversal/venv/bin/python \
    -r /root/playerokuniversal/requirements.txt \
    || die "Зависимости бота не установились"
chroot_exec /root/playerokuniversal/venv/bin/python -c \
    "import aiogram, requests, lxml, curl_cffi; print('bot deps ok')" \
    || die "Проверка зависимостей бота не прошла"
ok "Окружение бота готово"

# ── 9. веб-панель ───────────────────────────────────────────
log "Ставлю веб-панель"
mkdir -p "$MNT/opt/playerok-hub/static/vendor"
cp -a "$HERE/hub/app.py" "$MNT/opt/playerok-hub/app.py"
cp -a "$HERE/hub/plugin_system.py" "$MNT/opt/playerok-hub/plugin_system.py"
cp -a "$HERE/hub/device_identity.py" "$MNT/opt/playerok-hub/device_identity.py"
cp -a "$HERE/hub/license_core.py" "$MNT/opt/playerok-hub/license_core.py"
cp -a "$HERE/hub/platform_info.py" "$MNT/opt/playerok-hub/platform_info.py"
cp -a "$HERE/hub/static/index.html" "$MNT/opt/playerok-hub/static/"
cp -a "$HERE/hub/static/app.js" "$MNT/opt/playerok-hub/static/"
cp -a "$HERE/hub/static/files.js" "$MNT/opt/playerok-hub/static/"
cp -a "$HERE/hub/static/code.js" "$MNT/opt/playerok-hub/static/"
cp -a "$HERE/hub/static/plugins.js" "$MNT/opt/playerok-hub/static/"
cp -a "$HERE/hub/static/style.css" "$MNT/opt/playerok-hub/static/"

# Встроенные плагины (если есть) попадают в образ, но по умолчанию выключены.
mkdir -p "$MNT/opt/playerok-hub/plugins"
if [ -d "$HERE/plugins" ]; then
    cp -a "$HERE/plugins/." "$MNT/opt/playerok-hub/plugins/"
fi

VENDOR="$MNT/opt/playerok-hub/static/vendor"
fetch_asset() { # name expected_substr url...
    local name="$1" needle="$2"; shift 2
    local dest="$VENDOR/$name"
    for src in "$HERE/vendor/$name" "$HERE/hub/static/vendor/$name"; do
        if [ -s "$src" ]; then
            cp -f "$src" "$dest"
            return 0
        fi
    done
    for url in "$@"; do
        if curl -fsSL --retry 2 -o "$dest.tmp" "$url" 2>/dev/null && [ -s "$dest.tmp" ] \
           && grep -q -- "$needle" "$dest.tmp"; then
            mv "$dest.tmp" "$dest"
            return 0
        fi
    done
    rm -f "$dest.tmp"
    return 1
}
fetch_asset xterm.js "Terminal" \
    "https://cdn.jsdelivr.net/npm/@xterm/xterm@5.5.0/lib/xterm.js" \
    "https://unpkg.com/@xterm/xterm@5.5.0/lib/xterm.js" \
    || die "Не удалось скачать xterm.js"
fetch_asset xterm.css ".xterm" \
    "https://cdn.jsdelivr.net/npm/@xterm/xterm@5.5.0/css/xterm.css" \
    "https://unpkg.com/@xterm/xterm@5.5.0/css/xterm.css" \
    || die "Не удалось скачать xterm.css"
fetch_asset addon-fit.js "FitAddon" \
    "https://cdn.jsdelivr.net/npm/@xterm/addon-fit@0.10.0/lib/addon-fit.js" \
    "https://unpkg.com/@xterm/addon-fit@0.10.0/lib/addon-fit.js" \
    || die "Не удалось скачать addon-fit.js"

if chroot_exec test -x /opt/playerok-hub/venv/bin/python; then
    ok "venv панели уже создан"
else
    chroot_exec env $UVENV uv venv --python 3.12 /opt/playerok-hub/venv \
        || die "Не удалось создать venv панели"
fi
log "Ставлю зависимости панели"
chroot_exec env $UVENV uv pip install \
    --python /opt/playerok-hub/venv/bin/python \
    fastapi "uvicorn[standard]" httpx cryptography \
    || die "Зависимости панели не установились"
chroot_exec /opt/playerok-hub/venv/bin/python -c \
    "import fastapi, uvicorn, httpx, websockets; print('hub deps ok')" \
    || die "Проверка панели не прошла"
ok "Веб-панель готова"

# ── 10. overlay (скрипты, сервисы, run.sh) ──────────────────
log "Устанавливаю скрипты и systemd-сервисы"
cp -a "$HERE/overlay/." "$MNT/"
for f in playerok-hotspot playerok-netcheck playerok-routerd playerok-firstrun \
         playerok-device-id playerok-plugin playerok-cloudflared-run \
         playerok-tunnel-guard playerok-platform pluniversal playerok-growroot; do
    [ -e "$MNT/usr/local/bin/$f" ] && chmod +x "$MNT/usr/local/bin/$f"
done
# ПК-специфичные файлы: расширение корня на весь носитель.
if [ "$TARGET" = pc ] && [ -d "$HERE/overlay-pc" ]; then
    cp -a "$HERE/overlay-pc/." "$MNT/"
    chmod +x "$MNT/usr/local/bin/playerok-growroot" 2>/dev/null || true
    chmod 644 "$MNT/etc/systemd/system/playerok-growroot.service" 2>/dev/null || true
fi
chmod +x "$MNT/root/playerokuniversal/run.sh"

# Права: файлы из Windows (drvfs) приходят с режимом 0777.
chmod 644 "$MNT"/etc/systemd/system/playerok*.service "$MNT"/etc/systemd/system/playerok*.timer 2>/dev/null || true
chmod 644 "$MNT"/etc/sysctl.d/*.conf 2>/dev/null || true
find "$MNT/root/playerokuniversal" -xdev ! -type l -exec chmod go-w {} + 2>/dev/null || true
find "$MNT/opt/playerok-hub" -xdev ! -type l -exec chmod go-w {} + 2>/dev/null || true
chmod 644 "$MNT/opt/playerok-hub/app.py" "$MNT/opt/playerok-hub/plugin_system.py" \
          "$MNT/opt/playerok-hub/device_identity.py" \
          "$MNT/opt/playerok-hub/license_core.py" \
          "$MNT/opt/playerok-hub/platform_info.py" \
          "$MNT"/opt/playerok-hub/static/*.html \
          "$MNT"/opt/playerok-hub/static/*.js "$MNT"/opt/playerok-hub/static/*.css \
          "$MNT"/opt/playerok-hub/static/vendor/* 2>/dev/null || true
find "$MNT/opt/playerok-hub/plugins" -xdev -type f -exec chmod 644 {} + 2>/dev/null || true
find "$MNT/opt/playerok-hub/plugins" -xdev -type d -exec chmod 755 {} + 2>/dev/null || true
chmod 644 "$MNT/etc/motd" 2>/dev/null || true

# ── 11. конфигурация системы ────────────────────────────────
log "Настраиваю систему"
echo "$HOSTNAME_OS" > "$MNT/etc/hostname"
if grep -q '^127\.0\.1\.1' "$MNT/etc/hosts"; then
    sed -i "s/^127\.0\.1\.1.*/127.0.1.1\t$HOSTNAME_OS/" "$MNT/etc/hosts"
else
    printf '127.0.1.1\t%s\n' "$HOSTNAME_OS" >> "$MNT/etc/hosts"
fi

ln -sf "/usr/share/zoneinfo/$TZ_NAME" "$MNT/etc/localtime"
echo "$TZ_NAME" > "$MNT/etc/timezone"

if [ "$TARGET" = pc ]; then
    # Как на Pi: сетью управляет NetworkManager, systemd-networkd и
    # cloud-init-конфиги выключены, иначе адрес не выдаётся.
    log "Настраиваю сеть для ПК (NetworkManager)"
    chroot_exec systemctl disable systemd-networkd.socket systemd-networkd.service \
        >/dev/null 2>&1 || true
    chroot_exec systemctl mask systemd-networkd.socket systemd-networkd.service \
        >/dev/null 2>&1 || true
    chroot_exec systemctl enable NetworkManager.service NetworkManager-dispatcher.service \
        >/dev/null 2>&1 || warn "NetworkManager не включился"
    rm -f "$MNT"/etc/network/interfaces.d/*cloud-init* 2>/dev/null || true
fi

if [ -n "$WIFI_COUNTRY" ] && [ "$WIFI_COUNTRY" != "-" ]; then
    echo "options cfg80211 ieee80211_regdom=$WIFI_COUNTRY" > "$MNT/etc/modprobe.d/playerok-regdom.conf"
fi

mkdir -p "$MNT/etc/playerok-hub"
chmod 700 "$MNT/etc/playerok-hub"
printf '%s\n' "$SECRET" > "$MNT/etc/playerok-hub/secret"
chmod 600 "$MNT/etc/playerok-hub/secret"
# Pepper лицензий: только из env или _private, в репозитории его нет.
PEPPER_SRC=""
if [ -n "${PLAYEROK_LICENSE_PEPPER:-}" ]; then
    printf '%s' "$PLAYEROK_LICENSE_PEPPER" > "$MNT/etc/playerok-hub/license_pepper"
    PEPPER_SRC="env"
elif [ -f "$PROJECT/../_private/license_pepper.key" ]; then
    cp -f "$PROJECT/../_private/license_pepper.key" "$MNT/etc/playerok-hub/license_pepper"
    PEPPER_SRC="file"
else
    warn "license pepper не задан — лицензии плагинов не будут проверяться"
fi
if [ -n "$PEPPER_SRC" ]; then
    chmod 600 "$MNT/etc/playerok-hub/license_pepper"
    ok "license pepper задан ($PEPPER_SRC)"
fi
if [ -n "$PASSWORD" ]; then
    printf '%s\n' "$PASSWORD" > "$MNT/etc/playerok-hub/pass"
    chmod 600 "$MNT/etc/playerok-hub/pass"
fi
printf '%s\n' "$OS_VERSION" > "$MNT/etc/playerok-os-version"

# пользователь pi
GRPLIST=$(chroot_exec bash -c 'g=""; for x in sudo adm dialout cdrom audio video plugdev games users input netdev gpio i2c spi; do getent group "$x" >/dev/null && g="$g,$x"; done; echo "${g#,}"')
if chroot_exec id pi >/dev/null 2>&1; then
    :
else
    chroot_exec useradd -m -s /bin/bash -G "$GRPLIST" pi || die "Не удалось создать пользователя pi"
fi
# В образах Raspberry Pi OS пользователь pi — заглушка с /usr/sbin/nologin.
chroot_exec usermod -s /bin/bash pi
chroot_exec usermod -aG "$GRPLIST" pi 2>/dev/null || true
chroot_exec bash -c '[ -d /home/pi ] || cp -a /etc/skel /home/pi'
chroot_exec chown -R pi:pi /home/pi 2>/dev/null || true
if [ -n "$PASSWORD" ]; then
    echo "pi:$PASSWORD" | chroot_exec chpasswd
else
    # Публичная сборка: пароль задаст playerok-firstrun при первом запуске.
    chroot_exec passwd -l pi >/dev/null 2>&1 || true
fi
echo 'pi ALL=(ALL) NOPASSWD:ALL' > "$MNT/etc/sudoers.d/010_pi-nopasswd"
chmod 440 "$MNT/etc/sudoers.d/010_pi-nopasswd"

# SSH
mkdir -p "$MNT/etc/ssh/sshd_config.d"
cat > "$MNT/etc/ssh/sshd_config.d/10-playerok.conf" <<'EOF'
PasswordAuthentication yes
PermitRootLogin no
EOF
touch "$MNT$BOOT_MNT/ssh" 2>/dev/null || true
rm -f "$MNT"/etc/ssh/ssh_host_*
chroot_exec systemctl enable ssh >/dev/null 2>&1 || warn "ssh enable не сработал"

# Плагинные службы (cloudflared, router, watchdog) в автозапуск не включаются:
# их запускает плагин при включении.
SERVICES="playerok-firstrun.service playerok-hub.service playerok-firstnet.service playerokuniversal.service avahi-daemon.service systemd-timesyncd.service"
if [ "$TARGET" = pc ]; then
    SERVICES="$SERVICES NetworkManager.service playerok-growroot.service"
fi
chroot_exec systemctl enable $SERVICES \
    >/dev/null 2>&1 || die "Не удалось включить сервисы"
# Стандартный мастер первого запуска не нужен: пользователь pi уже создан.
for unit in userconfig.service cloud-init.service cloud-init-local.service cloud-config.service cloud-final.service; do
    chroot_exec systemctl disable "$unit" >/dev/null 2>&1 || true
    chroot_exec systemctl mask "$unit" >/dev/null 2>&1 || true
done
for svc in playerok-firstrun playerok-hub playerok-firstnet playerokuniversal ssh \
           systemd-timesyncd; do
    chroot_exec systemctl is-enabled "$svc" >/dev/null 2>&1 || warn "сервис $svc не включён"
done
# Плагинные службы специально выключены до установки/включения плагина.
for svc in playerok-cloudflared playerok-router; do
    if [ -f "$MNT/etc/systemd/system/$svc.service" ]; then
        chroot_exec systemctl is-enabled "$svc" >/dev/null 2>&1 \
            && warn "сервис $svc включён в автозапуск (должен включаться плагином)"
    fi
done

# motd
ROUTER_MOTD=""
if [ -f "$MNT/etc/systemd/system/playerok-router.service" ]; then
    ROUTER_MOTD="  Кабель в Ethernet: режим роутера (Wi-Fi = точка доступа)"
fi
cat > "$MNT/etc/motd" <<EOF

  Playerok OS  ·  $PLATFORM_LABEL
  ────────────────────────────────────────────
  Веб-панель:  http://playerok-os.local  (или IP)
  Номер устройства: playerok-device-id
  Пароль:      в PLAYEROK-PASSWORD.txt (создаётся при первом запуске)
  Управление:  pluniversal status | log | setup | update
  Плагины:     playerok-plugin list | install <zip> | enable <id>
  Wi-Fi без сети: точка доступа PlayerokOS / playerok1234
                  панель http://10.42.0.1
${ROUTER_MOTD}

EOF

# файл с паролем на загрузочном разделе (только для сборки с заданным паролем;
# в публичной сборке его создаёт playerok-firstrun при первом запуске)
if [ -n "$PASSWORD" ]; then
cat > "$MNT$BOOT_MNT/PLAYEROK-PASSWORD.txt" <<EOF
Playerok OS — данные доступа
====================================

Пароль веб-панели:  $PASSWORD
Пользователь SSH:   pi
Пароль SSH:         $PASSWORD

Веб-панель:         http://playerok-os.local  (или http://<IP-адрес>)
Терминал и настройка Wi-Fi — в панели.

Если Wi-Fi не настроен, после включения поднимется точка доступа:
    SSID:     PlayerokOS
    Пароль:   playerok1234
    Панель:   http://10.42.0.1

Смените пароль в панели («Сменить пароль»).
EOF
fi

# ── 11.5 проверка ───────────────────────────────────────────
log "Проверяю образ"
for f in /root/playerokuniversal/bot.py /root/playerokuniversal/run.sh \
         /opt/playerok-hub/app.py /opt/playerok-hub/plugin_system.py \
         /opt/playerok-hub/device_identity.py /opt/playerok-hub/license_core.py \
         /opt/playerok-hub/platform_info.py \
         /opt/playerok-hub/static/vendor/xterm.js \
         /etc/systemd/system/playerok-hub.service /etc/systemd/system/playerokuniversal.service \
         /etc/systemd/system/playerok-firstrun.service \
         /etc/systemd/system/playerok-cloudflared.service \
         /etc/systemd/system/playerok-tunnel-guard.service \
         /etc/systemd/system/playerok-tunnel-guard.timer \
         /etc/systemd/system/playerok-watchdog.service \
         /usr/local/bin/cloudflared \
         /usr/local/bin/playerok-firstrun /usr/local/bin/playerok-device-id \
         /usr/local/bin/playerok-plugin /usr/local/bin/playerok-cloudflared-run \
         /usr/local/bin/playerok-tunnel-guard \
         /usr/local/bin/pluniversal /usr/local/bin/playerok-hotspot \
         /usr/local/bin/playerok-platform \
         /etc/playerok-os-version; do
    [ -e "$MNT$f" ] || die "В образе отсутствует $f"
done
chroot_exec /root/playerokuniversal/venv/bin/python -m py_compile /root/playerokuniversal/bot.py \
    || die "bot.py не компилируется"
chroot_exec python3 -m py_compile /usr/local/bin/playerok-firstrun \
    || die "playerok-firstrun не компилируется"
chroot_exec python3 -m py_compile /usr/local/bin/playerok-device-id \
    /usr/local/bin/playerok-plugin /usr/local/bin/playerok-cloudflared-run \
    /usr/local/bin/playerok-tunnel-guard \
    || die "скрипты плагинов/туннеля не компилируются"
chroot_exec /opt/playerok-hub/venv/bin/python -m py_compile \
    /opt/playerok-hub/plugin_system.py /opt/playerok-hub/device_identity.py \
    /opt/playerok-hub/license_core.py /opt/playerok-hub/platform_info.py \
    || die "plugin_system/device_identity/license_core/platform_info не компилируются"
chroot_exec python3 -c "import cryptography; print('system crypto ok')" \
    || die "python3-cryptography не установлен"
chroot_exec rm -rf /usr/local/bin/__pycache__ /opt/playerok-hub/__pycache__
chroot_exec /opt/playerok-hub/venv/bin/python -c "import sys; sys.path.insert(0, '/opt/playerok-hub'); import app; print('hub import ok')" \
    || die "hub/app.py не импортируется"
chroot_exec systemctl is-enabled playerok-hub.service >/dev/null || die "playerok-hub не включён"
chroot_exec systemctl is-enabled playerokuniversal.service >/dev/null || die "playerokuniversal не включён"
chroot_exec systemctl is-enabled playerok-firstrun.service >/dev/null || die "playerok-firstrun не включён"
if [ "$TARGET" = pc ]; then
    chroot_exec systemctl is-enabled playerok-growroot.service >/dev/null \
        || die "playerok-growroot не включён"
    chroot_exec systemctl is-enabled NetworkManager.service >/dev/null \
        || die "NetworkManager не включён"
fi
# cloudflared/tunnel-guard запускаются плагином tunnel, не автозапуском образа.
if [ -f "$MNT/root/playerokuniversal/bot_settings/config.json" ]; then
    if chroot_exec /root/playerokuniversal/venv/bin/python - <<'PYTOKEN'
import json
c = json.load(open('/root/playerokuniversal/bot_settings/config.json', encoding='utf-8'))
tok = str(c.get('telegram', {}).get('api', {}).get('token', '')).strip()
print('bot token in image:', bool(tok))
raise SystemExit(0 if tok else 1)
PYTOKEN
    then
        ok "Токен Telegram вшит — бот запустится сам"
    else
        warn "Токен Telegram не найден — бот потребует настройку"
    fi
fi
ok "Образ проверен"

# ── 12. чистка ──────────────────────────────────────────────
log "Чищу образ"
log "Проверяю образ на личные секреты"
scan_secrets "$MNT/opt/playerok-hub" "$MNT/root/playerokuniversal" \
             "$MNT/etc/playerok-hub"
ok "Секретов в образе нет"
chroot_exec apt-get clean >/dev/null 2>&1 || true
rm -rf "$MNT/var/lib/apt/lists"/* "$MNT/root/.cache/uv" "$MNT/root/.cache/pip"
rm -rf "$MNT/var/log/journal"/* "$MNT/var/cache/apt/archives"/*.deb
find "$MNT/var/log" -type f -size +2M -delete 2>/dev/null || true
rm -f "$MNT/usr/bin/qemu-aarch64-static" "$MNT/usr/sbin/policy-rc.d"
rm -f "$MNT"/etc/ssh/ssh_host_*
rm -f "$MNT/etc/machine-id"
rm -f "$MNT/root/.bash_history" "$MNT/home/pi/.bash_history"
# Личный номер и состояние плагинов создаются на устройстве при первом запуске,
# а не вшиваются в публичный образ.
rm -f "$MNT/etc/playerok-os/device.json" "$MNT/etc/playerok-os/serial"
rm -f "$MNT/etc/playerok-hub/plugins.json"
rm -rf "$MNT/etc/playerok-hub/plugin-data"
rm -rf "$MNT/etc/playerok-hub/licenses"
rm -rf "$MNT/opt/playerok-hub/__pycache__" "$MNT/opt/playerok-hub/plugins"/*/__pycache__
rm -f "$WORK/qemu-static.tmp"
chmod 755 "$MNT/root/playerokuniversal/run.sh" "$MNT/usr/local/bin/"*

rm -f "$MNT/etc/resolv.conf"
if [ "$TARGET" = pi ] && [ -n "$RESOLV_TARGET" ]; then
    ln -sf "$RESOLV_TARGET" "$MNT/etc/resolv.conf"
else
    # На ПК Debian-образ держит resolv.conf в systemd-resolved; пишем обычный файл,
    # дальше им управляет NetworkManager.
    printf 'nameserver 1.1.1.1\nnameserver 8.8.8.8\n' > "$MNT/etc/resolv.conf"
fi

if [ -n "$PASSWORD" ]; then
    echo "$PASSWORD" > "$OUT/PLAYEROK-PASSWORD.txt"
    chmod 600 "$OUT/PLAYEROK-PASSWORD.txt"
else
    rm -f "$OUT/PLAYEROK-PASSWORD.txt"
fi

# ── 13. размонтирование ─────────────────────────────────────
log "Завершаю работу с образом"
# Убираем временные записи сборки из /etc/hosts.
if [ -f "$WORK/hosts.orig" ]; then
    cp -f "$WORK/hosts.orig" "$MNT/etc/hosts"
fi
sync
umount "$MNT$BOOT_MNT" 2>/dev/null || umount -l "$MNT$BOOT_MNT" 2>/dev/null || true
umount -R "$MNT/dev" 2>/dev/null || true
umount "$MNT/proc" 2>/dev/null || true
umount -R "$MNT/sys" 2>/dev/null || umount -l -R "$MNT/sys" 2>/dev/null || true
umount -R "$MNT" 2>/dev/null || umount -l -R "$MNT" 2>/dev/null || true
mountpoint -q "$MNT" && die "Не удалось размонтировать образ"
e2fsck -f -y "${LOOP}p$ROOT_PART" >/dev/null 2>&1 || true
losetup -d "$LOOP"
LOOP=""

# ── 14. упаковка ────────────────────────────────────────────
SHA_IMG=$(sha256sum "$IMG" | awk '{print $1}')
if [ "$COMPRESS" = "1" ]; then
    log "Сжимаю образ (xz, это долго)"
    xz -T2 -6 -k -f "$IMG"
    FINAL="$OUT/playerok-os-${TARGET}-${TARGET_ARCH}-v${OS_VERSION}.img.xz"
    mv -f "$IMG.xz" "$FINAL"
    SHA=$(sha256sum "$FINAL" | awk '{print $1}')
else
    FINAL="$OUT/playerok-os-${TARGET}-${TARGET_ARCH}-v${OS_VERSION}.img"
    mv -f "$IMG" "$FINAL"
    SHA="$SHA_IMG"
fi
SIZE=$(du -h "$FINAL" | cut -f1)
rm -f "$IMG"

cat > "$OUT/BUILD-INFO.txt" <<EOF
Playerok OS для $PLATFORM_LABEL ($TARGET_ARCH)
Версия: $OS_VERSION
Собрано: $(date -Is)
Базовый образ: $(basename "$IMG_URL")
Файл: $(basename "$FINAL")  ($SIZE)
sha256: $SHA
Пользователь SSH: pi
Пароль: задаётся при первом запуске (PLAYEROK-PASSWORD.txt на загрузочном разделе)
Веб-панель: http://playerok-os.local
EOF
if [ -n "$PASSWORD" ]; then
    echo "Пароль панели и SSH: $PASSWORD" >> "$OUT/BUILD-INFO.txt"
fi

if [ -n "$DEST" ] && [ "$DEST" != "$(realpath -m "$OUT" 2>/dev/null || echo "$OUT")" ]; then
    log "Копирую результат в $DEST"
    mkdir -p "$DEST"
    cp -f "$FINAL" "$DEST/"
    cp -f "$OUT/BUILD-INFO.txt" "$DEST/"
    [ -f "$OUT/PLAYEROK-PASSWORD.txt" ] && cp -f "$OUT/PLAYEROK-PASSWORD.txt" "$DEST/" || true
fi

echo ""
echo -e "  ${G}${B}Готово!${N}"
echo -e "  Образ:  $FINAL  ($SIZE)"
echo -e "  sha256: $SHA"
if [ -n "$PASSWORD" ]; then
    echo -e "  Пароль панели/SSH: ${B}$PASSWORD${N}  (также в PLAYEROK-PASSWORD.txt)"
else
    echo -e "  Пароль: задаётся при первом запуске и пишется в PLAYEROK-PASSWORD.txt"
fi
if [ "$TARGET" = pi ]; then
    echo -e "  Запись на SD: Raspberry Pi Imager → Use custom → выбрать $(basename "$FINAL")"
else
    echo -e "  Запись на USB/SSD: dd, balenaEtcher или Rufus → $(basename "$FINAL")"
fi
echo ""
