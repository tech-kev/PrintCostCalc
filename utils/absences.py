"""Abwesenheiten für den Wochenkalender: Serien und einmalige Termine prüfen, ändern und je Woche ausgeben.

Gespeichert wird in den Einstellungen:
  plan_absences       Serien [{'id', 'name', 'days', 'start', 'end', 'no_change_before', 'valid_from'?,
                      'valid_until'?, 'skip'?: ['2026-12-24'], 'pause_from'?, 'pause_until'?}]
  plan_absences_once  einmalige [{'id', 'name', 'from', 'until', 'no_change_before'}]
„Nur dieser Termin“ einer Serie heißt: Tag in `skip` eintragen und ggf. einen einmaligen Termin dafür anlegen.
Welche Termine es gibt, entscheidet allein utils.planner – der Kalender zeigt damit immer, womit geplant wird.
"""
import re
import uuid
from datetime import datetime, time, timedelta

from utils.planner import WEEKDAYS, absence_dates, absence_intervals, active_parts, nochange_zones
from utils.plan_view import (ABSENCE_DT, absences_config, clean_once_absences, parse_local_date, parse_local_dt,
                             series_list)

DAY_MIN = 1440
WEEK_MIN = 7 * DAY_MIN
KEEP_SKIP = timedelta(days=60)      # vergangene Ausnahmen danach vergessen


def _hhmm(value):
    m = re.fullmatch(r'(\d{1,2}):(\d{2})', str(value or '').strip())
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        return None
    return f'{int(m.group(1)):02d}:{m.group(2)}'


def _name(a):
    return str(a.get('name') or '').strip()[:40] or 'Abwesend'


def series_entry(a, now=None):
    """Serie prüfen und in Speicherform bringen; ValueError mit Meldung, wenn sie nicht gültig ist.
    Mit `now` fallen abgelaufene Pausen und alte Ausnahmen weg."""
    start, end = _hhmm(a.get('start')), _hhmm(a.get('end'))
    raw_days = a.get('days') if isinstance(a.get('days'), list) else []
    days = sorted({int(d) for d in raw_days if str(d).isdigit() and 0 <= int(d) < 7})
    if not start or not end:
        raise ValueError('Bitte „Weg ab“ und „Wieder da“ als Uhrzeit angeben.')
    if start == end:
        raise ValueError('„Weg ab“ und „Wieder da“ sind gleich – für einen ganzen Tag z. B. 00:00 bis 23:59.')
    if not days:
        raise ValueError('Bitte mindestens einen Wochentag wählen.')
    out = {'id': str(a.get('id') or uuid.uuid4().hex[:8])[:16], 'name': _name(a), 'days': days,
           'start': start, 'end': end, 'no_change_before': bool(a.get('no_change_before'))}
    first, last = parse_local_date(a.get('valid_from')), parse_local_date(a.get('valid_until'))
    if first and last and last < first:
        raise ValueError('„Gilt bis“ muss nach „Gilt ab“ liegen.')
    if first:
        out['valid_from'] = first.isoformat()
    if last:
        out['valid_until'] = last.isoformat()
    raw_skip = a.get('skip') if isinstance(a.get('skip'), list) else []
    skip = sorted({d for d in map(parse_local_date, raw_skip) if d and (not now or d > now.date() - KEEP_SKIP)})
    if skip:
        out['skip'] = [d.isoformat() for d in skip]
    pause_from, pause_until = parse_local_dt(a.get('pause_from')), parse_local_dt(a.get('pause_until'))
    if pause_from and not pause_until:
        raise ValueError('Bitte angeben, bis wann die Serie pausiert.')
    if pause_from and pause_until <= pause_from:
        raise ValueError('Das Ende der Pause muss nach ihrem Beginn liegen.')
    if pause_until and (not now or pause_until > now):
        # ohne „von“ gilt die Pause ab sofort
        pause_from = pause_from or now
        if pause_from:
            out['pause_from'] = pause_from.strftime(ABSENCE_DT)
        out['pause_until'] = pause_until.strftime(ABSENCE_DT)
    return out


def import_series(entries):
    """Serien aus einer Export-Datei: ungültige weglassen, jede bekommt eine eindeutige ID."""
    out, seen = [], set()
    for a in entries:
        if not isinstance(a, dict):
            continue
        try:
            try:
                entry = series_entry(a)
            except ValueError:
                # Nur Pause oder Gültigkeit unbrauchbar: die Serie selbst trotzdem übernehmen
                entry = series_entry({k: v for k, v in a.items() if not k.startswith(('pause_', 'valid_'))})
        except ValueError:
            continue
        if not a.get('id') or entry['id'] in seen:
            entry['id'] = uuid.uuid4().hex[:8]
        seen.add(entry['id'])
        out.append(entry)
    return out


def once_entry(a, now):
    """Einmaligen Termin prüfen (ohne „von“ ab jetzt); ValueError mit Meldung, wenn er nicht gültig ist."""
    start = parse_local_dt(a.get('from') or now.strftime(ABSENCE_DT))
    end = parse_local_dt(a.get('until'))
    if not start or not end or end <= start:
        raise ValueError('„Wieder da“ muss nach „Weg ab“ liegen.')
    if end <= now:
        raise ValueError('Der Zeitraum liegt in der Vergangenheit.')
    return {'id': str(a.get('id') or uuid.uuid4().hex[:8])[:16], 'name': _name(a),
            'from': start.strftime(ABSENCE_DT), 'until': end.strftime(ABSENCE_DT),
            'no_change_before': bool(a.get('no_change_before'))}


# ── Ändern (LookupError = gibt es nicht mehr) ────────────────────────────

def save_once(settings, data, now, entry_id=None):
    """Einmaligen Termin anlegen oder (mit entry_id) ersetzen."""
    entries = list(settings.plan_absences_once or [])
    if entry_id is not None and not any(str(a.get('id')) == entry_id for a in entries):
        raise LookupError(entry_id)
    entry = once_entry({**data, 'id': entry_id}, now)
    settings.plan_absences_once = clean_once_absences(
        [a for a in entries if str(a.get('id')) != entry['id']] + [entry], now)
    return entry


def delete_once(settings, entry_id, now):
    settings.plan_absences_once = clean_once_absences(
        [a for a in settings.plan_absences_once or [] if str(a.get('id')) != entry_id], now)


def _find(settings, series_id):
    entries = series_list(settings)
    for i, a in enumerate(entries):
        if a['id'] == series_id:
            return entries, i
    raise LookupError(series_id)


def save_series(settings, data, now, series_id=None):
    """Serie anlegen oder (mit series_id) ändern; Ausnahmen bleiben dabei erhalten. `once_id` in den Daten:
    dieser einmalige Termin wird zur Serie und fällt dafür weg."""
    if series_id is None:
        entries = series_list(settings)
        entry = series_entry({**data, 'id': None, 'skip': None}, now)
        entries.append(entry)
    else:
        entries, i = _find(settings, series_id)
        entry = entries[i] = series_entry({**data, 'id': series_id, 'skip': entries[i].get('skip')}, now)
    settings.plan_absences = entries
    if series_id is None and data.get('once_id'):
        delete_once(settings, str(data['once_id']), now)
    return entry


def delete_series(settings, series_id):
    entries, i = _find(settings, series_id)
    del entries[i]
    settings.plan_absences = entries


def skip_date(settings, series_id, day, now, replace=None):
    """Einen Termin der Serie ausfallen lassen; mit `replace` tritt ein einmaliger Termin an seine Stelle."""
    entries, i = _find(settings, series_id)
    day = parse_local_date(day)
    if not day or day.weekday() not in (entries[i].get('days') or []):
        raise ValueError('An diesem Tag hat die Serie keinen Termin.')
    if replace is not None:
        save_once(settings, replace, now)
    entries[i] = dict(entries[i], skip=sorted({*(entries[i].get('skip') or []), day.isoformat()}))
    settings.plan_absences = entries


def restore_date(settings, series_id, day):
    entries, i = _find(settings, series_id)
    rest = [d for d in entries[i].get('skip') or [] if d != day]
    entries[i] = {k: v for k, v in entries[i].items() if k != 'skip'}
    if rest:
        entries[i]['skip'] = rest
    settings.plan_absences = entries


# ── Wochenansicht ────────────────────────────────────────────────────────

def monday_of(value, now):
    """Montag der Woche zu '2026-12-24' (Unsinn und ferne Jahre → aktuelle Woche)."""
    day = parse_local_date(value)
    if not day or not 2000 <= day.year <= 2100:
        day = now.date()
    return day - timedelta(days=day.weekday())


def week_view(settings, monday, now):
    """Alles für eine Kalenderwoche: Termine, freie Zeiten und Zonen in Minuten ab Montag 00:00."""
    base = datetime.combine(monday, time())

    def minute(dt):
        return int((dt - base).total_seconds() // 60)

    config = absences_config(settings)
    blocks = []
    for a in config:
        # Ab Sonntag davor: dessen Nacht reicht in den Montag. Entfallene Termine mit ausgeben (gestrichelt).
        for ws, we in absence_dates(dict(a, skip=[]), monday - timedelta(days=1), 8):
            if minute(we) <= 0 or minute(ws) >= WEEK_MIN:
                continue
            skipped = not a.get('once') and ws.date() in a['skip']
            blocks.append({
                'kind': 'once' if a.get('once') else 'series', 'id': a['id'], 'name': a['name'],
                'date': ws.date().isoformat(), 'start': ws.strftime(ABSENCE_DT), 'end': we.strftime(ABSENCE_DT),
                'from': minute(ws), 'to': minute(we), 'skipped': skipped,
                'no_change_before': a['no_change_before'],
                'parts': [] if skipped else [[minute(x), minute(y)] for x, y in active_parts(a, ws, we)]})
    blocks.sort(key=lambda b: (b['from'], -b['to']))

    away = [(minute(s), minute(e)) for s, e, _ in absence_intervals(base, config, days=8)]
    free, t = [], 0
    for s, e in away:
        if s > t:
            free.append((t, min(s, WEEK_MIN)))
        t = max(t, e)
        if t >= WEEK_MIN:
            break
    if t < WEEK_MIN:
        free.append((t, WEEK_MIN))
    # Sperrzonen nur zeigen, wo auch jemand da ist
    zones = [[max(zs, fs), min(ze, fe)] for zs, ze in
             ((minute(s), minute(e)) for s, e, _ in nochange_zones(base, config, days=8))
             for fs, fe in free if min(ze, fe) > max(zs, fs)]

    days = []
    for d in range(7):
        day, lo = monday + timedelta(days=d), d * DAY_MIN
        days.append({'label': WEEKDAYS[d], 'date': day.isoformat(), 'short': day.strftime('%d.%m.'),
                     'today': day == now.date(),
                     'free': [[max(s, lo) - lo, min(e, lo + DAY_MIN) - lo] for s, e in free
                              if min(e, lo + DAY_MIN) > max(s, lo)]})
    sunday = monday + timedelta(days=6)
    left = monday.strftime('%d.%m.' if monday.year == sunday.year else '%d.%m.%Y')
    this_monday = now.date() - timedelta(days=now.weekday())
    return {'monday': monday.isoformat(), 'kw': monday.isocalendar()[1],
            'range': f"{left} – {sunday.strftime('%d.%m.%Y')}",
            'prev': (monday - timedelta(days=7)).isoformat(), 'next': (monday + timedelta(days=7)).isoformat(),
            'current': monday == this_monday, 'now': minute(now) if monday == this_monday else None,
            'today': now.date().isoformat(), 'now_iso': now.strftime(ABSENCE_DT),
            'days': days, 'blocks': blocks, 'zones': zones, 'series': series_list(settings)}
