#!/bin/bash
# ============================================================
#  Playerok OS — установка на уже работающий Linux
#
#  Ставит ядро системы (панель + Telegram-бот + плагины) поверх
#  обычного Debian/Ubuntu/Raspberry Pi OS/Armbian:
#  Raspberry Pi 3/4/5/Zero 2 W, мини-ПК, сервер, виртуальная машина.
#
#  Запуск (от root):
#     sudo bash install.sh
#     sudo bash install.sh --password 'мой-пароль' --bot-token '123:ABC'
#     sudo bash install.sh --no-bot --port 8080
#     sudo bash install.sh --uninstall
#
#  Сеть, DNS, VPN, firewall и пакеты системы установщик не меняет.
#  Подробности — docs/INSTALL.md.
# ============================================================
set -Eeuo pipefail

SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BUILD_DIR="$SELF_DIR/build"
BOT_SRC="$SELF_DIR/src/playerok-universal"
VERSION="$(tr -d '[:space:]' < "$SELF_DIR/VERSION" 2>/dev/null || echo "1.1.0")"

# Куда ставим. Для тестов можно указать PLAYEROK_INSTALL_ROOT=/tmp/root.
ROOT="${PLAYEROK_INSTALL_ROOT:-}"
ROOT="${ROOT%/}"

HUB_DIR="$ROOT/opt/playerok-hub"
BOT_DIR="$ROOT/root/playerokuniversal"
CFG_DIR="$ROOT/etc/playerok-hub"
BIN_DIR="$ROOT/usr/local/bin"
UNIT_DIR="$ROOT/etc/systemd/system"

PORT=80
PASSWORD="${PLAYEROK_PASSWORD:-}"
BOT_TOKEN=""
BOT_PROXY=""
BOT_API_URL=""
INSTALL_BOT=1
INSTALL_SERVICES=1
UNINSTALL=0
PURGE=0
DRY_RUN=0

G=$'\033[0;32m'; R=$'\033[0;31m'; Y=$'\033[0;33m'; C=$'\033[0;36m'; B=$'\033[1m'; M=$'\033[0;90m'; N=$'\033[0m'
log()  { echo -e "${C}${B}▸${N} $*"; }
ok()   { echo -e "  ${G}✔${N} $*"; }
warn() { echo -e "  ${Y}⚠${N} $*"; }
die()  { echo -e "\n  ${R}${B}✘ $*${N}\n"; exit 1; }
plan() { echo -e "  ${M}·${N} $*"; }

usage() {
    sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'
    cat <<'EOF'

Параметры:
  --password ПАРОЛЬ   пароль панели (по умолчанию случайный)
  --bot-token ТОКЕН   токен Telegram-бота Playerok (можно позже в панели)
  --bot-proxy URL     прокси для бота
  --bot-api-url URL   свой Telegram API
  --no-bot            не устанавливать бота, только панель
  --port N            порт панели (по умолчанию 80)
  --no-services       не запускать и не включать службы systemd
  --uninstall         удалить Playerok OS (конфиги сохранить)
  --purge             вместе с --uninstall удалить /etc/playerok-hub
  --dry-run           показать план и выйти
  -h, --help          эта справка
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --password)  [ $# -ge 2 ] || die "--password требует значение"; PASSWORD="$2"; shift 2 ;;
        --bot-token) [ $# -ge 2 ] || die "--bot-token требует значение"; BOT_TOKEN="$2"; shift 2 ;;
        --bot-proxy) [ $# -ge 2 ] || die "--bot-proxy требует значение"; BOT_PROXY="$2"; shift 2 ;;
        --bot-api-url) [ $# -ge 2 ] || die "--bot-api-url требует значение"; BOT_API_URL="$2"; shift 2 ;;
        --no-bot)    INSTALL_BOT=0; shift ;;
        --port)      [ $# -ge 2 ] || die "--port требует число"; PORT="$2"; shift 2 ;;
        --no-services) INSTALL_SERVICES=0; shift ;;
        --uninstall) UNINSTALL=1; shift ;;
        --purge)     PURGE=1; shift ;;
        --dry-run)   DRY_RUN=1; shift ;;
        -h|--help)   usage; exit 0 ;;
        *) die "Неизвестный параметр: $1 (см. --help)" ;;
    esac
done

[ -n "${PLAYEROK_INSTALL_ROOT:-}" ] || [ "$(id -u)" -eq 0 ] || die "Запустите от root: sudo bash $0"
case "$PORT" in ''|*[!0-9]*) die "Порт должен быть числом: $PORT" ;; esac
[ "$PORT" -ge 1 ] && [ "$PORT" -le 65535 ] || die "Порт вне диапазона 1–65535"

# ── определение системы ─────────────────────────────────────
arch_name() {
    case "$(uname -m)" in
        x86_64|amd64) echo amd64 ;;
        aarch64|arm64) echo arm64 ;;
        armv7l|armv6l|armv8l) echo armhf ;;
        *) echo unknown ;;
    esac
}
ARCH="$(arch_name)"

DISTRO_ID="unknown"; DISTRO_LIKE=""; DISTRO_NAME="Linux"
if [ -r /etc/os-release ]; then
    # shellcheck disable=SC1091
    . /etc/os-release
    DISTRO_ID="${ID:-unknown}"
    DISTRO_LIKE="${ID_LIKE:-}"
    DISTRO_NAME="${PRETTY_NAME:-$DISTRO_ID}"
fi

have() { command -v "$1" >/dev/null 2>&1; }
PKG=""
for candidate in apt-get; do
    have "$candidate" && { PKG="$candidate"; break; }
done

plat_field() { "$ROOT/usr/local/bin/playerok-platform" "$@" 2>/dev/null || true; }

if [ -z "$ROOT" ] && [ -x /usr/local/bin/playerok-platform ]; then
    PLATFORM_NAME="$(/usr/local/bin/playerok-platform --name 2>/dev/null || echo "$DISTRO_NAME")"
else
    PLATFORM_NAME="$DISTRO_NAME"
    if [ -r /proc/device-tree/model ]; then
        PLATFORM_NAME="$(tr -d '\0' < /proc/device-tree/model)"
    fi
fi

log "Система: $DISTRO_NAME · $ARCH · $PLATFORM_NAME"

case "$ARCH" in
    amd64|arm64|armhf) : ;;
    *) die "Архитектура $(uname -m) не поддерживается (нужны amd64, arm64 или armhf)" ;;
esac

if [ -n "$PKG" ]; then
    :
elif [ -z "$ROOT" ]; then
    die "Нужен Debian-подобный дистрибутив (apt). Для других систем поставьте зависимости вручную — см. docs/INSTALL.md"
fi

# systemd есть и реально работает (в контейнере/WSL может не быть).
systemd_running() {
    [ -z "$ROOT" ] && have systemctl && [ -d /run/systemd/system ]
}

if [ "$UNINSTALL" -eq 1 ]; then
    :
elif [ ! -f "$BUILD_DIR/hub/app.py" ]; then
    die "Не найден $BUILD_DIR/hub/app.py — запускайте install.sh из корня репозитория"
fi

# ── план ────────────────────────────────────────────────────
if [ "$DRY_RUN" -eq 1 ]; then
    log "План установки (ничего не меняется)"
    plan "дистрибутив: $DISTRO_NAME ($ARCH)"
    plan "панель:      $HUB_DIR  (порт $PORT)"
    plan "бот:         $([ "$INSTALL_BOT" -eq 1 ] && echo "$BOT_DIR" || echo 'не устанавливать')"
    plan "конфиги:     $CFG_DIR"
    plan "службы:      $([ "$INSTALL_SERVICES" -eq 1 ] && echo 'playerok-hub playerokuniversal' || echo 'не включать')"
    plan "пакеты:      $([ -n "$PKG" ] && echo 'python3 curl ca-certificates unzip (только недостающие)' || echo 'установка пакетов пропущена')"
    plan "Wi-Fi:       $(plat_field --wifi-iface || true)   Ethernet: $(plat_field --eth-iface || true)"
    exit 0
fi

# ── удаление ────────────────────────────────────────────────
remove_overlay_files() {
    local files=(
        "$BIN_DIR/playerok-hotspot" "$BIN_DIR/playerok-netcheck"
        "$BIN_DIR/playerok-routerd" "$BIN_DIR/playerok-firstrun"
        "$BIN_DIR/playerok-device-id" "$BIN_DIR/playerok-plugin"
        "$BIN_DIR/playerok-cloudflared-run" "$BIN_DIR/playerok-tunnel-guard"
        "$BIN_DIR/playerok-platform" "$BIN_DIR/pluniversal" "$BIN_DIR/cloudflared"
        "$UNIT_DIR/playerok-hub.service" "$UNIT_DIR/playerok-firstrun.service"
        "$UNIT_DIR/playerok-firstnet.service" "$UNIT_DIR/playerok-router.service"
        "$UNIT_DIR/playerok-cloudflared.service" "$UNIT_DIR/playerok-tunnel-guard.service"
        "$UNIT_DIR/playerok-tunnel-guard.timer" "$UNIT_DIR/playerok-watchdog.service"
        "$UNIT_DIR/playerokuniversal.service"
        "$ROOT/etc/sysctl.d/90-playerok-router.conf"
    )
    local f
    for f in "${files[@]}"; do rm -f "$f"; done
    rm -rf "$UNIT_DIR/playerok-hub.service.d"
    rm -f "$ROOT/etc/playerok-os-version" "$ROOT/etc/motd.d/playerok"
}

svc() { # svc stop|disable ... (только на живой системе с systemd)
    systemd_running && [ "$INSTALL_SERVICES" -eq 1 ] && systemctl "$@" >/dev/null 2>&1 || true
}

if [ "$UNINSTALL" -eq 1 ]; then
    log "Удаляю Playerok OS"
    for unit in playerok-hub playerokuniversal playerok-router playerok-cloudflared \
                playerok-watchdog playerok-firstnet playerok-firstrun; do
        svc stop "$unit"
        svc disable "$unit"
        svc disable --now "$unit.timer"
    done
    rm -rf "$HUB_DIR" "$BOT_DIR"
    [ "$PURGE" -eq 1 ] && rm -rf "$CFG_DIR" "$ROOT/etc/playerok-os" "$ROOT/etc/playerok-watchdog"
    remove_overlay_files
    if systemd_running; then systemctl daemon-reload || true; fi
    ok "Удалено. Пакеты системы не тронуты."
    [ "$PURGE" -eq 1 ] || echo -e "  ${M}Конфиги и лицензии оставлены в $CFG_DIR (--purge удалит)${N}"
    exit 0
fi

# ── пакеты ──────────────────────────────────────────────────
install_packages() {
    if [ -n "$ROOT" ]; then
        warn "Тестовый корень — пакеты системы не меняются"
        return 0
    fi
    [ -n "$PKG" ] || { warn "apt не найден — пакеты не проверяются"; return 0; }
    local need=() tool
    for tool in python3 curl tar xz gzip; do
        have "$tool" || need+=("$tool")
    done
    have unzip || need+=(unzip)
    [ -x /usr/bin/python3 ] || need+=(python3)
    if [ ${#need[@]} -eq 0 ]; then ok "Зависимости уже установлены"; return 0; fi
    log "Ставлю недостающее: ${need[*]}"
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq
    apt-get install -y -qq --no-install-recommends "${need[@]}"
    ok "Пакеты установлены"
}

install_packages

# ── подготовка каталогов ────────────────────────────────────
log "Готовлю каталоги"
mkdir -p "$HUB_DIR/static/vendor" "$HUB_DIR/plugins" "$BOT_DIR" \
         "$CFG_DIR" "$BIN_DIR" "$UNIT_DIR" "$ROOT/etc/playerok-os"
chmod 700 "$CFG_DIR"
ok "Каталоги готовы"

# ── веб-панель ──────────────────────────────────────────────
log "Ставлю веб-панель"
cp -a "$BUILD_DIR/hub/app.py" "$BUILD_DIR/hub/plugin_system.py" \
      "$BUILD_DIR/hub/device_identity.py" "$BUILD_DIR/hub/license_core.py" \
      "$BUILD_DIR/hub/platform_info.py" "$HUB_DIR/"
cp -a "$BUILD_DIR/hub/static/." "$HUB_DIR/static/"
if [ -d "$BUILD_DIR/plugins" ]; then
    cp -a "$BUILD_DIR/plugins/." "$HUB_DIR/plugins/"
fi
# xterm для терминала панели: из репозитория, иначе с CDN.
for asset in xterm.js xterm.css addon-fit.js; do
    if [ -s "$BUILD_DIR/vendor/$asset" ]; then
        cp -f "$BUILD_DIR/vendor/$asset" "$HUB_DIR/static/vendor/$asset"
    elif [ ! -s "$HUB_DIR/static/vendor/$asset" ]; then
        case "$asset" in
            xterm.js) url="https://cdn.jsdelivr.net/npm/@xterm/xterm@5.5.0/lib/xterm.js" ;;
            xterm.css) url="https://cdn.jsdelivr.net/npm/@xterm/xterm@5.5.0/css/xterm.css" ;;
            addon-fit.js) url="https://cdn.jsdelivr.net/npm/@xterm/addon-fit@0.10.0/lib/addon-fit.js" ;;
        esac
        curl -fsSL --retry 3 -o "$HUB_DIR/static/vendor/$asset" "$url" \
            || warn "не удалось скачать $asset (терминал без него не откроется)"
    fi
done
ok "Файлы панели на месте"

# ── uv и окружения Python ───────────────────────────────────
log "Ставлю uv и Python 3.12"
UV_BIN="$ROOT/usr/local/bin/uv"
if [ ! -x "$UV_BIN" ]; then
    case "$ARCH" in
        amd64) uv_asset=uv-x86_64-unknown-linux-gnu.tar.gz ;;
        arm64) uv_asset=uv-aarch64-unknown-linux-gnu.tar.gz ;;
        armhf) uv_asset=uv-armv7-unknown-linux-gnueabihf.tar.gz ;;
    esac
    tmp_uv="$(mktemp -d)"
    if curl -fsSL --retry 3 -o "$tmp_uv/uv.tar.gz" \
        "https://github.com/astral-sh/uv/releases/latest/download/$uv_asset"; then
        tar -xzf "$tmp_uv/uv.tar.gz" -C "$tmp_uv"
        find "$tmp_uv" -maxdepth 2 -type f -name uv -exec install -m 0755 {} "$UV_BIN" \;
        find "$tmp_uv" -maxdepth 2 -type f -name uvx -exec install -m 0755 {} "$ROOT/usr/local/bin/uvx" \;
    else
        warn "uv не скачался — попробую системный python3"
    fi
    rm -rf "$tmp_uv"
fi

UVENV=(env UV_PYTHON_INSTALL_DIR="$ROOT/opt/python" UV_CACHE_DIR="$ROOT/root/.cache/uv")
make_venv() { # make_venv DIR
    local dir="$1"
    if [ -x "$dir/venv/bin/python" ]; then
        ok "Окружение уже есть: $dir/venv"
        return 0
    fi
    if [ -x "$UV_BIN" ]; then
        "${UVENV[@]}" "$UV_BIN" python install 3.12 >/dev/null 2>&1 || true
        "${UVENV[@]}" "$UV_BIN" venv --python 3.12 "$dir/venv" >/dev/null
    else
        python3 -m venv "$dir/venv" || return 1
    fi
}
pip_install() { # pip_install VENVDIR args...
    local dir="$1"; shift
    if [ -x "$UV_BIN" ]; then
        "${UVENV[@]}" "$UV_BIN" pip install --python "$dir/venv/bin/python" "$@"
    else
        "$dir/venv/bin/python" -m pip install --quiet "$@"
    fi
}

make_venv "$HUB_DIR" || die "Не удалось создать окружение панели"
log "Ставлю зависимости панели"
pip_install "$HUB_DIR" fastapi "uvicorn[standard]" httpx cryptography >/dev/null
"$HUB_DIR/venv/bin/python" -c "import fastapi, uvicorn, httpx, websockets" \
    || die "Зависимости панели не установились"
ok "Панель готова"

# ── Telegram-бот ────────────────────────────────────────────
if [ "$INSTALL_BOT" -eq 1 ]; then
    [ -f "$BOT_SRC/bot.py" ] || [ -d "$BOT_SRC" ] || die "Нет исходников бота: $BOT_SRC"
    log "Копирую Playerok Universal"
    ( cd "$BOT_SRC" && tar -cf - \
        --exclude=.git --exclude=venv --exclude=bot_settings \
        --exclude=__pycache__ --exclude=logs --exclude=.temp_update . ) \
        | tar -xf - -C "$BOT_DIR"
    ok "Бот на месте"
    make_venv "$BOT_DIR" || die "Не удалось создать окружение бота"
    log "Ставлю зависимости бота (это долго)"
    pip_install "$BOT_DIR" -r "$BOT_DIR/requirements.txt" >/dev/null \
        || die "Зависимости бота не установились"
    "$BOT_DIR/venv/bin/python" -c "import aiogram, requests, lxml, curl_cffi" \
        || die "Проверка окружения бота не прошла"
    ok "Окружение бота готово"
fi

# ── скрипты, службы, cloudflared ────────────────────────────
log "Устанавливаю скрипты и службы"
cp -a "$BUILD_DIR/overlay/." "$ROOT/"
chmod +x "$BIN_DIR"/playerok-hotspot "$BIN_DIR"/playerok-netcheck \
         "$BIN_DIR"/playerok-routerd "$BIN_DIR"/playerok-firstrun \
         "$BIN_DIR"/playerok-device-id "$BIN_DIR"/playerok-plugin \
         "$BIN_DIR"/playerok-cloudflared-run "$BIN_DIR"/playerok-tunnel-guard \
         "$BIN_DIR"/playerok-platform "$BIN_DIR"/pluniversal 2>/dev/null || true
chmod 644 "$UNIT_DIR"/playerok*.service "$UNIT_DIR"/playerok*.timer 2>/dev/null || true
chmod 755 "$BOT_DIR/run.sh" 2>/dev/null || true

CLOUDFLARED="$ROOT/usr/local/bin/cloudflared"
if [ -n "${PLAYEROK_SKIP_DOWNLOADS:-}" ]; then
    warn "cloudflared пропущен (PLAYEROK_SKIP_DOWNLOADS)"
elif [ ! -x "$CLOUDFLARED" ]; then
    case "$ARCH" in
        amd64) cf_asset=cloudflared-linux-amd64 ;;
        arm64) cf_asset=cloudflared-linux-arm64 ;;
        armhf) cf_asset=cloudflared-linux-arm ;;
    esac
    if curl -fsSL --retry 3 -o "$CLOUDFLARED.tmp" \
        "https://github.com/cloudflare/cloudflared/releases/latest/download/$cf_asset"; then
        install -m 0755 "$CLOUDFLARED.tmp" "$CLOUDFLARED"
        rm -f "$CLOUDFLARED.tmp"
        ok "cloudflared установлен ($ARCH)"
    else
        rm -f "$CLOUDFLARED.tmp"
        warn "cloudflared не скачался — плагин «Внешний адрес» не заработает"
    fi
fi
ok "Скрипты и службы на месте"

# ── конфигурация ────────────────────────────────────────────
log "Настраиваю систему"
[ -s "$CFG_DIR/secret" ] || head -c 48 /dev/urandom | sha256sum | cut -d' ' -f1 > "$CFG_DIR/secret"
chmod 600 "$CFG_DIR/secret"

PASSWORD_GENERATED=0
PASSWORD_REUSED=0
EXISTING_PASS=""
[ -f "$CFG_DIR/pass" ] && EXISTING_PASS="$(tr -d '\r\n' < "$CFG_DIR/pass")"
if [ -z "$PASSWORD" ] && [ -n "$EXISTING_PASS" ]; then
    # Повторная установка/обновление: пароль не меняем.
    PASSWORD="$EXISTING_PASS"
    PASSWORD_REUSED=1
elif [ -z "$PASSWORD" ]; then
    # cut, а не head -c: head закрывает трубу и при pipefail это ошибка.
    PASSWORD="$(head -c 48 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | cut -c1-14)"
    PASSWORD_GENERATED=1
fi
[ ${#PASSWORD} -ge 6 ] || die "Пароль должен быть не короче 6 символов"
printf '%s\n' "$PASSWORD" > "$CFG_DIR/pass"
chmod 600 "$CFG_DIR/pass"

# Pepper лицензий: только из окружения или приватной папки рядом с репозиторием.
if [ -n "${PLAYEROK_LICENSE_PEPPER:-}" ]; then
    printf '%s' "$PLAYEROK_LICENSE_PEPPER" > "$CFG_DIR/license_pepper"
    chmod 600 "$CFG_DIR/license_pepper"
elif [ ! -s "$CFG_DIR/license_pepper" ] && [ -f "$SELF_DIR/../_private/license_pepper.key" ]; then
    cp -f "$SELF_DIR/../_private/license_pepper.key" "$CFG_DIR/license_pepper"
    chmod 600 "$CFG_DIR/license_pepper"
elif [ ! -s "$CFG_DIR/license_pepper" ]; then
    warn "license pepper не задан — лицензии плагинов не будут проверяться"
fi

printf '%s\n' "$VERSION" > "$ROOT/etc/playerok-os-version"

# Личный номер устройства (для лицензий плагинов).
if [ -z "$ROOT" ]; then
    PY_ID="$HUB_DIR/venv/bin/python"
    "$PY_ID" - <<'PYID' >/dev/null 2>&1 || warn "не удалось создать номер устройства"
import sys
sys.path.insert(0, "/opt/playerok-hub")
import device_identity
device_identity.read_or_create()
PYID
else
    PLAYEROK_IDENTITY_DIR="$ROOT/etc/playerok-os" \
        python3 - <<PYID >/dev/null 2>&1 || true
import sys
sys.path.insert(0, "$HUB_DIR")
import device_identity
device_identity.read_or_create()
PYID
fi

# Токен бота из параметров (иначе — через панель).
if [ -n "$BOT_TOKEN" ] && [ "$INSTALL_BOT" -eq 1 ]; then
    "$BOT_DIR/venv/bin/python" - "$BOT_DIR" "$BOT_TOKEN" "$BOT_PROXY" "$BOT_API_URL" <<'PYCFG'
import json, pathlib, sys
bot_dir, token, proxy, api_url = sys.argv[1:5]
path = pathlib.Path(bot_dir) / "bot_settings" / "config.json"
cfg = {}
if path.exists():
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        cfg = {}
api = cfg.setdefault("telegram", {}).setdefault("api", {})
api["token"] = token
api["proxy"] = proxy
api["custom_api_url"] = api_url
path.parent.mkdir(parents=True, exist_ok=True)
tmp = path.with_suffix(".json.tmp")
tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=4), encoding="utf-8")
tmp.chmod(0o600)
tmp.replace(path)
PYCFG
    ok "Токен бота записан"
fi

# Профиль первого запуска для образов не нужен: настройка уже выполнена.
date +%s > "$CFG_DIR/.firstrun-done"
chmod 644 "$CFG_DIR/.firstrun-done"
ok "Конфигурация готова"

# Порт панели (если не 80) — отдельный drop-in, файл службы не меняем.
if [ "$PORT" != "80" ]; then
    mkdir -p "$UNIT_DIR/playerok-hub.service.d"
    cat > "$UNIT_DIR/playerok-hub.service.d/port.conf" <<EOF
[Service]
ExecStart=
ExecStart=$HUB_DIR/venv/bin/python -m uvicorn app:app --host 0.0.0.0 --port $PORT --no-access-log --log-level warning
EOF
    sed -i "s#/opt/playerok-hub#$HUB_DIR#" "$UNIT_DIR/playerok-hub.service.d/port.conf"
    ok "Панель будет слушать порт $PORT"
fi

# ── службы ──────────────────────────────────────────────────
if systemd_running && [ "$INSTALL_SERVICES" -eq 1 ]; then
    if [ "$PORT" != "80" ] || ! have ss || ! ss -ltn 2>/dev/null | grep -qE '[:.]80[[:space:]]'; then
        :
    else
        warn "Порт 80 уже занят другой службой — панель может не запуститься."
        warn "Повторите установку с --port 8080 или освободите порт."
    fi
    log "Включаю службы"
    systemctl daemon-reload
    ENABLE=(playerok-hub)
    [ "$INSTALL_BOT" -eq 1 ] && ENABLE+=(playerokuniversal)
    # Первичная настройка образа не нужна — она уже выполнена установщиком.
    systemctl disable --now playerok-firstrun >/dev/null 2>&1 || true
    # Резервная точка доступа нужна только там, где есть Wi-Fi и NetworkManager.
    if [ -n "$(plat_field --wifi-iface)" ] && have nmcli; then
        ENABLE+=(playerok-firstnet)
    else
        systemctl disable --now playerok-firstnet >/dev/null 2>&1 || true
    fi
    have avahi-daemon && ENABLE+=(avahi-daemon)
    systemctl enable "${ENABLE[@]}" >/dev/null 2>&1 || warn "не все службы включились"
    systemctl restart playerok-hub || warn "панель не запустилась — смотрите: journalctl -u playerok-hub"
    if [ "$INSTALL_BOT" -eq 1 ]; then
        systemctl restart playerokuniversal || warn "бот не запустился (нужен токен?) — journalctl -u playerokuniversal"
    fi
    ok "Службы включены и запущены"
else
    warn "Службы не включены ($([ -n "$ROOT" ] && echo 'тестовый корень' || echo 'systemd недоступен или --no-services'))"
fi

# ── итог ────────────────────────────────────────────────────
DEVICE_ID=""
if [ -x "$BIN_DIR/playerok-device-id" ] && [ -z "$ROOT" ]; then
    DEVICE_ID="$("$BIN_DIR/playerok-device-id" 2>/dev/null || true)"
fi

IP=""
if [ -z "$ROOT" ]; then
    IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
fi
URL="http://${IP:-<IP>}"
[ "$PORT" != "80" ] && URL="$URL:$PORT"
URL="$URL/"

echo ""
echo -e "  ${G}${B}Готово!${N}  Playerok OS ${VERSION} · $PLATFORM_NAME"
echo -e "  Панель:        ${B}$URL${N}"
echo -e "  Пароль:        ${B}$PASSWORD${N}"
echo -e "  Номер устройства: ${DEVICE_ID:-—}"
echo -e "  Конфиги:       $CFG_DIR"
[ -n "$IP" ] && echo -e "  mDNS:          http://$(hostname).local/  (если установлен avahi)"
if [ "$PASSWORD_REUSED" -eq 1 ]; then
    echo -e "  ${M}Пароль взят из прежней установки (передайте --password, чтобы сменить).${N}"
fi
if [ "$PASSWORD_GENERATED" -eq 1 ]; then
    echo ""
    echo -e "  ${Y}Пароль сгенерирован автоматически — сохраните его.${N}"
fi
echo ""
echo -e "  ${M}Дальше: откройте панель → вкладка «Бот» (токен Telegram) → вкладка «Плагины».${N}"
echo ""
