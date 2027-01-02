"""Druckerüberwachung per lokalem MQTT (Bambu Lab), nur lesend.

Verbindung (Quellen: ha-bambulab/pybambu bambu_client.py, OpenBambuAPI mqtt.md):
  * Host = Drucker-IP (aus den FTP-Einstellungen), Port 8883, TLS
  * Benutzer "bblp", Passwort = LAN-Zugriffscode
  * Abo:      device/<seriennummer>/report
  * Anfrage:  device/<seriennummer>/request – hier AUSSCHLIESSLICH einmal "pushall" nach dem Connect.
              Es werden keine Steuerbefehle gesendet.
  * TLS max. 1.2: Die P2S-Firmware 01.02.00.00 antwortet nicht auf ein TLS-1.3-ClientHello
    (Kommentar in pybambu create_local_ssl_context / create_insecure_ssl_context).

Ausgewertete Felder (alle unter "print"), Namen geprüft gegen pybambu models.py
(PrintJob.print_update, AMSList.print_update, AMSTray.print_update) und OpenBambuAPI mqtt.md:
  gcode_state, subtask_name, gcode_file, mc_percent, mc_remaining_time, plate_idx,
  ams.ams[].id, ams.ams[].tray[].{id, tray_type, tray_color (RRGGBBAA), tray_info_idx,
  tray_sub_brands, tray_uuid, cols}, ams.tray_exist_bits,
  device.nozzle.info[].{id, diameter, type} bzw. nozzle_diameter, nozzle_type, flag3 (Info.info_update).
P1/P2/A1-Drucker senden nur geänderte Werte → Berichte werden in einen Gesamtzustand
gemergt (Listen mit "id" werden pro id zusammengeführt, wie in pybambu).
"""
import json
import logging
import re
import ssl
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

from utils.nozzle import flow_from_flag3, flow_from_type_code, norm_diameter

logger = logging.getLogger(__name__)

PORT = 8883
BACKOFF_MIN = 5.0
BACKOFF_MAX = 300.0
PUSHALL = {'pushing': {'sequence_id': '0', 'command': 'pushall', 'version': 1, 'push_target': 1}}
ACTIVE_STATES = ('RUNNING', 'PAUSE', 'PREPARE')


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ── Reine Auswertung (ohne Netzwerk, gut testbar) ─────────────────────────

def merge_report(state, report):
    """Inkrementellen Bericht in den Gesamtzustand mergen (in place, gibt state zurück)."""
    for key, value in report.items():
        cur = state.get(key)
        if isinstance(value, dict) and isinstance(cur, dict):
            merge_report(cur, value)
        elif (isinstance(value, list) and isinstance(cur, list) and value
              and all(isinstance(v, dict) and 'id' in v for v in value)
              and all(isinstance(c, dict) and 'id' in c for c in cur)):
            by_id = {str(c['id']): c for c in cur}
            for v in value:
                old = by_id.get(str(v['id']))
                if old is None:
                    cur.append(v)
                    by_id[str(v['id'])] = v
                else:
                    merge_report(old, v)
        else:
            state[key] = value
    return state


_PLATE_RE = re.compile(r'Metadata/plate_(\d+)\.gcode', re.IGNORECASE)
_SUFFIX_PLATE_RE = re.compile(r'[_ ]plate[_ ]?(\d+)$', re.IGNORECASE)


def plate_from_gcode_file(gcode_file):
    m = _PLATE_RE.search(gcode_file or '')
    return int(m.group(1)) if m else None


def extract_job(state):
    p = state.get('print') or {}
    job = {
        'gcode_state': p.get('gcode_state') or '',
        'subtask_name': (p.get('subtask_name') or '').strip(),
        'gcode_file': p.get('gcode_file') or '',
        'mc_percent': p.get('mc_percent'),
        'mc_remaining_time': p.get('mc_remaining_time'),
        'plate_idx': p.get('plate_idx'),
    }
    job['plate_index'] = plate_from_gcode_file(job['gcode_file'])
    return job


def extract_nozzle(state):
    """Eingebaute Düse: {'diameter': '0.4', 'flow': 'standard'|'high_flow'|None, 'type': 'HS01'} oder None.

    Neuere Firmware (P2S, H2, X1C) meldet print.device.nozzle.info = [{'id': 0, 'diameter': 0.4, 'type': 'HS01'}],
    ältere nur print.nozzle_diameter und print.nozzle_type ('hardened_steel' – ohne Flussart). Ohne brauchbaren
    Durchmesser (fehlt, 0 – z. B. während die Düse gewechselt wird) gibt es None."""
    p = state.get('print') or {}
    nozzle = (p.get('device') or {}).get('nozzle')
    info = nozzle.get('info') if isinstance(nozzle, dict) else None
    entries = [e for e in info if isinstance(e, dict)] if isinstance(info, list) else []
    # Düse 0 zuerst (bei Druckern mit zwei Düsen die rechte), sonst die erste brauchbare
    entries.sort(key=lambda e: str(e.get('id')) != '0')
    candidates = [(e.get('diameter'), e.get('type'), False) for e in entries]
    candidates.append((p.get('nozzle_diameter'), p.get('nozzle_type'), True))
    for diameter, code, legacy in candidates:
        d = norm_diameter(diameter)
        if d is None:
            continue
        code = code.strip() if isinstance(code, str) else ''
        flow = flow_from_type_code(code)
        if flow is None and legacy:
            # P1/A1 melden nur das Material – die Flussart steht dann in flag3 (wie in Bambu Studio)
            flow = flow_from_flag3(p.get('flag3'))
        return {'diameter': d, 'flow': flow, 'type': code}
    return None


def _norm_color(c):
    c = (c or '').strip().lstrip('#').upper()
    if len(c) == 8:
        c = c[:6]
    return c if re.fullmatch(r'[0-9A-F]{6}', c) else ''


def extract_ams(state, unit=0):
    """Slots 0–3 der AMS-Einheit `unit`: Material, Farbe, leer/belegt, Filament-ID."""
    ams = ((state.get('print') or {}).get('ams')) or {}
    units = ams.get('ams') or []
    target = next((u for u in units if str(u.get('id')) == str(unit)), None)
    if target is None:
        return None
    bits = None
    if ams.get('tray_exist_bits') not in (None, ''):
        try:
            bits = int(str(ams['tray_exist_bits']), 16)
        except ValueError:
            bits = None
    trays = {str(t.get('id')): t for t in target.get('tray') or [] if isinstance(t, dict)}
    out = []
    for slot in range(4):
        t = trays.get(str(slot), {})
        material = (t.get('tray_type') or '').strip()
        idx = t.get('tray_info_idx') or ''
        if bits is not None:
            empty = not bool((bits >> (unit * 4 + slot)) & 1)
        else:
            empty = not (idx or (material and material != 'Empty'))
        cols = [_norm_color(c) for c in (t.get('cols') or []) if _norm_color(c)]
        out.append({
            'slot': slot,
            'empty': empty,
            'material': '' if empty else material.upper(),
            'color': '' if empty else _norm_color(t.get('tray_color')),
            'colors': [] if empty else cols,
            'tray_info_idx': '' if empty else idx,
            'name': '' if empty else (t.get('tray_sub_brands') or ''),
            # RFID-Spulen (Bambu) haben eine eindeutige UUID, sonst nur Nullen
            'uuid': '' if empty or not (t.get('tray_uuid') or '').strip('0') else t.get('tray_uuid'),
        })
    return out


def normalize_name(name):
    """Datei-/Auftragsname vergleichbar machen: ohne Pfad, Endung und "_plate_N"."""
    n = (name or '').strip().rsplit('/', 1)[-1].strip()
    n = re.sub(r'\.(gcode\.3mf|3mf|gcode)$', '', n, flags=re.IGNORECASE).strip()
    n = _SUFFIX_PLATE_RE.sub('', n).strip()
    return n.casefold()


def match_subtask(subtask_name, gcode_file, candidates, remaining_s=None, durations=None):
    """Laufenden Druck einer Planer-Datei zuordnen.

    candidates: [(plan_file_id, dateiname, [plate_indices], aktiv: bool[, [weitere namen]])]
      Weitere Namen: Projekttitel/Plate-/Objektnamen aus der 3MF und gelernte Auftragsnamen –
      der Drucker meldet als subtask_name oft den Projektnamen, nicht den Dateinamen.
    remaining_s/durations: Notlösung ohne passenden Namen – Druckdauer der Plates im Plan
      [(plan_file_id, plate_index, sekunden)]; eindeutig passende Datei wird genommen.
    Rückgabe: (plan_file_id | None, plate_index | None, grund)
    """
    key = normalize_name(subtask_name)
    gkey = '' if _PLATE_RE.search(gcode_file or '') else normalize_name(gcode_file)
    hits = []
    if key or gkey:
        hits = [c for c in candidates if normalize_name(c[1]) in (key, gkey) and normalize_name(c[1])]
        if not hits:
            hits = [c for c in candidates
                    if any(normalize_name(n) in (key, gkey) for n in (c[4] if len(c) > 4 else ()) if normalize_name(n))]
    plate = plate_from_gcode_file(gcode_file)
    if plate is None:
        m = _SUFFIX_PLATE_RE.search(re.sub(r'\.(gcode\.3mf|3mf|gcode)$', '', (subtask_name or '').strip(),
                                           flags=re.IGNORECASE))
        plate = int(m.group(1)) if m else None
    name_hits = hits
    if plate is not None and hits:
        # Mehrere Dateien zum selben Projektnamen (z. B. je Plate eine): nur die mit dieser Plate.
        # Hat keine sie, entscheidet notfalls die Druckdauer.
        hits = [c for c in hits if plate in c[2]]
    by_time = ''
    if not hits and remaining_s and durations:
        tol = max(180, remaining_s * 0.03)
        close = [(fid, idx) for fid, idx, secs in durations
                 if abs((secs or 0) - remaining_s) <= tol and (plate is None or idx == plate)]
        fids = {fid for fid, _ in close}
        if len(fids) == 1:
            hits = [c for c in candidates if c[0] in fids]
            if plate is None and len({idx for _, idx in close}) == 1:
                plate = close[0][1]
            by_time = 'über die Druckdauer zugeordnet'
    if not hits:
        hits = name_hits
    if not hits:
        if not key:
            return None, None, 'kein Auftragsname (subtask_name) gemeldet'
        return None, None, f'keine Datei passt zu „{subtask_name}“'
    if len(hits) > 1 and durations is not None and not by_time:
        # Mehrere Dateien zum selben Namen (gleiches Bambu-Projekt): nur Plates, die noch im Plan stehen,
        # dann die passende Dauer; sonst lieber nicht raten (später mit Restzeit erneut)
        planned = {(fid, idx): secs for fid, idx, secs in durations}
        idxs = lambda c: [plate] if plate is not None else c[2]  # noqa: E731
        hits = [c for c in hits if any((c[0], i) in planned for i in idxs(c))] or hits
        if len(hits) > 1 and remaining_s:
            tol = max(180, remaining_s * 0.03)
            close = [c for c in hits if any(abs((planned.get((c[0], i)) or -1e9) - remaining_s) <= tol
                                            for i in idxs(c))]
            hits = close or hits
            if len(close) == 1:
                by_time = 'über die Druckdauer zugeordnet'
        if len(hits) > 1:
            return None, None, f'mehrere Dateien passen zu „{subtask_name}“ – Dauer noch unbekannt'
    hits.sort(key=lambda c: (not c[3], -c[0]))
    fid, plates = hits[0][0], hits[0][2]
    if plate is None and len(plates) == 1:
        plate = plates[0]
    if plate is None:
        return fid, None, 'Plate unbekannt (gcode_file ohne Metadata/plate_N.gcode)'
    if plate not in plates:
        return fid, None, f'Plate {plate} ist in der Datei nicht geslicet'
    return fid, plate, by_time


def transition(prev, job, fresh=False):
    """Statusübergang bestimmen.

    prev: {'key': [subtask, gcode_file], 'state': 'RUNNING'} oder None (noch nie gesehen)
    fresh: erster vollständiger Bericht nach einem Verbindungsaufbau
    Rückgabe: Ereignis 'start' | 'finish' | 'failed' | None
    Ein FINISH/FAILED, der schon beim ersten Kontakt anliegt, löst nichts aus – er kann von
    einem Druck stammen, der lange vor dem Start dieses Programms lief.
    Beim Start eines neuen Drucks meldet der Drucker zuerst den neuen Namen und erst Sekunden später
    PREPARE – dazwischen steht noch das FINISH/FAILED des vorigen Drucks. Ein Ende mit neuem Namen zählt
    deshalb nur direkt nach einem Verbindungsaufbau.
    """
    state = job.get('gcode_state') or ''
    key = [job.get('subtask_name') or '', job.get('gcode_file') or '']
    if not state:
        return None
    if prev is None:
        return 'start' if state == 'RUNNING' else None
    same = prev.get('key') == key
    pstate = prev.get('state')
    if state == 'RUNNING':
        return 'start' if (not same or pstate not in ('RUNNING', 'PAUSE')) else None
    if state in ('FINISH', 'FAILED'):
        # gleicher Auftrag: nur nach einem beobachteten aktiven Zustand (nur der Name zählt – manche Drucker
        # leeren gcode_file mit dem Ende);
        # anderer Auftrag: lief komplett, während keine Verbindung bestand
        same_name = (prev.get('key') or [None])[0] == key[0]
        if (same_name and pstate in ACTIVE_STATES) or (fresh and not same and key[0]):
            return 'finish' if state == 'FINISH' else 'failed'
        return None
    if state == 'IDLE' and same and pstate in ('RUNNING', 'PAUSE'):
        # Abbruch ohne FAILED (je nach Firmware)
        return 'failed'
    return None


def tls_context():
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    # Zertifikatsprüfung wie beim FTP-Zugriff abgeschaltet: Der Drucker nutzt ein selbst
    # signiertes Zertifikat (Bambu-CA), dessen Name nicht zur IP passt.
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    # Maximal TLS 1.2 – die P2S-Firmware antwortet nicht auf TLS 1.3 (siehe pybambu).
    ctx.maximum_version = ssl.TLSVersion.TLSv1_2
    return ctx


# ── Anwendung der Ereignisse auf die Datenbank ───────────────────────────

def _candidates():
    from models import PlanFile
    out = []
    for pf in PlanFile.query.all():
        aliases = pf.name_aliases or {}
        out.append((pf.id, pf.printer_file.filename, [p.plate_index for p in pf.plates],
                    pf.on_printer and not pf.archived, (aliases.get('learned') or []) + (aliases.get('file') or [])))
    return out


def _planned_durations():
    """Druckdauer der Plates, die im Plan stehen: [(plan_file_id, plate_index, sekunden)]."""
    from models import PlanPlate, PlanQueueEntry
    plates = (PlanPlate.query.join(PlanQueueEntry, PlanQueueEntry.plate_id == PlanPlate.id)
              .filter(PlanPlate.status != 'gedruckt').distinct().all())
    return [(p.file_id, p.plate_index, p.print_seconds) for p in plates]


def job_total_seconds(job):
    """Gesamtdauer des laufenden Drucks aus Restzeit und Fortschritt (für die Zuordnung über die Dauer)."""
    try:
        remaining = int(job.get('mc_remaining_time') or 0) * 60
        percent = int(job.get('mc_percent') or 0)
    except (TypeError, ValueError):
        return None
    if remaining <= 0 or percent >= 95:
        return None
    return remaining / (1 - percent / 100)


def match_job(job, with_duration=True):
    """(plate | None, grund) für einen gemeldeten Druck."""
    from models import PlanPlate
    total = job_total_seconds(job) if with_duration else None
    fid, plate_index, reason = match_subtask(job.get('subtask_name'), job.get('gcode_file'), _candidates(),
                                             remaining_s=total, durations=_planned_durations())
    plate = None
    if fid is not None and plate_index is not None:
        plate = PlanPlate.query.filter_by(file_id=fid, plate_index=plate_index).first()
    return plate, reason


def adopt_running_job(job):
    """Laufender Druck ohne Zuordnung (z. B. beim Start nicht zuordenbar, oder vor einem Neustart):
    von Hand zugeordnet → übernehmen; jetzt zuordenbar und nichts anderes druckt → als Start nachholen.
    Gibt die plate_id zurück oder None."""
    from models import PlanPlate, PlanPrintEvent, db
    from utils import plan_store as store

    def resolved(plate_id):
        # Hinweis "nicht zuordenbar" für diesen Auftrag erledigt
        for e in PlanPrintEvent.query.filter(PlanPrintEvent.kind == 'unmatched', PlanPrintEvent.dismissed.is_(False),
                                             PlanPrintEvent.subtask_name == (job.get('subtask_name') or '')).all():
            e.dismissed = True
        db.session.commit()
        return plate_id

    printing = PlanPlate.query.filter_by(status='druckt').all()
    plate, _ = match_job(job, with_duration=True)
    if plate is None:
        if len(printing) == 1:
            # Von Hand als "druckt" markiert (z. B. "Gestartet") → der laufende Auftrag ist diese Plate;
            # Namen merken, damit Druckende und künftige Drucke sicher zugeordnet werden
            store.learn_alias(printing[0].file, job.get('subtask_name'))
            return resolved(printing[0].id)
        return None
    if plate.status == 'druckt':
        return resolved(plate.id)
    if not store.plate_is_open(plate) or printing:
        return None
    pid = apply_event('start', job)
    return resolved(pid) if pid else None


def apply_event(event, job, spools=None, ams=None):
    """Plate-Status anhand eines Ereignisses setzen (im App-Kontext). Gibt plate_id zurück."""
    from models import PlanPlate, PlanPrintEvent, db
    from utils import plan_store as store
    from utils.spoolman import get_spools_cached, spool_snapshot

    plate, reason = match_job(job, with_duration=(event == 'start'))
    if plate is None and event in ('finish', 'failed'):
        # Ende ohne passenden Namen: es kann nur die Plate sein, die gerade als "druckt" gilt
        printing = PlanPlate.query.filter_by(status='druckt').all()
        if len(printing) == 1:
            plate, reason = printing[0], 'einzige laufende Plate'
    if plate is not None and reason and job.get('subtask_name'):
        # Über Dauer/Status gefunden → Namen merken, damit das Druckende sicher zugeordnet wird
        store.learn_alias(plate.file, job.get('subtask_name'))
    if plate is None:
        msg = reason or 'Plate nicht gefunden'
        logger.warning("Druck nicht zuordenbar (%s): subtask_name=%r gcode_file=%r – %s",
                       event, job.get('subtask_name'), job.get('gcode_file'), msg)
        names = f"{job.get('subtask_name') or ''} {job.get('gcode_file') or ''}"
        db.session.add(PlanPrintEvent(kind='unmatched', subtask_name=job.get('subtask_name') or '',
                                      gcode_file=job.get('gcode_file') or '', message=f'{event}: {msg}',
                                      # interne Kalibrierdrucke des Druckers sind kein Problem
                                      dismissed='auto_cali' in names))
        db.session.commit()
        return None

    now = utcnow()
    if event == 'start':
        store.set_plate_status(plate, 'druckt', now)
        if spools is None:
            s = store.settings()
            spools, _ = get_spools_cached(s.spoolman_url, max_age=0) if s.spoolman_url else ([], None)
        by_id = {sp['id']: sp for sp in spools or []}
        for f in plate.filaments:
            if f.spoolman_spool_id and f.spoolman_spool_id in by_id:
                f.snapshot_start = spool_snapshot(by_id[f.spoolman_spool_id])
        if ams:
            # Spulen ordnet allein der Nutzer den Slots zu – hier wird nur festgehalten, was beim Start laut seiner
            # Zuordnung drin ist (z. B. geplanten Wechsel ausgelassen) – für "AMS vorher" am laufenden Druck
            store.record_ams_start(plate, store.mqtt_ams_keys(ams))
    elif event == 'finish':
        store.set_plate_status(plate, 'gedruckt', now)
    elif event == 'failed':
        store.set_plate_status(plate, 'abgebrochen', now)
    db.session.add(PlanPrintEvent(kind=event, subtask_name=job.get('subtask_name') or '',
                                  gcode_file=job.get('gcode_file') or '', plate_id=plate.id,
                                  message=f'Plate {plate.plate_index} von {plate.file.printer_file.filename}'
                                          + (f' ({reason})' if reason else '')))
    store.get_queue().updated_at = now
    db.session.commit()
    logger.info("Druckerüberwachung: %s → Plate %s (%s)", event, plate.id, plate.status)
    return plate.id


# ── Verbindung ───────────────────────────────────────────────────────────

_UNSET = object()


class MqttService:
    """Hält die MQTT-Verbindung im Worker-Prozess. tick() wird regelmäßig vom Worker aufgerufen."""

    def __init__(self, app, backoff_min=BACKOFF_MIN, backoff_max=BACKOFF_MAX, port=PORT,
                 tls_factory=tls_context, write_interval=5.0):
        self.app = app
        self.backoff_min = backoff_min
        self.backoff_max = backoff_max
        self.port = port
        self.tls_factory = tls_factory
        self.write_interval = write_interval
        self._config = _UNSET      # erster tick() schreibt den Status immer (alter Stand in der DB)
        self._thread = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self.state = {}
        self.tracker = None
        self._fresh = True          # noch kein vollständiger Bericht seit dem Verbindungsaufbau
        self._job_stamp = None
        self._last_write = 0.0
        self._ams_stamp = None
        self._nozzle_stamp = None
        self.connect_count = 0
        self.pushall_sent = 0
        self.attempts = []          # Zeitpunkte der Verbindungsversuche (Diagnose/Tests)

    # Konfiguration aus den Settings
    def _read_config(self):
        from models import Settings
        with self.app.app_context():
            s = Settings.query.first()
            if not s or not s.mqtt_enabled:
                return None
            return (s.ftp_host or '', s.ftp_access_code or '', (s.printer_serial or '').strip())

    def tick(self):
        cfg = self._read_config()
        if cfg == self._config and (cfg is None or (self._thread and self._thread.is_alive())):
            return
        self.stop()
        self._config = cfg
        if cfg is None:
            self._status('aus', '')
            return
        host, code, serial = cfg
        if not host or not code or not serial:
            self._status('nicht konfiguriert', 'IP-Adresse, Zugriffscode oder Seriennummer fehlen.')
            return
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(host, code, serial, self._stop),
                                        daemon=True, name='pcc-mqtt')
        self._thread.start()

    def stop(self):
        self._stop.set()
        t = self._thread
        if t and t.is_alive() and t is not threading.current_thread():
            t.join(10)
        self._thread = None

    # DB-Status
    def _status(self, status, error=None, **extra):
        from utils.worker import update_state
        fields = {'mqtt_status': status}
        if error is not None:
            fields['mqtt_error'] = (error or '')[:1000]
        fields.update(extra)
        update_state(self.app, **fields)

    def _load_tracker(self):
        from utils.worker import get_state
        with self.app.app_context():
            ps = get_state().printer_state or {}
            return ps.get('tracker')

    def _run(self, host, code, serial, stop):
        import paho.mqtt.client as mqtt

        self.tracker = self._load_tracker()
        backoff = self.backoff_min
        while not stop.is_set():
            flags = {'connected': False, 'refused': None, 'messages': 0, 'error': None}
            self.attempts.append(time.monotonic())
            self._status('verbinde', '', mqtt_next_retry_at=None)
            client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                                 client_id=f'printcostcalc-{uuid.uuid4().hex[:8]}', protocol=mqtt.MQTTv311)
            client.username_pw_set('bblp', code)
            client.tls_set_context(self.tls_factory())

            def on_connect(c, userdata, flags_, reason_code, properties=None):
                if reason_code.is_failure:
                    flags['refused'] = str(reason_code)
                    return
                flags['connected'] = True
                self._fresh = True
                self.connect_count += 1
                c.subscribe(f'device/{serial}/report')
                # Einzige Anfrage an den Drucker: vollständigen Status anfordern.
                c.publish(f'device/{serial}/request', json.dumps(PUSHALL))
                self.pushall_sent += 1
                self._status('verbunden', '', mqtt_connected_since=utcnow())
                logger.info("MQTT verbunden mit %s:%s", host, self.port)

            def on_message(c, userdata, msg):
                flags['messages'] += 1
                try:
                    payload = json.loads(msg.payload.decode('utf-8', errors='replace'))
                except ValueError:
                    return
                if isinstance(payload, dict):
                    self.handle_report(payload)

            def on_disconnect(c, userdata, flags_, reason_code, properties=None):
                if reason_code is not None and getattr(reason_code, 'is_failure', False):
                    flags['error'] = str(reason_code)

            client.on_connect = on_connect
            client.on_message = on_message
            client.on_disconnect = on_disconnect
            try:
                client.connect(host, self.port, keepalive=30)
                while not stop.is_set():
                    rc = client.loop(timeout=1.0)
                    if flags['refused'] or rc != mqtt.MQTT_ERR_SUCCESS:
                        if not flags['error'] and rc != mqtt.MQTT_ERR_SUCCESS:
                            flags['error'] = mqtt.error_string(rc)
                        break
            except Exception as e:
                flags['error'] = f'{type(e).__name__}: {e}'
            finally:
                try:
                    client.disconnect()
                except Exception:
                    pass
            if stop.is_set():
                break

            if flags['messages']:
                backoff = self.backoff_min
            retry_at = utcnow() + timedelta(seconds=backoff)
            if flags['refused']:
                msg = f'Verbindung abgelehnt ({flags["refused"]})'
                self._status('abgelehnt', msg, mqtt_next_retry_at=retry_at)
                logger.warning("MQTT: %s – neuer Versuch in %.0f s", msg, backoff)
            else:
                msg = flags['error'] or 'Verbindung getrennt'
                if not flags['connected']:
                    msg += ' (möglicherweise Verbindungslimit des Druckers erreicht)'
                self._status('getrennt', msg, mqtt_next_retry_at=retry_at)
                logger.warning("MQTT getrennt: %s – neuer Versuch in %.0f s", msg, backoff)
            stop.wait(backoff)
            backoff = min(self.backoff_max, backoff * 2)
        self._status('getrennt' if self._config not in (None, _UNSET) else 'aus', None)

    # Berichte verarbeiten
    def handle_report(self, payload):
        from utils.worker import get_state
        from models import PlanPlate, db
        with self._lock:
            merge_report(self.state, payload)
            job = extract_job(self.state)
            ams = extract_ams(self.state)
            nozzle = extract_nozzle(self.state)
            # "fresh" gilt für den ersten vollständigen Bericht (Antwort auf pushall) – davor können schon
            # einzelne geänderte Werte eintreffen
            reported = payload.get('print')
            full = isinstance(reported, dict) and 'gcode_state' in reported and 'subtask_name' in reported
            event = transition(self.tracker, job, self._fresh and full) if job['gcode_state'] else None
            # Teilbericht vor dem vollständigen: ein mögliches Ende mit neuem Namen noch offen lassen
            undecided = (self._fresh and not full and not event and self.tracker is not None
                         and job['gcode_state'] in ('FINISH', 'FAILED')
                         and (self.tracker.get('key') or [None])[0] != job['subtask_name'])
            if full:
                self._fresh = False
            job_stamp = (job['gcode_state'], job['subtask_name'], job['gcode_file'], job['plate_idx'])
            if job_stamp != self._job_stamp:
                self._job_stamp = job_stamp
                logger.info("Drucker meldet: Status %s, Auftrag %r, Datei %r, plate_idx %r, Fortschritt %s %% → %s",
                            job['gcode_state'] or '–', job['subtask_name'], job['gcode_file'], job['plate_idx'],
                            job['mc_percent'], event or 'kein Ereignis')
            plate_id = None
            with self.app.app_context():
                if event:
                    try:
                        plate_id = apply_event(event, job, ams=ams)
                    except Exception as e:
                        db.session.rollback()
                        logger.exception("MQTT-Ereignis %s konnte nicht verarbeitet werden", event)
                        from utils.worker import record_error
                        record_error(self.app, f'Druckerüberwachung: {e}')
                if job['gcode_state'] and not undecided:
                    self.tracker = {'key': [job['subtask_name'], job['gcode_file']], 'state': job['gcode_state'],
                                    'plate_id': plate_id if event else (self.tracker or {}).get('plate_id')}
                ams_stamp = json.dumps(ams, sort_keys=True) if ams is not None else None
                # Ohne brauchbare Meldung (z. B. während die Düse gewechselt wird) bleibt die letzte bekannte Düse
                nozzle_stamp = json.dumps(nozzle, sort_keys=True) if nozzle is not None else self._nozzle_stamp
                now = time.monotonic()
                if (event or ams_stamp != self._ams_stamp or nozzle_stamp != self._nozzle_stamp
                        or now - self._last_write >= self.write_interval):
                    if (self.tracker and self.tracker.get('plate_id') and job['gcode_state'] in ACTIVE_STATES):
                        # Von Hand umgeordnet ("Andere Plate") → gemerkte Plate druckt nicht mehr
                        tp = db.session.get(PlanPlate, self.tracker['plate_id'])
                        if tp is None or tp.status != 'druckt':
                            self.tracker['plate_id'] = None
                    # Nicht schon bei PREPARE: gcode_file (Plate) kann dann noch vom vorigen Druck stammen
                    if (not event and job['gcode_state'] in ('RUNNING', 'PAUSE') and self.tracker
                            and not self.tracker.get('plate_id')):
                        # Läuft ohne Zuordnung: von Hand zugeordnet oder jetzt zuordenbar → übernehmen
                        try:
                            self.tracker['plate_id'] = adopt_running_job(job)
                        except Exception:
                            db.session.rollback()
                            logger.exception("Nachträgliche Zuordnung fehlgeschlagen")
                    st = get_state()
                    ps = dict(st.printer_state or {})
                    job_out = dict(job)
                    job_out['plan_plate_id'] = (self.tracker or {}).get('plate_id') \
                        if job['gcode_state'] in ACTIVE_STATES else None
                    ps['job'] = job_out
                    if ams is not None:
                        ps['ams_slots'] = ams
                        if ams_stamp != self._ams_stamp:
                            ps['ams_slots_stamp'] = utcnow().isoformat()
                            try:
                                # Slot geleert oder anderes Filament → Zuordnung zur Spule verwerfen
                                from utils.plan_store import clear_stale_mqtt_assignments
                                clear_stale_mqtt_assignments(ams, commit=False)
                            except Exception:
                                logger.exception("AMS-Zuordnungen konnten nicht geprüft werden")
                    if nozzle is not None and ps.get('nozzle') != nozzle:
                        # Andere Düse eingebaut → Planer-Seiten laden neu (Stempel nur bei echter Änderung,
                        # nicht bei jedem Neustart des Workers)
                        ps['nozzle'] = nozzle
                        ps['nozzle_stamp'] = utcnow().isoformat()
                    ps['tracker'] = self.tracker
                    st.printer_state = ps
                    st.mqtt_last_message_at = utcnow()
                    db.session.commit()
                    self._ams_stamp = ams_stamp
                    self._nozzle_stamp = nozzle_stamp
                    self._last_write = now
