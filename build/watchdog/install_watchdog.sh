#!/usr/bin/env bash
# ──────────────────────────────────────────────────────────────────────────
#  Сторож для Playerok Universal (версия 2) — Telegram-бот, который следит
#  за ботом и за самой Raspberry Pi.
#
#  Установка / обновление (БЕЗ sudo):  bash install_watchdog.sh
#
#  Установка без вопросов:
#     bash install_watchdog.sh --make-conf   → создаст watchdog.conf, заполни его
#     bash install_watchdog.sh               → найдёт watchdog.conf и всё настроит сам
#  Сохранить текущие настройки для переустановки:  bash install_watchdog.sh --save-conf
#  Удалить сторожа:                                bash install_watchdog.sh --uninstall
# ──────────────────────────────────────────────────────────────────────────
set -Eeuo pipefail

INSTALL_DIR="/opt/playerok-watchdog"
CONF="/etc/playerok-watchdog/config.json"
UNIT="playerok-watchdog"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

G=$'\033[1;32m'; Y=$'\033[1;33m'; R=$'\033[1;31m'; N=$'\033[0m'
say()  { echo -e "${G}==>${N} $*"; }
warn() { echo -e "${Y}!!${N}  $*"; }
die()  { echo -e "${R}ОШИБКА:${N} $*" >&2; exit 1; }
trap 'die "что-то пошло не так на строке $LINENO. Скопируй текст выше и покажи его мне."' ERR

[ "$(id -u)" -ne 0 ] || die "Запусти БЕЗ sudo:  bash $0   (sudo скрипт попросит сам)"

# ── создать шаблон watchdog.conf ──────────────────────────────────────────
if [ "${1:-}" = "--make-conf" ]; then
    T="$SCRIPT_DIR/watchdog.conf"
    [ ! -e "$T" ] || die "Файл уже существует: $T"
    ( umask 077
      cat > "$T" <<'CONF_EOF'
# Настройки сторожа. Заполни и положи рядом с install_watchdog.sh —
# тогда установщик ничего не будет спрашивать.
# Внутри токен бота: никому не показывай и не отправляй.

# Токен нового бота из @BotFather (обязательно)
BOT_TOKEN=

# Твой Telegram ID. Можно не заполнять: тогда напиши боту любое сообщение,
# и установщик сам тебя запомнит.
ADMIN_CHAT_ID=

# Адрес Cloudflare Worker, если Telegram заблокирован. Иначе оставь пустым.
API_URL=

# Имя службы основного бота
SERVICE=playerok-universal

# Необязательно: ссылка-пинг с healthchecks.io
PING_URL=

# Час ежедневного отчёта по времени Pi (0-23), -1 — не присылать
DAILY_REPORT_HOUR=9

# Необязательно: часовой пояс Pi, например Asia/Novosibirsk или Europe/Moscow
TIMEZONE=
CONF_EOF
    )
    say "Создан файл: $T"
    echo "   Впиши BOT_TOKEN и запусти установщик снова: bash $0"
    exit 0
fi

command -v sudo >/dev/null      || die "Не найден sudo."
command -v systemctl >/dev/null || die "Не найден systemd."
sudo -v

# ── удаление ──────────────────────────────────────────────────────────────
if [ "${1:-}" = "--uninstall" ]; then
    say "Удаляю сторожа…"
    sudo systemctl disable --now "$UNIT" 2>/dev/null || true
    sudo rm -rf "$INSTALL_DIR" /etc/playerok-watchdog "/etc/systemd/system/${UNIT}.service"
    sudo systemctl daemon-reload
    say "Готово. Бот @…-сторож в Telegram можно удалить через @BotFather (/deletebot)."
    exit 0
fi

command -v python3 >/dev/null || die "Не найден python3 (sudo apt install python3)."
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' \
    || die "Нужен Python 3.8 или новее."

# ── сохранить настройки в watchdog.conf ───────────────────────────────────
if [ "${1:-}" = "--save-conf" ]; then
    [ -f "$CONF" ] || die "Сторож ещё не настроен — сначала запусти установщик без параметров."
    [ -f "$INSTALL_DIR/watchdog.py" ] || die "Сторож не установлен."
    OUT="$SCRIPT_DIR/watchdog.conf"
    sudo python3 "$INSTALL_DIR/watchdog.py" --export-conf "$OUT"
    sudo chown "$(id -un):$(id -gn)" "$OUT"
    warn "В файле $OUT лежит токен бота — никому его не показывай и не отправляй."
    echo "   Теперь установщик с этим файлом рядом настроит всё без вопросов."
    exit 0
fi

if ! systemctl cat playerok-universal >/dev/null 2>&1; then
    warn "Служба playerok-universal не найдена. Сначала установи бота скриптом setup_playerok_pi.sh."
    warn "Если у службы другое имя — оно указывается в настройке."
fi

say "Копирую сторожа в $INSTALL_DIR…"
sudo mkdir -p "$INSTALL_DIR"
sudo tee "$INSTALL_DIR/watchdog.py" >/dev/null <<'PYEOF'
#!/usr/bin/env python3
"""
Сторож для Playerok Universal на Raspberry Pi и ПК (версия 2).

Следит за службой бота и за самим устройством (Raspberry Pi или компьютер),
пишет в Telegram, если что-то не так.
Только стандартная библиотека Python, ничего ставить не нужно.

  python3 watchdog.py --setup                    первичная настройка (спросит токен и т.д.)
  python3 watchdog.py --setup --from-conf FILE   настройка без вопросов из watchdog.conf
  python3 watchdog.py --export-conf FILE         сохранить текущие настройки в watchdog.conf
  python3 watchdog.py --once                     одна проверка, результат в консоль
  python3 watchdog.py                            обычная работа (запускается службой systemd)
"""
import argparse
import collections
import glob
import html
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

# Единый источник сведений о железе (Raspberry Pi / ПК / ВМ).
# На Pi-образе лежит в /opt/playerok-hub/platform_info.py; если модуля нет —
# работаем по старым путям (/proc/device-tree/model, vcgencmd, thermal_zone0).
try:
    sys.path.insert(0, "/opt/playerok-hub")
    import platform_info as plat
except Exception:  # noqa: BLE001 — модуль необязателен
    plat = None

VERSION = "2.1"
CONFIG_PATH = os.environ.get("WATCHDOG_CONFIG", "/etc/playerok-watchdog/config.json")
LAST_MSG_PATH = os.environ.get("WATCHDOG_LAST_MSG", "/etc/playerok-watchdog/last_message")
TUNNEL_URL_FILE = os.environ.get("PLAYEROK_TUNNEL_FILE", "/etc/playerok-tunnel.url")
TUNNEL_SERVICE = "playerok-cloudflared"

DEFAULTS = {
    "bot_token": "",
    "admin_chat_id": 0,
    "api_base": "https://api.telegram.org",
    "service": "playerok-universal",
    "check_interval": 30,             # как часто проверять, секунды
    "fails_before_alert": 2,          # сколько плохих проверок подряд до тревоги
    "auto_restart": True,             # перезапускать бота самому, если он упал/завис
    "max_auto_restarts_per_hour": 3,  # защита от бесконечных перезапусков
    "stale_log_minutes": 0,           # >0: считать бота зависшим, если в логах тишина N минут
    "ping_url": "",                   # необязательно: healthchecks.io (следит за самой Pi)
    # --- новое в версии 2 ---
    "temp_alert_c": 75,               # тревога, если процессор горячее (°C); 0 = выключено
    "disk_alert_free_pct": 10,        # тревога, если на карте свободно меньше (%); 0 = выключено
    "ram_alert_free_mb": 60,          # тревога, если свободной памяти меньше (МБ); 0 = выключено
    "alert_cooldown_min": 60,         # не повторять одну и ту же тревогу чаще, чем раз в N минут
    "log_watch": True,                # следить за ошибками в логах бота
    "log_keywords": ["Traceback", "Exception", "CRITICAL", "ERROR", "Ошибка", "ОШИБКА"],
    "log_alert_cooldown_min": 10,     # не присылать сводку ошибок чаще, чем раз в N минут
    "daily_report_hour": 9,           # час ежедневного отчёта по времени Pi; -1 = выключить
    "net_outage_min_sec": 120,        # сообщать о пропавшем интернете, если он был недоступен дольше (сек)
}
CFG = dict(DEFAULTS)

USER_AGENT = "Mozilla/5.0 (X11; Linux %s) playerok-watchdog/2.0" % (platform.machine() or "unknown")
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def is_pi():
    """True, если устройство — Raspberry Pi (нужно только для эмодзи 🍓/🖥)."""
    if plat is not None:
        try:
            return bool(plat.is_raspberry_pi())
        except Exception:
            pass
    return os.path.exists("/proc/device-tree/model")


def device_name():
    """Человекочитаемое имя устройства для сообщений: «Raspberry Pi 4 Model B», «Компьютер (amd64)»."""
    if plat is not None:
        try:
            return plat.name() or "Устройство"
        except Exception:
            pass
    return "Raspberry Pi" if os.path.exists("/proc/device-tree/model") else "Компьютер"


HELP = (
    "<b>Сторож бота v%s</b>\n"
    "/menu — меню с кнопками\n"
    "/status — состояние бота и устройства\n"
    "/log — последние строки логов (<code>/log 50</code> — сколько строк)\n"
    "/errors — последние ошибки из логов бота\n"
    "/restart — перезапустить бота\n"
    "/bot_stop, /bot_start — остановить / запустить бота (со слежением)\n"
    "/ping — проверка связи: Telegram, Playerok, интернет\n"
    "/ip — адрес устройства в сети и сила Wi-Fi\n"
    "/site — активный адрес панели (как /go)\n"
    "/reboot — перезагрузить устройство (спросит подтверждение)\n"
    "/report — отчёт прямо сейчас\n"
    "/pause, /resume — пауза слежения\n\n"
    "Сам напишу, если бот упал, завис или перезапустился, в его логах появились ошибки, "
    "устройство перегрелось, кончается место или память, не хватает питания, пропадал интернет."
) % VERSION


def log(*args):
    print(*args, flush=True)


def esc(x):
    return html.escape(str(x), quote=False)


# ── конфиг ────────────────────────────────────────────────────────────────
def load_config():
    with open(CONFIG_PATH, encoding="utf-8") as f:
        CFG.update(json.load(f))
    CFG["api_base"] = norm_api(CFG.get("api_base"))


def save_config():
    os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
    tmp = CONFIG_PATH + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(CFG, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CONFIG_PATH)


def norm_api(url):
    url = (url or "").strip().rstrip("/")
    if not url:
        return DEFAULTS["api_base"]
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    return url


def read_conf(path):
    """Читает watchdog.conf (строки KEY=VALUE, комментарии после # игнорируются)."""
    out = {}
    with open(path, encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            v = re.split(r"\s+#", v, maxsplit=1)[0].strip().strip('"').strip("'")
            out[k.strip().upper()] = v
    return out


# ── Telegram ──────────────────────────────────────────────────────────────
def tg(method, params=None, timeout=35):
    url = "%s/bot%s/%s" % (CFG["api_base"], CFG["bot_token"], method)
    req = urllib.request.Request(
        url,
        data=json.dumps(params or {}).encode(),
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read().decode("utf-8", "replace"))
            desc = body.get("description") or str(e)
        except Exception:
            desc = str(e)
        raise RuntimeError(desc)
    if not data.get("ok"):
        raise RuntimeError(data.get("description", "ошибка Telegram API"))
    return data["result"]


outbox = []
outbox_lock = threading.Lock()
send_lock = threading.Lock()


def last_message_id():
    try:
        with open(LAST_MSG_PATH, encoding="utf-8") as f:
            return int(f.read().strip() or 0)
    except (OSError, ValueError):
        return 0


def save_last_message(mid):
    try:
        fd = os.open(LAST_MSG_PATH, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(str(int(mid)))
    except (OSError, ValueError):
        pass


def delete_last_message():
    """Удалить предыдущее сообщение сторожа, чтобы в чате оставалось только последнее."""
    mid = last_message_id()
    if not mid:
        return
    try:
        tg("deleteMessage", {"chat_id": CFG["admin_chat_id"], "message_id": mid}, timeout=10)
    except Exception as e:
        if "not found" not in str(e).lower():
            log("[delete] %s" % e)
    save_last_message(0)


def send(text, queue=True, markup=None):
    """Отправить сообщение админу. Если Telegram недоступен — сохранить и доставить позже."""
    payload = {
        "chat_id": CFG["admin_chat_id"],
        "text": text[:4000],
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if markup:
        payload["reply_markup"] = markup
    with send_lock:
        delete_last_message()
        for attempt in range(3):
            try:
                res = tg("sendMessage", payload, timeout=20)
                mid = (res or {}).get("message_id")
                if mid:
                    save_last_message(mid)
                return True
            except Exception as e:
                log("[send] попытка %d: %s" % (attempt + 1, e))
                time.sleep(2 * (attempt + 1))
    if queue:
        with outbox_lock:
            outbox.append(text)
            del outbox[:-20]
    return False


def answer_callback(cb_id, text=None):
    try:
        tg("answerCallbackQuery", {"callback_query_id": cb_id, **({"text": text} if text else {})}, timeout=10)
    except Exception as e:
        log("[callback] %s" % e)


def flush_outbox():
    with outbox_lock:
        items = outbox[:]
        outbox.clear()
    for i, text in enumerate(items):
        if not send("⏳ <i>(доставлено с опозданием)</i>\n" + text, queue=False):
            with outbox_lock:
                outbox[:0] = items[i:]
            return


# ── системные проверки ────────────────────────────────────────────────────
def sh(cmd, timeout=15):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout or "").strip()
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return 127, ""


def svc_state():
    _, out = sh(["systemctl", "is-active", CFG["service"]])
    return out or "unknown"


def svc_prop(name):
    rc, out = sh(["systemctl", "show", CFG["service"], "-p", name, "--value"])
    return out if rc == 0 else None


def get_restarts():
    v = svc_prop("NRestarts")
    return int(v) if v and v.isdigit() else None


def svc_uptime_sec():
    mono = svc_prop("ActiveEnterTimestampMonotonic")
    try:
        with open("/proc/uptime") as f:
            up = float(f.read().split()[0])
        if mono and mono.isdigit() and int(mono) > 0:
            return max(0.0, up - int(mono) / 1e6)
    except OSError:
        pass
    return None


def pi_uptime_sec():
    try:
        with open("/proc/uptime") as f:
            return float(f.read().split()[0])
    except (OSError, ValueError):
        return None


def svc_rss_mb():
    pid = svc_prop("MainPID")
    if pid and pid.isdigit() and int(pid) > 0:
        try:
            with open("/proc/%s/status" % pid) as f:
                for line in f:
                    if line.startswith("VmRSS:"):
                        return int(line.split()[1]) / 1024
        except OSError:
            pass
    return None


def last_log_age():
    rc, out = sh(["journalctl", "-u", CFG["service"], "-n", "1",
                  "-o", "short-unix", "--no-pager"])
    if rc != 0 or not out:
        return None
    try:
        return time.time() - float(out.splitlines()[-1].split(" ", 1)[0])
    except ValueError:
        return None


def cpu_temp():
    """Температура процессора (°C) или None, если датчика нет."""
    if plat is not None:
        try:
            return plat.temperature()
        except Exception:
            pass
    # Запасной путь без platform_info: thermal_zone* (любой), затем hwmon.
    for path in sorted(glob.glob("/sys/class/thermal/thermal_zone*/temp")):
        try:
            with open(path) as f:
                return int(f.read().strip()) / 1000
        except (OSError, ValueError):
            continue
    for path in sorted(glob.glob("/sys/class/hwmon/hwmon*/temp*_input")):
        try:
            with open(path) as f:
                value = int(f.read().strip()) / 1000
        except (OSError, ValueError):
            continue
        if -40 < value < 150:
            return value
    return None


def mem_available_mb():
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) / 1024
    except (OSError, ValueError):
        pass
    return None


def disk_free_pct():
    try:
        du = shutil.disk_usage("/")
        return du.free * 100.0 / du.total, du.free / 1024 ** 3
    except OSError:
        return None


def throttled_raw():
    """Флаги питания/перегрева (только Raspberry Pi, vcgencmd get_throttled) или None, если команды нет."""
    if plat is not None:
        try:
            if not plat.has_vcgencmd():
                return None
        except Exception:
            pass
    rc, out = sh(["vcgencmd", "get_throttled"])
    if rc != 0 or "=" not in out:
        return None
    try:
        return int(out.split("=", 1)[1].strip(), 16)
    except ValueError:
        return None


def power_text(raw):
    if raw is None:
        return None
    now, past = [], []
    if raw & 0x1:
        now.append("не хватает питания")
    if raw & 0x4:
        now.append("снижена частота")
    if raw & 0x8:
        now.append("перегрев")
    if raw & 0x10000:
        past.append("были просадки питания")
    if raw & 0x40000:
        past.append("снижалась частота")
    if raw & 0x80000:
        past.append("был перегрев")
    if now:
        return "⚠️ СЕЙЧАС: " + ", ".join(now)
    if past:
        return "ℹ️ с запуска " + ", ".join(past)
    return "в порядке"


def tcp_ms(host, port=443, timeout=4):
    """Время установки TCP-соединения в мс или None, если не вышло."""
    t0 = time.time()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return max(1, int((time.time() - t0) * 1000))
    except OSError:
        return None


def api_host_port():
    u = urllib.parse.urlparse(CFG["api_base"])
    return u.hostname or "api.telegram.org", u.port or (443 if u.scheme == "https" else 80)


def net_ok():
    for host in ("1.1.1.1", "8.8.8.8"):
        if tcp_ms(host) is not None:
            return True
    h, p = api_host_port()
    return tcp_ms(h, p) is not None


def wifi_info():
    try:
        ifaces = [d for d in os.listdir("/sys/class/net")
                  if os.path.isdir("/sys/class/net/%s/wireless" % d)]
    except OSError:
        return None
    for ifc in ifaces:
        rc, out = sh(["iw", "dev", ifc, "link"])
        if rc == 0 and "SSID" in out:
            ssid = re.search(r"SSID:\s*(.+)", out)
            sig = re.search(r"signal:\s*(-?\d+)", out)
            return (ssid.group(1).strip() if ssid else "?", int(sig.group(1)) if sig else None)
    return None


def fmt_dur(sec):
    sec = int(sec)
    d, r = divmod(sec, 86400)
    h, r = divmod(r, 3600)
    m, s = divmod(r, 60)
    if d:
        return "%d д %d ч" % (d, h)
    if h:
        return "%d ч %d мин" % (h, m)
    if m:
        return "%d мин %d с" % (m, s)
    return "%d с" % s


def restart_service():
    rc, out = sh(["systemctl", "restart", CFG["service"]], timeout=90)
    return rc == 0, out


def ping():
    url = CFG.get("ping_url")
    if url:
        try:
            urllib.request.urlopen(
                urllib.request.Request(url, headers={"User-Agent": USER_AGENT}),
                timeout=10).read()
        except Exception as e:
            log("[ping] %s" % e)


# ── тексты для команд ─────────────────────────────────────────────────────
def status_text(mon=None):
    st = svc_state()
    lines = ["%s <b>%s</b>: %s" % ("🟢" if st == "active" else "🔴",
                                   esc(CFG["service"]), esc(st))]
    up = svc_uptime_sec()
    if up is not None and st == "active":
        lines.append("⏱ бот работает: " + fmt_dur(up))
    n = get_restarts()
    if n is not None:
        lines.append("🔁 автоперезапусков: %d" % n)
    rss = svc_rss_mb()
    if rss is not None:
        lines.append("🧠 память бота: %.0f МБ" % rss)
    age = last_log_age()
    if age is not None:
        lines.append("📝 последний лог: %s назад" % fmt_dur(age))
    lines.append("")
    lines.append(("🍓 " if is_pi() else "🖥 ") + "<b>%s</b>" % esc(device_name()))
    pu = pi_uptime_sec()
    if pu is not None:
        lines.append("⏱ работает без перезагрузки: " + fmt_dur(pu))
    t = cpu_temp()
    if t is not None:
        lines.append("🌡 процессор: %.0f °C" % t)
    m = mem_available_mb()
    if m is not None:
        lines.append("💾 свободно RAM: %.0f МБ" % m)
    d = disk_free_pct()
    if d is not None:
        lines.append("💽 свободно на карте: %.1f ГБ (%.0f%%)" % (d[1], d[0]))
    try:
        lines.append("📈 нагрузка: %.2f" % os.getloadavg()[0])
    except OSError:
        pass
    p = power_text(throttled_raw())
    if p:
        lines.append("🔌 питание: " + p)
    w = wifi_info()
    if w:
        lines.append("📶 Wi-Fi: %s%s" % (esc(w[0]), (", %d дБм" % w[1]) if w[1] is not None else ""))
    if mon is not None and mon.paused.is_set():
        lines.append("\n⏸ слежение на паузе (/resume)")
    return "\n".join(lines)


def log_text(n=25):
    n = max(1, min(int(n), 120))
    _, out = sh(["journalctl", "-u", CFG["service"], "-n", str(n),
                 "--no-pager", "-o", "cat"])
    out = ANSI.sub("", out)
    if not out:
        return "Логов пока нет."
    if len(out) > 3500:
        out = "…" + out[-3500:]
    return "<pre>" + html.escape(out) + "</pre>"


def is_error_line(line):
    return any(k in line for k in CFG["log_keywords"])


def errors_text(limit=10):
    _, out = sh(["journalctl", "-u", CFG["service"], "-n", "500", "--no-pager", "-o", "cat"], timeout=20)
    lines = [ANSI.sub("", l).strip() for l in out.splitlines() if is_error_line(l)]
    if not lines:
        return "✅ Ошибок в последних 500 строках логов нет."
    body = "\n".join(l[:220] for l in lines[-limit:])
    return "🐞 Последние ошибки (%d из %d):\n<pre>%s</pre>" % (min(limit, len(lines)), len(lines), html.escape(body[-3300:]))


def ping_text():
    h, p = api_host_port()
    targets = [("Telegram API", h, p), ("Playerok", "playerok.com", 443),
               ("Cloudflare", "1.1.1.1", 443), ("Google", "8.8.8.8", 443)]
    lines = ["🌐 <b>Проверка связи</b>"]
    for name, host, port in targets:
        ms = tcp_ms(host, port)
        lines.append("%s %s — %s" % ("🟢" if ms is not None else "🔴", esc(name),
                                     ("%d мс" % ms) if ms is not None else "нет ответа"))
    return "\n".join(lines)


def ip_text():
    _, out = sh(["hostname", "-I"])
    ips = out.split()
    lines = ["🌐 <b>Сеть</b>", "IP в домашней сети: " + (esc(", ".join(ips[:3])) if ips else "нет")]
    w = wifi_info()
    if w:
        lines.append("📶 Wi-Fi: %s%s" % (esc(w[0]), (", сигнал %d дБм" % w[1]) if w[1] is not None else ""))
    return "\n".join(lines)


def tunnel_url():
    """Актуальный внешний адрес панели (как /go): файл туннеля или журнал cloudflared."""
    url = ""
    try:
        with open(TUNNEL_URL_FILE, encoding="utf-8") as f:
            url = f.read().strip()
    except OSError:
        pass
    if not url.startswith("https://"):
        rc, out = sh(["journalctl", "-u", TUNNEL_SERVICE, "--no-pager", "-n", "300"], timeout=10)
        found = re.findall(r"https://[a-z0-9-]+\.trycloudflare\.com", out or "")
        url = found[-1] if found else ""
    return url if re.fullmatch(r"https://[A-Za-z0-9.\-]+", url) else ""


def site_text():
    url = tunnel_url()
    _, out = sh(["hostname", "-I"])
    ip = (out.split() or [""])[0]
    lines = ["🌐 <b>Активный адрес панели</b>"]
    lines.append("Снаружи: " + esc(url) if url else "Снаружи: туннель не запущен")
    if ip:
        lines.append("Локально: " + esc("http://" + ip))
        lines.append("Страница адреса: " + esc("http://" + ip + "/go"))
    return "\n".join(lines)


def report_text(mon=None):
    return "📅 <b>Ежедневный отчёт</b>\n\n" + status_text(mon)


def menu_markup(mon=None):
    paused = bool(mon is not None and mon.paused.is_set())
    return {"inline_keyboard": [
        [{"text": "📊 Статус", "callback_data": "st"}, {"text": "📝 Логи", "callback_data": "log"}],
        [{"text": "🔄 Перезапуск бота", "callback_data": "rs"}, {"text": "🐞 Ошибки", "callback_data": "err"}],
        [{"text": "🌐 Проверка связи", "callback_data": "net"},
         {"text": "▶️ Продолжить слежение" if paused else "⏸ Пауза", "callback_data": "pz"}],
        [{"text": "🌐 Адрес панели", "callback_data": "site"}],
        [{"text": "🔁 Перезагрузить устройство", "callback_data": "rb"}],
    ]}


def confirm_markup():
    return {"inline_keyboard": [[{"text": "✅ Да, перезагрузить", "callback_data": "rby"},
                                 {"text": "❌ Отмена", "callback_data": "rbn"}]]}


# ── мониторинг ────────────────────────────────────────────────────────────
class Monitor:
    def __init__(self):
        self.paused = threading.Event()
        self.fails = 0
        self.alerted = False
        self.down_since = None
        self.restart_times = []
        self.limit_notified = False
        self.last_restarts = get_restarts()
        self.last_restart_alert = 0.0
        # версия 2
        self.last_alert = {}
        self.uv_past_reported = False
        self.net_down_since = None
        self.log_since = time.time()
        self.seen_lines = collections.deque(maxlen=300)
        self.pending_errors = []
        self.last_log_alert = 0.0
        self.last_report_day = None

    # --- служба бота ---
    def classify(self):
        st = svc_state()
        if st == "active":
            minutes = CFG["stale_log_minutes"]
            if minutes > 0:
                age = last_log_age()
                if age is not None and age > minutes * 60:
                    return "stale", "в логах тишина %d мин — похоже, бот завис" % (age // 60)
            return "ok", ""
        if st == "inactive":
            return "stopped", "служба остановлена (inactive) — возможно, ты остановил её вручную"
        if st == "failed":
            return "failed", "служба упала (failed)"
        return "bad", "состояние службы: " + st

    def can_auto_restart(self):
        now = time.time()
        self.restart_times = [t for t in self.restart_times if now - t < 3600]
        return len(self.restart_times) < CFG["max_auto_restarts_per_hour"]

    def check_service(self, now):
        kind, reason = self.classify()

        if kind == "ok":
            if self.alerted:
                down = fmt_dur(now - self.down_since) if self.down_since else "?"
                send("✅ <b>Бот снова работает.</b> Простой: " + down)
            self.fails = 0
            self.alerted = False
            self.down_since = None
            self.limit_notified = False
            n = get_restarts()
            if n is not None:
                if (self.last_restarts is not None and n > self.last_restarts
                        and now - self.last_restart_alert > 300):
                    send("⚠️ Бот перезапустился сам (упал или обновился). "
                         "Автоперезапусков с запуска: %d" % n)
                    self.last_restart_alert = now
                self.last_restarts = n
            return

        if self.down_since is None:
            self.down_since = now
        self.fails += 1
        if self.fails < CFG["fails_before_alert"]:
            return

        if not self.alerted:
            send("🔴 <b>Бот не работает</b>\n" + esc(reason))
            self.alerted = True

        if kind != "stopped" and CFG["auto_restart"]:
            if self.can_auto_restart():
                self.restart_times.append(now)
                ok, out = restart_service()
                send("🔄 Перезапускаю бота…" if ok
                     else "❌ Не удалось перезапустить: " + esc(out))
                self.fails = 0
            elif not self.limit_notified:
                send("⛔ Лимит автоперезапусков (%d в час) исчерпан. Нужна ручная проверка: /log"
                     % CFG["max_auto_restarts_per_hour"])
                self.limit_notified = True

    # --- здоровье устройства ---
    def cool(self, key, now, minutes=None):
        """True, если тревогу с этим ключом уже можно слать (и запоминает время)."""
        minutes = CFG["alert_cooldown_min"] if minutes is None else minutes
        if now - self.last_alert.get(key, 0) >= minutes * 60:
            self.last_alert[key] = now
            return True
        return False

    def check_health(self, now):
        t = cpu_temp()
        if CFG["temp_alert_c"] and t is not None and t >= CFG["temp_alert_c"] and self.cool("temp", now):
            send("🌡 <b>%s перегревается:</b> %.0f °C (порог %d). Проверь охлаждение и вентиляцию."
                 % (esc(device_name()), t, CFG["temp_alert_c"]))
        d = disk_free_pct()
        if CFG["disk_alert_free_pct"] and d is not None and d[0] < CFG["disk_alert_free_pct"] and self.cool("disk", now):
            send("💽 <b>Мало места на карте:</b> свободно %.1f ГБ (%.0f%%). Почисти логи и ненужные файлы." % (d[1], d[0]))
        m = mem_available_mb()
        if CFG["ram_alert_free_mb"] and m is not None and m < CFG["ram_alert_free_mb"] and self.cool("ram", now):
            send("💾 <b>Мало свободной памяти:</b> %.0f МБ. %s может начать тормозить или перезагрузиться."
                 % (m, esc(device_name())))
        raw = throttled_raw()
        if raw is not None:
            if raw & 0x10000 and not self.uv_past_reported:
                send("⚡ С момента включения были просадки питания. Если %s зависает — смени зарядку или кабель."
                     % esc(device_name()))
                self.uv_past_reported = True

    def check_net(self, now):
        if net_ok():
            if self.net_down_since is not None:
                dur = now - self.net_down_since
                self.net_down_since = None
                if dur >= CFG["net_outage_min_sec"]:
                    send("🌐 <b>Интернет вернулся.</b> Связи не было: " + fmt_dur(dur))
        elif self.net_down_since is None:
            self.net_down_since = now

    def watch_logs(self, now):
        if not CFG["log_watch"]:
            return
        since = self.log_since
        self.log_since = now - 1                # небольшое перекрытие, дубликаты отсекаются ниже
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(since))
        rc, out = sh(["journalctl", "-u", CFG["service"], "--since", stamp,
                      "-o", "cat", "--no-pager"], timeout=20)
        if rc == 0:
            for raw in out.splitlines():
                line = ANSI.sub("", raw).strip()
                if line and is_error_line(line) and line not in self.seen_lines:
                    self.seen_lines.append(line)
                    self.pending_errors.append(line)
            self.pending_errors = self.pending_errors[-50:]
        if self.pending_errors and now - self.last_log_alert >= CFG["log_alert_cooldown_min"] * 60:
            tail = "\n".join(l[:200] for l in self.pending_errors[-5:])
            send("🐞 <b>Ошибки в логах бота: %d</b>\n<pre>%s</pre>\nВсе: /errors" % (
                len(self.pending_errors), html.escape(tail[-1500:])))
            self.pending_errors = []
            self.last_log_alert = now

    def check_report(self, now):
        hour = CFG["daily_report_hour"]
        if hour < 0:
            return
        lt = time.localtime(now)
        day = time.strftime("%Y-%m-%d", lt)
        if lt.tm_hour == hour and self.last_report_day != day:
            self.last_report_day = day
            send(report_text(self))

    # --- один проход ---
    def step(self):
        ping()                      # «я жив» для healthchecks.io, если он настроен
        flush_outbox()
        if self.paused.is_set():
            return
        now = time.time()
        for name, fn in (("service", self.check_service), ("health", self.check_health),
                         ("net", self.check_net), ("logs", self.watch_logs),
                         ("report", self.check_report)):
            try:
                fn(now)
            except Exception as e:          # одна сломанная проверка не должна ронять остальные
                log("[%s] %s" % (name, e))


def monitor_loop(mon):
    send("🟢 Сторож v%s запущен. Слежу за <b>%s</b>.\nМеню: /menu" % (VERSION, esc(CFG["service"])))
    while True:
        try:
            mon.step()
        except Exception as e:
            log("[monitor] %s" % e)
        time.sleep(CFG["check_interval"])


# ── команды и кнопки ──────────────────────────────────────────────────────
COMMANDS = {
    "/start": "help", "/help": "help", "/menu": "menu", "/status": "status", "/log": "log",
    "/errors": "errors", "/restart": "restart", "/bot_stop": "bot_stop", "/bot_start": "bot_start",
    "/ping": "net", "/ip": "ip", "/site": "site", "/go": "site",
    "/reboot": "reboot_ask", "/report": "report",
    "/pause": "pause", "/resume": "resume",
}
CALLBACKS = {
    "st": "status", "log": "log", "rs": "restart", "err": "errors", "net": "net",
    "site": "site",
    "pz": "pause_toggle", "rb": "reboot_ask", "rby": "reboot_yes", "rbn": "reboot_no",
}


def do_action(action, mon, arg=None, msg_date=None):
    if action == "help":
        send(HELP, queue=False, markup=menu_markup(mon))
    elif action == "menu":
        send("Что сделать?", queue=False, markup=menu_markup(mon))
    elif action == "status":
        send(status_text(mon), queue=False, markup=menu_markup(mon))
    elif action == "log":
        n = int(arg) if arg and str(arg).isdigit() else 25
        send(log_text(n), queue=False)
    elif action == "errors":
        send(errors_text(), queue=False)
    elif action == "restart":
        send("🔄 Перезапускаю бота…", queue=False)
        ok, out = restart_service()
        send("✅ Бот перезапущен." if ok else "❌ Ошибка: " + esc(out), queue=False)
    elif action == "bot_stop":
        mon.paused.set()
        rc, out = sh(["systemctl", "stop", CFG["service"]], timeout=60)
        send("⏹ Бот остановлен, слежение на паузе. Запустить: /bot_start" if rc == 0
             else "❌ Не удалось остановить: " + esc(out), queue=False)
    elif action == "bot_start":
        rc, out = sh(["systemctl", "start", CFG["service"]], timeout=60)
        mon.paused.clear()
        mon.fails = 0
        send("▶️ Бот запущен, слежу дальше." if rc == 0
             else "❌ Не удалось запустить: " + esc(out), queue=False)
    elif action == "net":
        send(ping_text(), queue=False)
    elif action == "ip":
        send(ip_text(), queue=False)
    elif action == "site":
        send(site_text(), queue=False, markup=menu_markup(mon))
    elif action == "report":
        send(report_text(mon), queue=False)
    elif action == "pause":
        mon.paused.set()
        send("⏸ Слежение на паузе. Вернуть: /resume", queue=False)
    elif action == "resume":
        mon.paused.clear()
        mon.fails = 0
        send("▶️ Слежу дальше.", queue=False)
    elif action == "pause_toggle":
        do_action("resume" if mon.paused.is_set() else "pause", mon)
    elif action == "reboot_ask":
        send("🔁 <b>Перезагрузить %s?</b>\nБот и сторож запустятся сами примерно через минуту."
             % esc(device_name()),
             queue=False, markup=confirm_markup())
    elif action == "reboot_yes":
        if msg_date and time.time() - msg_date <= 120:
            send("🔁 Перезагружаюсь… вернусь примерно через минуту.", queue=False)
            sh(["systemctl", "reboot"])
        else:
            send("Подтверждение устарело. Повтори /reboot.", queue=False)
    elif action == "reboot_no":
        send("Отменено.", queue=False)
    else:
        send("Не знаю такой команды. /help", queue=False)


def handle_message(msg, mon):
    if msg.get("chat", {}).get("id") != CFG["admin_chat_id"]:
        return                       # чужим не отвечаем
    parts = (msg.get("text") or "").split()
    if not parts:
        return
    cmd = parts[0].split("@")[0].lower()
    do_action(COMMANDS.get(cmd, "unknown"), mon, arg=parts[1] if len(parts) > 1 else None)


def handle_callback(cb, mon):
    from_id = (cb.get("from") or {}).get("id")
    if from_id != CFG["admin_chat_id"]:
        answer_callback(cb.get("id"))
        return
    answer_callback(cb.get("id"))
    action = CALLBACKS.get(cb.get("data"), "unknown")
    do_action(action, mon, msg_date=(cb.get("message") or {}).get("date"))


def run():
    load_config()
    mon = Monitor()
    threading.Thread(target=monitor_loop, args=(mon,), daemon=True).start()
    offset = None
    backoff = 5
    while True:
        try:
            params = {"timeout": 25, "allowed_updates": ["message", "callback_query"]}
            if offset is not None:
                params["offset"] = offset
            updates = tg("getUpdates", params, timeout=35)
            backoff = 5
            for u in updates:
                offset = u["update_id"] + 1
                try:
                    if "message" in u:
                        handle_message(u["message"], mon)
                    elif "callback_query" in u:
                        handle_callback(u["callback_query"], mon)
                except Exception as e:
                    log("[cmd] %s" % e)
        except Exception as e:
            log("[poll] %s" % e)
            time.sleep(backoff)
            backoff = min(backoff * 2, 60)


# ── настройка ─────────────────────────────────────────────────────────────
def wait_for_private_message(seconds=240):
    deadline = time.time() + seconds
    while time.time() < deadline:
        updates = tg("getUpdates", {"timeout": 10, "allowed_updates": ["message"]}, timeout=25)
        for u in reversed(updates):
            m = u.get("message")
            if m and m.get("chat", {}).get("type") == "private":
                tg("getUpdates", {"offset": u["update_id"] + 1, "timeout": 0}, timeout=15)
                return m["chat"]["id"], m["chat"].get("first_name", "")
    return None, ""


def setup(conf_path=None):
    if hasattr(os, "geteuid") and os.geteuid() != 0 and "WATCHDOG_CONFIG" not in os.environ:
        sys.exit("Запусти настройку через sudo.")
    try:
        load_config()                    # сохранить прежние пороги и прочие настройки при перенастройке
    except (OSError, ValueError):
        pass
    auto = conf_path is not None
    conf = read_conf(conf_path) if auto else {}

    if auto:
        print("\n=== Настройка сторожа из %s ===" % conf_path)
        token = conf.get("BOT_TOKEN", "").strip()
        if not token:
            sys.exit("В watchdog.conf не заполнен BOT_TOKEN.")
        api = norm_api(conf.get("API_URL"))
    else:
        print("\n=== Настройка сторожа ===\n")
        print("1) В Telegram открой @BotFather, команда /newbot, создай НОВОГО бота")
        print("   (не того, которым управляется Playerok Universal) и скопируй его токен.\n")
        token = input("Токен бота-сторожа: ").strip()
        print("\n2) Если Telegram у тебя заблокирован, вставь адрес Cloudflare Worker")
        print("   (тот же, что для основного бота). Иначе просто нажми Enter.")
        api = norm_api(input("Адрес Telegram API [Enter = обычный]: "))
    CFG.update(bot_token=token, api_base=api)
    try:
        me = tg("getMe", timeout=25)
    except Exception as e:
        hint = ""
        if "403" in str(e):
            hint = ("\n403 — это ответил сам Cloudflare Worker или Cloudflare перед ним, а не Telegram. "
                    "Проверь, что адрес воркера написан без ошибок и воркер задеплоен (Deploy).")
        sys.exit("Не получилось подключиться к боту: %s\nПроверь токен и адрес API.%s" % (e, hint))
    print("\nБот найден: @%s" % me.get("username"))

    if auto:
        CFG["service"] = conf.get("SERVICE") or DEFAULTS["service"]
        CFG["ping_url"] = conf.get("PING_URL", "")
        hour = conf.get("DAILY_REPORT_HOUR", "")
        if re.fullmatch(r"-?\d{1,2}", hour or ""):
            CFG["daily_report_hour"] = max(-1, min(23, int(hour)))
        cid = conf.get("ADMIN_CHAT_ID", "").strip()
        chat_id, name = (int(cid), "") if cid.lstrip("-").isdigit() else (None, "")
    else:
        svc = input("\nИмя службы основного бота [%s]: " % DEFAULTS["service"]).strip()
        CFG["service"] = svc or DEFAULTS["service"]
        print("\nНеобязательно: ссылка-пинг с healthchecks.io. Если само устройство выключится или пропадёт")
        print("интернет, сторож не сможет написать — а healthchecks напишет за него.")
        CFG["ping_url"] = input("Ping URL [Enter = пропустить]: ").strip()
        chat_id, name = None, ""

    if chat_id is None:
        print("\nТеперь открой @%s в Telegram и отправь ему любое сообщение (например /start)." % me.get("username"))
        print("   Жду до 4 минут…")
        try:
            chat_id, name = wait_for_private_message()
        except Exception as e:
            sys.exit("Ошибка при ожидании сообщения: %s" % e)
        if not chat_id:
            sys.exit("Сообщение не пришло. Запусти настройку ещё раз.")
    CFG["admin_chat_id"] = chat_id
    save_config()
    print("\nПривязано к чату %s%s. Настройки сохранены в %s" %
          (chat_id, " (%s)" % name if name else "", CONFIG_PATH))


def export_conf(path):
    load_config()
    lines = [
        "# Настройки сторожа. Внутри токен — никому не показывай и не отправляй.",
        "# Положи этот файл рядом с install_watchdog.sh — установщик ничего не будет спрашивать.",
        "BOT_TOKEN=%s" % CFG["bot_token"],
        "ADMIN_CHAT_ID=%s" % CFG["admin_chat_id"],
        "API_URL=%s" % ("" if CFG["api_base"] == DEFAULTS["api_base"] else CFG["api_base"]),
        "SERVICE=%s" % CFG["service"],
        "PING_URL=%s" % CFG.get("ping_url", ""),
        "DAILY_REPORT_HOUR=%s" % CFG["daily_report_hour"],
        "",
    ]
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print("Настройки сохранены в %s" % path)


def once():
    load_config()
    mon = Monitor()
    kind, reason = mon.classify()
    print("Результат проверки: %s %s" % (kind, reason))
    print(re.sub(r"<[^>]+>", "", html.unescape(status_text())))


def main():
    p = argparse.ArgumentParser(description="Сторож для Playerok Universal")
    p.add_argument("--setup", action="store_true", help="первичная настройка")
    p.add_argument("--from-conf", metavar="FILE", help="с --setup: взять настройки из watchdog.conf без вопросов")
    p.add_argument("--export-conf", metavar="FILE", help="сохранить текущие настройки в watchdog.conf")
    p.add_argument("--once", action="store_true", help="одна проверка и выход")
    args = p.parse_args()
    if args.export_conf:
        export_conf(args.export_conf)
    elif args.setup:
        setup(args.from_conf)
    elif args.once:
        once()
    else:
        run()


if __name__ == "__main__":
    main()
PYEOF
sudo chmod 755 "$INSTALL_DIR/watchdog.py"

# ── как настраивать: из файла, заново или оставить как есть ──────────────
CONF_FILE=""
for c in "$SCRIPT_DIR/watchdog.conf" "$PWD/watchdog.conf"; do
    if [ -f "$c" ]; then CONF_FILE="$c"; break; fi
done

MODE="ask"
if [ -n "$CONF_FILE" ]; then
    if grep -qE '^[[:space:]]*BOT_TOKEN=[^[:space:]#]' "$CONF_FILE"; then
        MODE="conf"
        say "Найден $CONF_FILE — настраиваю без вопросов."
    else
        warn "В $CONF_FILE не заполнен BOT_TOKEN — перехожу к обычной настройке."
    fi
elif [ -f "$CONF" ]; then
    read -r -p "Настройка уже есть. Настроить заново? [y/N] " a </dev/tty || a="n"
    if [[ "$a" =~ ^[yYдД] ]]; then MODE="ask"; else MODE="keep"; say "Оставляю прежние настройки, обновляю только программу."; fi
fi

case "$MODE" in
    conf)
        sudo systemctl stop "$UNIT" 2>/dev/null || true
        sudo python3 "$INSTALL_DIR/watchdog.py" --setup --from-conf "$CONF_FILE" \
            || die "Настройка не завершилась — прочитай сообщение выше."
        TZ_WANTED="$(sed -n 's/^[[:space:]]*TIMEZONE=\([^[:space:]#]*\).*/\1/p' "$CONF_FILE" | head -n1)"
        if [ -n "$TZ_WANTED" ]; then
            sudo timedatectl set-timezone "$TZ_WANTED" && say "Часовой пояс: $TZ_WANTED" \
                || warn "Не удалось поставить часовой пояс «$TZ_WANTED» (список: timedatectl list-timezones)."
        fi
        ;;
    ask)
        sudo systemctl stop "$UNIT" 2>/dev/null || true   # иначе два getUpdates подерутся
        sudo python3 "$INSTALL_DIR/watchdog.py" --setup </dev/tty \
            || die "Настройка не завершилась — прочитай сообщение выше."
        CUR_TZ="$(timedatectl show -p Timezone --value 2>/dev/null || echo '?')"
        echo
        echo "Часовой пояс Pi сейчас: $CUR_TZ (ежедневный отчёт приходит по времени Pi)."
        read -r -p "Сменить? Например Asia/Novosibirsk или Europe/Moscow (Enter — оставить): " tz </dev/tty || tz=""
        if [ -n "$tz" ]; then
            sudo timedatectl set-timezone "$tz" && say "Часовой пояс: $tz" \
                || warn "Не удалось поставить «$tz» (список: timedatectl list-timezones)."
        fi
        ;;
    keep) ;;
esac

# ── служба systemd ────────────────────────────────────────────────────────
say "Создаю службу $UNIT…"
sudo tee "/etc/systemd/system/${UNIT}.service" >/dev/null <<EOF
[Unit]
Description=Playerok bot watchdog
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
ExecStart=/usr/bin/env python3 -u $INSTALL_DIR/watchdog.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable "$UNIT" >/dev/null 2>&1
sudo systemctl restart "$UNIT"

sleep 3
if systemctl is-active --quiet "$UNIT"; then
    say "ГОТОВО. Сторож работает — в Telegram должно прийти «Сторож запущен». Меню: /menu"
else
    warn "Служба не запустилась. Логи: sudo journalctl -u $UNIT -n 30 --no-pager"
fi
echo
echo "  В Telegram:        /menu  /status  /log  /errors  /ping  /ip  /restart  /reboot  /report"
echo "  Логи сторожа:      sudo journalctl -u $UNIT -f"
echo "  Проверка в консоли: sudo python3 $INSTALL_DIR/watchdog.py --once"
echo "  Переустановка без вопросов: bash $0 --save-conf  (сохранит настройки в watchdog.conf)"
