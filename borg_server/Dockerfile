# Bewusst ohne HA-Base-Image: schlankes Alpine, Optionen werden mit jq gelesen.
FROM alpine:3.24

RUN apk add --no-cache \
        bash \
        borgbackup \
        coreutils \
        curl \
        btrfs-progs \
        e2fsprogs \
        findutils \
        hdparm \
        jq \
        openssh-keygen \
        openssh-server \
        sgdisk \
        su-exec \
        tzdata \
        util-linux \
        xfsprogs \
    && adduser -D -u 2000 -h /home/borg -s /bin/sh borg \
    # Konto entsperren (sonst lehnt sshd ohne PAM den Login ab), aber ohne Passwort
    && sed -i -E 's/^borg:!*:/borg:*:/' /etc/shadow \
    && mkdir -p /etc/ssh/authorized_keys /backup-disk \
    && rm -f /etc/ssh/ssh_host_*

COPY sshd_config /etc/ssh/sshd_config
COPY scripts/ /opt/borg-server/
RUN chmod 0755 /opt/borg-server/*.sh

CMD ["/opt/borg-server/run.sh"]
