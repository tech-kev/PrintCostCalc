"""Routen des Moduls "Druckplanung" (Ordneransicht, Zuordnung, Planer)."""
import logging

from flask import Blueprint, abort, jsonify, render_template, request
from flask_login import login_required

from models import (PLAN_PRIORITIES, PlanAmsSlot, PlanFile, PlanPlate, PlanPlateFilament,
                    PlanPrintEvent, PlanProject, PrinterFile, db)
from utils import plan_store as store
from utils import plan_view as view
from utils.colors import color_name, norm_hex
from utils.plan_match import color_cost, material_key
from utils.spoolman import get_spools_cached

logger = logging.getLogger(__name__)
bp = Blueprint('plan', __name__)

MATCH_LABELS = {
    'auto_sicher': ('Automatisch (sicher)', 'success', 'bi-check-circle-fill'),
    'auto_unsicher': ('Automatisch (UNSICHER)', 'warning', 'bi-exclamation-triangle-fill'),
    'vorschlag': ('Vorschlag – bitte bestätigen', 'info', 'bi-lightbulb-fill'),
    'manuell': ('Manuell zugeordnet', 'primary', 'bi-hand-index-thumb-fill'),
    'keine': ('Nicht zugeordnet', 'secondary', 'bi-question-circle'),
}
STATUS_LABELS = {
    'offen': ('Offen', 'secondary'),
    'druckt': ('Druckt', 'primary'),
    'gedruckt': ('Gedruckt', 'success'),
    'abgebrochen': ('Abgebrochen', 'danger'),
}
PRIORITY_LABELS = {'normal': ('Normal', 'secondary'), 'hoch': ('Hoch', 'warning'), 'dringend': ('Dringend', 'danger')}
PROJECT_STATUS = {'offen': 'secondary', 'in Arbeit': 'primary', 'fertig': 'success'}


def _worker_state():
    from utils.worker import get_state
    return get_state()


def _spools():
    s = store.settings()
    if not s.spoolman_url:
        return [], 'Spoolman ist nicht konfiguriert – Zuordnungen und Prognosen sind eingeschränkt.'
    spools, err = get_spools_cached(s.spoolman_url)
    if err:
        err = f'{err} – die Druckplanung funktioniert weiter, Live-Werte fehlen.'
    return spools, err


@bp.app_context_processor
def _plan_helpers():
    return {
        'MATCH_LABELS': MATCH_LABELS, 'STATUS_LABELS': STATUS_LABELS,
        'PRIORITY_LABELS': PRIORITY_LABELS, 'PROJECT_STATUS': PROJECT_STATUS,
    }


@bp.app_template_filter('dauer')
def _dauer(seconds):
    from utils.planner import fmt_duration
    return fmt_duration(seconds)


@bp.app_template_filter('wtag')
def _wtag(dt):
    if not dt:
        return ''
    return f"{['Mo', 'Di', 'Mi', 'Do', 'Fr', 'Sa', 'So'][dt.weekday()]} {dt.strftime('%H:%M')}"


@bp.app_template_filter('dname')
def _dname(filename):
    return store.display_name(filename)


# ── Seiten ───────────────────────────────────────────────────────────────

@bp.route('/plan')
@login_required
def overview():
    s = store.settings()
    project_sel = request.args.get('p', 'alle')
    flt = request.args.get('filter', 'offen')
    if flt not in view.FILTERS:
        flt = 'offen'
    archive = request.args.get('archiv') == '1'
    data = view.overview(project_sel, flt, archive)
    spools, spool_err = _spools()
    ws = _worker_state()
    events = PlanPrintEvent.query.order_by(PlanPrintEvent.id.desc()).limit(5).all()
    open_plates = [p for p in view.available_plates()]
    forecast = store.forecast_by_spool(open_plates, view.spool_map(spools), spools,
                                       s.plan_color_unsure or 25.0) if spools else []
    sel_project = None
    if project_sel not in ('alle', 'unsortiert'):
        try:
            sel_project = db.session.get(PlanProject, int(project_sel))
        except ValueError:
            sel_project = None
    return render_template('plan_overview.html', settings=s, data=data, project_sel=project_sel,
                           sel_project=sel_project, flt=flt, filters=view.FILTERS, archive=archive,
                           spool_by_id=view.spool_map(spools), spool_err=spool_err, ws=ws,
                           events=events, stats_for=store.file_stats, forecast=forecast,
                           effective_priority=store.effective_priority,
                           to_local=lambda d: view.to_local(d, s))


@bp.route('/plan/planner')
@login_required
def planner():
    s = store.settings()
    spools, spool_err = _spools()
    ws = _worker_state()
    try:
        data = view.build_planner(s, ws, spools, spool_err)
    except Exception:
        logger.exception("Planberechnung fehlgeschlagen")
        raise
    events = PlanPrintEvent.query.order_by(PlanPrintEvent.id.desc()).limit(5).all()
    return render_template('plan_planner.html', settings=s, d=data, ws=ws, spools=spools,
                           spool_by_id=view.spool_map(spools), spool_err=spool_err, events=events,
                           plate_label=view.plate_label, effective_priority=store.effective_priority,
                           to_local=lambda dt: view.to_local(dt, s))


@bp.route('/plan/vorschau/<int:plate_id>.png')
@login_required
def preview(plate_id):
    """Vorschaubild einer Plate (statt Base64 in jeder Seite; vom Browser gecacht)."""
    import base64
    from io import BytesIO
    from flask import send_file
    plate = db.session.get(PlanPlate, plate_id) or abort(404)
    if not plate.preview_image:
        abort(404)
    try:
        data = base64.b64decode(plate.preview_image)
    except ValueError:
        abort(404)
    # Die URL enthält den Einlese-Zeitpunkt (?v=…), daher darf lange gecacht werden
    return send_file(BytesIO(data), mimetype='image/png', max_age=30 * 86400)


# ── Projekte ─────────────────────────────────────────────────────────────

def _json():
    return request.get_json(silent=True) or {}


@bp.route('/api/plan/projects', methods=['POST'])
@login_required
def project_create():
    d = _json()
    name = (d.get('name') or '').strip()
    if not name:
        return jsonify({'error': 'Name fehlt'}), 400
    prio = d.get('priority') if d.get('priority') in PLAN_PRIORITIES else 'normal'
    last = db.session.query(db.func.max(PlanProject.sort_order)).scalar() or 0
    p = PlanProject(name=name[:200], description=(d.get('description') or '').strip(), priority=prio,
                    sort_order=last + 1)
    db.session.add(p)
    db.session.commit()
    return jsonify({'status': 'ok', 'id': p.id})


@bp.route('/api/plan/projects/<int:pid>', methods=['PATCH', 'DELETE'])
@login_required
def project_update(pid):
    p = db.session.get(PlanProject, pid) or abort(404)
    if request.method == 'DELETE':
        for f in PlanFile.query.filter_by(project_id=p.id).all():
            f.project_id = None
        db.session.delete(p)
        db.session.commit()
        return jsonify({'status': 'ok'})
    d = _json()
    if 'name' in d:
        name = (d.get('name') or '').strip()
        if not name:
            return jsonify({'error': 'Name fehlt'}), 400
        p.name = name[:200]
    if 'description' in d:
        p.description = (d.get('description') or '').strip()
    if d.get('priority') in PLAN_PRIORITIES:
        p.priority = d['priority']
    if 'archived' in d:
        p.archived = bool(d['archived'])
    if d.get('move') in ('up', 'down'):
        projects = PlanProject.query.order_by(PlanProject.sort_order, PlanProject.id).all()
        i = projects.index(p)
        j = i - 1 if d['move'] == 'up' else i + 1
        if 0 <= j < len(projects):
            projects[i], projects[j] = projects[j], projects[i]
        for n, proj in enumerate(projects):
            proj.sort_order = n
    db.session.commit()
    return jsonify({'status': 'ok'})


# ── Dateien & Plates ─────────────────────────────────────────────────────

@bp.route('/api/plan/files/move', methods=['POST'])
@login_required
def files_move():
    d = _json()
    target = d.get('project_id')
    if target in ('', 'unsortiert', None):
        target = None
    else:
        target = int(target)
        db.session.get(PlanProject, target) or abort(404)
    ids = [int(x) for x in d.get('file_ids') or []]
    for f in PlanFile.query.filter(PlanFile.id.in_(ids)).all():
        f.project_id = target
    db.session.commit()
    return jsonify({'status': 'ok', 'moved': len(ids)})


@bp.route('/api/plan/files/<int:fid>', methods=['PATCH'])
@login_required
def file_update(fid):
    f = db.session.get(PlanFile, fid) or abort(404)
    d = _json()
    if 'priority' in d:
        f.priority = d['priority'] if d['priority'] in PLAN_PRIORITIES else None
    if 'archived' in d:
        f.archived = bool(d['archived'])
    db.session.commit()
    return jsonify({'status': 'ok'})


@bp.route('/api/plan/files/<int:fid>/reparse', methods=['POST'])
@login_required
def file_reparse(fid):
    from utils.worker import request_sync
    f = db.session.get(PlanFile, fid) or abort(404)
    f.needs_reparse = True
    f.parse_attempts = 0
    db.session.commit()
    request_sync()
    return jsonify({'status': 'ok', 'message': 'Neu einlesen angefordert – läuft beim nächsten Sync (wenige Sekunden).'})


@bp.route('/api/plan/reparse-all', methods=['POST'])
@login_required
def reparse_all():
    from utils.worker import request_sync
    n = PlanFile.query.update({PlanFile.needs_reparse: True, PlanFile.parse_attempts: 0})
    db.session.commit()
    request_sync()
    return jsonify({'status': 'ok', 'count': n})


@bp.route('/api/plan/files/<int:fid>/rematch', methods=['POST'])
@login_required
def file_rematch(fid):
    f = db.session.get(PlanFile, fid) or abort(404)
    spools, err = _spools()
    if not spools:
        return jsonify({'error': err or 'Keine Spulen verfügbar'}), 502
    store.auto_match_file(f, spools=spools, force=bool(_json().get('force')))
    db.session.commit()
    return jsonify({'status': 'ok'})


@bp.route('/api/plan/plates/<int:pid>', methods=['PATCH'])
@login_required
def plate_update(pid):
    p = db.session.get(PlanPlate, pid) or abort(404)
    status = _json().get('status')
    if status not in ('offen', 'gedruckt', 'abgebrochen'):
        return jsonify({'error': 'Ungültiger Status'}), 400
    store.set_plate_status(p, status)
    if status == 'offen' and p.file.archived:
        p.file.archived = False
    db.session.commit()
    return jsonify({'status': 'ok', 'archived': p.file.archived})


# ── Zuordnung ────────────────────────────────────────────────────────────

def _spool_row(sp, filament=None):
    d = None
    if filament is not None:
        d = round(color_cost(filament.color, sp), 1)
    return {
        'id': sp['id'], 'location': str(sp.get('location') or ''), 'name': sp.get('name'),
        'material': sp.get('material') or '', 'colors': sp.get('colors') or [],
        'remaining': sp.get('remaining_weight'), 'delta_e': d,
        'material_ok': filament is None or material_key(sp.get('material')) == material_key(filament.material),
    }


@bp.route('/api/plan/filaments/<int:fid>')
@login_required
def filament_detail(fid):
    f = db.session.get(PlanPlateFilament, fid) or abort(404)
    spools, err = _spools()
    by_id = view.spool_map(spools)
    live = by_id.get(f.spoolman_spool_id)
    rows = [_spool_row(sp, f) for sp in spools if not sp.get('archived')]
    rows.sort(key=lambda r: (not r['material_ok'], r['delta_e'] if r['delta_e'] is not None else 999,
                             r['location'], r['id']))
    from utils.spoolman import spool_snapshot
    return jsonify({
        'id': f.id,
        'file': store.display_name(f.plate.file.printer_file.filename),
        'plate_index': f.plate.plate_index,
        'slicer_id': f.slicer_filament_id,
        'material': f.material, 'color': f.color, 'color_name': color_name(f.color),
        'used_g': f.used_g, 'used_m': f.used_m, 'tray_info_idx': f.tray_info_idx,
        'match_state': f.match_state, 'match_label': MATCH_LABELS.get(f.match_state, ('', '', ''))[0],
        'delta_e': f.match_delta_e,
        'spool_id': f.spoolman_spool_id, 'location': f.spool_location,
        'suggestions': [dict(s, **({'name': by_id[s['spool_id']]['name'], 'colors': by_id[s['spool_id']].get('colors'),
                                    'remaining': by_id[s['spool_id']].get('remaining_weight')}
                                   if s.get('spool_id') in by_id else {}))
                        for s in (f.suggestions or [])],
        'snapshot_assign': f.snapshot_assign,
        'snapshot_start': f.snapshot_start,
        'live': spool_snapshot(live) if live else None,
        'spools': rows,
        'spoolman_error': err,
        'sure': store.settings().plan_color_sure,
        'unsure': store.settings().plan_color_unsure,
    })


@bp.route('/api/plan/filaments/<int:fid>/assign', methods=['POST'])
@login_required
def filament_assign(fid):
    f = db.session.get(PlanPlateFilament, fid) or abort(404)
    spool_id = _json().get('spool_id')
    if spool_id in (None, '', 0):
        store.assign_spool(f, None)
    else:
        spools, err = _spools()
        sp = view.spool_map(spools).get(int(spool_id))
        if not sp:
            return jsonify({'error': err or 'Spule nicht gefunden'}), 404
        store.assign_spool(f, sp)
    db.session.commit()
    return jsonify({'status': 'ok', 'match_state': f.match_state})


# ── Plan (Queue) & AMS ───────────────────────────────────────────────────

@bp.route('/api/plan/queue', methods=['POST'])
@login_required
def queue_action():
    d = _json()
    action = d.get('action')
    if action == 'add':
        n = store.queue_add([int(x) for x in d.get('plate_ids') or []])
    elif action == 'remove':
        n = store.queue_remove([int(x) for x in d.get('plate_ids') or []])
    elif action == 'add_all':
        n = store.queue_add([p.id for p in view.available_plates()])
    elif action == 'add_project':
        pid = d.get('project_id')
        plates = view.available_plates()
        if pid in (None, '', 0, '0', 'unsortiert'):
            sel = [p for p in plates if p.file.project_id is None]
        else:
            sel = [p for p in plates if p.file.project_id == int(pid)]
        n = store.queue_add([p.id for p in sel])
    elif action == 'clear_done':
        q = store.get_queue()
        n = store.queue_remove([e.plate_id for e in q.entries if e.plate and e.plate.status == 'gedruckt'])
    else:
        return jsonify({'error': 'Unbekannte Aktion'}), 400
    return jsonify({'status': 'ok', 'count': n})


@bp.route('/api/plan/ams', methods=['POST'])
@login_required
def ams_update():
    d = _json()
    s = store.settings()
    if d.get('source') in ('auto', 'manuell'):
        s.plan_ams_source = d['source']
    slots = store.ams_manual_slots()
    spools, _ = _spools()
    by_id = view.spool_map(spools)
    for row in d.get('slots') or []:
        try:
            i = int(row.get('slot'))
        except (TypeError, ValueError):
            continue
        if not 0 <= i < 4:
            continue
        slot = slots[i]
        spool_id = row.get('spool_id')
        if spool_id:
            sp = by_id.get(int(spool_id))
            slot.state = 'belegt'
            slot.spoolman_spool_id = int(spool_id)
            slot.material = (sp or {}).get('material') or (row.get('material') or '').upper()
            cols = (sp or {}).get('colors') or []
            slot.color = cols[0] if cols else norm_hex(row.get('color'))
        elif row.get('state') == 'belegt':
            slot.state = 'belegt'
            slot.spoolman_spool_id = None
            slot.material = (row.get('material') or '').strip().upper()
            slot.color = norm_hex(row.get('color'))
        else:
            slot.state = 'leer'
            slot.spoolman_spool_id = None
            slot.material = ''
            slot.color = ''
        slot.updated_at = store.utcnow()
    db.session.commit()
    return jsonify({'status': 'ok'})


@bp.route('/api/plan/ams/from-mqtt', methods=['POST'])
@login_required
def ams_from_mqtt():
    """Aktuelle MQTT-Belegung als manuellen Stand übernehmen."""
    ws = _worker_state()
    slots_in = (ws.printer_state or {}).get('ams_slots') or []
    slots = store.ams_manual_slots()
    for t in slots_in[:4]:
        slot = slots[int(t.get('slot', 0))]
        slot.state = 'leer' if t.get('empty') else 'belegt'
        slot.material = '' if t.get('empty') else (t.get('material') or '')
        slot.color = '' if t.get('empty') else norm_hex(t.get('color'))
        slot.spoolman_spool_id = None
    db.session.commit()
    return jsonify({'status': 'ok', 'count': len(slots_in)})


@bp.route('/api/plan/status')
@login_required
def status():
    """Kleiner Status für die automatische Aktualisierung der Seiten."""
    ws = _worker_state()
    q = store.get_queue()
    last_event = PlanPrintEvent.query.order_by(PlanPrintEvent.id.desc()).first()
    ps = ws.printer_state or {}
    # Fingerabdruck: ändert sich bei Planänderung, neuen AMS-Daten oder Druckende
    stamp = '|'.join(str(x) for x in [
        q.updated_at, last_event.id if last_event else 0,
        (ps.get('ams_slots_stamp') or ''), (ps.get('job') or {}).get('gcode_state'),
        db.session.query(db.func.max(PlanPlate.status_changed_at)).scalar(),
        db.session.query(db.func.max(PlanAmsSlot.updated_at)).scalar(),
        db.session.query(db.func.count(PlanFile.id)).scalar(),
        db.session.query(db.func.max(PlanFile.parsed_at)).scalar(),
    ])
    return jsonify({'stamp': stamp, 'mqtt_status': ws.mqtt_status, 'job': ps.get('job')})


def register(app):
    app.register_blueprint(bp)
