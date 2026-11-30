#!/bin/bash
# Обёртка запуска Playerok Universal.
# Если токен Telegram не задан — выходим с кодом 0 (systemd не будет перезапускать).
export PYTHONUNBUFFERED=1
export TERM=xterm-256color

BOT_DIR=/root/playerokuniversal
PY="$BOT_DIR/venv/bin/python"
CONFIG="$BOT_DIR/bot_settings/config.json"

cd "$BOT_DIR" || exit 1

if [ ! -x "$PY" ]; then
    echo "Playerok: окружение не найдено ($PY)"
    exit 0
fi

if ! "$PY" - "$CONFIG" <<'PYCHECK' 2>/dev/null
import json, sys
try:
    cfg = json.load(open(sys.argv[1], encoding="utf-8"))
    sys.exit(0 if str(cfg.get("telegram", {}).get("api", {}).get("token", "")).strip() else 1)
except Exception:
    sys.exit(1)
PYCHECK
then
    echo "Playerok: бот не настроен (нет токена Telegram). Откройте веб-панель."
    exit 0
fi

exec "$PY" - <<'PYEOF'
import colorama.ansitowin32 as _a32

class _FakeWinTerm:
    def set_title(self, t): pass
    def set_cursor_position(self, *a, **k): pass
    def set_foreground(self, *a, **k): pass
    def set_background(self, *a, **k): pass
    def reset_all(self, *a, **k): pass
    def style(self, *a, **k): pass

_a32.winterm = _FakeWinTerm()
import colorama
colorama.init()
import runpy, sys
sys.argv = ['/root/playerokuniversal/bot.py']
runpy.run_path('/root/playerokuniversal/bot.py', run_name='__main__')
PYEOF
