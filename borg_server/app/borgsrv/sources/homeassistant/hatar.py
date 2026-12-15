# SPDX-License-Identifier: GPL-3.0-or-later
"""Format der HA-Backups: entpacken für die Deduplizierung und wieder zusammenbauen.

Ein HA-Backup ist ein äußeres tar mit inneren ``*.tar.gz``. Für das Archiv im
Repo werden äußeres und innere tars zu einem Dateibaum ``flatten``; der Aufbau
(``layout``: Namen, Rechte, welche Einträge innere tars waren) steht mit den
Metadaten im Archiv-Kommentar. ``rebuild_into`` baut daraus wieder ein
gleichwertiges HA-Backup (gleiche Dateinamen, innere Archive neu gepackt).

Verschlüsselte innere Archive (SecureTar) öffnet ``layout``/``flatten`` mit dem
passenden Schlüssel aus dem ``KeyRing`` des HA-Clients; der Aufbau merkt sich
SecureTar-Version und Fingerabdruck des Schlüssels (``secure``), und
``rebuild_into`` verschlüsselt sie damit wieder. Ohne passenden Schlüssel
bleiben sie unverändert als Dateien (``encrypted``), dann ohne Deduplizierung.
"""

import base64
import copy
import json
import os
import tarfile

from securetar import SecureTarError

from ...i18n import tr
from . import hacrypt

COMMENT_PREFIX = "ha1:"
TAR_EXTS = (".tar.gz", ".tgz", ".tar")


class LayoutMismatch(Exception):
    """Das Archiv im Repo passt nicht zum gespeicherten Aufbau."""


def encode_comment(meta, layout_entries):
    """Metadaten und Aufbau als Archiv-Kommentar."""
    return COMMENT_PREFIX + base64.b64encode(json.dumps(
        {"meta": meta, "layout": layout_entries}, separators=(",", ":")).encode()).decode()


def decode_comment(comment):
    """Archiv-Kommentar -> {"meta", "layout"} oder None (kein HA-Archiv)."""
    if not comment or not comment.startswith(COMMENT_PREFIX):
        return None
    try:
        return json.loads(base64.b64decode(comment[len(COMMENT_PREFIX):]))
    except ValueError:
        return None


def _plain(name):
    return name[2:] if name.startswith("./") else name


def _split(name):
    base = _plain(name)
    for ext in TAR_EXTS:
        if base.endswith(ext):
            return base[: -len(ext)], ext
    return base, ""


def _open_inner(outer, member, keyring=None, secure=None):
    """Inneres tar als Stream öffnen (verschlüsselt mit ``secure`` aus dem Aufbau); (None, None), wenn es keins ist."""
    try:
        fileobj = outer.extractfile(member)
        if secure:
            fileobj = keyring.decrypted(secure["key"], fileobj, member.size)
        t = tarfile.open(fileobj=fileobj, mode="r|*")
        return t, t.next()
    except (tarfile.TarError, OSError, EOFError, ValueError, SecureTarError):
        return None, None


def _secure(outer, member, keyring):
    """(SecureTar-Angaben, verschlüsselt?) eines inneren Archivs; Angaben None, wenn kein Schlüssel passt."""
    version = hacrypt.version_of(outer.extractfile(member))
    if not version:
        return None, False
    key = keyring.find(lambda: outer.extractfile(member), member.size) if keyring else None
    return ({"version": version, "key": key} if key else None), True


def _inner_layout(outer, member, stem, ext, keyring):
    secure, encrypted = _secure(outer, member, keyring)
    inner, first = (None, None) if encrypted and not secure else _open_inner(outer, member, keyring, secure)
    if inner is None:
        return {"kind": "file", "path": f"_raw/{stem}{ext}", **({"encrypted": True} if encrypted else {})}
    inner.close()
    entry = {"kind": "tar", "dir": stem, "gzip": ext != ".tar",
             "dot": bool(first and (first.name == "." or first.name.startswith("./")))}
    if secure:
        entry["secure"] = secure
    return entry


def _tar(src):
    """Äußeres tar öffnen: Pfad oder geöffnete Datei."""
    if isinstance(src, str):
        return tarfile.open(src, mode="r:")
    src.seek(0)
    return tarfile.open(fileobj=src, mode="r:")


def layout(src, keyring=None):
    """Aufbau des HA-Backups: äußere Einträge, welche davon entpackbare tars sind (verschlüsselte mit ``keyring``)."""
    out = []
    with _tar(src) as outer:
        for m in outer:
            e = {"name": m.name, "mode": m.mode, "mtime": m.mtime, "uid": m.uid, "gid": m.gid,
                 "uname": m.uname, "gname": m.gname}
            stem, ext = _split(m.name)
            if m.isdir():
                e["kind"] = "dir"
            elif m.isfile() and ext:
                e.update(_inner_layout(outer, m, stem, ext, keyring))
            elif m.isfile():
                e.update(kind="file", path=stem)
            else:
                continue
            out.append(e)
    return out


def flatten(src, lay, out, keyring=None):
    """Äußeres und innere tars als einen Dateibaum in das tar ``out`` schreiben (verschlüsselte mit ``keyring``)."""
    by_name = {e["name"]: e for e in lay}
    with _tar(src) as outer:
        for m in outer:
            e = by_name.get(m.name)
            if not e or e["kind"] == "dir":
                continue
            if e["kind"] == "file":
                n = copy.copy(m)
                n.name = e["path"]
                out.addfile(n, outer.extractfile(m))
                continue
            inner, im = _open_inner(outer, m, keyring, e.get("secure"))
            if inner is None:
                raise RuntimeError(tr("{name} lässt sich nicht mehr öffnen.", name=m.name))
            prefix = e["dir"] + "/"
            while im is not None:
                rel = _plain(im.name)
                if rel not in (".", ""):
                    n = copy.copy(im)
                    n.name = prefix + rel
                    if im.islnk():
                        n.linkname = prefix + _plain(im.linkname)
                    out.addfile(n, inner.extractfile(im) if im.isfile() else None)
                im = inner.next()
            inner.close()


def key_fingerprints(layout_entries):
    """Fingerabdrücke der Schlüssel, die der Rückbau zum Wiederverschlüsseln braucht."""
    return {e["secure"]["key"] for e in layout_entries if e.get("secure")}


def stored_encrypted(layout_entries):
    """Liegen innere Archive verschlüsselt im Repo (kein passender Schlüssel beim Übernehmen)?"""
    return any(e.get("encrypted") for e in layout_entries)


def rebuild_into(layout_entries, exported_tar, out, inner_path, keyring=None):
    """HA-Backup nach ``layout_entries`` in das tar ``out`` schreiben; Einträge kommen aus ``exported_tar``.

    ``inner_path`` ist eine Arbeitsdatei für die neu gepackten inneren tars; ``keyring``
    verschlüsselt sie wieder, wenn sie verschlüsselt angekommen waren.
    """
    members = _ExportedMembers(exported_tar)
    for entry in layout_entries:
        _rebuild_entry(entry, members, out, inner_path, keyring)


class _ExportedMembers:
    def __init__(self, tar):
        self.tar = tar
        self.current = tar.next()

    def take(self):
        member = self.current
        data = self.tar.extractfile(member) if member.isfile() else None
        return member, data

    def advance(self):
        self.current = self.tar.next()

    def close(self):
        self.tar.close()


def _outer_tarinfo(entry):
    info = tarfile.TarInfo(entry["name"])
    for k in ("mode", "mtime", "uid", "gid", "uname", "gname"):
        setattr(info, k, entry[k])
    return info


def _rebuild_entry(entry, members, out, inner_path, keyring):
    info = _outer_tarinfo(entry)
    if entry["kind"] == "dir":
        info.type = tarfile.DIRTYPE
        out.addfile(info)
    elif entry["kind"] == "file":
        _rebuild_plain_file(entry, info, members, out)
    else:
        _rebuild_inner_tar(entry, members, inner_path)
        if entry.get("secure"):
            _add_encrypted(info, inner_path, entry["secure"], keyring, out)
        else:
            _add_plain(info, inner_path, out)
        os.unlink(inner_path)


def _add_plain(info, inner_path, out):
    info.size = os.path.getsize(inner_path)
    with open(inner_path, "rb") as f:
        out.addfile(info, f)


def _add_encrypted(info, inner_path, secure, keyring, out):
    if keyring is None:
        raise hacrypt.MissingKey(tr("Für dieses Backup ist kein HA-Backup-Schlüssel hinterlegt."))
    with open(inner_path, "rb") as plain, keyring.encrypted(secure["key"], secure["version"], plain,
                                                            os.path.getsize(inner_path)) as encrypted:
        info.size = encrypted.ciphertext_size
        out.addfile(info, encrypted)


def _rebuild_plain_file(entry, info, members, out):
    member = members.current
    if member is None or member.name.rstrip("/") != entry["path"]:
        raise LayoutMismatch(tr("Archiv passt nicht zum Aufbau ({path}).", path=entry['path']))
    info.size = member.size
    out.addfile(info, members.tar.extractfile(member))
    members.advance()


def _ha_root_entry(mtime):
    root = tarfile.TarInfo(".")
    root.type, root.mode, root.mtime = tarfile.DIRTYPE, 0o755, mtime
    return root


def _rebuild_inner_tar(entry, members, inner_path):
    prefix = entry["dir"] + "/"
    dot = "./" if entry.get("dot") else ""
    options = {"compresslevel": 6} if entry["gzip"] else {}
    with tarfile.open(inner_path, mode="w:gz" if entry["gzip"] else "w", format=tarfile.PAX_FORMAT,
                      **options) as inner:
        if dot:
            inner.addfile(_ha_root_entry(entry["mtime"]))
        while members.current is not None and members.current.name.startswith(prefix):
            member, data = members.take()
            renamed = copy.copy(member)
            renamed.name = dot + member.name[len(prefix):]
            if member.islnk() and member.linkname.startswith(prefix):
                renamed.linkname = dot + member.linkname[len(prefix):]
            inner.addfile(renamed, data)
            members.advance()
