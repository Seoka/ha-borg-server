"use strict";

// Oberflächen-Teil der Herkunftsarten (Gegenstück zu borgsrv/sources/<art>/).
// Namen, Texte, Port und Download-Formate kommen vom Server (state.kinds); hier steht nur,
// was eine Art in der Oberfläche anders zeigt. Jede Methode ist freiwillig.

const KIND_UI = {
  ssh: {
    formFields: "#ssh-fields",
    setupHint: "#setup-hint-ssh",
    listRows: (c) => `<div><span>${tr("Key")}</span><b>${keySinceText(c.key_since)}</b></div>`,
    formBody: (f) => ({ public_key: f.public_key.value.trim() }),
    requiredFields: ["public_key"],
  },

  ha: {
    formFields: "#ha-fields",
    formFieldsOnlyNew: true,
    setupHint: "#setup-hint-ha",
    emptyText: () => tr("noch kein Backup"),
    error: () => (state.ha_backups || {}).error,
    uploadText: (act) => tr("Home Assistant lädt hoch seit {since}: {bytes}{extra}", { since: when(act.since), bytes: size(act.bytes), extra: act.size ? ` ${tr("von")} ` + size(act.size) : "" }),
    hideBufferBytes: true,
    listRows: (c) => `<div><span>${tr("Zugang")}</span><b>${c.local ? tr("automatisch") : c.has_token ? tr("eigenes Token") : tr("noch kein Token")}</b></div>
      <div><span>${tr("Backup-Schlüssel")}</span><b>${keySinceText(c.backup_key && c.backup_key.set && c.backup_key.since)}</b></div>`,
    listWarning: (c) => storedEncryptedWarning(c.name),
    allowedAny: (c) => (c.local ? tr("intern") : tr("überall")),
    titlePlaceholder: (c) => (c && c.local ? tr("Dieses Home Assistant") : null),
    openForm: (c) => { renderHaConnection(c); renderBackupKey(c); },
    deleteWarning: (count) => tr("{count} davon sind Home-Assistant-Backups; sie verschwinden auch aus der Liste in Home Assistant.", { count }),
  },

  sync: {
    formFields: "#sync-fields",
    formFieldsOnlyNew: true,
    setupHint: "#setup-hint-sync",
    customSetup: (name, setup) => renderSyncSetup(name, setup),
    overviewState: (c) => {
      const sv = syncView(c.name);
      if (((state.sync || {}).archiving || {}).client === c.name) return { text: tr("sichert"), cls: "run" };
      if (!c.device_id) return { text: tr("Gerät nicht gekoppelt"), cls: "warn" };
      if ((sv.folders || []).some((f) => f.state !== "idle" || f.need_bytes)) return { text: tr("gleicht ab"), cls: "run" };
      return null;
    },
    emptyText: (c) => (!(syncView(c.name).folders || []).length ? tr("wartet auf Ordner") : null),
    error: () => (state.sync || {}).error,
    summary: (c) => syncSummary(c, syncView(c.name)),
    listRows: (c) => `<div><span>${tr("Gerät")}</span><b title="${esc(c.device_id)}">${c.device_id ? `${tr("gekoppelt:")} ` + esc(c.device_id.slice(0, 7)) : tr("noch keins")}</b></div>
      <div><span>${tr("WhatsApp-Schlüssel")}</span><b>${keySinceText(c.whatsapp_key && c.whatsapp_key.set && c.whatsapp_key.since)}</b></div>`,
    openForm: (c) => { renderSyncDevice(c); renderWhatsappKey(c); },
  },

  shelly: {
    formFields: "#shelly-fields",
    overviewState: (c) => ((state.shelly || {}).running === c.name ? { text: tr("sichert"), cls: "run" } : null),
    summary: (c) => shellySummary(c),
    listRows: (c) => `<div><span>${tr("Adresse")}</span><b>${esc(c.endpoint || c.address)}</b></div>
      <div><span>${tr("Volles Backup")}</span><b>${c.reboot_allowed ? tr("{full_backup_from}–{full_backup_to}, mit Neustart", { full_backup_from: esc(c.full_backup_from), full_backup_to: esc(c.full_backup_to) }) : tr("aus (kein Neustart)")}</b></div>`,
    overviewActions: (c) => `<button class="small ghost" data-shelly-now="${esc(c.name)}">${tr("Jetzt sichern")}</button>`,
    requiredFields: ["address"],
    fillForm: (f, c) => {
      f.address.value = c.address || "";
      f.port.value = c.port !== 80 ? c.port : "";
      f.reboot_allowed.checked = c.reboot_allowed !== false;
      f.reboot_condition.value = c.reboot_only_when_off === false ? "watts" : "off";
      f.full_backup_from.value = c.full_backup_from || SHELLY_DEFAULTS.full_backup_from;
      f.full_backup_to.value = c.full_backup_to || SHELLY_DEFAULTS.full_backup_to;
      f.reboot_max_watts.value = c.reboot_max_watts ?? SHELLY_DEFAULTS.reboot_max_watts;
    },
    formBody: (f) => ({ address: f.address.value.trim(), port: f.port.value.trim(), reboot_allowed: f.reboot_allowed.checked,
      reboot_only_when_off: f.reboot_condition.value === "off", full_backup_from: f.full_backup_from.value,
      full_backup_to: f.full_backup_to.value, reboot_max_watts: f.reboot_max_watts.value.trim() }),
  },

  fritzbox: {
    formFields: "#fritzbox-fields",
    setupHint: "#setup-hint-fritzbox",
    overviewState: (c) => {
      if (((state.fritzbox || {}).archiving || {}).client === c.name) return { text: tr("sichert"), cls: "run" };
      return null;
    },
    waitingState: (c) => (fritzboxView(c.name).waiting ? { text: tr("gepuffert"), cls: "info" } : null),
    emptyText: () => tr("wartet auf erste Sicherung"),
    summary: (c) => fritzboxSummary(fritzboxView(c.name)),
    listRows: (c) => `<div><span>${tr("Zugang")}</span><b>${c.has_password ? tr("eigenes Kennwort") : tr("noch keins")}</b></div>`,
    listActions: (c) => `<button class="small ghost" data-mail-password="${esc(c.name)}">${tr("Neues Kennwort")}</button>`,
    fillForm: (f, c) => {
      f.store_decrypted.checked = !!c.store_decrypted;
      f.export_password.placeholder = c.export_password_set ? tr("gespeichert") : tr("noch keins");
    },
    formBody: (f) => ({ store_decrypted: f.store_decrypted.checked, export_password: f.export_password.value }),
  },
};

function kindInfo(kind) { return ((state && state.kinds) || []).find((k) => k.kind === kind) || {}; }
function kindUi(kind) { return KIND_UI[kind] || {}; }
