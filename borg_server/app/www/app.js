"use strict";

const $ = (s, el = document) => el.querySelector(s);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

async function api(path, method = "GET", body) {
  const opt = { method, headers: { "X-Requested-With": "borg-ui" } };
  if (body !== undefined) {
    opt.headers["Content-Type"] = "application/json";
    opt.body = JSON.stringify(body);
  }
  const r = await fetch("api/" + path, opt);   // relativ: funktioniert hinter dem Ingress-Pfad
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || `Fehler ${r.status}`);
  return data;
}

function size(b) {
  if (b == null) return "–";
  const u = ["B", "KiB", "MiB", "GiB", "TiB"];
  let i = 0;
  while (b >= 1024 && i < u.length - 1) { b /= 1024; i++; }
  return `${b.toFixed(i >= 3 ? 1 : 0)} ${u[i]}`;
}

function ago(iso) {
  if (!iso) return "noch nie";
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (s < 90) return "gerade eben";
  if (s < 5400) return `vor ${Math.round(s / 60)} min`;
  if (s < 172800) return `vor ${Math.round(s / 3600)} h`;
  return `vor ${Math.round(s / 86400)} Tagen`;
}

function when(iso) {
  return iso ? new Date(iso).toLocaleString("de-DE", { dateStyle: "short", timeStyle: "short" }) : "–";
}

const CHECK = { never: "nie", daily: "täglich", mon: "montags", tue: "dienstags", wed: "mittwochs", thu: "donnerstags", fri: "freitags", sat: "samstags", sun: "sonntags" };
const RETENTION = { standard: "Standard", lang: "Lang", alle: "Alles behalten", custom: "Eigene Regeln" };

function isHa(name) { return ((state.clients || []).find((c) => c.name === name) || {}).kind === "ha"; }
function badge(text, cls) { return `<span class="badge ${cls || ""}">${esc(text)}</span>`; }

async function copyText(text, btn) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const ta = document.createElement("textarea");
    ta.value = text; document.body.appendChild(ta); ta.select();
    document.execCommand("copy"); ta.remove();
  }
  const old = btn.textContent; btn.textContent = "Kopiert"; setTimeout(() => (btn.textContent = old), 1500);
}

// Tabs -----------------------------------------------------------------
let current = "overview";
document.querySelectorAll("nav button").forEach((b) => b.addEventListener("click", () => show(b.dataset.tab)));
function show(tab) {
  current = tab;
  if (location.hash !== "#" + tab) history.replaceState(null, "", "#" + tab);
  document.querySelectorAll("nav button").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  document.querySelectorAll(".tab").forEach((s) => s.classList.toggle("hidden", s.id !== "tab-" + tab));
  if (tab === "disk") loadDisks();
  if (tab === "backups") loadBackups();
  load().then(() => { if (tab === "settings") loadSettings(); });
}

// Übersicht ------------------------------------------------------------
let state = null;

// develop-Kanal: Band oben, solange die Version die Kennung „-develop“ trägt
function renderDevelop() {
  const el = $("#develop-banner");
  const dev = /-develop$/.test(state.version || "");
  el.classList.toggle("hidden", !dev);
  if (dev) el.innerHTML = `<b>DEVELOP</b>Version ${esc(state.version)}`;
}

async function load() {
  try {
    state = await api("state");
    renderDevelop(); renderBanner(); renderServer(); renderRepos(); renderJobs(); renderClients();
  } catch (e) {
    $("#banner").textContent = "Keine Verbindung zur App: " + e.message;
    $("#banner").classList.remove("hidden");
  }
}

function identityText(x) {
  return `Clients: ${x.clients.length ? x.clients.map(esc).join(", ") : "keine"} · Host-Key …${esc(x.host_key || "?")}` +
    (x.saved_at ? ` · gespeichert ${esc(when(x.saved_at))}` : "");
}

function renderBanner() {
  const s = state.server;
  const b = $("#banner");
  const idc = state.identity && state.identity.conflict;
  const v = state.vault || {};
  if (v.status && v.status !== "open") {
    if (b.dataset.vault === v.status) return;
    b.dataset.vault = v.status;
    b.innerHTML = `<b>Tresor ist zu.</b> ${v.status === "wrong_key"
      ? "Der gespeicherte Hauptschlüssel passt nicht zu keys.kdbx."
      : "Der Hauptschlüssel fehlt (neuer Host oder Wiederherstellung aus einem HA-Backup)."}
      Bis er eingegeben ist, nimmt die App keine Backups an.
      <label>Hauptschlüssel (die 64 Zeichen, die du aufbewahrt hast)<textarea id="vault-input" rows="3" autocomplete="off" spellcheck="false"></textarea></label>
      <label>… oder die Schlüsseldatei wählen, falls du sie heruntergeladen hast<input type="file" id="vault-file" accept=".keyx,.key,.xml,text/*"></label>
      <div class="row" style="justify-content:flex-start;gap:8px;margin-top:8px"><button type="button" id="vault-unlock">Tresor öffnen</button>
      <button type="button" class="ghost" id="vault-over">Ohne Schlüssel neu anfangen …</button></div>`;
    b.classList.remove("hidden");
    $("#vault-file").onchange = async (ev) => { const f = ev.target.files[0]; if (f) $("#vault-input").value = await f.text(); };
    $("#vault-unlock").onclick = unlockVault;
    $("#vault-over").onclick = startVaultOver;
    return;
  }
  delete b.dataset.vault;
  if (!s.mounted) {
    b.innerHTML = `Platte nicht eingehängt: ${esc(s.disk_error || "unbekannt")}. Backups sind gerade nicht möglich.`;
    b.classList.remove("hidden");
  } else if (idc) {
    b.innerHTML = `<b>Diese Platte gehört zu einer anderen Installation</b> (oder beide wurden geändert). Welche Identität
      (Host-Key, Clients, Einstellungen) soll gelten?
      <div><small>Auf der Platte: ${identityText(idc.disk)}</small></div>
      <div><small>In dieser App: ${identityText(idc.data)}</small></div>
      <div class="row" style="justify-content:flex-start;gap:8px;margin-top:8px"><button type="button" id="id-disk">Von der Platte übernehmen</button>
      <button type="button" class="ghost" id="id-data">Platte mit dieser App überschreiben</button></div>`;
    b.classList.remove("hidden");
    $("#id-disk").onclick = () => resolveIdentity("disk");
    $("#id-data").onclick = () => resolveIdentity("data");
  } else b.classList.add("hidden");
}

async function unlockVault() {
  try {
    await api("vault/unlock", "POST", { key: $("#vault-input").value });
    delete $("#banner").dataset.vault;
    load();
  } catch (e) { alert(e.message); }
}

async function startVaultOver() {
  const answer = prompt("Ohne Hauptschlüssel neu anfangen?\n\nDie App erzeugt neue Host-Keys (Clients müssen den neuen " +
    "Host-Key bestätigen), ein neues Token für Home Assistant und eine neue Syncthing-Geräte-ID (Handys neu koppeln). " +
    "Backup-Schlüssel der HA-Clients und MQTT-Passwörter sind neu einzutragen. Die Archive bleiben.\n\n" +
    "Zur Bestätigung NEU eintragen:");
  if (answer === null) return;
  try {
    await api("vault/start-over", "POST", { confirm: answer.trim() });
    delete $("#banner").dataset.vault;
    load();
  } catch (e) { alert(e.message); }
}

async function showMasterKey() {
  if (!confirm("Hauptschlüssel anzeigen? Wer ihn und eine Kopie von keys.kdbx hat, kann alle Geheimnisse der App lesen. " +
    "Zum sicheren Aufbewahren oder für einen Umzug.")) return;
  try {
    const k = await api("vault/master-key", "POST", { confirm: true });
    $("#vault-key-text").textContent = k.key;
    const link = $("#vault-key-file");
    if (link.href) URL.revokeObjectURL(link.href);
    link.href = URL.createObjectURL(new Blob([k.file], { type: "application/xml" }));
    link.download = k.file_name;
    $("#vault-key").classList.remove("hidden");
    $("#vault-show").classList.add("hidden");
  } catch (e) { alert(e.message); }
}

function hideMasterKey() {
  $("#vault-key-text").textContent = "";
  const link = $("#vault-key-file");
  if (link.href) URL.revokeObjectURL(link.href);
  link.removeAttribute("href");
  $("#vault-key").classList.add("hidden");
  $("#vault-show").classList.remove("hidden");
}

function renderVault() {
  const v = (state && state.vault) || {};
  const label = { open: "offen", locked: "zu (Hauptschlüssel fehlt)", wrong_key: "zu (Hauptschlüssel passt nicht)" };
  $("#vault-info").innerHTML = `
    <dt>Zustand</dt><dd>${esc(label[v.status] || v.status || "–")}</dd>
    <dt>Datei</dt><dd><code>${esc(v.file || "keys.kdbx")}</code> (KeePass-Format)</dd>
    <dt>Inhalt</dt><dd>${(v.entries || []).length ? v.entries.map(esc).join(", ") : "noch leer"}</dd>`;
  $("#vault-show").classList.toggle("hidden", v.status !== "open" || !$("#vault-key").classList.contains("hidden"));
}

async function resolveIdentity(keep) {
  const q = keep === "disk"
    ? "Host-Keys, Clients und Einstellungen von der Platte übernehmen? Die jetzigen Daten dieser App werden ersetzt."
    : "Die Identität auf der Platte mit der dieser App überschreiben? Clients der anderen Installation verlieren den Zugang.";
  if (!confirm(q)) return;
  try { await api("identity", "POST", { keep }); load(); } catch (e) { alert(e.message); }
}

function renderServer() {
  const s = state.server;
  const u = s.usage;
  const pct = u ? Math.round((100 * u.used) / u.total) : 0;
  const smartCls = { OK: "ok", Warnung: "warn", FEHLER: "bad" }[s.smart] || "";
  const sm = s.smart_detail || {};
  $("#server-card").innerHTML = `
    <div class="row"><h2>Backup-Platte</h2>
      <span>${s.mounted ? badge("eingehängt", "ok") : badge("nicht eingehängt", "bad")}
      ${s.sshd ? badge("SSH läuft", "ok") : badge("SSH aus", "bad")}</span></div>
    ${u ? `<div class="bar ${pct > 85 ? "high" : ""}"><div style="width:${pct}%"></div></div>
    <div class="row muted"><span>${size(u.used)} belegt</span><span>${size(u.free)} frei von ${size(u.total)}</span></div>` : ""}
    <div class="kv">
      <div><span>SMART</span><b>${badge(s.smart || "unbekannt", smartCls)}${sm.sleeping ? " (schläft)" : ""}</b></div>
      <div><span>Temperatur</span><b>${s.temperature != null ? s.temperature + " °C" : "–"}</b></div>
      <div><span>Repo</span><b>${s.repo ? size(s.repo_size) : "fehlt"}</b></div>
      <div><span>Puffer</span><b title="${s.buffer && s.buffer.limit ? esc(s.buffer.limit) : ""}">${s.buffer ? size(s.buffer.used) + " von " + size(s.buffer.size) : "–"}</b></div>
      <div><span>Letzte Wartung</span><b>${when(s.last_maintenance)}</b></div>
      <div><span>Nächste Wartung</span><b>täglich ${esc(state.maintenance_time)}</b></div>
    </div>
    ${s.repo_error ? `<div class="error">${esc(s.repo_error)}</div>` : ""}
    ${s.maintenance_repo && s.maintenance_repo.state === "fehler" ? `<div class="error">Wartung: ${esc(s.maintenance_repo.message)}</div>` : ""}`;
}

function renderRepos() {
  const list = $("#repo-list");
  if (!state.clients.length) {
    list.innerHTML = `<div class="card"><h2>Noch keine Clients</h2><p class="muted">Unter „Clients“ einen Rechner hinzufügen, der hierher sichern darf.</p>
      <button onclick="show('clients'); openClientForm()">Client hinzufügen</button></div>`;
    return;
  }
  list.innerHTML = state.clients.map((c) => {
    const r = state.repos[c.name] || {};
    const m = r.maintenance || {};
    let st;
    const act = r.active || {};
    const buf = r.buffered;
    const waitText = { client: "wartet (Sitzung läuft)", puffer: "wartet (Puffer voll)", repo: "wartet auf Repo" };
    const ha = c.kind === "ha";
    const sync = c.kind === "sync";
    const sv = syncView(c.name);
    const syncing = sync && (sv.folders || []).some((f) => f.state !== "idle" || f.need_bytes);
    const archiving = sync && ((state.sync || {}).archiving || {}).client === c.name;
    const shelly = c.kind === "shelly";
    const fritzbox = c.kind === "fritzbox";
    const fv = fritzboxView(c.name);
    if (archiving || (shelly && (state.shelly || {}).running === c.name)
      || (fritzbox && ((state.fritzbox || {}).archiving || {}).client === c.name)) st = badge("sichert", "run");
    else if (sync && !c.device_id) st = badge("Gerät nicht gekoppelt", "warn");
    else if (syncing) st = badge("gleicht ab", "run");
    else if (act.state === "sichert") st = badge("sichert", "run");
    else if (act.state === "wartet") st = badge(waitText[act.reason] || "wartet", "info");
    else if (act.state === "verbunden") st = badge("verbunden", "info");
    else if (r.transferring) st = badge("überträgt", "run");
    else if (buf) st = badge("gepuffert", "info");
    else if (fritzbox && fv.waiting) st = badge("gepuffert", "info");
    else if (r.state === "leer") st = badge(r.checkpoints ? "erstes Backup unvollständig" : ha ? "noch kein Backup" : sync && !(sv.folders || []).length ? "wartet auf Ordner" : fritzbox ? "wartet auf erste Sicherung" : "wartet auf erstes Backup", "warn");
    else if (r.state === "fehler" || m.state === "fehler") st = badge("Fehler", "bad");
    else if (r.overdue) st = badge("überfällig", "bad");
    else st = badge("ok", "ok");
    const haError = ha ? (state.ha_backups || {}).error : sync ? (state.sync || {}).error : "";
    const err = r.error || (m.state === "fehler" ? m.message : "") || haError;
    return `<div class="card">
      <div class="row"><h2>${esc(clientTitle(c))} ${ha ? badge(KIND_LABEL.ha, "info") : sync ? badge("Syncthing", "info") : shelly ? badge("Shelly", "info") : fritzbox ? badge("Fritzbox", "info") : ""}</h2><span>${st}</span></div>
      <div class="kv">
        <div><span>Letztes Backup</span><b title="${esc(when(r.last_backup))}">${ago(r.last_backup)}</b></div>
        <div><span>Archive</span><b>${r.archives ?? 0}${r.checkpoints ? ` + ${r.checkpoints} unvollst.` : ""}${buf && buf.archives ? ` + ${buf.archives} gepuffert` : ""}</b></div>
        <div><span>Größe letztes</span><b>${size(r.size)}</b></div>
        <div><span>Exklusiv belegt</span><b title="Gäbe Löschen aller Archive dieses Clients frei">${r.space ? size(r.space.exclusive) + (r.space.missing ? " +" : "") : "–"}</b></div>
        <div><span>Gemeinsam genutzt</span><b title="Auch von Archiven anderer Clients genutzt">${r.space ? size(r.space.shared) : "–"}</b></div>
        ${ha ? `<div><span>Aufbewahrung</span><b>regelt Home Assistant</b></div>` : `<div><span>Aufräumen</span><b>${m.at ? esc(m.state) + ", " + when(m.at) : "noch nicht"}</b></div>`}
      </div>
      ${act.state === "sichert" ? (ha ? `<small>Home Assistant lädt hoch seit ${when(act.since)}: ${size(act.bytes)}${act.size ? " von " + size(act.size) : ""}</small>` : `<small>Läuft seit ${when(act.since)}, ${size(act.bytes)} neu übertragen${act.mode === "puffer" ? " (in den Puffer)" : ""}</small>`) : ""}
      ${buf && !act.state ? `<small>${r.transferring ? "Wird ins Repo übertragen" : "Im Puffer, Übertragung ins Repo folgt"}${ha ? "" : ": " + size(buf.bytes)}</small>` : ""}
      ${sync ? syncSummary(c, sv) : ""}
      ${shelly ? shellySummary(c) : ""}
      ${fritzbox ? fritzboxSummary(fv) : ""}
      ${r.last_archive ? `<small>Letztes Archiv: <code>${esc(r.last_archive)}</code></small>` : ""}
      ${err ? `<div class="error">${esc(err)}</div>` : ""}
      <div class="actions">
        ${ha ? "" : `<button class="small ghost" data-run="maintenance" data-name="${esc(c.name)}">Aufräumen</button>`}
        ${shelly ? `<button class="small ghost" data-shelly-now="${esc(c.name)}">Jetzt sichern</button>` : ""}
        <button class="small ghost" data-backups="${esc(c.name)}">Backups</button>
      </div></div>`;
  }).join("");
  list.querySelectorAll("[data-shelly-now]").forEach((b) =>
    b.addEventListener("click", () => backUpShellyNow(b.dataset.shellyNow)));
  list.querySelectorAll("[data-run]").forEach((b) =>
    b.addEventListener("click", () => run(b.dataset.run, b.dataset.name)));
  list.querySelectorAll("[data-backups]").forEach((b) =>
    b.addEventListener("click", () => { bkFilter = b.dataset.backups; show("backups"); }));
}

function renderJobs() {
  const jobs = state.jobs || [];
  $("#jobs-card").classList.toggle("hidden", !jobs.length);
  $("#jobs-card").innerHTML = `<h2>Aufgaben</h2>` + jobs.map((j) =>
    `<div class="job row"><span>${esc(j.label)} · ${when(j.started)}</span>
      <span>${j.state === "läuft" && j.waiting ? badge(j.waiting, "info") : badge(j.state, j.state === "ok" ? "ok" : j.state === "fehler" ? "bad" : "warn")} ${esc(j.message)}</span></div>`).join("");
}

async function run(action, name) {
  try { await api("run", "POST", { action, name }); load(); } catch (e) { alert(e.message); }
}
$("#btn-maint").addEventListener("click", () => run("maintenance"));
$("#btn-check").addEventListener("click", () => run("check"));

// Clients --------------------------------------------------------------
let editing = null;

const KIND_LABEL = { ssh: "Rechner/Server (SSH)", ha: "Home Assistant", sync: "Handy/Gerät (Syncthing)", shelly: "Shelly", fritzbox: "Fritzbox" };

function syncView(name) { return ((state.sync || {}).clients || {})[name] || {}; }

function syncSummary(c, sv) {
  if (!c.device_id) return `<small>Noch kein Gerät gekoppelt: unter „Clients“ → „Einrichtung“.</small>`;
  const device = sv.connected ? `verbunden (${esc(sv.address)})` : `zuletzt da ${ago(sv.last_seen)}`;
  const folders = (sv.folders || []).map((f) => `${esc(f.label)}: ${f.global_files} Dateien, ${size(f.global_bytes)}` +
    (f.need_bytes ? `, fehlt noch ${size(f.need_bytes)}` : "") + (f.error ? ` (${esc(f.error)})` : "")).join(" · ");
  return `<small>Gerät ${device}. ${folders ? "Ordner: " + folders : "Noch kein Ordner geteilt."}</small>`;
}

const SHELLY_DEFAULTS = { full_backup_from: "03:30", full_backup_to: "06:30", reboot_allowed: true, reboot_only_when_off: true, reboot_max_watts: 5 };
function shellyView(name) { return ((state.shelly || {}).clients || {})[name] || {}; }

function shellySummary(c) {
  const v = shellyView(c.name);
  const device = `${esc(v.model || "Shelly")} unter ${esc(c.endpoint || c.address)}`;
  let full;
  if (v.supported === false) full = "Volles Backup: kann dieser Shelly nicht (nur Einstellungen).";
  else if (v.pending) full = "Volles Backup: läuft (Shelly startet neu).";
  else if (v.full) full = `Volles Backup vom ${when(v.full.fetched_at)}${v.full.cfg_rev === v.cfg_rev ? ", aktuell" : ", seitdem geändert"}.`;
  else full = "Volles Backup: noch keins.";
  return `<small>${device}. ${full}${v.waiting ? " " + esc(v.waiting) + "." : ""}</small>`;
}

function fritzboxView(name) { return ((state.fritzbox || {}).clients || {})[name] || {}; }

function fritzboxSummary(v) {
  const m = v.last_mail;
  if (!m) return `<small>Noch keine Mail von der Fritzbox. Push-Service einrichten: unter „Clients“ → „Einrichtung“.</small>`;
  const what = (m.attachments || []).length ? `mit Sicherung (${esc(m.attachments.join(", "))})` : "ohne Anhang (z. B. Testmail)";
  const note = v.note ? ` Verschlüsselt abgelegt: ${esc(v.note)}` : "";
  return `<small>Letzte Mail ${ago(m.at)}: „${esc(m.subject || "ohne Betreff")}“, ${what}.${v.waiting ? ` ${v.waiting} wartet aufs Archiv.` : ""}${note}</small>`;
}

async function newMailPassword(name) {
  if (!confirm(`Neues Kennwort für „${name}“ erzeugen?\n\nDas bisherige gilt sofort nicht mehr. In der Fritzbox unter System → Push Service → Absender das neue Kennwort eintragen.`)) return;
  try {
    const c = await api("clients/" + encodeURIComponent(name) + "/mail-password", "POST", {});
    showSetup(c.name, c.setup, "fritzbox");
  } catch (e) { alert(e.message); }
}

async function backUpShellyNow(name) {
  try { await api("clients/" + encodeURIComponent(name) + "/shelly-now", "POST", {}); setTimeout(load, 3000); } catch (e) { alert(e.message); }
}

function clientTitle(c) { return c.display_name || c.name; }

function allowedText(c) {
  if (c.allowed_mode === "detected") return c.allowed_from ? `erkannt: ${c.allowed_from}` : "wird beim ersten Kontakt erkannt";
  if (c.allowed_mode === "any" || !c.allowed_from) return c.kind === "ha" && c.local ? "intern" : "überall";
  return c.allowed_from;
}

function portMissing(c) {
  return (c.kind === "ha" && !c.local && !state.lan_port) || (c.kind === "sync" && !state.sync_port)
    || (c.kind === "fritzbox" && !state.mail_port);
}

const PORT_MISSING_TEXT = {
  ha: "Kein Port im LAN festgelegt: dieses Home Assistant erreicht die App nicht. Unter „Bearbeiten“ → Verbindung festlegen.",
  sync: "Kein Port für Syncthing festgelegt: das Gerät erreicht die App nicht. Unter „Client hinzufügen“ → Handy/Gerät festlegen.",
  fritzbox: "Kein Port für Fritzbox-Mails festgelegt: die Fritzbox erreicht die App nicht. Unter „Client hinzufügen“ → Fritzbox festlegen.",
};

function renderClients() {
  $("#client-list").innerHTML = state.clients.map((c) => {
    const ha = c.kind === "ha";
    const sync = c.kind === "sync";
    return `
    <div class="card">
      <div class="row"><h2>${esc(clientTitle(c))}</h2><span>${badge(KIND_LABEL[c.kind] || c.kind, "info")}</span></div>
      <div class="kv">
        <div><span>Aufbewahrung</span><b>${esc(c.retention_text || RETENTION[c.retention] || c.retention)}</b></div>
        ${c.kind === "shelly" ? "" : `<div><span>Erlaubt von</span><b>${esc(allowedText(c))}</b></div>`}
        <div><span>Überfällig nach</span><b>${c.overdue_hours ? c.overdue_hours + " h" : "nie"}</b></div>
        ${ha ? `<div><span>Zugang</span><b>${c.local ? "automatisch" : c.has_token ? "eigenes Token" : "noch kein Token"}</b></div>
             <div><span>Backup-Schlüssel</span><b>${keySinceText(c.backup_key && c.backup_key.set && c.backup_key.since)}</b></div>`
             : sync ? `<div><span>Gerät</span><b title="${esc(c.device_id)}">${c.device_id ? "gekoppelt: " + esc(c.device_id.slice(0, 7)) : "noch keins"}</b></div>`
             : c.kind === "fritzbox" ? `<div><span>Zugang</span><b>${c.has_password ? "eigenes Kennwort" : "noch keins"}</b></div>`
             : c.kind === "shelly" ? `<div><span>Adresse</span><b>${esc(c.endpoint || c.address)}</b></div>
             <div><span>Volles Backup</span><b>${c.reboot_allowed ? `${esc(c.full_backup_from)}–${esc(c.full_backup_to)}, mit Neustart` : "aus (kein Neustart)"}</b></div>`
             : `<div><span>Key</span><b>${keySinceText(c.key_since)}</b></div>`}
      </div>
      ${ha ? storedEncryptedWarning(c.name) : ""}
      ${portMissing(c) ? `<div class="error">${PORT_MISSING_TEXT[c.kind]}</div>` : ""}
      <div class="actions">
        ${c.local ? "" : `<button class="small" data-setup="${esc(c.name)}">Einrichtung</button>`}
        <button class="small ghost" data-edit="${esc(c.name)}">Bearbeiten</button>
        ${c.kind === "fritzbox" ? `<button class="small ghost" data-mail-password="${esc(c.name)}">Neues Kennwort</button>` : ""}
        ${c.local ? "" : `<button class="small ghost" data-del="${esc(c.name)}">Zugang entfernen</button>`}
      </div></div>`;
  }).join("");
  document.querySelectorAll("[data-edit]").forEach((b) => b.addEventListener("click", () => openClientForm(b.dataset.edit)));
  document.querySelectorAll("[data-setup]").forEach((b) => b.addEventListener("click", () => showSetup(b.dataset.setup)));
  document.querySelectorAll("[data-del]").forEach((b) => b.addEventListener("click", () => deleteClient(b.dataset.del)));
  document.querySelectorAll("[data-mail-password]").forEach((b) => b.addEventListener("click", () => newMailPassword(b.dataset.mailPassword)));
  updateAddKind();
}

function keySinceText(since) {
  return since ? `hinterlegt seit ${when(since)}` : "keiner";
}

function backupKeyText(k) {
  if (!k || !k.set) return "Keiner. Dann in Home Assistant die Verschlüsselung für diesen Speicherort ausschalten.";
  return `Hinterlegt seit ${when(k.since)}${k.older ? `, dazu ${k.older} ältere für ältere Backups` : ""}.`;
}

function renderBackupKey(client) {
  const box = $("#ha-backup-key");
  box.classList.toggle("hidden", !client || client.kind !== "ha");
  if (box.classList.contains("hidden")) return;
  const k = client.backup_key || {};
  $("#ha-bk-text").textContent = backupKeyText(k);
  $("#ha-bk-actions").innerHTML = `<button type="button" class="small ghost" id="ha-bk-set">${k.set ? "Ändern" : "Hinterlegen"}</button>
    ${k.set ? `<button type="button" class="small ghost" id="ha-bk-del">Entfernen</button>` : ""}`;
  $("#ha-bk-set").addEventListener("click", () => setBackupKey(client.name));
  if (k.set) $("#ha-bk-del").addEventListener("click", () => removeBackupKeys(client.name));
}

async function refreshBackupKey(name) {
  await load();
  renderBackupKey(state.clients.find((x) => x.name === name));
}

function storedEncryptedWarning(name) {
  const n = ((((state.ha_backups || {}).per_client || {})[name]) || {}).stored_encrypted || 0;
  if (!n) return "";
  return `<div class="note warn">${n === 1 ? "1 Backup kam" : n + " Backups kamen"} verschlüsselt ohne passenden Schlüssel an und ${n === 1 ? "liegt" : "liegen"} unverändert im Repo (ohne Deduplizierung).</div>`;
}

async function setBackupKey(name) {
  const key = prompt(`Verschlüsselungsschlüssel des Home Assistant „${name}“ eintragen.\n\nIn Home Assistant: Einstellungen → System → Backups → Backup-Einstellungen → Verschlüsselungsschlüssel (Notfall-Kit).\n\nDie App entschlüsselt damit die Backups beim Übernehmen (für die Deduplizierung) und verschlüsselt sie beim Wiederherstellen wieder. Ein früherer Schlüssel bleibt für ältere Backups gespeichert.`);
  if (!key || !key.trim()) return;
  try {
    await api("clients/" + encodeURIComponent(name) + "/backup-key", "POST", { key: key.trim() });
    await refreshBackupKey(name);
  } catch (e) { alert(e.message); }
}

async function removeBackupKeys(name) {
  if (!confirm(`Alle Backup-Schlüssel von „${name}“ entfernen?\n\nVerschlüsselt angekommene Backups lassen sich dann erst wieder herunterladen oder wiederherstellen, wenn der passende Schlüssel erneut hinterlegt ist. Neue verschlüsselte Backups werden ohne Deduplizierung gespeichert.`)) return;
  try {
    await api("clients/" + encodeURIComponent(name) + "/backup-key", "DELETE", {});
    await refreshBackupKey(name);
  } catch (e) { alert(e.message); }
}

async function newToken(name) {
  if (!confirm(`Neues Token für „${name}“ erzeugen?\n\nDas bisherige Token gilt sofort nicht mehr. In diesem Home Assistant die Integration „Borg Server“ mit dem neuen Token neu einrichten.`)) return;
  try {
    const c = await api("clients/" + encodeURIComponent(name) + "/token", "POST", {});
    showSetup(c.name, c.setup, "ha");
  } catch (e) { alert(e.message); }
}

const HACS_LINK = "https://my.home-assistant.io/redirect/hacs_repository/?owner=Seoka&repository=ha-borg-server&category=integration";
const ADD_INTEGRATION_LINK = "https://my.home-assistant.io/redirect/config_flow_start/?domain=borg_server";
const LOCAL_INTEGRATION_LINK = "/config/integrations/integration/borg_server";

async function renderHaConnection(client) {
  const box = $("#ha-connection");
  box.classList.toggle("hidden", !client || client.kind !== "ha");
  if (box.classList.contains("hidden")) return;
  let agent;
  try { agent = await api("ha-agent"); } catch (e) { $("#ha-conn-hint").textContent = e.message; return; }
  if (client.local) showLocalConnection(agent);
  else showRemoteConnection(client, agent);
}

function showLocalConnection(agent) {
  $("#ha-conn-host").textContent = agent.host || "?";
  $("#ha-conn-port").textContent = agent.port;
  $("#ha-conn-token").innerHTML = `<button type="button" class="small ghost" id="ha-conn-show">Anzeigen</button>
    <button type="button" class="small ghost" id="ha-conn-copy">Kopieren</button>`;
  $("#ha-conn-show").addEventListener("click", () => { $("#ha-conn-token").innerHTML = `<code>${esc(agent.token)}</code>`; });
  $("#ha-conn-copy").addEventListener("click", (e) => copyText(agent.token, e.target));
  $("#ha-conn-actions").innerHTML = `<a class="button small" href="${LOCAL_INTEGRATION_LINK}" target="_top">Integration „Borg Server“ öffnen</a>`;
  $("#ha-conn-hint").textContent = "Normalerweise richtet sich dieses Home Assistant über die Erkennung selbst ein. Nur wenn das nicht klappt: Integration von Hand mit diesen Werten hinzufügen.";
}

function showRemoteConnection(client, agent) {
  $("#ha-conn-host").textContent = agent.client_host || (agent.lan_hosts || [])[0] || "?";
  renderPortField($("#ha-conn-port"), agent.lan_port);
  $("#ha-conn-token").innerHTML = `${client.has_token ? "nur beim Erzeugen sichtbar" : "noch keins"}
    <button type="button" class="small ghost" id="ha-conn-new">Neues Token</button>`;
  $("#ha-conn-new").addEventListener("click", () => { closeClientForm(); newToken(client.name); });
  $("#ha-conn-actions").innerHTML = `<a class="button small" href="${HACS_LINK}" target="_blank" rel="noopener">1. Installieren (HACS)</a>
    <a class="button small ghost" href="${ADD_INTEGRATION_LINK}" target="_blank" rel="noopener">2. Einrichten</a>`;
  $("#ha-conn-hint").textContent = "Im anderen Home Assistant: Integration über HACS installieren, dann mit Adresse, Port und Token einrichten.";
}

const PORTS = {
  ha: { path: "ha-port", example: 8775, question: "für Backups anderer Home Assistants", after: "In bereits eingerichteten Home Assistants den Port in der Integration anpassen." },
  sync: { path: "sync-port", example: 22000, question: "für Syncthing-Geräte", after: "In bereits gekoppelten Geräten die Adresse dieses Servers anpassen." },
  fritzbox: { path: "mail-port", example: 2525, question: "für Fritzbox-Mails", after: "In bereits eingerichteten Fritzboxen beim Push-Service den SMTP-Server anpassen." },
};

function renderPortField(box, port, kind = "ha") {
  box.innerHTML = `<span class="port-field"><input type="number" min="1024" max="65535" value="${esc(port || "")}" placeholder="z. B. ${PORTS[kind].example}">
    <button type="button" class="small ghost">${port ? "Ändern" : "Festlegen"}</button></span>`;
  box.querySelector("button").addEventListener("click", () => setLanPort(box.querySelector("input").value, kind));
}

async function setLanPort(value, kind = "ha") {
  const port = Number(value);
  if (!port) return;
  const p = PORTS[kind];
  if (!confirm(`Port ${port} ${p.question} festlegen?\n\nDie App startet dafür neu (etwa eine Minute). ${p.after}`)) return;
  try {
    await api(p.path, "POST", { port });
    alert("Port gespeichert. Die App startet jetzt neu; danach die Seite neu laden.");
  } catch (e) { alert(e.message); }
}

function updateKind() {
  const ha = form.kind.value === "ha";
  const sync = form.kind.value === "sync";
  const shelly = form.kind.value === "shelly";
  const fritzbox = form.kind.value === "fritzbox";
  $("#ha-fields").classList.toggle("hidden", !ha || !!editing);
  $("#sync-fields").classList.toggle("hidden", !sync || !!editing);
  $("#shelly-fields").classList.toggle("hidden", !shelly);
  $("#fritzbox-fields").classList.toggle("hidden", !fritzbox);
  $("#ssh-fields").classList.toggle("hidden", ha || sync || shelly || fritzbox);
  $("#allowed-label").classList.toggle("hidden", shelly);
  form.public_key.required = !ha && !sync && !shelly && !fritzbox;
  form.address.required = shelly;
  if (!editing) F("name").placeholder = shelly ? "z. B. kueche-schalter (wird zu shelly-…)" : fritzbox ? "z. B. 7520 (wird zu fritzbox-…)" : "z. B. seoka";
  form.allowed_mode.querySelector('[value="detected"]').hidden = !ha;
  if (!ha && form.allowed_mode.value === "detected") form.allowed_mode.value = "any";
  updateAllowed();
}

function updateAllowed() {
  const mode = form.allowed_mode.value;
  const edited = editing && state.clients.find((x) => x.name === editing);
  form.allowed_from.classList.toggle("hidden", mode === "any" || mode === "detected");
  form.allowed_from.placeholder = mode === "static" ? "z. B. 192.168.1.20" : "z. B. 192.168.1.0/24";
  const known = edited && edited.allowed_mode === "detected" && edited.allowed_from;
  $("#allowed-hint").innerHTML = mode === "detected"
    ? (known ? `Erkannt: <code>${esc(known)}</code> <label class="inline"><input type="checkbox" name="redetect"> neu erkennen</label>`
      : "Die Adresse der ersten Verbindung gilt danach fest.")
    : mode === "any" ? "" : mode === "static" ? "Eine IP." : "IPs oder Netze, mit Komma getrennt.";
}

const form = $("#client-form");
const F = (n) => form.elements[n];

function updateShellyOptions() {
  $("#shelly-reboot-options").classList.toggle("hidden", !form.reboot_allowed.checked);
  $("#reboot-watts-label").classList.toggle("hidden", form.reboot_condition.value !== "watts");
}
form.reboot_allowed.addEventListener("change", updateShellyOptions);
form.reboot_condition.addEventListener("change", updateShellyOptions);

function openClientForm(name, kind) {
  editing = name || null;
  form.reset();
  $("#client-form-error").classList.add("hidden");
  $("#setup-card").classList.add("hidden");
  const edited = editing && state.clients.find((x) => x.name === editing);
  $("#client-form-title").textContent = edited ? `„${clientTitle(edited)}“ bearbeiten` : `${KIND_LABEL[kind] || "Client"} hinzufügen`;
  $("#key-fingerprint").textContent = edited && edited.fingerprint ? `Jetzt: ${edited.fingerprint}, hinterlegt seit ${when(edited.key_since)}` : "";
  F("title").placeholder = edited && edited.local ? "Dieses Home Assistant" : "z. B. Garten-HA";
  F("name").disabled = !!editing;
  form.kind.disabled = !!editing;
  $("#kind-label").classList.toggle("hidden", !!editing);
  if (editing) {
    const c = state.clients.find((x) => x.name === editing);
    F("name").value = c.name;
    form.kind.value = c.kind || "ssh";
    form.public_key.value = c.public_key || "";
    form.retention.value = c.retention;
    for (const k of ["hourly", "daily", "weekly", "monthly", "yearly"]) form["keep_" + k].value = (c.keep || {})[k] || "";
    form.keep_within.value = c.keep_within || "";
    form.overdue_hours.value = c.overdue_hours;
    F("title").value = c.title || "";
    form.allowed_mode.value = c.allowed_mode || "any";
    form.allowed_from.value = c.allowed_mode === "detected" ? "" : c.allowed_from || "";
    form.address.value = c.address || "";
    form.port.value = c.kind === "shelly" && c.port !== 80 ? c.port : "";
    form.reboot_allowed.checked = c.reboot_allowed !== false;
    form.reboot_condition.value = c.reboot_only_when_off === false ? "watts" : "off";
    form.full_backup_from.value = c.full_backup_from || SHELLY_DEFAULTS.full_backup_from;
    form.full_backup_to.value = c.full_backup_to || SHELLY_DEFAULTS.full_backup_to;
    form.reboot_max_watts.value = c.reboot_max_watts ?? SHELLY_DEFAULTS.reboot_max_watts;
    form.store_decrypted.checked = !!c.store_decrypted;
    form.export_password.placeholder = c.export_password_set ? "gespeichert" : "noch keins";
  } else if (kind) {
    form.kind.value = kind;
  }
  if (!editing) form.export_password.placeholder = "noch keins";
  if (!editing && kind === "fritzbox") {
    form.overdue_hours.value = 0;
    form.retention.value = "alle";
  }
  if (!editing) {
    form.full_backup_from.value = SHELLY_DEFAULTS.full_backup_from;
    form.full_backup_to.value = SHELLY_DEFAULTS.full_backup_to;
    form.reboot_max_watts.value = SHELLY_DEFAULTS.reboot_max_watts;
  }
  updateShellyOptions();
  updateRetention();
  updateKind();
  renderHaConnection(edited);
  renderBackupKey(edited);
  renderSyncDevice(edited);
  $("#client-form-card").classList.remove("hidden");
  $("#add-client-card").classList.add("hidden");
  $("#client-form-card").scrollIntoView({ behavior: "smooth" });
}

function closeClientForm() {
  $("#client-form-card").classList.add("hidden");
  $("#add-client-card").classList.remove("hidden");
}

function updateRetention() {
  $("#custom-keep").classList.toggle("hidden", form.retention.value !== "custom");
}
form.retention.addEventListener("change", updateRetention);
form.kind.addEventListener("change", updateKind);
form.allowed_mode.addEventListener("change", updateAllowed);
const ADD_KIND_TEXT = {
  ssh: "Rechner, Server oder NAS sichern mit borg über einen SSH-Key. Die Aufbewahrung regelt die App.",
  ha: "Ein weiteres Home Assistant legt seine Backups über die Integration „Borg Server“ hier ab, mit eigenem Token. Die Aufbewahrung regelt die App.",
  sync: "Handy (Android), Windows-Rechner oder Mac ohne borg: Das Gerät schickt Ordner mit Syncthing hierher, die App sichert sie als Archiv. Die Aufbewahrung regelt die App.",
  shelly: "Ein Shelly im Heimnetz: Die App holt jeden Tag seine Einstellungen und im Zeitfenster das volle Backup. Mehrere auf einmal: Einstellungen → Shellys suchen.",
  fritzbox: "Eine Fritzbox schickt ihre Einstellungen per Push-Service-Mail hierher, vor jedem FRITZ!OS-Update und vor dem Zurücksetzen. Die App legt jede Sicherung als Archiv ab.",
};
const ADD_PORT_NOTE = {
  ha: "Dafür braucht die App einen Port im LAN, über den das andere Home Assistant sie erreicht.",
  sync: "Dafür braucht die App einen Port im LAN, über den sich die Geräte mit Syncthing verbinden (üblich: 22000).",
  fritzbox: "Dafür braucht die App einen Port im LAN, an den die Fritzbox ihre Mails schickt (z. B. 2525).",
};
function updateAddKind() {
  const kind = $("#add-kind").value;
  const needsPort = state && ((kind === "ha" && !state.lan_port) || (kind === "sync" && !state.sync_port)
    || (kind === "fritzbox" && !state.mail_port));
  $("#add-kind-text").textContent = ADD_KIND_TEXT[kind] || "";
  $("#add-port-note").textContent = ADD_PORT_NOTE[kind] || "";
  $("#btn-add-client").classList.toggle("hidden", !!needsPort);
  $("#add-port").classList.toggle("hidden", !needsPort);
  if (needsPort) renderPortField($("#add-port-field"), null, kind);
}
$("#add-kind").addEventListener("change", updateAddKind);
$("#btn-add-client").addEventListener("click", () => openClientForm(null, $("#add-kind").value));
updateAddKind();
$("#btn-cancel-client").addEventListener("click", closeClientForm);

form.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const f = form;
  const keep = {};
  for (const k of ["hourly", "daily", "weekly", "monthly", "yearly"]) if (f["keep_" + k].value) keep[k] = +f["keep_" + k].value;
  const common = { name: F("name").value.trim(), kind: f.kind.value, title: F("title").value.trim(),
    overdue_hours: +f.overdue_hours.value || 0, allowed_mode: f.allowed_mode.value, allowed_from: f.allowed_from.value.trim(),
    redetect: !!(f.redetect && f.redetect.checked),
    retention: f.retention.value, keep, keep_within: f.keep_within.value.trim() };
  const body = f.kind.value === "ssh" ? { ...common, public_key: f.public_key.value.trim() }
    : f.kind.value === "shelly" ? { ...common, address: f.address.value.trim(), port: f.port.value.trim(), reboot_allowed: f.reboot_allowed.checked,
        reboot_only_when_off: f.reboot_condition.value === "off", full_backup_from: f.full_backup_from.value,
        full_backup_to: f.full_backup_to.value, reboot_max_watts: f.reboot_max_watts.value.trim() }
    : f.kind.value === "fritzbox" ? { ...common, store_decrypted: f.store_decrypted.checked, export_password: f.export_password.value }
    : common;
  try {
    const c = editing ? await api("clients/" + encodeURIComponent(editing), "POST", body) : await api("clients", "POST", body);
    closeClientForm();
    await load();
    showSetup(c.name, c.setup, c.kind);
  } catch (e) {
    $("#client-form-error").textContent = e.message;
    $("#client-form-error").classList.remove("hidden");
  }
});

async function showSetup(name, setup, kind) {
  if (!setup) {
    const c = await api("clients/" + encodeURIComponent(name));
    setup = c.setup;
    kind = c.kind;
  }
  $("#setup-name").textContent = `„${name}“`;
  $("#setup-hint-ssh").classList.toggle("hidden", kind !== "ssh");
  $("#setup-hint-ha").classList.toggle("hidden", kind !== "ha");
  $("#setup-hint-sync").classList.toggle("hidden", kind !== "sync");
  $("#setup-hint-fritzbox").classList.toggle("hidden", kind !== "fritzbox");
  $("#setup-password-note").classList.toggle("hidden", !setup.password);
  $("#setup-sync").classList.toggle("hidden", kind !== "sync");
  $("#setup-script").classList.toggle("hidden", kind === "sync");
  $("#btn-copy-setup").classList.toggle("hidden", kind === "sync");
  if (kind === "sync") renderSyncSetup(name, setup);
  $("#setup-token-note").classList.toggle("hidden", !setup.token);
  $("#setup-script").textContent = setup.script;
  $("#setup-card").classList.remove("hidden");
  $("#setup-card").scrollIntoView({ behavior: "smooth" });
}
$("#btn-copy-setup").addEventListener("click", (e) => copyText($("#setup-script").textContent, e.target));
$("#btn-copy-sync-id").addEventListener("click", (e) => copyText($("#sync-server-id").textContent, e.target));
$("#btn-copy-sync-address").addEventListener("click", (e) => copyText($("#sync-address").textContent, e.target));

let syncSetupTimer = null;

function renderSyncSetup(name, setup) {
  clearTimeout(syncSetupTimer);
  $("#sync-server-id").textContent = setup.server_id || "erscheint, sobald Syncthing läuft (einige Sekunden)";
  $("#sync-address").textContent = setup.address || "erst den Port festlegen";
  $("#sync-qr").classList.toggle("hidden", !setup.server_id);
  if (setup.server_id) $("#sync-qr").src = "api/sync/qr?t=" + Date.now();
  renderPending($("#sync-pending"), name);
  if (!setup.server_id) syncSetupTimer = setTimeout(() => refreshSyncSetup(name), 3000);
}

async function refreshSyncSetup(name) {
  if ($("#setup-card").classList.contains("hidden") || $("#setup-name").textContent !== `„${name}“`) return;
  try {
    const c = await api("clients/" + encodeURIComponent(name));
    renderSyncSetup(name, c.setup);
  } catch (e) {
    syncSetupTimer = setTimeout(() => refreshSyncSetup(name), 10000);
  }
}

function pendingHtml(name) {
  const c = state.clients.find((x) => x.name === name) || {};
  if (c.device_id) return `<p class="note">Gekoppelt mit <code>${esc(c.device_id)}</code>. Jetzt auf dem Gerät Ordner als „Nur senden“ mit diesem Server teilen.</p>`;
  const pending = (state.sync || {}).pending || [];
  if (!pending.length) return `<p class="note">Noch kein Gerät gemeldet. Nach dem Hinzufügen auf dem Gerät hier „Aktualisieren“ drücken.
    <button type="button" class="small ghost" data-refresh-pending>Aktualisieren</button></p>`;
  return `<p class="note">Diese Geräte haben sich gemeldet. Nur das eigene übernehmen (Name und ID mit dem Gerät vergleichen):</p>` +
    pending.map((p) => `<div class="pending"><span><b>${esc(p.name || "ohne Namen")}</b> · ${esc(p.address)}<br><code>${esc(p.device_id)}</code></span>
      <button type="button" class="small" data-pair="${esc(p.device_id)}">Übernehmen</button></div>`).join("");
}

function renderPending(box, name) {
  box.innerHTML = pendingHtml(name);
  box.querySelectorAll("[data-pair]").forEach((b) => b.addEventListener("click", () => pairDevice(name, b.dataset.pair, box)));
  box.querySelectorAll("[data-refresh-pending]").forEach((b) => b.addEventListener("click", async () => { await load(); renderPending(box, name); }));
}

async function pairDevice(name, deviceId, box) {
  try {
    await api("clients/" + encodeURIComponent(name) + "/device", "POST", { device_id: deviceId });
    await load();
    if (box) renderPending(box, name);
    renderSyncDevice(state.clients.find((x) => x.name === name && editing === name));
  } catch (e) { alert(e.message); }
}

function renderSyncDevice(client) {
  const box = $("#sync-device");
  box.classList.toggle("hidden", !client || client.kind !== "sync");
  if (box.classList.contains("hidden")) return;
  const body = $("#sync-device-body");
  if (client.device_id) {
    body.innerHTML = `<p><code>${esc(client.device_id)}</code></p>
      <div class="actions"><button type="button" class="small ghost" id="sync-unpair">Gerät lösen</button></div>
      <small>Gelöst: das Gerät verbindet sich nicht mehr; Eingang und Archive bleiben.</small>`;
    $("#sync-unpair").addEventListener("click", () => {
      if (confirm("Gerät von diesem Client lösen? Danach lässt sich ein anderes (oder dasselbe) Gerät neu übernehmen.")) pairDevice(client.name, "");
    });
    return;
  }
  body.innerHTML = `<div id="sync-device-pending"></div>
    <label>Oder Geräte-ID von Hand<input id="sync-device-id" placeholder="XXXXXXX-XXXXXXX-…"></label>
    <div class="actions"><button type="button" class="small ghost" id="sync-pair-manual">Zuordnen</button></div>`;
  renderPending($("#sync-device-pending"), client.name);
  $("#sync-pair-manual").addEventListener("click", () => pairDevice(client.name, $("#sync-device-id").value.trim()));
}
$("#btn-close-setup").addEventListener("click", () => $("#setup-card").classList.add("hidden"));


async function deleteClient(name) {
  if (!confirm(`Zugang für „${name}“ entfernen?\n\nDer Client kann sich danach nicht mehr verbinden. Seine Backups bleiben im Repo, werden aber nicht mehr aufgeräumt.`)) return;
  try { await api("clients/" + encodeURIComponent(name), "DELETE"); load(); } catch (e) { alert(e.message); }
}


// Backups --------------------------------------------------------------
let bkFilter = "";
let bkData = null;

async function loadBackups() {
  try {
    bkData = await api("archives");
  } catch (e) {
    $("#bk-list").innerHTML = `<div class="error">${esc(e.message)}</div>`;
    return;
  }
  const sel = $("#bk-filter");
  const names = [...new Set([...bkData.clients, ...bkData.archives.map((a) => a.client).filter(Boolean)])].sort();
  sel.innerHTML = `<option value="">alle</option>` + names.map((n) => `<option>${esc(n)}</option>`).join("");
  sel.value = names.includes(bkFilter) ? bkFilter : "";
  renderBackups();
}

const bkSel = new Set();

function spaceText(n) {
  const sp = bkData.space || {};
  const v = (sp.per_archive || {})[n];
  return v ? `exklusiv ${size(v.exclusive)} · gemeinsam ${size(v.shared)}` : "Belegung wird berechnet";
}

// Was das Löschen der Auswahl (plus compact) freigäbe und was davon weiter gebraucht wird
function selectionSpace() {
  const sp = bkData.space || {};
  const names = sp.archives || {};
  const missing = [...bkSel].filter((n) => !(n in names)).length;
  const byAid = {};
  for (const [n, aid] of Object.entries(names)) (byAid[aid] = byAid[aid] || []).push(n);
  const full = new Set(), touched = new Set();
  for (const n of bkSel) if (n in names) touched.add(names[n]);
  for (const aid of touched) if (byAid[aid].every((n) => bkSel.has(n))) full.add(aid);
  let freed = 0, shared = 0;
  for (const [members, cs] of sp.groups || []) {
    if (members.every((a) => full.has(a))) freed += cs;
    else if (members.some((a) => touched.has(a))) shared += cs;
  }
  return { freed, shared, missing };
}

function renderSelection() {
  for (const n of [...bkSel]) if (!bkData.archives.some((a) => a.name === n)) bkSel.delete(n);
  $("#bk-sel").classList.toggle("hidden", !bkSel.size);
  if (!bkSel.size) return;
  const s = selectionSpace();
  $("#bk-sel-text").innerHTML = `<b>${bkSel.size} gewählt</b> · Löschen gäbe <b>${size(s.freed)}</b> frei` +
    ` · ${size(s.shared)} bleiben (von anderen Archiven mitgenutzt)` +
    (s.missing ? `<br><small>${s.missing} der gewählten sind noch nicht ausgewertet, frei würde mindestens das.</small>` : "");
}

function renderBackups() {
  const list = bkData.archives.filter((a) => !bkFilter || a.client === bkFilter);
  const done = list.filter((a) => !a.checkpoint);
  const sp = bkData.space || {};
  const pending = (sp.missing || []).length;
  $("#bk-info").textContent = `${done.length} Backup(s)` + (list.length > done.length ? `, ${list.length - done.length} unvollständig` : "") +
    ". Neueste zuerst." + (sp.total != null ? ` Daten im Repo: ${size(sp.total)}.` : "") +
    (pending ? ` Belegung: ${pending} Archiv(e) noch nicht ausgewertet${sp.scanning ? " (liest gerade " + sp.scanning + ")" : ""}.` : "") +
    (sp.error ? ` Belegung: ${sp.error}` : "");
  $("#bk-list").innerHTML = list.map((a) => `<div class="bk sel">
      <input type="checkbox" aria-label="auswählen" data-sel="${esc(a.name)}" ${bkSel.has(a.name) ? "checked" : ""}>
      <div><b>${when(a.time)}</b> · ${esc(a.client || "?")}${a.checkpoint ? " " + badge("unvollständig", "warn") : ""}
        <div class="sub"><code>${esc(a.name)}</code>${a.ha_name ? " · " + esc(a.ha_name) : ""} · ${size(a.size)}${a.nfiles != null ? " · " + a.nfiles + " Dateien" : ""}</div>
        <div class="space">${spaceText(a.name)}</div></div>
      <div>${a.checkpoint ? "" : `<button class="small ghost" data-dl="${esc(a.name)}">Herunterladen</button>`}</div>
    </div>`).join("") || `<div class="muted">Keine Backups.</div>`;
  $("#bk-list").querySelectorAll("[data-dl]").forEach((b) => b.addEventListener("click", () => openDownload(b.dataset.dl)));
  $("#bk-list").querySelectorAll("[data-sel]").forEach((b) => b.addEventListener("change", () => {
    if (b.checked) bkSel.add(b.dataset.sel); else bkSel.delete(b.dataset.sel);
    renderSelection();
  }));
  renderSelection();
}
$("#btn-bk-all").addEventListener("click", () => {
  bkData.archives.filter((a) => !bkFilter || a.client === bkFilter).forEach((a) => bkSel.add(a.name));
  renderBackups();
});
$("#btn-bk-none").addEventListener("click", () => { bkSel.clear(); renderBackups(); });
$("#btn-bk-delete").addEventListener("click", async () => {
  const names = [...bkSel];
  const s = selectionSpace();
  const ha = names.filter((n) => isHa((bkData.archives.find((a) => a.name === n) || {}).client)).length;
  if (!confirm(`${names.length} Archiv(e) endgültig löschen?\n\nFrei würden ${size(s.freed)}${s.missing ? " (mindestens)" : ""}.` +
    (ha ? `\n${ha} davon sind Home-Assistant-Backups; sie verschwinden auch aus der Liste in Home Assistant.` : ""))) return;
  try {
    await api("archives/delete", "POST", { names, compact: $("#bk-compact").checked });
    bkSel.clear();
    show("overview");
    load();
  } catch (e) { alert(e.message); }
});
$("#bk-filter").addEventListener("change", (e) => { bkFilter = e.target.value; renderBackups(); });

let dlArchive = null;
function openDownload(name) {
  dlArchive = bkData.archives.find((a) => a.name === name);
  $("#dl-name").textContent = name;
  $("#dl-format").querySelector('[value="ha"]').disabled = !isHa(dlArchive.client);
  $("#dl-format").querySelector('[value="ha-newkey"]').disabled = !isHa(dlArchive.client);
  $("#dl-format").querySelector('[value="shelly"]').disabled = !String(dlArchive.client || "").startsWith("shelly-");
  $("#dl-format").querySelector('[value="fritzbox"]').disabled = !String(dlArchive.client || "").startsWith("fritzbox-");
  $("#dl-secret").classList.add("hidden");
  $("#dl-secret-value").textContent = "";
  $("#dl-format").value = "tar.gz";
  $("#dl-password").value = "";
  $("#dl-status").textContent = "";
  $("#dl-error").classList.add("hidden");
  $("#dl-link").classList.add("hidden");
  $("#btn-dl-start").disabled = false;
  updateDlForm();
  $("#dl-card").classList.remove("hidden");
  $("#dl-card").scrollIntoView({ behavior: "smooth" });
}
function updateDlForm() {
  const f = $("#dl-format").value;
  $("#dl-password").disabled = !["zip", "7z"].includes(f);
  if ($("#dl-password").disabled) $("#dl-password").value = "";
}
$("#dl-format").addEventListener("change", updateDlForm);
function showDlSecret(d) {
  $("#dl-secret").classList.toggle("hidden", !d.secret);
  if (!d.secret) return;
  $("#dl-secret-text").textContent = d.fmt === "fritzbox"
    ? "Neues Kennwort der Sicherungsdatei. Beim Einspielen in der Fritzbox (System → Sicherung → Wiederherstellen) eingeben. Es wird nur jetzt angezeigt:"
    : "Neuer Schlüssel des Backups. Beim Wiederherstellen in Home Assistant eingeben. Er wird nur jetzt angezeigt:";
  $("#dl-secret-value").textContent = d.secret;
}
$("#btn-dl-secret-copy").addEventListener("click", (e) => copyText($("#dl-secret-value").textContent, e.target));
$("#btn-dl-close").addEventListener("click", () => $("#dl-card").classList.add("hidden"));
$("#btn-dl-start").addEventListener("click", async () => {
  $("#dl-error").classList.add("hidden");
  $("#btn-dl-start").disabled = true;
  try {
    let d = await api("downloads", "POST", { archive: dlArchive.name, format: $("#dl-format").value, password: $("#dl-password").value });
    while (d.state === "läuft") {
      $("#dl-status").textContent = "Wird vorbereitet … (bei großen Backups dauert das)";
      await new Promise((r) => setTimeout(r, 3000));
      d = await api("downloads/" + d.token);
    }
    if (d.state !== "bereit") throw new Error(d.message || "Fehlgeschlagen");
    const link = $("#dl-link");
    link.href = "api/downloads/" + d.token + "/file";
    link.setAttribute("download", d.filename);
    link.classList.remove("hidden");
    $("#dl-status").textContent = `${d.filename} ist bereit${d.fmt === "tar.gz" ? "" : " (" + size(d.size) + ", 24 Stunden lang)"}.`;
    showDlSecret(d);
    link.click();
  } catch (e) {
    $("#dl-error").textContent = e.message;
    $("#dl-error").classList.remove("hidden");
  } finally {
    $("#btn-dl-start").disabled = false;
  }
});

// Platte ---------------------------------------------------------------
let diskInfo = null;

async function loadDisks() {
  $("#disk-list").innerHTML = `<div class="muted">Prüfe Platten (nur lesend) …</div>`;
  try {
    diskInfo = await api("disks");
  } catch (e) {
    $("#disk-list").innerHTML = `<div class="error">${esc(e.message)}</div>`;
    return;
  }
  const shown = diskInfo.disks.filter((d) => d.readable || d.selected);
  const hidden = diskInfo.disks.filter((d) => !d.readable && !d.selected);
  $("#disk-list").innerHTML = (shown.map(renderDisk).join("") ||
    `<div class="card muted">Keine Platten gefunden.</div>`) +
    (hidden.length ? `<div class="card"><h2>Weitere Platten</h2><p class="muted">Kein Zugriff: Home Assistant gibt nur die in der Konfiguration gewählte Platte frei.</p>` +
      hidden.map((d) => `<div class="row"><span>${esc(d.model || d.name)}${d.model ? ` <span class="muted">${esc(d.name)}</span>` : ""}</span><span class="muted">${size(d.size)} · ${esc(d.tran || "?")}</span></div>`).join("") + `</div>` : "");
  const sel = diskInfo.disks.find((d) => d.selected);
  $("#format-card").classList.toggle("hidden", !sel || sel.system || !sel.readable);
  if (sel) {
    $("#fmt-disk").textContent = `${sel.model || sel.name} (${size(sel.size)})`;
    $("#fmt-name").textContent = sel.name;
    const unknown = sel.partitions.some((p) => !p.readable);
    $("#fmt-unchecked-row").classList.toggle("hidden", !unknown);
    $("#fmt-confirm").value = "";
    updateFormatButton();
  }
}

function contentHtml(c) {
  if (!c) return "";
  if (c.error) return `<div class="muted">${esc(c.error)}</div>`;
  const pct = c.total ? Math.round((100 * c.used) / c.total) : 0;
  return `<div class="bar ${pct > 85 ? "high" : ""}"><div style="width:${pct}%"></div></div>
    <div class="row muted"><span>${size(c.used)} belegt (${pct} %)</span><span>${size(c.free)} frei</span></div>
    <div class="top">${c.count ? esc(c.top.join("  ")) + (c.count > c.top.length ? " …" : "") : "leer"}</div>`;
}

function renderDisk(d) {
  const head = `<div class="row"><h2>${esc(d.model || d.name)}${d.model ? ` <span class="muted">${esc(d.name)}</span>` : ""}</h2>
    <span>${d.selected ? badge("ausgewählt", "ok") : ""} ${d.system ? badge("Systemplatte", "warn") : ""}</span></div>
    <div class="muted">${size(d.size)} · ${esc(d.tran || "?")}${d.serial ? " · " + esc(d.serial) : ""}</div>`;
  if (d.system) return `<div class="card">${head}<p class="muted">Home Assistant läuft auf dieser Platte. Sie wird nie verändert.</p></div>`;
  if (!d.readable) return `<div class="card">${head}<p class="muted">Kein Zugriff. Home Assistant gibt nur die in der Konfiguration ausgewählte Platte frei.</p></div>`;
  let body = "";
  if (d.fs) body += `<div class="part"><b>${esc(d.fs.type)}</b> direkt auf der Platte${d.fs.label ? ", Label " + esc(d.fs.label) : ""}
      ${d.fs.content && d.fs.content.in_use ? badge("in Benutzung", "ok") : ""}${contentHtml(d.fs.content)}</div>`;
  for (const p of d.partitions) {
    body += `<div class="part"><div class="row"><b>${esc(p.name)}</b><span class="muted">${size(p.size)}</span></div>`;
    if (!p.readable) body += `<div class="muted">nicht lesbar, Inhalt unbekannt${p.gpt_name ? " (Name in der Tabelle: " + esc(p.gpt_name) + ")" : ""}</div>`;
    else body += `<div>${esc(p.fs || "kein Dateisystem")}${p.label ? ", Label " + esc(p.label) : ""}</div>${contentHtml(p.content)}`;
    body += `</div>`;
  }
  if (!d.fs && !d.partitions.length) body = `<p class="muted">Leer: keine Partitionen, kein Dateisystem.</p>`;
  return `<div class="card">${head}${body}</div>`;
}

function updateFormatButton() {
  const sel = diskInfo && diskInfo.disks.find((d) => d.selected);
  const unknown = sel && sel.partitions.some((p) => !p.readable);
  $("#btn-format").disabled = !sel || $("#fmt-confirm").value.trim() !== sel.name || (unknown && !$("#fmt-unchecked").checked);
}
$("#fmt-confirm").addEventListener("input", updateFormatButton);
$("#fmt-unchecked").addEventListener("change", updateFormatButton);

$("#btn-format").addEventListener("click", async () => {
  $("#fmt-error").classList.add("hidden");
  try {
    const job = await api("format", "POST", {
      confirm: $("#fmt-confirm").value.trim(), filesystem: $("#fmt-fs").value,
      label: $("#fmt-label").value.trim(), unchecked: $("#fmt-unchecked").checked,
    });
    $("#btn-format").disabled = true;
    $("#disk-list").innerHTML = `<div class="card">Formatiere … das kann einige Minuten dauern.</div>`;
    waitJob(job.id, () => { loadDisks(); load(); });
  } catch (e) {
    $("#fmt-error").textContent = e.message;
    $("#fmt-error").classList.remove("hidden");
  }
});

async function waitJob(id, done) {
  for (;;) {
    await new Promise((r) => setTimeout(r, 2000));
    const s = await api("state").catch(() => null);
    const j = s && s.jobs.find((x) => x.id === id);
    if (j && j.state !== "läuft") {
      if (j.state === "fehler") alert("Fehler: " + j.message);
      return done(j);
    }
  }
}

// Einstellungen --------------------------------------------------------
const sform = $("#settings-form");
let previewTimer = null;
function updateTemplateExample() {
  clearTimeout(previewTimer);
  previewTimer = setTimeout(async () => {
    const r = await api("template-preview?t=" + encodeURIComponent(sform.archive_template.value)).catch((e) => ({ error: e.message }));
    const el = $("#template-example");
    el.textContent = r.error ? r.error : "Beispiel: " + r.example;
    el.classList.toggle("error", !!r.error);
  }, 250);
}
sform.archive_template.addEventListener("input", updateTemplateExample);

$("#template-info").addEventListener("toggle", async (ev) => {
  const box = $("#template-help");
  if (!ev.target.open || box.innerHTML) return;
  const h = await api("template-help");
  const row = (a, b, c) => `<tr><td><code>${esc(a)}</code></td><td>${esc(b)}</td><td><code>${esc(c)}</code></td></tr>`;
  box.innerHTML = `<h3>Variablen</h3><table class="help"><tr><th>Variable</th><th>Bedeutung</th><th>jetzt</th></tr>
      ${h.variables.map((v) => row(v.example, v.text, v.value)).join("")}</table>
    <h3>Datumsformat (in {now:…}, {utcnow:…}, {end:…})</h3><table class="help"><tr><th>Kürzel</th><th>Bedeutung</th><th>jetzt</th></tr>
      ${h.tokens.map((t) => row(t.token, t.text, t.value)).join("")}</table>
    <ul>${h.notes.map((n) => `<li>${esc(n)}</li>`).join("")}</ul>
    <p class="muted">Beispiele: <code>{clientname}-{now:YYYY-MM-DD-HH-mm-ss}</code>, <code>{clientname}-{now:YYYY-[Q]Q}</code>,
      <code>{clientname}-{now:GGGG-[KW]WW}</code>, <code>{clientname}-{counter:5}-{now:YYYYMMDD-HHmmss.SSS}</code></p>`;
});

function renderBufferRecommendation(r) {
  const box = $("#buffer-recommendation");
  box.innerHTML = r
    ? `Empfohlen: <b>${r.gib} GiB</b>, ${esc(r.reason)}. <button type="button" class="small ghost" id="btn-buffer-take">Übernehmen</button>`
    : "Empfehlung folgt, sobald Backups übertragen wurden.";
  if (r) $("#btn-buffer-take").addEventListener("click", () => { sform.buffer_gib.value = r.gib; });
}

function attachInfoToTitles() {
  document.querySelectorAll("details.info").forEach((details) => {
    const title = precedingTitle(details);
    if (!title) return;
    const label = details.querySelector("summary").textContent;
    title.classList.add("with-info");
    title.insertAdjacentHTML("beforeend", `<button type="button" class="info-btn" title="${esc(label)}" aria-label="${esc(label)}">i</button>`);
    title.lastElementChild.addEventListener("click", () => { details.open = !details.open; });
    title.after(details);
  });
}

function precedingTitle(el) {
  let node = el.previousElementSibling;
  while (node && !["H2", "H3"].includes(node.tagName)) node = node.previousElementSibling;
  return node;
}
attachInfoToTitles();
let mqttSetup = { groups: {}, clients: [], connected: {} };

function brokerBadge(b) {
  if (!b.enabled) return `<span class="badge">aus</span>`;
  if (!b.id || !(b.id in mqttSetup.connected)) return `<span class="badge">nach dem Speichern</span>`;
  return mqttSetup.connected[b.id] ? `<span class="badge ok">verbunden</span>` : `<span class="badge warn">nicht verbunden</span>`;
}

function brokerHtml(b) {
  const own = b.source !== "supervisor";
  const only = Array.isArray(b.clients);
  const field = (label, f, value, attrs = "") =>
    `<label>${label}<input data-f="${f}" value="${esc(value)}" ${attrs}></label>`;
  const box = (attr, label, on) => `<label class="check"><input type="checkbox" ${attr} ${on ? "checked" : ""}><span>${esc(label)}</span></label>`;
  return `<div class="broker" data-id="${esc(b.id || "")}" data-source="${esc(b.source || "own")}">
    <div class="broker-row">
      <input type="checkbox" data-f="enabled" ${b.enabled ? "checked" : ""} title="an/aus" aria-label="an/aus">
      <b>${esc(b.name || "Neuer Broker")}</b>
      <span class="muted">${esc(brokerAddress(b))}</span>
      <span>${brokerBadge(b)}</span>
      <span class="muted">${esc(brokerDataText(b))}</span>
      <button type="button" class="ghost small" data-edit-broker>Bearbeiten</button>
    </div>
    <div class="broker-edit${b.id ? " hidden" : ""}">
    ${own ? `<div class="grid">
      ${field("Name", "name", b.name || "", 'maxlength="40" placeholder="wie Adresse"')}
      ${field("Adresse", "host", b.host || "", 'spellcheck="false" autocapitalize="off" placeholder="Hostname oder IP"')}
      ${field("Port", "port", b.port || 1883, 'type="number" min="1" max="65535" step="1"')}
      ${field("Benutzer", "user", b.user || "", 'autocomplete="off"')}
      <label>Passwort<input data-f="password" type="password" autocomplete="new-password"
        placeholder="${b.password_set ? "gespeichert" : ""}"></label>
      ${box('data-f="tls"', "TLS", b.tls)}
    </div>` : ""}
    <div class="chips">${Object.entries(mqttSetup.groups).map(([g, label]) => box(`data-group="${esc(g)}"`, label, (b.data || []).includes(g))).join("")}</div>
    <div class="broker-clients${(b.data || []).includes("clients") ? "" : " hidden"}">
      <label class="inline">Clients
        <select data-f="clients-mode"><option value="all">alle</option><option value="only" ${only ? "selected" : ""}>nur gewählte</option></select>
      </label>
      <div class="chips${only ? "" : " hidden"}">${mqttSetup.clients.map((c) => box(`data-client="${esc(c)}"`, c, only && b.clients.includes(c))).join("")}</div>
    </div>
    ${own ? `<div class="actions"><button type="button" class="ghost small" data-remove-broker>Broker entfernen</button></div>` : ""}
    </div>
  </div>`;
}

function brokerAddress(b) {
  if (b.source === "supervisor") return "dieser Host";
  return b.host ? `${b.host}:${b.port || 1883}` : "";
}

function brokerDataText(b) {
  const groups = (b.data || []).map((g) => g === "clients" && Array.isArray(b.clients)
    ? `${mqttSetup.groups[g]} (${b.clients.length})` : mqttSetup.groups[g]).filter(Boolean);
  return groups.length ? groups.join(", ") : "keine Daten";
}

function readBroker(el) {
  const v = (f) => el.querySelector(`[data-f="${f}"]`);
  const only = v("clients-mode").value === "only";
  const b = {
    id: el.dataset.id, enabled: v("enabled").checked,
    data: [...el.querySelectorAll("[data-group]")].filter((i) => i.checked).map((i) => i.dataset.group),
    clients: only ? [...el.querySelectorAll("[data-client]")].filter((i) => i.checked).map((i) => i.dataset.client) : null,
  };
  if (el.dataset.source !== "supervisor") {
    Object.assign(b, { name: v("name").value.trim(), host: v("host").value.trim(), port: Number(v("port").value) || 1883,
      user: v("user").value.trim(), password: v("password").value, tls: v("tls").checked });
  }
  return b;
}

$("#btn-add-broker").addEventListener("click", () => {
  $("#mqtt-brokers").insertAdjacentHTML("beforeend",
    brokerHtml({ source: "own", enabled: true, port: 1883, data: Object.keys(mqttSetup.groups), clients: null }));
});
$("#mqtt-brokers").addEventListener("change", (ev) => {
  const broker = ev.target.closest(".broker");
  if (ev.target.dataset.group === "clients") broker.querySelector(".broker-clients").classList.toggle("hidden", !ev.target.checked);
  if (ev.target.dataset.f === "clients-mode") broker.querySelector(".broker-clients .chips").classList.toggle("hidden", ev.target.value !== "only");
});
$("#mqtt-brokers").addEventListener("click", (ev) => {
  const edit = ev.target.closest("[data-edit-broker]");
  if (edit) edit.closest(".broker").querySelector(".broker-edit").classList.toggle("hidden");
  const btn = ev.target.closest("[data-remove-broker]");
  if (btn && confirm("Broker entfernen? Nach dem Speichern verschwinden seine Geräte dort.")) {
    btn.closest(".broker").remove();
  }
});

$("#btn-shelly-scan").addEventListener("click", async (ev) => {
  const box = $("#shelly-scan");
  ev.target.disabled = true;
  box.innerHTML = "<small>Suche läuft …</small>";
  try {
    const r = await api("shelly/scan", "POST", { range: sform.shelly_range.value.trim() });
    renderShellyScan(r);
  } catch (e) {
    box.innerHTML = `<div class="error">${esc(e.message)}</div>`;
  } finally { ev.target.disabled = false; }
});

function renderShellyScan(r) {
  const box = $("#shelly-scan");
  const where = r.whole_network ? `Ganzes Heimnetz (${esc(r.range)}): ` : "";
  if (!r.found.length) { box.innerHTML = `<small>${where}${r.searched} Adressen gefragt, kein Shelly gefunden.</small>`; return; }
  box.innerHTML = `<small>${where}${r.searched} Adressen gefragt, ${r.found.length} Shellys gefunden:</small>` + r.found.map((d, i) => `
    <div class="job row"><span><b>${esc(d.name || d.id)}</b> · ${esc(d.address)} · ${esc(d.model || "")}${d.supports_backup === false ? " · nur Einstellungen" : ""}</span>
      <span>${d.client ? badge("schon da: " + d.client, "ok") : `<button type="button" class="small" data-take-shelly="${i}">Übernehmen</button>`}</span></div>`).join("");
  box.querySelectorAll("[data-take-shelly]").forEach((b) => b.addEventListener("click", async () => {
    const d = r.found[+b.dataset.takeShelly];
    try {
      const c = await api("clients", "POST", { kind: "shelly", name: d.suggested_name, title: d.name || "", address: d.address,
        ...SHELLY_DEFAULTS, retention: "standard", keep: {}, keep_within: "", overdue_hours: 26, allowed_mode: "any", allowed_from: "" });
      d.client = c.name;
      renderShellyScan(r);
      load();
    } catch (e) { alert(e.message); }
  }));
}

async function loadSettings() {
  const s = await api("settings");
  sform.client_host.value = s.client_host || "";
  sform.archive_template.value = s.archive_template || "";
  sform.check.value = s.check || "sun";
  sform.check_data.value = s.check_data ? "1" : "";
  sform.buffer_gib.value = s.buffer_gib || 20;
  sform.shelly_range.value = s.shelly_range || "";
  mqttSetup = { groups: s.mqtt_data_groups || {}, clients: s.client_names || [], connected: s.mqtt_connected || {} };
  $("#mqtt-brokers").innerHTML = (s.mqtt_brokers || []).map(brokerHtml).join("");
  const b = state && state.server && state.server.buffer;
  $("#buffer-info").textContent = b ? `Jetzt ${size(b.size)}, davon ${size(b.used)} belegt` +
    (b.wanted !== b.size ? ` · nächste Größe ${size(b.wanted)}` : "") + (b.limit ? ` (${b.limit})` : "") : "";
  renderBufferRecommendation(s.buffer_recommendation);
  updateTemplateExample();
  sform.client_host.placeholder = (s.detected_hosts || [])[0] || "automatisch";
  $("#detected-hosts").textContent = s.detected_hosts && s.detected_hosts.length
    ? "Erkannt: " + s.detected_hosts.join(", ") + ". Leer lassen für die erste." : "";
  if (state) {
    $("#server-info").innerHTML = `
      <dt>Version</dt><dd>${esc(state.version)}</dd>
      <dt>SSH-Port</dt><dd>${esc(state.port)}</dd>
      <dt>Host-Key</dt><dd><code>${esc(state.host_key)}</code></dd>
      <dt>Platte</dt><dd><code>${esc(state.disk_value || "keine")}</code></dd>
      <dt>Identität</dt><dd>${state.identity && state.identity.on_disk ? "auch auf der Platte (Umstecken an einen anderen Host möglich)" : "nur in der App"}</dd>
      <dt>Wartung</dt><dd>täglich ${esc(state.maintenance_time)} (App-Konfiguration)</dd>`;
    renderVault();
  }
}
$("#vault-show").onclick = showMasterKey;
$("#vault-hide").onclick = hideMasterKey;
$("#vault-copy").onclick = (e) => copyText($("#vault-key-text").textContent, e.target);
sform.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  try {
    const tpl = sform.archive_template.value.trim();
    if (state && tpl !== state.server.archive_template &&
        !confirm("Neues Namensschema: Alle vorhandenen Archive werden umbenannt. Weiter?")) return;
    await api("settings", "POST", {
      client_host: sform.client_host.value.trim(), archive_template: tpl,
      check: sform.check.value, check_data: sform.check_data.value === "1", buffer_gib: Number(sform.buffer_gib.value),
      shelly_range: sform.shelly_range.value.trim(),
      mqtt_brokers: [...document.querySelectorAll("#mqtt-brokers .broker")].map(readBroker),
    });
    $("#settings-error").classList.add("hidden");
    loadSettings();
  } catch (e) {
    $("#settings-error").textContent = e.message;
    $("#settings-error").classList.remove("hidden");
  }
});

show(["overview", "backups", "clients", "disk", "settings"].includes(location.hash.slice(1)) ? location.hash.slice(1) : "overview");
setInterval(() => { if (current === "overview") load(); }, 15000);
