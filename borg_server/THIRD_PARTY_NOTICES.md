# Hinweise zu Fremdcode

Borg Server (App und Integration) steht unter der **GNU General Public
License, Version 3 oder später** (`GPL-3.0-or-later`), siehe `LICENSE`.
Copyright (C) 2026 Martin Alexander Seuser (https://github.com/Seoka/ha-borg-server).

Die App bringt fremde Software mit, die unter ihren eigenen Lizenzen steht.
Diese Lizenzen gelten für die jeweilige Software unverändert weiter.

## Direkt genutzt

| Software | Wofür | Lizenz | Quelle |
| --- | --- | --- | --- |
| BorgBackup 1.4 | `borg serve`, Wartung; der Wächter (`serve.py`, `readview.py`, `manifest.py`, `merge.py`, `repoinfo.py`, `usage.py`, `borgro.py`) nutzt borg-Module direkt | BSD-3-Clause | https://github.com/borgbackup/borg |
| Eclipse Paho MQTT Python Client 2.2 | MQTT-Geräte in Home Assistant | EPL-2.0 oder EDL-1.0 (BSD-3-Clause); die App nutzt es unter EDL-1.0 | https://github.com/eclipse-paho/paho.mqtt.python |
| securetar 2026.10 | verschlüsselte HA-Backups (SecureTar v2/v3) entschlüsseln und wieder verschlüsseln | Apache-2.0 | https://github.com/pvizeli/securetar |
| pykeepass 4.2 | Tresor keys.kdbx im KeePass-Format (KDBX 4) lesen und schreiben | GPL-3.0 | https://github.com/libkeepass/pykeepass |
| argon2-cffi, construct, lxml, pycryptodomex (Alpine-Pakete); pyotp, importlib-metadata, zipp, lazy-importer (pip) | Abhängigkeiten von pykeepass | argon2-cffi MIT, construct MIT, lxml BSD-3-Clause, pycryptodomex BSD-2-Clause und Public Domain, pyotp MIT, importlib-metadata Apache-2.0, zipp MIT, lazy-importer Apache-2.0 | https://github.com/hynek/argon2-cffi, https://github.com/construct/construct, https://github.com/lxml/lxml, https://github.com/Legrandin/pycryptodome, https://github.com/pyauth/pyotp, https://github.com/python/importlib_metadata, https://github.com/jaraco/zipp, https://pypi.org/project/lazy-importer/ |
| cryptography, PyNaCl (libsodium) | Verschlüsselung für securetar (Alpine-Pakete) | Apache-2.0 oder BSD-3-Clause; PyNaCl Apache-2.0, libsodium ISC | https://github.com/pyca/cryptography, https://github.com/pyca/pynacl |
| fritzdecode (nur das beschriebene Verfahren und zwei Testwerte, kein Code) | Aufbau und Verschlüsselung der Fritzbox-Sicherungsdateien (`fritzexport.py`, `tests/unit/test_fritzexport.py`) | AGPL-3.0-or-later | https://gitlab.com/xiretza/fritzdecode |
| Python 3.14 | Laufzeit | PSF-2.0 | https://www.python.org |
| msgpack (über borg) | Datenformat von borg | Apache-2.0 | https://github.com/msgpack/msgpack-python |
| OpenSSH | SSH-Zugang der Clients | SSH-OpenSSH (BSD-artig) | https://www.openssh.com |
| Syncthing 2.1 | Eingang für Handys und Windows-Rechner (läuft als eigener Prozess, gesteuert über seine REST-API) | MPL-2.0 | https://github.com/syncthing/syncthing |
| 7-Zip (7zz) | Downloads als zip/7z | LGPL (Alpine: LGPL-2.0-only), Teile BSD-3-Clause, unRAR-Einschränkung | https://www.7-zip.org |

## Im Image enthaltene Systempakete

Das Image baut auf **Alpine Linux** auf. Es enthält unter anderem
GPL-lizenzierte Pakete wie BusyBox, Bash, coreutils, util-linux, e2fsprogs,
xfsprogs, btrfs-progs, smartmontools, hdparm und gptfdisk sowie
LGPL-lizenzierte Bibliotheken. Die vollständige Liste mit Version, Herkunft
und Lizenz jedes Pakets steht im Image unter
`/usr/share/doc/borg-server/PACKAGES.txt`.

Den Quellcode dieser Pakete gibt es bei Alpine: Paketrezepte (APKBUILD und
Patches) in https://github.com/alpinelinux/aports (Zweig der Alpine-Version
des Images, z. B. `3.24-stable`), Quellarchive unter
https://distfiles.alpinelinux.org/distfiles/. Werden fertige Images
veröffentlicht, liegt zu jedem Image ein Quellcode-Paket mit genau diesen
Quellen am Release (erzeugt mit `tools/source-bundle.py`).

## Nur für Tests (nicht im Image)

Eclipse Mosquitto (EPL-2.0/EDL-1.0), Home Assistant (Apache-2.0), pytest
(MIT), coverage.py (Apache-2.0), ShellCheck (GPL-3.0), ruff (MIT).

## Marken

„Home Assistant“, „BorgBackup“ und „Alpine Linux“ sind Namen ihrer
jeweiligen Projekte. Borg Server ist ein unabhängiges Projekt und mit
keinem davon verbunden.
