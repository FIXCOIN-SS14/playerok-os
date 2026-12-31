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
  if (res.status === 401 && path !== "/api/login" && path !== "/api/password") { showLogin(); throw Object.assign(new Error("Сессия истекла — войдите снова"), { status: 401 }); }
  if (!res.ok) {
    const msg = (body && (body.detail || body.message)) || res.statusText || "Ошибка";
    throw Object.assign(new Error(msg), { status: res.status, body });
  }
  return body;
}

/* ── auth ─────────────────────────────────────────────────────────── */

function showLogin() {
  $("login").classList.remove("hidden");
  $("app").classList.add("hidden");
  stopPolling();
}

function showApp() {
  $("login").classList.add("hidden");
  $("app").classList.remove("hidden");
  startPolling();
  requestAnimationFrame(() => { moveIndicator(true); });
  loadPluginTabs();
}

/* ── вкладки плагинов ─────────────────────────────────────────────── */

const PLUGIN_ICONS = {
  folder: '<path d="M3 7a2 2 0 0 1 2-2h4l2 2.5h8a2 2 0 0 1 2 2V18a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/>',
  code: '<path d="m8 8-4 4 4 4M16 8l4 4-4 4M13.5 5l-3 14"/>',
  globe: '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a14 14 0 0 1 3.5 9A14 14 0 0 1 12 21a14 14 0 0 1-3.5-9A14 14 0 0 1 12 3Z"/>',
  router: '<rect x="3" y="13" width="18" height="7" rx="2"/><path d="M7 16h.01M11 16h.01M17 9V5M13 7l4-2 4 2"/>',
  shield: '<path d="M12 3 4 6v6c0 5 3.5 7.5 8 9 4.5-1.5 8-4 8-9V6Z"/><path d="m9 12 2 2 4-4"/>',
  device: '<rect x="5" y="2" width="14" height="20" rx="3"/><path d="M10 18h4"/>',
  plug: '<path d="M9 3v5M15 3v5M7 8h10v4a5 5 0 0 1-10 0ZM12 17v4"/>',
  default: '<circle cx="12" cy="12" r="9"/><path d="M12 8v4l2.5 2.5"/>',
};

function pluginIcon(name) {
  const body = PLUGIN_ICONS[name] || PLUGIN_ICONS.default;
  return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" ' +
    'stroke-linecap="round" stroke-linejoin="round">' + body + "</svg>";
}

async function loadPluginTabs() {
  let list = [];
  try {
    const r = await api("/api/plugins");
    list = (r.plugins || []).filter((p) =>
      p.enabled && p.tab && p.tab.id && p.tab.title &&
      (!p.license_required || (p.license && p.license.valid)));
  } catch (e) {
    return;
  }
  const nav = $("tabs");
  const anchor = nav && nav.querySelector('[data-tab="plugins"]');
  const wanted = new Set();

  list.forEach((p) => {
    const id = "plugin-" + p.id;
    wanted.add(id);
    if (!document.querySelector('[data-tab="' + id + '"]')) {
      const btn = document.createElement("button");
      btn.className = "tab";
      btn.dataset.tab = id;
      btn.innerHTML = pluginIcon(p.tab.icon) + "<span></span>";
      btn.querySelector("span").textContent = p.tab.title;
      btn.addEventListener("click", () => switchTab(id));
      if (anchor && anchor.parentNode) anchor.parentNode.insertBefore(btn, anchor);
      else nav.appendChild(btn);

      const panel = document.createElement("section");
      panel.id = "tab-" + id;
      panel.className = "tab-panel plugin-panel";
      const frame = document.createElement("iframe");
      frame.className = "plugin-frame";
      frame.src = "/plugin/" + encodeURIComponent(p.id) + "/";
      frame.loading = "lazy";
      frame.title = p.tab.title;
      panel.appendChild(frame);
      const main = document.querySelector("main");
      const term = document.querySelector("#tab-term");
      if (main) main.insertBefore(panel, term || null);
    }
  });

  document.querySelectorAll("#tabs .tab").forEach((b) => {
    if (!b.dataset.tab || !b.dataset.tab.startsWith("plugin-")) return;
    if (!wanted.has(b.dataset.tab)) {
      const name = b.dataset.tab;
      b.remove();
      const panel = $("tab-" + name);
      if (panel) panel.remove();
    }
  });

  // Сортировка по order внутри группы плагинов.
  if (anchor && anchor.parentNode) {
    const buttons = Array.from(anchor.parentNode.querySelectorAll('.tab[data-tab^="plugin-"]'));
    buttons.sort((a, b) => {
      const pa = list.find((x) => "plugin-" + x.id === a.dataset.tab) || {};
      const pb = list.find((x) => "plugin-" + x.id === b.dataset.tab) || {};
      return Number((pa.tab && pa.tab.order) || 100) - Number((pb.tab && pb.tab.order) || 100);
    });
    buttons.forEach((b) => anchor.parentNode.insertBefore(b, anchor));
  }
  moveIndicator();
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
  moveIndicator();
  const mainEl = document.querySelector("main");
  if (mainEl) mainEl.scrollTo({ top: 0, behavior: "smooth" });
  if (name === "term") {
    setTimeout(() => { initTerminal(); fitTerminal(); }, 30);
  } else if (name === "bot") {
    refreshBot();
    refreshLogs();
  } else if (name === "wifi") {
    refreshStatus();
  } else if (name === "files") {
    if (typeof fmLoad === "function") fmLoad(fm.path);
  } else if (name === "code") {
    if (typeof codeInit === "function") codeInit();
  } else if (name === "plugins") {
    if (typeof plLoad === "function") plLoad();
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

function setBar(el, pct) {
  el.style.width = Math.max(0, Math.min(100, pct)) + "%";
  el.className = pct > 90 ? "hot" : pct > 70 ? "warn" : "";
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

  $("ov-cpu").textContent = (sys.cpu_percent ?? 0) + "%";
  setBar($("ov-cpu-bar"), sys.cpu_percent ?? 0);

  const mem = sys.mem || { total_mb: 0, used_mb: 0, percent: 0 };
  $("ov-mem").textContent = mem.used_mb + " / " + mem.total_mb + " МБ";
  setBar($("ov-mem-bar"), mem.percent);

  const disk = sys.disk || { percent: 0, used_gb: 0, total_gb: 0 };
  $("ov-disk").textContent = disk.used_gb + " / " + disk.total_gb + " ГБ";
  setBar($("ov-disk-bar"), disk.percent);

  $("ov-temp").textContent = sys.temp == null ? "—" : sys.temp + " °C";
  $("ov-uptime").textContent = "включён: " + fmtUptime(s.uptime);

  $("ov-url").textContent = location.origin;
  $("ov-wifi").textContent = w.available === false ? "нет адаптера"
    : (w.hotspot ? "точка доступа PlayerokOS" : (w.ssid || "не подключено"));
  $("ov-ip").textContent = w.ip || "—";
  $("ov-host").textContent = s.hostname || "—";
  if ($("ov-device")) {
    $("ov-device").textContent = s.device && s.device.number
      ? "№ " + s.device.number + " · " + s.device.id
      : "—";
  }
  const tun = s.tunnel || "", tunEl = $("ov-tunnel");
  if (tunEl) {
    if (tun) tunEl.innerHTML = '<a href="' + escapeHtml(tun) + '" target="_blank" rel="noopener">' + escapeHtml(tun) + "</a>";
    else tunEl.textContent = "не запущен";
  }
  $("ver").textContent = s.version ? "v" + s.version : "";

  renderWifi(s);
}

function renderWifi(s) {
  const w = (s && s.wifi) || {};
  const noWifi = w.available === false;
  if (noWifi) {
    $("wifi-state").textContent = "Нет Wi-Fi адаптера";
    $("wifi-state").className = "big";
    $("wifi-sub").textContent = "В этом устройстве нет Wi-Fi. Панель и бот работают через Ethernet.";
    $("btn-wifi-scan").disabled = true;
    $("btn-hotspot").disabled = true;
    return;
  }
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
    row.style.animationDelay = Math.min(i, 12) * 40 + "ms";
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
    fontSize: 14,
    fontFamily: '"Cascadia Mono", Consolas, "DejaVu Sans Mono", monospace',
    theme: { background: "#080d13", foreground: "#dbe6ef", cursor: "#2aabee", selectionBackground: "rgba(42,171,238,.3)" },
    scrollback: 4000,
  });
  const fit = new window.FitAddon.FitAddon();
  term.loadAddon(fit);
  term.open($("terminal"));
  state.term = term;
  state.fit = fit;
  fitTerminal();
  term.onData((d) => sendTerm({ t: "i", d }));
  connectTerminal();
  window.addEventListener("resize", () => { if (state.tab === "term") fitTerminal(); });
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
  ws.onopen = () => { fitTerminal(); };
  ws.onmessage = (ev) => { if (state.term) state.term.write(new Uint8Array(ev.data)); };
  ws.onclose = () => {
    if (state.ws !== ws) return;
    if (state.term) state.term.write("\r\n\x1b[31m[соединение закрыто, переподключение…]\x1b[0m\r\n");
    setTimeout(() => { if (state.ws === ws || !state.ws) connectTerminal(); }, 2500);
  };
  ws.onerror = () => {};
}

function sendTerm(obj) {
  if (state.ws && state.ws.readyState === 1) state.ws.send(JSON.stringify(obj));
}

/* ── ui: sliding tab indicator, ripple ────────────────────────────── */

function moveIndicator(instant) {
  const ind = $("tab-ind");
  const active = document.querySelector(".tab.active");
  if (!ind || !active || !active.offsetWidth) return;
  if (instant) ind.style.transition = "none";
  ind.style.width = active.offsetWidth + "px";
  ind.style.transform = "translateX(" + active.offsetLeft + "px)";
  if (instant) { void ind.offsetWidth; ind.style.transition = ""; }
}
window.addEventListener("resize", () => moveIndicator(true));
if (document.fonts && document.fonts.ready) document.fonts.ready.then(() => moveIndicator(true));

document.addEventListener("pointerdown", (e) => {
  const btn = e.target.closest && e.target.closest(".btn");
  if (!btn || btn.disabled) return;
  const r = btn.getBoundingClientRect();
  const size = Math.max(r.width, r.height);
  const dot = document.createElement("span");
  dot.className = "ripple";
  dot.style.width = dot.style.height = size + "px";
  dot.style.left = e.clientX - r.left - size / 2 + "px";
  dot.style.top = e.clientY - r.top - size / 2 + "px";
  btn.appendChild(dot);
  setTimeout(() => dot.remove(), 650);
});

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
