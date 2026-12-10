"use strict";

const $ = (id) => document.getElementById(id);
const state = { status: null, tab: "overview", term: null, fit: null, ws: null, pollTimer: null, logTimer: null };

function toast(text, kind) {
  const el = $("toast");
  el.textContent = text;
  el.className = "toast show" + (kind ? " " + kind : "");
  clearTimeout(el._t);
  el._t = setTimeout(() => { el.className = "toast"; }, 4200);
}

async function api(path, opts) {
  const res = await fetch(path, {
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  let body = null;
  try { body = await res.json(); } catch (e) { body = null; }
  if (res.status === 401 && !path.startsWith("/api/login") && path !== "/api/password") { showLogin(); throw Object.assign(new Error("Сессия истекла — войдите снова"), { status: 401 }); }
  if (!res.ok) {
    const msg = (body && (body.detail || body.message)) || res.statusText || "Ошибка";
    throw Object.assign(new Error(msg), { status: res.status, body });
  }
  return body;
}

/* ── auth ─────────────────────────────────────────────────────────── */

function showLogin() {
  $("splash").classList.add("hidden");
  $("login").classList.remove("hidden");
  $("app").classList.add("hidden");
  state.authed = false;
  stopPolling();
}

function showApp() {
  $("splash").classList.add("hidden");
  $("login").classList.add("hidden");
  $("app").classList.remove("hidden");
  state.authed = true;
  startPolling();
  requestAnimationFrame(moveInk);
}

$("login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("login-error").textContent = "";
  try {
    await api("/api/login", { method: "POST", body: JSON.stringify({ password: $("login-pass").value }) });
    $("login-pass").value = "";
    showApp();
    await refreshStatus();
    await refreshBot();
  } catch (err) {
    $("login-error").textContent = err.message || "Не удалось войти";
    const lc = $("login-form"); lc.classList.remove("shake"); void lc.offsetWidth; lc.classList.add("shake");
  }
});

$("btn-logout").addEventListener("click", async () => {
  try { await api("/api/logout", { method: "POST" }); } catch (e) {}
  if (state.ws) { try { state.ws.close(); } catch (e) {} state.ws = null; }
  showLogin();
});

/* ── tabs ─────────────────────────────────────────────────────────── */

document.querySelectorAll(".tab").forEach((btn) => {
  btn.addEventListener("click", () => switchTab(btn.dataset.tab));
});

function switchTab(name) {
  state.tab = name;
  document.querySelectorAll(".tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === "tab-" + name));
  moveInk();
  document.body.classList.toggle("on-term", name === "term");
  if (name !== "term") document.body.classList.remove("kbd");
  if (name === "term") {
    setTimeout(() => { initTerminal(); if (state.term && !state.ws) connectTerminal(); fitTerminal(); }, 30);
  } else if (name === "bot") {
    refreshBot();
    refreshLogs();
  } else if (name === "wifi") {
    refreshStatus();
  } else if (name === "files") {
    if (typeof fmLoad === "function") fmLoad(fm.path);
  } else if (name === "code") {
    if (typeof codeInit === "function") codeInit();
  }
}

/* ── status ───────────────────────────────────────────────────────── */

function fmtUptime(sec) {
  if (!sec) return "—";
  const d = Math.floor(sec / 86400), h = Math.floor((sec % 86400) / 3600), m = Math.floor((sec % 3600) / 60);
  if (d) return `${d} д ${h} ч`;
  if (h) return `${h} ч ${m} мин`;
  return `${m} мин`;
}

const RC = 2 * Math.PI * 34;
function gauge(k, pct, text, sub) {
  pct = Math.max(0, Math.min(100, pct || 0));
  $("ov-" + k + "-ring").style.strokeDashoffset = RC * (1 - pct / 100);
  $("g-" + k).dataset.lv = pct > 90 ? "hot" : pct > 70 ? "warn" : "ok";
  $("ov-" + k).textContent = text;
  if (sub != null) $("ov-" + k + "-sub").textContent = sub;
}

function renderStatus(s) {
  state.status = s;
  const w = s.wifi || {};
  const b = s.bot || {};
  const sys = s.system || {};

  $("online-badge").textContent = w.online ? "онлайн" : w.hotspot ? "точка доступа" : "нет сети";
  $("online-badge").className = "badge " + (w.online ? "ok" : "bad");

  $("ov-bot").textContent = b.active ? "работает" : "остановлен";
  $("ov-bot").className = "big " + (b.active ? "good" : "bad");
  $("ov-bot-sub").textContent = b.configured ? "настроен" : "нет токена";

  $("ov-net").textContent = w.online ? "есть" : "нет";
  $("ov-net").className = "big " + (w.online ? "good" : "bad");
  $("ov-net-sub").textContent = w.hotspot ? "точка доступа PlayerokOS" : (w.ssid || "не подключено");
  $("c-bot").classList.toggle("ok", !!b.active); $("c-bot").classList.toggle("bad", !b.active);
  $("c-net").classList.toggle("ok", !!w.online); $("c-net").classList.toggle("bad", !w.online);

  const cpu = sys.cpu_percent ?? 0;
  gauge("cpu", cpu, Math.round(cpu) + "%");

  const mem = sys.mem || { total_mb: 0, used_mb: 0, percent: 0 };
  gauge("mem", mem.percent, Math.round(mem.percent) + "%", mem.used_mb + " / " + mem.total_mb + " МБ");

  const disk = sys.disk || { percent: 0, used_gb: 0, total_gb: 0 };
  gauge("disk", disk.percent, Math.round(disk.percent) + "%", disk.used_gb + " / " + disk.total_gb + " ГБ");

  gauge("temp", sys.temp == null ? 0 : (sys.temp - 30) / 55 * 100, sys.temp == null ? "—" : Math.round(sys.temp) + "°");
  $("ov-uptime").textContent = "включён: " + fmtUptime(s.uptime);

  $("ov-url").textContent = location.origin;
  const tun = s.tunnel || "", tunEl = $("ov-tunnel");
  if (tunEl) {
    if (tun) tunEl.innerHTML = '<a href="' + escapeHtml(tun) + '" target="_blank" rel="noopener">' + escapeHtml(tun) + "</a>";
    else tunEl.textContent = "не запущен";
  }
  $("ov-wifi").textContent = w.hotspot ? "точка доступа PlayerokOS" : (w.ssid || "не подключено");
  $("ov-ip").textContent = w.ip || "—";
  $("ov-host").textContent = s.hostname || "—";
  $("ver").textContent = s.version ? "v" + s.version : "";

  renderWifi(s);
}

function renderWifi(s) {
  const w = (s && s.wifi) || {};
  $("wifi-state").textContent = w.hotspot ? "Точка доступа" : w.connected ? "Подключено" : "Не подключено";
  $("wifi-state").className = "big " + (w.connected || w.hotspot ? "good" : "bad");
  let sub = "";
  if (w.hotspot) sub = "SSID: PlayerokOS · http://10.42.0.1 · пароль: playerok1234";
  else if (w.ssid) sub = "SSID: " + w.ssid + (w.ip ? " · " + w.ip : "");
  else sub = "Нет активного Wi-Fi-подключения";
  $("wifi-sub").textContent = sub;
}

async function refreshStatus() {
  try {
    const s = await api("/api/status");
    renderStatus(s);
  } catch (e) {
    if (e.status !== 401) $("online-badge").textContent = "нет связи";
  }
}

/* ── bot ──────────────────────────────────────────────────────────── */

async function refreshBot() {
  let b;
  try { b = await api("/api/bot"); } catch (e) { return; }
  $("bot-state").textContent = b.active ? "Работает" : "Остановлен";
  $("bot-state").className = "big " + (b.active ? "good" : "bad");
  $("bot-hint").textContent = b.configured
    ? "Токен задан" + (b.token_tail ? " (…" + b.token_tail + ")" : "")
    : "Укажите токен Telegram ниже и сохраните";
  $("bot-autostart").checked = !!b.enabled;
  $("cfg-proxy").value = b.proxy || "";
  $("cfg-api").value = b.custom_api_url || "";
  $("cfg-token").placeholder = b.configured ? "сохранён — введите новый, чтобы заменить" : "например 123456789:AA…";
}

async function refreshLogs() {
  try {
    const r = await api("/api/bot/logs?n=200");
    const pre = $("bot-logs");
    const nearBottom = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 60;
    pre.textContent = r.logs && r.logs.trim() ? r.logs : "Логов пока нет.";
    if (nearBottom) pre.scrollTop = pre.scrollHeight;
  } catch (e) {}
}

async function botAction(action) {
  try {
    await api("/api/bot/action", { method: "POST", body: JSON.stringify({ action }) });
    toast(action === "start" ? "Бот запущен" : action === "stop" ? "Бот остановлен" : "Бот перезапущен", "ok");
  } catch (e) { toast(e.message, "err"); }
  setTimeout(() => { refreshStatus(); refreshBot(); refreshLogs(); }, 700);
}

$("btn-bot-start").addEventListener("click", () => botAction("start"));
$("btn-bot-stop").addEventListener("click", () => botAction("stop"));
$("btn-bot-restart").addEventListener("click", () => botAction("restart"));
$("btn-logs-refresh").addEventListener("click", refreshLogs);

$("bot-autostart").addEventListener("change", async (e) => {
  try {
    await api("/api/bot/enable", { method: "POST", body: JSON.stringify({ enabled: e.target.checked }) });
    toast(e.target.checked ? "Автозапуск включён" : "Автозапуск выключен", "ok");
  } catch (err) { toast(err.message, "err"); }
});

$("btn-save-cfg").addEventListener("click", async () => {
  const payload = { proxy: $("cfg-proxy").value, custom_api_url: $("cfg-api").value };
  const token = $("cfg-token").value.trim();
  if (token) payload.token = token;
  $("cfg-status").textContent = "Сохраняю…";
  try {
    const r = await api("/api/bot/config", { method: "POST", body: JSON.stringify(payload) });
    $("cfg-token").value = "";
    if (r.warning) {
      $("cfg-status").textContent = r.warning;
      toast("Сохранено. " + r.warning, "err");
    } else {
      $("cfg-status").textContent = r.username ? "Сохранено · @" + r.username : "Сохранено";
      toast("Настройки сохранены" + (r.username ? " · @" + r.username : ""), "ok");
    }
  } catch (e) {
    $("cfg-status").textContent = "";
    toast(e.message, "err");
  }
  refreshBot();
});

/* ── wi-fi ────────────────────────────────────────────────────────── */

$("btn-wifi-scan").addEventListener("click", async () => {
  $("wifi-list").innerHTML = '<div class="muted">Сканирую сети…</div>';
  try {
    const r = await api("/api/wifi/scan");
    renderNetworks(r.networks || []);
  } catch (e) {
    $("wifi-list").innerHTML = '<div class="muted">Ошибка сканирования: ' + escapeHtml(e.message) + "</div>";
  }
});

function signalBars(sig) {
  if (sig >= 75) return "▂▄▆█";
  if (sig >= 50) return "▂▄▆";
  if (sig >= 25) return "▂▄";
  return "▂";
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function renderNetworks(list) {
  const box = $("wifi-list");
  if (!list.length) { box.innerHTML = '<div class="muted">Сети не найдены</div>'; return; }
  box.innerHTML = "";
  list.forEach((n, i) => {
    const row = document.createElement("div");
    row.className = "net";
    row.style.setProperty("--i", Math.min(i, 12));
    row.innerHTML =
      '<div><div class="name">' + escapeHtml(n.ssid) + "</div>" +
      '<div class="sig">' + signalBars(n.signal) + " " + n.signal + "%</div></div>" +
      '<div class="sig">' + (n.security && n.security !== "--" ? '<span class="lock">🔒 ' + escapeHtml(n.security) + "</span>" : "открытая") + "</div>";
    row.addEventListener("click", () => {
      $("wifi-form").classList.remove("hidden");
      $("wifi-form-ssid").textContent = n.ssid;
      $("wifi-pass").value = "";
      $("wifi-pass").dataset.ssid = n.ssid;
      $("wifi-pass").dataset.open = n.security && n.security !== "--" ? "" : "1";
      $("wifi-pass").focus();
    });
    box.appendChild(row);
  });
}

$("btn-wifi-connect").addEventListener("click", async () => {
  const ssid = $("wifi-pass").dataset.ssid;
  const password = $("wifi-pass").value;
  if (!ssid) return;
  const btn = $("btn-wifi-connect");
  btn.disabled = true;
  btn.textContent = "Подключаюсь…";
  try {
    await api("/api/wifi/connect", { method: "POST", body: JSON.stringify({ ssid, password }) });
    toast("Подключаюсь к " + ssid + "… Если соединение не появится — вернётся точка доступа PlayerokOS", "ok");
    $("wifi-form").classList.add("hidden");
  } catch (e) {
    toast("Не удалось подключиться: " + e.message, "err");
  }
  btn.disabled = false;
  btn.textContent = "Подключиться";
  setTimeout(refreshStatus, 1200);
});

$("btn-hotspot").addEventListener("click", async () => {
  if (!confirm("Включить точку доступа PlayerokOS?\nПароль: playerok1234\nПанель: http://10.42.0.1")) return;
  try {
    await api("/api/wifi/hotspot", { method: "POST" });
    toast("Точка доступа включена: подключитесь к Wi-Fi PlayerokOS и откройте http://10.42.0.1", "ok");
  } catch (e) { toast(e.message, "err"); }
  setTimeout(refreshStatus, 1500);
});

/* ── system ───────────────────────────────────────────────────────── */

$("btn-pass").addEventListener("click", async () => {
  const oldP = prompt("Текущий пароль:");
  if (oldP == null) return;
  const newP = prompt("Новый пароль (минимум 6 символов):");
  if (!newP) return;
  try {
    await api("/api/password", { method: "POST", body: JSON.stringify({ old: oldP, new: newP }) });
    toast("Пароль изменён", "ok");
  } catch (e) { toast(e.message, "err"); }
});

function systemAction(action, label) {
  if (!confirm(label + "? Устройство будет недоступно, пока не включится снова.")) return;
  api("/api/system/" + action, { method: "POST" })
    .then(() => toast("Команда отправлена…", "ok"))
    .catch((e) => toast(e.message, "err"));
}

$("btn-reboot").addEventListener("click", () => systemAction("reboot", "Перезагрузить устройство"));
$("btn-shutdown").addEventListener("click", () => systemAction("shutdown", "Выключить устройство"));

/* ── terminal ─────────────────────────────────────────────────────── */

function initTerminal() {
  if (state.term) return;
  if (!window.Terminal || !window.FitAddon) {
    $("terminal").innerHTML = '<div class="muted" style="padding:16px">Терминал недоступен: не загрузился xterm.js</div>';
    return;
  }
  const term = new Terminal({
    cursorBlink: true,
    fontSize: matchMedia("(max-width: 760px)").matches ? 13 : 14,
    fontFamily: '"Cascadia Mono", Consolas, "DejaVu Sans Mono", monospace',
    theme: { background: "#070b10", foreground: "#dbe6ef", cursor: "#35d6a4", selectionBackground: "#2a3a4a" },
    scrollback: 4000,
  });
  const fit = new window.FitAddon.FitAddon();
  term.loadAddon(fit);
  term.open($("terminal"));
  state.term = term;
  state.fit = fit;
  fitTerminal();
  term.onData((d) => sendTerm({ t: "i", d: ctrlMap(d) }));
  connectTerminal();
  const refit = () => { if (state.tab === "term") fitTerminal(); };
  if (window.ResizeObserver) new ResizeObserver(refit).observe($("terminal")); else window.addEventListener("resize", refit);
}

function fitTerminal() {
  if (!state.term || !state.fit) return;
  try {
    state.fit.fit();
    sendTerm({ t: "r", c: state.term.cols, r: state.term.rows });
  } catch (e) {}
}

function connectTerminal() {
  if (state.ws) { try { state.ws.close(); } catch (e) {} }
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(proto + "://" + location.host + "/ws/term");
  ws.binaryType = "arraybuffer";
  state.ws = ws;
  ws.onopen = () => { termDot(true); fitTerminal(); };
  ws.onmessage = (ev) => { if (state.term) state.term.write(new Uint8Array(ev.data)); };
  ws.onclose = () => {
    if (state.ws !== ws) return;
    termDot(false);
    if (state.term) state.term.write("\r\n\x1b[31m[соединение закрыто, переподключение…]\x1b[0m\r\n");
    setTimeout(() => { if (state.ws === ws || !state.ws) connectTerminal(); }, 2500);
  };
  ws.onerror = () => {};
}

function sendTerm(obj) {
  if (state.ws && state.ws.readyState === 1) state.ws.send(JSON.stringify(obj));
}

/* ── polling ──────────────────────────────────────────────────────── */

function startPolling() {
  stopPolling();
  state.pollTimer = setInterval(() => {
    refreshStatus();
    if (state.tab === "bot") refreshLogs();
  }, 5000);
}

function stopPolling() {
  if (state.pollTimer) clearInterval(state.pollTimer);
  state.pollTimer = null;
}

/* ── интерфейс: анимации, телефон, экранные клавиши ──────────────── */

function moveInk() {
  const a = document.querySelector("#tabs .tab.active"), ink = $("ink");
  if (!a || !ink) return;
  ink.style.width = a.offsetWidth + "px";
  ink.style.transform = "translateX(" + a.offsetLeft + "px)";
}
window.addEventListener("resize", moveInk);

function termDot(on) { $("term-dot").classList.toggle("on", !!on); }

function ctrlMap(d) {
  if (!state.ctrl || d.length !== 1) return d;
  state.ctrl = false;
  document.querySelector('#term-keys [data-k="ctrl"]').classList.remove("on");
  const c = d.toUpperCase().charCodeAt(0);
  return c >= 64 && c <= 95 ? String.fromCharCode(c - 64) : d;
}

const SEQ = { esc: "\x1b", tab: "\t", cc: "\x03", up: "A", down: "B", right: "C", left: "D" };
$("term-keys").addEventListener("mousedown", (e) => e.preventDefault());
$("term-keys").addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  const k = b.dataset.k;
  if (k === "ctrl") {
    state.ctrl = !state.ctrl;
    b.classList.toggle("on", state.ctrl);
  } else if (["up", "down", "left", "right"].includes(k)) {
    const app = state.term && state.term.modes && state.term.modes.applicationCursorKeysMode;
    sendTerm({ t: "i", d: (app ? "\x1bO" : "\x1b[") + SEQ[k] });
  } else if (SEQ[k]) {
    sendTerm({ t: "i", d: SEQ[k] });
  } else if (b.dataset.c) {
    sendTerm({ t: "i", d: b.dataset.c });
  }
  if (state.term) state.term.focus();
});

// подсветка карточки за курсором (только на устройствах с мышью)
if (matchMedia("(hover: hover)").matches) {
  document.addEventListener("pointermove", (e) => {
    const c = e.target.closest && e.target.closest(".card");
    if (!c) return;
    const r = c.getBoundingClientRect();
    c.style.setProperty("--mx", e.clientX - r.left + "px");
    c.style.setProperty("--my", e.clientY - r.top + "px");
  });
}

// волна на кнопках
document.addEventListener("pointerdown", (e) => {
  const b = e.target.closest && e.target.closest(".btn");
  if (!b) return;
  const r = b.getBoundingClientRect(), s = document.createElement("span");
  s.className = "rip";
  s.style.left = e.clientX - r.left + "px";
  s.style.top = e.clientY - r.top + "px";
  b.appendChild(s);
  setTimeout(() => s.remove(), 600);
});

// не опрашиваем сервер, пока вкладка в фоне (экономит батарею телефона)
document.addEventListener("visibilitychange", () => {
  if (!state.authed) return;
  if (document.hidden) stopPolling(); else { refreshStatus(); startPolling(); }
});

// экранная клавиатура на телефоне: терминал занимает всё свободное место
if (window.visualViewport) {
  const vv = window.visualViewport;
  const upd = () => {
    const kb = vv.scale < 1.02 && window.innerHeight - vv.height > 120 && state.tab === "term";
    document.body.classList.toggle("kbd", kb);
    document.documentElement.style.setProperty("--vh", kb ? vv.height + "px" : "100dvh");
    if (kb) window.scrollTo(0, 0);
  };
  vv.addEventListener("resize", upd);
  vv.addEventListener("scroll", upd);
}

/* ── boot ─────────────────────────────────────────────────────────── */

(async function boot() {
  try {
    const s = await api("/api/status");
    renderStatus(s);
    showApp();
    await refreshBot();
  } catch (e) {
    showLogin();
  }
})();
