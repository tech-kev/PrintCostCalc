"""Diagnose-Schnittstelle: Zustand und Logs nur lesend abfragen (Fehlersuche aus der Ferne).

GET /api/diag           Übersicht der Endpunkte
GET /api/diag/state     Version, Worker, MQTT, letzter Druckerbericht, laufende Plates, Zähler
GET /api/diag/events    Protokoll der Druckerüberwachung   ?limit= &plate= &kind= &q=
GET /api/diag/plates    Plates mit Zählern und Zeiten      ?q= &status= &limit=
GET /api/diag/plan      Plan, AMS-Zuordnung, abgehakte Punkte, letzter Berechnungsstand
GET /api/diag/logs      Logzeilen als Text                 ?limit= &level= &q= &since= &process=

Ab Werk aus (404). Admins erzeugen in den Einstellungen einen Token; gespeichert wird nur sein Hash.
Anfragen brauchen "Authorization: Bearer <token>" – nur als Header, damit er nicht in Zugriffslogs landet.
Es gibt ausschließlich GET-Routen und die Antworten enthalten keine Zugangsdaten.
"""
import hashlib
import hmac
import logging
import secrets
import time
from datetime import datetime, timezone
from functools import wraps

from flask import Blueprint, Response, abort, current_app, jsonify, request

from models import PlanAmsSlot, PlanFile, PlanPlate, PlanPrintEvent, PrinterFile, Settings, db
from utils import applog

logger = logging.getLogger(__name__)
bp = Blueprint('diag', __name__, url_prefix='/api/diag')

_last_denied = [0.0]


def register(app):
    app.register_blueprint(bp)


def hash_token(token):
    # Zufälliger Token mit 256 Bit – ein einfacher Hash genügt, es gibt nichts zu erraten
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def create_token(settings):
    """Neuen Token setzen (ersetzt den alten) und im Klartext zurückgeben – nur dieses eine Mal."""
    token = 'pccdiag_' + secrets.token_urlsafe(32)
    settings.diag_token_hash = hash_token(token)
    settings.diag_token_created_at = datetime.now(timezone.utc).replace(tzinfo=None)
    return token


def revoke_token(settings):
    settings.diag_token_hash = ''
    settings.diag_token_created_at = None


def diag_route(rule):
    """GET-Route mit Token-Prüfung; Antworten werden nirgends zwischengespeichert."""
    def decorator(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            s = Settings.query.first()
            if not s or not s.diag_token_hash:
                abort(404)
            scheme, _, token = request.headers.get('Authorization', '').partition(' ')
            if scheme.lower() != 'bearer' or not hmac.compare_digest(hash_token(token.strip()), s.diag_token_hash):
                # Höchstens eine Zeile pro Minute, sonst ließe sich das Log von außen vollschreiben
                if time.monotonic() - _last_denied[0] > 60 or not _last_denied[0]:
                    _last_denied[0] = time.monotonic()
                    logger.warning("Diagnose: Zugriff ohne gültigen Token von %s", request.remote_addr)
                return jsonify({'error': 'Token fehlt oder ist ungültig'}), 401
            response = current_app.make_response(f(s, *args, **kwargs))
            response.set_data(_redact(response.get_data(as_text=True), s))
            response.headers['Cache-Control'] = 'no-store'
            return response
        return bp.route(rule, methods=['GET'])(wrapper)
    return decorator


def _redact(text, s):
    """Vorsichtshalber: Zugangsdaten gehören nicht in Logs und Fehlertexte, könnten aber aus Meldungen
    fremder Bibliotheken stammen."""
    for secret in (s.ftp_access_code, s.printer_serial, s.api_key, s.diag_token_hash,
                   current_app.config.get('SECRET_KEY'), current_app.config.get('OIDC_CLIENT_SECRET')):
        if secret and len(secret) >= 6:
            text = text.replace(secret, '***')
    return text


def _limit(default, maximum):
    return max(1, min(maximum, request.args.get('limit', default, type=int)))


def _ts(value):
    """Zeitpunkte liegen ohne Zeitzone in UTC in der Datenbank."""
    return value.isoformat(timespec='seconds') + 'Z' if value else None


def _columns(obj, skip=()):
    out = {}
    for c in obj.__table__.columns:
        if c.key not in skip:
            v = getattr(obj, c.key)
            out[c.key] = _ts(v) if isinstance(v, datetime) else v
    return out


def _plate(p):
    return {**_columns(p, skip=('preview_image',)), 'file': p.file.printer_file.filename,
            'file_archived': p.file.archived, 'on_printer': p.file.on_printer,
            'project': p.file.project.name if p.file.project else None,
            'name_aliases': p.file.name_aliases or {},
            'filaments': [{'id': f.slicer_filament_id, 'material': f.material, 'color': f.color, 'used_g': f.used_g,
                           'spool_id': f.spoolman_spool_id, 'location': f.spool_location,
                           'match_state': f.match_state} for f in p.filaments]}


def _escape_like(q):
    return q.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')


@diag_route('')
def index(s):
    return jsonify({'endpoints': [line.strip() for line in __doc__.splitlines() if line.startswith('GET ')]})


@diag_route('/state')
def state(s):
    from utils import updater
    from utils.migrations import latest_version
    from utils.worker import get_state, worker_alive
    ws = get_state(create=False)
    counts = dict(db.session.query(PlanPlate.status, db.func.count(PlanPlate.id)).group_by(PlanPlate.status).all())
    return jsonify({
        'now': _ts(datetime.now(timezone.utc).replace(tzinfo=None)),
        'timezone': s.plan_timezone,
        'version': updater.version(current_app.root_path),
        'schema_version': latest_version(),
        'worker': {**_columns(ws), 'alive': worker_alive(ws)} if ws else None,
        'mqtt_enabled': bool(s.mqtt_enabled),
        'ftp_sync_enabled': bool(s.ftp_sync_enabled),
        'plan_settings': {c.key: getattr(s, c.key) for c in Settings.__table__.columns
                          if c.key.startswith('plan_') and not isinstance(getattr(s, c.key), datetime)},
        'printing': [_plate(p) for p in PlanPlate.query.filter_by(status='druckt').all()],
        'plate_counts': counts,
    })


@diag_route('/events')
def events(s):
    q = PlanPrintEvent.query
    plate_id = request.args.get('plate', type=int)
    if plate_id is not None:
        # größere Zahlen kann SQLite nicht binden
        q = q.filter_by(plate_id=max(0, min(plate_id, 2 ** 31 - 1)))
    if request.args.get('kind'):
        q = q.filter_by(kind=request.args['kind'])
    if request.args.get('q'):
        like = f"%{_escape_like(request.args['q'])}%"
        q = q.filter(db.or_(PlanPrintEvent.subtask_name.ilike(like, escape='\\'),
                            PlanPrintEvent.message.ilike(like, escape='\\')))
    rows = q.order_by(PlanPrintEvent.id.desc()).limit(_limit(50, 500)).all()
    return jsonify({'events': [_columns(e) for e in rows]})


@diag_route('/plates')
def plates(s):
    q = PlanPlate.query.join(PlanFile, PlanPlate.file_id == PlanFile.id).join(
        PrinterFile, PlanFile.printer_file_id == PrinterFile.id)
    if request.args.get('q'):
        q = q.filter(PrinterFile.filename.ilike(f"%{_escape_like(request.args['q'])}%", escape='\\'))
    if request.args.get('status'):
        q = q.filter(PlanPlate.status == request.args['status'])
    # zuletzt geänderte zuerst
    rows = q.order_by(PlanPlate.status_changed_at.is_(None), PlanPlate.status_changed_at.desc(),
                      PlanPlate.id.desc()).limit(_limit(50, 500)).all()
    return jsonify({'plates': [_plate(p) for p in rows]})


@diag_route('/plan')
def plan(s):
    from models import PlanQueue
    queue = PlanQueue.query.first()
    return jsonify({
        'queue': _columns(queue) if queue else None,
        'entries': [{**_columns(e), 'plate_index': e.plate.plate_index, 'plate_status': e.plate.status,
                     'file': e.plate.file.printer_file.filename} for e in (queue.entries if queue else [])],
        'ams_slots': [_columns(a) for a in PlanAmsSlot.query.order_by(PlanAmsSlot.slot).all()],
    })


@diag_route('/logs')
def logs(s):
    records = applog.read(applog.log_dir(current_app), limit=_limit(200, 5000),
                          level=(request.args.get('level') or '').upper(), query=request.args.get('q', ''),
                          since=request.args.get('since', '').replace('T', ' '), process=request.args.get('process'))
    text = ''.join(f'{process}: {line}\n' for _, _, process, line in records)
    return Response(text, mimetype='text/plain')
