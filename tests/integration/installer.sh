#!/usr/bin/env bash
# Installer-/Update-Integrationstest in systemd-fähigen Containern (Debian 12, Ubuntu 24.04).
#
#   tests/integration/installer.sh                    # alle Distributionen, alle Szenarien
#   tests/integration/installer.sh debian12 new       # einzelne Distribution / Szenario
#   Szenarien: new | upgrade-old | upgrade-new | all
#
# Voraussetzungen: docker mit --privileged (systemd als PID 1), git, python3 auf dem Host.
# Getestet wird der COMMITTETE Stand (HEAD) des aktuellen Branches – oder PCC_TEST_REF=<commit>.
#
# Als "origin" dient ein lokales Bare-Repo im Container (/srv/origin.git). Damit auch der
# alte Installer (v1.0.1, GitHub-URL fest eingebaut) daraus klont, leitet eine systemweite
# git-Regel (url.insteadOf) die GitHub-URL auf das Bare-Repo um.
#
#   new          neues install.sh nicht-interaktiv vom Branch → Services, App, genau ein Worker
#   upgrade-old  Installation mit v1.0.1 bzw. main (altes install.sh, interaktiv über ein pty),
#                Testdaten, main im Bare-Repo auf den Branch vorspulen, die bei der Installation
#                vorhandene (ALTE) update.sh ausführen → Daten, Migration, Backup, Services, ein Worker
#   upgrade-new  wie upgrade-old, aber mit der neuen update.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
DISTROS=(debian12 ubuntu2404)
SCENARIOS=(new upgrade-old upgrade-new)
BASES=(v1.0.1 main)
[[ -n "${1:-}" && "$1" != all ]] && DISTROS=("$1")
[[ -n "${2:-}" && "$2" != all ]] && SCENARIOS=("$2")
PREFIX="pcc-inst-$$"
WORK="$(mktemp -d)"
FAILS=0
RESULTS=()
FEATURE_SHA="$(git -C "$ROOT" rev-parse "${PCC_TEST_REF:-HEAD}^{commit}")"
MAIN_SHA="$(git -C "$ROOT" rev-parse origin/main)"
V101_SHA="$(git -C "$ROOT" rev-parse 'v1.0.1^{commit}')"
# Neue Seiten nur prüfen, wenn der getestete Stand sie schon enthält
EXTRA_PAGES=""
if git -C "$ROOT" cat-file -e "${FEATURE_SHA}:templates/plan_overview.html" 2>/dev/null; then
    EXTRA_PAGES="/plan"
fi
if git -C "$ROOT" cat-file -e "${FEATURE_SHA}:templates/plan_planner.html" 2>/dev/null; then
    EXTRA_PAGES="$EXTRA_PAGES /plan/planner"
fi

cleanup() {
    docker ps -aq --filter "name=${PREFIX}" | xargs -r docker rm -f >/dev/null 2>&1 || true
    rm -rf "$WORK"
}
trap cleanup EXIT

log()   { echo -e "\033[0;36m==>\033[0m $*"; }
pass()  { echo -e "  \033[0;32m✔\033[0m $*"; }
failm() { echo -e "  \033[0;31m✖\033[0m $*"; FAILS=$((FAILS + 1)); }
check() { local msg="$1"; shift; if "$@"; then pass "$msg"; else failm "$msg"; fi; }

if [[ -z "${PCC_TEST_REF:-}" ]] && ! git -C "$ROOT" diff --quiet HEAD -- . ':!tests/integration'; then
    echo "Hinweis: Es gibt nicht committete Änderungen – getestet wird HEAD (${FEATURE_SHA:0:8})."
fi

log "Baue systemd-Images"
for d in "${DISTROS[@]}"; do
    case "$d" in
        debian12) base=debian:12 ;;
        ubuntu2404) base=ubuntu:24.04 ;;
        *) echo "Unbekannte Distribution $d"; exit 2 ;;
    esac
    # Vorhandenes Image wiederverwenden (PCC_REBUILD_IMAGES=1 erzwingt den Neubau)
    if [[ -n "${PCC_REBUILD_IMAGES:-}" ]] || ! docker image inspect "pcc-systemd:$d" >/dev/null 2>&1; then
        docker build -q --build-arg BASE="$base" -t "pcc-systemd:$d" "$ROOT/tests/integration/systemd" >/dev/null
    fi
done

log "Bare-Repo vorbereiten"
git clone -q --bare "$ROOT" "$WORK/origin.git"
git -C "$WORK/origin.git" update-ref refs/heads/pcc-test-feature "$FEATURE_SHA"
git -C "$WORK/origin.git" fetch -q "$ROOT" 'refs/tags/*:refs/tags/*'
git -C "$WORK/origin.git" update-ref refs/heads/upstream-main "$MAIN_SHA"
# Standard-Branch des "origin" ist main (wie auf GitHub) – nicht der lokal ausgecheckte Branch
git -C "$WORK/origin.git" symbolic-ref HEAD refs/heads/main
git -C "$ROOT" show v1.0.1:install.sh > "$WORK/install-v1.0.1.sh"
git -C "$ROOT" show "${MAIN_SHA}:install.sh" > "$WORK/install-main.sh"
git -C "$ROOT" show "${FEATURE_SHA}:install.sh" > "$WORK/install-new.sh"
git -C "$ROOT" show "${FEATURE_SHA}:update.sh" > "$WORK/update-new.sh"

C=""   # aktueller Container
cx() { docker exec "$C" "$@"; }
cxi() { docker exec -i "$C" "$@"; }

start_box() {   # start_box <distro> <name>
    C="$2"
    docker run -d --name "$C" --privileged --cgroupns=host -v /sys/fs/cgroup:/sys/fs/cgroup:rw \
        --tmpfs /run --tmpfs /run/lock "pcc-systemd:$1" >/dev/null
    for _ in $(seq 1 60); do
        state="$(cx systemctl is-system-running 2>/dev/null || true)"
        [[ "$state" == running || "$state" == degraded ]] && break
        sleep 1
    done
    docker cp "$WORK/origin.git" "$C:/srv/origin.git"
    cx bash -c 'chmod -R a+rX /srv/origin.git &&
        git config --system url./srv/origin.git.insteadOf https://github.com/tech-kev/PrintCostCalc.git &&
        git config --system --add safe.directory /srv/origin.git &&
        git config --system --add safe.directory /srv/origin.git/.'
}

set_origin_main() {   # set_origin_main <sha>
    cx git -C /srv/origin.git update-ref refs/heads/main "$1"
}

wait_services() {
    for _ in $(seq 1 60); do
        if cx systemctl is-active --quiet printcostcalc && cx systemctl is-active --quiet printsync \
           && cx curl -s -o /dev/null http://127.0.0.1:5002/login; then
            return 0
        fi
        sleep 1
    done
    cx journalctl -u printcostcalc -u printsync -n 60 --no-pager || true
    return 1
}

services_active() { cx systemctl is-active --quiet printcostcalc && cx systemctl is-active --quiet printsync; }

csrf_token() {   # CSRF-Token der Sitzung (leer bei alten Versionen ohne CSRF-Schutz)
    cx curl -s -L -b /root/jar -c /root/jar http://127.0.0.1:5002/login \
        | sed -n 's/.*name="csrf-token" content="\([^"]*\)".*/\1/p' | head -1
}

curl_code() {   # curl_code <path> [args]  (Cookie-Jar im Container)
    local p="$1" token; shift
    token="$(csrf_token)"
    cx curl -s -o /dev/null -w '%{http_code}' -b /root/jar -c /root/jar -H "X-CSRFToken: ${token}" "$@" "http://127.0.0.1:5002$p"
}

app_reachable() { [[ "$(curl_code /login)" == 200 || "$(curl_code /login)" == 302 ]]; }

do_login() {
    cx rm -f /root/jar
    [[ "$(curl_code /login -X POST -d username=admin -d password=test1234-sicher)" == 302 ]]
}

update_via_ui() {   # Update-Knopf: POST /api/update → systemd-Path-Unit → update.sh als root → Status ok
    cx systemctl is-enabled --quiet printcostcalc-update.path || { echo "Path-Unit nicht aktiv"; return 1; }
    do_login || return 1
    [[ "$(curl_code /api/update -X POST)" == 200 ]] || { echo "POST /api/update != 200"; return 1; }
    local st=""
    for _ in $(seq 1 180); do
        st="$(cx sh -c 'cut -d" " -f1 /opt/printcostcalc/instance/update.status 2>/dev/null' || true)"
        [[ "$st" == ok ]] && break
        [[ "$st" == failed ]] && break
        sleep 1
    done
    if [[ "$st" != ok ]]; then
        echo "Status: ${st:-keiner}"; cx tail -30 /opt/printcostcalc/instance/update.log || true
        cx journalctl -u printcostcalc-update -n 30 --no-pager || true
        return 1
    fi
    cx grep -q "Update abgeschlossen" /opt/printcostcalc/instance/update.log || return 1
    [[ "$(cx stat -c %U /opt/printcostcalc/instance/update.log)" == printcostcalc ]] || return 1
    ! cx test -e /opt/printcostcalc/instance/update.request || return 1
    wait_services
}

pages_ok() {
    local ok=0
    for p in /calculation/new /calculations /printers /printer-files /settings /admin/users "$@"; do
        c="$(curl_code "$p")"
        [[ "$c" == 200 ]] || { echo "     $p → $c"; ok=1; }
    done
    return $ok
}

venv_py() {   # als printcostcalc im Installationsverzeichnis
    cx runuser -u printcostcalc -- bash -c "cd /opt/printcostcalc && venv/bin/python $*"
}

one_worker() {
    local n
    n="$(cx bash -c 'cd /opt/printcostcalc && runuser -u printcostcalc -- venv/bin/python -m utils.worker status' \
        | python3 -c 'import json,sys; print(len(json.load(sys.stdin)["lock_holders"]))')"
    [[ "$n" == 1 ]] || { echo "     Sperr-Halter: $n"; return 1; }
}

create_test_data() {
    [[ "$(curl_code /setup -X POST -d username=admin -d password=test1234-sicher)" == 302 ]] || return 1
    [[ "$(curl_code /printers/new -X POST -d name='Testdrucker P1S' -d is_default=on -d purchase_price=799 \
        -d investment_return_years=2 -d daily_usage_hours=6 -d repair_cost_percent=5 -d power_consumption=120 \
        -d energy_cost_per_kwh=0.32)" == 302 ]] || return 1
    [[ "$(curl_code /settings -X POST -d spoolman_url=http://spoolman.invalid:7912 -d default_markup=25 \
        -d default_vat=19 -d currency=€ -d default_prep_cost_per_hour=15 -d default_postprocessing_cost_per_hour=15 \
        -d ftp_host=192.0.2.10 -d ftp_access_code=DUMMYCODE)" == 302 ]] || return 1
    local fil='[{"name":"PLA Orange","spool_price":22,"spool_weight":1000,"grams_used":80,"filament_type":"PLA","location":"11"},{"name":"PLA Weiss","spool_price":20,"spool_weight":1000,"grams_used":30,"filament_type":"PLA","location":"1"}]'
    [[ "$(curl_code /calculation/new -X POST --data-urlencode job_name='Fuchs Multicolor' -d printing_time_hours=5 \
        -d printing_time_minutes=12 -d filament_weight_grams=110 -d filament_type=PLA -d markup_percent=20 \
        -d vat_percent=19 --data-urlencode "filaments_json=${fil}")" == 302 ]] || return 1
    cxi runuser -u printcostcalc -- /opt/printcostcalc/venv/bin/python - <<'PY'
import sqlite3
c = sqlite3.connect('/opt/printcostcalc/instance/printcostcalc.db', timeout=60)
c.execute("INSERT INTO printer_file (filename, first_seen_at, processed, file_size, printing_time_hours, printing_time_minutes, filament_weight_grams, filament_type, preview_images) VALUES ('/11+1_fuchs.gcode.3mf', '2026-01-01 10:00:00', 0, 123456, 5, 12, 110.0, 'PLA', '[]')")
c.commit()
PY
}

dump_db() {
    cxi runuser -u printcostcalc -- /opt/printcostcalc/venv/bin/python - <<'PY'
import json, sqlite3
c = sqlite3.connect('/opt/printcostcalc/instance/printcostcalc.db', timeout=60)
out = {}
for t in ['user', 'settings', 'printer_profile', 'calculation', 'printer_file']:
    cols = [r[1] for r in c.execute(f'PRAGMA table_info("{t}")')]
    out[t] = [dict(zip(cols, r)) for r in c.execute(f'SELECT * FROM "{t}" ORDER BY id')]
print(json.dumps(out, sort_keys=True, default=str))
PY
}

same_data() {
    python3 - "$1" "$2" <<'PY'
import json, sys
before = json.load(open(sys.argv[1])); after = json.load(open(sys.argv[2]))
ok = True
for t, rows in before.items():
    if len(rows) != len(after[t]):
        print(f'     {t}: {len(rows)} → {len(after[t])}'); ok = False; continue
    for o, n in zip(rows, after[t]):
        for k, v in o.items():
            if n.get(k) != v:
                print(f'     {t}.{k}: {v!r} → {n.get(k)!r}'); ok = False
sys.exit(0 if ok else 1)
PY
}

schema_latest() {
    local latest cur
    latest="$(venv_py -c "'from utils.migrations import latest_version; print(latest_version())'" 2>/dev/null | tail -1)"
    cur="$(cxi runuser -u printcostcalc -- /opt/printcostcalc/venv/bin/python -c "import sqlite3; print(sqlite3.connect('/opt/printcostcalc/instance/printcostcalc.db', timeout=60).execute('select max(version) from schema_version').fetchone()[0])")"
    [[ -n "$latest" && "$cur" == "$latest" ]] || { echo "     schema_version=$cur erwartet=$latest"; return 1; }
}

backup_exists() { cx bash -c "ls /opt/printcostcalc/instance/backups/printcostcalc_*_${1}.db >/dev/null 2>&1"; }

record() {   # record <label> <fails_before>
    RESULTS+=("$1: $([[ $FAILS == "$2" ]] && echo OK || echo FEHLER)")
}

# ── Szenarien ────────────────────────────────────────────────────────────────
scenario_new() {   # scenario_new <distro>
    local d="$1" f0=$FAILS
    log "[$d] Neuinstallation (neues install.sh, nicht-interaktiv)"
    start_box "$d" "${PREFIX}-${d}-new"
    set_origin_main "$FEATURE_SHA"
    docker cp "$WORK/install-new.sh" "$C:/root/install.sh"
    if cx env PCC_NONINTERACTIVE=1 PCC_REPO_URL=/srv/origin.git PCC_BRANCH=main PCC_PORT=5002 \
            PCC_INSTALL_DIR=/opt/printcostcalc bash /root/install.sh > "$WORK/$d-new-install.log" 2>&1; then
        pass "install.sh beendet (Exit 0)"
    else
        failm "install.sh fehlgeschlagen"; tail -30 "$WORK/$d-new-install.log"
    fi
    check "Installierter Stand = Branch" bash -c "[[ \$(docker exec $C git -C /opt/printcostcalc -c safe.directory=/opt/printcostcalc rev-parse HEAD) == $FEATURE_SHA ]]"
    check "Services aktiv + App erreichbar" wait_services
    check "Setup" bash -c "$(declare -f cx csrf_token curl_code); C=$C; [[ \$(curl_code /setup -X POST -d username=admin -d password=test1234-sicher) == 302 ]]"
    check "Login + Seiten 200" bash -c "$(declare -f cx csrf_token curl_code do_login pages_ok); C=$C; do_login && pages_ok $EXTRA_PAGES"
    sleep 2
    check "Genau ein Worker hält die Sperre" one_worker
    check "Datenbank-Schema aktuell" schema_latest
    check "Kein Backup bei Neuinstallation" bash -c "! docker exec $C sh -c 'ls /opt/printcostcalc/instance/backups/*.db' >/dev/null 2>&1"
    if git -C "$ROOT" cat-file -e "${FEATURE_SHA}:utils/updater.py" 2>/dev/null; then
        check "Update-Knopf: Auftrag → update.sh als root → ok, Services wieder aktiv" update_via_ui
    fi
    record "$d neu" "$f0"
    docker rm -f "$C" >/dev/null
}

scenario_upgrade() {   # scenario_upgrade <distro> <base: v1.0.1|main> <old|new>
    local d="$1" base="$2" which="$3" f0=$FAILS base_sha installer
    case "$base" in v1.0.1) base_sha="$V101_SHA"; installer="$WORK/install-v1.0.1.sh" ;;
                    main)   base_sha="$MAIN_SHA"; installer="$WORK/install-main.sh" ;; esac
    log "[$d] Upgrade ${base} → Branch mit ${which^^} update.sh"
    start_box "$d" "${PREFIX}-${d}-${base//./}-${which}"
    set_origin_main "$base_sha"
    docker cp "$installer" "$C:/root/install-old.sh"
    # Der alte Installer ist interaktiv und liest von /dev/tty → über ein pty (script) bedienen.
    if cx bash -c "printf '\n\nJ\n' | TERM=xterm script -qec 'bash /root/install-old.sh' /dev/null" \
            > "$WORK/$d-$base-$which-install.log" 2>&1; then
        pass "Alter Installer (${base}) beendet"
    else
        failm "Alter Installer (${base}) fehlgeschlagen"; tail -30 "$WORK/$d-$base-$which-install.log"
    fi
    check "Alte Version installiert (${base_sha:0:8})" bash -c "[[ \$(docker exec $C git -C /opt/printcostcalc -c safe.directory=/opt/printcostcalc rev-parse HEAD) == $base_sha ]]"
    check "Alte Services aktiv" wait_services
    check "Testdaten angelegt" create_test_data
    dump_db > "$WORK/$d-$base-$which-before.json"

    # main im Bare-Repo auf den Feature-Branch vorspulen (fast-forward)
    check "main lässt sich vorspulen (fast-forward)" cx git -C /srv/origin.git merge-base --is-ancestor "$base_sha" "$FEATURE_SHA"
    set_origin_main "$FEATURE_SHA"

    local upd
    if [[ "$which" == old ]]; then
        upd="/opt/printcostcalc/update.sh"   # die bei der Installation vorhandene (alte) update.sh
        cx cp /opt/printcostcalc/update.sh /root/update-used.sh
    else
        docker cp "$WORK/update-new.sh" "$C:/root/update-used.sh"
        upd="/root/update-used.sh"
    fi
    if cx bash "$upd" > "$WORK/$d-$base-$which-update.log" 2>&1; then
        pass "update.sh beendet (Exit 0)"
    else
        failm "update.sh fehlgeschlagen"; tail -30 "$WORK/$d-$base-$which-update.log"
    fi
    check "Neuer Stand installiert" bash -c "[[ \$(docker exec $C git -C /opt/printcostcalc -c safe.directory=/opt/printcostcalc rev-parse HEAD) == $FEATURE_SHA ]]"
    check "Services aktiv + App erreichbar" wait_services
    sleep 3
    check "Services weiterhin aktiv" services_active
    dump_db > "$WORK/$d-$base-$which-after.json"
    check "Daten erhalten" same_data "$WORK/$d-$base-$which-before.json" "$WORK/$d-$base-$which-after.json"
    check "Migration: schema_version aktuell" schema_latest
    if git -C "$ROOT" diff --quiet "$base_sha" "$FEATURE_SHA" -- utils/migrations.py; then
        pass "Keine neue Migration seit ${base} – kein Migrations-Backup nötig"
    else
        check "Migrations-Backup vorhanden" backup_exists "v[0-9]*"
    fi
    if [[ "$which" == new ]]; then
        check "update.sh-Backup (vor-update) vorhanden" backup_exists vor-update
        check "update.sh meldet aktive Services" grep -q "Service .*printsync.* ist aktiv" "$WORK/$d-$base-$which-update.log"
    fi
    check "Login + Seiten 200" bash -c "$(declare -f cx csrf_token curl_code do_login pages_ok); C=$C; do_login && pages_ok $EXTRA_PAGES"
    check "Genau ein Worker hält die Sperre" one_worker
    check "Unit-Dateien unverändert (kein Unit-Update nötig)" bash -c "docker exec $C grep -q 'ftp_worker.py' /etc/systemd/system/printsync.service"
    if [[ "$which" == new ]] && git -C "$ROOT" cat-file -e "${FEATURE_SHA}:utils/updater.py" 2>/dev/null; then
        check "Update-Knopf nach update.sh eingerichtet und funktioniert" update_via_ui
    fi
    record "$d Upgrade ${base} + ${which} update.sh" "$f0"
    docker rm -f "$C" >/dev/null
}

for d in "${DISTROS[@]}"; do
    for s in "${SCENARIOS[@]}"; do
        case "$s" in
            new) scenario_new "$d" ;;
            upgrade-old) for b in "${BASES[@]}"; do scenario_upgrade "$d" "$b" old; done ;;
            upgrade-new) for b in "${BASES[@]}"; do scenario_upgrade "$d" "$b" new; done ;;
            *) echo "Unbekanntes Szenario $s"; exit 2 ;;
        esac
    done
done

echo ""
log "Ergebnis"
for r in "${RESULTS[@]}"; do echo "  $r"; done
if [[ $FAILS -gt 0 ]]; then
    echo -e "\033[0;31m${FAILS} Prüfung(en) fehlgeschlagen\033[0m (Logs: Ausgabe oben)"
    exit 1
fi
echo -e "\033[0;32mAlle Installer-Tests bestanden\033[0m"
