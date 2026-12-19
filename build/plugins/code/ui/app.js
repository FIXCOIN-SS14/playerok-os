"use strict";
const $ = (id) => document.getElementById(id);
function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function toast(text, kind) {
  const el = $("toast");
  if (!el) return;
  el.textContent = text;
  el.className = "toast show" + (kind ? " " + kind : "");
  clearTimeout(el._t);
  el._t = setTimeout(() => { el.className = "toast"; }, 4200);
}
async function api(path, opts) {
  const res = await fetch(path, { credentials: "same-origin", headers: { "Content-Type": "application/json" }, ...opts });
  let data = null;
  try { data = await res.json(); } catch (e) { data = null; }
  if (res.status === 401) { location.href = "/"; throw new Error("Сессия истекла"); }
  if (!res.ok) throw new Error((data && data.detail) || res.statusText || "Ошибка");
  return data;
}
document.addEventListener("DOMContentLoaded", () => { if (typeof codeInit === "function") codeInit(); });
"use strict";

/* Локальный редактор файлов панели: app.py и static/*. */

const codeState = { ready: false, current: null, dirty: false, needsRestart: false, busy: false };

function codeInit() {
  if (codeState.ready) return;
  codeState.ready = true;
  const ta = $("code-area");
  ta.addEventListener("input", () => {
    codeState.dirty = true;
    codeDrawLines();
    codeSetStatus("Изменено — не забудьте сохранить");
  });
  ta.addEventListener("scroll", codeSyncScroll);
  ta.addEventListener("keydown", codeKeydown);
  $("code-select").addEventListener("change", (e) => codeOpen(e.target.value));
  $("code-reload").addEventListener("click", () => codeOpen($("code-select").value, true));
  $("code-save").addEventListener("click", codeSave);
  $("code-restart").addEventListener("click", codeRestart);
  window.addEventListener("beforeunload", (e) => {
    if (codeState.dirty) { e.preventDefault(); e.returnValue = ""; }
  });
  codeLoadFiles();
}

async function codeLoadFiles() {
  try {
    const r = await api("/api/plugin/code/files");
    const sel = $("code-select");
    sel.innerHTML = (r.files || []).map((f) =>
      '<option value="' + escapeHtml(f.rel) + '">' + escapeHtml(f.label) + " — " + escapeHtml(f.rel) + "</option>"
    ).join("");
    if (r.files && r.files.length) {
      const first = codeState.current || r.files[0].rel;
      sel.value = first;
      await codeOpen(first);
    }
    $("code-hint").textContent = "Файлы панели: " + r.root;
  } catch (e) {
    codeSetStatus("Ошибка загрузки списка: " + e.message);
  }
}

async function codeOpen(rel, force) {
  if (!rel) return;
  if (codeState.dirty && !force && !confirm("Есть несохранённые изменения. Открыть другой файл и потерять их?")) {
    $("code-select").value = codeState.current || rel;
    return;
  }
  try {
    codeSetStatus("Загружаю…");
    const r = await api("/api/plugin/code/file?path=" + encodeURIComponent(rel));
    codeState.current = r.rel;
    codeState.dirty = false;
    $("code-select").value = r.rel;
    const ta = $("code-area");
    ta.value = r.content;
    ta.scrollTop = 0; ta.scrollLeft = 0;
    codeDrawLines();
    codeSyncScroll();
    $("code-meta").textContent = r.size + " Б · изменён " + new Date(r.mtime * 1000).toLocaleString("ru-RU");
    codeSetStatus("Открыт " + r.rel);
    ta.focus();
  } catch (e) {
    codeSetStatus("Не удалось открыть: " + e.message);
  }
}

async function codeSave() {
  if (!codeState.current || codeState.busy) return;
  codeState.busy = true;
  const btn = $("code-save");
  btn.disabled = true;
  codeSetStatus("Сохраняю…");
  try {
    const r = await api("/api/plugin/code/save", {
      method: "POST",
      body: JSON.stringify({ path: codeState.current, content: $("code-area").value }),
    });
    codeState.dirty = false;
    codeState.needsRestart = !!r.needs_restart;
    const t = new Date().toLocaleTimeString("ru-RU");
    if (r.needs_restart) {
      codeSetStatus("Сохранено в " + t + " · нажмите «Перезапустить панель», чтобы применить");
    } else {
      codeSetStatus("Сохранено в " + t + " · обновите страницу (Ctrl+F5)");
    }
    toast("Сохранено", "ok");
    const meta = await api("/api/plugin/code/file?path=" + encodeURIComponent(codeState.current));
    $("code-meta").textContent = meta.size + " Б · изменён " + new Date(meta.mtime * 1000).toLocaleString("ru-RU");
  } catch (e) {
    codeSetStatus("Ошибка: " + e.message);
    toast(e.message, "err");
  }
  btn.disabled = false;
  codeState.busy = false;
}

async function codeRestart() {
  if (codeState.dirty && !confirm("Есть несохранённые изменения — они пропадут. Продолжить?")) return;
  if (!confirm("Перезапустить панель? Страница на несколько секунд перестанет отвечать.")) return;
  if (codeState.dirty) await codeSave();
  if (codeState.dirty) return;
  try {
    codeSetStatus("Перезапускаю панель…");
    await api("/api/plugin/code/restart", { method: "POST" });
    let tries = 0;
    const timer = setInterval(async () => {
      tries++;
      try {
        const res = await fetch("/api/status", { credentials: "same-origin", cache: "no-store" });
        if (res.ok) { clearInterval(timer); codeSetStatus("Панель перезапущена, обновляю страницу…"); location.reload(); }
      } catch (e) { /* панель ещё поднимается */ }
      if (tries > 40) { clearInterval(timer); codeSetStatus("Панель долго не отвечает — обновите страницу вручную."); }
    }, 1000);
  } catch (e) {
    codeSetStatus("Не удалось перезапустить: " + e.message);
  }
}

function codeSetStatus(text) {
  $("code-status").textContent = text;
}

function codeDrawLines() {
  const n = $("code-area").value.split("\n").length;
  let out = "";
  for (let i = 1; i <= n; i++) out += i + "\n";
  $("code-lines").textContent = out;
}

function codeSyncScroll() {
  const ta = $("code-area"), lines = $("code-lines");
  lines.scrollTop = ta.scrollTop;
}

function codeKeydown(e) {
  const ta = e.target;
  if ((e.ctrlKey || e.metaKey) && (e.key === "s" || e.key === "S")) {
    e.preventDefault();
    codeSave();
    return;
  }
  if (e.key === "Tab") {
    e.preventDefault();
    const start = ta.selectionStart, end = ta.selectionEnd;
    ta.setRangeText("  ", start, end, "end");
    codeState.dirty = true;
    codeDrawLines();
  }
}
