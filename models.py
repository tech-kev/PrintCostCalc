import uuid
from datetime import datetime, timezone

from flask_login import UserMixin
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy.orm import column_property, deferred

db = SQLAlchemy()


class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)
    is_admin = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    calculations = db.relationship('Calculation', backref='user', lazy=True, cascade='all, delete-orphan')
    oidc_identities = db.relationship('OidcIdentity', backref='user', lazy=True, cascade='all, delete-orphan')


class OidcIdentity(db.Model):
    """Verknüpfung eines Kontos mit einem Login beim Identity Provider (Authentik).

    Zuordnung ausschließlich über (issuer, subject), nie über die E-Mail. issuer wird ohne
    abschließenden Schrägstrich gespeichert (utils.oidc.normalize_issuer).
    """
    __tablename__ = 'oidc_identity'
    __table_args__ = (
        db.UniqueConstraint('issuer', 'subject', name='uq_oidc_identity_issuer_subject'),
        db.UniqueConstraint('user_id', 'issuer', name='uq_oidc_identity_user_issuer'),
    )
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id', ondelete='CASCADE'), nullable=False, index=True)
    issuer = db.Column(db.String(255), nullable=False)
    subject = db.Column(db.String(255), nullable=False)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    last_login_at = db.Column(db.DateTime, nullable=True)
    # Nur bei OIDC_RP_LOGOUT: letztes ID-Token als id_token_hint fürs Abmelden bei Authentik (serverseitig)
    last_id_token = db.Column(db.Text, nullable=True)


class Settings(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    spoolman_url = db.Column(db.String(256), default='')
    default_markup = db.Column(db.Integer, default=20)
    default_vat = db.Column(db.Float, default=19.0)
    currency = db.Column(db.String(10), default='€')
    default_prep_cost_per_hour = db.Column(db.Float, default=15.0)
    default_postprocessing_cost_per_hour = db.Column(db.Float, default=15.0)
    api_key = db.Column(db.String(64), default='')
    slicer_default_user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    ftp_host = db.Column(db.String(256), default='')
    ftp_access_code = db.Column(db.String(256), default='')
    ftp_sync_enabled = db.Column(db.Boolean, default=False)
    # Diagnose-Schnittstelle (diag_routes.py): SHA-256 des Tokens, leer = aus
    diag_token_hash = db.Column(db.String(64), default='')
    diag_token_created_at = db.Column(db.DateTime, nullable=True)
    # Druckplanung
    printer_serial = db.Column(db.String(64), default='')
    mqtt_enabled = db.Column(db.Boolean, default=False)
    plan_color_sure = db.Column(db.Float, default=10.0)      # ΔE2000 bis hier: sichere Zuordnung
    plan_color_unsure = db.Column(db.Float, default=25.0)    # ΔE2000 bis hier: unsichere Zuordnung
    plan_mode = db.Column(db.String(20), default='wechsel')  # 'wechsel' | 'nacht' (= Abwesenheiten nutzen)
    # Alt (bis Migration 5): einziges Nachtfenster – ersetzt durch plan_absences
    plan_night_start = db.Column(db.String(5), default='22:00')
    plan_night_end = db.Column(db.String(5), default='07:00')
    plan_night_min_hours = db.Column(db.Float, default=6.0)
    plan_change_minutes = db.Column(db.Float, default=5.0)
    # Serien (jede Woche): [{'id', 'name': 'Nacht', 'days': [0..6] (Mo=0), 'start': '23:30', 'end': '05:00', …}],
    # alle Felder siehe utils/absences.py
    plan_absences = db.Column(db.JSON, default=lambda: [
        {'name': 'Nacht', 'days': [0, 1, 2, 3, 4, 5, 6], 'start': '23:00', 'end': '07:00'}])
    # Einmalig (z. B. ein Nachmittag unterwegs): [{'id', 'name', 'from': '2026-12-05T13:00', 'until': …,
    # 'no_change_before'}] – lokale Zeit; abgelaufene fallen nach einigen Wochen weg
    plan_absences_once = db.Column(db.JSON, default=list)
    # „Bin da“: kurzes Anwesenheitsfenster {'from': '2026-12-15T22:38', 'until': '2026-12-15T23:08'} – darin
    # gelten keine Abwesenheiten (Spulen einlegen, Druck starten), danach wieder wie eingetragen
    plan_present = db.Column(db.JSON, default=dict)
    plan_change_value_minutes = db.Column(db.Float, default=60.0)   # Leerlauf, den ein Spulenwechsel wert ist
    # Zentral festgelegte Nachfüllspulen: {"<spool_id>": <nachfüll_spool_id>} – reicht die Spule nicht,
    # kommt die Nachfüllspule dazu ins AMS (Auto-Nachfüllen) und übernimmt danach
    plan_replacements = db.Column(db.JSON, default=dict)
    # Puffer für festgelegte Nachfüllspulen (Wiegen ist ungenau): ist die Spule auf weniger als so viel
    # Gramm knapp, kommt die Nachfüllspule vorsorglich dazu ins AMS
    plan_refill_buffer_g = db.Column(db.Float, default=30.0)
    # Düsenwechsel im Planer: Zeit je Wechsel und Kosten je Wechsel in Spulenwechseln
    # (0 = Düsenwechsel anzeigen, aber Drucke nicht nach Düse bündeln)
    plan_nozzle_change_minutes = db.Column(db.Float, default=10.0)
    plan_nozzle_change_weight = db.Column(db.Float, default=3.0)
    plan_timezone = db.Column(db.String(64), default='Europe/Berlin')
    plan_ams_source = db.Column(db.String(10), default='auto')   # 'auto' (MQTT, sonst manuell) | 'manuell'


class PrinterProfile(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    is_default = db.Column(db.Boolean, default=False)
    purchase_price = db.Column(db.Float, default=0)
    investment_return_years = db.Column(db.Float, default=2)
    daily_usage_hours = db.Column(db.Float, default=6)
    repair_cost_percent = db.Column(db.Float, default=5)
    power_consumption = db.Column(db.Float, default=100)
    energy_cost_per_kwh = db.Column(db.Float, default=0.30)


class Calculation(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    uuid = db.Column(db.String(36), unique=True, default=lambda: str(uuid.uuid4()))
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc),
                           onupdate=lambda: datetime.now(timezone.utc))
    job_name = db.Column(db.String(200), default='')
    printer_profile_id = db.Column(db.Integer, db.ForeignKey('printer_profile.id'), nullable=True)

    # Print Info
    printing_time_hours = db.Column(db.Integer, default=0)
    printing_time_minutes = db.Column(db.Integer, default=0)
    filament_weight_grams = db.Column(db.Float, default=0)
    preview_image = db.Column(db.Text, nullable=True)
    preview_images = db.Column(db.JSON, default=list)

    # Filament
    filament_type = db.Column(db.String(50), default='PLA')
    filament_name = db.Column(db.String(200), default='')
    spool_price = db.Column(db.Float, default=0)
    spool_weight = db.Column(db.Float, default=1000)
    markup_percent = db.Column(db.Float, default=20)
    filament_cost = db.Column(db.Float, default=0)

    # Electricity
    electricity_enabled = db.Column(db.Boolean, default=False)
    power_consumption = db.Column(db.Float, default=0)
    energy_cost_per_kwh = db.Column(db.Float, default=0.30)
    electricity_cost = db.Column(db.Float, default=0)

    # Labor
    labor_enabled = db.Column(db.Boolean, default=False)
    prep_time_minutes = db.Column(db.Float, default=0)
    prep_cost_per_hour = db.Column(db.Float, default=15)
    postprocessing_time_minutes = db.Column(db.Float, default=0)
    postprocessing_cost_per_hour = db.Column(db.Float, default=15)
    labor_cost = db.Column(db.Float, default=0)

    # Machine
    machine_enabled = db.Column(db.Boolean, default=False)
    machine_purchase_price = db.Column(db.Float, default=0)
    machine_return_years = db.Column(db.Float, default=2)
    machine_daily_hours = db.Column(db.Float, default=6)
    machine_repair_percent = db.Column(db.Float, default=5)
    machine_cost = db.Column(db.Float, default=0)

    # Multiple filaments: [{name, spool_price, spool_weight, grams_used, filament_type, location}]
    filaments = db.Column(db.JSON, default=list)

    # Other costs
    other_costs = db.Column(db.JSON, default=list)

    # Final
    vat_percent = db.Column(db.Float, default=19)
    total_price = db.Column(db.Float, default=0)
    final_price_override = db.Column(db.Float, nullable=True)

    # Status: 'pending' (from slicer) or 'confirmed' (normal)
    status = db.Column(db.String(20), default='confirmed', nullable=False)

    # Aus einem Druckplanungs-Projekt erstellt (lose Verknüpfung; Projekt löschen → NULL)
    plan_project_id = db.Column(db.Integer, db.ForeignKey('plan_project.id'), nullable=True)

    printer_profile = db.relationship('PrinterProfile', backref='calculations')
    plan_project = db.relationship('PlanProject', backref='calculations')


class PrinterFile(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    filename = db.Column(db.String(500), unique=True, nullable=False)
    first_seen_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    processed = db.Column(db.Boolean, default=False)
    calculation_id = db.Column(db.Integer, db.ForeignKey('calculation.id'), nullable=True)
    file_size = db.Column(db.Integer, nullable=True)
    modified_at = db.Column(db.DateTime, nullable=True)
    # Parsed metadata for display
    preview_image = db.Column(db.Text, nullable=True)
    preview_images = db.Column(db.JSON, default=list)
    printing_time_hours = db.Column(db.Integer, default=0)
    printing_time_minutes = db.Column(db.Integer, default=0)
    filament_weight_grams = db.Column(db.Float, default=0)
    filament_type = db.Column(db.String(50), default='')

    calculation = db.relationship('Calculation', backref='printer_file')


class WorkerState(db.Model):
    """Zustand des Hintergrund-Workers (eine Zeile, id=1).

    Liegt in der DB, weil die Weboberfläche in einem anderen Prozess laufen kann
    als der Worker (Installer: printcostcalc.service + printsync.service).
    """
    __tablename__ = 'worker_state'
    id = db.Column(db.Integer, primary_key=True)
    pid = db.Column(db.Integer, nullable=True)
    hostname = db.Column(db.String(255), default='')
    process_name = db.Column(db.String(64), default='')
    started_at = db.Column(db.DateTime, nullable=True)
    heartbeat_at = db.Column(db.DateTime, nullable=True)
    last_sync_at = db.Column(db.DateTime, nullable=True)
    last_sync_result = db.Column(db.String(500), default='')
    last_error = db.Column(db.Text, default='')
    last_error_at = db.Column(db.DateTime, nullable=True)
    sync_requested_at = db.Column(db.DateTime, nullable=True)
    sync_started_at = db.Column(db.DateTime, nullable=True)
    # Fehlschläge in Folge (0 = letzter Sync ok), Meldung des letzten Fehlschlags, nächster automatischer Sync
    sync_failures = db.Column(db.Integer, default=0)
    sync_error = db.Column(db.Text, default='')
    next_sync_at = db.Column(db.DateTime, nullable=True)
    # MQTT (Druckerüberwachung)
    mqtt_status = db.Column(db.String(32), default='aus')
    mqtt_error = db.Column(db.Text, default='')
    mqtt_connected_since = db.Column(db.DateTime, nullable=True)
    mqtt_last_message_at = db.Column(db.DateTime, nullable=True)
    mqtt_next_retry_at = db.Column(db.DateTime, nullable=True)
    printer_state = db.Column(db.JSON, default=dict)


# ── Druckplanung ────────────────────────────────────────────────────────
# Eigenständiges Modul; einzige Verbindung zur Kostenkalkulation: Calculation.plan_project_id.
# Daten gelten global (nicht pro Benutzer).

PLAN_PRIORITIES = ('niedrigst', 'niedrig', 'normal', 'hoch', 'dringend')
PLATE_STATUSES = ('offen', 'druckt', 'gedruckt', 'abgebrochen')
MATCH_STATES = ('auto_sicher', 'auto_unsicher', 'vorschlag', 'manuell', 'keine')


class PlanProject(db.Model):
    """Ordner für Druckdateien. Status/Fortschritt werden berechnet."""
    __tablename__ = 'plan_project'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text, default='')
    priority = db.Column(db.String(10), default='normal', nullable=False)
    sort_order = db.Column(db.Integer, default=0, nullable=False)
    archived = db.Column(db.Boolean, default=False, nullable=False)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))

    files = db.relationship('PlanFile', backref='project', lazy=True)


class PlanFile(db.Model):
    """Druckdatei im Planer, 1:1 zu PrinterFile."""
    __tablename__ = 'plan_file'
    id = db.Column(db.Integer, primary_key=True)
    printer_file_id = db.Column(db.Integer, db.ForeignKey('printer_file.id'), unique=True, nullable=False)
    project_id = db.Column(db.Integer, db.ForeignKey('plan_project.id'), nullable=True)
    priority = db.Column(db.String(10), nullable=True)          # None = Projekt-Priorität
    # Manuell ausgeblendet (z. B. Kalibrierdateien). Gedruckte Dateien werden NICHT mehr automatisch archiviert.
    archived = db.Column(db.Boolean, default=False, nullable=False)
    on_printer = db.Column(db.Boolean, default=True, nullable=False)
    needs_reparse = db.Column(db.Boolean, default=False, nullable=False)
    parse_error = db.Column(db.Text, default='')
    parse_attempts = db.Column(db.Integer, default=0, server_default='0', nullable=False)
    sort_order = db.Column(db.Integer, default=0, nullable=False)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    parsed_at = db.Column(db.DateTime, nullable=True)
    # Weitere Namen, unter denen der Drucker diese Datei meldet: {'file': [aus der 3MF], 'learned': [zugeordnet]}
    name_aliases = db.Column(db.JSON, default=dict)

    printer_file = db.relationship('PrinterFile', backref=db.backref('plan_file', uselist=False))
    plates = db.relationship('PlanPlate', backref='file', lazy=True, cascade='all, delete-orphan',
                             order_by='PlanPlate.plate_index')


class PlanPlate(db.Model):
    __tablename__ = 'plan_plate'
    id = db.Column(db.Integer, primary_key=True)
    file_id = db.Column(db.Integer, db.ForeignKey('plan_file.id'), nullable=False)
    plate_index = db.Column(db.Integer, nullable=False)
    print_seconds = db.Column(db.Integer, default=0, nullable=False)
    weight_g = db.Column(db.Float, default=0, nullable=False)
    # Base64-PNG; wird erst beim Zugriff geladen (Listen mit hunderten Plates bleiben klein)
    preview_image = deferred(db.Column(db.Text, nullable=True))
    status = db.Column(db.String(12), default='offen', nullable=False)
    started_at = db.Column(db.DateTime, nullable=True)
    printed_at = db.Column(db.DateTime, nullable=True)
    status_changed_at = db.Column(db.DateTime, nullable=True)
    note = db.Column(db.Text, default='')                                   # Kommentar (u. a. in der Handy-Ansicht)
    quantity = db.Column(db.Integer, default=1, server_default='1', nullable=False)        # so oft drucken
    printed_count = db.Column(db.Integer, default=0, server_default='0', nullable=False)   # davon gut gedruckt
    scrap_count = db.Column(db.Integer, default=0, server_default='0', nullable=False)     # Ausschuss (Info)
    # Düse(n), für die geslicet wurde: [{'diameter': '0.4', 'flow': 'standard'|'high_flow'|None}]
    # (leer = Datei enthält keine Angabe; nur zur Anzeige, der Planer nutzt das nicht)
    nozzles = db.Column(db.JSON, nullable=True)

    filaments = db.relationship('PlanPlateFilament', backref='plate', lazy=True,
                                cascade='all, delete-orphan', order_by='PlanPlateFilament.slicer_filament_id')
    __table_args__ = (db.UniqueConstraint('file_id', 'plate_index', name='uq_plan_plate_file_index'),)


# Ob eine Vorschau existiert – per SQL, ohne das Bild selbst zu laden
PlanPlate.has_preview = column_property(PlanPlate.__table__.c.preview_image.isnot(None))


class PlanPlateFilament(db.Model):
    __tablename__ = 'plan_plate_filament'
    id = db.Column(db.Integer, primary_key=True)
    plate_id = db.Column(db.Integer, db.ForeignKey('plan_plate.id'), nullable=False)
    slicer_filament_id = db.Column(db.Integer, default=1, nullable=False)
    material = db.Column(db.String(50), default='')
    color = db.Column(db.String(6), default='')          # RRGGBB
    used_g = db.Column(db.Float, default=0)
    used_m = db.Column(db.Float, default=0)
    tray_info_idx = db.Column(db.String(32), default='')
    # Zuordnung zur Spule
    spool_location = db.Column(db.String(64), default='')
    spoolman_spool_id = db.Column(db.Integer, nullable=True)
    # Veraltet (nur Migration 6/7): Zweitspule pro Filament – jetzt zentral in Settings.plan_replacements
    backup_spool_id = db.Column(db.Integer, nullable=True)
    match_state = db.Column(db.String(16), default='keine', nullable=False)
    match_delta_e = db.Column(db.Float, nullable=True)
    suggestions = db.Column(db.JSON, default=list)        # [{spool_id, location, delta_e}]
    snapshot_assign = db.Column(db.JSON, nullable=True)
    snapshot_start = db.Column(db.JSON, nullable=True)


class PlanQueue(db.Model):
    """Gespeicherter Plan (aktuell genau einer, id=1)."""
    __tablename__ = 'plan_queue'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), default='Plan')
    updated_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    # Abgehakte Punkte der Handy-Ansicht: {'spool': [Ressourcen-Schlüssel], 'todo': [Schritt-Schlüssel]}
    checks = db.Column(db.JSON, default=dict)
    # Stand der letzten Berechnung (AMS, Reihenfolge, Plan-Einträge, laufende Drucke) – während Spulen
    # gewechselt werden, bleibt der Plan darauf eingefroren
    plan_state = db.Column(db.JSON, nullable=True)
    entries = db.relationship('PlanQueueEntry', backref='queue', lazy=True, cascade='all, delete-orphan',
                              order_by='PlanQueueEntry.position')


class PlanQueueEntry(db.Model):
    """Ein Druck im Plan. Plates mit Anzahl > 1 haben einen Eintrag pro Exemplar."""
    __tablename__ = 'plan_queue_entry'
    id = db.Column(db.Integer, primary_key=True)
    queue_id = db.Column(db.Integer, db.ForeignKey('plan_queue.id'), nullable=False)
    plate_id = db.Column(db.Integer, db.ForeignKey('plan_plate.id'), nullable=False)
    position = db.Column(db.Integer, default=0, nullable=False)
    pin_position = db.Column(db.Integer, nullable=True)      # fest an Position (1-basiert), None = frei
    skipped = db.Column(db.Boolean, default=False, server_default='0', nullable=False)   # übersprungen/geparkt
    planned_start = db.Column(db.DateTime, nullable=True)    # lokale Zeit, letzte Planberechnung
    planned_end = db.Column(db.DateTime, nullable=True)
    # Zuletzt berechneter Schritt (solange Schritt 1) – die Handy-Ansicht zeigt ihn weiter, während er druckt
    snapshot = db.Column(db.JSON, nullable=True)
    added_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))

    plate = db.relationship('PlanPlate')


class PlanAmsSlot(db.Model):
    """Manuell gesetzter AMS-Inhalt (Slots 0–3), falls keine MQTT-Daten vorliegen."""
    __tablename__ = 'plan_ams_slot'
    id = db.Column(db.Integer, primary_key=True)
    slot = db.Column(db.Integer, unique=True, nullable=False)
    state = db.Column(db.String(10), default='leer', nullable=False)   # leer | belegt
    material = db.Column(db.String(50), default='')
    color = db.Column(db.String(6), default='')
    spoolman_spool_id = db.Column(db.Integer, nullable=True)
    # Mit MQTT: von Hand zugeordnete Spule, gültig solange der Slot dasselbe meldet (Fingerabdruck)
    mqtt_spool_id = db.Column(db.Integer, nullable=True)
    mqtt_fp = db.Column(db.String(200), nullable=True)
    updated_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))


class PlanPrintEvent(db.Model):
    """Protokoll der Druckerüberwachung (Start/Ende/Abbruch/nicht zuordenbar)."""
    __tablename__ = 'plan_print_event'
    id = db.Column(db.Integer, primary_key=True)
    at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    kind = db.Column(db.String(16), nullable=False)    # start | finish | failed | unmatched
    subtask_name = db.Column(db.String(500), default='')
    gcode_file = db.Column(db.String(500), default='')
    plate_id = db.Column(db.Integer, db.ForeignKey('plan_plate.id'), nullable=True)
    message = db.Column(db.Text, default='')
    dismissed = db.Column(db.Boolean, default=False, server_default='0', nullable=False)  # Hinweis erledigt
