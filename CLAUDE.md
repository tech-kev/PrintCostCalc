# PrintCostCalc

## Jira

Epic: **SOF-96** („Printcostcalc – Features und Bugs“). Nur Tickets unter diesem Epic bearbeiten.

## Release

Kein Portainer-Deploy: Kevin installiert per `install.sh` auf seinem Host und aktualisiert selbst mit `update.sh` (zieht `main`).
Ablauf: Branch → Commit → Push → PR → nach `main` mergen (`gh pr merge <nr> -R tech-kev/printcostcalc --merge --delete-branch`).
Bei Tickets ersetzt „gemergt, Kevin fährt `update.sh`“ den Deploy-Schritt.

## Diagnose der echten Installation

Bei Fehlermeldungen zuerst nachsehen, was wirklich passiert ist: `/api/diag` (nur lesend, Endpunkte siehe README „Diagnose-Schnittstelle“).
`source ~/.key/keys` liefert `PCC_URL` und `PCC_DIAG_TOKEN` (nie ausgeben):
`curl -s -H "Authorization: Bearer $PCC_DIAG_TOKEN" "$PCC_URL/api/diag/logs?q=Drucker%20meldet"`
Fehlen die Variablen, muss Kevin in den Einstellungen unter „Diagnose-Zugriff“ einen Token erzeugen.

## Tests

- Unit/Integration: `tests/run_unit.sh` (Docker, Python 3.10 + 3.13). Die Laufzeit-Tests „50 Plates unter 2 s“ dürfen auf der ausgelasteten VM knapp scheitern.
- Nach jeder Änderung an `utils/planner.py` oder `utils/plan_view.py` zusätzlich die Eigenschaftstests mit großem Umfang laufen lassen, sie finden Grenzfälle, die Handtests nicht finden: `PLANNER_FUZZ_SEEDS=3000 .venv/bin/python -m pytest tests/test_planner_invariants.py -x` und `PLANNER_DB_SEEDS=150 .venv/bin/python -m pytest tests/test_plan_module.py -k random_plan_states -x`. Ein gemeldeter Seed lässt sich mit `scenario(seed)` bzw. `PLANNER_DB_SEED_FROM=<seed> PLANNER_DB_SEEDS=<seed+1>` nachstellen.
- UI-Änderungen zusätzlich echt im Browser prüfen: Spoolman-Container + Drucker-Simulator (`tests/demo/printer_sim.py`, Spulenwechsel per `--ams-file`) + App im eigenen Docker-Netz, Demo-Daten aus `tests/demo/seed_*.py`. Testport aus 4000–4999, danach Container und Netz entfernen.
