"use strict";

/* ── плагины и номер устройства ───────────────────────────────────── */

let plLoaded = false;

async function plLoad() {
  const box = $("pl-list");
  if (!box) return;
  try {
    const r = await api("/api/plugins");
    plRender(r.plugins || []);
    plLoaded = true;
  } catch (e) {
    box.innerHTML = '<div class="muted">Не удалось получить список: ' + escapeHtml(e.message) + "</div>";
  }
  plDevice();
}

function plBadge(text, cls) {
  return '<span class="pl-badge ' + (cls || "") + '">' + escapeHtml(text) + "</span>";
}

function plRender(list) {
  const box = $("pl-list");
  if (!list.length) {
    box.innerHTML = '<div class="pl-empty"><b>Плагинов пока нет</b><br>' +
      'Установите .zip с файлом <code>plugin.json</code> внутри — или добавьте папку в ' +
      '<code>/opt/playerok-hub/plugins</code>.</div>';
    return;
  }
  box.innerHTML = "";
  list.forEach((p) => {
    const card = document.createElement("div");
    card.className = "pl-card" + (p.enabled ? " on" : "");

    const badges = [plBadge(p.enabled ? "включён" : "выключен", p.enabled ? "ok" : "")];
    if (p.has_backend) badges.push(plBadge("API"));
    if (p.has_ui) badges.push(plBadge("UI"));
    if (p.services && p.services.length) {
      badges.push(plBadge("сервисы: " + p.services.length));
    }
    if (p.license_required && p.license) {
      badges.push(plBadge(p.license.valid ? "лицензия" : "нет лицензии",
        p.license.valid ? "ok" : "warn"));
    }

    const meta = [p.id, "v" + p.version, p.author].filter(Boolean).join(" · ");
    const service = p.service_state && Object.keys(p.service_state).length
      ? '<div class="pl-sub">' + Object.entries(p.service_state)
          .map(([s, st]) => escapeHtml(s) + ": " + escapeHtml(st)).join("<br>") + "</div>"
      : "";
    const error = (p.error || p.load_error)
      ? '<div class="pl-error">' + escapeHtml(p.error || p.load_error) + "</div>" : "";
    const license = (p.license_required && p.license)
      ? '<div class="pl-license ' + (p.license.valid ? "ok" : "bad") + '">' +
        escapeHtml(p.license.message || "") +
        (p.license.valid && p.license.device ? " · " + escapeHtml(p.license.device) : "") +
        "</div>" : "";

    card.innerHTML =
      '<div class="pl-head"><div><div class="pl-name">' + escapeHtml(p.name) + "</div>" +
      '<div class="pl-meta">' + escapeHtml(meta) + "</div></div>" +
      '<div class="pl-badges">' + badges.join("") + "</div></div>" +
      (p.description ? '<div class="pl-desc">' + escapeHtml(p.description) + "</div>" : "") +
      service + license + error +
      '<div class="pl-actions"></div>';

    const actions = card.querySelector(".pl-actions");

    if (p.license_required) {
      const lic = document.createElement("button");
      lic.className = "btn small" + (p.license && p.license.valid ? "" : " primary");
      lic.textContent = p.license && p.license.valid ? "Заменить лицензию" : "Установить лицензию";
      const pick = document.createElement("input");
      pick.type = "file";
      pick.accept = ".license,.txt,text/plain";
      pick.hidden = true;
      pick.addEventListener("change", () => plUploadLicense(p, pick.files[0]));
      lic.addEventListener("click", () => pick.click());
      actions.appendChild(lic);
      actions.appendChild(pick);
    }

    const toggle = document.createElement("button");
    toggle.className = "btn small" + (p.enabled ? " danger" : " primary");
    toggle.textContent = p.enabled ? "Выключить" : "Включить";
    toggle.disabled = !!(p.license_required && p.license && !p.license.valid);
    toggle.title = toggle.disabled ? "Сначала установите лицензию" : "";
    toggle.addEventListener("click", () => plToggle(p, toggle));
    actions.appendChild(toggle);

    if (p.has_ui) {
      const open = document.createElement("a");
      open.className = "btn small";
      open.href = "/plugin/" + encodeURIComponent(p.id) + "/";
      open.target = "_blank";
      open.rel = "noopener";
      open.textContent = "Открыть";
      actions.appendChild(open);
    }

    const del = document.createElement("button");
    del.className = "btn small danger pl-del";
    del.textContent = "Удалить";
    del.addEventListener("click", () => plRemove(p));
    actions.appendChild(del);

    box.appendChild(card);
  });
}

async function plToggle(p, btn) {
  const on = !p.enabled;
  if (on && p.has_backend) {
    if (!confirm("Включить «" + p.name + "»?\nПанель перезапустится на пару секунд.")) return;
  }
  btn.disabled = true;
  btn.textContent = on ? "Включаю…" : "Выключаю…";
  try {
    const r = await api("/api/plugins/" + encodeURIComponent(p.id) + (on ? "/enable" : "/disable"),
      { method: "POST", body: "{}" });
    if (r.warnings && r.warnings.length) toast(r.warnings.join("; "), "err");
    toast((on ? "Включён: " : "Выключен: ") + p.name +
      (r.restart_required ? " · панель перезапускается" : ""), "ok");
    if (r.restart_required) {
      setTimeout(() => {
        if (on) location.reload();
        else plLoad();
      }, 3200);
    } else {
      setTimeout(plLoad, 500);
    }
  } catch (e) {
    toast(e.message, "err");
    btn.disabled = false;
    btn.textContent = on ? "Включить" : "Выключить";
  }
}

async function plUploadLicense(p, file) {
  if (!file) return;
  let text;
  try { text = await file.text(); } catch (e) { toast("Не удалось прочитать файл", "err"); return; }
  try {
    const res = await fetch("/api/plugins/" + encodeURIComponent(p.id) + "/license", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "text/plain; charset=utf-8" },
      body: text,
    });
    let body = null;
    try { body = await res.json(); } catch (e) { body = null; }
    if (res.status === 401) { showLogin(); throw new Error("Сессия истекла — войдите снова"); }
    if (!res.ok) throw new Error((body && body.detail) || "Лицензия не подошла");
    toast("Лицензия установлена: " + p.name, "ok");
    await plLoad();
  } catch (e) {
    toast(e.message, "err");
  }
}

async function plRemove(p) {
  if (!confirm("Удалить плагин «" + p.name + "»?\nФайлы плагина будут стёрты (данные в /etc/playerok-hub/plugin-data останутся).")) return;
  try {
    const r = await api("/api/plugins/" + encodeURIComponent(p.id), { method: "DELETE" });
    toast("Удалён: " + p.name + (r.restart_required ? " · панель перезапускается" : ""), "ok");
    if (r.restart_required) setTimeout(plLoad, 3000);
    else setTimeout(plLoad, 400);
  } catch (e) {
    toast(e.message, "err");
  }
}

async function plInstallFile(file) {
  if (!file) return;
  if (!/\.zip$/i.test(file.name)) { toast("Нужен ZIP-архив плагина", "err"); return; }
  const btn = $("pl-install");
  btn.disabled = true;
  btn.textContent = "Установка…";
  try {
    const send = (url) => fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/zip" },
      body: file,
    });
    let res = await send("/api/plugins/install");
    let body = null;
    try { body = await res.json(); } catch (e) { body = null; }
    if (res.status === 401) { showLogin(); throw new Error("Сессия истекла — войдите снова"); }
    if (!res.ok && body && /уже установлен/i.test(body.detail || "")) {
      if (!confirm("Плагин уже установлен. Обновить его файлы? Данные сохранятся.")) {
        btn.disabled = false; btn.textContent = "Установить .zip"; $("pl-file").value = "";
        return;
      }
      res = await send("/api/plugins/install?update=true");
      try { body = await res.json(); } catch (e) { body = null; }
    }
    if (!res.ok) throw new Error((body && body.detail) || "Не удалось установить плагин");
    toast("Установлен: " + body.id + " v" + body.version + ". Включите его кнопкой.", "ok");
    await plLoad();
    await plLoad();
  } catch (e) {
    toast(e.message, "err");
  }
  btn.disabled = false;
  btn.textContent = "Установить .zip";
  $("pl-file").value = "";
}

async function plDevice() {
  try {
    const d = await api("/api/device");
    const num = $("pl-device-number"), id = $("pl-device-id");
    if (num) num.textContent = d.number ? "№ " + d.number : "—";
    if (id) {
      id.textContent = d.id || "—";
      if (d.tampered) id.textContent += " · ⚠ аппаратный ID не совпадает";
    }
  } catch (e) { /* панель может перезапускаться */ }
}

if ($("pl-refresh")) $("pl-refresh").addEventListener("click", plLoad);
if ($("pl-install")) $("pl-install").addEventListener("click", () => $("pl-file").click());
if ($("pl-file")) $("pl-file").addEventListener("change", (e) => plInstallFile(e.target.files[0]));
if ($("pl-device-copy")) $("pl-device-copy").addEventListener("click", async () => {
  const text = $("pl-device-number").textContent + " " + $("pl-device-id").textContent;
  try {
    await navigator.clipboard.writeText(text.trim());
    toast("Номер скопирован", "ok");
  } catch (e) {
    toast("Не удалось скопировать", "err");
  }
});
