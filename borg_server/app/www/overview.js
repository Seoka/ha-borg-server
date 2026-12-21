"use strict";

// Clients in eigenen Gruppen, in der Übersicht und unter „Clients“ (Gegenstück zu borgsrv/overview.py).
// Verwaltet werden die Gruppen unter „Clients“ („Gruppen verwalten“). Ein Client kommt in die
// Gruppe, der er von Hand zugeordnet ist, sonst in die erste Gruppe, deren Regeln passen, sonst nach
// „Ohne Gruppe“. Solange niemand Gruppen angelegt hat, gibt es eine Gruppe je Art.

const LEVEL = { ok: 0, info: 1, run: 2, warn: 3, bad: 4 };
const REST = "rest";
const STATE_RULES = { ok: ["ok"], problem: ["warn", "bad"], active: ["run", "info"] };
const SORT_LABELS = { manual: tr("von Hand"), name: tr("nach Name"), last_backup: tr("neuestes Backup zuerst"), state: tr("Probleme zuerst") };
const FIELD_LABELS = { kind: tr("Art"), name: tr("Name"), state: tr("Zustand") };
const OP_LABELS = { is: tr("ist"), contains: tr("enthält"), starts: tr("beginnt mit"), ends: tr("endet auf") };
const FIELD_OPS = { kind: ["is"], name: ["is", "contains", "starts", "ends"], state: ["is"] };
const STATE_LABELS = { ok: tr("ok"), problem: tr("hat ein Problem"), active: tr("ist gerade aktiv") };
let customizing = false;
let draft = null;
const openNow = {};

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
  return state.overview_layout || { groups: null, assign: {}, order: [] };
}

function kindGroups() {
  return (state.kinds || []).map((k) => ({ id: "art-" + k.kind, name: k.label, match: "any", sort: "manual", folded: false,
    rules: [{ field: "kind", op: "is", value: k.kind }] }));
}

function groupList() {
  return overviewLayout().groups || kindGroups();
}

function textMatches(op, text, value) {
  const t = String(text || "").toLowerCase();
  const v = value.toLowerCase();
  return { is: t === v, contains: t.includes(v), starts: t.startsWith(v), ends: t.endsWith(v) }[op];
}

function ruleMatches(rule, c, st) {
  if (rule.field === "kind") return c.kind === rule.value;
  if (rule.field === "state") return (STATE_RULES[rule.value] || []).includes(st.cls);
  return textMatches(rule.op, clientTitle(c), rule.value) || textMatches(rule.op, c.name, rule.value);
}

function groupMatches(g, c, st) {
  if (!g.rules.length) return false;
  return g.match === "all" ? g.rules.every((r) => ruleMatches(r, c, st)) : g.rules.some((r) => ruleMatches(r, c, st));
}

function sortClients(clients, sort, states) {
  const order = overviewLayout().order;
  const position = (c) => (order.includes(c.name) ? order.indexOf(c.name) : order.length + state.clients.indexOf(c));
  const byHand = (a, b) => position(a) - position(b);
  const lastBackup = (c) => new Date((state.repos[c.name] || {}).last_backup || 0).getTime();
  const compare = {
    manual: byHand,
    name: (a, b) => clientTitle(a).localeCompare(clientTitle(b), I18N.language),
    last_backup: (a, b) => lastBackup(b) - lastBackup(a) || byHand(a, b),
    state: (a, b) => LEVEL[states[b.name].cls] - LEVEL[states[a.name].cls] || byHand(a, b),
  }[sort] || byHand;
  return [...clients].sort(compare);
}

function overviewGroups(withEmpty = customizing) {
  const groups = groupList();
  const assign = overviewLayout().assign;
  const states = Object.fromEntries(state.clients.map((c) => [c.name, overviewState(c)]));
  const ids = new Set([...groups.map((g) => g.id), REST]);
  const home = (c) => (ids.has(assign[c.name]) ? assign[c.name]
    : (groups.find((g) => groupMatches(g, c, states[c.name])) || { id: REST }).id);
  const rest = { id: REST, name: tr("Ohne Gruppe"), sort: "manual", rules: [] };
  return [...groups, rest].map((g) => ({ ...g, clients: sortClients(state.clients.filter((c) => home(c) === g.id), g.sort, states) }))
    .filter((g) => g.clients.length || (withEmpty && g.id !== REST))
    .map((g) => ({ ...g, states: g.clients.map((c) => states[c.name]) }));
}

function moveButtons(what, id, first, last) {
  return `<span class="move"><button class="small ghost" data-move="${what}" data-id="${esc(id)}" data-step="-1" ${first ? "disabled" : ""}
      aria-label="${tr("nach oben")}">▲</button><button class="small ghost" data-move="${what}" data-id="${esc(id)}" data-step="1" ${last ? "disabled" : ""}
      aria-label="${tr("nach unten")}">▼</button></span>`;
}

function groupSummary(states) {
  if (!states.length) return `<span class="muted">${tr("leer")}</span>`;
  const problems = states.filter((s) => s.cls !== "ok");
  if (!problems.length) return badge(tr("alle ok"), "ok");
  const counted = new Map();
  problems.sort((a, b) => LEVEL[b.cls] - LEVEL[a.cls]).forEach((s) => {
    const seen = counted.get(s.text) || { ...s, n: 0 };
    counted.set(s.text, { ...seen, n: seen.n + 1 });
  });
  return [...counted.values()].map((s) => badge(s.n > 1 ? `${s.n}× ${s.text}` : s.text, s.cls)).join(" ");
}

function groupChoice(c) {
  const chosen = overviewLayout().assign[c.name] || "";
  const options = [["", tr("automatisch")], ...groupList().map((g) => [g.id, g.name]), [REST, tr("Ohne Gruppe")]];
  return `<label class="inline group-choice">${tr("Gruppe")} <select data-assign="${esc(c.name)}">${options.map(([id, name]) =>
    `<option value="${esc(id)}" ${id === chosen ? "selected" : ""}>${esc(name)}</option>`).join("")}</select></label>`;
}

function groupHead(g, gi, count, manage, summary) {
  const tools = manage && g.id !== REST
    ? `${moveButtons("group", g.id, gi === 0, gi === count - 1)}<button class="small ghost" data-edit-group="${esc(g.id)}">${tr("Bearbeiten")}</button>` : "";
  const notes = manage ? [g.sort !== "manual" ? SORT_LABELS[g.sort] : "", g.folded ? tr("anfangs eingeklappt") : ""].filter(Boolean) : [];
  const sorted = notes.length ? ` <span class="muted">· ${esc(notes.join(" · "))}</span>` : "";
  return `<summary class="row"><h2>${esc(g.name)} <span class="muted">${g.clients.length}</span>${sorted}</h2>
    <span class="group-tools">${summary ? groupSummary(g.states) : ""}${tools}</span></summary>`;
}

function clientTools(g, c, ci) {
  return `${groupChoice(c)}${g.sort === "manual" ? moveButtons("client", c.name, ci === 0, ci === g.clients.length - 1) : ""}`;
}

function groupedHtml(groups, card, manage, summary) {
  const movable = groups.filter((g) => g.id !== REST).length;
  const newGroup = manage ? (draft && draft.isNew ? groupEditor() : `<div class="actions"><button class="small ghost" id="btn-add-group">${tr("Gruppe hinzufügen")}</button></div>`) : "";
  return newGroup + groups.map((g, gi) => `<details class="group" data-group="${esc(g.id)}" ${manage || isOpen(g) ? "open" : ""}>
      ${groupHead(g, gi, movable, manage, summary)}
      ${manage && draft && !draft.isNew && draft.id === g.id ? groupEditor() : ""}
      ${g.clients.map((c, ci) => card(c, g.states[ci], manage ? clientTools(g, c, ci) : "")).join("")}
    </details>`).join("");
}

function renderRepos() {
  const list = $("#repo-list");
  if (!state.clients.length) {
    list.innerHTML = `<div class="card"><h2>${tr("Noch keine Clients")}</h2><p class="muted">${tr("Unter „Clients“ einen Rechner hinzufügen, der hierher sichern darf.")}</p>
      <button onclick="show('clients'); openClientForm()">${tr("Client hinzufügen")}</button></div>`;
    return;
  }
  list.innerHTML = groupedHtml(overviewGroups(false), repoCard, false, true);
  bindCollapse(list);
  list.querySelectorAll("[data-shelly-now]").forEach((b) =>
    b.addEventListener("click", () => backUpShellyNow(b.dataset.shellyNow)));
  list.querySelectorAll("[data-run]").forEach((b) =>
    b.addEventListener("click", () => run(b.dataset.run, b.dataset.name)));
  list.querySelectorAll("[data-backups]").forEach((b) =>
    b.addEventListener("click", () => { bkFilter = b.dataset.backups; show("backups"); }));
}

function renderClientGroups(list, card) {
  $("#btn-groups").textContent = customizing ? tr("Fertig") : tr("Gruppen verwalten");
  list.innerHTML = groupedHtml(overviewGroups(), card, customizing, false);
  bindCollapse(list, customizing);
  list.querySelectorAll("summary button").forEach((b) => b.addEventListener("click", (ev) => ev.preventDefault()));
  list.querySelectorAll("[data-move]").forEach((b) =>
    b.addEventListener("click", () => move(b.dataset.move, b.dataset.id, Number(b.dataset.step))));
  list.querySelectorAll("[data-assign]").forEach((s) =>
    s.addEventListener("change", () => assignClient(s.dataset.assign, s.value)));
  list.querySelectorAll("[data-edit-group]").forEach((b) =>
    b.addEventListener("click", () => editGroup(b.dataset.editGroup)));
  const add = $("#btn-add-group", list);
  if (add) add.addEventListener("click", () => editGroup(null));
  const editor = $(".group-edit", list);
  if (editor) bindGroupEditor(editor);
}

function renderGrouped() {
  renderRepos();
  renderClients();
}

function bindCollapse(list, manage = false) {
  list.querySelectorAll("details.group").forEach((d) =>
    d.addEventListener("toggle", () => { if (!manage) setCollapsed(d.dataset.group, !d.open); }));
}

function options(values, labels, chosen) {
  return values.map((v) => `<option value="${esc(v)}" ${v === chosen ? "selected" : ""}>${esc(labels[v] || v)}</option>`).join("");
}

function ruleValueField(rule, i) {
  if (rule.field === "kind") {
    const kinds = Object.fromEntries((state.kinds || []).map((k) => [k.kind, k.label]));
    return `<select data-rule="${i}" data-f="value">${options(Object.keys(kinds), kinds, rule.value)}</select>`;
  }
  if (rule.field === "state") return `<select data-rule="${i}" data-f="value">${options(Object.keys(STATE_LABELS), STATE_LABELS, rule.value)}</select>`;
  return `<input data-rule="${i}" data-f="value" maxlength="64" value="${esc(rule.value)}" placeholder="${tr("z. B. garten")}">`;
}

function groupEditor() {
  const rules = draft.rules.map((r, i) => `<div class="rule">
      <select data-rule="${i}" data-f="field">${options(Object.keys(FIELD_LABELS), FIELD_LABELS, r.field)}</select>
      <select data-rule="${i}" data-f="op">${options(FIELD_OPS[r.field], OP_LABELS, r.op)}</select>
      ${ruleValueField(r, i)}
      <button class="small ghost" type="button" data-remove-rule="${i}" aria-label="${tr("Regel entfernen")}">✕</button></div>`).join("");
  return `<div class="card group-edit">
    <h2>${draft.isNew ? tr("Neue Gruppe") : tr("Gruppe bearbeiten")}</h2>
    <div class="grid top">
      <label>${tr("Name")}<input data-g="name" maxlength="40" value="${esc(draft.name)}"></label>
      <label>${tr("Sortierung")}<select data-g="sort">${options(Object.keys(SORT_LABELS), SORT_LABELS, draft.sort)}</select></label>
    </div>
    <label class="check"><input type="checkbox" data-g="folded" ${draft.folded ? "checked" : ""}> ${tr("Anfangs eingeklappt")}</label>
    <label>${tr("Automatisch hierher, wenn")}<select data-g="match">${options(["any", "all"], { any: tr("eine Regel passt"), all: tr("alle Regeln passen") }, draft.match)}</select></label>
    <div class="rules">${rules || `<small>${tr("Keine Regeln: nur von Hand zugeordnete Clients.")}</small>`}</div>
    <button class="small ghost" type="button" data-add-rule>${tr("+ Regel")}</button>
    <small>${tr("Von Hand zugeordnete Clients gehen vor. Sonst kommt ein Client in die erste Gruppe von oben, deren Regeln passen.")}</small>
    <div class="error hidden" id="group-error"></div>
    <div class="actions">
      <button class="small" type="button" data-save-group>${tr("Speichern")}</button>
      <button class="small ghost" type="button" data-cancel-group>${tr("Abbrechen")}</button>
      ${draft.isNew ? "" : `<button class="small danger" type="button" data-delete-group>${tr("Gruppe löschen")}</button>`}
    </div></div>`;
}

function readGroupEditor(editor) {
  const g = (f) => $(`[data-g="${f}"]`, editor).value;
  draft = { ...draft, name: g("name"), sort: g("sort"), match: g("match"), folded: $('[data-g="folded"]', editor).checked,
    rules: draft.rules.map((r, i) => {
      const f = (name) => $(`[data-rule="${i}"][data-f="${name}"]`, editor).value;
      return { field: f("field"), op: f("op"), value: f("value") };
    }) };
}

function bindGroupEditor(editor) {
  const redraw = (change) => { readGroupEditor(editor); change(); renderGrouped(); };
  editor.querySelectorAll('[data-f="field"]').forEach((s) => s.addEventListener("change", () => redraw(() => {
    const rule = draft.rules[s.dataset.rule];
    rule.op = FIELD_OPS[rule.field][0];
    rule.value = rule.field === "kind" ? (state.kinds[0] || {}).kind : rule.field === "state" ? "problem" : "";
  })));
  $("[data-add-rule]", editor).addEventListener("click", () => redraw(() => draft.rules.push({ field: "name", op: "contains", value: "" })));
  editor.querySelectorAll("[data-remove-rule]").forEach((b) =>
    b.addEventListener("click", () => redraw(() => draft.rules.splice(Number(b.dataset.removeRule), 1))));
  $("[data-cancel-group]", editor).addEventListener("click", () => { draft = null; renderGrouped(); });
  $("[data-save-group]", editor).addEventListener("click", () => { readGroupEditor(editor); saveGroup(); });
  const remove = $("[data-delete-group]", editor);
  if (remove) remove.addEventListener("click", deleteGroup);
}

function editGroup(id) {
  const g = id && groupList().find((x) => x.id === id);
  draft = g ? JSON.parse(JSON.stringify(g)) : { id: "g-" + Date.now().toString(36), isNew: true, name: "", match: "any", sort: "manual", folded: false, rules: [] };
  renderGrouped();
  const name = $("#client-list .group-edit [data-g=name]");
  if (name) name.focus();
}

async function saveGroup() {
  const { isNew, ...group } = draft;
  group.name = group.name.trim();
  group.rules = group.rules.map((r) => ({ ...r, value: r.value.trim() }));
  const groups = isNew ? [group, ...groupList()] : groupList().map((g) => (g.id === group.id ? group : g));
  try {
    await saveLayout({ ...overviewLayout(), groups }, true);
    delete openNow[group.id];
    draft = null;
    renderGrouped();
  } catch (e) {
    $("#group-error").textContent = e.message;
    $("#group-error").classList.remove("hidden");
  }
}

async function deleteGroup() {
  if (!confirm(tr("Gruppe „{name}“ löschen? Ihre Clients kommen in andere Gruppen oder nach „Ohne Gruppe“.", { name: draft.name }))) return;
  const layout = overviewLayout();
  const assign = Object.fromEntries(Object.entries(layout.assign).filter(([, id]) => id !== draft.id));
  const groups = groupList().filter((g) => g.id !== draft.id);
  draft = null;
  await saveLayout({ ...layout, groups, assign });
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
  const layout = overviewLayout();
  if (what === "group") {
    const groups = groupList();
    const ids = swapped(groups.map((g) => g.id), id, step);
    await saveLayout({ ...layout, groups: ids.map((x) => groups.find((g) => g.id === x)) });
    return;
  }
  const shown = overviewGroups().flatMap((g) => swapped(g.clients.map((c) => c.name), id, step));
  await saveLayout({ ...layout, order: shown });
}

async function assignClient(name, groupId) {
  const layout = overviewLayout();
  const assign = { ...layout.assign };
  if (groupId) assign[name] = groupId; else delete assign[name];
  await saveLayout({ ...layout, groups: groupList(), assign });
}

function isOpen(g) {
  return g.id in openNow ? openNow[g.id] : !g.folded;
}

function setCollapsed(id, isCollapsed) {
  openNow[id] = !isCollapsed;
  syncCollapsed(id, isCollapsed);
}

function syncCollapsed(id, isCollapsed) {
  document.querySelectorAll(`details.group[data-group="${CSS.escape(id)}"]`).forEach((d) => {
    if (d.open === isCollapsed) d.open = !isCollapsed;
  });
}

async function saveLayout(layout, rethrow = false) {
  const before = state.overview_layout;
  state.overview_layout = layout;
  renderGrouped();
  try {
    state.overview_layout = await api("overview-layout", "POST", layout);
  } catch (e) {
    state.overview_layout = before;
    if (rethrow) throw e;
    alert(e.message);
  }
  renderGrouped();
}

function setUpOverview() {
  $("#btn-groups").addEventListener("click", () => { customizing = !customizing; draft = null; renderClients(); });
}
