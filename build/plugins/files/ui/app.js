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
  const res = await fetch(path, {
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  let data = null;
  try { data = await res.json(); } catch (e) { data = null; }
  if (res.status === 401) { location.href = "/"; throw new Error("Сессия истекла"); }
  if (!res.ok) throw new Error((data && data.detail) || res.statusText || "Ошибка");
  return data;
}
"use strict";

/* ── файловый менеджер ────────────────────────────────────────────── */

const fm = { path: null, parent: null, busy: false };

function fmSize(b) {
  if (b < 1024) return b + " Б";
  const u = ["КБ", "МБ", "ГБ", "ТБ"];
  let i = -1;
  do { b /= 1024; i++; } while (b >= 1024 && i < u.length - 1);
  return (b >= 100 ? b.toFixed(0) : b.toFixed(1)) + " " + u[i];
}

function fmDate(t) {
  if (!t) return "";
  const d = new Date(t * 1000);
  return d.toLocaleDateString("ru-RU") + " " + d.toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });
}

const fmJoin = (p, n) => (p === "/" ? "" : p) + "/" + n;

async function fmLoad(path) {
  try {
    const r = await api("/api/plugin/files/list" + (path ? "?path=" + encodeURIComponent(path) : ""));
    fm.path = r.path;
    fm.parent = r.parent;
    fmRender(r);
  } catch (e) {
    if (e.status !== 401) toast(e.message, "err");
  }
}

function fmBtn(label, title, cls, fn) {
  const b = document.createElement("button");
  b.className = "icon-btn " + cls;
  b.title = title;
  b.textContent = label;
  b.onclick = (e) => { e.stopPropagation(); fn(); };
  return b;
}

function fmRender(r) {
  const cr = $("fm-crumbs");
  cr.textContent = "";
  const segs = r.path.split("/").filter(Boolean);
  const crumb = (label, p, last) => {
    const b = document.createElement("button");
    b.textContent = label;
    b.onclick = () => fmLoad(p);
    cr.appendChild(b);
    if (!last) { const s = document.createElement("i"); s.textContent = "›"; cr.appendChild(s); }
  };
  crumb("/", "/", !segs.length);
  let acc = "";
  segs.forEach((s, i) => { acc += "/" + s; crumb(s, acc, i === segs.length - 1); });

  $("fm-up").disabled = !r.parent;
  $("fm-free").textContent = r.free == null ? "" : " · свободно " + fmSize(r.free);

  const box = $("fm-list");
  box.textContent = "";
  if (!r.items.length) {
    const d = document.createElement("div");
    d.className = "muted";
    d.style.padding = "14px";
    d.textContent = "Папка пуста";
    box.appendChild(d);
  }
  r.items.forEach((it, i) => {
    const full = fmJoin(r.path, it.name);
    const row = document.createElement("div");
    row.className = "fmrow" + (it.dir ? " dir" : "");
    row.style.setProperty("--i", Math.min(i, 20));

    const fi = document.createElement("div");
    fi.className = "fi";
    fi.innerHTML = '<svg class="ic"><use href="#i-' + (it.dir ? "folder" : "file") + '"/></svg>';

    const fn = document.createElement("div");
    fn.className = "fn";
    const nm = document.createElement("b");
    nm.textContent = it.name;
    const meta = document.createElement("span");
    meta.className = "muted";
    meta.textContent = (it.dir ? "папка" : fmSize(it.size)) + (it.mtime ? " · " + fmDate(it.mtime) : "");
    fn.append(nm, meta);
    if (it.dir) { fn.classList.add("go"); fn.onclick = () => fmLoad(full); }

    const acts = document.createElement("div");
    acts.className = "acts";
    if (!it.dir) acts.appendChild(fmBtn("↓", "Скачать", "dl", () => fmDownload(full)));
    acts.appendChild(fmBtn("✎", "Переименовать", "", () => fmRename(full, it.name)));
    acts.appendChild(fmBtn("✕", "Удалить", "del", () => fmDelete(full, it)));

    row.append(fi, fn, acts);
    box.appendChild(row);
  });
}

function fmDownload(full) {
  const a = document.createElement("a");
  a.href = "/api/plugin/files/download?path=" + encodeURIComponent(full);
  a.download = "";
  document.body.appendChild(a);
  a.click();
  a.remove();
}

async function fmPost(url, body, okText) {
  try {
    await api(url, { method: "POST", body: JSON.stringify(body) });
    if (okText) toast(okText, "ok");
  } catch (e) { if (e.status !== 401) toast(e.message, "err"); return false; }
  fmLoad(fm.path);
  return true;
}

$("fm-mkdir").onclick = () => {
  const n = prompt("Имя новой папки:");
  if (n && n.trim()) fmPost("/api/plugin/files/mkdir", { path: fm.path, name: n.trim() }, "Папка создана");
};

function fmRename(full, old) {
  const n = prompt("Новое имя:", old);
  if (n && n.trim() && n.trim() !== old) fmPost("/api/plugin/files/rename", { path: full, name: n.trim() }, "Переименовано");
}

function fmDelete(full, it) {
  if (!confirm("Удалить «" + it.name + "»?" + (it.dir ? "\nПапка будет удалена вместе со всем содержимым." : ""))) return;
  fmPost("/api/plugin/files/delete", { path: full }, "Удалено");
}

$("fm-up").onclick = () => { if (fm.parent) fmLoad(fm.parent); };
$("fm-refresh").onclick = () => fmLoad(fm.path);

/* ── загрузка ─────────────────────────────────────────────────────── */

function fmSend(dir, file, overwrite) {
  return new Promise((resolve) => {
    const row = document.createElement("div");
    row.className = "up";
    const nm = document.createElement("span");
    nm.textContent = file.name;
    const st = document.createElement("span");
    st.textContent = "0%";
    const bar = document.createElement("i");
    row.append(nm, st, bar);
    $("fm-up-status").appendChild(row);

    const xhr = new XMLHttpRequest();
    xhr.open("PUT", "/api/plugin/files/upload?path=" + encodeURIComponent(dir) + "&name=" + encodeURIComponent(file.name) + (overwrite ? "&overwrite=1" : ""));
    xhr.upload.onprogress = (e) => {
      if (!e.lengthComputable) return;
      const p = Math.round((e.loaded / e.total) * 100);
      bar.style.width = p + "%";
      st.textContent = p + "%";
    };
    xhr.onload = async () => {
      if (xhr.status === 200) {
        bar.style.width = "100%";
        st.textContent = "готово";
        setTimeout(() => row.remove(), 3000);
        return resolve(true);
      }
      let msg = "ошибка " + xhr.status;
      try { msg = JSON.parse(xhr.responseText).detail || msg; } catch (e) {}
      row.remove();
      if (xhr.status === 401) { showLogin(); return resolve(false); }
      if (xhr.status === 409 && !overwrite && confirm("«" + file.name + "» уже существует. Заменить?")) {
        return resolve(await fmSend(dir, file, true));
      }
      toast(file.name + ": " + msg, "err");
      resolve(false);
    };
    xhr.onerror = () => { row.remove(); toast(file.name + ": нет связи с устройством", "err"); resolve(false); };
    xhr.send(file);
  });
}

async function fmUpload(files) {
  files = Array.from(files);
  if (!files.length) return;
  if (fm.busy) { toast("Идёт загрузка — дождитесь окончания", "err"); return; }
  if (!fm.path) return;
  fm.busy = true;
  const dir = fm.path;
  let ok = 0;
  for (const f of files) { if (await fmSend(dir, f)) ok++; }
  fm.busy = false;
  if (ok) toast("Загружено файлов: " + ok, "ok");
  if (fm.path === dir) fmLoad(dir);
}

$("fm-upload").onclick = () => $("fm-file").click();
$("fm-file").onchange = (e) => {
  const fl = Array.from(e.target.files);
  e.target.value = "";
  fmUpload(fl);
};

const fmDrop = $("fm-drop");
["dragenter", "dragover"].forEach((ev) => fmDrop.addEventListener(ev, (e) => { e.preventDefault(); fmDrop.classList.add("over"); }));
fmDrop.addEventListener("dragleave", (e) => { if (!fmDrop.contains(e.relatedTarget)) fmDrop.classList.remove("over"); });
fmDrop.addEventListener("drop", (e) => {
  e.preventDefault();
  fmDrop.classList.remove("over");
  const files = [];
  let skipped = 0;
  const items = e.dataTransfer.items;
  if (items && items.length) {
    for (const it of items) {
      if (it.kind !== "file") continue;
      const en = it.webkitGetAsEntry && it.webkitGetAsEntry();
      if (en && en.isDirectory) { skipped++; continue; }
      const f = it.getAsFile();
      if (f) files.push(f);
    }
  } else {
    files.push(...e.dataTransfer.files);
  }
  if (skipped) toast("Папки пока не загружаются — только файлы", "err");
  fmUpload(files);
});
