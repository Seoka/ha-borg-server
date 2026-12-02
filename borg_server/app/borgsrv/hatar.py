# SPDX-License-Identifier: GPL-3.0-or-later
"""Format der HA-Backups: entpacken für die Deduplizierung und wieder zusammenbauen.

Ein HA-Backup ist ein äußeres tar mit inneren ``*.tar.gz``. Für das Archiv im
Repo werden äußeres und innere tars zu einem Dateibaum ``flatten``; der Aufbau
(``layout``: Namen, Rechte, welche Einträge innere tars waren) steht mit den
Metadaten im Archiv-Kommentar. ``rebuild_into`` baut daraus wieder ein
gleichwertiges HA-Backup (gleiche Dateinamen, innere Archive neu gepackt).
Verschlüsselte innere Archive lassen sich nicht öffnen und bleiben Dateien.
"""

import base64
import copy
import json
import os
import tarfile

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


def _open_inner(outer, member):
    """Inneres tar als Stream öffnen; (None, None), wenn es keins ist (z. B. verschlüsselt)."""
    try:
        t = tarfile.open(fileobj=outer.extractfile(member), mode="r|*")
        return t, t.next()
    except (tarfile.TarError, OSError, EOFError, ValueError):
        return None, None


def _tar(src):
    """Äußeres tar öffnen: Pfad oder geöffnete Datei."""
    if isinstance(src, str):
        return tarfile.open(src, mode="r:")
    src.seek(0)
    return tarfile.open(fileobj=src, mode="r:")


def layout(src):
    """Aufbau des HA-Backups: äußere Einträge, welche davon entpackbare tars sind."""
    out = []
    with _tar(src) as outer:
        for m in outer:
            e = {"name": m.name, "mode": m.mode, "mtime": m.mtime, "uid": m.uid, "gid": m.gid,
                 "uname": m.uname, "gname": m.gname}
            stem, ext = _split(m.name)
            if m.isdir():
                e["kind"] = "dir"
            elif m.isfile() and ext:
                inner, first = _open_inner(outer, m)
                if inner is not None:
                    e.update(kind="tar", dir=stem, gzip=ext != ".tar",
                             dot=bool(first and (first.name == "." or first.name.startswith("./"))))
                    inner.close()
                else:
                    e.update(kind="file", path=f"_raw/{stem}{ext}")
            elif m.isfile():
                e.update(kind="file", path=stem)
            else:
                continue
            out.append(e)
    return out


def flatten(src, lay, out):
    """Äußeres und innere tars als einen Dateibaum in das tar ``out`` schreiben."""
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
            inner, im = _open_inner(outer, m)
            if inner is None:
                raise RuntimeError(f"{m.name} lässt sich nicht mehr öffnen.")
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


def rebuild_into(layout_entries, exported_tar, out, inner_path):
    """HA-Backup nach ``layout_entries`` in das tar ``out`` schreiben; Einträge kommen aus ``exported_tar``.

    ``inner_path`` ist eine Arbeitsdatei für die neu gepackten inneren tars.
    """
    members = _ExportedMembers(exported_tar)
    for entry in layout_entries:
        _rebuild_entry(entry, members, out, inner_path)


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


def _rebuild_entry(entry, members, out, inner_path):
    info = _outer_tarinfo(entry)
    if entry["kind"] == "dir":
        info.type = tarfile.DIRTYPE
        out.addfile(info)
    elif entry["kind"] == "file":
        _rebuild_plain_file(entry, info, members, out)
    else:
        _rebuild_inner_tar(entry, members, inner_path)
        info.size = os.path.getsize(inner_path)
        with open(inner_path, "rb") as f:
            out.addfile(info, f)
        os.unlink(inner_path)


def _rebuild_plain_file(entry, info, members, out):
    member = members.current
    if member is None or member.name.rstrip("/") != entry["path"]:
        raise LayoutMismatch(f"Archiv passt nicht zum Aufbau ({entry['path']}).")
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
