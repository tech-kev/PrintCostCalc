"""Aufbereitung der Druckplanung für die Oberfläche (Ordneransicht und Planer)."""
import hashlib
import json
import re
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from models import PlanFile, PlanPlate, PlanProject, PrinterFile, db
from utils import plan_store as store
from utils.colors import color_name, delta_e, norm_hex
from utils.nozzle import as_key, compatible, nozzle_label, plate_nozzle_key
from utils.plan_match import material_key, material_variant
from utils.planner import Config, Item, absence_intervals, fmt_duration, parse_hhmm, plan
from utils.spoolman import reel_summary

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
    'offen': 'Offen',
    'gedruckt': 'Gedruckt',
    'alle': 'Alle',
    'unsicher': 'Unsicher zugeordnet',
    'fehlt': 'Nicht mehr auf Drucker',
    'ausgeblendet': 'Ausgeblendet',
}


def file_is_open(pf):
    return any(store.plate_is_open(p) or p.status == 'druckt' for p in pf.plates) or not pf.plates


def file_matches_filter(pf, flt):
    """Ausgeblendete Dateien erscheinen nur unter "Ausgeblendet"."""
    if flt == 'ausgeblendet':
        return pf.archived
    if pf.archived:
        return False
    if flt == 'offen':
        return file_is_open(pf)
    if flt == 'gedruckt':
        return any(p.status == 'gedruckt' for p in pf.plates)
    if flt == 'unsicher':
        # Nur was noch gedruckt wird – bei fertigen Plates ist die Zuordnung egal
        return any(f.match_state in ('auto_unsicher', 'vorschlag', 'keine')
                   for p in pf.plates if store.plate_is_open(p) or p.status == 'druckt' for f in p.filaments)
    if flt == 'fehlt':
        return not pf.on_printer
    return True


def overview(project_sel='alle', flt='offen'):
    projects = PlanProject.query.order_by(PlanProject.sort_order, PlanProject.id).all()
    files = (PlanFile.query.join(PrinterFile)
             .order_by(PlanFile.sort_order, PrinterFile.modified_at.desc().nullslast(), PlanFile.id.desc()).all())
    visible = [f for f in files if not f.archived]
    proj_rows = []
    for p in projects:
        pfiles = [f for f in visible if f.project_id == p.id]
        stats = store.project_stats(pfiles)
        proj_rows.append({'project': p, 'stats': stats,
                          'open_files': sum(1 for f in pfiles if f.plates and file_is_open(f)),
                          'count': sum(1 for f in pfiles if file_matches_filter(f, flt))})
    # Aktive Projekte oben, fertige darunter (einklappbar)
    active_rows = [r for r in proj_rows if r['stats']['status'] != 'fertig' or not r['stats']['total']]
    done_rows = [r for r in proj_rows if r not in active_rows]
    unsorted_files = [f for f in visible if f.project_id is None]
    unsorted_open = [f for f in unsorted_files if file_is_open(f)]
    unsorted = {'stats': store.project_stats(unsorted_open), 'open_files': len(unsorted_open)}
    all_open = [f for f in visible if file_is_open(f)]

    if project_sel == 'unsortiert':
        sel_files = [f for f in files if f.project_id is None]
    elif project_sel not in (None, '', 'alle'):
        try:
            pid = int(project_sel)
        except ValueError:
            pid = None
        sel_files = [f for f in files if f.project_id == pid]
    else:
        sel_files = files
    shown = [f for f in sel_files if file_matches_filter(f, flt)]
    pending = [f for f in files if f.needs_reparse and f.on_printer]
    return {
        'projects': active_rows,
        'done_projects': done_rows,
        'all_projects': proj_rows,
        'unsorted': unsorted,
        'all_stats': store.project_stats(all_open),
        'all_open_files': len(all_open),
        'files': shown,
        'pending_reparse': pending,
        'filter_counts': {k: sum(1 for f in sel_files if file_matches_filter(f, k)) for k in FILTERS},
    }


# ── Planer ───────────────────────────────────────────────────────────────

def plate_label(plate):
    name = store.display_name(plate.file.printer_file.filename)
    if len(plate.file.plates) > 1:
        return f'{name} – Plate {plate.plate_index}'
    return name


def available_plates():
    """Plates nicht ausgeblendeter Dateien mit noch offenen Exemplaren."""
    plates = (PlanPlate.query.join(PlanFile)
              .filter(PlanFile.archived.is_(False), PlanPlate.status != 'gedruckt').all())
    return [p for p in plates if store.plate_is_open(p)]


def _guess_spool(tray, spools, taken, unsure, prepared=()):
    """Spule zu einem MQTT-Slot raten – nur wenn genau eine vorbereitete bzw. genau eine aktive Spule
    zu Material + Farbe passt, oder unter mehreren genau eine zum gemeldeten Namen (z. B. "PLA Wood")."""
    mat = material_key(tray.get('material'))
    col = norm_hex(tray.get('color'))
    hits = []
    for sp in spools or []:
        if sp.get('archived') or sp.get('id') in taken or material_key(sp.get('material')) != mat:
            continue
        cols = sp.get('colors') or ([norm_hex(sp.get('color_hex'))] if sp.get('color_hex') else [])
        ds = [d for d in (delta_e(col, c) for c in cols) if d is not None]
        if ds and min(ds) <= unsure:
            hits.append(sp['id'])
    ready = [h for h in hits if f'spool:{h}' in prepared]
    if len(ready) == 1:
        return ready[0]
    if len(hits) > 1:
        # Mehrere passen: die eine, deren Name/Variante zur Meldung passt (z. B. "PLA Wood" → PLA+WOOD)
        tokens = _name_tokens(tray)
        by_id = {sp['id']: sp for sp in spools or []}
        named = [h for h in hits if tokens and _name_hits(tokens, by_id[h])]
        if len(named) == 1:
            return named[0]
    return hits[0] if len(hits) == 1 else None


def _spool_text(sp):
    """Name, Filamentname, Hersteller und Material-Variante einer Spule als Suchtext."""
    return ' '.join(str(sp.get(k) or '') for k in ('name', 'filament_name', 'vendor')).lower() + \
        ' ' + material_variant(sp.get('material'))


def _name_hits(tokens, sp):
    text = _spool_text(sp)
    return sum(1 for t in tokens if re.search(rf'\b{re.escape(t)}\b', text))


def _name_tokens(tray):
    """Wörter aus dem vom AMS gemeldeten Filamentnamen ohne das Material (z. B. "PLA Matte" → {"matte"})."""
    mat = material_key(tray.get('material'))
    words = re.findall(r'[a-z0-9äöüß]+', (tray.get('name') or '').lower())
    return {w for w in words if len(w) > 1 and w != mat.lower() and material_key(w) != mat}


# Produktlinien-Wörter in Filamentnamen – kein Teil des Farbnamens
FINISH_WORDS = {'basic', 'matte', 'silk', 'metal', 'metallic', 'marble', 'sparkle', 'galaxy', 'glow', 'translucent',
                'tough', 'aero', 'cf', 'gf', 'hf', 'wood', 'dual', 'gradient', 'lite', 'pro', 'plus', 'support',
                'rapid', 'hs', 'high', 'speed', 'for', 'ams'}


def tray_label(tray, spools):
    """Klarname eines MQTT-Slots: Filamentname vom AMS + Farbname, z. B. "PLA Basic Dark Gray".

    Das AMS meldet nur "PLA Basic" und den Farbwert. Den Farbnamen liefert eine Spoolman-Spule mit
    (praktisch) derselben Farbe und demselben Material; sonst ein grober Farbname ("≈ Grau")."""
    name = (tray.get('name') or '').strip() or (tray.get('material') or '').strip()
    col = norm_hex(tray.get('color'))
    if not col:
        return name or 'unbekannt'
    mat = material_key(tray.get('material'))
    tokens = _name_tokens(tray)
    bambu = str(tray.get('tray_info_idx') or '').upper().startswith('GF')
    found = {}
    for sp in spools or []:
        if material_key(sp.get('material')) != mat:
            continue
        fname = (sp.get('filament_name') or '').strip()
        cols = sp.get('colors') or ([norm_hex(sp.get('color_hex'))] if sp.get('color_hex') else [])
        if not fname or len(cols) > 1:
            continue
        d = delta_e(col, cols[0]) if cols else None
        words = [w for w in fname.split() if material_key(w) != mat]
        # Produktlinie aus Filamentname und Material-Variante (PLA+WOOD → wood)
        lines = ({w.lower() for w in words} | set(material_variant(sp.get('material')).split())) & FINISH_WORDS
        # Farbe praktisch gleich; passt auch die Produktlinie (z. B. Wood), reicht "ähnlich"
        if d is None or d > (10 if lines & tokens else 3):
            continue
        color_words = [w for w in words if w.lower() not in FINISH_WORDS and w.lower() not in tokens]
        if not color_words:
            continue
        is_bambu = 'bambu' in (sp.get('vendor') or '').lower()
        # gleiche Produktlinie wie vom AMS gemeldet (z. B. Matte) zuerst, dann Bambu bei Bambu-Filament-ID
        key = (len(lines - tokens), -len(lines & tokens), not (bambu and is_bambu), d)
        label = ' '.join(color_words)
        cnt, best = found.get(label, (0, None))
        found[label] = (cnt + 1, key if best is None or key < best else best)
    if found:
        label = min(found, key=lambda f: (found[f][1][:3], -found[f][0], found[f][1][3], f))
        return f'{name} {label}' if name else label
    return f'{name} · ≈ {color_name(col)}' if name else f'≈ {color_name(col)}'


def tray_candidates(tray, spools, unsure, prepared=()):
    """Spulen für die Zuordnung eines Slots: erst die vorbereiteten (in "Benötigte Spulen" abgehakt),
    darin zuerst die, deren Name zur Meldung des AMS passt; dann alle anderen nach Material und Farbe."""
    mat = material_key(tray.get('material'))
    col = norm_hex(tray.get('color'))
    tokens = _name_tokens(tray)
    out = []
    for sp in spools or []:
        if sp.get('archived'):
            continue
        cols = sp.get('colors') or ([norm_hex(sp.get('color_hex'))] if sp.get('color_hex') else [])
        ds = [d for d in (delta_e(col, c) for c in cols) if d is not None]
        d = min(ds) if ds else None
        same = material_key(sp.get('material')) == mat
        color_ok = d is not None and d <= unsure
        # Name zählt nur, wenn auch Material und Farbe passen (eine rote "PLA Basic" ist nicht die schwarze)
        name_hits = _name_hits(tokens, sp) if same and color_ok else 0
        is_prepared = f'spool:{sp["id"]}' in prepared
        out.append({'id': sp['id'], 'location': str(sp.get('location') or ''), 'name': sp.get('name') or '',
                    'material': sp.get('material') or '', 'color': cols[0] if cols else '',
                    'match': same and color_ok, 'name_match': name_hits > 0, 'prepared': is_prepared,
                    '_key': (not is_prepared, not same, -name_hits, not color_ok, d if d is not None else 999,
                             _loc_key(sp.get('location')))})
    out.sort(key=lambda c: c.pop('_key'))
    return out


def _loc_key(location):
    text = str(location or '').strip()
    return (0, int(text), '') if text.isdigit() else (1, 0, text)


def initial_ams(settings, worker_state, resources, spool_by_id):
    """Startzustand der 4 Slots + Beschreibung für die Oberfläche.

    Mit MQTT meldet das AMS nur Material, Farbe und Filamentname. Die Spule dazu ordnet der Nutzer zu
    (gilt, bis der Slot leer gemeldet wird); ohne Zuordnung wird nur geraten, wenn genau eine Spule passt."""
    unsure = settings.plan_color_unsure or 25.0
    ps = (worker_state.printer_state or {}) if worker_state else {}
    mqtt_slots = ps.get('ams_slots')
    source = 'manuell'
    trays = []
    if settings.plan_ams_source != 'manuell' and mqtt_slots:
        source = 'mqtt'
        stored = store.ams_manual_slots()
        prepared = store.get_checks()['spool']
        spools = list(spool_by_id.values())
        trays = [dict(t, spool_id=None, assigned=False, guess=False) for t in mqtt_slots][:4]
        taken = set()
        for t in trays:
            s = stored[t.get('slot', 0)] if 0 <= (t.get('slot') or 0) < 4 else None
            # Zuordnung des Nutzers gilt, solange der Slot belegt ist – egal was der Drucker dazu meldet
            if not t.get('empty') and s is not None and s.mqtt_spool_id and s.mqtt_spool_id in spool_by_id:
                t['spool_id'], t['assigned'] = s.mqtt_spool_id, True
                taken.add(s.mqtt_spool_id)
        for t in trays:
            t['candidates'] = [] if t.get('empty') else tray_candidates(t, spools, unsure, prepared)
            t['label'] = '' if t.get('empty') else tray_label(t, spools)
    else:
        for s in store.ams_manual_slots():
            trays.append({'slot': s.slot, 'empty': s.state != 'belegt', 'material': s.material,
                          'color': s.color, 'spool_id': s.spoolman_spool_id, 'guess': False})
        taken = {t['spool_id'] for t in trays if t.get('spool_id')}
        prepared = set()
    for t in trays:
        if not t.get('empty') and not t.get('spool_id') and t.get('material'):
            sid = _guess_spool(t, list(spool_by_id.values()), taken, unsure, prepared)
            if sid:
                t['spool_id'], t['guess'] = sid, True
                taken.add(sid)
    while len(trays) < 4:
        trays.append({'slot': len(trays), 'empty': True})
    keys = []
    for i, t in enumerate(trays[:4]):
        if t.get('empty'):
            keys.append(None)
        elif t.get('spool_id'):
            key = f'spool:{t["spool_id"]}'
            if key in keys:
                # Dieselbe Spule kann nicht in zwei Slots liegen: die zweite Zuordnung ist falsch → unbekannt,
                # der Slot muss neu zugeordnet werden
                t['spool_id'], t['assigned'], t['guess'], t['duplicate'] = None, False, False, True
                keys.append(f'unknown:{i}')
                continue
            if key not in resources:
                resources[key] = store.resource_info(key, spool_by_id)
            keys.append(key)
        else:
            keys.append(f'unknown:{i}')
    return keys, trays, source


ABSENCE_DT = '%Y-%m-%dT%H:%M'      # Zeitpunkte in den Einstellungen (wie datetime-local)
PLAN_AT_FMT = '%Y-%m-%dT%H:%M:%S'  # Planungsstand in plan_state (lokale Zeit)


def _weekly_absence(a):
    """Eine Wochenplan-Abwesenheit aus den Einstellungen (Strings) → Config-Eintrag (time-Objekte), None = ungültig."""
    start = parse_hhmm(a.get('start'), None)
    end = parse_hhmm(a.get('end'), None)
    days = [int(d) for d in (a.get('days') or []) if str(d).isdigit() and 0 <= int(d) < 7]
    if start is None or end is None or start == end or not days:
        return None
    return {'name': (a.get('name') or 'Abwesend').strip()[:40], 'days': days, 'start': start, 'end': end,
            'no_change_before': bool(a.get('no_change_before')),
            'pause_from': parse_local_dt(a.get('pause_from')),
            'pause_until': parse_local_dt(a.get('pause_until'))}


def _once_absence(a):
    """Eine einmalige Abwesenheit aus den Einstellungen → Config-Eintrag (konkrete Zeitpunkte), None = ungültig."""
    start, end = parse_local_dt(a.get('from')), parse_local_dt(a.get('until'))
    if not start or not end or end <= start:
        return None
    return {'once': True, 'id': a.get('id'), 'name': (a.get('name') or 'Abwesend').strip()[:40],
            'start': start, 'end': end, 'no_change_before': bool(a.get('no_change_before'))}


# „Bin da“: so lange gilt man ab dem Klick als anwesend (Spulen einlegen, nächsten Druck starten)
PRESENT_MINUTES = 30


def present_window(settings):
    """Anwesenheitsfenster von „Bin da“ als (von, bis), None = keins eingetragen."""
    p = getattr(settings, 'plan_present', None) or {}
    start, end = parse_local_dt(p.get('from')), parse_local_dt(p.get('until'))
    return (start, end) if start and end and end > start else None


def absences_config(settings):
    """Abwesenheiten aus den Einstellungen (Strings) → planner.Config.absences (time-Objekte). Das
    Anwesenheitsfenster von „Bin da“ bekommt jede Abwesenheit mit, es wird aus ihren Terminen ausgeschnitten."""
    out = [x for x in (_weekly_absence(a) for a in settings.plan_absences or []) if x]
    out += [x for x in (_once_absence(a) for a in settings.plan_absences_once or []) if x]
    present = present_window(settings)
    if present:
        out = [dict(a, present_from=present[0], present_until=present[1]) for a in out]
    return out


def _running_interval(absence, now):
    """(Beginn, Ende) des konkreten Termins einer Abwesenheit (Config-Eintrag), in dem `now` liegt – Pausen
    berücksichtigt; None, wenn gerade keiner läuft."""
    for ws, we, _ in absence_intervals(now, [absence], days=2):
        if ws <= now < we:
            return ws, we
    return None


def current_absences(absences, now):
    """Namen der Abwesenheiten (Config-Einträge), in denen `now` gerade liegt – für den Knopf „Bin da“."""
    return [a['name'] for a in absences if _running_interval(a, now)]


def mark_present(settings, now):
    """„Bin da“: jemand steht jetzt am Drucker und kann Spulen einlegen oder den nächsten Druck starten. Die
    laufenden Abwesenheiten setzen nur für PRESENT_MINUTES aus, danach gelten sie wie eingetragen weiter.
    Liefert die Namen der Abwesenheiten, die gerade liefen (leer = nichts geändert)."""
    names = current_absences(absences_config(settings), now)
    if names:
        settings.plan_present = {'from': now.strftime(ABSENCE_DT),
                                 'until': (now + timedelta(minutes=PRESENT_MINUTES)).strftime(ABSENCE_DT)}
    return names


def clean_once_absences(entries, now):
    """Einmalige Abwesenheiten prüfen: gültige, noch nicht vorbei, nach Beginn sortiert."""
    import uuid
    out = []
    for a in entries or []:
        start, end = parse_local_dt(a.get('from')), parse_local_dt(a.get('until'))
        if not start or not end or end <= start or end <= now:
            continue
        out.append({'id': str(a.get('id') or uuid.uuid4().hex[:8])[:16],
                    'name': (a.get('name') or '').strip()[:40] or 'Abwesend',
                    'from': start.strftime('%Y-%m-%dT%H:%M'), 'until': end.strftime('%Y-%m-%dT%H:%M'),
                    'no_change_before': bool(a.get('no_change_before'))})
    return sorted(out, key=lambda a: a['from'])


def absence_week_rows(settings, now):
    """Wochenplan der Abwesenheiten für die Wochenübersicht (static/js/absence_week.js) – wie in den
    Einstellungen: Minuten ab Mitternacht, "pausiert", wenn die Pause jetzt gilt."""
    now_s = now.strftime('%Y-%m-%dT%H:%M')
    rows = []
    for a in settings.plan_absences or []:
        start, end = parse_hhmm(a.get('start'), None), parse_hhmm(a.get('end'), None)
        if start is None or end is None:
            continue
        until, frm = a.get('pause_until') or '', a.get('pause_from') or ''
        rows.append({'name': (a.get('name') or 'Abwesend').strip()[:40],
                     'days': [int(d) for d in a.get('days') or [] if str(d).isdigit()],
                     'start': start.hour * 60 + start.minute, 'end': end.hour * 60 + end.minute,
                     'paused': bool(until and until > now_s and (not frm or frm <= now_s)),
                     'nochange': bool(a.get('no_change_before'))})
    return rows


def parse_local_dt(value):
    """'2026-12-05T16:00' (datetime-local) → datetime, sonst None."""
    try:
        return datetime.strptime(str(value or '').strip()[:16], '%Y-%m-%dT%H:%M')
    except ValueError:
        return None


def _copy_label(plate, copy_no):
    label = plate_label(plate)
    qty = plate.quantity or 1
    return f'{label} ({copy_no}/{qty})' if qty > 1 else label


# ── Düse ─────────────────────────────────────────────────────────────────

NOZZLE_CHANGE_MINUTES = 10.0     # Standard: Zeit je Düsenwechsel
NOZZLE_CHANGE_WEIGHT = 3.0       # Standard: 1 Düsenwechsel zählt wie so viele Spulenwechsel (0 = nicht bündeln)
NOZZLE_LOOKBACK = 20             # so viele zuletzt gedruckte Plates nach einer Düsenangabe durchsehen


def _setting(settings, name, default):
    """Einstellung mit Standardwert – None (alte Zeile, Spalte noch leer) zählt wie „nicht gesetzt“."""
    value = getattr(settings, name, None)
    return default if value is None else value


def installed_nozzle(settings, worker_state, printing_plates=()):
    """Eingebaute Düse als (Schlüssel, Quelle).

    'mqtt':       Der Drucker meldet sie (auch der letzte bekannte Wert, wenn die Verbindung gerade weg ist).
    'mqtt-druck': Der Drucker meldet nur den Durchmesser; die Flussart stammt von der gerade druckenden bzw.
                  zuletzt gedruckten Plate mit gleichem Durchmesser.
    'druck':      Ohne Meldung die Düse der gerade druckenden, sonst der zuletzt gedruckten Plate mit Düsenangabe.
    None:         unbekannt – der Planer nimmt dann an, dass die Düse zum ersten Druck passt."""
    ps = (worker_state.printer_state or {}) if worker_state else {}

    def from_prints():
        # zuletzt gestartete zuerst, dann die zuletzt gedruckten
        printing = sorted(printing_plates or (),
                          key=lambda p: (p.started_at is not None, p.started_at or datetime.min, p.id), reverse=True)
        for p in printing:
            yield plate_nozzle_key(p.nozzles)
        for p in (PlanPlate.query.filter(PlanPlate.printed_at.isnot(None))
                  .order_by(PlanPlate.printed_at.desc(), PlanPlate.id.desc()).limit(NOZZLE_LOOKBACK)):
            yield plate_nozzle_key(p.nozzles)

    if settings.mqtt_enabled:
        key = as_key(ps.get('nozzle'))
        if key is not None:
            if key[1] is not None:
                return key, 'mqtt'
            # Ohne Flussart passt die Düse sonst zu Standard und HF – ein geplanter Wechsel HF ↔ Standard
            # verschwände dann, bevor er gemacht ist. Die Flussart des letzten Drucks mit diesem Durchmesser gilt.
            flow = next((k[1] for k in from_prints() if k is not None and k[0] == key[0] and k[1]), None)
            return ((key[0], flow), 'mqtt-druck') if flow else (key, 'mqtt')
    key = next((k for k in from_prints() if k is not None), None)
    return (key, 'druck') if key is not None else (None, None)


def nozzle_change_snapshot(change):
    """Düsenwechsel eines Schritts JSON-tauglich (Schlüssel als Listen), sonst None."""
    if not change:
        return None
    frm, to = as_key(change.get('from')), as_key(change.get('to'))
    from_label = change.get('from_label') or (nozzle_label(frm, long=True) if frm else '')
    to_label = change.get('to_label') or (nozzle_label(to, long=True) if to else '')
    return {'from': list(frm) if frm else None, 'to': list(to) if to else None,
            'from_label': from_label, 'to_label': to_label,
            'text': change.get('text') or f'Düse wechseln: {from_label} → {to_label}',
            'why': change.get('why') or ''}


def nozzle_change_done(change, nozzle, source):
    """Ist der Düsenwechsel des laufenden Schritts gemacht? True/False nur, wenn der Drucker die Düse meldet –
    sonst None (die aus dem laufenden Druck abgeleitete Düse sagt darüber nichts). Meldet er nur den
    Durchmesser, zählt nur ein falscher Durchmesser als „nicht gemacht“."""
    to = as_key((change or {}).get('to'))
    if to is None or nozzle is None:
        return None
    if source == 'mqtt':
        return compatible(nozzle, to)
    if source == 'mqtt-druck':
        return False if nozzle[0] != to[0] else None
    return None


def nozzle_check_key(plate_id, change):
    """Haken für den Düsenwechsel in „Nächste Schritte“. Enthält von und nach: Ändert sich der Wechsel (andere
    Düse eingebaut), erscheint er wieder offen statt mit einem alten Haken."""
    def part(key):
        key = as_key(key)
        return '_'.join(x for x in key if x) if key else 'x'
    return f'{plate_id}-nozzle-{part(change.get("from"))}-{part(change.get("to"))}'


# ── Ergebnis-Cache der Planberechnung ────────────────────────────────────
# plan() dauert bei 12–40 Plates 1–2,5 s und lief bisher bei jedem Seitenaufruf (Planer, Handy-Ansicht,
# automatische Aktualisierung). Prozesslokal bleibt genau das letzte Ergebnis liegen, zusammen mit einem
# Fingerabdruck über alles, was es beeinflusst (Einträge mit Reihenfolge und Pins, AMS-Ausgangsstand, Einfrieren,
# Uhrzeit auf die Minute, Einstellungen, Nachfüllspulen, Spulendaten, Düse je Plate und eingebaute Düse). Gleicher
# Fingerabdruck → plan() entfällt.
#
# Gecacht wird das rohe plan()-Ergebnis, bevor build_planner es anreichert (Fixier-Abzeichen, Exemplar-Nummern,
# Nachfüll-Kandidaten); die Anreicherung läuft bei Treffer wie Fehltreffer gleich auf einer flachen Kopie. Items
# im Cache tragen kein meta: Plate, Eintrag und Projekt gehören zur DB-Session des jeweiligen Requests und werden
# bei jeder Verwendung frisch gesetzt. Sortiert eine Berechnung den Plan um (queue_set_order), folgt genau ein
# weiterer Fehltreffer, weil die Eintragsreihenfolge Teil des Fingerabdrucks ist.
_PLAN_CACHE = {}

# Spulenfelder, die in Ressourcen-Infos, Beschriftungen oder die Suche nach Nachfüllspulen einfließen
_SPOOL_KEY_FIELDS = ('id', 'remaining_weight', 'archived', 'location', 'filament_id', 'material', 'colors',
                     'color_hex', 'name', 'filament_name', 'vendor', 'refill', 'verpackt', 'reel_type', 'leerspule')


def clear_plan_cache():
    _PLAN_CACHE.clear()


def _plan_cache_key(parts):
    text = json.dumps(parts, sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha1(text.encode('utf-8')).hexdigest()


def _plan_result_copy(raw, meta_by_id):
    """Flache Kopie eines plan()-Ergebnisses: neue Schritt-, Warnungs- und Item-Objekte, meta der Items aus
    meta_by_id (leer für den Cache). Listen darin (Aktionen, Ressourcen, Gramm) werden geteilt und nirgends
    verändert."""
    def fresh(it):
        return replace(it, meta=dict(meta_by_id.get(it.id) or {}))
    out = dict(raw)
    out['steps'] = [dict(st, item=fresh(st['item'])) for st in raw['steps']]
    out['unplannable'] = [dict(u, item=fresh(u['item'])) for u in raw['unplannable']]
    out['manual'] = [dict(u, item=fresh(u['item'])) for u in raw['manual']]
    out['warnings'] = [dict(w) for w in raw['warnings']]
    return out


def build_planner(settings, worker_state, spools, spool_err, save=True):
    q = store.get_queue()
    spool_by_id = spool_map(spools)
    # Überzählige Einträge (z. B. nach Ändern der Anzahl) und Einträge erledigter Plates aufräumen
    for e in list(q.entries):
        if e.plate is None:
            db.session.delete(e)
    for plate in {e.plate for e in q.entries if e.plate}:
        store.prune_queue_entries(plate)
    db.session.flush()
    entries = sorted(q.entries, key=lambda e: e.position)
    visible = [e for e in entries if e.plate and not e.plate.file.archived]
    printing_plates = PlanPlate.query.filter_by(status='druckt').all()
    # Je druckender Plate gehört ein Eintrag zum laufenden Druck (bleibt bei Abbruch im Plan)
    printing_entry_ids = set()
    for p in printing_plates:
        es = [e for e in entries if e.plate_id == p.id]
        if es:
            printing_entry_ids.add(min(es, key=lambda e: (e.skipped, e.position)).id)
    open_entries = [e for e in visible if not e.skipped and e.id not in printing_entry_ids]
    skipped = [e for e in visible if e.skipped and e.id not in printing_entry_ids]

    resources = {}

    def res(key):
        if key not in resources:
            resources[key] = store.resource_info(key, spool_by_id)
        return key

    items = []
    copy_no = {}
    for e in open_entries:
        plate = e.plate
        copy_no[plate.id] = copy_no.get(plate.id, (plate.printed_count or 0) + (1 if plate.status == 'druckt' else 0)) + 1
        res_keys, grams = [], {}
        for f in plate.filaments:
            key = res(store.filament_resource_key(f))
            if key not in res_keys:
                res_keys.append(key)
            grams[key] = grams.get(key, 0.0) + (f.used_g or 0.0)
        items.append(Item(id=e.id, label=_copy_label(plate, copy_no[plate.id]), duration_s=plate.print_seconds,
                          resources=res_keys, grams=grams, priority=store.effective_priority(plate.file),
                          meta={'plate': plate, 'entry': e, 'project': plate.file.project},
                          pin=(e.pin_position - 1) if e.pin_position else None,
                          nozzle=plate_nozzle_key(plate.nozzles)))

    # Spulen, die Plates im Plan brauchen (nur liegen im AMS zählt nicht) – nicht als Ersatz verwenden
    needed_spool_ids = {r.get('spool_id') for r in resources.values() if r.get('spool_id')}
    init_keys, trays, ams_source = initial_ams(settings, worker_state, resources, spool_by_id)

    # Einfrieren: Hat sich das AMS seit der letzten Berechnung geändert (z. B. mitten im Spulenwechsel),
    # bleibt der Plan stehen – gleiche Reihenfolge, gleicher AMS-Ausgangsstand. Neu gerechnet wird erst,
    # wenn ein Druck startet/endet oder der Plan geändert wird – und alle Slots bestätigt zugeordnet sind.
    state = q.plan_state or {}
    entries_sig = sorted([e.id, e.pin_position, bool(e.skipped)] for e in visible)
    printing_sig = sorted(p.id for p in printing_plates)
    confirmed = ams_source != 'mqtt' or all(t.get('empty') or t.get('assigned') for t in trays[:4])
    frozen = bool(state.get('ams')) and state['ams'] != init_keys and (
        not confirmed or (state.get('entries') == entries_sig and state.get('printing') == printing_sig))
    plan_keys = init_keys
    if frozen:
        plan_keys = [k if k is None or k.startswith('unknown:') else res(k) for k in state['ams']]
        saved = [eid for eid in state.get('order') or [] if any(e.id == eid for e in open_entries)]
        for it in items:
            # Gemerkte Reihenfolge festhalten; Einträge, die noch nicht im gemerkten Plan stehen, behalten
            # eine echte Fixierung und kommen sonst hinten dran
            it.pin = saved.index(it.id) if it.id in saved else it.pin

    now = wall_now = local_now(settings)
    # Läuft gerade ein Druck, beginnt der Plan erst nach dessen Ende
    ps = (worker_state.printer_state or {}) if worker_state else {}
    job = ps.get('job') or {}
    if job.get('gcode_state') in ('RUNNING', 'PAUSE', 'PREPARE') and job.get('mc_remaining_time'):
        try:
            now = now + timedelta(minutes=int(job['mc_remaining_time']))
        except (TypeError, ValueError):
            pass
    else:
        # Ohne MQTT: manuell gestarteter Druck → Ende aus Startzeit + Druckdauer schätzen
        for p in printing_plates:
            if p.started_at:
                end = to_local(p.started_at, settings) + timedelta(seconds=p.print_seconds or 0)
                now = max(now, end)
    # Laufender Druck als "Schritt 0": Spulen, die er nutzt, bleiben drin; andere Slots können währenddessen
    # schon umgerüstet werden. Ist unklar, welche Slots er nutzt (unzugeordnetes Filament, Druck ohne
    # bekannte Plate), gilt das ganze AMS als belegt.
    running_s = max(0, int((now - wall_now).total_seconds()))
    running_needs = set()
    if running_s:
        for p in printing_plates:
            running_needs |= {store.filament_resource_key(f) for f in p.filaments}
        loaded = {k for k in plan_keys if k}
        if not printing_plates or not running_needs <= loaded:
            running_needs = loaded
    # Auf die Minute: gleiche Minute → gleicher Plan (Ergebnis-Cache; geplante Zeiten ohne Sekunden)
    now = now.replace(second=0, microsecond=0)
    # Eingebaute Düse: friert nicht mit ein – es gilt immer die aktuelle (der Wechsel ist gemacht, sobald der
    # Drucker die neue Düse meldet)
    nozzle, nozzle_source = installed_nozzle(settings, worker_state, printing_plates)

    cfg = Config(
        running_s=running_s,
        running_needs=frozenset(running_needs),
        mode='nacht' if settings.plan_mode == 'nacht' else 'wechsel',
        now=now,
        absences=absences_config(settings),
        change_s=int((settings.plan_change_minutes or 0) * 60),
        change_value_s=int((settings.plan_change_value_minutes if settings.plan_change_value_minutes is not None
                            else 60) * 60),
        # Läuft ein Druck, ist er Schritt 1 – der Plan zählt ab 2
        step_offset=1 if printing_plates or job.get('gcode_state') in ('RUNNING', 'PAUSE', 'PREPARE') else 0,
        nozzle=nozzle,
        nozzle_change_s=int(round(max(0.0, float(_setting(settings, 'plan_nozzle_change_minutes',
                                                          NOZZLE_CHANGE_MINUTES))) * 60)),
        nozzle_weight=max(0.0, float(_setting(settings, 'plan_nozzle_change_weight', NOZZLE_CHANGE_WEIGHT))),
    )
    unsure = settings.plan_color_unsure or 25.0
    overrides = store.replacement_overrides()
    # Eingefroren: Nachfüllspulen und Slot-Belegung je Schritt wie bei der letzten Berechnung – sonst
    # würfeln geänderte Restgewichte oder die Uhrzeit die Wechsel neu (andere Spule raus als angezeigt)
    frozen_repl = {k: int(v.split(':')[1]) for k, v in (state.get('repl') or {}).items()
                   if frozen and isinstance(v, str) and v.startswith('spool:')}
    slot_hints = ({int(eid): ams for eid, ams in (state.get('after') or {}).items()} if frozen else None)

    def replacement_for(key, needed_g):
        info = resources.get(key) or {}
        sp = info.get('spool')
        if not sp:
            return None
        fixed = spool_by_id.get(overrides.get(sp['id']))
        kept = spool_by_id.get(frozen_repl.get(key)) if frozen_repl.get(key) else None
        if fixed and not fixed.get('archived'):
            rep = fixed           # zentral festgelegte Nachfüllspule
        elif kept and not kept.get('archived'):
            rep = kept            # eingefrorener Plan: dieselbe automatisch gewählte Nachfüllspule wie damals
        else:
            from utils.plan_match import find_replacement
            rep = find_replacement(sp, needed_g, spools, unsure=unsure, exclude_ids=needed_spool_ids)
        if not rep:
            return None
        new_key = f'spool:{rep["id"]}'
        return new_key, store.resource_info(new_key, spool_by_id)

    refill_buffer = settings.plan_refill_buffer_g if settings.plan_refill_buffer_g is not None else 30.0

    def buffer_for(key):
        # Puffer nur mit festgelegter Nachfüllspule – "automatisch" plant wie bisher nach Waage
        sp = (resources.get(key) or {}).get('spool')
        fixed = spool_by_id.get(overrides.get(sp['id'])) if sp else None
        return refill_buffer if fixed and not fixed.get('archived') else 0.0

    # Fingerabdruck über alles, was plan() beeinflusst (siehe _PLAN_CACHE)
    cache_key = _plan_cache_key({
        'items': [[it.id, e.pin_position, it.pin, it.label, it.duration_s, it.resources, it.grams, it.priority,
                   it.nozzle]
                  for it, e in zip(items, open_entries)],
        'entries': entries_sig, 'printing': printing_sig, 'ams': plan_keys, 'frozen': frozen,
        'now': now.strftime(ABSENCE_DT),
        'config': [cfg.mode, cfg.change_s, cfg.change_value_s, cfg.step_offset, cfg.absences],
        'nozzle': [cfg.nozzle, cfg.nozzle_change_s, cfg.nozzle_weight],
        'running': [cfg.running_s // 60, sorted(cfg.running_needs)],
        'unsure': unsure, 'refill_buffer': refill_buffer, 'needed': sorted(needed_spool_ids),
        'overrides': {str(k): v for k, v in overrides.items()}, 'frozen_repl': frozen_repl,
        'slot_hints': {str(k): v for k, v in slot_hints.items()} if slot_hints else None,
        'spools': [[sp.get(f) for f in _SPOOL_KEY_FIELDS] for sp in spools or []],
    })
    cached = _PLAN_CACHE.get('last')
    if cached and cached[0] == cache_key:
        raw = cached[1]
    else:
        raw = plan(items, resources, plan_keys, cfg, base_order=[e.id for e in open_entries],
                   replacement_for=replacement_for, buffer_for=buffer_for, slot_hints=slot_hints)
        raw = _plan_result_copy(raw, {})          # ohne DB-Objekte in den Cache
        _PLAN_CACHE['last'] = (cache_key, raw)
    result = _plan_result_copy(raw, {e.id: {'plate': e.plate, 'entry': e, 'project': e.plate.file.project}
                                     for e in open_entries})
    # Ressourcen-Infos dieses Requests dazu: im eingefrorenen Plan stehen frisch zugeordnete AMS-Slots nicht im
    # Fingerabdruck, die Oberfläche braucht aber ihre Beschriftung (gleiche Schlüssel haben denselben Inhalt)
    result['resources'] = {**result['resources'], **resources}
    if frozen:
        # Intern festgehaltene Reihenfolge ist keine Fixierung durch den Nutzer
        for st in result['steps']:
            real = st['item'].meta['entry'].pin_position is not None
            st['pinned'] = real
            st['item'].pin = st['item'].pin if real else None
            if not real:
                st['reasons'] = [x for x in st['reasons'] if not x.startswith('fixiert an Position')]
    # Exemplar-Nummern in Druckreihenfolge (1/4, 2/4 …), nicht in Eintragsreihenfolge
    seen = {}
    for st in result['steps']:
        plate = st['item'].meta['plate']
        if (plate.quantity or 1) > 1:
            base = (plate.printed_count or 0) + (1 if plate.status == 'druckt' else 0)
            seen[plate.id] = seen.get(plate.id, base) + 1
            st['label'] = st['item'].label = _copy_label(plate, seen[plate.id])
    # Haken-Schlüssel für den Düsenwechsel („Nächste Schritte“), je Plate und Wechsel
    for st in result['steps']:
        st['nozzle_check'] = (nozzle_check_key(st['item'].meta['plate'].id, st['nozzle_change'])
                              if st.get('nozzle_change') else None)
    for w in result['warnings']:
        sp = (resources.get(w['resource']) or {}).get('spool')
        w['spool_id'] = sp['id'] if sp else None
        w['fixed'] = bool(sp and overrides.get(sp['id']))
        w['candidates'] = replacement_candidates(sp, spools, unsure) if sp else []

    # Planungsstand: wann die Grundlage des Plans (Reihenfolge, AMS-Ausgangsstand, Slot-Belegung) zuletzt neu
    # entstanden ist. Eingefroren gilt der gemerkte Stand; sonst bleibt der Zeitpunkt, solange sich die
    # Grundlage nicht ändert – neu geladen wird die Seite ständig, das ist „Seite berechnet“.
    new_state = None
    if frozen:
        plan_at = state.get('at')
    else:
        new_state = {'ams': init_keys, 'order': result['order'], 'entries': entries_sig,
                     'printing': printing_sig,
                     'after': {str(st['id']): list(st['ams_after']) for st in result['steps']},
                     'repl': {w['resource']: w['replacement'] for w in result['warnings']
                              if w.get('replacement')}}
        same = state.get('at') and {k: v for k, v in state.items() if k != 'at'} == new_state
        plan_at = state['at'] if same else wall_now.strftime(PLAN_AT_FMT)
        new_state['at'] = plan_at
    try:
        plan_at = datetime.strptime(plan_at, PLAN_AT_FMT) if plan_at else None
    except (TypeError, ValueError):
        plan_at = None

    if save:
        if new_state is not None and new_state != state:
            q.plan_state = new_state
        # Berechnete Reihenfolge und Zeiten merken → stabiler Plan, Fertigstellung je Projekt
        if result['order'] != [e.id for e in open_entries][:len(result['order'])]:
            store.queue_set_order(result['order'])
        by_entry = {e.id: e for e in open_entries}
        for st in result['steps']:
            e = by_entry.get(st['id'])
            if e is None:
                continue
            if e.planned_start != st['start'] or e.planned_end != st['end']:
                e.planned_start, e.planned_end = st['start'], st['end']
            # Jeden Schritt merken – auch wenn eine spätere Plate zuerst gestartet wird
            snap = step_snapshot(st, result['resources'])
            if e.snapshot != snap:
                e.snapshot = snap
        for e in skipped:
            e.planned_start = e.planned_end = None
        db.session.commit()

    planned = {}
    for e in visible:
        if e.id not in printing_entry_ids:
            planned[e.plate_id] = planned.get(e.plate_id, 0) + 1
    avail = []
    for p in available_plates():
        missing = store.open_copies(p) - planned.get(p.id, 0)
        if missing > 0:
            p.missing_copies = missing
            avail.append(p)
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
        g['rest_s'] = sum(p.print_seconds * p.missing_copies for p in g['plates'])

    printing_steps = []
    for p in printing_plates:
        e = next((x for x in entries if x.id in printing_entry_ids and x.plate_id == p.id), None)
        snap = (e.snapshot if e is not None else None) or plate_snapshot(p, spool_by_id, init_keys,
                                                                         store.replacement_overrides())
        actions = action_status(snap.get('actions') or [], snap.get('ams_start') or init_keys)
        printing_steps.append({'plate': p, 'entry': e, 'snap': snap, 'actions': actions,
                               'missed': sum(1 for a in actions if a['done'] is False),
                               # Düsenwechsel des laufenden Schritts: gemacht? (None = unklar bzw. keiner geplant)
                               'nozzle_change': snap.get('nozzle_change'),
                               'nozzle_done': nozzle_change_done(snap.get('nozzle_change'), nozzle, nozzle_source)})

    plan_spool_ids = [r.get('spool_id') for r in result['resources'].values() if r.get('spool_id')]
    reels = reel_summary(spools, plan_spool_ids)
    from models import PlanPrintEvent
    recent = (PlanPrintEvent.query.filter_by(kind='finish').order_by(PlanPrintEvent.id.desc()).limit(8).all())
    return {
        'result': result,
        'resources': result['resources'],
        'reels': reels,
        'absences': cfg.absences,
        'absence_rows': absence_week_rows(settings, wall_now),
        # Abwesenheiten, in denen es jetzt gerade ist (ohne Verschiebung durch einen laufenden Druck) → „Bin da“
        'current_absences': current_absences(cfg.absences, wall_now),
        # „Bin da“ gilt gerade: Ende des Anwesenheitsfensters, sonst None
        'present_minutes': PRESENT_MINUTES,
        'present_until': next((w[1] for w in [present_window(settings)] if w and w[0] <= wall_now < w[1]), None),
        'groups': group_list,
        'available_count': sum(p.missing_copies for p in avail),
        'open_entries': open_entries,
        'skipped': skipped,
        'printing': printing_plates,
        'printing_steps': printing_steps,
        'recent': recent,
        'init_keys': init_keys,
        'plan_keys': plan_keys,
        'frozen': frozen,
        'frozen_confirmed': confirmed,
        'plan_at': plan_at,
        'trays': trays,
        'ams_source': ams_source,
        # Eingebaute Düse: Schlüssel, Beschriftung („0.4 HF“ / „0.4 Standard“) und Quelle ('mqtt' | 'druck' | None)
        'nozzle': {'key': nozzle, 'label': nozzle_label(nozzle, long=True) if nozzle else None,
                   'source': nozzle_source},
        'now': now,
        'config': cfg,
        'spool_err': spool_err,
        'fmt_duration': fmt_duration,
    }


SNAPSHOT_RES_KEYS = ('label', 'name', 'title', 'short', 'location', 'color', 'colors', 'material', 'assigned',
                     'external')


def step_snapshot(st, resources):
    """Schritt 1 als JSON merken – die Handy-Ansicht zeigt ihn weiter, solange er druckt."""
    keys = set(st['need']) | set(st.get('external') or []) | {k for k in st['ams_after'] if k}
    keys |= {a['res'] for a in st['actions'] if a.get('res')}
    snap = {
        'label': st['label'],
        'duration_s': st['duration_s'],
        'actions': [{'type': a['type'], 'slot': a['slot'], 'res': a['res'], 'now': bool(a.get('now'))}
                    for a in st['actions']],
        'external_in': list(st.get('external_in') or []),
        'ams_after': list(st['ams_after']),
        'filaments': [dict(f) for f in st.get('filaments') or []],
        'warnings': list(st['warnings']),
        'through': list(st['through']),
        'res': {k: {x: (resources.get(k) or {}).get(x) for x in SNAPSHOT_RES_KEYS}
                for k in keys if isinstance(k, str) and not k.startswith('unknown:')},
    }
    # Düsenwechsel vor diesem Schritt – nur wenn einer ansteht (Schlüssel als Listen: so kommt es aus der DB zurück)
    change = nozzle_change_snapshot(st.get('nozzle_change'))
    if change:
        snap['nozzle_change'] = change
    return snap


def action_status(actions, ams_keys):
    """Geplante Wechsel des laufenden Drucks gegen die echte Belegung (beim Start, sonst jetzt) prüfen.
    done: True = gemacht, False = ausgelassen, None = unklar (Slot belegt, aber keiner Spule zugeordnet)."""
    keys = list(ams_keys or [])
    loaded = {k for k in keys if k}
    out = []
    for a in actions:
        res = a.get('res')
        slot = a.get('slot')
        here = keys[slot] if isinstance(slot, int) and 0 <= slot < len(keys) else None
        here_unknown = isinstance(here, str) and here.startswith('unknown:')
        if a.get('type') == 'out':
            if isinstance(res, str) and res.startswith('unknown:'):
                # Unbekannte Spule raus: steckt wieder etwas Unbekanntes drin, kann es auch eine andere sein
                done = None if here_unknown else True
            else:
                done = res not in loaded
        elif res in loaded:
            done = True
        else:
            done = None if here_unknown else False
        out.append(dict(a, done=done))
    return out


def plate_snapshot(plate, spool_by_id, ams_keys=(), overrides=None):
    """Ersatz, wenn kein Schritt gemerkt ist (z. B. außerhalb des Plans gestartet): Filamente der Plate,
    Slot laut aktuellem AMS. Reicht eine Spule nicht und ist eine Nachfüllspule festgelegt, steht die
    mit dem Rest dabei."""
    used, res = {}, {}

    def add(key, g):
        used[key] = used.get(key, 0.0) + g
        if key not in res:
            info = store.resource_info(key, spool_by_id)
            res[key] = {x: info.get(x) for x in SNAPSHOT_RES_KEYS}

    for f in plate.filaments:
        add(store.filament_resource_key(f), f.used_g or 0.0)
    for key, g in list(used.items()):
        sp = spool_by_id.get(int(key.split(':')[1])) if key.startswith('spool:') else None
        rep = spool_by_id.get((overrides or {}).get(sp['id'])) if sp else None
        left = (sp or {}).get('remaining_weight')
        if rep and left is not None and g > left + 1e-6:
            used[key] = max(0.0, float(left))
            add(f'spool:{rep["id"]}', g - used[key])
    slot_of = {k: i for i, k in enumerate(ams_keys or []) if k}
    filaments = [{'resource': k, 'grams': round(g, 1), 'slot': slot_of.get(k),
                  'external': bool(res[k].get('external'))}
                 for k, g in sorted(used.items(), key=lambda kv: (slot_of.get(kv[0], 9), kv[0]))]
    return {'filaments': filaments, 'res': res, 'duration_s': plate.print_seconds}


def replacement_candidates(spool, spools, unsure, limit=12):
    """Mögliche Wechselspulen für die Auswahl: gleiches Material, ähnliche Farbe, andere Spule."""
    from utils.plan_match import color_cost, spool_colors
    out = []
    for sp in spools or []:
        if sp.get('archived') or sp['id'] == spool['id']:
            continue
        if material_key(sp.get('material')) != material_key(spool.get('material')):
            continue
        cols = spool_colors(spool)
        d = min((color_cost(c, sp) for c in cols), default=50.0)
        if d <= unsure:
            out.append((d, -(sp.get('remaining_weight') or 0), sp))
    out.sort(key=lambda t: (t[0], t[1]))
    return [{'id': sp['id'], 'label': store.resource_info(f'spool:{sp["id"]}', {sp['id']: sp})['label'],
             'remaining': sp.get('remaining_weight')} for _, _, sp in out[:limit]]


def project_finish_times(settings):
    """Projekt-ID → voraussichtliches Ende, wenn ALLE offenen Exemplare des Projekts eingeplant sind
    (aus der letzten Planberechnung)."""
    from models import PlanQueueEntry
    entries = (PlanQueueEntry.query.join(PlanPlate).join(PlanFile)
               .filter(PlanFile.project_id.isnot(None), PlanQueueEntry.skipped.is_(False)).all())
    by_project = {}
    for e in entries:
        by_project.setdefault(e.plate.file.project_id, []).append(e)
    out = {}
    for pid, es in by_project.items():
        project = es[0].plate.file.project
        open_total = sum(store.open_copies(p) for f in project.files if not f.archived for p in f.plates)
        if open_total and len(es) >= open_total and all(e.planned_end for e in es):
            out[pid] = max(e.planned_end for e in es)
    return out
