"""Eigenschaftstest für den Planer: zufällige Kombinationen aller Dimensionen gegen feste Regeln.

Statt einzelne Szenarien von Hand zu bauen, würfelt der Test viele Konstellationen aus und prüft, was ein Plan
NIE verletzen darf. Findet er etwas, nennt er den Seed – damit lässt sich der Fall exakt nachstellen
(`scenario(seed)`).

Dimensionen
  * Aufrufzeitpunkt: wach, Nacht, Arbeit, exakt an einer Grenze (23:30, 05:00, 05:50, 16:00), kurz vor einer
    Abwesenheit (Wechsel passt nicht mehr), Wochenende
  * AMS: leer, teils belegt, voll, unbekannte Belegung, Spule nicht mehr in Spoolman
  * Plates: 0 bis 20 plus Kopien, 1 bis 5 Spulen (5 = nicht planbar), TPU (extern, auch als einzige Spule),
    doppelte Ressource, Dauer 0 bis 30 h
  * Spulen: Rest unbekannt / reichlich / knapp / leer; Nachfüllspule keine / automatisch / festgelegt mit Puffer
    (auch zu klein) / eine Spule, die schon im AMS liegt oder von anderen Plates gebraucht wird
  * Prioritäten und Pins (auch außerhalb des Bereichs und kollidierend)
  * Abwesenheiten: keine, Nacht, Nacht + Arbeit, "keine Wechsel davor", zusätzliche Abwesenheit, pausiert,
    einmalig (auch mehrtägig und schon laufend), Grenzfälle (fast immer abwesend, Start = Ende)
  * Modus wechsel/nacht, Wechselzeit 0/5/10 min, Schritt-Offset, Slot-Hinweise eines eingefrorenen Plans
    (auch lückenhaft)

Regeln
  * Jede planbare Plate kommt genau einmal vor; fixierte stehen an ihrer Position
  * Alles Benötigte liegt im AMS, nichts doppelt, 4 Slots, externe Spulen werden nie ins AMS gelegt
  * Die Aktionen passen zum AMS davor und danach (raus nimmt, was drin lag; danach stimmt die Belegung)
  * Zeiten: monoton, kein Start und kein Wechsel innerhalb einer Abwesenheit, Ende = Start + Dauer
  * dringend hart vorne, niedrigst hart hinten (ohne Pins)
  * Reicht eine Spule laut Rest nicht, gibt es eine Warnung dazu; ein Wechsel in einer "keine Wechsel"-Zone
    trägt den Hinweis am Schritt
  * Gramm je Schritt und je Spule stimmen überein, jede Warnung hat Text und bekannte Ersatzspule
  * Deterministisch: gleicher Aufruf, gleiches Ergebnis; stabil: das Ergebnis als Basis liefert sich selbst

Mehr Szenarien: PLANNER_FUZZ_SEEDS=5000 tests/run_unit.sh 3.13 -k invariants
"""
import os
import random
from datetime import datetime, time as dtime, timedelta

import pytest

from utils.planner import SLOTS, Config, Item, absence_intervals, nochange_zones, plan

COLS = ['Rot', 'Gelb', 'Grün', 'Orange', 'Schwarz', 'Lila', 'Weiß', 'Blau', 'Grau']
SEEDS = int(os.environ.get('PLANNER_FUZZ_SEEDS') or 250)


def _resources(rnd):
    res = {}
    for i, k in enumerate(COLS, 1):
        rem = rnd.choice([None, None, 1000, 300, 40, 15, 3, 0])
        res[k] = {'label': f'Ort {i} ({k})', 'name': k, 'short': str(i), 'location': str(i), 'remaining': rem}
    if rnd.random() < 0.4:
        res['TPU'] = {'label': 'Ort 23 (TPU)', 'name': 'TPU', 'short': '23', 'location': '23', 'external': True,
                      'remaining': rnd.choice([None, 500, 5])}
    return res


def _absences(rnd):
    night = {'name': 'Nacht', 'days': list(range(7)), 'start': dtime(rnd.choice([22, 23]), rnd.choice([0, 30])),
             'end': dtime(rnd.choice([5, 6, 7]), 0)}
    work = {'name': 'Arbeit', 'days': [0, 1, 2, 3, 4], 'start': dtime(5, 50), 'end': dtime(16, 0),
            'no_change_before': rnd.random() < 0.6}
    sport = {'name': 'Sport', 'days': [1, 3], 'start': dtime(17, 0), 'end': dtime(19, 30), 'no_change_before': True}
    once = {'once': True, 'name': 'Unterwegs', 'start': datetime(2026, 12, 2, 13, 0), 'end': datetime(2026, 12, 2, 18, 0),
            'no_change_before': True}
    trip = {'once': True, 'name': 'Wochenende weg', 'start': datetime(2026, 12, 4, 17, 0), 'end': datetime(2026, 12, 6, 20, 0)}
    paused = dict(night, pause_from=datetime(2026, 12, 1, 20, 0), pause_until=datetime(2026, 12, 2, 12, 0))
    return rnd.choice([[], [night], [night, work], [night, dict(work, no_change_before=True)], [night, work, sport],
                       [paused, work], [night, once], [night, work, trip],
                       [{'name': 'Immer', 'days': list(range(7)), 'start': dtime(0, 0), 'end': dtime(0, 1)}],
                       [dict(night, start=dtime(0, 0), end=dtime(0, 0))]])


def _items(rnd, res):
    n = rnd.choice([0, 1, 2, 3, 5, 8, 12, 12, 20])
    items = []
    for i in range(n):
        cols = rnd.sample(COLS, rnd.choice([1, 1, 2, 2, 3, 4, 5]))
        if 'TPU' in res and rnd.random() < 0.25:
            cols = cols[:3] + ['TPU'] if rnd.random() < 0.8 else ['TPU']      # auch Plates nur mit TPU
        if rnd.random() < 0.15 and len(cols) > 1:
            cols = cols + [cols[0]]                    # zwei Slicer-Slots, eine Spule
        h = rnd.choice([0, 0.2, 0.5, 1, 2, 4, 7, 12, 30])
        item = Item(id=f'P{i}', label=f'P{i}', duration_s=int(h * 3600), resources=cols,
                    grams={c: rnd.choice([0, 2, 10, 50, 200]) for c in cols},
                    priority=rnd.choice(['normal'] * 5 + ['hoch', 'dringend', 'niedrig', 'niedrigst']))
        if rnd.random() < 0.25:
            item.pin = rnd.randint(0, n + 2)
        items.append(item)
    for c in range(rnd.choice([0, 0, 3])):
        if items:
            src = rnd.choice(items)
            items.append(Item(id=f'{src.id}k{c}', label=src.label, duration_s=src.duration_s,
                              resources=list(src.resources), grams=dict(src.grams), priority=src.priority))
    return items


def _initial(rnd):
    return rnd.sample(COLS + [None] * 3 + ['unknown:0', 'unknown:1', 'unknown:2', 'unknown:3', 'spool:999'], 4)


def _now(rnd):
    base = datetime(2026, 12, rnd.choice([1, 2, 4, 5, 6]), 0, 0)       # Di, Mi, Fr, Sa, So
    # auch exakt an Grenzen: 05:00 (Nacht endet), 05:50 (Arbeit beginnt), 16:00 (Arbeit endet), 23:30 (Nacht beginnt)
    return base + timedelta(minutes=rnd.choice([0, 30, 60, 300, 345, 350, 600, 960, 1200, 1380, 1405, 1409, 1410, 1420]))


def scenario(seed):
    """Alle Eingaben eines Szenarios; `plan(**scenario(seed))` stellt es nach."""
    rnd = random.Random(seed)
    res = _resources(rnd)
    items = _items(rnd, res)
    initial = _initial(rnd)
    # Laufender Druck: endet bei `now`, läuft seit running_s; seine Spulen (Teilmenge des AMS) bleiben drin
    running_s = rnd.choice([0, 0, 1800, 6 * 3600, 30 * 3600])
    loaded = [k for k in initial if k]
    running_needs = frozenset(rnd.sample(loaded, rnd.randint(0, len(loaded)))) if running_s else frozenset()
    cfg = Config(now=_now(rnd), mode=rnd.choice(['wechsel', 'nacht']), absences=_absences(rnd),
                 change_s=rnd.choice([0, 300, 600]), change_value_s=rnd.choice([600, 3600, 7200]),
                 step_offset=rnd.choice([0, 1]), running_s=running_s, running_needs=running_needs,
                 # Hier zählen die Regeln, nicht die Suchqualität: kleines Budget hält den Test schnell
                 eval_budget=2500 if len(items) > 8 else None)
    repl_mode = rnd.choice(['none', 'auto', 'fixed', 'existing'])
    repl_rem = rnd.choice([1000, 20])
    existing = {k: rnd.choice([c for c in COLS if c != k]) for k in COLS}     # Ersatz = andere vorhandene Spule

    def replacement_for(key, needed):
        if repl_mode == 'none':
            return None
        if repl_mode == 'existing' and key in existing:
            # Ersatzspule, die schon im AMS liegen oder von anderen Plates gebraucht werden kann (fest zugeordnet)
            return existing[key], dict(res[existing[key]], remaining=repl_rem)
        return f'{key}-neu', {'label': f'Ort 90 ({key} neu)', 'name': key, 'short': '90', 'location': '90',
                              'remaining': repl_rem, 'external': bool(res.get(key, {}).get('external'))}

    hints = None
    if items and rnd.random() < 0.2:
        hints = {x.id: rnd.sample(COLS, 4) for x in items}
        for x in rnd.sample(items, len(items) // 2):
            hints[x.id] = [None if rnd.random() < 0.3 else k for k in hints[x.id]] if rnd.random() < 0.5 else None
    base = [x.id for x in items]
    rnd.shuffle(base)
    return dict(items=items, resources=res, initial_slots=initial, config=cfg, base_order=base,
                replacement_for=replacement_for, buffer_for=(lambda k: 30) if repl_mode == 'fixed' else None,
                slot_hints=hints)


def _copy(sc):
    return dict(sc, items=[Item(**{**x.__dict__}) for x in sc['items']], resources={k: dict(v) for k, v in sc['resources'].items()},
                initial_slots=list(sc['initial_slots']), base_order=list(sc['base_order']))


def check(r, sc, strict_pins=True):
    """Alle Regeln auf ein Ergebnis anwenden; Liste der Verstöße (leer = alles gut).

    strict_pins=False: Pins nicht gegen die Position prüfen (eingefrorener Plan: dort hält der Planer intern die
    gemerkte Reihenfolge über Pins fest, ein neu fixierter Eintrag verschiebt die Schritte dahinter)."""
    errs = []
    items, cfg, res = sc['items'], sc['config'], sc['resources']
    steps = r['steps']
    ids = [s['id'] for s in steps]
    planned = {x.id for x in items} - {u['id'] for u in r['unplannable']} - {m['id'] for m in r['manual']}
    if set(ids) != planned or len(ids) != len(set(ids)):
        errs.append(f'Reihenfolge ist keine Permutation der planbaren Plates: {ids} vs {sorted(planned)}')
    if r['order'] != ids:
        errs.append('order und steps passen nicht zusammen')
    windows = [(a, b) for a, b, _ in absence_intervals(cfg.now, cfg.absences, 60)]
    zones = [(a, b) for a, b, _ in nochange_zones(cfg.now, cfg.absences, 60)]
    by_id = {x.id: x for x in items}
    pins = {x.pin for x in items if x.pin is not None}
    distinct_pins = len(pins) == sum(1 for x in items if x.pin is not None)
    prev_end = cfg.now
    n_normal = n_lowest = 0
    ams = list(sc['initial_slots'])
    grams_by_res = {}
    for s in steps:
        item = by_id[s['id']]
        after = s['ams_after']
        if len(after) != SLOTS:
            errs.append(f"{s['id']}: AMS hat {len(after)} Slots")
        for key in s['need']:
            if key not in after:
                errs.append(f"{s['id']}: {key} gebraucht, aber nicht im AMS {after}")
        real = [k for k in after if k is not None]
        if len(real) != len(set(real)):
            errs.append(f"{s['id']}: Spule doppelt im AMS {after}")
        # Aktionen gegen die Belegung davor/danach
        for a in sorted(s['actions'], key=lambda a: a['type'] != 'out'):
            if a['type'] == 'out':
                if ams[a['slot']] != a['res']:
                    errs.append(f"{s['id']}: '{a['res']} raus' aus Slot {a['slot'] + 1}, dort lag {ams[a['slot']]}")
                ams[a['slot']] = None
            else:
                if res.get(a['res'], {}).get('external') or (a['res'] in r['resources'] and r['resources'][a['res']].get('external')):
                    errs.append(f"{s['id']}: externe Spule {a['res']} ins AMS gelegt")
                if ams[a['slot']] is not None:
                    errs.append(f"{s['id']}: '{a['res']} rein' in Slot {a['slot'] + 1}, aber {ams[a['slot']]} liegt noch drin")
                ams[a['slot']] = a['res']
        if ams != after:
            errs.append(f"{s['id']}: AMS nach den Aktionen {ams} ≠ angezeigt {after}")
        ams = list(after)
        # Zeiten
        if s['start'] < prev_end - timedelta(seconds=1):
            errs.append(f"{s['id']}: Start {s['start']} vor Ende des Vorgängers {prev_end}")
        # Wechsel "jetzt schon" (während des laufenden Drucks) kosten keine Wechselzeit vor dem Start
        n_in = sum(1 for a in s['actions'] if a['type'] == 'in' and not a.get('now'))
        ch_start = s['start'] - timedelta(seconds=cfg.change_s * n_in)
        for a in s['actions']:
            if a.get('now'):
                was = sc['initial_slots'][a['slot']]
                if was in cfg.running_needs or (isinstance(was, str) and was.startswith('unknown:')):
                    errs.append(f"{s['id']}: 'jetzt schon' in Slot {a['slot'] + 1}, den der laufende Druck nutzt ({was})")
                if s['pos'] != 0 or not cfg.running_s:
                    errs.append(f"{s['id']}: 'jetzt schon' ohne laufenden Druck oder nicht in Schritt 1")
        for a, b in windows:
            if a < s['start'] < b:
                errs.append(f"{s['id']}: Start {s['start']} liegt in Abwesenheit {a}–{b}")
            if n_in and ch_start < b and s['start'] > a:
                errs.append(f"{s['id']}: Wechsel {ch_start}–{s['start']} überlappt Abwesenheit {a}–{b}")
        if s['end'] != s['start'] + timedelta(seconds=item.duration_s):
            errs.append(f"{s['id']}: Ende passt nicht zur Dauer")
        # Wechsel in einer "keine Wechsel"-Zone (nicht vorgezogen) → Hinweis am Schritt
        t_change = s['start'] - timedelta(seconds=max(1, cfg.change_s * n_in))
        in_zone = any(a <= t_change < b for a, b in zones)
        fresh = [a for a in s['actions'] if a['type'] == 'in' and a.get('moved_from') is None]
        if in_zone and fresh and not any('direkt vor' in w for w in s['warnings']):
            errs.append(f"{s['id']}: Wechsel in einer Zone ohne Hinweis")
        prev_end = s['end']
        # Pins
        if strict_pins and item.pin is not None and distinct_pins and item.pin < len(steps) and s['pos'] != item.pin:
            errs.append(f"{s['id']}: fixiert an {item.pin}, steht aber an {s['pos']}")
        if strict_pins and s['pinned'] != (item.pin is not None):
            errs.append(f"{s['id']}: pinned-Kennzeichen falsch")
        # Harte Prioritäten (nur ohne Pins eindeutig)
        if not pins:
            if item.priority == 'dringend' and n_normal:
                errs.append(f"{s['id']}: dringend hinter einem normalen Plate")
            if item.priority != 'dringend':
                n_normal += 1
            if item.priority == 'niedrigst':
                n_lowest += 1
            elif n_lowest:
                errs.append(f"{s['id']}: steht hinter einem Plate mit 'niedrigst'")
        # Filamente des Schritts decken Bedarf + externe ab, Gramm summieren
        shown = {f['resource'] for f in s['filaments']}
        if set(s['need']) - shown or set(s['external']) - shown:
            errs.append(f"{s['id']}: Filamentliste unvollständig {shown} vs {s['need']} + {s['external']}")
        for f in s['filaments']:
            grams_by_res[f['resource']] = grams_by_res.get(f['resource'], 0.0) + f['grams']
    rows = {g['resource']: g['needed'] for g in r['totals']['grams']}
    for key, g in grams_by_res.items():
        if abs(rows.get(key, 0.0) - g) > 0.5:
            errs.append(f'Gramm-Summe {key}: Schritte {g:.1f} g, Tabelle {rows.get(key)} g')
    # Reicht eine Spule laut Rest für die geplanten Plates nicht, muss es eine Warnung dazu geben
    total = {}
    for s in steps:
        for key, g in by_id[s['id']].grams.items():
            total[key] = total.get(key, 0.0) + g
    warned = {w['resource'] for w in r['warnings']}
    for key, g in total.items():
        rem = res.get(key, {}).get('remaining')
        if rem is not None and g > rem + 1e-6 and key not in warned:
            errs.append(f'{key}: {g:.0f} g nötig, {rem} g da – keine Warnung')
    for w in r['warnings']:
        if not w.get('text'):
            errs.append('Warnung ohne Text')
        if w.get('replacement') and w['replacement'] not in r['resources']:
            errs.append(f"Warnung nennt unbekannte Ersatzspule {w['replacement']}")
    if steps and r['totals']['duration_s'] != int((steps[-1]['end'] - cfg.now).total_seconds()):
        errs.append('totals.duration_s passt nicht zum letzten Schritt')
    if r['totals']['insertions'] != sum(1 for s in steps for a in s['actions'] if a['type'] == 'in'):
        errs.append('totals.insertions ≠ angezeigte Einlagen')
    return errs


@pytest.mark.parametrize('chunk', range(10))
def test_random_scenarios_respect_the_rules(chunk):
    seeds = range(chunk, SEEDS, 10)
    for seed in seeds:
        sc = scenario(seed)
        r = plan(**_copy(sc))
        errs = check(r, sc)
        assert not errs, f'Seed {seed}: ' + ' | '.join(errs)
        if seed % 5 == 0:
            # Deterministisch: gleiches Ergebnis beim zweiten Mal
            again = plan(**_copy(sc))
            assert again['order'] == r['order'] and again['cost'] == r['cost'], f'Seed {seed}: nicht deterministisch'
            # Stabil: das Ergebnis als Basis liefert sich selbst – sofern die Suche auskonvergiert war (bei
            # erschöpftem Budget darf ein späterer Aufruf noch eine klar bessere Reihenfolge finden)
            if not r['search_exhausted']:
                sc2 = dict(_copy(sc), base_order=list(r['order']))
                assert plan(**sc2)['order'] == r['order'], f'Seed {seed}: Ergebnis als Basis kippt'
