"""Migrationen: alte DBs werden ohne Datenverlust hochgezogen, mit Backup."""
import glob
import os
import sqlite3
import subprocess
import sys

import pytest
from flask import Flask

from tests.conftest import FIXTURES, ROOT

LEGACY_TABLES = ['user', 'settings', 'printer_profile', 'calculation', 'printer_file']


def _load_sql(db_path, sql_file):
    conn = sqlite3.connect(db_path)
    with open(sql_file, encoding='utf-8') as f:
        conn.executescript(f.read())
    conn.commit()
    conn.close()


def _dump(db_path, tables):
    conn = sqlite3.connect(db_path)
    out = {}
    for t in tables:
        cols = [r[1] for r in conn.execute(f'PRAGMA table_info("{t}")')]
        rows = conn.execute(f'SELECT * FROM "{t}" ORDER BY id').fetchall()
        out[t] = [dict(zip(cols, r)) for r in rows]
    conn.close()
    return out


def _run_init(instance_dir, db_path):
    """init_database in einer frischen Flask-App (wie ein App-Start)."""
    from models import db
    from utils.migrations import init_database
    app = Flask('migtest')
    app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///' + db_path
    app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
    app.config['INSTANCE_DIR'] = instance_dir
    db.init_app(app)
    result = init_database(app, db)
    with app.app_context():
        db.engine.dispose()
    return result


def _versions(db_path):
    conn = sqlite3.connect(db_path)
    rows = conn.execute('SELECT version FROM schema_version ORDER BY version').fetchall()
    conn.close()
    return [r[0] for r in rows]


@pytest.mark.parametrize('fixture', ['db_v1_0_1.sql', 'db_main.sql', 'db_pre_alter.sql'])
def test_upgrade_keeps_data_and_creates_backup(tmp_path, fixture):
    from utils.migrations import latest_version
    sql = os.path.join(FIXTURES, fixture)
    instance = tmp_path / 'instance'
    instance.mkdir()
    db_path = str(instance / 'printcostcalc.db')
    _load_sql(db_path, sql)
    before = _dump(db_path, LEGACY_TABLES)

    res = _run_init(str(instance), db_path)
    assert res['from'] == 0 and res['to'] == latest_version()

    after = _dump(db_path, LEGACY_TABLES)
    for table, rows in before.items():
        assert len(after[table]) == len(rows), table
        for old, new in zip(rows, after[table]):
            for col, val in old.items():
                assert new[col] == val, (table, col)

    assert _versions(db_path) == list(range(1, latest_version() + 1))
    backups = glob.glob(str(instance / 'backups' / 'printcostcalc_*_v0.db'))
    assert len(backups) == 1
    # Backup enthält die alten Daten
    assert _dump(backups[0], LEGACY_TABLES) == before

    conn = sqlite3.connect(db_path)
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    cols = {r[1] for r in conn.execute('PRAGMA table_info(settings)')}
    pf_cols = {r[1] for r in conn.execute('PRAGMA table_info(printer_file)')}
    conn.close()
    assert 'worker_state' in tables and 'schema_version' in tables
    assert {'ftp_host', 'ftp_access_code', 'ftp_sync_enabled'} <= cols
    assert {'preview_images', 'filament_type', 'modified_at'} <= pf_cols
    # Druckplanung: bestehende Drucker-Dateien wurden übernommen und zum Neu-Einlesen markiert
    conn = sqlite3.connect(db_path)
    n_pf = conn.execute('SELECT COUNT(*) FROM printer_file').fetchone()[0]
    plan = conn.execute('SELECT printer_file_id, needs_reparse, project_id FROM plan_file').fetchall()
    conn.close()
    assert len(plan) == n_pf and all(r[1] == 1 and r[2] is None for r in plan)
    assert {'plan_project', 'plan_plate', 'plan_plate_filament', 'plan_queue'} <= tables

    # Zweiter Start: keine Änderung, kein weiteres Backup
    snapshot = _dump(db_path, LEGACY_TABLES)
    res2 = _run_init(str(instance), db_path)
    assert res2['from'] == latest_version()
    assert _dump(db_path, LEGACY_TABLES) == snapshot
    assert _versions(db_path) == list(range(1, latest_version() + 1))
    assert len(glob.glob(str(instance / 'backups' / '*.db'))) == 1


def test_fresh_database_has_no_backup(tmp_path):
    from utils.migrations import latest_version
    instance = tmp_path / 'instance'
    instance.mkdir()
    db_path = str(instance / 'printcostcalc.db')
    res = _run_init(str(instance), db_path)
    assert res['fresh'] is True
    assert _versions(db_path) == list(range(1, latest_version() + 1))
    assert not glob.glob(str(instance / 'backups' / '*.db'))


def test_m005_night_to_absences_and_no_auto_archive(tmp_path):
    import json
    instance = tmp_path / 'instance'
    instance.mkdir()
    db_path = str(instance / 'printcostcalc.db')
    _run_init(str(instance), db_path)
    conn = sqlite3.connect(db_path)
    conn.execute('DELETE FROM schema_version WHERE version >= 5')
    conn.execute("INSERT INTO settings (id, plan_night_start, plan_night_end, plan_absences) VALUES (1, '22:00', '06:00', NULL)")
    conn.execute("INSERT INTO printer_file (id, filename) VALUES (1, '/fertig.gcode.3mf'), (2, '/halb.gcode.3mf')")
    conn.execute('INSERT INTO plan_file (id, printer_file_id, archived, on_printer, needs_reparse, sort_order) '
                 'VALUES (1, 1, 1, 1, 0, 0), (2, 2, 1, 1, 0, 0)')
    conn.execute("INSERT INTO plan_plate (file_id, plate_index, print_seconds, weight_g, status) VALUES "
                 "(1, 1, 60, 1, 'gedruckt'), (1, 2, 60, 1, 'gedruckt'), (2, 1, 60, 1, 'gedruckt'), (2, 2, 60, 1, 'offen')")
    conn.execute("INSERT INTO plan_project (id, name, priority, sort_order, archived) VALUES (1, 'Alt', 'normal', 0, 1)")
    conn.commit()
    conn.close()
    res = _run_init(str(instance), db_path)
    assert res['from'] == 4 and res['to'] >= 5
    conn = sqlite3.connect(db_path)
    absences = json.loads(conn.execute('SELECT plan_absences FROM settings WHERE id = 1').fetchone()[0])
    archived = dict(conn.execute('SELECT id, archived FROM plan_file').fetchall())
    proj = conn.execute('SELECT archived FROM plan_project').fetchone()[0]
    pin_cols = {r[1] for r in conn.execute('PRAGMA table_info(plan_queue_entry)')}
    conn.close()
    assert absences == [{'name': 'Nacht', 'days': [0, 1, 2, 3, 4, 5, 6], 'start': '22:00', 'end': '06:00'}]
    assert archived == {1: 0, 2: 1}, 'fertig gedruckte wieder sichtbar, manuell ausgeblendete bleiben'
    assert proj == 0 and 'pin_position' in pin_cols


def test_m006_copies_and_queue_without_unique(tmp_path):
    instance = tmp_path / 'instance'
    instance.mkdir()
    db_path = str(instance / 'printcostcalc.db')
    _run_init(str(instance), db_path)
    conn = sqlite3.connect(db_path)
    conn.execute('DELETE FROM schema_version WHERE version >= 6')
    # Stand v5: Plan-Einträge mit Unique(queue, plate)
    conn.execute('DROP TABLE plan_queue_entry')
    conn.execute('CREATE TABLE plan_queue_entry (id INTEGER PRIMARY KEY, queue_id INTEGER NOT NULL, '
                 'plate_id INTEGER NOT NULL, position INTEGER NOT NULL, pin_position INTEGER, added_at DATETIME, '
                 'CONSTRAINT uq_plan_queue_plate UNIQUE (queue_id, plate_id))')
    conn.execute("INSERT INTO printer_file (id, filename) VALUES (1, '/a.gcode.3mf')")
    conn.execute('INSERT INTO plan_file (id, printer_file_id, archived, on_printer, needs_reparse, sort_order) '
                 'VALUES (1, 1, 0, 1, 0, 0)')
    conn.execute("INSERT INTO plan_plate (id, file_id, plate_index, print_seconds, weight_g, status) VALUES "
                 "(1, 1, 1, 60, 1, 'gedruckt'), (2, 1, 2, 60, 1, 'offen')")
    conn.execute("INSERT INTO plan_queue (id, name) VALUES (1, 'Plan')")
    conn.execute('INSERT INTO plan_queue_entry (id, queue_id, plate_id, position, pin_position) VALUES (7, 1, 2, 1, 1)')
    conn.execute("INSERT INTO plan_print_event (kind, subtask_name, gcode_file, message) VALUES "
                 "('unmatched', 'auto_cali_for_user_param.gcode', '', ''), ('unmatched', 'fremd', '', '')")
    conn.commit()
    conn.close()
    res = _run_init(str(instance), db_path)
    assert res['from'] == 5
    conn = sqlite3.connect(db_path)
    counts = dict(conn.execute('SELECT id, printed_count FROM plan_plate').fetchall())
    entry = conn.execute('SELECT id, plate_id, pin_position, skipped FROM plan_queue_entry').fetchall()
    events = dict(conn.execute('SELECT subtask_name, dismissed FROM plan_print_event').fetchall())
    conn.execute('INSERT INTO plan_queue_entry (queue_id, plate_id, position, skipped) VALUES (1, 2, 2, 0)')
    conn.commit()
    conn.close()
    assert counts == {1: 1, 2: 0}
    assert entry == [(7, 2, 1, 0)]
    assert events == {'auto_cali_for_user_param.gcode': 1, 'fremd': 0}


def test_m007_backup_spools_become_central_refills(tmp_path):
    import json
    instance = tmp_path / 'instance'
    instance.mkdir()
    db_path = str(instance / 'printcostcalc.db')
    _run_init(str(instance), db_path)
    conn = sqlite3.connect(db_path)
    conn.execute('DELETE FROM schema_version WHERE version >= 7')
    conn.execute("INSERT INTO settings (id, plan_replacements) VALUES (1, '{\"5\": 7}')")
    conn.execute("INSERT INTO printer_file (id, filename) VALUES (1, '/a.gcode.3mf')")
    conn.execute('INSERT INTO plan_file (id, printer_file_id, archived, on_printer, needs_reparse, sort_order) '
                 'VALUES (1, 1, 0, 1, 0, 0)')
    conn.execute("INSERT INTO plan_plate (id, file_id, plate_index, print_seconds, weight_g, status) "
                 "VALUES (1, 1, 1, 60, 1, 'offen')")
    conn.execute("INSERT INTO plan_plate_filament (plate_id, slicer_filament_id, match_state, spoolman_spool_id, "
                 "backup_spool_id) VALUES (1, 1, 'manuell', 25, 29), (1, 2, 'manuell', 5, 8)")
    conn.commit()
    conn.close()
    _run_init(str(instance), db_path)
    conn = sqlite3.connect(db_path)
    data = json.loads(conn.execute('SELECT plan_replacements FROM settings WHERE id = 1').fetchone()[0])
    left = conn.execute('SELECT COUNT(*) FROM plan_plate_filament WHERE backup_spool_id IS NOT NULL').fetchone()[0]
    conn.close()
    assert data == {'5': 7, '25': 29} and left == 0, 'bestehende Festlegung bleibt'


def test_m017_nozzle_column_and_reparse_on_printer(tmp_path):
    """Neue Spalte plan_plate.nozzles; Dateien auf dem Drucker werden neu eingelesen, Plates bleiben."""
    instance = tmp_path / 'instance'
    instance.mkdir()
    db_path = str(instance / 'printcostcalc.db')
    _run_init(str(instance), db_path)
    conn = sqlite3.connect(db_path)
    conn.execute('DELETE FROM schema_version WHERE version >= 17')
    conn.execute('ALTER TABLE plan_plate DROP COLUMN nozzles')   # Schema wie vor Migration 17
    conn.execute("INSERT INTO printer_file (id, filename) VALUES (1, '/da.gcode.3mf'), (2, '/weg.gcode.3mf')")
    conn.execute('INSERT INTO plan_file (id, printer_file_id, archived, on_printer, needs_reparse, parse_attempts, '
                 'sort_order) VALUES (1, 1, 0, 1, 0, 3, 0), (2, 2, 0, 0, 0, 3, 0)')
    conn.execute("INSERT INTO plan_plate (id, file_id, plate_index, print_seconds, weight_g, status, printed_count) "
                 "VALUES (1, 1, 1, 60, 1, 'gedruckt', 1)")
    conn.commit()
    conn.close()
    res = _run_init(str(instance), db_path)
    assert res['from'] == 16 and res['to'] >= 17
    conn = sqlite3.connect(db_path)
    cols = {r[1] for r in conn.execute('PRAGMA table_info(plan_plate)')}
    files = conn.execute('SELECT id, needs_reparse, parse_attempts FROM plan_file ORDER BY id').fetchall()
    plate = conn.execute('SELECT status, printed_count, nozzles FROM plan_plate WHERE id = 1').fetchone()
    conn.close()
    assert 'nozzles' in cols
    assert files == [(1, 1, 0), (2, 0, 3)], 'nur Dateien auf dem Drucker neu einlesen'
    assert plate == ('gedruckt', 1, None)


def test_m018_nozzle_change_settings_get_defaults(tmp_path):
    """Neue Einstellungen für den Düsenwechsel: bestehende Zeile bekommt die Standardwerte, der Rest bleibt."""
    instance = tmp_path / 'instance'
    instance.mkdir()
    db_path = str(instance / 'printcostcalc.db')
    _run_init(str(instance), db_path)
    conn = sqlite3.connect(db_path)
    conn.execute('DELETE FROM schema_version WHERE version >= 18')
    conn.execute('ALTER TABLE settings DROP COLUMN plan_nozzle_change_minutes')   # Schema wie vor Migration 18
    conn.execute('ALTER TABLE settings DROP COLUMN plan_nozzle_change_weight')
    conn.execute('DELETE FROM settings')
    conn.execute("INSERT INTO settings (id, spoolman_url, plan_change_minutes, plan_mode) "
                 "VALUES (1, 'http://spoolman.test', 7.0, 'nacht')")
    conn.commit()
    conn.close()
    res = _run_init(str(instance), db_path)
    assert res['from'] == 17 and res['to'] >= 18
    conn = sqlite3.connect(db_path)
    row = conn.execute('SELECT plan_nozzle_change_minutes, plan_nozzle_change_weight, plan_change_minutes, plan_mode, '
                       'spoolman_url FROM settings WHERE id = 1').fetchone()
    conn.close()
    assert row == (10.0, 3.0, 7.0, 'nacht', 'http://spoolman.test')
    # Ein zweiter Start ändert nichts mehr (auch nicht an schon gesetzten Werten)
    conn = sqlite3.connect(db_path)
    conn.execute('UPDATE settings SET plan_nozzle_change_minutes = 4, plan_nozzle_change_weight = 0 WHERE id = 1')
    conn.commit()
    conn.close()
    res = _run_init(str(instance), db_path)
    assert res['from'] == res['to']
    conn = sqlite3.connect(db_path)
    row = conn.execute('SELECT plan_nozzle_change_minutes, plan_nozzle_change_weight FROM settings WHERE id = 1').fetchone()
    conn.close()
    assert row == (4.0, 0.0)


def test_backup_rotation_keeps_last_10(tmp_path):
    from utils.migrations import backup_sqlite
    db_path = str(tmp_path / 'x.db')
    sqlite3.connect(db_path).close()
    bdir = str(tmp_path / 'backups')
    for i in range(13):
        backup_sqlite(db_path, bdir, f'v{i}')
    assert len(glob.glob(os.path.join(bdir, 'printcostcalc_*.db'))) == 10


def test_failed_migration_aborts(tmp_path, monkeypatch):
    from utils import migrations
    instance = tmp_path / 'instance'
    instance.mkdir()
    db_path = str(instance / 'printcostcalc.db')
    _load_sql(db_path, os.path.join(FIXTURES, 'db_v1_0_1.sql'))

    def boom(conn):
        raise RuntimeError('kaputt')
    monkeypatch.setattr(migrations, 'MIGRATIONS', migrations.MIGRATIONS + [(99, 'Testfehler', boom)])
    with pytest.raises(migrations.MigrationError):
        _run_init(str(instance), db_path)
    # alle Schritte vor dem Fehler sind eingetragen, der kaputte nicht
    assert 99 not in _versions(db_path)


def test_app_start_aborts_on_migration_error(tmp_path):
    """Ein Migrationsfehler bricht den App-Start (Import von app) mit Fehler ab."""
    instance = tmp_path / 'instance'
    instance.mkdir()
    db_path = instance / 'printcostcalc.db'
    # Kaputte DB: ein Index belegt den Namen einer neuen Tabelle → Anlegen schlägt fehl
    conn = sqlite3.connect(db_path)
    conn.executescript("CREATE TABLE user (id INTEGER PRIMARY KEY, username VARCHAR(80), password_hash VARCHAR(256), is_admin BOOLEAN, created_at DATETIME);"
                       "CREATE TABLE dummy (x INTEGER); CREATE INDEX worker_state ON dummy(x);")
    conn.close()
    env = dict(os.environ, DATABASE_URL='sqlite:///' + str(db_path), PCC_INSTANCE_DIR=str(instance),
               PCC_WORKER_MODE='off')
    proc = subprocess.run([sys.executable, '-c', 'import app'], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode != 0
    assert 'MigrationError' in proc.stderr or 'fehlgeschlagen' in proc.stderr


def test_upgrade_from_schema_3_adds_parse_attempts(tmp_path, monkeypatch):
    """Stand v1.1.0 (Schema 3) mit wartenden Dateien → Migration 4, Einträge bleiben erhalten."""
    from utils import migrations
    instance = tmp_path / 'instance'
    instance.mkdir()
    db_path = str(instance / 'printcostcalc.db')
    _load_sql(db_path, os.path.join(FIXTURES, 'db_v1_0_1.sql'))
    full = list(migrations.MIGRATIONS)
    monkeypatch.setattr(migrations, 'MIGRATIONS', full[:3])
    _run_init(str(instance), db_path)
    conn = sqlite3.connect(db_path)
    conn.execute('ALTER TABLE plan_file DROP COLUMN parse_attempts')   # Schema wie in v1.1.0
    conn.commit()
    before = conn.execute('SELECT id, printer_file_id, needs_reparse FROM plan_file ORDER BY id').fetchall()
    conn.close()
    assert before and _versions(db_path)[-1] == 3
    monkeypatch.setattr(migrations, 'MIGRATIONS', full)
    _run_init(str(instance), db_path)
    conn = sqlite3.connect(db_path)
    after = conn.execute('SELECT id, printer_file_id, needs_reparse, parse_attempts FROM plan_file ORDER BY id').fetchall()
    conn.close()
    assert [r[:3] for r in after] == before and all(r[3] == 0 for r in after)
    assert _versions(db_path)[-1] == migrations.latest_version()
    assert glob.glob(str(instance / 'backups' / 'printcostcalc_*_v3.db'))


def test_m019_oidc_identity_table(tmp_path):
    """Login über OIDC: Tabelle oidc_identity mit Unique-Index auf (issuer, subject); Benutzer bleiben."""
    instance = tmp_path / 'instance'
    instance.mkdir()
    db_path = str(instance / 'printcostcalc.db')
    _run_init(str(instance), db_path)
    conn = sqlite3.connect(db_path)
    conn.execute('DELETE FROM schema_version WHERE version >= 19')
    conn.execute('DROP TABLE oidc_identity')                  # Schema wie vor Migration 19
    conn.execute("INSERT INTO user (id, username, password_hash, is_admin) VALUES (1, 'kevin', 'x', 1)")
    conn.commit()
    conn.close()
    res = _run_init(str(instance), db_path)
    assert res['from'] == 18 and res['to'] >= 19
    conn = sqlite3.connect(db_path)
    assert conn.execute('SELECT username FROM user').fetchall() == [('kevin',)]
    conn.execute("INSERT INTO oidc_identity (user_id, issuer, subject) VALUES (1, 'https://idp/app', 'abc')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO oidc_identity (user_id, issuer, subject) VALUES (2, 'https://idp/app', 'abc')")
    conn.close()
