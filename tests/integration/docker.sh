#!/usr/bin/env bash
# Docker-Integrationstest für PrintCostCalc
#
#   tests/integration/docker.sh            # alles (neu + Upgrade von v1.0.1 und main)
#   tests/integration/docker.sh new        # nur Neuinstallation
#   tests/integration/docker.sh upgrade    # nur Upgrades
#
# Voraussetzungen: docker, git, curl, python3 auf dem Host.
# Standard: Branch-Image aus dem Arbeitsverzeichnis. PCC_TEST_REF=<commit> baut stattdessen diesen Commit.
# Neu:     Image vom Arbeitsstand bauen, leeres Volume, Setup, Login, alle Seiten 200, Darkmode-Umschalter.
# Upgrade: Image aus Tag v1.0.1 und aus origin/main (git worktree) mit Volume starten, Testdaten anlegen,
#          dann dasselbe Volume mit dem Branch-Image starten → Daten unverändert, neue Tabellen,
#          Backup in instance/backups, genau ein Worker.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
MODE="${1:-all}"
PREFIX="pcc-it-$$"
WORK="$(mktemp -d)"
BRANCH_IMG="${PREFIX}:branch"
FAILS=0
RESULTS=()

cleanup() {
    docker ps -aq --filter "name=${PREFIX}" | xargs -r docker rm -f >/dev/null 2>&1 || true
    docker volume ls -q --filter "name=${PREFIX}" | xargs -r docker volume rm >/dev/null 2>&1 || true
    for wt in "$WORK"/wt-*; do [[ -d "$wt" ]] && git -C "$ROOT" worktree remove --force "$wt" >/dev/null 2>&1 || true; done
    docker images -q "${PREFIX}" | xargs -r docker rmi -f >/dev/null 2>&1 || true
    rm -rf "$WORK"
}
trap cleanup EXIT

log()  { echo -e "\033[0;36m==>\033[0m $*"; }
pass() { echo -e "  \033[0;32m✔\033[0m $*"; }
failm() { echo -e "  \033[0;31m✖\033[0m $*"; FAILS=$((FAILS + 1)); }
check() { local msg="$1"; shift; if "$@"; then pass "$msg"; else failm "$msg"; fi; }

build_image() {   # build_image <tag> <context>
    docker build -q -t "$1" "$2" >/dev/null
}

start_container() {   # start_container <name> <image> <volume>  → setzt PORT
    docker run -d --name "$1" -p 127.0.0.1::5002 -e SECRET_KEY=integrationstest \
        -v "$3":/app/instance "$2" >/dev/null
    PORT="$(docker port "$1" 5002/tcp | head -1 | sed 's/.*://')"
    BASE="http://127.0.0.1:${PORT}"
    for _ in $(seq 1 60); do
        code="$(curl -s -o /dev/null -w '%{http_code}' "$BASE/login" || true)"
        [[ "$code" == "200" || "$code" == "302" ]] && return 0
        sleep 1
    done
    docker logs "$1" | tail -50
    return 1
}

csrf_token() {   # csrf_token <jar> → CSRF-Token der Sitzung (leer bei alten Versionen ohne CSRF-Schutz)
    curl -s -L -b "$1" -c "$1" "$BASE/login" | sed -n 's/.*name="csrf-token" content="\([^"]*\)".*/\1/p' | head -1
}

http_code() {   # http_code <jar> <path> [curl-args...]
    local jar="$1" path="$2" token; shift 2
    token="$(csrf_token "$jar")"
    curl -s -o /dev/null -w '%{http_code}' -b "$jar" -c "$jar" -H "X-CSRFToken: ${token}" "$@" "$BASE$path"
}

do_setup() {   # do_setup <jar>
    [[ "$(http_code "$1" /setup -X POST -d username=admin -d password=test1234-sicher)" == "302" ]]
}

do_login() {
    rm -f "$1"
    [[ "$(http_code "$1" /login -X POST -d username=admin -d password=test1234-sicher)" == "302" ]]
}

PAGES=(/calculation/new /calculations /printers /printers/new /printer-files /settings /import
       /change-password /admin/users /export)
NEW_PAGES=()

all_pages_ok() {   # all_pages_ok <jar>
    local ok=0
    for p in "${PAGES[@]}" "${NEW_PAGES[@]}"; do
        c="$(http_code "$1" "$p")"
        if [[ "$c" != "200" ]]; then echo "     $p → $c"; ok=1; fi
    done
    return $ok
}

theme_toggle_present() {   # Darkmode-Umschalter + Theme-Skript im <head>
    local html
    html="$(curl -s -b "$1" "$BASE/calculation/new")"
    grep -q 'data-theme-toggle' <<<"$html" && grep -q 'data-theme-value="dark"' <<<"$html" \
        && grep -q "localStorage.getItem('pcc-theme')" <<<"$html" \
        && curl -s "$BASE/login" | grep -q 'data-theme-toggle'
}

dump_db() {   # dump_db <container> → JSON der Alt-Tabellen auf stdout
    docker exec -i "$1" python - <<'PY'
import json, sqlite3
c = sqlite3.connect('/app/instance/printcostcalc.db', timeout=60)
out = {}
for t in ['user', 'settings', 'printer_profile', 'calculation', 'printer_file']:
    cols = [r[1] for r in c.execute(f'PRAGMA table_info("{t}")')]
    out[t] = [dict(zip(cols, r)) for r in c.execute(f'SELECT * FROM "{t}" ORDER BY id')]
print(json.dumps(out, sort_keys=True, default=str))
PY
}

worker_holders() {   # Anzahl Prozesse, die worker.lock halten
    docker exec "$1" python -m utils.worker status | python3 -c 'import json,sys; print(len(json.load(sys.stdin)["lock_holders"]))'
}

create_test_data() {   # create_test_data <container> <jar>
    local jar="$2"
    do_setup "$jar" || return 1
    [[ "$(http_code "$jar" /printers/new -X POST -d name='Testdrucker P1S' -d is_default=on \
        -d purchase_price=799 -d investment_return_years=2 -d daily_usage_hours=6 \
        -d repair_cost_percent=5 -d power_consumption=120 -d energy_cost_per_kwh=0.32)" == "302" ]] || return 1
    [[ "$(http_code "$jar" /settings -X POST -d spoolman_url=http://spoolman.invalid:7912 \
        -d default_markup=25 -d default_vat=19 -d currency=€ -d default_prep_cost_per_hour=15 \
        -d default_postprocessing_cost_per_hour=15 -d ftp_host=192.0.2.10 -d ftp_access_code=DUMMYCODE)" == "302" ]] || return 1
    local fil='[{"name":"PLA Orange","spool_price":22,"spool_weight":1000,"grams_used":80,"filament_type":"PLA","location":"11"},{"name":"PLA Weiss","spool_price":20,"spool_weight":1000,"grams_used":30,"filament_type":"PLA","location":"1"},{"name":"PLA Schwarz","spool_price":20,"spool_weight":1000,"grams_used":10,"filament_type":"PLA","location":"49"}]'
    [[ "$(http_code "$jar" /calculation/new -X POST --data-urlencode job_name='Fuchs Multicolor' \
        -d printing_time_hours=5 -d printing_time_minutes=12 -d filament_weight_grams=120 \
        -d filament_type=PLA -d markup_percent=20 -d vat_percent=19 -d electricity_enabled=on \
        -d power_consumption=120 -d energy_cost_per_kwh=0.32 \
        --data-urlencode "filaments_json=${fil}" --data-urlencode 'other_costs_json=[{"name":"Magnete","cost":1.5}]')" == "302" ]] || return 1
    [[ "$(http_code "$jar" /calculation/new -X POST --data-urlencode job_name='Benchy' \
        -d printing_time_hours=1 -d printing_time_minutes=5 -d filament_weight_grams=14 \
        -d filament_type=PLA -d spool_price=20 -d spool_weight=1000 -d markup_percent=20 -d vat_percent=19)" == "302" ]] || return 1
    docker exec -i "$1" python - <<'PY'
import sqlite3
c = sqlite3.connect('/app/instance/printcostcalc.db', timeout=60)
c.execute("INSERT INTO printer_file (filename, first_seen_at, processed, file_size, printing_time_hours, printing_time_minutes, filament_weight_grams, filament_type, preview_images) VALUES ('/11+1+49_fuchs.gcode.3mf', '2026-01-01 10:00:00', 0, 123456, 5, 12, 120.0, 'PLA', '[]')")
c.execute("INSERT INTO printer_file (filename, first_seen_at, processed, file_size, printing_time_hours, printing_time_minutes, filament_weight_grams, filament_type, preview_images) VALUES ('/benchy.gcode.3mf', '2026-01-02 10:00:00', 1, 2345, 1, 5, 14.0, 'PLA', '[]')")
c.commit()
PY
}

# ── Neuinstallation ──────────────────────────────────────────────────────────
test_new() {
    log "Neuinstallation: Branch-Image mit leerem Volume"
    local name="${PREFIX}-new" vol="${PREFIX}-vol-new" jar="$WORK/new.jar"
    docker volume create "$vol" >/dev/null
    check "Container startet" start_container "$name" "$BRANCH_IMG" "$vol"
    check "Ohne Benutzer → Weiterleitung auf /setup" \
        bash -c "[[ \"\$(curl -s -o /dev/null -w '%{redirect_url}' $BASE/calculations)\" == *'/setup' ]]"
    check "Setup (Admin anlegen)" do_setup "$jar"
    check "Login" do_login "$jar"
    check "Alle Seiten liefern 200" all_pages_ok "$jar"
    check "Darkmode-Umschalter vorhanden" theme_toggle_present "$jar"
    check "Genau ein Worker hält die Sperre" bash -c "[[ \$(worker_holders $name) == 1 ]]"
    check "Keine Fehler im Log" bash -c "! docker logs $name 2>&1 | grep -E 'Traceback|CRITICAL'"
    local res=$([[ $FAILS == 0 ]] && echo OK || echo FEHLER)
    RESULTS+=("Docker neu: $res")
    docker rm -f "$name" >/dev/null
}

# ── Upgrade ──────────────────────────────────────────────────────────────────
test_upgrade() {   # test_upgrade <label> <git-ref>
    local label="$1" ref="$2" before_fails=$FAILS
    log "Upgrade von ${label} (${ref})"
    local wt="$WORK/wt-${label}" img="${PREFIX}:${label}"
    git -C "$ROOT" worktree add --detach "$wt" "$ref" >/dev/null 2>&1
    build_image "$img" "$wt"
    local vol="${PREFIX}-vol-${label}" jar="$WORK/${label}.jar"
    docker volume create "$vol" >/dev/null
    check "Alt-Container ${label} startet" start_container "${PREFIX}-${label}-old" "$img" "$vol"
    check "Testdaten angelegt" create_test_data "${PREFIX}-${label}-old" "$jar"
    dump_db "${PREFIX}-${label}-old" > "$WORK/${label}-before.json"
    docker stop "${PREFIX}-${label}-old" >/dev/null
    docker rm "${PREFIX}-${label}-old" >/dev/null

    local name="${PREFIX}-${label}-new"
    check "Branch-Image startet mit altem Volume" start_container "$name" "$BRANCH_IMG" "$vol"
    dump_db "$name" > "$WORK/${label}-after.json"
    check "Alt-Daten unverändert (alle Zeilen/Spalten)" python3 - "$WORK/${label}-before.json" "$WORK/${label}-after.json" <<'PY'
import json, sys
before = json.load(open(sys.argv[1])); after = json.load(open(sys.argv[2]))
ok = True
for t, rows in before.items():
    if len(rows) != len(after[t]):
        print(f'     {t}: {len(rows)} → {len(after[t])} Zeilen'); ok = False; continue
    for o, n in zip(rows, after[t]):
        for k, v in o.items():
            if n.get(k) != v:
                print(f'     {t}.{k}: {v!r} → {n.get(k)!r}'); ok = False
sys.exit(0 if ok else 1)
PY
    local latest
    latest="$(docker exec "$name" python -c 'from utils.migrations import latest_version; print(latest_version())')"
    check "schema_version = ${latest}" bash -c "[[ \"\$(docker exec $name python -c \"import sqlite3; print(sqlite3.connect('/app/instance/printcostcalc.db', timeout=60).execute('select max(version) from schema_version').fetchone()[0])\")\" == '$latest' ]]"
    check "Neue Tabellen vorhanden" docker exec "$name" python -c "
import sqlite3, sys
from models import db
need = set(db.metadata.tables)
have = {r[0] for r in sqlite3.connect('/app/instance/printcostcalc.db', timeout=60).execute(\"select name from sqlite_master where type='table'\")}
missing = need - have
print('fehlend:', missing) if missing else None
sys.exit(1 if missing else 0)"
    # Ein Migrations-Backup entsteht nur, wenn der getestete Stand neue Migrationen mitbringt
    local backups=1
    if git -C "$ROOT" show "${ref}:utils/migrations.py" 2>/dev/null | cmp -s - "$SRC/utils/migrations.py"; then
        backups=0
        pass "Keine neue Migration seit ${label} – kein Migrations-Backup nötig"
    else
        check "Migrations-Backup in instance/backups" bash -c "docker exec $name sh -c 'ls /app/instance/backups/printcostcalc_*_v[0-9]*.db' >/dev/null"
    fi
    check "Login mit altem Konto" do_login "$jar"
    check "Alle Seiten liefern 200" all_pages_ok "$jar"
    check "Kalkulation mit Multi-Filament noch abrufbar" bash -c "curl -s -b $jar $BASE/api/calculations | python3 -c 'import json,sys; d=json.load(sys.stdin); assert any(len(c[\"filaments\"])==3 for c in d)'"
    sleep 2
    check "Genau ein Worker hält die Sperre" bash -c "[[ \$(worker_holders $name) == 1 ]]"
    check "Genau ein 'Worker gestartet' im Log" bash -c "[[ \$(docker logs $name 2>&1 | grep -c 'Worker gestartet') == 1 ]]"
    check "Keine Tracebacks im Log" bash -c "! docker logs $name 2>&1 | grep -E 'Traceback|CRITICAL'"

    # Zweiter Start: nichts ändert sich, kein weiteres Backup
    docker restart -t 60 "$name" >/dev/null
    for _ in $(seq 1 300); do
        port="$(docker port "$name" 5002/tcp 2>/dev/null | head -1 | sed 's/.*://')"
        [[ -n "$port" ]] && curl -s -m 10 -o /dev/null "http://127.0.0.1:${port}/login" && break
        sleep 1
    done
    check "Zweiter Start: kein weiteres Backup (${backups})" bash -c "[[ \$(docker exec $name sh -c 'ls /app/instance/backups/*.db 2>/dev/null | wc -l') == ${backups} ]]"

    local res=$([[ $FAILS == "$before_fails" ]] && echo OK || echo FEHLER)
    RESULTS+=("Docker Upgrade ${label}: $res")
    docker rm -f "$name" >/dev/null
}

SRC="$ROOT"
if [[ -n "${PCC_TEST_REF:-}" ]]; then
    SRC="$WORK/wt-branch"
    git -C "$ROOT" worktree add --detach "$SRC" "$PCC_TEST_REF" >/dev/null 2>&1
fi
log "Baue Branch-Image (${PCC_TEST_REF:-Arbeitsverzeichnis})"
build_image "$BRANCH_IMG" "$SRC"
if [[ -f "$SRC/templates/plan_overview.html" ]]; then NEW_PAGES+=(/plan "/plan?filter=alle"); fi
if [[ -f "$SRC/templates/plan_planner.html" ]]; then NEW_PAGES+=(/plan/planner); fi
export -f worker_holders

case "$MODE" in
    new) test_new ;;
    upgrade) test_upgrade v1.0.1 v1.0.1; test_upgrade main origin/main ;;
    all) test_new; test_upgrade v1.0.1 v1.0.1; test_upgrade main origin/main ;;
    *) echo "Unbekannter Modus: $MODE"; exit 2 ;;
esac

echo ""
log "Ergebnis"
for r in "${RESULTS[@]}"; do echo "  $r"; done
if [[ $FAILS -gt 0 ]]; then
    echo -e "\033[0;31m${FAILS} Prüfung(en) fehlgeschlagen\033[0m"
    exit 1
fi
echo -e "\033[0;32mAlle Docker-Tests bestanden\033[0m"
