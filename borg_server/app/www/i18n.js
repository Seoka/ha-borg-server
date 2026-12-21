"use strict";

// Übersetzung und Formate der Oberfläche. Deutsch ist die Ausgangssprache und zugleich der Schlüssel;
// die Übersetzungen der gewählten Sprache liefert der Server (api/language). Erst danach laufen
// kinds.js und app.js, damit auch ihre Konstanten übersetzt sind.

const I18N = { language: "de", messages: {} };

function tr(text, params) {
  const translated = I18N.messages[text] || text;
  if (!params) return translated;
  return translated.replace(/\{\{|\}\}|\{(\w+)\}/g, (m, name) => (name === undefined ? m[0] : String(params[name] ?? "")));
}

function trPlural(one, other, count, params) {
  return tr(count === 1 ? one : other, params);
}

function formatNumber(value, digits = 0) {
  return new Intl.NumberFormat(I18N.language, { minimumFractionDigits: digits, maximumFractionDigits: digits }).format(value);
}

function formatDateTime(iso) {
  return new Date(iso).toLocaleString(I18N.language, { dateStyle: "short", timeStyle: "short" });
}

function formatRelative(seconds, unit) {
  return new Intl.RelativeTimeFormat(I18N.language, { numeric: "auto" }).format(-Math.round(seconds), unit);
}

function translatePage(root) {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const text = node.nodeValue.trim();
    if (text && I18N.messages[text]) node.nodeValue = node.nodeValue.replace(text, I18N.messages[text]);
  }
  root.querySelectorAll("[placeholder], [title], [aria-label]").forEach((el) => {
    for (const attr of ["placeholder", "title", "aria-label"]) {
      const text = el.getAttribute(attr);
      if (text && I18N.messages[text]) el.setAttribute(attr, I18N.messages[text]);
    }
  });
}

function loadScript(src) {
  return new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = src;
    script.onload = resolve;
    script.onerror = reject;
    document.body.appendChild(script);
  });
}

async function startApp() {
  try {
    const r = await fetch("api/language", { headers: { "X-Requested-With": "borg-ui" } });
    if (r.ok) Object.assign(I18N, await r.json());
  } catch {
    I18N.messages = {};
  }
  document.documentElement.lang = I18N.language;
  translatePage(document.body);
  await loadScript("kinds.js");
  await loadScript("overview.js");
  await loadScript("app.js");
}

startApp();
