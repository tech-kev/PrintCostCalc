"""Routen des Moduls "Druckplanung" (Ordneransicht, Zuordnung, Planer)."""
import logging
from datetime import datetime, timedelta

from flask import Blueprint, abort, jsonify, render_template, request
from flask_login import current_user, login_required

from models import (PLAN_PRIORITIES, Calculation, PlanAmsSlot, PlanFile, PlanPlate, PlanPlateFilament,
                    PlanPrintEvent, PlanProject, PrinterFile, db)
from utils import absences, plan_store as store
from utils import plan_view as view
from utils.colors import color_name, norm_hex
from utils.nozzle import as_key as nozzle_as_key, nozzle_label
from utils.plan_match import color_cost, material_key, suggestion_key, suggestions_for
from utils.security import log_safe
from utils.spoolman import get_spools_cached, needs_empty_reel, reel_summary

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
PRIORITY_LABELS = {'niedrigst': ('Am niedrigsten', 'secondary'), 'niedrig': ('Niedrig', 'secondary'),
                   'normal': ('Normal', 'secondary'), 'hoch': ('Hoch', 'warning'), 'dringend': ('Dringend', 'danger')}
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


def _open_events():
    """Letzte Ereignisse für den Kopf; erledigte "nicht zuordenbar"-Hinweise ausgeblendet."""
    store.resolve_unmatched_events()
    return (PlanPrintEvent.query.filter(PlanPrintEvent.dismissed.is_(False))
            .order_by(PlanPrintEvent.id.desc()).limit(5).all())


def _spools_fresh():
    """Spulen holen und weggefallene Zuordnungen (archivierte/gelöschte Spulen) neu berechnen."""
    spools, err = _spools()
    if spools and not err:
        try:
            store.refresh_stale_assignments(spools)
        except Exception:
            db.session.rollback()
            logger.exception("Neuberechnung weggefallener Zuordnungen fehlgeschlagen")
    return spools, err


def _refill_for(spool_id):
    """Zentral festgelegte Nachfüllspule (pro Anfrage einmal geladen)."""
    cache = request.environ.setdefault('pcc.refills', None)
    if cache is None:
        cache = request.environ['pcc.refills'] = store.replacement_overrides()
    return cache.get(spool_id)


@bp.app_context_processor
def _plan_helpers():
    return {
        'refill_for': _refill_for,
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
    if isinstance(dt, str):
        try:
            dt = datetime.fromisoformat(dt)
        except ValueError:
            return dt
    return f"{['Mo', 'Di', 'Mi', 'Do', 'Fr', 'Sa', 'So'][dt.weekday()]} {dt.strftime('%H:%M')}"


@bp.app_template_filter('once_range')
def _once_range(start, end):
    """Zeitraum einer einmaligen Abwesenheit: 'Sa 05.12. 13:00–18:00' bzw. über mehrere Tage."""
    if isinstance(start, str):
        start, end = view.parse_local_dt(start), view.parse_local_dt(end)
    if not start or not end:
        return ''
    wd = ['Mo', 'Di', 'Mi', 'Do', 'Fr', 'Sa', 'So']
    left = f"{wd[start.weekday()]} {start.strftime('%d.%m. %H:%M')}"
    if end.date() == start.date():
        return f"{left}–{end.strftime('%H:%M')}"
    return f"{left} – {wd[end.weekday()]} {end.strftime('%d.%m. %H:%M')}"


@bp.app_template_filter('dname')
def _dname(filename):
    return store.display_name(filename)


NOZZLE_FLOW_LABELS = {'standard': ('', 'Standard'), 'high_flow': ('HF', 'High Flow')}


@bp.app_template_filter('nozzle_info')
def nozzle_info(nozzles):
    """Düsen einer Plate für das Badge: {'label': '0.4 HF', 'title': …, 'high_flow': bool} oder None.

    Gleiche Düsen (z. B. H2D mit zwei 0.4-Standard-Düsen) werden zusammengefasst,
    unterschiedliche nebeneinander gezeigt: '0.4 / 0.6 HF'.
    """
    unique = []
    for n in nozzles or []:
        if not isinstance(n, dict) or not n.get('diameter'):
            continue
        key = (str(n['diameter']), n.get('flow'))
        if key not in unique:
            unique.append(key)
    if not unique:
        return None
    labels, tips = [], []
    for diameter, flow in unique:
        short, long_ = NOZZLE_FLOW_LABELS.get(flow, ('', 'Flussart nicht angegeben'))
        labels.append(f'{diameter} {short}'.strip())
        tips.append(f'{diameter} mm {long_}')
    count = len([n for n in nozzles if isinstance(n, dict) and n.get('diameter')])
    title = ('Geslicet für Düse ' if count == 1 else f'Geslicet für {count} Düsen: ') + ', '.join(tips)
    return {'label': ' / '.join(labels), 'title': title,
            'high_flow': any(flow == 'high_flow' for _, flow in unique)}


@bp.app_template_filter('nozzle_label')
def nozzle_label_filter(nozzle, long=False):
    """Eine Düse als Text, z. B. die eingebaute laut Drucker ({'diameter', 'flow'}): '0.4 HF' bzw. mit
    long '0.4 Standard'. Ohne brauchbaren Durchmesser ''."""
    key = nozzle_as_key(nozzle)
    return nozzle_label(key, long=long) if key else ''


# ── Seiten ───────────────────────────────────────────────────────────────

@bp.route('/plan')
@login_required
def overview():
    s = store.settings()
    page = _page_state(s)
    project_sel = request.args.get('p', 'alle')
    flt = request.args.get('filter', 'offen')
    if flt not in view.FILTERS:
        flt = 'offen'
    spools, spool_err = _spools_fresh()
    data = view.overview(project_sel, flt)
    ws = _worker_state()
    events = _open_events()
    open_plates = [p for p in view.available_plates()]
    forecast = store.forecast_by_spool(open_plates, view.spool_map(spools), spools,
                                       s.plan_color_unsure or 25.0) if spools else []
    sel_project = None
    if project_sel not in ('alle', 'unsortiert'):
        try:
            sel_project = db.session.get(PlanProject, int(project_sel))
        except ValueError:
            sel_project = None
    finish = {pid: dt for pid, dt in view.project_finish_times(s).items()}
    project_calcs = []
    if sel_project:
        project_calcs = (Calculation.query.filter_by(plan_project_id=sel_project.id, user_id=current_user.id)
                         .order_by(Calculation.updated_at.desc()).all())
    return render_template('plan_overview.html', settings=s, data=data, project_sel=project_sel, finish=finish,
                           sel_project=sel_project, project_calcs=project_calcs, flt=flt, filters=view.FILTERS,
                           spool_by_id=view.spool_map(spools), spool_err=spool_err, ws=ws,
                           events=events, stats_for=store.file_stats, forecast=forecast,
                           effective_priority=store.effective_priority,
                           to_local=lambda d: view.to_local(d, s), **page)


@bp.route('/plan/planner')
@login_required
def planner():
    s = store.settings()
    page = _page_state(s)
    spools, spool_err = _spools_fresh()
    ws = _worker_state()
    try:
        data = view.build_planner(s, ws, spools, spool_err)
    except Exception:
        logger.exception("Planberechnung fehlgeschlagen")
        raise
    events = _open_events()
    return render_template('plan_planner.html', settings=s, d=data, ws=ws, spools=spools,
                           spool_by_id=view.spool_map(spools), spool_err=spool_err, events=events,
                           plate_label=view.plate_label, effective_priority=store.effective_priority,
                           to_local=lambda dt: view.to_local(dt, s), **page)


@bp.route('/plan/jetzt')
@login_required
def todo():
    """Handy-Ansicht: laufender Druck und die nächsten Schritte als Checkliste."""
    s = store.settings()
    page = _page_state(s)
    spools, spool_err = _spools_fresh()
    ws = _worker_state()
    data = view.build_planner(s, ws, spools, spool_err)
    events = _open_events()
    store.prune_todo_checks({st['item'].meta['plate'].id for st in data['result']['steps']}
                            | {p.id for p in data['printing']},
                            nozzle_keys={st['nozzle_check'] for st in data['result']['steps'] if st.get('nozzle_check')})
    return render_template('plan_todo.html', settings=s, d=data, ws=ws, spool_err=spool_err, events=events,
                           checks=store.get_checks(), now_local=view.local_now(s),
                           spool_by_id=view.spool_map(spools), plate_label=view.plate_label,
                           to_local=lambda dt: view.to_local(dt, s), **page)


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
        for c in Calculation.query.filter_by(plan_project_id=p.id).all():
            c.plan_project_id = None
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


def _log_plate(action, p):
    """Änderungen von Hand festhalten – sonst sind sie später nicht von Meldungen des Druckers zu unterscheiden."""
    logger.info("Von Hand (%s): %s → Plate %s (%s): Status %s, %s/%s gedruckt, %s Ausschuss",
                log_safe(current_user.username), action, p.id, log_safe(view.plate_label(p), 200), p.status,
                p.printed_count or 0, p.quantity or 1, p.scrap_count or 0)


@bp.route('/api/plan/plates/<int:pid>', methods=['PATCH'])
@login_required
def plate_update(pid):
    p = db.session.get(PlanPlate, pid) or abort(404)
    d = _json()
    status = d.get('status')
    if status not in ('offen', 'druckt', 'gedruckt', 'abgebrochen'):
        return jsonify({'error': 'Ungültiger Status'}), 400
    if status == 'druckt':
        # Manuell gestartet (z. B. ohne MQTT): andere "druckt" beenden
        for other in PlanPlate.query.filter(PlanPlate.status == 'druckt', PlanPlate.id != p.id).all():
            store.set_plate_status(other, 'gedruckt')
            _log_plate('andere Plate gestartet', other)
    store.set_plate_status(p, status, all_copies=bool(d.get('all_copies', status == 'gedruckt')))
    if status == 'druckt' and d.get('ams_after') is not None:
        actual = _ams_apply_keys(d.get('ams_after'))
        if actual is not None:
            store.record_ams_start(p, actual)
    store.get_queue().updated_at = store.utcnow()
    db.session.commit()
    _log_plate(f'Status {status}', p)
    return jsonify({'status': 'ok'})


@bp.route('/api/plan/plates/<int:pid>/counts', methods=['POST'])
@login_required
def plate_counts(pid):
    """Anzahl, gedruckte Exemplare, Kommentar; action 'printed' (+1 gedruckt) bzw. 'scrap' (Ausschuss)."""
    p = db.session.get(PlanPlate, pid) or abort(404)
    d = _json()
    try:
        if d.get('action') == 'printed':
            store.set_plate_status(p, 'gedruckt')
        elif d.get('action') == 'scrap':
            store.plate_scrap(p)
        store.plate_set_counts(p, quantity=d.get('quantity'), printed=d.get('printed'), note=d.get('note'))
    except (TypeError, ValueError):
        return jsonify({'error': 'Ungültige Zahl'}), 400
    store.get_queue().updated_at = store.utcnow()
    db.session.commit()
    _log_plate({'printed': '1 gedruckt', 'scrap': 'Ausschuss'}.get(d.get('action'), 'Anzahl/Kommentar'), p)
    return jsonify({'status': 'ok', 'quantity': p.quantity, 'printed': p.printed_count, 'scrap': p.scrap_count,
                    'plate_status': p.status})


@bp.route('/api/plan/events/dismiss', methods=['POST'])
@login_required
def events_dismiss():
    d = _json()
    q = PlanPrintEvent.query.filter(PlanPrintEvent.kind == 'unmatched', PlanPrintEvent.dismissed.is_(False))
    if d.get('id'):
        q = q.filter(PlanPrintEvent.id == int(d['id']))
    n = 0
    for e in q.all():
        e.dismissed = True
        n += 1
    db.session.commit()
    return jsonify({'status': 'ok', 'count': n})


def _event_job_total(ev):
    """Gesamtdauer des Drucks, falls das Ereignis zum gerade laufenden Druck gehört."""
    from utils.bambu_mqtt import job_total_seconds
    from utils.worker import get_state
    job = ((get_state().printer_state or {}).get('job')) or {}
    if (job.get('subtask_name') or '') != (ev.subtask_name or ''):
        return None
    return job_total_seconds(job)


@bp.route('/api/plan/events/<int:eid>/candidates')
@login_required
def event_candidates(eid):
    """Plates für die manuelle Zuordnung eines nicht zuordenbaren Drucks (passende Dauer zuerst)."""
    ev = db.session.get(PlanPrintEvent, eid) or abort(404)
    return jsonify({'event': {'id': ev.id, 'name': ev.subtask_name or ev.gcode_file},
                    'plates': _plate_candidates(_event_job_total(ev))})


def _plate_candidates(total):
    from models import PlanQueueEntry
    from utils.planner import fmt_duration
    positions = {}
    for e in PlanQueueEntry.query.order_by(PlanQueueEntry.position).all():
        positions.setdefault(e.plate_id, e.position)
    plates = {p.id: p for p in view.available_plates()}
    for p in PlanPlate.query.filter_by(status='druckt').all():
        plates[p.id] = p
    out = []
    for p in plates.values():
        close = bool(total and abs((p.print_seconds or 0) - total) <= max(180, total * 0.03))
        out.append({'id': p.id, 'label': view.plate_label(p), 'duration': fmt_duration(p.print_seconds),
                    'printing': p.status == 'druckt', 'close': close, 'in_plan': p.id in positions,
                    'project': p.file.project.name if p.file.project else '',
                    'preview': f'/plan/vorschau/{p.id}.png' if p.preview_image else None,
                    '_sort': (not close, p.status != 'druckt', p.id not in positions, positions.get(p.id, 0),
                              view.plate_label(p).casefold())})
    out.sort(key=lambda x: x.pop('_sort'))
    return out


@bp.route('/api/plan/job/candidates')
@login_required
def job_candidates():
    """Plates für "Andere Plate?": der laufende Druck wurde falsch zugeordnet."""
    from utils.bambu_mqtt import job_total_seconds
    job = ((_worker_state().printer_state or {}).get('job')) or {}
    return jsonify({'event': {'id': None, 'name': job.get('subtask_name') or job.get('gcode_file') or 'Laufender Druck'},
                    'plates': [p for p in _plate_candidates(job_total_seconds(job)) if not p['printing']]})


@bp.route('/api/plan/job/assign', methods=['POST'])
@login_required
def job_assign():
    """Laufenden Druck einer anderen Plate zuordnen: falsch erkannte Plate zurücksetzen (wieder offen bzw.
    gedruckt, Namen vergessen), richtige als "druckt" markieren und den Namen merken."""
    new = db.session.get(PlanPlate, int(_json().get('plate_id') or 0)) or abort(404)
    job = ((_worker_state().printer_state or {}).get('job')) or {}
    name = job.get('subtask_name') or ''
    started = None
    for p in PlanPlate.query.filter(PlanPlate.status == 'druckt', PlanPlate.id != new.id).all():
        started = started or p.started_at
        p.status = 'gedruckt' if (p.printed_count or 0) >= (p.quantity or 1) else 'offen'
        store.unlearn_alias(p.file, name)
    if new.status != 'druckt':
        store.set_plate_status(new, 'druckt', started or store.utcnow())
    store.learn_alias(new.file, name)
    db.session.add(PlanPrintEvent(kind='start', subtask_name=name, gcode_file=job.get('gcode_file') or '',
                                  plate_id=new.id, message=f'Plate {new.plate_index} von {new.file.printer_file.filename}'
                                                           ' (von Hand korrigiert)'))
    store.get_queue().updated_at = store.utcnow()
    db.session.commit()
    return jsonify({'status': 'ok'})


@bp.route('/api/plan/events/<int:eid>/assign', methods=['POST'])
@login_required
def event_assign(eid):
    """Nicht zuordenbaren Druck einer Plate zuordnen: Status nachholen und Namen für die Zukunft merken.

    Gilt für alle offenen Hinweise mit demselben Auftragsnamen (z. B. Start und Ende)."""
    ev = db.session.get(PlanPrintEvent, eid) or abort(404)
    plate = db.session.get(PlanPlate, int(_json().get('plate_id') or 0)) or abort(404)
    store.learn_alias(plate.file, ev.subtask_name)
    same = (PlanPrintEvent.query.filter(PlanPrintEvent.kind == 'unmatched', PlanPrintEvent.dismissed.is_(False),
                                        PlanPrintEvent.subtask_name == (ev.subtask_name or ''))
            .order_by(PlanPrintEvent.id).all())
    status = {'start': 'druckt', 'finish': 'gedruckt', 'failed': 'abgebrochen'}
    for e in same or [ev]:
        kind = (e.message or '').split(':', 1)[0]
        if kind in status and not (kind == 'start' and plate.status == 'druckt'):
            store.set_plate_status(plate, status[kind], e.at)
            db.session.add(PlanPrintEvent(kind=kind, at=e.at, subtask_name=e.subtask_name, gcode_file=e.gcode_file,
                                          plate_id=plate.id,
                                          message=f'Plate {plate.plate_index} von {plate.file.printer_file.filename}'
                                                  ' (von Hand zugeordnet)'))
        e.dismissed = True
    store.get_queue().updated_at = store.utcnow()
    db.session.commit()
    return jsonify({'status': 'ok', 'plate_status': plate.status})


def _absence_change(change, series=False):
    """Eine Änderung an den Abwesenheiten ausführen und speichern: change(settings, now) → JSON-Felder.
    Serien (series=True) sind Einstellungen und damit Admins vorbehalten; einmalige Termine und einzelne
    Ausnahmen darf jeder eintragen."""
    if series and not current_user.is_admin:
        return jsonify({'error': 'Serien dürfen nur Admins ändern.'}), 403
    s = store.settings()
    try:
        result = change(s, view.local_now(s))
    except ValueError as err:
        db.session.rollback()
        return jsonify({'error': str(err)}), 400
    except LookupError:
        db.session.rollback()
        return jsonify({'error': 'Diese Abwesenheit gibt es nicht mehr – bitte die Seite neu laden.'}), 404
    store.get_queue().updated_at = store.utcnow()
    db.session.commit()
    return jsonify({'status': 'ok', **(result or {})})


@bp.route('/api/plan/absences/week')
@login_required
def absences_week():
    """Wochenkalender: alle Termine der Woche, in der `start` (YYYY-MM-DD) liegt."""
    s = store.settings()
    now = view.local_now(s)
    return jsonify(absences.week_view(s, absences.monday_of(request.args.get('start'), now), now))


@bp.route('/api/plan/absences/once', methods=['POST'])
@login_required
def once_absence_add():
    d = _json()

    def change(s, now):
        absences.save_once(s, d, now)
        return {'absences': s.plan_absences_once}
    return _absence_change(change)


@bp.route('/api/plan/absences/once/<entry_id>', methods=['PUT', 'DELETE'])
@login_required
def once_absence_edit(entry_id):
    d = _json() if request.method == 'PUT' else None

    def change(s, now):
        if d is None:
            absences.delete_once(s, entry_id, now)
        else:
            absences.save_once(s, d, now, entry_id)
        return {'absences': s.plan_absences_once}
    return _absence_change(change)


@bp.route('/api/plan/absences/series', methods=['POST'])
@login_required
def absence_series_add():
    d = _json()
    return _absence_change(lambda s, now: {'series': absences.save_series(s, d, now)}, series=True)


@bp.route('/api/plan/absences/series/<series_id>', methods=['PUT', 'DELETE'])
@login_required
def absence_series_edit(series_id):
    if request.method == 'DELETE':
        return _absence_change(lambda s, now: absences.delete_series(s, series_id), series=True)
    d = _json()
    return _absence_change(lambda s, now: {'series': absences.save_series(s, d, now, series_id)}, series=True)


@bp.route('/api/plan/absences/series/<series_id>/skip', methods=['POST'])
@login_required
def absence_series_skip(series_id):
    """„Nur dieser Termin“: Tag ausfallen lassen, optional durch einen einmaligen Termin ersetzen."""
    d = _json()
    replace = d.get('replace') if isinstance(d.get('replace'), dict) else None
    return _absence_change(lambda s, now: absences.skip_date(s, series_id, d.get('date'), now, replace))


@bp.route('/api/plan/absences/series/<series_id>/skip/<day>', methods=['DELETE'])
@login_required
def absence_series_restore(series_id, day):
    return _absence_change(lambda s, now: absences.restore_date(s, series_id, day))


@bp.route('/api/plan/absences/present', methods=['POST'])
@login_required
def absences_present():
    """„Bin da“: kurzes Anwesenheitsfenster ab jetzt – darin kann umgerüstet und gestartet werden, danach
    gelten die laufenden Abwesenheiten wieder wie eingetragen."""
    s = store.settings()
    ended = view.mark_present(s, view.local_now(s))
    if ended:
        store.get_queue().updated_at = store.utcnow()
        db.session.commit()
    return jsonify({'status': 'ok', 'ended': ended})


@bp.route('/api/plan/replacement', methods=['POST'])
@login_required
def replacement_set():
    """Wechselspule für eine Spule festlegen (oder mit replacement_id=null wieder automatisch)."""
    d = _json()
    try:
        store.set_replacement_override(int(d.get('spool_id')), int(d['replacement_id']) if d.get('replacement_id') else None)
    except (TypeError, ValueError):
        return jsonify({'error': 'Ungültige Spule'}), 400
    store.get_queue().updated_at = store.utcnow()
    db.session.commit()
    return jsonify({'status': 'ok'})


def _ams_apply_keys(keys):
    """AMS-Belegung nach einem Schritt (Ressourcen-Schlüssel) als manuellen Stand übernehmen (nur ohne MQTT).
    Mit MQTT meldet der Drucker die Belegung selbst und die Spulen ordnet allein der Nutzer zu – dann wird
    nichts verändert, nur die tatsächliche Belegung laut seiner Zuordnung zurückgegeben (sonst None)."""
    s = store.settings()
    ws = _worker_state()
    mqtt = (ws.printer_state or {}).get('ams_slots')
    if s.plan_ams_source != 'manuell' and mqtt:
        return store.mqtt_ams_keys(mqtt)
    spools, _ = _spools()
    by_id = view.spool_map(spools)
    slots = store.ams_manual_slots()
    for i, key in enumerate((keys or [])[:4]):
        slot = slots[i]
        if isinstance(key, str) and key.startswith('unknown:'):
            continue
        if slot.spoolman_spool_id and key != f'spool:{slot.spoolman_spool_id}':
            store.spools_left_ams([slot.spoolman_spool_id])
        if not key:
            slot.state, slot.spoolman_spool_id, slot.material, slot.color = 'leer', None, '', ''
        elif key.startswith('spool:'):
            sid = int(key.split(':')[1])
            sp = by_id.get(sid) or {}
            cols = sp.get('colors') or []
            slot.state, slot.spoolman_spool_id = 'belegt', sid
            slot.material = sp.get('material') or ''
            slot.color = cols[0] if cols else ''
        elif key.startswith('mat:'):
            _, mat, col = key.split(':', 2)
            slot.state, slot.spoolman_spool_id = 'belegt', None
            slot.material, slot.color = mat, '' if col == '------' else col
        slot.updated_at = store.utcnow()
    s.plan_ams_source = 'manuell'
    return None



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
        'refill': sp.get('refill'), 'verpackt': sp.get('verpackt'),
        'vendor': sp.get('vendor') or '', 'color_name': color_name((sp.get('colors') or [''])[0]),
        'needs_reel': needs_empty_reel(sp), 'reel_type': sp.get('reel_type'),
    }


def _open_plan_spool_ids(exclude_filament_id=None):
    """Spulen, die offenen Plates zugeordnet sind (für den Leerspulen-Bedarf)."""
    q = (db.session.query(PlanPlateFilament.spoolman_spool_id).join(PlanPlate).join(PlanFile)
         .filter(PlanPlate.status.in_(store.OPEN_STATES), PlanFile.archived.is_(False),
                 PlanPlateFilament.spoolman_spool_id.isnot(None)))
    if exclude_filament_id is not None:
        q = q.filter(PlanPlateFilament.id != exclude_filament_id)
    return [row[0] for row in q.all()]


@bp.route('/api/plan/filaments/<int:fid>')
@login_required
def filament_detail(fid):
    f = db.session.get(PlanPlateFilament, fid) or abort(404)
    spools, err = _spools()
    s = store.settings()
    sure, unsure = s.plan_color_sure or 10.0, s.plan_color_unsure or 25.0
    by_id = view.spool_map(spools)
    live = by_id.get(f.spoolman_spool_id)
    active = [sp for sp in spools if not sp.get('archived')]
    rows = [_spool_row(sp, f) for sp in active]
    order = {sp['id']: suggestion_key(color_cost(f.color, sp), sp, f.used_g or 0, sure) for sp in active}
    rows.sort(key=lambda r: (not r['material_ok'], order[r['id']]))
    # Vorschläge live berechnen (die beim Einlesen gespeicherten können veraltet sein)
    sugg = suggestions_for({'material': f.material, 'color': f.color, 'used_g': f.used_g}, active, unsure,
                           sure=sure)
    siblings = [{'slicer_id': o.slicer_filament_id, 'color': o.color, 'used_g': o.used_g}
                for o in f.plate.filaments
                if o.id != f.id and o.spoolman_spool_id and o.spoolman_spool_id == f.spoolman_spool_id]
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
        # Zentrale Nachfüllspule der zugeordneten Spule (gilt für alle Drucke mit dieser Spule)
        'refill_for': ({'spool_id': f.spoolman_spool_id,
                        'label': store.resource_info(f'spool:{f.spoolman_spool_id}', by_id)['label'],
                        'current': store.replacement_overrides().get(f.spoolman_spool_id),
                        'buffer': s.plan_refill_buffer_g if s.plan_refill_buffer_g is not None else 30.0,
                        'candidates': view.replacement_candidates(live, spools, unsure)}
                       if live and not live.get('archived') else None),
        'spool_gone': bool(f.spoolman_spool_id and (live is None or live.get('archived'))),
        'siblings': siblings,
        'suggestions': [dict(x, name=by_id[x['spool_id']]['name'], colors=by_id[x['spool_id']].get('colors'),
                             remaining=by_id[x['spool_id']].get('remaining_weight'),
                             refill=by_id[x['spool_id']].get('refill'),
                             needs_reel=needs_empty_reel(by_id[x['spool_id']]))
                        for x in sugg],
        'snapshot_assign': f.snapshot_assign,
        'snapshot_start': f.snapshot_start,
        'live': spool_snapshot(live) if live else None,
        'spools': rows,
        'reels': reel_summary(spools, _open_plan_spool_ids(exclude_filament_id=f.id)) if spools else None,
        'spoolman_error': err,
        'sure': sure,
        'unsure': unsure,
    })


@bp.route('/api/plan/filaments/<int:fid>/assign', methods=['POST'])
@login_required
def filament_assign(fid):
    f = db.session.get(PlanPlateFilament, fid) or abort(404)
    d = _json()
    spool_id = d.get('spool_id')
    if spool_id in (None, '', 0):
        store.assign_spool(f, None)
    else:
        spools, err = _spools()
        sp = view.spool_map(spools).get(int(spool_id))
        if not sp or sp.get('archived'):
            return jsonify({'error': err or 'Spule nicht gefunden'}), 404
        if int(spool_id) != f.spoolman_spool_id or f.match_state != 'manuell':
            store.assign_spool(f, sp)
    store.get_queue().updated_at = store.utcnow()
    db.session.commit()
    return jsonify({'status': 'ok', 'match_state': f.match_state})


# ── Plan (Queue) & AMS ───────────────────────────────────────────────────

@bp.route('/api/plan/queue', methods=['POST'])
@login_required
def queue_action():
    d = _json()
    action = d.get('action')
    ids = [int(x) for x in d.get('entry_ids') or []]
    if action == 'add':
        n = store.queue_add([int(x) for x in d.get('plate_ids') or []])
    elif action == 'remove':
        n = store.queue_remove(ids)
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
    elif action == 'pin':
        pos = d.get('position')
        n = int(store.queue_set_pin(int(d.get('entry_id')), int(pos) if pos not in (None, '') else None))
    elif action == 'pin_move':
        e = store.queue_entry(d.get('entry_id'))
        if e is None or not e.pin_position:
            return jsonify({'error': 'Eintrag ist nicht fixiert'}), 400
        n = int(store.queue_set_pin(e.id, max(1, e.pin_position + (-1 if d.get('dir') == 'up' else 1))))
    elif action in ('skip', 'unskip'):
        n = int(store.queue_set_skipped(int(d.get('entry_id')), action == 'skip'))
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
        if slot.spoolman_spool_id and slot.spoolman_spool_id != (int(spool_id) if spool_id else None):
            store.spools_left_ams([slot.spoolman_spool_id])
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


@bp.route('/api/plan/ams/assign', methods=['POST'])
@login_required
def ams_assign():
    """AMS-Slots (MQTT) Spulen zuordnen: {slots: [{slot, spool_id|null}]}."""
    trays = {t.get('slot'): t for t in (_worker_state().printer_state or {}).get('ams_slots') or []}
    n = 0
    for row in _json().get('slots') or []:
        try:
            i = int(row.get('slot'))
        except (TypeError, ValueError):
            continue
        tray = trays.get(i)
        if not 0 <= i < 4 or tray is None:
            continue
        sid = row.get('spool_id')
        store.assign_mqtt_slot(i, int(sid) if sid not in (None, '') else None, tray)
        n += 1
    store.get_queue().updated_at = store.utcnow()
    db.session.commit()
    return jsonify({'status': 'ok', 'count': n})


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


@bp.route('/api/plan/checks', methods=['POST'])
@login_required
def plan_checks():
    """Handy-Ansicht: vorbereitete Spulen / erledigte AMS-Wechsel abhaken (für alle Browser)."""
    d = _json()
    keys = d.get('keys') if isinstance(d.get('keys'), list) else [d.get('key')]
    keys = [k for k in keys if k]
    if not keys or not store.set_checks(d.get('kind'), keys, bool(d.get('checked'))):
        return jsonify({'error': 'Ungültige Anfrage'}), 400
    return jsonify({'status': 'ok'})


@bp.route('/api/plan/recalc', methods=['POST'])
@login_required
def plan_recalc():
    """Eingefrorenen Plan verwerfen – der Planer rechnet mit dem aktuellen AMS neu."""
    q = store.get_queue()
    q.plan_state = None
    q.updated_at = store.utcnow()
    db.session.commit()
    return jsonify({'status': 'ok'})


def _plan_stamp(ws):
    """Fingerabdruck der Planer-Seiten: ändert sich bei Planänderung, neuen AMS-Daten, Druckstart/-ende
    oder Verbindungswechsel. Fortschritt und Restzeit gehören nicht dazu – die aktualisiert die Seite live."""
    q = store.get_queue()
    last_event = PlanPrintEvent.query.order_by(PlanPrintEvent.id.desc()).first()
    ps = ws.printer_state or {}
    return '|'.join(str(x) for x in [
        q.updated_at, last_event.id if last_event else 0,
        (ps.get('ams_slots_stamp') or ''), (ps.get('nozzle_stamp') or ''), (ps.get('job') or {}).get('gcode_state'),
        ws.mqtt_status == 'verbunden',
        db.session.query(db.func.max(PlanPlate.status_changed_at)).scalar(),
        db.session.query(db.func.max(PlanAmsSlot.updated_at)).scalar(),
        db.session.query(db.func.count(PlanFile.id)).scalar(),
        db.session.query(db.func.max(PlanFile.parsed_at)).scalar(),
    ])


def _live_job(job, settings):
    """Fortschritt des laufenden Drucks, fertig formatiert für die Live-Anzeige."""
    if job.get('gcode_state') not in ('RUNNING', 'PAUSE', 'PREPARE'):
        return None
    out = {'percent': job.get('mc_percent'), 'remaining': '', 'finish_hm': '', 'finish_wtag': ''}
    try:
        minutes = int(job.get('mc_remaining_time') or 0)
    except (TypeError, ValueError):
        minutes = 0
    if minutes:
        finish = view.local_now(settings) + timedelta(minutes=minutes)
        out.update(remaining=_dauer(minutes * 60), finish_hm=finish.strftime('%H:%M'), finish_wtag=_wtag(finish))
    return out


def _page_state(s):
    """Fingerabdruck und Planungsstand für eine Planer-Seite. Wird vor dem Aufbau der Seite ermittelt:
    Ändert sich währenddessen etwas, weicht der Fingerabdruck ab und die Seite lädt sich neu."""
    return {'plan_stamp': _plan_stamp(_worker_state()), 'plan_stand': view.local_now(s)}


@bp.route('/api/plan/status')
@login_required
def status():
    """Kleiner Status für die automatische Aktualisierung der Seiten."""
    ws = _worker_state()
    job = (ws.printer_state or {}).get('job')
    return jsonify({'stamp': _plan_stamp(ws), 'mqtt_status': ws.mqtt_status, 'job': job,
                    'live': _live_job(job or {}, store.settings())})


def register(app):
    app.register_blueprint(bp)
