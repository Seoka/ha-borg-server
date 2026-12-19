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
  if (!r.ok) throw new Error(data.error || tr("Fehler {status}", { status: r.status }));
  return data;
}

function size(b) {
  if (b == null) return "–";
  const u = ["B", "KiB", "MiB", "GiB", "TiB"];
  let i = 0;
  while (b >= 1024 && i < u.length - 1) { b /= 1024; i++; }
  return `${formatNumber(b, i >= 3 ? 1 : 0)} ${u[i]}`;
}

function ago(iso) {
  if (!iso) return tr("noch nie");
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (s < 90) return tr("gerade eben");
  if (s < 5400) return formatRelative(s / 60, "minute");
  if (s < 172800) return formatRelative(s / 3600, "hour");
  return formatRelative(s / 86400, "day");
}

function when(iso) {
  return iso ? formatDateTime(iso) : "–";
}

const CHECK = { never: tr("nie"), daily: tr("täglich"), mon: tr("montags"), tue: tr("dienstags"), wed: tr("mittwochs"), thu: tr("donnerstags"), fri: tr("freitags"), sat: tr("samstags"), sun: tr("sonntags") };
const RETENTION = { standard: tr("Standard"), lang: tr("Lang"), alle: tr("Alles behalten"), custom: tr("Eigene Regeln") };

function kindOfClient(name) { return ((state.clients || []).find((c) => c.name === name) || {}).kind; }
function badge(text, cls) { return `<span class="badge ${cls || ""}">${esc(text)}</span>`; }

async function copyText(text, btn) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const ta = document.createElement("textarea");
    ta.value = text; document.body.appendChild(ta); ta.select();
    document.execCommand("copy"); ta.remove();
  }
  const old = btn.textContent; btn.textContent = tr("Kopiert"); setTimeout(() => (btn.textContent = old), 1500);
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
  if (dev) el.innerHTML = tr("<b>DEVELOP</b>Version {version}", { version: esc(state.version) });
}

async function load() {
  try {
    state = await api("state");
    renderDevelop(); renderBanner(); renderServer(); renderRepos(); renderJobs(); renderClients();
  } catch (e) {
    $("#banner").textContent = `${tr("Keine Verbindung zur App:")} ` + e.message;
    $("#banner").classList.remove("hidden");
  }
}

function identityText(x) {
  return tr("Clients: {extra} · Host-Key …{host_key}", { extra: x.clients.length ? x.clients.map(esc).join(", ") : tr("keine"), host_key: esc(x.host_key || "?") }) +
    (x.saved_at ? ` ${tr("· gespeichert {saved_at}", { saved_at: esc(when(x.saved_at)) })}` : "");
}

function renderBanner() {
  const s = state.server;
  const b = $("#banner");
  const idc = state.identity && state.identity.conflict;
  const v = state.vault || {};
  if (v.status && v.status !== "open") {
    if (b.dataset.vault === v.status) return;
    b.dataset.vault = v.status;
    b.innerHTML = `${tr("<b>Tresor ist zu.</b> {extra} Bis er eingegeben ist, nimmt die App keine Backups an.", { extra: v.status === "wrong_key"
      ? tr("Der gespeicherte Hauptschlüssel passt nicht zu keys.kdbx.")
      : tr("Der Hauptschlüssel fehlt (neuer Host oder Wiederherstellung aus einem HA-Backup).") })}
      <label>${tr("Hauptschlüssel (die 64 Zeichen, die du aufbewahrt hast)")}<textarea id="vault-input" rows="3" autocomplete="off" spellcheck="false"></textarea></label>
      <label>${tr("… oder die Schlüsseldatei wählen, falls du sie heruntergeladen hast")}<input type="file" id="vault-file" accept=".keyx,.key,.xml,text/*"></label>
      <div class="row" style="justify-content:flex-start;gap:8px;margin-top:8px"><button type="button" id="vault-unlock">${tr("Tresor öffnen")}</button>
      <button type="button" class="ghost" id="vault-over">${tr("Ohne Schlüssel neu anfangen …")}</button></div>`;
    b.classList.remove("hidden");
    $("#vault-file").onchange = async (ev) => { const f = ev.target.files[0]; if (f) $("#vault-input").value = await f.text(); };
    $("#vault-unlock").onclick = unlockVault;
    $("#vault-over").onclick = startVaultOver;
    return;
  }
  delete b.dataset.vault;
  if (!s.mounted) {
    b.innerHTML = tr("Platte nicht eingehängt: {disk_error}. Backups sind gerade nicht möglich.", { disk_error: esc(s.disk_error || tr("unbekannt")) });
    b.classList.remove("hidden");
  } else if (idc) {
    b.innerHTML = `${tr("<b>Diese Platte gehört zu einer anderen Installation</b> (oder beide wurden geändert). Welche Identität (Host-Key, Clients, Einstellungen) soll gelten?")}
      <div>${tr("<small>Auf der Platte: {identity}</small>", { identity: identityText(idc.disk) })}</div>
      <div>${tr("<small>In dieser App: {identity}</small>", { identity: identityText(idc.data) })}</div>
      <div class="row" style="justify-content:flex-start;gap:8px;margin-top:8px"><button type="button" id="id-disk">${tr("Von der Platte übernehmen")}</button>
      <button type="button" class="ghost" id="id-data">${tr("Platte mit dieser App überschreiben")}</button></div>`;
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
  const answer = prompt(tr("Ohne Hauptschlüssel neu anfangen?\n\nDie App erzeugt neue Host-Keys (Clients müssen den neuen " +
    "Host-Key bestätigen), ein neues Token für Home Assistant und eine neue Syncthing-Geräte-ID (Handys neu koppeln). " +
    "Backup-Schlüssel der HA-Clients und MQTT-Passwörter sind neu einzutragen. Die Archive bleiben.\n\n" +
    "Zur Bestätigung NEU eintragen:"));
  if (answer === null) return;
  try {
    await api("vault/start-over", "POST", { confirm: answer.trim() });
    delete $("#banner").dataset.vault;
    load();
  } catch (e) { alert(e.message); }
}

async function showMasterKey() {
  if (!confirm(tr("Hauptschlüssel anzeigen? Wer ihn und eine Kopie von keys.kdbx hat, kann alle Geheimnisse der App lesen. " +
    "Zum sicheren Aufbewahren oder für einen Umzug."))) return;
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
  const label = { open: tr("offen"), locked: tr("zu (Hauptschlüssel fehlt)"), wrong_key: tr("zu (Hauptschlüssel passt nicht)") };
  $("#vault-info").innerHTML = `
    <dt>${tr("Zustand")}</dt><dd>${esc(label[v.status] || v.status || "–")}</dd>
    <dt>${tr("Datei")}</dt><dd>${tr("<code>{file}</code> (KeePass-Format)", { file: esc(v.file || "keys.kdbx") })}</dd>
    <dt>${tr("Inhalt")}</dt><dd>${(v.entries || []).length ? v.entries.map(esc).join(", ") : tr("noch leer")}</dd>`;
  $("#vault-show").classList.toggle("hidden", v.status !== "open" || !$("#vault-key").classList.contains("hidden"));
}

async function resolveIdentity(keep) {
  const q = keep === "disk"
    ? tr("Host-Keys, Clients und Einstellungen von der Platte übernehmen? Die jetzigen Daten dieser App werden ersetzt.")
    : tr("Die Identität auf der Platte mit der dieser App überschreiben? Clients der anderen Installation verlieren den Zugang.");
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
    <div class="row"><h2>${tr("Backup-Platte")}</h2>
      <span>${s.mounted ? badge(tr("eingehängt"), "ok") : badge(tr("nicht eingehängt"), "bad")}
      ${s.sshd ? badge(tr("SSH läuft"), "ok") : badge(tr("SSH aus"), "bad")}</span></div>
    ${u ? `<div class="bar ${pct > 85 ? "high" : ""}"><div style="width:${pct}%"></div></div>
    <div class="row muted"><span>${tr("{used} belegt", { used: size(u.used) })}</span><span>${tr("{free} frei von {total}", { free: size(u.free), total: size(u.total) })}</span></div>` : ""}
    <div class="kv">
      <div><span>${tr("SMART")}</span><b>${badge(s.smart || tr("unbekannt"), smartCls)}${sm.sleeping ? ` ${tr("(schläft)")}` : ""}</b></div>
      <div><span>${tr("Temperatur")}</span><b>${s.temperature != null ? s.temperature + " °C" : "–"}</b></div>
      <div><span>${tr("Repo")}</span><b>${s.repo ? size(s.repo_size) : tr("fehlt")}</b></div>
      <div><span>${tr("Puffer")}</span><b title="${s.buffer && s.buffer.limit ? esc(s.buffer.limit) : ""}">${s.buffer ? size(s.buffer.used) + ` ${tr("von")} ` + size(s.buffer.size) : "–"}</b></div>
      <div><span>${tr("Letzte Wartung")}</span><b>${when(s.last_maintenance)}</b></div>
      <div><span>${tr("Nächste Wartung")}</span>${tr("<b>täglich {maintenance_time}</b>", { maintenance_time: esc(state.maintenance_time) })}</div>
    </div>
    ${s.repo_error ? `<div class="error">${esc(s.repo_error)}</div>` : ""}
    ${s.maintenance_repo && s.maintenance_repo.state === "fehler" ? `<div class="error">${tr("Wartung: {message}", { message: esc(s.maintenance_repo.message) })}</div>` : ""}`;
}

const LEVEL = { ok: 0, info: 1, run: 2, warn: 3, bad: 4 };
let reordering = false;

function overviewState(c) {
  const r = state.repos[c.name] || {};
  const m = r.maintenance || {};
  const act = r.active || {};
  const ui = kindUi(c.kind);
  const waitText = { client: tr("wartet (Sitzung läuft)"), puffer: tr("wartet (Puffer voll)"), repo: tr("wartet auf Repo") };
  const own = ui.overviewState && ui.overviewState(c);
  if (own) return own;
  if (act.state === "sichert") return { text: tr("sichert"), cls: "run" };
  if (act.state === "wartet") return { text: waitText[act.reason] || tr("wartet"), cls: "info" };
  if (act.state === "verbunden") return { text: tr("verbunden"), cls: "info" };
  if (r.transferring) return { text: tr("überträgt"), cls: "run" };
  if (r.buffered) return { text: tr("gepuffert"), cls: "info" };
  const waiting = ui.waitingState && ui.waitingState(c);
  if (waiting) return waiting;
  if (r.state === "leer") return { text: r.checkpoints ? tr("erstes Backup unvollständig") : (ui.emptyText && ui.emptyText(c)) || tr("wartet auf erstes Backup"), cls: "warn" };
  if (r.state === "fehler" || m.state === "fehler") return { text: tr("Fehler"), cls: "bad" };
  if (r.overdue) return { text: tr("überfällig"), cls: "bad" };
  return { text: "ok", cls: "ok" };
}

function overviewLayout() {
  return state.overview_layout || { groups: [], order: [], collapsed: [] };
}

function groupOrder() {
  const chosen = overviewLayout().groups;
  return [...chosen, ...(state.kinds || []).map((k) => k.kind).filter((k) => !chosen.includes(k))];
}

function overviewGroups() {
  const order = overviewLayout().order;
  const position = (name) => (order.includes(name) ? order.indexOf(name) : order.length);
  const clients = state.clients.map((c, i) => ({ c, i }))
    .sort((a, b) => position(a.c.name) - position(b.c.name) || a.i - b.i).map((x) => x.c);
  return groupOrder().map((kind) => ({ kind, clients: clients.filter((c) => c.kind === kind) }))
    .filter((g) => g.clients.length);
}

function moveButtons(what, id, first, last) {
  if (!reordering) return "";
  return `<span class="move"><button class="small ghost" data-move="${what}" data-id="${esc(id)}" data-step="-1" ${first ? "disabled" : ""}
      aria-label="${tr("nach oben")}">▲</button><button class="small ghost" data-move="${what}" data-id="${esc(id)}" data-step="1" ${last ? "disabled" : ""}
      aria-label="${tr("nach unten")}">▼</button></span>`;
}

function groupSummary(states) {
  const problems = states.filter((s) => s.cls !== "ok");
  if (!problems.length) return badge(tr("alle ok"), "ok");
  const counted = new Map();
  problems.sort((a, b) => LEVEL[b.cls] - LEVEL[a.cls]).forEach((s) => {
    const seen = counted.get(s.text) || { ...s, n: 0 };
    counted.set(s.text, { ...seen, n: seen.n + 1 });
  });
  return [...counted.values()].map((s) => badge(s.n > 1 ? `${s.n}× ${s.text}` : s.text, s.cls)).join(" ");
}

function renderRepos() {
  const list = $("#repo-list");
  $("#btn-reorder").classList.toggle("hidden", !state.clients.length);
  $("#btn-reorder").textContent = reordering ? tr("Fertig") : tr("Reihenfolge ändern");
  if (!state.clients.length) {
    list.innerHTML = `<div class="card"><h2>${tr("Noch keine Clients")}</h2><p class="muted">${tr("Unter „Clients“ einen Rechner hinzufügen, der hierher sichern darf.")}</p>
      <button onclick="show('clients'); openClientForm()">${tr("Client hinzufügen")}</button></div>`;
    return;
  }
  const groups = overviewGroups();
  const collapsed = overviewLayout().collapsed;
  list.innerHTML = groups.map((g, gi) => {
    const states = g.clients.map(overviewState);
    return `<details class="group" data-kind="${esc(g.kind)}" ${collapsed.includes(g.kind) && !reordering ? "" : "open"}>
      <summary class="row"><h2>${esc(kindInfo(g.kind).label || g.kind)} <span class="muted">${g.clients.length}</span></h2>
        <span>${groupSummary(states)}${moveButtons("group", g.kind, gi === 0, gi === groups.length - 1)}</span></summary>
      ${g.clients.map((c, ci) => repoCard(c, states[ci], ci === 0, ci === g.clients.length - 1)).join("")}
    </details>`;
  }).join("");
  list.querySelectorAll("details.group").forEach((d) =>
    d.addEventListener("toggle", () => { if (!reordering) setCollapsed(d.dataset.kind, !d.open); }));
  list.querySelectorAll("[data-move]").forEach((b) =>
    b.addEventListener("click", (ev) => { ev.preventDefault(); ev.stopPropagation(); move(b.dataset.move, b.dataset.id, Number(b.dataset.step)); }));
  list.querySelectorAll("[data-shelly-now]").forEach((b) =>
    b.addEventListener("click", () => backUpShellyNow(b.dataset.shellyNow)));
  list.querySelectorAll("[data-run]").forEach((b) =>
    b.addEventListener("click", () => run(b.dataset.run, b.dataset.name)));
  list.querySelectorAll("[data-backups]").forEach((b) =>
    b.addEventListener("click", () => { bkFilter = b.dataset.backups; show("backups"); }));
}

function repoCard(c, st, first, last) {
  const r = state.repos[c.name] || {};
  const m = r.maintenance || {};
  const act = r.active || {};
  const buf = r.buffered;
  const ui = kindUi(c.kind);
  const info = kindInfo(c.kind);
  const kindError = ui.error ? ui.error(c) : "";
  const err = r.error || (m.state === "fehler" ? m.message : "") || kindError;
  return `<div class="card" data-client="${esc(c.name)}">
      <div class="row"><h2>${esc(clientTitle(c))} ${info.badge ? badge(info.badge, "info") : ""}</h2><span>${badge(st.text, st.cls)}${moveButtons("client", c.name, first, last)}</span></div>
      <div class="kv">
        <div><span>${tr("Letztes Backup")}</span><b title="${esc(when(r.last_backup))}">${ago(r.last_backup)}</b></div>
        <div><span>${tr("Archive")}</span><b>${r.archives ?? 0}${r.checkpoints ? ` ${tr("+ {checkpoints} unvollst.", { checkpoints: r.checkpoints })}` : ""}${buf && buf.archives ? ` ${tr("+ {archives} gepuffert", { archives: buf.archives })}` : ""}</b></div>
        <div><span>${tr("Größe letztes")}</span><b>${size(r.size)}</b></div>
        <div><span>${tr("Exklusiv belegt")}</span><b title="${tr("Gäbe Löschen aller Archive dieses Clients frei")}">${r.space ? size(r.space.exclusive) + (r.space.missing ? " +" : "") : "–"}</b></div>
        <div><span>${tr("Gemeinsam genutzt")}</span><b title="${tr("Auch von Archiven anderer Clients genutzt")}">${r.space ? size(r.space.shared) : "–"}</b></div>
        ${info.own_retention ? `<div><span>${tr("Aufbewahrung")}</span>${tr("<b>regelt Home Assistant</b>")}</div>` : `<div><span>${tr("Aufräumen")}</span><b>${m.at ? esc(m.state) + ", " + when(m.at) : tr("noch nicht")}</b></div>`}
      </div>
      ${act.state === "sichert" ? (ui.uploadText ? `<small>${ui.uploadText(act)}</small>` : tr("<small>Läuft seit {since}, {bytes} neu übertragen{extra}</small>", { since: when(act.since), bytes: size(act.bytes), extra: act.mode === "puffer" ? ` ${tr("(in den Puffer)")}` : "" })) : ""}
      ${buf && !act.state ? `<small>${r.transferring ? tr("Wird ins Repo übertragen") : tr("Im Puffer, Übertragung ins Repo folgt")}${ui.hideBufferBytes ? "" : ": " + size(buf.bytes)}</small>` : ""}
      ${ui.summary ? ui.summary(c) : ""}
      ${r.last_archive ? tr("<small>Letztes Archiv: <code>{last_archive}</code></small>", { last_archive: esc(r.last_archive) }) : ""}
      ${err ? `<div class="error">${esc(err)}</div>` : ""}
      <div class="actions">
        ${info.own_retention ? "" : `<button class="small ghost" data-run="maintenance" data-name="${esc(c.name)}">${tr("Aufräumen")}</button>`}
        ${ui.overviewActions ? ui.overviewActions(c) : ""}
        <button class="small ghost" data-backups="${esc(c.name)}">${tr("Backups")}</button>
      </div></div>`;
}

function swapped(list, item, step) {
  const i = list.indexOf(item);
  const j = i + step;
  if (i < 0 || j < 0 || j >= list.length) return list;
  const copy = [...list];
  [copy[i], copy[j]] = [copy[j], copy[i]];
  return copy;
}

async function move(what, id, step) {
  const groups = overviewGroups();
  const layout = overviewLayout();
  let change;
  if (what === "group") {
    const shown = swapped(groups.map((g) => g.kind), id, step);
    change = { groups: [...shown, ...groupOrder().filter((k) => !shown.includes(k))] };
  } else {
    change = { order: groups.flatMap((g) => swapped(g.clients.map((c) => c.name), id, step)) };
  }
  await saveLayout({ ...layout, ...change });
}

async function setCollapsed(kind, isCollapsed) {
  const layout = overviewLayout();
  const others = layout.collapsed.filter((k) => k !== kind);
  if (isCollapsed === layout.collapsed.includes(kind)) return;
  await saveLayout({ ...layout, collapsed: isCollapsed ? [...others, kind] : others });
}

async function saveLayout(layout) {
  state.overview_layout = layout;
  renderRepos();
  try { state.overview_layout = await api("overview-layout", "POST", layout); } catch (e) { alert(e.message); load(); }
}

$("#btn-reorder").addEventListener("click", () => { reordering = !reordering; renderRepos(); });

function renderJobs() {
  const jobs = state.jobs || [];
  $("#jobs-card").classList.toggle("hidden", !jobs.length);
  $("#jobs-card").innerHTML = `<h2>${tr("Aufgaben")}</h2>` + jobs.map((j) =>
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


function syncView(name) { return ((state.sync || {}).clients || {})[name] || {}; }

function syncSummary(c, sv) {
  if (!c.device_id) return tr("<small>Noch kein Gerät gekoppelt: unter „Clients“ → „Einrichtung“.</small>");
  const device = sv.connected ? tr("verbunden ({address})", { address: esc(sv.address) }) : tr("zuletzt da {last_seen}", { last_seen: ago(sv.last_seen) });
  const folders = (sv.folders || []).map((f) => tr("{label}: {global_files} Dateien, {global_bytes}", { label: esc(f.label), global_files: f.global_files, global_bytes: size(f.global_bytes) }) +
    (f.need_bytes ? tr(", fehlt noch {need_bytes}", { need_bytes: size(f.need_bytes) }) : "") + (f.error ? ` (${esc(f.error)})` : "")).join(" · ");
  return tr("<small>Gerät {device}. {extra}</small>", { device, extra: folders ? `${tr("Ordner:")} ` + folders : tr("Noch kein Ordner geteilt.") });
}

const SHELLY_DEFAULTS = { full_backup_from: "03:30", full_backup_to: "06:30", reboot_allowed: true, reboot_only_when_off: true, reboot_max_watts: 5 };
function shellyView(name) { return ((state.shelly || {}).clients || {})[name] || {}; }

function shellySummary(c) {
  const v = shellyView(c.name);
  const device = tr("{model} unter {endpoint}", { model: esc(v.model || tr("Shelly")), endpoint: esc(c.endpoint || c.address) });
  let full;
  if (v.supported === false) full = tr("Volles Backup: kann dieser Shelly nicht (nur Einstellungen).");
  else if (v.pending) full = tr("Volles Backup: läuft (Shelly startet neu).");
  else if (v.full) full = tr("Volles Backup vom {fetched_at}{extra}.", { fetched_at: when(v.full.fetched_at), extra: v.full.cfg_rev === v.cfg_rev ? tr(", aktuell") : tr(", seitdem geändert") });
  else full = tr("Volles Backup: noch keins.");
  return `<small>${device}. ${full}${v.waiting ? " " + esc(v.waiting) + "." : ""}</small>`;
}

function fritzboxView(name) { return ((state.fritzbox || {}).clients || {})[name] || {}; }

function fritzboxSummary(v) {
  const m = v.last_mail;
  if (!m) return tr("<small>Noch keine Mail von der Fritzbox. Push-Service einrichten: unter „Clients“ → „Einrichtung“.</small>");
  const what = (m.attachments || []).length ? tr("mit Sicherung ({attachments})", { attachments: esc(m.attachments.join(", ")) }) : tr("ohne Anhang (z. B. Testmail)");
  const note = v.note ? ` ${tr("Verschlüsselt abgelegt: {note}", { note: esc(v.note) })}` : "";
  return tr("<small>Letzte Mail {at}: „{subject}“, {what}.{extra}{note}</small>", { at: ago(m.at), subject: esc(m.subject || tr("ohne Betreff")), what, extra: v.waiting ? ` ${tr("{waiting} wartet aufs Archiv.", { waiting: v.waiting })}` : "", note });
}

async function newMailPassword(name) {
  if (!confirm(tr("Neues Kennwort für „{name}“ erzeugen?\n\nDas bisherige gilt sofort nicht mehr. In der Fritzbox unter System → Push Service → Absender das neue Kennwort eintragen.", { name }))) return;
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
  if (c.allowed_mode === "detected") return c.allowed_from ? tr("erkannt: {allowed_from}", { allowed_from: c.allowed_from }) : tr("wird beim ersten Kontakt erkannt");
  if (c.allowed_mode === "any" || !c.allowed_from) return kindUi(c.kind).allowedAny ? kindUi(c.kind).allowedAny(c) : tr("überall");
  return c.allowed_from;
}

function portMissing(c) {
  const port = kindInfo(c.kind).port;
  return !!port && !c.local && !state[port.state_key];
}

function renderClients() {
  $("#client-list").innerHTML = state.clients.map((c) => {
    const ui = kindUi(c.kind);
    const info = kindInfo(c.kind);
    return `
    <div class="card">
      <div class="row"><h2>${esc(clientTitle(c))}</h2><span>${badge(info.label || c.kind, "info")}</span></div>
      <div class="kv">
        <div><span>${tr("Aufbewahrung")}</span><b>${esc(c.retention_text || RETENTION[c.retention] || c.retention)}</b></div>
        ${info.shows_allowed === false ? "" : `<div><span>${tr("Erlaubt von")}</span><b>${esc(allowedText(c))}</b></div>`}
        <div><span>${tr("Überfällig nach")}</span><b>${c.overdue_hours ? c.overdue_hours + " h" : tr("nie")}</b></div>
        ${ui.listRows ? ui.listRows(c) : ""}
      </div>
      ${ui.listWarning ? ui.listWarning(c) : ""}
      ${portMissing(c) ? `<div class="error">${esc(info.port.missing)}</div>` : ""}
      <div class="actions">
        ${c.local ? "" : `<button class="small" data-setup="${esc(c.name)}">${tr("Einrichtung")}</button>`}
        <button class="small ghost" data-edit="${esc(c.name)}">${tr("Bearbeiten")}</button>
        ${ui.listActions ? ui.listActions(c) : ""}
        ${c.local ? "" : `<button class="small ghost" data-del="${esc(c.name)}">${tr("Zugang entfernen")}</button>`}
      </div></div>`;
  }).join("");
  document.querySelectorAll("[data-edit]").forEach((b) => b.addEventListener("click", () => openClientForm(b.dataset.edit)));
  document.querySelectorAll("[data-setup]").forEach((b) => b.addEventListener("click", () => showSetup(b.dataset.setup)));
  document.querySelectorAll("[data-del]").forEach((b) => b.addEventListener("click", () => deleteClient(b.dataset.del)));
  document.querySelectorAll("[data-mail-password]").forEach((b) => b.addEventListener("click", () => newMailPassword(b.dataset.mailPassword)));
  updateAddKind();
}

function keySinceText(since) {
  return since ? tr("hinterlegt seit {since}", { since: when(since) }) : tr("keiner");
}

function backupKeyText(k) {
  if (!k || !k.set) return tr("Keiner. Dann in Home Assistant die Verschlüsselung für diesen Speicherort ausschalten.");
  return tr("Hinterlegt seit {since}{extra}.", { since: when(k.since), extra: k.older ? tr(", dazu {older} ältere für ältere Backups", { older: k.older }) : "" });
}

function renderBackupKey(client) {
  const box = $("#ha-backup-key");
  box.classList.toggle("hidden", !client || client.kind !== "ha");
  if (box.classList.contains("hidden")) return;
  const k = client.backup_key || {};
  $("#ha-bk-text").textContent = backupKeyText(k);
  $("#ha-bk-actions").innerHTML = `<button type="button" class="small ghost" id="ha-bk-set">${k.set ? tr("Ändern") : tr("Hinterlegen")}</button>
    ${k.set ? `<button type="button" class="small ghost" id="ha-bk-del">${tr("Entfernen")}</button>` : ""}`;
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
  return `<div class="note warn">${tr("{extra} verschlüsselt ohne passenden Schlüssel an und {extra2} unverändert im Repo (ohne Deduplizierung).", { extra: n === 1 ? tr("1 Backup kam") : n + ` ${tr("Backups kamen")}`, extra2: n === 1 ? tr("liegt") : tr("liegen") })}</div>`;
}

async function setBackupKey(name) {
  const key = prompt(tr("Verschlüsselungsschlüssel des Home Assistant „{name}“ eintragen.\n\nIn Home Assistant: Einstellungen → System → Backups → Backup-Einstellungen → Verschlüsselungsschlüssel (Notfall-Kit).\n\nDie App entschlüsselt damit die Backups beim Übernehmen (für die Deduplizierung) und verschlüsselt sie beim Wiederherstellen wieder. Ein früherer Schlüssel bleibt für ältere Backups gespeichert.", { name }));
  if (!key || !key.trim()) return;
  try {
    await api("clients/" + encodeURIComponent(name) + "/backup-key", "POST", { key: key.trim() });
    await refreshBackupKey(name);
  } catch (e) { alert(e.message); }
}

async function removeBackupKeys(name) {
  if (!confirm(tr("Alle Backup-Schlüssel von „{name}“ entfernen?\n\nVerschlüsselt angekommene Backups lassen sich dann erst wieder herunterladen oder wiederherstellen, wenn der passende Schlüssel erneut hinterlegt ist. Neue verschlüsselte Backups werden ohne Deduplizierung gespeichert.", { name }))) return;
  try {
    await api("clients/" + encodeURIComponent(name) + "/backup-key", "DELETE", {});
    await refreshBackupKey(name);
  } catch (e) { alert(e.message); }
}

async function newToken(name) {
  if (!confirm(tr("Neues Token für „{name}“ erzeugen?\n\nDas bisherige Token gilt sofort nicht mehr. In diesem Home Assistant die Integration „Borg Server“ mit dem neuen Token neu einrichten.", { name }))) return;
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
  $("#ha-conn-token").innerHTML = `<button type="button" class="small ghost" id="ha-conn-show">${tr("Anzeigen")}</button>
    <button type="button" class="small ghost" id="ha-conn-copy">${tr("Kopieren")}</button>`;
  $("#ha-conn-show").addEventListener("click", () => { $("#ha-conn-token").innerHTML = `<code>${esc(agent.token)}</code>`; });
  $("#ha-conn-copy").addEventListener("click", (e) => copyText(agent.token, e.target));
  $("#ha-conn-actions").innerHTML = `<a class="button small" href="${LOCAL_INTEGRATION_LINK}" target="_top">${tr("Integration „Borg Server“ öffnen")}</a>`;
  $("#ha-conn-hint").textContent = tr("Normalerweise richtet sich dieses Home Assistant über die Erkennung selbst ein. Nur wenn das nicht klappt: Integration von Hand mit diesen Werten hinzufügen.");
}

function showRemoteConnection(client, agent) {
  $("#ha-conn-host").textContent = agent.client_host || (agent.lan_hosts || [])[0] || "?";
  renderPortField($("#ha-conn-port"), agent.lan_port);
  $("#ha-conn-token").innerHTML = `${client.has_token ? tr("nur beim Erzeugen sichtbar") : tr("noch keins")}
    <button type="button" class="small ghost" id="ha-conn-new">${tr("Neues Token")}</button>`;
  $("#ha-conn-new").addEventListener("click", () => { closeClientForm(); newToken(client.name); });
  $("#ha-conn-actions").innerHTML = `<a class="button small" href="${HACS_LINK}" target="_blank" rel="noopener">${tr("1. Installieren (HACS)")}</a>
    <a class="button small ghost" href="${ADD_INTEGRATION_LINK}" target="_blank" rel="noopener">${tr("2. Einrichten")}</a>`;
  $("#ha-conn-hint").textContent = tr("Im anderen Home Assistant: Integration über HACS installieren, dann mit Adresse, Port und Token einrichten.");
}

function renderPortField(box, port, kind = "ha") {
  box.innerHTML = `<span class="port-field"><input type="number" min="1024" max="65535" value="${esc(port || "")}" placeholder="z. B. ${kindInfo(kind).port.example}">
    <button type="button" class="small ghost">${port ? tr("Ändern") : tr("Festlegen")}</button></span>`;
  box.querySelector("button").addEventListener("click", () => setLanPort(box.querySelector("input").value, kind));
}

async function setLanPort(value, kind = "ha") {
  const port = Number(value);
  if (!port) return;
  const p = kindInfo(kind).port;
  if (!confirm(tr("Port {port} {question} festlegen?\n\nDie App startet dafür neu (etwa eine Minute). {after}", { port, question: p.question, after: p.after }))) return;
  try {
    await api(p.route, "POST", { port });
    alert(tr("Port gespeichert. Die App startet jetzt neu; danach die Seite neu laden."));
  } catch (e) { alert(e.message); }
}

function updateKind() {
  const kind = form.kind.value;
  const info = kindInfo(kind);
  for (const [k, ui] of Object.entries(KIND_UI)) {
    if (!ui.formFields) continue;
    $(ui.formFields).classList.toggle("hidden", k !== kind || (!!ui.formFieldsOnlyNew && !!editing));
    for (const field of ui.requiredFields || []) form[field].required = k === kind;
  }
  $("#allowed-label").classList.toggle("hidden", info.shows_allowed === false);
  if (!editing) F("name").placeholder = info.name_placeholder || tr("z. B. seoka");
  form.allowed_mode.querySelector('[value="detected"]').hidden = !info.detects_address;
  if (!info.detects_address && form.allowed_mode.value === "detected") form.allowed_mode.value = "any";
  updateAllowed();
}

function updateAllowed() {
  const mode = form.allowed_mode.value;
  const edited = editing && state.clients.find((x) => x.name === editing);
  form.allowed_from.classList.toggle("hidden", mode === "any" || mode === "detected");
  form.allowed_from.placeholder = mode === "static" ? "z. B. 192.168.1.20" : "z. B. 192.168.1.0/24";
  const known = edited && edited.allowed_mode === "detected" && edited.allowed_from;
  $("#allowed-hint").innerHTML = mode === "detected"
    ? (known ? `${tr("Erkannt: <code>{known}</code>", { known: esc(known) })} <label class="inline"><input type="checkbox" name="redetect"> ${tr("neu erkennen")}</label>`
      : tr("Die Adresse der ersten Verbindung gilt danach fest."))
    : mode === "any" ? "" : mode === "static" ? tr("Eine IP.") : tr("IPs oder Netze, mit Komma getrennt.");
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
  $("#client-form-title").textContent = edited ? tr("„{clientTitle}“ bearbeiten", { clientTitle: clientTitle(edited) }) : tr("{label} hinzufügen", { label: kindInfo(kind).label || tr("Client") });
  $("#key-fingerprint").textContent = edited && edited.fingerprint ? tr("Jetzt: {fingerprint}, hinterlegt seit {key_since}", { fingerprint: edited.fingerprint, key_since: when(edited.key_since) }) : "";
  const titleHint = edited && kindUi(edited.kind).titlePlaceholder ? kindUi(edited.kind).titlePlaceholder(edited) : null;
  F("title").placeholder = titleHint || tr("z. B. Garten-HA");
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
    const ui = kindUi(c.kind);
    if (ui.fillForm) ui.fillForm(form, c);
  } else if (kind) {
    form.kind.value = kind;
  }
  if (!editing) form.export_password.placeholder = tr("noch keins");
  if (!editing) for (const [field, value] of Object.entries(kindInfo(kind).new_client || {})) form[field].value = value;
  if (!editing) {
    form.full_backup_from.value = SHELLY_DEFAULTS.full_backup_from;
    form.full_backup_to.value = SHELLY_DEFAULTS.full_backup_to;
    form.reboot_max_watts.value = SHELLY_DEFAULTS.reboot_max_watts;
  }
  updateShellyOptions();
  updateRetention();
  updateKind();
  for (const ui of Object.values(KIND_UI)) if (ui.openForm) ui.openForm(edited);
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
function fillKindSelects() {
  const kinds = (state && state.kinds) || [];
  for (const [select, labelKey] of [[$("#add-kind"), "add_label"], [form.kind, "option_label"]]) {
    if (select.options.length === kinds.length) continue;
    const chosen = select.value;
    select.innerHTML = kinds.map((k) => `<option value="${esc(k.kind)}">${esc(k[labelKey])}</option>`).join("");
    if (chosen) select.value = chosen;
  }
}

function updateAddKind() {
  fillKindSelects();
  const kind = $("#add-kind").value;
  const info = kindInfo(kind);
  const needsPort = !!(state && info.port && !state[info.port.state_key]);
  $("#add-kind-text").textContent = info.add_text || "";
  $("#add-port-note").textContent = info.port ? info.port.note : "";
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
  const ui = kindUi(f.kind.value);
  const body = { ...common, ...(ui.formBody ? ui.formBody(f) : {}) };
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
  for (const [k, ui] of Object.entries(KIND_UI)) if (ui.setupHint) $(ui.setupHint).classList.toggle("hidden", k !== kind);
  const custom = kindUi(kind).customSetup;
  $("#setup-password-note").classList.toggle("hidden", !setup.password);
  $("#setup-sync").classList.toggle("hidden", !custom);
  $("#setup-script").classList.toggle("hidden", !!custom);
  $("#btn-copy-setup").classList.toggle("hidden", !!custom);
  if (custom) custom(name, setup);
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
  $("#sync-server-id").textContent = setup.server_id || tr("erscheint, sobald Syncthing läuft (einige Sekunden)");
  $("#sync-address").textContent = setup.address || tr("erst den Port festlegen");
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
  if (c.device_id) return `<p class="note">${tr("Gekoppelt mit <code>{device_id}</code>. Jetzt auf dem Gerät Ordner als „Nur senden“ mit diesem Server teilen.", { device_id: esc(c.device_id) })}</p>`;
  const pending = (state.sync || {}).pending || [];
  if (!pending.length) return `<p class="note">${tr("Noch kein Gerät gemeldet. Nach dem Hinzufügen auf dem Gerät hier „Aktualisieren“ drücken.")}
    <button type="button" class="small ghost" data-refresh-pending>${tr("Aktualisieren")}</button></p>`;
  return `<p class="note">${tr("Diese Geräte haben sich gemeldet. Nur das eigene übernehmen (Name und ID mit dem Gerät vergleichen):")}</p>` +
    pending.map((p) => `<div class="pending"><span><b>${esc(p.name || tr("ohne Namen"))}</b> · ${esc(p.address)}<br><code>${esc(p.device_id)}</code></span>
      <button type="button" class="small" data-pair="${esc(p.device_id)}">${tr("Übernehmen")}</button></div>`).join("");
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
      <div class="actions"><button type="button" class="small ghost" id="sync-unpair">${tr("Gerät lösen")}</button></div>
      ${tr("<small>Gelöst: das Gerät verbindet sich nicht mehr; Eingang und Archive bleiben.</small>")}`;
    $("#sync-unpair").addEventListener("click", () => {
      if (confirm(tr("Gerät von diesem Client lösen? Danach lässt sich ein anderes (oder dasselbe) Gerät neu übernehmen."))) pairDevice(client.name, "");
    });
    return;
  }
  body.innerHTML = `<div id="sync-device-pending"></div>
    <label>${tr("Oder Geräte-ID von Hand")}<input id="sync-device-id" placeholder="XXXXXXX-XXXXXXX-…"></label>
    <div class="actions"><button type="button" class="small ghost" id="sync-pair-manual">${tr("Zuordnen")}</button></div>`;
  renderPending($("#sync-device-pending"), client.name);
  $("#sync-pair-manual").addEventListener("click", () => pairDevice(client.name, $("#sync-device-id").value.trim()));
}
$("#btn-close-setup").addEventListener("click", () => $("#setup-card").classList.add("hidden"));


async function deleteClient(name) {
  if (!confirm(tr("Zugang für „{name}“ entfernen?\n\nDer Client kann sich danach nicht mehr verbinden. Seine Backups bleiben im Repo, werden aber nicht mehr aufgeräumt.", { name }))) return;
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
  sel.innerHTML = `<option value="">${tr("alle")}</option>` + names.map((n) => `<option>${esc(n)}</option>`).join("");
  sel.value = names.includes(bkFilter) ? bkFilter : "";
  renderBackups();
}

const bkSel = new Set();

function spaceText(n) {
  const sp = bkData.space || {};
  const v = (sp.per_archive || {})[n];
  return v ? tr("exklusiv {exclusive} · gemeinsam {shared}", { exclusive: size(v.exclusive), shared: size(v.shared) }) : tr("Belegung wird berechnet");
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
  $("#bk-sel-text").innerHTML = tr("<b>{size} gewählt</b> · Löschen gäbe <b>{freed}</b> frei", { size: bkSel.size, freed: size(s.freed) }) +
    ` ${tr("· {shared} bleiben (von anderen Archiven mitgenutzt)", { shared: size(s.shared) })}` +
    (s.missing ? tr("<br><small>{missing} der gewählten sind noch nicht ausgewertet, frei würde mindestens das.</small>", { missing: s.missing }) : "");
}

function renderBackups() {
  const list = bkData.archives.filter((a) => !bkFilter || a.client === bkFilter);
  const done = list.filter((a) => !a.checkpoint);
  const sp = bkData.space || {};
  const pending = (sp.missing || []).length;
  $("#bk-info").textContent = tr("{count} Backup(s)", { count: done.length }) + (list.length > done.length ? tr(", {extra} unvollständig", { extra: list.length - done.length }) : "") +
    tr(". Neueste zuerst.") + (sp.total != null ? ` ${tr("Daten im Repo: {total}.", { total: size(sp.total) })}` : "") +
    (pending ? ` ${tr("Belegung: {pending} Archiv(e) noch nicht ausgewertet{extra}.", { pending, extra: sp.scanning ? ` ${tr("(liest gerade")} ` + sp.scanning + ")" : "" })}` : "") +
    (sp.error ? ` ${tr("Belegung: {error}", { error: sp.error })}` : "");
  $("#bk-list").innerHTML = list.map((a) => `<div class="bk sel">
      <input type="checkbox" aria-label="${tr("auswählen")}" data-sel="${esc(a.name)}" ${bkSel.has(a.name) ? "checked" : ""}>
      <div><b>${when(a.time)}</b> · ${esc(a.client || "?")}${a.checkpoint ? " " + badge(tr("unvollständig"), "warn") : ""}
        <div class="sub"><code>${esc(a.name)}</code>${a.ha_name ? " · " + esc(a.ha_name) : ""} · ${size(a.size)}${a.nfiles != null ? " · " + a.nfiles + ` ${tr("Dateien")}` : ""}</div>
        <div class="space">${spaceText(a.name)}</div></div>
      <div>${a.checkpoint ? "" : `<button class="small ghost" data-dl="${esc(a.name)}">${tr("Herunterladen")}</button>`}</div>
    </div>`).join("") || `<div class="muted">${tr("Keine Backups.")}</div>`;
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
  const perKind = {};
  for (const n of names) {
    const kind = archiveKind(bkData.archives.find((a) => a.name === n) || {});
    perKind[kind] = (perKind[kind] || 0) + 1;
  }
  const warnings = Object.entries(perKind).map(([kind, count]) => kindUi(kind).deleteWarning ? kindUi(kind).deleteWarning(count) : "")
    .filter(Boolean).map((w) => "\n" + w).join("");
  if (!confirm(tr("{count} Archiv(e) endgültig löschen?\n\nFrei würden {freed}{extra}.", { count: names.length, freed: size(s.freed), extra: s.missing ? ` ${tr("(mindestens)")}` : "" }) + warnings)) return;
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
  renderDownloadFormats(dlArchive);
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
const BASIC_FORMATS = ["tar.gz", "zip", "7z"];

function archiveKind(archive) {
  const known = kindOfClient(archive.client);
  if (known) return known;
  const prefixed = ((state && state.kinds) || []).find((k) => k.name_prefix && String(archive.client || "").startsWith(k.name_prefix));
  return prefixed ? prefixed.kind : null;
}

function renderDownloadFormats(archive) {
  const kind = archiveKind(archive);
  const own = ((state && state.kinds) || []).flatMap((k) => k.downloads.map((d) => ({ ...d, enabled: k.kind === kind })));
  $("#dl-format").innerHTML = BASIC_FORMATS.map((f) => `<option value="${f}">${f}</option>`).join("")
    + own.map((d) => `<option value="${esc(d.format)}"${d.enabled ? "" : " disabled"}>${esc(d.label)}</option>`).join("");
}

function downloadSecretHint(format) {
  const d = ((state && state.kinds) || []).flatMap((k) => k.downloads).find((x) => x.format === format);
  return d ? d.secret_hint : "";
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
  $("#dl-secret-text").textContent = downloadSecretHint(d.fmt);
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
      $("#dl-status").textContent = tr("Wird vorbereitet … (bei großen Backups dauert das)");
      await new Promise((r) => setTimeout(r, 3000));
      d = await api("downloads/" + d.token);
    }
    if (d.state !== "bereit") throw new Error(d.message || tr("Fehlgeschlagen"));
    const link = $("#dl-link");
    link.href = "api/downloads/" + d.token + "/file";
    link.setAttribute("download", d.filename);
    link.classList.remove("hidden");
    $("#dl-status").textContent = tr("{filename} ist bereit{extra}.", { filename: d.filename, extra: d.fmt === "tar.gz" ? "" : " (" + size(d.size) + tr(", 24 Stunden lang)") });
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
  $("#disk-list").innerHTML = `<div class="muted">${tr("Prüfe Platten (nur lesend) …")}</div>`;
  try {
    diskInfo = await api("disks");
  } catch (e) {
    $("#disk-list").innerHTML = `<div class="error">${esc(e.message)}</div>`;
    return;
  }
  const shown = diskInfo.disks.filter((d) => d.readable || d.selected);
  const hidden = diskInfo.disks.filter((d) => !d.readable && !d.selected);
  $("#disk-list").innerHTML = (shown.map(renderDisk).join("") ||
    `<div class="card muted">${tr("Keine Platten gefunden.")}</div>`) +
    (hidden.length ? `<div class="card"><h2>${tr("Weitere Platten")}</h2><p class="muted">${tr("Kein Zugriff: Home Assistant gibt nur die in der Konfiguration gewählte Platte frei.")}</p>` +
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
    <div class="row muted"><span>${tr("{used} belegt ({pct} %)", { used: size(c.used), pct })}</span><span>${tr("{free} frei", { free: size(c.free) })}</span></div>
    <div class="top">${c.count ? esc(c.top.join("  ")) + (c.count > c.top.length ? " …" : "") : tr("leer")}</div>`;
}

function renderDisk(d) {
  const head = `<div class="row"><h2>${esc(d.model || d.name)}${d.model ? ` <span class="muted">${esc(d.name)}</span>` : ""}</h2>
    <span>${d.selected ? badge(tr("ausgewählt"), "ok") : ""} ${d.system ? badge(tr("Systemplatte"), "warn") : ""}</span></div>
    <div class="muted">${size(d.size)} · ${esc(d.tran || "?")}${d.serial ? " · " + esc(d.serial) : ""}</div>`;
  if (d.system) return `<div class="card">${head}<p class="muted">${tr("Home Assistant läuft auf dieser Platte. Sie wird nie verändert.")}</p></div>`;
  if (!d.readable) return `<div class="card">${head}<p class="muted">${tr("Kein Zugriff. Home Assistant gibt nur die in der Konfiguration ausgewählte Platte frei.")}</p></div>`;
  let body = "";
  if (d.fs) body += `<div class="part">${tr("<b>{type}</b> direkt auf der Platte{extra} {extra2}{contentHtml}", { type: esc(d.fs.type), extra: d.fs.label ? `${tr(", Label")} ` + esc(d.fs.label) : "", extra2: d.fs.content && d.fs.content.in_use ? badge(tr("in Benutzung"), "ok") : "", contentHtml: contentHtml(d.fs.content) })}</div>`;
  for (const p of d.partitions) {
    body += `<div class="part"><div class="row"><b>${esc(p.name)}</b><span class="muted">${size(p.size)}</span></div>`;
    if (!p.readable) body += `<div class="muted">${tr("nicht lesbar, Inhalt unbekannt{extra}", { extra: p.gpt_name ? ` ${tr("(Name in der Tabelle:")} ` + esc(p.gpt_name) + ")" : "" })}</div>`;
    else body += `<div>${esc(p.fs || tr("kein Dateisystem"))}${p.label ? `${tr(", Label")} ` + esc(p.label) : ""}</div>${contentHtml(p.content)}`;
    body += `</div>`;
  }
  if (!d.fs && !d.partitions.length) body = `<p class="muted">${tr("Leer: keine Partitionen, kein Dateisystem.")}</p>`;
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
    $("#disk-list").innerHTML = `<div class="card">${tr("Formatiere … das kann einige Minuten dauern.")}</div>`;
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
      if (j.state === "fehler") alert(`${tr("Fehler:")} ` + j.message);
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
    el.textContent = r.error ? r.error : `${tr("Beispiel:")} ` + r.example;
    el.classList.toggle("error", !!r.error);
  }, 250);
}
sform.archive_template.addEventListener("input", updateTemplateExample);

$("#template-info").addEventListener("toggle", async (ev) => {
  const box = $("#template-help");
  if (!ev.target.open || box.innerHTML) return;
  const h = await api("template-help");
  const row = (a, b, c) => `<tr><td><code>${esc(a)}</code></td><td>${esc(b)}</td><td><code>${esc(c)}</code></td></tr>`;
  box.innerHTML = `<h3>${tr("Variablen")}</h3><table class="help"><tr><th>${tr("Variable")}</th><th>${tr("Bedeutung")}</th><th>${tr("jetzt")}</th></tr>
      ${h.variables.map((v) => row(v.example, v.text, v.value)).join("")}</table>
    <h3>${tr("Datumsformat (in {now:…}, {utcnow:…}, {end:…})")}</h3><table class="help"><tr><th>${tr("Kürzel")}</th><th>${tr("Bedeutung")}</th><th>${tr("jetzt")}</th></tr>
      ${h.tokens.map((t) => row(t.token, t.text, t.value)).join("")}</table>
    <ul>${h.notes.map((n) => `<li>${esc(n)}</li>`).join("")}</ul>
    <p class="muted">${tr("Beispiele: <code>{clientname}-{now:YYYY-MM-DD-HH-mm-ss}</code>, <code>{clientname}-{now:YYYY-[Q]Q}</code>, <code>{clientname}-{now:GGGG-[KW]WW}</code>, <code>{clientname}-{counter:5}-{now:YYYYMMDD-HHmmss.SSS}</code>")}</p>`;
});

function renderBufferRecommendation(r) {
  const box = $("#buffer-recommendation");
  box.innerHTML = r
    ? `${tr("Empfohlen: <b>{gib} GiB</b>, {reason}.", { gib: r.gib, reason: esc(r.reason) })} <button type="button" class="small ghost" id="btn-buffer-take">${tr("Übernehmen")}</button>`
    : tr("Empfehlung folgt, sobald Backups übertragen wurden.");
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
  if (!b.enabled) return `<span class="badge">${tr("aus")}</span>`;
  if (!b.id || !(b.id in mqttSetup.connected)) return `<span class="badge">${tr("nach dem Speichern")}</span>`;
  return mqttSetup.connected[b.id] ? `<span class="badge ok">${tr("verbunden")}</span>` : `<span class="badge warn">${tr("nicht verbunden")}</span>`;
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
      <b>${esc(b.name || tr("Neuer Broker"))}</b>
      <span class="muted">${esc(brokerAddress(b))}</span>
      <span>${brokerBadge(b)}</span>
      <span class="muted">${esc(brokerDataText(b))}</span>
      <button type="button" class="ghost small" data-edit-broker>${tr("Bearbeiten")}</button>
    </div>
    <div class="broker-edit${b.id ? " hidden" : ""}">
    ${own ? `<div class="grid">
      ${field(tr("Name"), "name", b.name || "", `maxlength="40" placeholder="${tr("wie Adresse")}"`)}
      ${field(tr("Adresse"), "host", b.host || "", `spellcheck="false" autocapitalize="off" placeholder="${tr("Hostname oder IP")}"`)}
      ${field(tr("Port"), "port", b.port || 1883, 'type="number" min="1" max="65535" step="1"')}
      ${field(tr("Benutzer"), "user", b.user || "", 'autocomplete="off"')}
      <label>${tr("Passwort")}<input data-f="password" type="password" autocomplete="new-password"
        placeholder="${b.password_set ? tr("gespeichert") : ""}"></label>
      ${box('data-f="tls"', "TLS", b.tls)}
    </div>` : ""}
    <div class="chips">${Object.entries(mqttSetup.groups).map(([g, label]) => box(`data-group="${esc(g)}"`, label, (b.data || []).includes(g))).join("")}</div>
    <div class="broker-clients${(b.data || []).includes("clients") ? "" : " hidden"}">
      <label class="inline">${tr("Clients")}
        <select data-f="clients-mode"><option value="all">${tr("alle")}</option><option value="only" ${only ? "selected" : ""}>${tr("nur gewählte")}</option></select>
      </label>
      <div class="chips${only ? "" : " hidden"}">${mqttSetup.clients.map((c) => box(`data-client="${esc(c)}"`, c, only && b.clients.includes(c))).join("")}</div>
    </div>
    ${own ? `<div class="actions"><button type="button" class="ghost small" data-remove-broker>${tr("Broker entfernen")}</button></div>` : ""}
    </div>
  </div>`;
}

function brokerAddress(b) {
  if (b.source === "supervisor") return tr("dieser Host");
  return b.host ? `${b.host}:${b.port || 1883}` : "";
}

function brokerDataText(b) {
  const groups = (b.data || []).map((g) => g === "clients" && Array.isArray(b.clients)
    ? `${mqttSetup.groups[g]} (${b.clients.length})` : mqttSetup.groups[g]).filter(Boolean);
  return groups.length ? groups.join(", ") : tr("keine Daten");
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
  if (btn && confirm(tr("Broker entfernen? Nach dem Speichern verschwinden seine Geräte dort."))) {
    btn.closest(".broker").remove();
  }
});

$("#btn-shelly-scan").addEventListener("click", async (ev) => {
  const box = $("#shelly-scan");
  ev.target.disabled = true;
  box.innerHTML = `${tr("<small>Suche läuft …</small>")}`;
  try {
    const r = await api("shelly/scan", "POST", { range: sform.shelly_range.value.trim() });
    renderShellyScan(r);
  } catch (e) {
    box.innerHTML = `<div class="error">${esc(e.message)}</div>`;
  } finally { ev.target.disabled = false; }
});

function renderShellyScan(r) {
  const box = $("#shelly-scan");
  const where = r.whole_network ? `${tr("Ganzes Heimnetz ({range}):", { range: esc(r.range) })} ` : "";
  if (!r.found.length) { box.innerHTML = tr("<small>{where}{searched} Adressen gefragt, kein Shelly gefunden.</small>", { where, searched: r.searched }); return; }
  box.innerHTML = tr("<small>{where}{searched} Adressen gefragt, {count} Shellys gefunden:</small>", { where, searched: r.searched, count: r.found.length }) + r.found.map((d, i) => `
    <div class="job row"><span><b>${esc(d.name || d.id)}</b> · ${esc(d.address)} · ${esc(d.model || "")}${d.supports_backup === false ? ` ${tr("· nur Einstellungen")}` : ""}</span>
      <span>${d.client ? badge(`${tr("schon da:")} ` + d.client, "ok") : `<button type="button" class="small" data-take-shelly="${i}">${tr("Übernehmen")}</button>`}</span></div>`).join("");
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
  $("#buffer-info").textContent = b ? tr("Jetzt {size}, davon {used} belegt", { size: size(b.size), used: size(b.used) }) +
    (b.wanted !== b.size ? ` ${tr("· nächste Größe {wanted}", { wanted: size(b.wanted) })}` : "") + (b.limit ? ` (${b.limit})` : "") : "";
  renderBufferRecommendation(s.buffer_recommendation);
  updateTemplateExample();
  sform.client_host.placeholder = (s.detected_hosts || [])[0] || tr("automatisch");
  $("#detected-hosts").textContent = s.detected_hosts && s.detected_hosts.length
    ? `${tr("Erkannt:")} ` + s.detected_hosts.join(", ") + tr(". Leer lassen für die erste.") : "";
  if (state) {
    $("#server-info").innerHTML = `
      <dt>${tr("Version")}</dt><dd>${esc(state.version)}</dd>
      <dt>${tr("SSH-Port")}</dt><dd>${esc(state.port)}</dd>
      <dt>${tr("Host-Key")}</dt><dd><code>${esc(state.host_key)}</code></dd>
      <dt>${tr("Platte")}</dt><dd><code>${esc(state.disk_value || tr("keine"))}</code></dd>
      <dt>${tr("Identität")}</dt><dd>${state.identity && state.identity.on_disk ? tr("auch auf der Platte (Umstecken an einen anderen Host möglich)") : tr("nur in der App")}</dd>
      <dt>${tr("Wartung")}</dt><dd>${tr("täglich {maintenance_time} (App-Konfiguration)", { maintenance_time: esc(state.maintenance_time) })}</dd>`;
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
        !confirm(tr("Neues Namensschema: Alle vorhandenen Archive werden umbenannt. Weiter?"))) return;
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
