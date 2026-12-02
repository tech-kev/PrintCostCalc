"""Datenbank-Logik der Druckplanung (ohne Flask-Routen).

Alle Funktionen erwarten einen aktiven App-Kontext.
"""
import logging
import re
from datetime import datetime, timezone

from models import (PLAN_PRIORITIES, PlanAmsSlot, PlanFile, PlanPlate, PlanPlateFilament,
                    PlanProject, PlanQueue, PlanQueueEntry, PrinterFile, Settings, db)
from utils.colors import color_name, norm_hex
from utils.plan_match import find_replacement, match_filaments, parse_locations
from utils.spoolman import get_spools_cached, spool_snapshot

logger = logging.getLogger(__name__)

OPEN_STATES = ('offen', 'abgebrochen')
PRIORITY_RANK = {'normal': 0, 'hoch': 1, 'dringend': 2}


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def settings():
    s = Settings.query.first()
    if not s:
        s = Settings()
        db.session.add(s)
        db.session.commit()
    return s


def display_name(filename):
    base = (filename or '').rsplit('/', 1)[-1]
    return re.sub(r'\.(gcode\.3mf|3mf)$', '', base, flags=re.IGNORECASE)


def effective_priority(plan_file):
    if plan_file.priority in PLAN_PRIORITIES:
        return plan_file.priority
    if plan_file.project and plan_file.project.priority in PLAN_PRIORITIES:
        return plan_file.project.priority
    return 'normal'


# ── Übernahme aus dem FTP-Sync ───────────────────────────────────────────

def ensure_plan_file(printer_file):
    pf = printer_file.plan_file
    if pf is None:
        pf = PlanFile(printer_file=printer_file, on_printer=True, needs_reparse=False)
        db.session.add(pf)
        db.session.flush()
    return pf


def ingest_parse_result(printer_file, parse_result, spools=None):
    """Plates/Filamente aus dem Parser-Ergebnis übernehmen (neu oder Neu einlesen).

    Status, Zeitstempel und manuelle Zuordnungen bleiben erhalten, wenn Plate-Index
    bzw. Slicer-Filament-ID gleich bleiben.
    """
    pf = ensure_plan_file(printer_file)
    plates_in = parse_result.get('plates') or []
    old = {p.plate_index: p for p in pf.plates}
    keep = set()
    for pdata in plates_in:
        plate = old.get(pdata['index'])
        if plate is None:
            plate = PlanPlate(file=pf, plate_index=pdata['index'], status='offen')
            db.session.add(plate)
        keep.add(pdata['index'])
        plate.print_seconds = int(pdata.get('print_seconds') or 0)
        plate.weight_g = float(pdata.get('weight_g') or 0)
        plate.preview_image = pdata.get('preview_image')
        old_fils = {f.slicer_filament_id: f for f in plate.filaments}
        seen = set()
        for fdata in pdata.get('filaments') or []:
            fil = old_fils.get(fdata['slicer_id'])
            if fil is None:
                fil = PlanPlateFilament(plate=plate, slicer_filament_id=fdata['slicer_id'],
                                        match_state='keine')
                db.session.add(fil)
            changed = (fil.material != fdata['material'] or fil.color != fdata['color'])
            fil.material = fdata['material']
            fil.color = fdata['color']
            fil.used_g = fdata['used_g']
            fil.used_m = fdata['used_m']
            fil.tray_info_idx = fdata.get('tray_info_idx') or ''
            if changed and fil.match_state == 'manuell':
                fil.match_state = 'keine'
                fil.spoolman_spool_id = None
                fil.spool_location = ''
            seen.add(fdata['slicer_id'])
        for sid, fil in old_fils.items():
            if sid not in seen:
                db.session.delete(fil)
    for idx, plate in old.items():
        if idx not in keep:
            PlanQueueEntry.query.filter_by(plate_id=plate.id).delete()
            db.session.delete(plate)
    pf.needs_reparse = False
    pf.parse_error = ''
    pf.parsed_at = utcnow()
    pf.on_printer = True
    db.session.flush()
    try:
        auto_match_file(pf, spools=spools)
    except Exception as e:
        logger.warning("Automatische Zuordnung für '%s' fehlgeschlagen: %s", printer_file.filename, e)
    db.session.commit()
    return pf


def mark_presence(present_filenames):
    """on_printer anhand der aktuellen Dateiliste setzen. Dateien bleiben im Tool."""
    present = set(present_filenames)
    changed = 0
    for pf in PlanFile.query.join(PrinterFile).all():
        now_present = pf.printer_file.filename in present
        if pf.on_printer != now_present:
            pf.on_printer = now_present
            changed += 1
    if changed:
        db.session.commit()
    return changed


# ── Zuordnung ────────────────────────────────────────────────────────────

def _spools_or_none(spools):
    if spools is not None:
        return spools, None
    s = settings()
    return get_spools_cached(s.spoolman_url)


def auto_match_file(plan_file, spools=None, force=False):
    """Automatische Zuordnung für alle Filamente einer Datei (manuelle bleiben)."""
    spools, err = _spools_or_none(spools)
    if err and not spools:
        return False
    s = settings()
    locations = parse_locations(plan_file.printer_file.filename)
    by_id = {sp['id']: sp for sp in spools}
    # Pro Plate matchen: jede Plate nutzt die Orte aus dem Dateinamen
    for plate in plan_file.plates:
        fils = [f for f in plate.filaments if force or f.match_state != 'manuell']
        if not fils:
            continue
        res = match_filaments([{'key': f.id, 'material': f.material, 'color': f.color, 'used_g': f.used_g}
                               for f in fils],
                              spools, locations, sure=s.plan_color_sure or 10.0,
                              unsure=s.plan_color_unsure or 25.0)
        for f in fils:
            r = res.get(f.id)
            if not r:
                continue
            f.match_state = r['state']
            f.match_delta_e = r['delta_e']
            f.suggestions = r['suggestions']
            if r['spool_id'] is not None:
                if f.spoolman_spool_id != r['spool_id'] or not f.snapshot_assign:
                    f.snapshot_assign = spool_snapshot(by_id.get(r['spool_id']))
                f.spoolman_spool_id = r['spool_id']
                f.spool_location = r['location']
            else:
                f.spoolman_spool_id = None
                f.spool_location = ''
                f.snapshot_assign = None
    return True


def assign_spool(filament, spool):
    """Manuelle Zuordnung (oder Bestätigung eines Vorschlags)."""
    if spool is None:
        filament.spoolman_spool_id = None
        filament.spool_location = ''
        filament.match_state = 'keine'
        filament.match_delta_e = None
        filament.snapshot_assign = None
        return
    from utils.plan_match import color_cost
    filament.spoolman_spool_id = spool['id']
    filament.spool_location = str(spool.get('location') or '')
    filament.match_state = 'manuell'
    filament.match_delta_e = round(color_cost(filament.color, spool), 1)
    filament.snapshot_assign = spool_snapshot(spool)


# ── Berechnete Werte ─────────────────────────────────────────────────────

def plate_is_open(plate):
    return plate.status in OPEN_STATES


def file_stats(pf):
    plates = pf.plates
    total = len(plates)
    done = sum(1 for p in plates if p.status == 'gedruckt')
    open_plates = [p for p in plates if plate_is_open(p)]
    return {
        'total': total,
        'done': done,
        'printing': any(p.status == 'druckt' for p in plates),
        'rest_s': sum(p.print_seconds for p in open_plates),
        'rest_g': round(sum(p.weight_g for p in open_plates), 1),
    }


def project_stats(files):
    total = sum(len(f.plates) for f in files)
    done = sum(1 for f in files for p in f.plates if p.status == 'gedruckt')
    printing = any(p.status == 'druckt' for f in files for p in f.plates)
    open_plates = [p for f in files for p in f.plates if plate_is_open(p)]
    if total and done == total:
        status = 'fertig'
    elif done or printing or any(p.status == 'abgebrochen' for f in files for p in f.plates):
        status = 'in Arbeit'
    else:
        status = 'offen'
    return {
        'total': total, 'done': done, 'printing': printing, 'status': status,
        'percent': int(round(100 * done / total)) if total else 0,
        'rest_s': sum(p.print_seconds for p in open_plates),
        'rest_g': round(sum(p.weight_g for p in open_plates), 1),
        'files': len(files),
    }


def set_plate_status(plate, status, when=None):
    when = when or utcnow()
    plate.status = status
    plate.status_changed_at = when
    if status == 'druckt':
        plate.started_at = when
    elif status == 'gedruckt':
        plate.printed_at = when
    elif status == 'offen':
        plate.printed_at = None


# ── Plan (Queue) ─────────────────────────────────────────────────────────

def get_queue():
    q = db.session.get(PlanQueue, 1)
    if q is None:
        q = PlanQueue(id=1, name='Plan')
        db.session.add(q)
        db.session.commit()
    return q


def queue_add(plate_ids):
    q = get_queue()
    existing = {e.plate_id for e in q.entries}
    pos = max([e.position for e in q.entries] or [0])
    added = 0
    for pid in plate_ids:
        if pid in existing:
            continue
        pos += 1
        db.session.add(PlanQueueEntry(queue=q, plate_id=pid, position=pos))
        existing.add(pid)
        added += 1
    q.updated_at = utcnow()
    db.session.commit()
    return added


def queue_remove(plate_ids):
    q = get_queue()
    n = PlanQueueEntry.query.filter(PlanQueueEntry.queue_id == q.id,
                                    PlanQueueEntry.plate_id.in_(list(plate_ids))).delete(synchronize_session=False)
    q.updated_at = utcnow()
    db.session.commit()
    return n


def queue_set_pin(plate_id, position):
    """Plate an Position (1-basiert) fixieren oder mit None lösen. Belegte Position → Tausch."""
    q = get_queue()
    entries = {e.plate_id: e for e in q.entries}
    e = entries.get(plate_id)
    if e is None:
        return False
    if position is not None:
        position = max(1, int(position))
        other = next((x for x in q.entries if x.pin_position == position and x is not e), None)
        if other is not None:
            other.pin_position = e.pin_position
    e.pin_position = position
    q.updated_at = utcnow()
    db.session.commit()
    return True


def queue_set_order(plate_ids):
    """Reihenfolge der offenen Einträge übernehmen (z. B. die berechnete), damit der Plan stabil bleibt."""
    q = get_queue()
    entries = {e.plate_id: e for e in q.entries}
    pos = 0
    for pid in plate_ids:
        e = entries.get(pid)
        if e:
            pos += 1
            e.position = pos
    for e in sorted(q.entries, key=lambda e: e.position):
        if e.plate_id not in plate_ids:
            pos += 1
            e.position = pos


# ── Ressourcen für den Planer ────────────────────────────────────────────

def filament_resource_key(f):
    if f.spoolman_spool_id and f.match_state in ('auto_sicher', 'auto_unsicher', 'manuell'):
        return f'spool:{f.spoolman_spool_id}'
    return f'mat:{(f.material or "?").upper()}:{norm_hex(f.color) or "------"}'


def spool_title(sp):
    """Anzeigename einer Spule aus Spoolman, z. B. 'Matte Latte Brown PLA'."""
    name = (sp.get('filament_name') or sp.get('name') or f"Spule #{sp.get('id')}").strip()
    mat = (sp.get('material') or '').strip()
    if mat and mat.upper() not in name.upper():
        name = f'{name} {mat}'
    return name


def resource_info(key, spool_by_id):
    if key.startswith('spool:'):
        sid = int(key.split(':')[1])
        sp = spool_by_id.get(sid)
        if sp:
            colors = sp.get('colors') or []
            col = colors[0] if colors else norm_hex(sp.get('color_hex'))
            loc = str(sp.get('location') or '')
            title = spool_title(sp)
            short_name = (sp.get('filament_name') or sp.get('name') or f'Spule #{sid}').strip()
            gone = bool(sp.get('archived'))
            label = f'Ort {loc} ({title})' if loc else f'{title} (ohne Ort)'
            if gone:
                label += ' – archiviert'
            return {'label': label, 'name': short_name, 'short': loc or f'#{sid}', 'color': col, 'colors': colors,
                    'material': sp.get('material') or '', 'location': loc, 'spool_id': sid,
                    'remaining': sp.get('remaining_weight'), 'assigned': True, 'spool': sp,
                    'archived': gone, 'refill': sp.get('refill')}
        return {'label': f'Spule #{sid} (nicht mehr in Spoolman)', 'name': f'Spule #{sid}', 'short': f'#{sid}',
                'color': '', 'colors': [], 'material': '', 'location': '', 'spool_id': sid, 'remaining': None,
                'assigned': True, 'archived': True}
    _, mat, col = key.split(':', 2)
    col = '' if col == '------' else col
    cname = color_name(col) if col else 'unbekannte Farbe'
    return {'label': f'≈ {cname} {mat} (nicht zugeordnet)', 'name': f'≈ {cname}', 'short': '?', 'color': col,
            'colors': [col] if col else [], 'material': mat, 'location': '', 'spool_id': None,
            'remaining': None, 'assigned': False}


def stale_filaments(spool_by_id):
    """Filamente offener Plates, deren zugeordnete Spule archiviert oder aus Spoolman verschwunden ist."""
    out = []
    q = (PlanPlateFilament.query.join(PlanPlate).join(PlanFile)
         .filter(PlanPlate.status.in_(OPEN_STATES + ('druckt',)),
                 PlanPlateFilament.spoolman_spool_id.isnot(None)))
    for f in q.all():
        sp = spool_by_id.get(f.spoolman_spool_id)
        if sp is None or sp.get('archived'):
            out.append(f)
    return out


def refresh_stale_assignments(spools):
    """Weggefallene Spulen neu zuordnen (über die Orte im Dateinamen, wie beim Einlesen).

    Klappt das nicht (z. B. ohne Ort im Namen oder Ort leer), bleibt die Zuordnung offen –
    das Filament erscheint dann als "nicht zugeordnet"/"Vorschlag" und wird manuell zugeordnet.
    Nur mit vollständiger Spulenliste aufrufen (Spoolman erreichbar). Gibt die Anzahl zurück."""
    if not spools:
        return 0
    by_id = {sp['id']: sp for sp in spools}
    stale = stale_filaments(by_id)
    if not stale:
        return 0
    s = settings()
    by_plate = {}
    for f in stale:
        by_plate.setdefault(f.plate, []).append(f)
    for plate, fils in by_plate.items():
        locations = parse_locations(plate.file.printer_file.filename)
        res = match_filaments([{'key': f.id, 'material': f.material, 'color': f.color, 'used_g': f.used_g}
                               for f in fils], spools, locations, sure=s.plan_color_sure or 10.0,
                              unsure=s.plan_color_unsure or 25.0)
        for f in fils:
            r = res.get(f.id) or {}
            old = f.spoolman_spool_id
            if r.get('spool_id') is not None:
                f.match_state = r['state']
                f.spoolman_spool_id = r['spool_id']
                f.spool_location = r['location']
                f.match_delta_e = r['delta_e']
                f.snapshot_assign = spool_snapshot(by_id.get(r['spool_id']))
                f.suggestions = []
            else:
                f.match_state = r.get('state') or 'keine'
                f.spoolman_spool_id = None
                f.spool_location = ''
                f.match_delta_e = None
                f.snapshot_assign = None
                f.suggestions = r.get('suggestions') or []
            logger.info("Druckplanung: Spule #%s weggefallen – Filament %s jetzt %s (%s)",
                        old, f.id, f.spoolman_spool_id, f.match_state)
    db.session.commit()
    return len(stale)


def forecast_by_spool(plates, spool_by_id, spools, unsure):
    """Prognose pro Spule: Gramm aller gegebenen (offenen) Plates gegen remaining_weight."""
    need = {}
    for plate in plates:
        for f in plate.filaments:
            key = filament_resource_key(f)
            if key.startswith('spool:'):
                need[key] = need.get(key, 0.0) + (f.used_g or 0.0)
    rows = []
    for key, g in need.items():
        info = resource_info(key, spool_by_id)
        rem = info.get('remaining')
        row = {'key': key, 'info': info, 'needed': round(g, 1), 'remaining': rem,
               'ok': None if rem is None else g <= rem + 1e-6, 'replacement': None}
        if rem is not None and g > rem + 1e-6 and info.get('spool'):
            row['replacement'] = find_replacement(info['spool'], g - rem, spools, unsure=unsure)
        rows.append(row)
    rows.sort(key=lambda r: (r['ok'] is not False, r['info']['label']))
    return rows


def ams_manual_slots():
    slots = {s.slot: s for s in PlanAmsSlot.query.all()}
    out = []
    for i in range(4):
        s = slots.get(i)
        if s is None:
            s = PlanAmsSlot(slot=i, state='leer')
            db.session.add(s)
        out.append(s)
    db.session.commit()
    return out
