#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Quellcode-Paket zu einem fertigen Image (GPL/LGPL-Pflichten beim Weitergeben).

Wer ein Image mit GPL-Software weitergibt (z. B. über GHCR), muss den
vollständigen Quellcode dieser Software mitliefern oder gleichwertig zugänglich
machen. Dieses Skript sammelt ihn für genau die Pakete im Image:

- Paketliste aus dem Image (``apk list -I``): Paket, Version, Herkunft, Lizenz.
- Für jedes Herkunftspaket mit Copyleft-Lizenz (GPL, LGPL, AGPL, MPL, EPL):
  das Paketrezept aus aports (APKBUILD und Patches, Zweig ``vX.Y-stable``,
  Commit wird notiert) und die Quellarchive (über ``abuild fetch`` aus dem
  Alpine-Distfiles-Spiegel, sonst von der Originalquelle), mit Prüfsummen.
- Die Python-Pakete aus ``requirements.txt`` als Quell-Archiv von PyPI.

Bricht ab, wenn die Rezeptversion nicht zur installierten Version passt (das
Image ist dann älter als der aports-Zweig: Image neu bauen, dann bündeln).

Aufruf: tools/source-bundle.py IMAGE AUSGABEORDNER
Ergebnis: AUSGABEORDNER/borg-server-sources-<version>.tar (für das Release).
Braucht docker, git und Netz (github.com, dl-cdn/distfiles.alpinelinux.org, pypi.org).
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile

COPYLEFT = re.compile(r"\b(A?GPL|LGPL|MPL|EPL)-", re.IGNORECASE)
APORTS = "https://github.com/alpinelinux/aports.git"
LINE = re.compile(r"^(?P<pkg>\S+)-(?P<ver>[^-\s]+-r\d+) \S+ \{(?P<origin>[^}]*)\} \((?P<lic>.*)\) \[installed\]$")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def sh(cmd, **kw):
    return subprocess.run(cmd, check=True, text=True, capture_output=True, **kw).stdout


def image_packages(image):
    """(Alpine-Version, [Paket-Einträge]) aus dem Image."""
    out = sh(["docker", "run", "--rm", "--entrypoint", "sh", image, "-c",
              "cat /etc/alpine-release; apk list -I 2>/dev/null"])
    lines = out.splitlines()
    pkgs = []
    for line in lines[1:]:
        m = LINE.match(line.strip())
        if m:
            pkgs.append(m.groupdict())
    return lines[0].strip(), pkgs


def parse_args(argv):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("image")
    ap.add_argument("out")
    ap.add_argument("--allow-mismatch", action="store_true",
                    help="Rezeptversion darf abweichen (nur zum Ausprobieren, nicht für ein Release)")
    return ap.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    release, pkgs = image_packages(args.image)
    series = ".".join(release.split(".")[:2])          # 3.24
    branch = f"{series}-stable"                         # Zweig in aports
    origins = {}
    for p in pkgs:
        origins.setdefault(p["origin"], {"version": p["ver"], "licenses": set(), "packages": []})
        origins[p["origin"]]["licenses"].add(p["lic"])
        origins[p["origin"]]["packages"].append(p["pkg"])
    wanted = sorted(o for o, d in origins.items() if any(COPYLEFT.search(lic) for lic in d["licenses"]))

    work = os.path.abspath(args.out)
    shutil.rmtree(work, ignore_errors=True)
    src = os.path.join(work, "sources")
    os.makedirs(src)
    aports = os.path.join(work, "aports")
    sh(["git", "clone", "-q", "--depth", "1", "--filter=blob:none", "--sparse", "-b", branch, APORTS, aports])
    sh(["git", "-C", aports, "sparse-checkout", "set", *[f"{r}/{o}" for o in wanted for r in ("main", "community")]])
    commit = sh(["git", "-C", aports, "rev-parse", "HEAD"]).strip()

    # Rezepte kopieren, Version prüfen und Quellen holen: in einem Alpine-Container mit abuild
    script = r"""
set -e
apk add -q --no-cache abuild >/dev/null
for d in "$@"; do
    cd "/aports/$d"
    ver="$(. /usr/share/abuild/functions.sh; . ./APKBUILD; echo "$pkgver-r$pkgrel")"
    echo "VERSION $d $ver"
    SRCDEST="/out/sources/$(basename "$d")" DISTFILES_MIRROR="https://distfiles.alpinelinux.org/distfiles/v$SERIES" \
        abuild -F fetch >/dev/null 2>&1 || { echo "FETCHFAIL $d"; continue; }
    SRCDEST="/out/sources/$(basename "$d")" abuild -F verify >/dev/null 2>&1 || echo "VERIFYFAIL $d"
done
"""
    dirs = [f"{r}/{o}" for o in wanted for r in ("main", "community") if os.path.isdir(os.path.join(aports, r, o))]
    missing = [o for o in wanted if not any(d.endswith("/" + o) for d in dirs)]
    for o in wanted:
        os.makedirs(os.path.join(src, o), exist_ok=True)
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    env_args = ["-e", f"SERIES={series}"] + (["-e", f"https_proxy={proxy}", "-e", f"HTTPS_PROXY={proxy}"]
                                                            if proxy else [])
    ca = os.environ.get("EXTRA_CA")
    vol_ca = ["-v", f"{ca}:/etc/ssl/certs/ca-certificates.crt:ro"] if ca else []
    res = subprocess.run(["docker", "run", "--rm", "--network", "host", *env_args, *vol_ca,
                          "-v", f"{aports}:/aports", "-v", f"{work}:/out", "--entrypoint", "sh", args.image,
                          "-c", script, "sh", *dirs], text=True, capture_output=True)
    if res.returncode != 0:
        sys.exit(f"abuild: {res.stderr[-2000:]}")
    problems, versions = [], {}
    for line in res.stdout.splitlines():
        kind, d, *rest = line.split()
        o = d.split("/", 1)[1]
        if kind == "VERSION":
            versions[o] = rest[0]
            if rest[0] != origins[o]["version"]:
                problems.append(f"{o}: Rezept {rest[0]}, im Image {origins[o]['version']}")
        else:
            problems.append(f"{o}: {kind}")
    problems += [f"{o}: kein Rezept in aports {branch}" for o in missing]
    for d in dirs:
        shutil.copytree(os.path.join(aports, d), os.path.join(src, os.path.basename(d), "aports"), dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("src", "pkg"))

    # Python-Pakete (pip) als Quell-Archiv
    req = os.path.join(ROOT, "borg_server", "requirements.txt")
    sh([sys.executable, "-m", "pip", "download", "-q", "--no-deps", "--no-binary", ":all:", "-r", req,
        "-d", os.path.join(src, "pypi")])

    version = sh(["docker", "run", "--rm", "--entrypoint", "sh", args.image, "-c", "echo $APP_VERSION"]).strip()
    with open(os.path.join(work, "SOURCES.md"), "w", encoding="utf-8") as f:
        f.write(f"# Quellcode zum Image Borg Server {version}\n\n")
        f.write(f"Image: `{args.image}` (Alpine {release}). Paketrezepte: aports `{branch}`, Commit `{commit}` "
                f"({APORTS}).\n\nDie App selbst: https://github.com/Seoka/ha-borg-server, Tag `v{version}`.\n\n")
        f.write("| Herkunft | Version | Lizenz | Pakete im Image |\n| --- | --- | --- | --- |\n")
        for o in wanted:
            d = origins[o]
            f.write(f"| {o} | {d['version']} | {' / '.join(sorted(d['licenses']))} | {', '.join(sorted(d['packages']))} |\n")
    with open(os.path.join(work, "packages.json"), "w", encoding="utf-8") as f:
        json.dump(pkgs, f, indent=1)
    shutil.rmtree(aports)
    if problems and not args.allow_mismatch:
        sys.exit("Nicht vollständig:\n  " + "\n  ".join(problems))
    out = os.path.join(work, f"borg-server-sources-{version}.tar")
    with tarfile.open(out, "w") as t:
        for n in ("SOURCES.md", "packages.json", "sources"):
            t.add(os.path.join(work, n), arcname=f"borg-server-sources-{version}/{n}")
    print(out)
    for p in problems:
        print("WARNUNG", p, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
