"""Aufbereitung der Druckplanung für die Oberfläche (Ordneransicht und Planer)."""
from datetime import datetime, timedelta, timezone
from datetime import time as dtime

from models import PlanFile, PlanPlate, PlanProject, PrinterFile, db
from utils import plan_store as store
from utils.colors import delta_e, norm_hex
from utils.plan_match import material_key
from utils.planner import Config, Item, fmt_duration, parse_hhmm, plan

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None


def local_now(settings):
    tzname = getattr(settings, 'plan_timezone', None) or 'Europe/Berlin'
    if ZoneInfo:
        try:
            return datetime.now(ZoneInfo(tzname)).replace(tzinfo=None)
        except Exception:
            pass
    return datetime.now()


def to_local(dt, settings):
    """UTC (naiv, aus der DB) → lokale Zeit (naiv)."""
    if dt is None:
        return None
    tzname = getattr(settings, 'plan_timezone', None) or 'Europe/Berlin'
    if ZoneInfo:
        try:
            return dt.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(tzname)).replace(tzinfo=None)
        except Exception:
            pass
    return dt


def spool_map(spools):
    return {s['id']: s for s in spools or []}


# ── Ordneransicht ────────────────────────────────────────────────────────

FILTERS = {
    'alle': 'Alle',
    'offen': 'Offen',
    'gedruckt': 'Gedruckt',
    'unsicher': 'Unsicher zugeordnet',
    'fehlt': 'Nicht mehr auf Drucker',
}


def file_matches_filter(pf, flt):
    if flt == 'offen':
        return any(store.plate_is_open(p) or p.status == 'druckt' for p in pf.plates) or not pf.plates
    if flt == 'gedruckt':
        return any(p.status == 'gedruckt' for p in pf.plates)
    if flt == 'unsicher':
        return any(f.match_state in ('auto_unsicher', 'vorschlag', 'keine')
                   for p in pf.plates for f in p.filaments)
    if flt == 'fehlt':
        return not pf.on_printer
    return True


def overview(project_sel='alle', flt='offen', show_archive=False):
    projects = PlanProject.query.order_by(PlanProject.sort_order, PlanProject.id).all()
    files = (PlanFile.query.join(PrinterFile)
             .order_by(PlanFile.sort_order, PrinterFile.modified_at.desc().nullslast(), PlanFile.id.desc()).all())
    active_files = [f for f in files if not f.archived]
    proj_rows = []
    for p in projects:
        if p.archived and not show_archive:
            continue
        pfiles = [f for f in files if f.project_id == p.id and f.archived == bool(show_archive)]
        stats = store.project_stats([f for f in files if f.project_id == p.id])
        proj_rows.append({'project': p, 'stats': stats, 'count': len(pfiles)})
    unsorted_files = [f for f in files if f.project_id is None]
    unsorted = {'stats': store.project_stats(unsorted_files),
                'count': len([f for f in unsorted_files if f.archived == bool(show_archive)])}

    if project_sel == 'unsortiert':
        sel_files = unsorted_files
    elif project_sel not in (None, '', 'alle'):
        try:
            pid = int(project_sel)
        except ValueError:
            pid = None
        sel_files = [f for f in files if f.project_id == pid]
    else:
        sel_files = files
    # Archivansicht zeigt nur archivierte Dateien, die normale Ansicht nur aktive
    shown = [f for f in sel_files if f.archived == bool(show_archive) and file_matches_filter(f, flt)]
    return {
        'projects': proj_rows,
        'unsorted': unsorted,
        'all_stats': store.project_stats(active_files),
        'files': shown,
        'pending_reparse': sum(1 for f in files if f.needs_reparse),
    }


# ── Planer ───────────────────────────────────────────────────────────────

def plate_label(plate):
    name = store.display_name(plate.file.printer_file.filename)
    if len(plate.file.plates) > 1:
        return f'{name} – Plate {plate.plate_index}'
    return name


def available_plates():
    """Alle offenen (auch abgebrochenen) Plates nicht archivierter Dateien."""
    plates = (PlanPlate.query.join(PlanFile)
              .filter(PlanFile.archived.is_(False), PlanPlate.status.in_(store.OPEN_STATES)).all())
    return plates


def _slot_from_tray(tray, candidates, used, unsure):
    """MQTT/manueller Slot → benötigte Ressource über Material + Farbe, sonst 'unbekannt'."""
    mat = material_key(tray.get('material'))
    col = norm_hex(tray.get('color'))
    best = None
    for key, info in candidates.items():
        if key in used:
            continue
        if material_key(info.get('material')) != mat:
            continue
        cols = info.get('colors') or ([info['color']] if info.get('color') else [])
        ds = [d for d in (delta_e(col, c) for c in cols) if d is not None]
        if not ds:
            continue
        d = min(ds)
        if d <= unsure and (best is None or (d, key) < best[0]):
            best = ((d, key), key)
    return best[1] if best else None


def initial_ams(settings, worker_state, resources, spool_by_id):
    """Startzustand der 4 Slots + Beschreibung für die Oberfläche."""
    unsure = settings.plan_color_unsure or 25.0
    ps = (worker_state.printer_state or {}) if worker_state else {}
    mqtt_slots = ps.get('ams_slots')
    source = 'manuell'
    trays = []
    if settings.plan_ams_source != 'manuell' and mqtt_slots:
        source = 'mqtt'
        trays = [{'slot': t.get('slot'), 'empty': t.get('empty'), 'material': t.get('material'),
                  'color': t.get('color'), 'spool_id': None, 'tray_info_idx': t.get('tray_info_idx')}
                 for t in mqtt_slots][:4]
    else:
        for s in store.ams_manual_slots():
            trays.append({'slot': s.slot, 'empty': s.state != 'belegt', 'material': s.material,
                          'color': s.color, 'spool_id': s.spoolman_spool_id})
    while len(trays) < 4:
        trays.append({'slot': len(trays), 'empty': True})
    keys = []
    used = set()
    for i, t in enumerate(trays[:4]):
        if t.get('empty'):
            keys.append(None)
            continue
        if t.get('spool_id'):
            key = f'spool:{t["spool_id"]}'
            if key not in resources:
                resources[key] = store.resource_info(key, spool_by_id)
            keys.append(key)
            used.add(key)
            continue
        key = _slot_from_tray(t, resources, used, unsure)
        if key:
            used.add(key)
            keys.append(key)
        else:
            keys.append(f'unknown:{i}')
    return keys, trays, source


def build_planner(settings, worker_state, spools, spool_err):
    q = store.get_queue()
    entries = sorted(q.entries, key=lambda e: e.position)
    in_plan_ids = [e.plate_id for e in entries]
    spool_by_id = spool_map(spools)
    open_entries = [e for e in entries if e.plate and store.plate_is_open(e.plate)
                    and not e.plate.file.archived]
    printing = [e for e in entries if e.plate and e.plate.status == 'druckt']
    done = [e for e in entries if e.plate and e.plate.status == 'gedruckt']

    resources = {}
    items = []
    for e in open_entries:
        plate = e.plate
        res_keys, grams = [], {}
        for f in plate.filaments:
            key = store.filament_resource_key(f)
            if key not in resources:
                resources[key] = store.resource_info(key, spool_by_id)
            if key not in res_keys:
                res_keys.append(key)
            grams[key] = grams.get(key, 0.0) + (f.used_g or 0.0)
        items.append(Item(id=plate.id, label=plate_label(plate), duration_s=plate.print_seconds,
                          resources=res_keys, grams=grams, priority=store.effective_priority(plate.file),
                          preview=plate.preview_image, meta={'plate': plate}))

    init_keys, trays, ams_source = initial_ams(settings, worker_state, resources, spool_by_id)

    now = local_now(settings)
    # Läuft gerade ein Druck, beginnt der Plan erst nach dessen Ende
    ps = (worker_state.printer_state or {}) if worker_state else {}
    job = ps.get('job') or {}
    if job.get('gcode_state') in ('RUNNING', 'PAUSE', 'PREPARE') and job.get('mc_remaining_time'):
        try:
            now = now + timedelta(minutes=int(job['mc_remaining_time']))
        except (TypeError, ValueError):
            pass

    cfg = Config(
        mode='nacht' if settings.plan_mode == 'nacht' else 'wechsel',
        now=now,
        night_start=parse_hhmm(settings.plan_night_start, dtime(22, 0)),
        night_end=parse_hhmm(settings.plan_night_end, dtime(7, 0)),
        night_min_s=int((settings.plan_night_min_hours or 0) * 3600),
        change_s=int((settings.plan_change_minutes or 0) * 60),
    )
    unsure = settings.plan_color_unsure or 25.0

    def replacement_for(key, needed_g):
        info = resources.get(key) or {}
        sp = info.get('spool')
        if not sp:
            return None
        used_ids = {r.get('spool_id') for r in resources.values() if r.get('spool_id')}
        from utils.plan_match import find_replacement
        rep = find_replacement(sp, needed_g, spools, unsure=unsure, exclude_ids=used_ids)
        if not rep:
            return None
        new_key = f'spool:{rep["id"]}'
        return new_key, store.resource_info(new_key, spool_by_id)

    result = plan(items, resources, init_keys, cfg,
                  base_order=[e.plate_id for e in open_entries], replacement_for=replacement_for)

    # Berechnete Reihenfolge merken → bei der nächsten Berechnung stabil
    if result['order'] != [e.plate_id for e in open_entries][:len(result['order'])]:
        store.queue_set_order(result['order'])
        db.session.commit()

    avail = [p for p in available_plates() if p.id not in set(in_plan_ids)]
    groups = {}
    for p in avail:
        proj = p.file.project
        key = proj.id if proj else 0
        groups.setdefault(key, {'project': proj, 'plates': []})['plates'].append(p)
    group_list = sorted(groups.values(), key=lambda g: (
        g['project'] is None, g['project'].sort_order if g['project'] else 0,
        g['project'].id if g['project'] else 0))
    for g in group_list:
        g['plates'].sort(key=lambda p: (-store.PRIORITY_RANK.get(store.effective_priority(p.file), 0),
                                        plate_label(p)))
        g['rest_s'] = sum(p.print_seconds for p in g['plates'])

    return {
        'result': result,
        'resources': result['resources'],
        'groups': group_list,
        'available_count': len(avail),
        'open_entries': open_entries,
        'printing': printing,
        'done': done,
        'init_keys': init_keys,
        'trays': trays,
        'ams_source': ams_source,
        'now': now,
        'config': cfg,
        'spool_err': spool_err,
        'fmt_duration': fmt_duration,
    }
