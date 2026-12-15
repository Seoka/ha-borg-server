# Bewusst ohne HA-Base-Image: schlankes Alpine. Dienst in Python (Standardbibliothek, paho-mqtt,
# securetar für verschlüsselte HA-Backups, pykeepass für den Tresor keys.kdbx, borg selbst für den Serve-Wächter),
# Platten-Schritte in scripts/disk.sh,
# Syncthing für den Eingang von Handys und Windows-Rechnern.
FROM alpine:3.25.0

# apk upgrade: Basispakete auf den Stand des Zweigs (Sicherheitsupdates; passt dann zu tools/source-bundle.py)
RUN apk upgrade --no-cache \
    && apk add --no-cache \
        7zip \
        bash \
        'borgbackup~1.4' \
        coreutils \
        curl \
        btrfs-progs \
        e2fsprogs \
        findutils \
        hdparm \
        jq \
        openssh-keygen \
        openssh-server \
        procps \
        py3-argon2-cffi \
        py3-construct \
        py3-cryptography \
        py3-lxml \
        py3-pip \
        py3-pycryptodomex \
        py3-pynacl \
        python3 \
        sgdisk \
        smartmontools \
        su-exec \
        syncthing \
        tzdata \
        util-linux \
        xfsprogs \
    && adduser -D -u 2000 -h /home/borg -s /bin/sh borg \
    # Konto entsperren (sonst lehnt sshd ohne PAM den Login ab), aber ohne Passwort
    && sed -i -E 's/^borg:!*:/borg:*:/' /etc/shadow \
    && mkdir -p /etc/ssh/authorized_keys /etc/borgsrv /backup-disk \
    && rm -f /etc/ssh/ssh_host_* \
    # serve.py, readview.py, manifest.py, merge.py und usage.py nutzen borg-Interna: nur die geprüfte Reihe 1.4 zulassen
    && python3 -c "import borg, sys; sys.exit(0 if borg.__version__.startswith('1.4.') else 'borg ' + borg.__version__ + ' ist nicht getestet')"

COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --break-system-packages --root-user-action=ignore -r /tmp/requirements.txt \
    && apk del --no-cache py3-pip \
    && rm /tmp/requirements.txt

ARG BUILD_VERSION=dev
ENV APP_VERSION=${BUILD_VERSION} PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

COPY sshd_config /etc/ssh/sshd_config
COPY scripts/ /opt/borg-server/scripts/
COPY app/ /opt/borg-server/app/
RUN chmod 0755 /opt/borg-server/scripts/*.sh \
    # Erzwungenes SSH-Kommando je Client: borg serve mit Wächter (borgsrv/serve.py)
    && printf '#!/bin/sh\ncd /\nexec env PYTHONPATH=/opt/borg-server/app python3 -B -m borgsrv.serve "$@"\n' \
        > /usr/local/bin/borgsrv-serve \
    && chmod 0755 /usr/local/bin/borgsrv-serve

# Lizenz der App, Hinweise zum Fremdcode und die Paketliste dieses Images (Version, Herkunft, Lizenz)
COPY LICENSE THIRD_PARTY_NOTICES.md /usr/share/doc/borg-server/
RUN { apk list -I 2>/dev/null; python3 -c 'import importlib.metadata as m; [print(n + "-" + m.version(n), "(pip)", "(" + (m.metadata(n).get("License-Expression") or m.metadata(n).get("License")) + ")") for n in ("paho-mqtt", "securetar", "pykeepass", "pyotp", "importlib-metadata", "zipp", "lazy-importer")]'; } \
        | sort > /usr/share/doc/borg-server/PACKAGES.txt

WORKDIR /opt/borg-server/app
CMD ["python3", "-m", "borgsrv.main"]
