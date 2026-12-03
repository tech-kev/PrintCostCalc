#!/usr/bin/env bash
# PrintCostCalc — Update für Installer-Installationen
#
# Ablauf: Datenbank sichern → git pull → Abhängigkeiten → Services neu starten → Status prüfen.
# Datenbank-Migrationen laufen beim Start der App selbst (mit eigenem Backup), nicht hier.
#
# Umgebungsvariablen:
#   PCC_INSTALL_DIR   Installationsverzeichnis (Standard: /opt/printcostcalc)
set -Eeuo pipefail

# ── Gegen Überschreiben während der Laufzeit schützen ─────────────────────────
# git pull ersetzt diese Datei. Bash liest Skripte stückweise – deshalb läuft das
# Update aus einer Kopie in /tmp weiter.
if [[ -z "${PCC_UPDATE_REEXEC:-}" && -f "${BASH_SOURCE[0]:-}" ]]; then
    _self_copy="$(mktemp /tmp/printcostcalc-update.XXXXXX.sh)"
    cp "${BASH_SOURCE[0]}" "$_self_copy"
    chmod 700 "$_self_copy"
    PCC_UPDATE_REEXEC=1 PCC_UPDATE_SELF="$_self_copy" exec bash "$_self_copy" "$@"
fi
if [[ -n "${PCC_UPDATE_SELF:-}" ]]; then
    trap 'rm -f "$PCC_UPDATE_SELF"' EXIT
fi

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
BOLD='\033[1m'
DIM='\033[2m'
NC='\033[0m'

INSTALL_DIR="${PCC_INSTALL_DIR:-/opt/printcostcalc}"
APP_USER="printcostcalc"
CURRENT_STEP="Vorbereitung"

ok()   { echo -e "  ${GREEN}✔${NC}  $1"; }
warn() { echo -e "  ${YELLOW}⚠${NC}  $1"; }
die()  { echo -e "  ${RED}✖${NC}  $1"; exit 1; }

on_error() {
    local code=$?
    echo ""
    echo -e "  ${RED}✖${NC}  Update fehlgeschlagen im Schritt: ${BOLD}${CURRENT_STEP}${NC} (Exit-Code ${code})"
    if [[ -n "${BACKUP_FILE:-}" ]]; then
        echo -e "     Datenbank-Sicherung von vor dem Update: ${BOLD}${BACKUP_FILE}${NC}"
    fi
    echo -e "     Logs: ${BOLD}journalctl -u printcostcalc -n 100${NC}"
    exit "$code"
}
trap on_error ERR

as_app_user() {
    if command -v runuser &>/dev/null; then
        runuser -u "$APP_USER" -- "$@"
    elif command -v sudo &>/dev/null; then
        sudo -u "$APP_USER" "$@"
    else
        "$@"
    fi
}

if [[ $EUID -ne 0 ]]; then
    die "Dieses Script muss als root ausgeführt werden: ${BOLD}sudo bash update.sh${NC}"
fi
[[ -d "$INSTALL_DIR/.git" ]] || die "Keine Installation gefunden in ${INSTALL_DIR} (PCC_INSTALL_DIR setzen?)"
id -u "$APP_USER" &>/dev/null || die "Systembenutzer ${APP_USER} fehlt"

# ── Update aus der Weboberfläche ──────────────────────────────────────────────
# Die App läuft ohne root-Rechte. Für den Update-Knopf legt sie nur die Datei
# instance/update.request an; eine systemd-Path-Unit startet dann dieses Script als root.
# Ausgabe → instance/update.log, Ergebnis → instance/update.status (running|ok|failed Zeitpunkt).
install_update_units() {
    local svc=/etc/systemd/system/printcostcalc-update.service
    local path=/etc/systemd/system/printcostcalc-update.path
    local inst="$INSTALL_DIR/instance"
    local new_svc new_path
    new_svc="$(cat <<UNITEOF
[Unit]
Description=PrintCostCalc Update (aus der Weboberfläche angestoßen)

[Service]
Type=oneshot
TimeoutStartSec=30min
Environment=PCC_INSTALL_DIR=${INSTALL_DIR}
ExecStartPre=/bin/rm -f ${inst}/update.request
ExecStart=/bin/bash -c 'echo "running \$\$(date -Iseconds)" > ${inst}/update.status; if /bin/bash ${INSTALL_DIR}/update.sh > ${inst}/update.log 2>&1; then echo "ok \$\$(date -Iseconds)" > ${inst}/update.status; else echo "failed \$\$(date -Iseconds)" > ${inst}/update.status; fi; chown ${APP_USER}: ${inst}/update.status ${inst}/update.log'
UNITEOF
)"
    new_path="$(cat <<UNITEOF
[Unit]
Description=PrintCostCalc Update-Auftrag aus der Weboberfläche

[Path]
PathExists=${inst}/update.request
Unit=printcostcalc-update.service

[Install]
WantedBy=multi-user.target
UNITEOF
)"
    local changed=false
    if [[ "$(cat "$svc" 2>/dev/null)" != "$new_svc" ]]; then echo "$new_svc" > "$svc"; changed=true; fi
    if [[ "$(cat "$path" 2>/dev/null)" != "$new_path" ]]; then echo "$new_path" > "$path"; changed=true; fi
    if $changed; then systemctl daemon-reload; fi
    systemctl enable --now --quiet printcostcalc-update.path
}

if [[ "${1:-}" == "--install-units" ]]; then
    install_update_units
    ok "Update-Knopf in der Weboberfläche eingerichtet"
    exit 0
fi

echo ""
echo -e "  ${CYAN}PrintCostCalc — Update${NC}"
echo ""

cd "$INSTALL_DIR"

# ── 1. Datenbank sichern ──────────────────────────────────────────────────────
CURRENT_STEP="Datenbank sichern"
echo -e "  ${DIM}[1/4]${NC} Sichere Datenbank..."
DB_FILE="$INSTALL_DIR/instance/printcostcalc.db"
BACKUP_DIR="$INSTALL_DIR/instance/backups"
BACKUP_FILE=""
if [[ -f "$DB_FILE" ]]; then
    mkdir -p "$BACKUP_DIR"
    BACKUP_FILE="$BACKUP_DIR/printcostcalc_$(date +%Y%m%d_%H%M%S)_vor-update.db"
    PY="$INSTALL_DIR/venv/bin/python"
    [[ -x "$PY" ]] || PY="$(command -v python3)"
    # sqlite3-Backup-API: konsistente Kopie auch bei laufendem Dienst
    "$PY" - "$DB_FILE" "$BACKUP_FILE" <<'PYEOF'
import sqlite3, sys
src = sqlite3.connect(sys.argv[1], timeout=60)
dst = sqlite3.connect(sys.argv[2])
with dst:
    src.backup(dst)
dst.close()
src.close()
PYEOF
    # nur die letzten 10 Sicherungen behalten
    ls -1t "$BACKUP_DIR"/printcostcalc_*.db 2>/dev/null | tail -n +11 | xargs -r rm -f
    chown -R "$APP_USER:$APP_USER" "$BACKUP_DIR"
    ok "Datenbank gesichert: ${BACKUP_FILE}"
else
    warn "Keine Datenbank gefunden (${DB_FILE}) – nichts zu sichern"
fi

# ── 2. Neueste Version laden ──────────────────────────────────────────────────
CURRENT_STEP="git pull"
echo -e "  ${DIM}[2/4]${NC} Lade neueste Version..."
OLD_REV="$(git -c safe.directory="$INSTALL_DIR" rev-parse --short HEAD)"
if ! git -c safe.directory="$INSTALL_DIR" symbolic-ref -q HEAD >/dev/null; then
    die "Die Installation steht nicht auf einem Branch (z. B. Tag). Bitte manuell aktualisieren: git checkout main"
fi
if ! as_app_user git pull --ff-only --quiet; then
    git -c safe.directory="$INSTALL_DIR" pull --ff-only --quiet
    chown -R "$APP_USER:$APP_USER" "$INSTALL_DIR"
fi
NEW_REV="$(git -c safe.directory="$INSTALL_DIR" rev-parse --short HEAD)"
if [[ "$OLD_REV" == "$NEW_REV" ]]; then
    ok "Bereits aktuell (${NEW_REV})"
else
    ok "Repository aktualisiert (${OLD_REV} → ${NEW_REV})"
fi

# ── 3. Abhängigkeiten ─────────────────────────────────────────────────────────
CURRENT_STEP="Abhängigkeiten installieren"
echo -e "  ${DIM}[3/4]${NC} Aktualisiere Abhängigkeiten..."
"$INSTALL_DIR/venv/bin/pip" install -q -r "$INSTALL_DIR/requirements.txt"
mkdir -p "$INSTALL_DIR/instance/backups"
chown -R "$APP_USER:$APP_USER" "$INSTALL_DIR/instance"
ok "Abhängigkeiten aktualisiert"

CURRENT_STEP="Update-Knopf einrichten"
install_update_units || warn "Update-Knopf in der Weboberfläche konnte nicht eingerichtet werden"

# ── 4. Neustart und Prüfung ───────────────────────────────────────────────────
CURRENT_STEP="Services neu starten"
echo -e "  ${DIM}[4/4]${NC} Starte Services neu..."
SERVICES=(printcostcalc)
if systemctl is-enabled --quiet printsync 2>/dev/null; then
    SERVICES+=(printsync)
fi
systemctl restart "${SERVICES[@]}"

# Beim ersten Start nach einem Update laufen ggf. Migrationen – kurz warten.
FAILED=()
for svc in "${SERVICES[@]}"; do
    active=false
    for _ in $(seq 1 30); do
        if systemctl is-active --quiet "$svc"; then active=true; break; fi
        sleep 1
    done
    # Kurz nachprüfen, ob der Dienst nicht direkt wieder abstürzt (z. B. Migrationsfehler)
    sleep 3
    if $active && systemctl is-active --quiet "$svc"; then
        ok "Service ${BOLD}${svc}${NC} ist aktiv"
    else
        FAILED+=("$svc")
        echo -e "  ${RED}✖${NC}  Service ${BOLD}${svc}${NC} ist NICHT aktiv – Logs: journalctl -u ${svc} -n 100"
    fi
done

trap - ERR
echo ""
if [[ ${#FAILED[@]} -gt 0 ]]; then
    echo -e "  ${RED}✖${NC}  Update eingespielt, aber nicht alle Services laufen: ${FAILED[*]}"
    [[ -n "$BACKUP_FILE" ]] && echo -e "     Datenbank-Sicherung: ${BOLD}${BACKUP_FILE}${NC}"
    echo ""
    exit 1
fi
echo -e "  ${GREEN}✔${NC}  Update abgeschlossen!"
echo ""
