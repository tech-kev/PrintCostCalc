"""Datenbank-Logik der Druckplanung (ohne Flask-Routen).

Alle Funktionen erwarten einen aktiven App-Kontext.
"""
import logging
import re
from datetime import datetime, timezone

from models import (PLAN_PRIORITIES, PlanAmsSlot, PlanFile, PlanPlate, PlanPlateFilament, PlanPrintEvent,
                    PlanProject, PlanQueue, PlanQueueEntry, PrinterFile, Settings, db)
from utils.colors import color_name, delta_e, norm_hex
from utils.plan_match import find_replacement, match_filaments, parse_locations
from utils.spoolman import get_spools_cached, spool_snapshot

logger = logging.getLogger(__name__)

OPEN_STATES = ('offen', 'abgebrochen')
PRIORITY_RANK = {'niedrigst': -2, 'niedrig': -1, 'normal': 0, 'hoch': 1, 'dringend': 2}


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
    pf.name_aliases = dict(pf.name_aliases or {}, file=list(parse_result.get('names') or []))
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


def replacement_overrides():
    """Manuell festgelegte Wechselspulen {spool_id: ersatz_id}."""
    out = {}
    for k, v in (settings().plan_replacements or {}).items():
        try:
            out[int(k)] = int(v)
        except (TypeError, ValueError):
            continue
    return out


def set_replacement_override(spool_id, replacement_id):
    s = settings()
    data = dict(s.plan_replacements or {})
    if replacement_id:
        data[str(int(spool_id))] = int(replacement_id)
    else:
        data.pop(str(int(spool_id)), None)
    s.plan_replacements = data


# ── Berechnete Werte ─────────────────────────────────────────────────────

def open_copies(plate):
    """Noch zu druckende Exemplare (ohne das, das gerade druckt)."""
    if plate.status == 'gedruckt':
        return 0
    rem = (plate.quantity or 1) - (plate.printed_count or 0) - (1 if plate.status == 'druckt' else 0)
    return max(0, rem)


def queue_capacity(plate):
    """So viele Plan-Einträge darf eine Plate haben: offene Exemplare + das, das gerade druckt."""
    return open_copies(plate) + (1 if plate.status == 'druckt' else 0)


def plate_is_open(plate):
    return open_copies(plate) > 0


def _counts(plates):
    total = sum(p.quantity or 1 for p in plates)
    done = sum(min(p.printed_count or 0, p.quantity or 1) for p in plates)
    return {
        'total': total,
        'done': done,
        'printing': any(p.status == 'druckt' for p in plates),
        'rest_s': sum(open_copies(p) * p.print_seconds for p in plates),
        'rest_g': round(sum(open_copies(p) * p.weight_g for p in plates), 1),
        'scrap': sum(p.scrap_count or 0 for p in plates),
    }


def file_stats(pf):
    return _counts(pf.plates)


def project_stats(files):
    plates = [p for f in files for p in f.plates]
    c = _counts(plates)
    if c['total'] and c['done'] == c['total']:
        status = 'fertig'
    elif c['done'] or c['printing'] or any(p.status == 'abgebrochen' for p in plates):
        status = 'in Arbeit'
    else:
        status = 'offen'
    c.update(status=status, percent=int(round(100 * c['done'] / c['total'])) if c['total'] else 0,
             files=len(files))
    return c


def _sync_status(plate, when=None):
    """Status passend zu den Zählern (gedruckt ⇔ alle Exemplare gedruckt)."""
    qty = plate.quantity or 1
    if (plate.printed_count or 0) >= qty:
        if plate.status != 'gedruckt':
            plate.status = 'gedruckt'
            plate.status_changed_at = when or utcnow()
        PlanQueueEntry.query.filter_by(plate_id=plate.id).delete(synchronize_session=False)
    elif plate.status == 'gedruckt':
        plate.status = 'offen'
        plate.status_changed_at = when or utcnow()


def _remove_one_entry(plate):
    """Ein Exemplar ist fertig → einen Plan-Eintrag dieser Plate entfernen (bevorzugt den vordersten)."""
    entries = (PlanQueueEntry.query.filter_by(plate_id=plate.id)
               .order_by(PlanQueueEntry.skipped, PlanQueueEntry.position).all())
    if entries:
        db.session.delete(entries[0])


def learn_alias(plan_file, name):
    """Vom Drucker gemeldeten Auftragsnamen dieser Datei zuordnen (für künftige Start-/Endmeldungen)."""
    name = (name or '').strip()[:200]
    if not name:
        return
    aliases = dict(plan_file.name_aliases or {})
    learned = [n for n in aliases.get('learned') or [] if n != name]
    aliases['learned'] = (learned + [name])[-10:]
    plan_file.name_aliases = aliases


def unlearn_alias(plan_file, name):
    """Gelernten Auftragsnamen wieder vergessen (falsch zugeordnet)."""
    aliases = dict(plan_file.name_aliases or {})
    learned = [n for n in aliases.get('learned') or [] if n != (name or '').strip()[:200]]
    if learned != (aliases.get('learned') or []):
        aliases['learned'] = learned
        plan_file.name_aliases = aliases


def set_plate_status(plate, status, when=None, all_copies=False):
    """Status setzen. 'gedruckt' zählt ein Exemplar (MQTT, Handy) – oder mit all_copies alle."""
    when = when or utcnow()
    plate.status_changed_at = when
    qty = plate.quantity or 1
    if status == 'druckt':
        plate.status = 'druckt'
        plate.started_at = when
    elif status == 'gedruckt':
        plate.printed_count = qty if all_copies else min(qty, (plate.printed_count or 0) + 1)
        plate.printed_at = when
        plate.status = 'offen'
        if not all_copies:
            _remove_one_entry(plate)
        _sync_status(plate, when)
    elif status == 'abgebrochen':
        plate.status = 'abgebrochen'
        plate.scrap_count = (plate.scrap_count or 0) + 1
    elif status == 'offen':
        plate.status = 'offen'
        if (plate.printed_count or 0) >= qty:
            plate.printed_count = max(0, qty - 1)
        if not plate.printed_count:
            plate.printed_at = None


def plate_scrap(plate):
    """Ausschuss: ein gedrucktes Exemplar ist kaputt → zählt nicht mehr, wird neu eingeplant."""
    plate.scrap_count = (plate.scrap_count or 0) + 1
    if plate.printed_count:
        plate.printed_count -= 1
    _sync_status(plate)


def plate_set_counts(plate, quantity=None, printed=None, note=None):
    if quantity is not None:
        plate.quantity = max(1, min(999, int(quantity)))
    if printed is not None:
        plate.printed_count = max(0, min(plate.quantity or 1, int(printed)))
    if note is not None:
        plate.note = note.strip()[:2000]
    _sync_status(plate)
    # Mehr Plan-Einträge als offene Exemplare → überzählige entfernen
    prune_queue_entries(plate)


def prune_queue_entries(plate):
    entries = (PlanQueueEntry.query.filter_by(plate_id=plate.id)
               .order_by(PlanQueueEntry.skipped.desc(), PlanQueueEntry.position.desc()).all())
    extra = len(entries) - queue_capacity(plate)
    for e in entries[:max(0, extra)]:
        db.session.delete(e)


# ── Plan (Queue) ─────────────────────────────────────────────────────────

def get_queue():
    q = db.session.get(PlanQueue, 1)
    if q is None:
        q = PlanQueue(id=1, name='Plan')
        db.session.add(q)
        db.session.commit()
    return q


CHECK_KINDS = ('spool', 'todo')


def get_checks():
    """Abgehakte Punkte der Handy-Ansicht (für alle Browser gleich): {'spool': set, 'todo': set}."""
    data = get_queue().checks or {}
    return {k: set(data.get(k) or []) for k in CHECK_KINDS}


def set_checks(kind, keys, checked, commit=True):
    """Schlüssel abhaken bzw. Haken entfernen. Ändert nicht updated_at (kein Neuladen anderer Geräte)."""
    if kind not in CHECK_KINDS:
        return False
    q = get_queue()
    data = {k: list(v) for k, v in (q.checks or {}).items() if k in CHECK_KINDS}
    cur = set(data.get(kind) or [])
    keys = {str(k)[:200] for k in keys or []}
    new = cur | keys if checked else cur - keys
    if new != cur:
        data[kind] = sorted(new)
        q.checks = data
    if commit:
        db.session.commit()
    return True


def spools_left_ams(spool_ids, commit=False):
    """Spulen wurden aus dem AMS genommen → nicht mehr "vorbereitet" (Benötigte Spulen). Kommen sie später
    wieder in den Plan, erscheinen sie offen, statt fälschlich als bereitliegend."""
    ids = [i for i in spool_ids or [] if i]
    if ids:
        set_checks('spool', [f'spool:{i}' for i in ids], False, commit=commit)


def prune_todo_checks(plate_ids):
    """Haken von AMS-Wechseln für Plates entfernen, die nicht mehr im Plan stehen."""
    q = get_queue()
    data = dict(q.checks or {})
    todo = data.get('todo') or []
    keep = [k for k in todo if k.split('-', 1)[0] in {str(p) for p in plate_ids}]
    if len(keep) != len(todo):
        data['todo'] = keep
        q.checks = data
        db.session.commit()


def queue_add(plate_ids):
    """Alle noch nicht eingeplanten Exemplare der Plates in den Plan."""
    q = get_queue()
    have = {}
    for e in q.entries:
        have[e.plate_id] = have.get(e.plate_id, 0) + 1
    pos = max([e.position for e in q.entries] or [0])
    added = 0
    for pid in dict.fromkeys(plate_ids):
        plate = db.session.get(PlanPlate, pid)
        if plate is None:
            continue
        for _ in range(max(0, queue_capacity(plate) - have.get(pid, 0))):
            pos += 1
            db.session.add(PlanQueueEntry(queue=q, plate_id=pid, position=pos))
            added += 1
    q.updated_at = utcnow()
    db.session.commit()
    return added


def queue_remove(entry_ids):
    q = get_queue()
    n = PlanQueueEntry.query.filter(PlanQueueEntry.queue_id == q.id,
                                    PlanQueueEntry.id.in_(list(entry_ids))).delete(synchronize_session=False)
    q.updated_at = utcnow()
    db.session.commit()
    return n


def queue_entry(entry_id):
    return PlanQueueEntry.query.filter_by(id=int(entry_id), queue_id=get_queue().id).first()


def queue_set_pin(entry_id, position):
    """Eintrag an Position (1-basiert) fixieren oder mit None lösen. Belegte Position → Tausch."""
    q = get_queue()
    e = queue_entry(entry_id)
    if e is None:
        return False
    if position is not None:
        position = max(1, int(position))
        other = next((x for x in q.entries if x.pin_position == position and x is not e), None)
        if other is not None:
            other.pin_position = e.pin_position
    e.pin_position = position
    e.skipped = False
    q.updated_at = utcnow()
    db.session.commit()
    return True


def queue_set_skipped(entry_id, skipped):
    """Überspringen: alle Exemplare der Plate bleiben im Plan, werden aber nicht eingeplant,
    bis sie zurückgeholt werden (z. B. bei Druckproblemen)."""
    e = queue_entry(entry_id)
    if e is None:
        return False
    q = get_queue()
    last = max([x.position for x in q.entries] or [0])
    for x in [y for y in q.entries if y.plate_id == e.plate_id]:
        x.skipped = bool(skipped)
        x.pin_position = None
        if not skipped:
            last += 1
            x.position = last
    q.updated_at = utcnow()
    db.session.commit()
    return True


def queue_set_order(entry_ids):
    """Reihenfolge der offenen Einträge übernehmen (z. B. die berechnete), damit der Plan stabil bleibt."""
    q = get_queue()
    entries = {e.id: e for e in q.entries}
    pos = 0
    for eid in entry_ids:
        e = entries.get(eid)
        if e:
            pos += 1
            e.position = pos
    for e in sorted(q.entries, key=lambda e: e.position):
        if e.id not in entry_ids:
            pos += 1
            e.position = pos


# ── Ressourcen für den Planer ────────────────────────────────────────────

def filament_resource_key(f):
    if f.spoolman_spool_id and f.match_state in ('auto_sicher', 'auto_unsicher', 'manuell'):
        return f'spool:{f.spoolman_spool_id}'
    return f'mat:{(f.material or "?").upper()}:{norm_hex(f.color) or "------"}'


def spool_title(sp):
    """Anzeigename einer Spule aus Spoolman mit Hersteller, z. B. 'Bambu Lab Matte Latte Brown PLA'."""
    name = (sp.get('name') or sp.get('filament_name') or f"Spule #{sp.get('id')}").strip()
    mat = (sp.get('material') or '').strip()
    if mat and mat.upper() not in name.upper():
        name = f'{name} {mat}'
    return name


def is_external_material(material):
    """TPU läuft nicht übers AMS, sondern als externe Spule."""
    return (material or '').strip().upper().startswith('TPU')


def resource_info(key, spool_by_id):
    if key.startswith('spool:'):
        sid = int(key.split(':')[1])
        sp = spool_by_id.get(sid)
        if sp:
            colors = sp.get('colors') or []
            col = colors[0] if colors else norm_hex(sp.get('color_hex'))
            loc = str(sp.get('location') or '')
            title = spool_title(sp)
            short_name = (sp.get('name') or sp.get('filament_name') or f'Spule #{sid}').strip()
            gone = bool(sp.get('archived'))
            label = f'Ort {loc} ({title})' if loc else f'{title} (ohne Ort)'
            if gone:
                label += ' – archiviert'
            return {'label': label, 'name': short_name, 'title': title, 'short': loc or f'#{sid}',
                    'color': col, 'colors': colors,
                    'material': sp.get('material') or '', 'location': loc, 'spool_id': sid,
                    'remaining': sp.get('remaining_weight'), 'assigned': True, 'spool': sp,
                    'archived': gone, 'refill': sp.get('refill'),
                    'verpackt': sp.get('verpackt'), 'external': is_external_material(sp.get('material'))}
        return {'label': f'Spule #{sid} (nicht mehr in Spoolman)', 'name': f'Spule #{sid}', 'short': f'#{sid}',
                'color': '', 'colors': [], 'material': '', 'location': '', 'spool_id': sid, 'remaining': None,
                'assigned': True, 'archived': True}
    _, mat, col = key.split(':', 2)
    col = '' if col == '------' else col
    cname = color_name(col) if col else 'unbekannte Farbe'
    return {'label': f'≈ {cname} {mat} (nicht zugeordnet)', 'name': f'≈ {cname}', 'title': f'≈ {cname} {mat}',
            'short': '?', 'color': col,
            'colors': [col] if col else [], 'material': mat, 'location': '', 'spool_id': None,
            'remaining': None, 'assigned': False, 'external': is_external_material(mat)}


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
    """Prognose pro Spule: Gramm aller gegebenen (offenen) Plates × offene Exemplare gegen remaining_weight.

    Reicht eine Spule nicht, wird die Nachfüllspule genannt (zentral festgelegt oder automatisch)."""
    need = {}
    for plate in plates:
        n = open_copies(plate)
        for f in plate.filaments:
            key = filament_resource_key(f)
            if key.startswith('spool:'):
                need[key] = need.get(key, 0.0) + (f.used_g or 0.0) * n
    overrides = replacement_overrides()
    rows = []
    for key, g in need.items():
        info = resource_info(key, spool_by_id)
        rem = info.get('remaining')
        row = {'key': key, 'info': info, 'needed': round(g, 1), 'remaining': rem,
               'ok': None if rem is None else g <= rem + 1e-6, 'replacement': None}
        if rem is not None and g > rem + 1e-6 and info.get('spool'):
            fixed = spool_by_id.get(overrides.get(info['spool_id']))
            row['replacement'] = fixed or find_replacement(info['spool'], g - rem, spools, unsure=unsure)
            row['replacement_fixed'] = bool(fixed)
        rows.append(row)
    rows.sort(key=lambda r: (r['ok'] is not False, r['info']['label']))
    return rows


def resolve_unmatched_events():
    """Hinweise "nicht zuordenbar" erledigen, wenn derselbe Auftrag danach doch einer Plate zugeordnet
    wurde (z. B. erste Meldung beim Start noch ohne Restzeit/Plate, Sekunden später passend)."""
    open_ev = PlanPrintEvent.query.filter(PlanPrintEvent.kind == 'unmatched', PlanPrintEvent.dismissed.is_(False)).all()
    changed = False
    for ev in open_ev:
        if not ev.subtask_name:
            continue
        later = (PlanPrintEvent.query.filter(PlanPrintEvent.kind.in_(('start', 'finish', 'failed')),
                                             PlanPrintEvent.plate_id.isnot(None),
                                             PlanPrintEvent.subtask_name == ev.subtask_name,
                                             PlanPrintEvent.at >= ev.at).first())
        if later is not None:
            ev.dismissed = changed = True
    if changed:
        db.session.commit()


def tray_fingerprint(tray):
    """Was ein AMS-Slot per MQTT meldet – ändert sich das, gilt eine Zuordnung nicht mehr."""
    if not tray or tray.get('empty'):
        return ''
    return '|'.join(str(tray.get(k) or '') for k in ('material', 'color', 'tray_info_idx', 'name', 'uuid'))[:200]


def assign_mqtt_slot(slot, spool_id, tray):
    """AMS-Slot (MQTT) einer Spule zuordnen (None = Zuordnung lösen)."""
    s = ams_manual_slots()[slot]
    fp = tray_fingerprint(tray)
    s.mqtt_spool_id = int(spool_id) if spool_id and fp else None
    s.mqtt_fp = fp if s.mqtt_spool_id else None
    s.updated_at = utcnow()


def tray_color_distance(tray, spool):
    """Kleinster Farbabstand (Delta E) zwischen dem, was ein AMS-Slot meldet, und einer Spule – None, wenn eine
    Seite keine Farbe hat."""
    tray_cols = [norm_hex(c) for c in (tray.get('colors') or [tray.get('color')]) if norm_hex(c)]
    sp_cols = [norm_hex(c) for c in (spool.get('colors') or [spool.get('color_hex')]) if norm_hex(c)]
    ds = [d for d in (delta_e(a, b) for a in tray_cols for b in sp_cols) if d is not None]
    return min(ds) if ds else None


def tray_color_mismatch(tray, spool, unsure=None):
    """Meldet der Slot eine deutlich andere Farbe als die Spule hat? (Schwelle wie beim Raten: plan_color_unsure)"""
    if unsure is None:
        unsure = settings().plan_color_unsure or 25.0
    d = tray_color_distance(tray, spool)
    return d is not None and d > unsure


def assign_trays_from_keys(keys, trays, spool_by_id):
    """AMS-Slots (MQTT) den Spulen laut Plan zuordnen (Ressourcen-Schlüssel je Slot), sofern der Slot belegt ist
    und Material und Farbe passen – der Nutzer hat ja nach Plan gewechselt ("Gestartet" bzw. Druckstart per MQTT).
    Meldet der Slot eine andere Farbe, liegt dort nicht die geplante Spule (Wechsel ausgelassen) → bleibt offen.
    Eine Zuordnung, die noch gilt (der Drucker meldet im Slot dasselbe wie beim Zuordnen), bleibt fest: sie
    fällt erst weg, wenn der Slot leer oder anders gemeldet wird (clear_stale_mqtt_assignments)."""
    from utils.plan_match import material_key
    by_slot = {t.get('slot'): t for t in trays or []}
    slots = ams_manual_slots()
    unsure = settings().plan_color_unsure or 25.0
    for i, key in enumerate((keys or [])[:4]):
        tray = by_slot.get(i)
        if not tray or tray.get('empty') or not isinstance(key, str) or not key.startswith('spool:'):
            continue
        if slots[i].mqtt_spool_id and slots[i].mqtt_fp == tray_fingerprint(tray):
            continue
        sp = spool_by_id.get(int(key.split(':')[1]))
        if (sp and material_key(sp.get('material')) == material_key(tray.get('material'))
                and not tray_color_mismatch(tray, sp, unsure)):
            assign_mqtt_slot(i, sp['id'], tray)


def mqtt_ams_keys(trays):
    """Belegung laut Drucker als Ressourcen-Schlüssel je Slot: leer → None, zugeordnet → spool:<id>,
    sonst unknown:<slot> (ohne Raten – nur feste Zuordnungen)."""
    by_slot = {t.get('slot'): t for t in trays or []}
    slots = ams_manual_slots()
    keys = []
    for i in range(4):
        tray = by_slot.get(i)
        if not tray or tray.get('empty'):
            keys.append(None)
        elif slots[i].mqtt_spool_id and slots[i].mqtt_fp == tray_fingerprint(tray):
            keys.append(f'spool:{slots[i].mqtt_spool_id}')
        else:
            keys.append(f'unknown:{i}')
    return keys


def printing_entry(plate):
    """Plan-Eintrag des laufenden Drucks einer Plate (wie in build_planner: erst nicht übersprungen, dann Position)."""
    es = PlanQueueEntry.query.filter_by(plate_id=plate.id).all()
    return min(es, key=lambda e: (e.skipped, e.position)) if es else None


def record_ams_start(plate, keys):
    """Echte AMS-Belegung beim Druckstart im gemerkten Schritt ablegen – die Handy-Ansicht zeigt damit, welche
    geplanten Wechsel tatsächlich gemacht wurden."""
    e = printing_entry(plate)
    if e is not None and e.snapshot:
        e.snapshot = dict(e.snapshot, ams_start=list(keys))


def clear_stale_mqtt_assignments(ams, commit=True):
    for s in PlanAmsSlot.query.filter(PlanAmsSlot.mqtt_spool_id.isnot(None)).all():
        tray = next((t for t in ams or [] if t.get('slot') == s.slot), None)
        if tray is not None and tray_fingerprint(tray) != s.mqtt_fp:
            spools_left_ams([s.mqtt_spool_id])
            s.mqtt_spool_id = s.mqtt_fp = None
    if commit:
        db.session.commit()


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
