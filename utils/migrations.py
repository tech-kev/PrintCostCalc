"""Versionierte, idempotente Datenbank-Migrationen.

Ablauf beim App-Start (init_database):
  1. Sperre instance/migrate.lock (Web- und Worker-Prozess starten ggf. gleichzeitig)
  2. aktuelle Version aus schema_version lesen (fehlt die Tabelle: Version 0)
  3. sind Migrationen offen und existiert schon eine DB: SQLite-Backup nach
     instance/backups/printcostcalc_<zeitstempel>_v<alt>.db (die letzten 10 bleiben)
  4. fehlende Tabellen anlegen (create_all), dann offene Migrationen der Reihe nach
  5. jede erfolgreiche Migration wird in schema_version eingetragen

Jeder Schritt prüft per SQLAlchemy-inspect, ob es etwas zu tun gibt, statt Fehler
zu schlucken. Schlägt ein Schritt fehl, wird der Start abgebrochen (MigrationError).
"""
import glob
import logging
import os
import sqlite3
from datetime import datetime, timezone

from sqlalchemy import inspect, text

from utils.locks import file_lock

logger = logging.getLogger(__name__)

BACKUP_KEEP = 10


class MigrationError(RuntimeError):
    pass


# ── Hilfsfunktionen für Migrationsschritte ───────────────────────────────

def _columns(conn, table):
    return {c['name'] for c in inspect(conn).get_columns(table)}


def _tables(conn):
    return set(inspect(conn).get_table_names())


def add_column_if_missing(conn, table, column, ddl):
    if table not in _tables(conn):
        return False
    if column in _columns(conn, table):
        return False
    conn.execute(text(f'ALTER TABLE {table} ADD COLUMN {column} {ddl}'))
    logger.info("Migration: Spalte %s.%s angelegt", table, column)
    return True


def create_tables_if_missing(conn, *models):
    existing = _tables(conn)
    for model in models:
        if model.__table__.name not in existing:
            model.__table__.create(bind=conn, checkfirst=True)
            logger.info("Migration: Tabelle %s angelegt", model.__table__.name)


# ── Migrationsschritte ───────────────────────────────────────────────────

def _m001_legacy_columns(conn):
    """Bisherige ALTER-TABLE-Liste aus app.py (bis v1.0.1)."""
    for table, column, ddl in [
        ('calculation', 'status', "VARCHAR(20) DEFAULT 'confirmed' NOT NULL"),
        ('settings', 'api_key', "VARCHAR(64) DEFAULT ''"),
        ('settings', 'slicer_default_user_id', 'INTEGER'),
        ('settings', 'ftp_host', "VARCHAR(256) DEFAULT ''"),
        ('settings', 'ftp_access_code', "VARCHAR(256) DEFAULT ''"),
        ('settings', 'ftp_sync_enabled', 'BOOLEAN DEFAULT 0'),
        ('calculation', 'preview_images', "JSON DEFAULT '[]'"),
        ('calculation', 'filaments', "JSON DEFAULT '[]'"),
        ('printer_file', 'modified_at', 'DATETIME'),
        ('printer_file', 'preview_image', 'TEXT'),
        ('printer_file', 'preview_images', "JSON DEFAULT '[]'"),
        ('printer_file', 'printing_time_hours', 'INTEGER DEFAULT 0'),
        ('printer_file', 'printing_time_minutes', 'INTEGER DEFAULT 0'),
        ('printer_file', 'filament_weight_grams', 'FLOAT DEFAULT 0'),
        ('printer_file', 'filament_type', "VARCHAR(50) DEFAULT ''"),
    ]:
        add_column_if_missing(conn, table, column, ddl)


def _m002_worker_state(conn):
    from models import WorkerState
    create_tables_if_missing(conn, WorkerState)


def _m003_druckplanung(conn):
    from models import (PlanAmsSlot, PlanFile, PlanPlate, PlanPlateFilament, PlanPrintEvent,
                        PlanProject, PlanQueue, PlanQueueEntry)
    create_tables_if_missing(conn, PlanProject, PlanFile, PlanPlate, PlanPlateFilament,
                             PlanQueue, PlanQueueEntry, PlanAmsSlot, PlanPrintEvent)
    for column, ddl in [
        ('printer_serial', "VARCHAR(64) DEFAULT ''"),
        ('mqtt_enabled', 'BOOLEAN DEFAULT 0'),
        ('plan_color_sure', 'FLOAT DEFAULT 10.0'),
        ('plan_color_unsure', 'FLOAT DEFAULT 25.0'),
        ('plan_mode', "VARCHAR(20) DEFAULT 'wechsel'"),
        ('plan_night_start', "VARCHAR(5) DEFAULT '22:00'"),
        ('plan_night_end', "VARCHAR(5) DEFAULT '07:00'"),
        ('plan_night_min_hours', 'FLOAT DEFAULT 6.0'),
        ('plan_change_minutes', 'FLOAT DEFAULT 5.0'),
        ('plan_timezone', "VARCHAR(64) DEFAULT 'Europe/Berlin'"),
        ('plan_ams_source', "VARCHAR(10) DEFAULT 'auto'"),
    ]:
        add_column_if_missing(conn, 'settings', column, ddl)
    # Bestehende Drucker-Dateien in den Planer übernehmen. Plates/Filamente fehlen in alten
    # Datensätzen – sie werden einmalig per FTP neu geladen und geparst (needs_reparse),
    # sobald der Worker eine Verbindung zum Drucker hat (oder per Knopf "Neu einlesen").
    conn.execute(text(
        'INSERT INTO plan_file (printer_file_id, project_id, archived, on_printer, needs_reparse, '
        'parse_error, sort_order, created_at) '
        "SELECT pf.id, NULL, 0, 1, 1, '', 0, CURRENT_TIMESTAMP FROM printer_file pf "
        'WHERE NOT EXISTS (SELECT 1 FROM plan_file x WHERE x.printer_file_id = pf.id)'))


def _m004_parse_attempts(conn):
    add_column_if_missing(conn, 'plan_file', 'parse_attempts', 'INTEGER DEFAULT 0 NOT NULL')


def _m005_planung_feedback(conn):
    import json
    add_column_if_missing(conn, 'settings', 'plan_absences', "JSON DEFAULT '[]'")
    add_column_if_missing(conn, 'settings', 'plan_change_value_minutes', 'FLOAT DEFAULT 60.0')
    add_column_if_missing(conn, 'plan_queue_entry', 'pin_position', 'INTEGER')
    # Bisheriges Nachtfenster → erste Abwesenheit "Nacht" (täglich)
    for sid, start, end, absences in conn.execute(text(
            'SELECT id, plan_night_start, plan_night_end, plan_absences FROM settings')).fetchall():
        try:
            current = json.loads(absences) if isinstance(absences, str) else absences
        except ValueError:
            current = None
        if current:
            continue
        night = [{'name': 'Nacht', 'days': list(range(7)), 'start': start or '22:00', 'end': end or '07:00'}]
        conn.execute(text('UPDATE settings SET plan_absences = :a WHERE id = :id'),
                     {'a': json.dumps(night), 'id': sid})
    # Kein automatisches Archiv mehr: fertig gedruckte Dateien wieder normal anzeigen
    # (Filter "Gedruckt"); archivierte Projekte ebenso.
    conn.execute(text(
        'UPDATE plan_file SET archived = 0 WHERE archived = 1 '
        'AND EXISTS (SELECT 1 FROM plan_plate p WHERE p.file_id = plan_file.id) '
        "AND NOT EXISTS (SELECT 1 FROM plan_plate p WHERE p.file_id = plan_file.id AND p.status != 'gedruckt')"))
    conn.execute(text('UPDATE plan_project SET archived = 0'))


def _m006_mengen_zweitspule(conn):
    add_column_if_missing(conn, 'plan_plate', 'note', "TEXT DEFAULT ''")
    add_column_if_missing(conn, 'plan_plate', 'quantity', 'INTEGER DEFAULT 1 NOT NULL')
    add_column_if_missing(conn, 'plan_plate', 'printed_count', 'INTEGER DEFAULT 0 NOT NULL')
    add_column_if_missing(conn, 'plan_plate', 'scrap_count', 'INTEGER DEFAULT 0 NOT NULL')
    add_column_if_missing(conn, 'plan_plate_filament', 'backup_spool_id', 'INTEGER')
    add_column_if_missing(conn, 'plan_print_event', 'dismissed', 'BOOLEAN DEFAULT 0 NOT NULL')
    add_column_if_missing(conn, 'settings', 'plan_replacements', "JSON DEFAULT '{}'")
    conn.execute(text("UPDATE plan_plate SET printed_count = 1 WHERE status = 'gedruckt'"))
    # Interne Kalibrierdrucke des Druckers sind kein Fehler
    conn.execute(text("UPDATE plan_print_event SET dismissed = 1 WHERE kind = 'unmatched' "
                      "AND (subtask_name LIKE 'auto_cali%' OR gcode_file LIKE '%auto_cali%')"))
    # Plan-Einträge: ein Eintrag pro Exemplar → Unique(queue, plate) entfällt (SQLite: Tabelle neu anlegen)
    if conn.dialect.name != 'sqlite':
        for column, ddl in [('skipped', 'BOOLEAN DEFAULT FALSE NOT NULL'), ('planned_start', 'TIMESTAMP'),
                            ('planned_end', 'TIMESTAMP')]:
            add_column_if_missing(conn, 'plan_queue_entry', column, ddl)
        conn.execute(text('ALTER TABLE plan_queue_entry DROP CONSTRAINT IF EXISTS uq_plan_queue_plate'))
        return
    conn.execute(text(
        'CREATE TABLE plan_queue_entry_new ('
        ' id INTEGER NOT NULL PRIMARY KEY,'
        ' queue_id INTEGER NOT NULL REFERENCES plan_queue (id),'
        ' plate_id INTEGER NOT NULL REFERENCES plan_plate (id),'
        ' position INTEGER NOT NULL DEFAULT 0,'
        ' pin_position INTEGER,'
        ' skipped BOOLEAN NOT NULL DEFAULT 0,'
        ' planned_start DATETIME,'
        ' planned_end DATETIME,'
        ' added_at DATETIME)'))
    conn.execute(text(
        'INSERT INTO plan_queue_entry_new (id, queue_id, plate_id, position, pin_position, added_at) '
        'SELECT id, queue_id, plate_id, position, pin_position, added_at FROM plan_queue_entry'))
    conn.execute(text('DROP TABLE plan_queue_entry'))
    conn.execute(text('ALTER TABLE plan_queue_entry_new RENAME TO plan_queue_entry'))


def _m007_zweitspule_zentral(conn):
    """Zweitspulen pro Filament → zentrale Nachfüllspule je Spule (plan_replacements)."""
    import json
    rows = conn.execute(text('SELECT spoolman_spool_id, backup_spool_id FROM plan_plate_filament '
                             'WHERE backup_spool_id IS NOT NULL AND spoolman_spool_id IS NOT NULL '
                             'ORDER BY id')).fetchall()
    for sid, current in conn.execute(text('SELECT id, plan_replacements FROM settings')).fetchall():
        try:
            data = json.loads(current) if isinstance(current, str) else dict(current or {})
        except ValueError:
            data = {}
        for spool, backup in rows:
            data.setdefault(str(spool), int(backup))
        conn.execute(text('UPDATE settings SET plan_replacements = :d WHERE id = :id'),
                     {'d': json.dumps(data), 'id': sid})
    conn.execute(text('UPDATE plan_plate_filament SET backup_spool_id = NULL'))


def _m008_projekt_kalkulation(conn):
    add_column_if_missing(conn, 'calculation', 'plan_project_id', 'INTEGER')


def _m009_druckernamen(conn):
    add_column_if_missing(conn, 'plan_file', 'name_aliases', "JSON DEFAULT '{}'")
    # Projekt-/Objektnamen aus den 3MF nachladen: Dateien auf dem Drucker einmal neu einlesen
    # (Status, Anzahl und Spulen-Zuordnungen bleiben dabei erhalten)
    conn.execute(text('UPDATE plan_file SET needs_reparse = :t, parse_attempts = 0 WHERE on_printer = :t'), {'t': True})


def _m010_einmalige_abwesenheiten(conn):
    add_column_if_missing(conn, 'settings', 'plan_absences_once', "JSON DEFAULT '[]'")


def _m011_abhaken_gespeichert(conn):
    add_column_if_missing(conn, 'plan_queue', 'checks', "JSON DEFAULT '{}'")


def _m012_ams_zuordnung_und_schritt(conn):
    add_column_if_missing(conn, 'plan_ams_slot', 'mqtt_spool_id', 'INTEGER')
    add_column_if_missing(conn, 'plan_ams_slot', 'mqtt_fp', 'VARCHAR(200)')
    add_column_if_missing(conn, 'plan_queue_entry', 'snapshot', 'JSON')


def _m013_plan_einfrieren(conn):
    add_column_if_missing(conn, 'plan_queue', 'plan_state', 'JSON')


def _m014_nachfuell_puffer(conn):
    add_column_if_missing(conn, 'settings', 'plan_refill_buffer_g', 'FLOAT DEFAULT 30.0')


def _m015_bin_da_fenster(conn):
    add_column_if_missing(conn, 'settings', 'plan_present', "JSON DEFAULT '{}'")


def _m016_sync_status(conn):
    add_column_if_missing(conn, 'worker_state', 'sync_failures', 'INTEGER DEFAULT 0')
    add_column_if_missing(conn, 'worker_state', 'sync_error', "TEXT DEFAULT ''")
    add_column_if_missing(conn, 'worker_state', 'next_sync_at', 'DATETIME')


def _m017_duese_je_plate(conn):
    add_column_if_missing(conn, 'plan_plate', 'nozzles', 'JSON')
    # Düse aus den 3MF nachladen: Dateien auf dem Drucker einmal neu einlesen
    # (Status, Anzahl und Spulen-Zuordnungen bleiben dabei erhalten)
    conn.execute(text('UPDATE plan_file SET needs_reparse = :t, parse_attempts = 0 WHERE on_printer = :t'), {'t': True})


def _m018_duesenwechsel_einstellungen(conn):
    add_column_if_missing(conn, 'settings', 'plan_nozzle_change_minutes', 'FLOAT DEFAULT 10.0')
    add_column_if_missing(conn, 'settings', 'plan_nozzle_change_weight', 'FLOAT DEFAULT 3.0')


def _m019_oidc_login(conn):
    from models import OidcIdentity
    create_tables_if_missing(conn, OidcIdentity)


def _m020_diagnose(conn):
    add_column_if_missing(conn, 'settings', 'diag_token_hash', "VARCHAR(64) DEFAULT ''")
    add_column_if_missing(conn, 'settings', 'diag_token_created_at', 'TIMESTAMP')


MIGRATIONS = [
    (1, 'Spalten-Ergänzungen bis v1.0.1', _m001_legacy_columns),
    (2, 'Worker-Status', _m002_worker_state),
    (3, 'Druckplanung: Tabellen, Einstellungen, bestehende Dateien übernehmen', _m003_druckplanung),
    (4, 'Druckplanung: Zähler für Einlese-Versuche', _m004_parse_attempts),
    (5, 'Druckplanung: Abwesenheiten, fixierte Positionen, kein Auto-Archiv', _m005_planung_feedback),
    (6, 'Druckplanung: Anzahl/Ausschuss/Kommentar, Zweitspule, Wechselspulen, Plan pro Exemplar', _m006_mengen_zweitspule),
    (7, 'Druckplanung: Zweitspule zentral als Nachfüllspule je Spule', _m007_zweitspule_zentral),
    (8, 'Kalkulation aus Druckplanungs-Projekt', _m008_projekt_kalkulation),
    (9, 'Druckplanung: weitere Namen je Datei für die Druckerzuordnung', _m009_druckernamen),
    (10, 'Druckplanung: einmalige Abwesenheiten', _m010_einmalige_abwesenheiten),
    (11, 'Druckplanung: abgehakte Spulen/Wechsel browserübergreifend', _m011_abhaken_gespeichert),
    (12, 'Druckplanung: AMS-Slots (MQTT) Spulen zuordnen, laufender Schritt bleibt sichtbar', _m012_ams_zuordnung_und_schritt),
    (13, 'Druckplanung: Plan beim Spulenwechsel einfrieren', _m013_plan_einfrieren),
    (14, 'Druckplanung: Puffer für festgelegte Nachfüllspulen', _m014_nachfuell_puffer),
    (15, 'Druckplanung: „Bin da“ als kurzes Anwesenheitsfenster', _m015_bin_da_fenster),
    (16, 'FTP-Sync: Fehlschläge und nächster Versuch für die Anzeige', _m016_sync_status),
    (17, 'Druckplanung: Düse (Durchmesser, Flussart) je Plate', _m017_duese_je_plate),
    (18, 'Druckplanung: Zeit und Gewicht je Düsenwechsel', _m018_duesenwechsel_einstellungen),
    (19, 'Login über OIDC (Authentik): Verknüpfung Konto ↔ (issuer, sub)', _m019_oidc_login),
    (20, 'Diagnose-Schnittstelle: Token', _m020_diagnose),
]


def latest_version():
    return MIGRATIONS[-1][0]


# ── schema_version ───────────────────────────────────────────────────────

def _ensure_version_table(conn):
    conn.execute(text(
        'CREATE TABLE IF NOT EXISTS schema_version ('
        ' version INTEGER PRIMARY KEY,'
        ' description VARCHAR(200),'
        ' applied_at VARCHAR(40))'))


def get_version(conn):
    if 'schema_version' not in _tables(conn):
        return 0
    row = conn.execute(text('SELECT MAX(version) FROM schema_version')).first()
    return int(row[0] or 0)


def _set_version(conn, version, description):
    conn.execute(text(
        'INSERT INTO schema_version (version, description, applied_at) VALUES (:v, :d, :t)'),
        {'v': version, 'd': description, 't': datetime.now(timezone.utc).isoformat()})


# ── Backup ───────────────────────────────────────────────────────────────

def sqlite_path(engine):
    if engine.url.get_backend_name() != 'sqlite':
        return None
    db = engine.url.database
    if not db or db == ':memory:':
        return None
    return os.path.abspath(db)


def backup_sqlite(db_path, backup_dir, label, keep=BACKUP_KEEP):
    """Konsistente Kopie per sqlite3-Backup-API. Gibt den Pfad zurück."""
    os.makedirs(backup_dir, exist_ok=True)
    ts = datetime.now().strftime('%Y%m%d_%H%M%S')
    target = os.path.join(backup_dir, f'printcostcalc_{ts}_{label}.db')
    n = 1
    while os.path.exists(target):
        target = os.path.join(backup_dir, f'printcostcalc_{ts}_{label}_{n}.db')
        n += 1
    # großzügiger Timeout: ein anderer Prozess (Web/PrintSync) kann gerade schreiben
    src = sqlite3.connect(db_path, timeout=60)
    try:
        dst = sqlite3.connect(target, timeout=60)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    rotate_backups(backup_dir, keep)
    return target


def rotate_backups(backup_dir, keep=BACKUP_KEEP):
    files = sorted(glob.glob(os.path.join(backup_dir, 'printcostcalc_*.db')),
                   key=lambda p: (os.path.getmtime(p), p))
    for old in files[:-keep] if keep > 0 else files:
        try:
            os.remove(old)
            logger.info("Altes Backup entfernt: %s", old)
        except OSError as e:
            logger.warning("Backup %s konnte nicht entfernt werden: %s", old, e)


# ── Einstieg ─────────────────────────────────────────────────────────────

def init_database(app, db):
    """Schema anlegen/aktualisieren. Wirft MigrationError bei Fehlern."""
    instance_dir = app.config.get('INSTANCE_DIR') or os.path.join(app.root_path, 'instance')
    os.makedirs(instance_dir, exist_ok=True)
    lock_path = os.path.join(instance_dir, 'migrate.lock')

    with app.app_context(), file_lock(lock_path):
        engine = db.engine
        is_sqlite = engine.url.get_backend_name() == 'sqlite'
        if is_sqlite:
            # SQLite auf SMB/NFS: kein WAL
            with engine.connect() as c:
                c.execute(text('PRAGMA journal_mode=DELETE'))
                c.commit()

        with engine.connect() as conn:
            current = get_version(conn)
            tables = _tables(conn)
        latest = latest_version()
        fresh = not (tables & {'user', 'settings', 'calculation', 'printer_profile', 'printer_file'})

        if current > latest:
            logger.warning("Datenbank hat Schema-Version %s, diese Programmversion kennt nur bis %s. "
                           "Wurde auf eine ältere Version zurückgewechselt?", current, latest)

        if current < latest and not fresh:
            db_path = sqlite_path(engine)
            if db_path and os.path.exists(db_path):
                try:
                    target = backup_sqlite(db_path, os.path.join(instance_dir, 'backups'), f'v{current}')
                    logger.info("Datenbank-Backup vor Migration v%s → v%s: %s", current, latest, target)
                except Exception as e:
                    logger.critical("Backup vor der Migration fehlgeschlagen: %s", e)
                    raise MigrationError(f'Backup vor der Migration fehlgeschlagen: {e}') from e
            elif not is_sqlite:
                logger.info("Keine automatische Sicherung für %s-Datenbanken – bitte selbst sichern.",
                            engine.url.get_backend_name())

        try:
            db.create_all()
        except Exception as e:
            logger.critical("Tabellen konnten nicht angelegt werden: %s", e)
            raise MigrationError(f'create_all fehlgeschlagen: {e}') from e

        with engine.connect() as conn:
            _ensure_version_table(conn)
            conn.commit()

        for version, description, step in MIGRATIONS:
            if version <= current:
                continue
            logger.info("Migration %s: %s", version, description)
            try:
                with engine.begin() as conn:
                    step(conn)
                    _set_version(conn, version, description)
            except Exception as e:
                logger.critical("Migration %s (%s) fehlgeschlagen: %s – Start wird abgebrochen.",
                                version, description, e, exc_info=True)
                raise MigrationError(f'Migration {version} ({description}) fehlgeschlagen: {e}') from e

        if current < latest:
            logger.info("Datenbank-Schema ist jetzt auf Version %s", latest)
        return {'from': current, 'to': max(current, latest), 'fresh': fresh}
