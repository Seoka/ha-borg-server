# SPDX-License-Identifier: GPL-3.0-or-later
"""Entschlüsselten Signal-Stand zum Lesen am PC ausgeben: je Chat eine HTML-Seite, dazu die Medien.

Feldnummern nach ``Backup.proto`` von Signal. Was die Seite nicht darstellt (Anrufe, Gruppenänderungen …),
erscheint als kurzer Hinweis.
"""

import datetime as dt
import gzip
import hashlib
import html
import mimetypes
import os
import re

from ...i18n import tr
from . import signalbackup
from .protowire import Message

STYLE = ("body{font-family:sans-serif;max-width:50em;margin:auto;padding:1em}.m{margin:.6em 0;padding:.5em .8em;"
         "border-radius:.6em;background:#eee}.ich{background:#d5e6ff;margin-left:4em}small{color:#555}"
         "img,video{max-width:100%;max-height:30em;display:block}p{margin:.2em 0;white-space:pre-wrap}")
UNSAFE_RE = re.compile(r"[^\w .-]+")


def _frames(path):
    with gzip.open(path, "rb") as f:
        while True:
            length = shift = 0
            while True:
                byte = f.read(1)
                if not byte:
                    return
                length |= (byte[0] & 0x7F) << shift
                shift += 7
                if not byte[0] & 0x80:
                    break
            data = f.read(length)
            if len(data) != length:
                raise ValueError("frame")
            yield Message(data)


def _recipient_name(recipient):
    if 5 in recipient:
        return tr("Ich")
    if 3 in recipient:
        return recipient.message(3, 5, 2).text(1) or tr("Gruppe")
    if 6 in recipient:
        return "Signal"
    contact = recipient.message(2)
    nickname = contact.message(16)
    names = (f"{nickname.text(1)} {nickname.text(2)}", f"{contact.text(18)} {contact.text(19)}",
             f"{contact.text(11)} {contact.text(12)}", contact.text(3), f"+{contact.number(4)}" if 4 in contact else "")
    return next((n.strip() for n in names if n.strip()), tr("Unbekannt"))


def _when(milliseconds):
    return dt.datetime.fromtimestamp(milliseconds / 1000).strftime("%d.%m.%Y %H:%M")


class _Media:
    def __init__(self, files_dir, target):
        self.files_dir = files_dir
        self.target = target
        self.done = {}

    def html(self, pointer, fallback=""):
        locator = pointer.message(13)
        label = html.escape(pointer.text(7) or fallback or tr("Anhang"))
        key, digest = locator.bytes(9), locator.bytes(10)
        name = hashlib.sha256(digest + key).hexdigest() if len(key) == 64 and digest else None
        if name and name not in self.done:
            self.done[name] = self._decrypt(name, key, locator.number(3), pointer)
        written = self.done.get(name)
        if not written:
            return f"<p><small>[{label}: {tr('nicht im Backup')}]</small></p>"
        link = f"Medien/{written}"
        kind = pointer.text(4)
        if kind.startswith("image/"):
            return f'<a href="{link}"><img src="{link}" alt="{label}" loading="lazy"></a>'
        if kind.startswith(("video/", "audio/")):
            tag = kind[:5]
            return f'<{tag} src="{link}" controls preload="none"></{tag}>'
        return f'<p><a href="{link}">{label}</a></p>'

    def _decrypt(self, name, key, size, pointer):
        source = os.path.join(self.files_dir, name[:2], name)
        if not os.path.isfile(source):
            return None
        own = os.path.splitext(pointer.text(7))[1]
        extension = own if re.fullmatch(r"\.\w{1,8}", own) else mimetypes.guess_extension(pointer.text(4)) or ""
        written = name[:20] + extension
        os.makedirs(self.target, exist_ok=True)
        try:
            opened = signalbackup.open_encrypted(source, os.path.join(self.target, written), key[:32], key[32:], size)
        except (ValueError, signalbackup.SignalError):
            opened = False
        return written if opened else None


def _paragraph(text):
    return f"<p>{html.escape(text)}</p>" if text else ""


def _note(text):
    return f"<p><small>[{html.escape(text)}]</small></p>"


def _reactions(message, number, names):
    found = [f"{r.text(1)} {names.get(r.number(2), '')}".strip() for r in message.messages(number)]
    return f"<small>{html.escape(', '.join(found))}</small>" if found else ""


def _content(item, media, names):
    if 11 in item:
        message = item.message(11)
        quote = _note(tr("Antwort auf: {text}", text=message.message(1, 3).text(1)[:200])) if 1 in message else ""
        attachments = "".join(media.html(a.message(1)) for a in message.messages(3))
        long_text = media.html(message.message(5), tr("Ganzer Text")) if 5 in message else ""
        return quote + _paragraph(message.message(2).text(1)) + long_text + attachments + _reactions(message, 6, names)
    if 13 in item:
        sticker = item.message(13, 1)
        return media.html(sticker.message(5), tr("Sticker") + " " + sticker.text(4)) + _reactions(item.message(13), 2, names)
    if 18 in item:
        view_once = item.message(18, 1)
        return media.html(view_once.message(1)) if 1 in view_once else _note(tr("Einmal ansehen"))
    if 19 in item:
        reply = item.message(19)
        return _note(tr("Antwort auf eine Story")) + _paragraph(reply.message(1, 1).text(1) or reply.text(2))
    if 20 in item:
        poll = item.message(20)
        return _paragraph("\n".join([poll.text(1), *(f"– {o.text(1)} ({len(o.messages(2))})" for o in poll.messages(3))]))
    if 14 in item or 22 in item:
        return _note(tr("Gelöschte Nachricht"))
    if 12 in item:
        return _note(tr("Kontakt"))
    if 15 in item:
        return _note(tr("Anruf oder Änderung am Chat"))
    return _note(tr("Andere Nachricht"))


def _entry(item, media, names):
    mine = 9 in item
    author = tr("Ich") if mine else names.get(item.number(2), tr("Unbekannt"))
    return (f'<div class="m{" ich" if mine else ""}"><small>{html.escape(author)}, {_when(item.number(3))}</small>'
            f"{_content(item, media, names)}</div>\n")


def _page(title, body):
    title = html.escape(title)
    return (f'<!doctype html><meta charset="utf-8"><title>{title}</title><style>{STYLE}</style>'
            f"<h1>{title}</h1>\n{body}")


def export(snapshot, target):
    """Stand ``snapshot`` (mit ``main.gz``) lesbar in den Ordner ``target`` schreiben; liefert die Zahl der Chats."""
    os.makedirs(target)
    media = _Media(os.path.join(os.path.dirname(snapshot), "files"), os.path.join(target, "Medien"))
    names, chats, pages = {}, {}, {}
    frames = _frames(os.path.join(snapshot, signalbackup.MAIN + signalbackup.READABLE_SUFFIX))
    next(frames, None)
    for frame in frames:
        if 2 in frame:
            recipient = frame.message(2)
            names[recipient.number(1)] = _recipient_name(recipient)
        elif 3 in frame:
            chat = frame.message(3)
            chats[chat.number(1)] = names.get(chat.number(2), tr("Unbekannt"))
        elif 4 in frame:
            item = frame.message(4)
            pages.setdefault(item.number(1), []).append(_entry(item, media, names))
    links = []
    for chat_id, entries in sorted(pages.items(), key=lambda p: chats.get(p[0], "").lower()):
        title = chats.get(chat_id, tr("Unbekannt"))
        name = f"{UNSAFE_RE.sub('_', title)[:60].strip(' .') or 'Chat'}-{chat_id}.html"
        with open(os.path.join(target, name), "w", encoding="utf-8") as f:
            f.write(_page(title, "".join(entries)))
        links.append(f'<p><a href="{html.escape(name)}">{html.escape(title)}</a> <small>({len(entries)})</small></p>\n')
    with open(os.path.join(target, "index.html"), "w", encoding="utf-8") as f:
        f.write(_page("Signal", "".join(links)))
    return len(pages)
