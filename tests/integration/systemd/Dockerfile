# systemd-fähiger Test-Container für tests/integration/installer.sh
ARG BASE=debian:12
FROM ${BASE}
ENV container=docker DEBIAN_FRONTEND=noninteractive
# Pakete, die der Installer ohnehin installiert, vorab laden (beschleunigt die Tests).
# sudo: Die alte update.sh (v1.0.1) ruft "sudo -u printcostcalc git pull" auf.
RUN apt-get update && apt-get install -y --no-install-recommends \
        systemd systemd-sysv dbus ca-certificates curl git sudo procps \
        python3 python3-pip python3-venv python3-dev build-essential libffi-dev libssl-dev \
    && rm -rf /var/lib/apt/lists/* \
    && systemctl mask getty@tty1.service console-getty.service systemd-logind.service 2>/dev/null || true
STOPSIGNAL SIGRTMIN+3
CMD ["/sbin/init"]
