"""Smoke-test the hub API without a Raspberry Pi. Not shipped in the image."""
import os
import pathlib
import sys
import tempfile

cfg = tempfile.mkdtemp(prefix="plhub-")
os.environ["PLAYEROK_HUB_CFG"] = cfg
os.environ["PLAYEROK_IDENTITY_DIR"] = os.path.join(cfg, "device")
os.environ["PLAYEROK_PLUGINS_DIR"] = os.path.join(cfg, "plugins")
pathlib.Path(cfg, "pass").write_text("testpass123\n", encoding="utf-8")
pathlib.Path(cfg, "secret").write_text("s" * 64 + "\n", encoding="utf-8")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

client = TestClient(app.app)

r = client.post("/api/login", json={"password": "wrong"})
assert r.status_code == 401, r.status_code
print("login wrong ->", r.status_code)

r = client.post("/api/login", json={"password": "testpass123"})
assert r.status_code == 200, (r.status_code, r.text)
print("login ok ->", r.status_code)

r = client.get("/api/status")
assert r.status_code == 200, r.text
data = r.json()
print("status ->", r.status_code, "host:", data["hostname"], "bot:", data["bot"]["state"],
      "wifi:", data["wifi"]["ssid"] or "(none)")

r = client.get("/api/bot")
print("bot ->", r.status_code, r.json())

r = client.get("/api/device")
assert r.status_code == 200, r.text
print("device ->", r.status_code, r.json())

r = client.get("/api/plugins")
assert r.status_code == 200, r.text
print("plugins ->", r.status_code, r.json())

r = client.get("/")
print("index ->", r.status_code, len(r.text))
r = client.get("/static/app.js")
print("app.js ->", r.status_code, len(r.text))
r = client.get("/static/vendor/xterm.js")
print("xterm ->", r.status_code, len(r.text))

r = client.post("/api/bot/action", json={"action": "start"})
print("start without token ->", r.status_code, r.text[:120])

r = client.get("/api/bot/logs?n=20")
print("logs ->", r.status_code, len(r.json().get("logs", "")))

r = client.post("/api/system/reboot")
print("reboot(unexpected success) ->", r.status_code)

r = client.post("/api/wifi/connect", json={"ssid": ""})
print("empty ssid ->", r.status_code)

r = client.get("/api/status")  # still authed
print("still authed ->", r.status_code)

r = client.post("/api/logout")
print("logout ->", r.status_code)
r = client.get("/api/status")
print("after logout ->", r.status_code)
assert r.status_code == 401

print("SELFTEST_OK")
