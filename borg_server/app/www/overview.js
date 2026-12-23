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
const OP_LABELS = { is: tr("ist"), not: tr("ist nicht"), contains: tr("enthält"), not_contains: tr("enthält nicht"), starts: tr("beginnt mit"), ends: tr("endet auf"), regex: tr("passt zu (Regex)") };
const FIELD_OPS = { kind: ["is", "not"], name: ["is", "not", "contains", "not_contains", "starts", "ends", "regex"], state: ["is", "not"] };
const NEGATED = { not: "is", not_contains: "contains" };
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
  return (state.kinds || []).map((k) => ({ id: "art-" + k.kind, name: k.label, sort: "manual", folded: false,
    when: { join: "or", items: [{ field: "kind", op: "is", value: k.kind }] } }));
}

function groupList() {
  return overviewLayout().groups || kindGroups();
}

function textMatches(op, text, value) {
  const t = String(text || "").toLowerCase();
  const v = value.toLowerCase();
  if (op === "regex") return regexMatches(value, text);
  return { is: t === v, contains: t.includes(v), starts: t.startsWith(v), ends: t.endsWith(v) }[op];
}

function regexMatches(pattern, text) {
  try { return new RegExp(pattern, "i").test(String(text || "")); } catch { return false; }
}

function ruleMatches(rule, c, st) {
  const op = NEGATED[rule.op] || rule.op;
  let hit;
  if (rule.field === "kind") hit = c.kind === rule.value;
  else if (rule.field === "state") hit = (STATE_RULES[rule.value] || []).includes(st.cls);
  else hit = textMatches(op, clientTitle(c), rule.value) || textMatches(op, c.name, rule.value);
  return rule.op in NEGATED ? !hit : hit;
}

function isCondition(item) {
  return "join" in item;
}

function conditionMatches(cond, c, st) {
  const items = cond.items.filter((i) => !isCondition(i) || i.items.length);
  if (!items.length) return null;
  const test = (i) => (isCondition(i) ? conditionMatches(i, c, st) : ruleMatches(i, c, st));
  return cond.join === "and" ? items.every(test) : items.some(test);
}

function groupMatches(g, c, st) {
  return conditionMatches(g.when, c, st) === true;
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
  const homes = (c) => {
    const found = groups.filter((g) => (assign[c.name] || []).includes(g.id) || groupMatches(g, c, states[c.name])).map((g) => g.id);
    return found.length ? found : [REST];
  };
  const homesOf = Object.fromEntries(state.clients.map((c) => [c.name, homes(c)]));
  const rest = { id: REST, name: tr("Ohne Gruppe"), sort: "manual", rules: [] };
  return [...groups, rest].map((g) => ({ ...g, clients: sortClients(state.clients.filter((c) => homesOf[c.name].includes(g.id)), g.sort, states) }))
    .filter((g) => g.clients.length || (withEmpty && g.id !== REST))
    .map((g) => ({ ...g, states: g.clients.map((c) => states[c.name]) }));
}

function moveButtons(what, id, first, last, group = "") {
  const where = group ? ` data-in="${esc(group)}"` : "";
  return `<span class="move"><button class="small ghost" data-move="${what}" data-id="${esc(id)}"${where} data-step="-1" ${first ? "disabled" : ""}
      aria-label="${tr("nach oben")}">▲</button><button class="small ghost" data-move="${what}" data-id="${esc(id)}"${where} data-step="1" ${last ? "disabled" : ""}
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

let openChoice = null;

function groupChoice(g, c, st) {
  const key = `${g.id}/${c.name}`;
  const chosen = overviewLayout().assign[c.name] || [];
  const boxes = groupList().map((other) => {
    const byRule = groupMatches(other, c, st);
    const hint = byRule ? ` <span class="muted">${tr("(per Regel)")}</span>` : "";
    return `<label class="inline"><input type="checkbox" data-assign="${esc(c.name)}" value="${esc(other.id)}"
      ${byRule || chosen.includes(other.id) ? "checked" : ""} ${byRule ? "disabled" : ""}> ${esc(other.name)}${hint}</label>`;
  });
  if (!boxes.length) return "";
  return `<details class="group-choice" data-choice="${esc(key)}" ${openChoice === key ? "open" : ""}><summary>${tr("Gruppen")}</summary>${boxes.join("")}</details>`;
}

function groupHead(g, gi, count, manage, summary, editable) {
  const edit = manage && g.id !== REST ? `<button class="small ghost" data-edit-group="${esc(g.id)}">${tr("Bearbeiten")}</button>` : "";
  const tools = (manage && g.id !== REST ? moveButtons("group", g.id, gi === 0, gi === count - 1) : "") + edit;
  return `<summary class="row"${editable && g.id !== REST ? ` data-hold-edit="${esc(g.id)}"` : ""}><h2>${esc(g.name)}${summary ? ` <span class="muted">${g.clients.length}</span>` : ""}</h2>
    <span class="group-tools">${summary ? groupSummary(g.states) : ""}${tools}</span></summary>`;
}

function clientTools(g, c, ci) {
  return `${groupChoice(g, c, g.states[ci])}${g.sort === "manual" ? moveButtons("client", c.name, ci === 0, ci === g.clients.length - 1, g.id) : ""}`;
}

function groupedHtml(groups, card, manage, summary, editable = false) {
  const movable = groups.filter((g) => g.id !== REST).length;
  const newGroup = manage ? (draft && draft.isNew ? groupEditor() : `<div class="actions"><button class="small ghost" id="btn-add-group">${tr("Gruppe hinzufügen")}</button></div>`) : "";
  return newGroup + groups.map((g, gi) => `<details class="group" data-group="${esc(g.id)}" ${manage || isOpen(g) || (editable && draft && draft.id === g.id) ? "open" : ""}>
      ${groupHead(g, gi, movable, manage, summary, editable)}
      ${editable && draft && !draft.isNew && draft.id === g.id ? groupEditor() : ""}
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
  list.innerHTML = groupedHtml(overviewGroups(), card, customizing, false, true);
  bindCollapse(list, customizing);
  list.querySelectorAll("summary button").forEach((b) => b.addEventListener("click", (ev) => ev.preventDefault()));
  list.querySelectorAll("[data-move]").forEach((b) =>
    b.addEventListener("click", () => move(b.dataset.move, b.dataset.id, Number(b.dataset.step), b.dataset.in)));
  list.querySelectorAll("[data-assign]").forEach((s) =>
    s.addEventListener("change", () => assignClient(s.dataset.assign, s.value, s.checked)));
  list.querySelectorAll("[data-choice]").forEach((d) =>
    d.addEventListener("toggle", () => { openChoice = d.open ? d.dataset.choice : (openChoice === d.dataset.choice ? null : openChoice); }));
  list.querySelectorAll("[data-edit-group]").forEach((b) =>
    b.addEventListener("click", () => editGroup(b.dataset.editGroup)));
  list.querySelectorAll("[data-hold-edit]").forEach(bindLongPress);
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

const HOLD_MS = 600;

function bindLongPress(summary) {
  let timer = null;
  let held = false;
  const stop = () => clearTimeout(timer);
  summary.addEventListener("pointerdown", () => {
    held = false;
    timer = setTimeout(() => { held = true; editGroup(summary.dataset.holdEdit); }, HOLD_MS);
  });
  ["pointerup", "pointerleave", "pointercancel"].forEach((e) => summary.addEventListener(e, stop));
  summary.addEventListener("click", (ev) => { if (held) ev.preventDefault(); });
  summary.addEventListener("contextmenu", (ev) => ev.preventDefault());
}

function nodeAt(path) {
  return path === "" ? draft.when : path.split(".").reduce((node, i) => node.items[Number(i)], draft.when);
}

function parentOf(path) {
  const parts = path.split(".");
  const index = Number(parts.pop());
  return { parent: nodeAt(parts.join(".")), index };
}

function child(path, i) {
  return path === "" ? String(i) : `${path}.${i}`;
}

function newRule() {
  return { field: "name", op: "contains", value: "" };
}

function ruleValueField(rule, path) {
  if (rule.field === "kind") {
    const kinds = Object.fromEntries((state.kinds || []).map((k) => [k.kind, k.label]));
    return `<select data-path="${path}" data-f="value">${options(Object.keys(kinds), kinds, rule.value)}</select>`;
  }
  if (rule.field === "state") return `<select data-path="${path}" data-f="value">${options(Object.keys(STATE_LABELS), STATE_LABELS, rule.value)}</select>`;
  return `<input data-path="${path}" data-f="value" maxlength="64" value="${esc(rule.value)}" placeholder="${tr("z. B. garten")}">`;
}

function ruleHtml(rule, path) {
  return `<div class="rule">
      <select data-path="${path}" data-f="field">${options(Object.keys(FIELD_LABELS), FIELD_LABELS, rule.field)}</select>
      <select data-path="${path}" data-f="op">${options(FIELD_OPS[rule.field], OP_LABELS, rule.op)}</select>
      ${ruleValueField(rule, path)}
      <button class="small ghost" type="button" data-remove="${path}" aria-label="${tr("Regel entfernen")}">✕</button></div>`;
}

const JOIN_LABELS = { and: tr("UND (alle)"), or: tr("ODER (eine)") };

function conditionHtml(cond, path, depth) {
  const items = cond.items.map((item, i) => (isCondition(item) ? conditionHtml(item, child(path, i), depth + 1) : ruleHtml(item, child(path, i)))).join("");
  const nested = path !== "";
  return `<div class="cond${nested ? " nested" : ""}">
    <div class="cond-head">
      ${nested ? "" : `<b>${tr("Automatisch hierher, wenn")}</b>`}
      <select data-path="${path}" data-f="join" aria-label="${tr("Verknüpfung")}">${options(["and", "or"], JOIN_LABELS, cond.join)}</select>
      ${nested ? `<button class="small ghost" type="button" data-remove="${path}" aria-label="${tr("Klammer entfernen")}">✕</button>` : ""}
    </div>
    ${items || `<small>${nested ? tr("Leere Klammer: zählt nicht.") : tr("Keine Regeln: nur von Hand zugeordnete Clients.")}</small>`}
    <div class="cond-add">
      <button class="small ghost" type="button" data-add-rule="${path}">${tr("+ Regel")}</button>
      ${depth < 3 ? `<button class="small ghost" type="button" data-add-group="${path}">${tr("+ Klammer")}</button>` : ""}
    </div></div>`;
}

function groupEditor() {
  return `<div class="card group-edit">
    <h2>${draft.isNew ? tr("Neue Gruppe") : tr("Gruppe bearbeiten")}</h2>
    <label>${tr("Name")}<input data-g="name" maxlength="40" value="${esc(draft.name)}"></label>
    <label class="check"><input type="checkbox" data-g="folded" ${draft.folded ? "checked" : ""}> ${tr("Anfangs eingeklappt")}</label>
    ${conditionHtml(draft.when, "", 1)}
    <small>${tr("Von Hand zugeordnete Clients gehen vor. Sonst kommt ein Client in die erste Gruppe von oben, deren Regeln passen.")}</small>
    <label>${tr("Sortierung")}<select data-g="sort">${options(Object.keys(SORT_LABELS), SORT_LABELS, draft.sort)}</select></label>
    <div class="error hidden" id="group-error"></div>
    <div class="actions">
      <button class="small" type="button" data-save-group>${tr("Speichern")}</button>
      <button class="small ghost" type="button" data-cancel-group>${tr("Abbrechen")}</button>
      ${draft.isNew ? "" : `<button class="small danger" type="button" data-delete-group>${tr("Gruppe löschen")}</button>`}
    </div></div>`;
}

function updateDraft(el) {
  const node = nodeAt(el.dataset.path);
  const f = el.dataset.f;
  node[f] = el.value;
  if (f !== "field") return false;
  node.op = FIELD_OPS[node.field][0];
  node.value = node.field === "kind" ? (state.kinds[0] || {}).kind : node.field === "state" ? "problem" : "";
  return true;
}

function bindGroupEditor(editor) {
  const redraw = (change) => { change(); renderGrouped(); };
  const g = (f) => $(`[data-g="${f}"]`, editor);
  g("name").addEventListener("input", () => { draft.name = g("name").value; });
  g("folded").addEventListener("change", () => { draft.folded = g("folded").checked; });
  g("sort").addEventListener("change", () => { draft.sort = g("sort").value; });
  editor.querySelectorAll("[data-path][data-f]").forEach((el) => el.addEventListener(el.tagName === "INPUT" ? "input" : "change", () => {
    if (updateDraft(el)) renderGrouped();
  }));
  editor.querySelectorAll("[data-add-rule]").forEach((b) =>
    b.addEventListener("click", () => redraw(() => nodeAt(b.dataset.addRule).items.push(newRule()))));
  editor.querySelectorAll("[data-add-group]").forEach((b) =>
    b.addEventListener("click", () => redraw(() => nodeAt(b.dataset.addGroup).items.push({ join: "or", items: [newRule()] }))));
  editor.querySelectorAll("[data-remove]").forEach((b) => b.addEventListener("click", () => redraw(() => {
    const { parent, index } = parentOf(b.dataset.remove);
    parent.items.splice(index, 1);
  })));
  $("[data-cancel-group]", editor).addEventListener("click", () => { draft = null; renderGrouped(); });
  $("[data-save-group]", editor).addEventListener("click", saveGroup);
  const remove = $("[data-delete-group]", editor);
  if (remove) remove.addEventListener("click", deleteGroup);
}

function trimmed(cond) {
  return { join: cond.join, items: cond.items.map((i) => (isCondition(i) ? trimmed(i) : { ...i, value: i.value.trim() })) };
}

function editGroup(id) {
  const g = id && groupList().find((x) => x.id === id);
  draft = g ? JSON.parse(JSON.stringify(g)) : { id: "g-" + Date.now().toString(36), isNew: true, name: "", sort: "manual", folded: false, when: { join: "or", items: [] } };
  renderGrouped();
  const name = $("#client-list .group-edit [data-g=name]");
  if (name) name.focus();
}

async function saveGroup() {
  const { isNew, ...group } = draft;
  group.name = group.name.trim();
  group.when = trimmed(group.when);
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
  const assign = Object.fromEntries(Object.entries(layout.assign).map(([name, ids]) => [name, ids.filter((id) => id !== draft.id)]));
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

async function move(what, id, step, groupId) {
  const layout = overviewLayout();
  if (what === "group") {
    const groups = groupList();
    const ids = swapped(groups.map((g) => g.id), id, step);
    await saveLayout({ ...layout, groups: ids.map((x) => groups.find((g) => g.id === x)) });
    return;
  }
  const group = overviewGroups().find((g) => g.id === groupId);
  if (!group) return;
  const members = group.clients.map((c) => c.name);
  const reordered = swapped(members, id, step);
  const all = sortClients(state.clients, "manual", {}).map((c) => c.name);
  let next = 0;
  await saveLayout({ ...layout, order: all.map((name) => (members.includes(name) ? reordered[next++] : name)) });
}

async function assignClient(name, groupId, on) {
  const layout = overviewLayout();
  const others = (layout.assign[name] || []).filter((id) => id !== groupId);
  const assign = { ...layout.assign, [name]: on ? [...others, groupId] : others };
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
