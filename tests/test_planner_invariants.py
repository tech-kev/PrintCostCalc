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
  * Düse: je Plate keine Angabe / 0.4 Standard / 0.4 HF / 0.6 Standard / 0.4 ohne Flussart (Kopien wie die
    Vorlage), eingebaute Düse bekannt oder unbekannt, Zeit je Düsenwechsel 0/10/30 min, Gewicht 0/1/3/10 –
    ein Teil der Szenarien bleibt ganz ohne Düsen. Diese Würfe kommen aus einem eigenen Zufallsgenerator
    (`_nozzle_dimension`), damit die übrigen Eingaben eines Seeds bleiben, wie sie waren.

Regeln
  * Jede planbare Plate kommt genau einmal vor; fixierte stehen an ihrer Position
  * Alles Benötigte liegt im AMS, nichts doppelt, 4 Slots, externe Spulen werden nie ins AMS gelegt
  * Die Aktionen passen zum AMS davor und danach (raus nimmt, was drin lag; danach stimmt die Belegung)
  * Zeiten: monoton, kein Start und kein Wechsel innerhalb einer Abwesenheit, Ende = Start + Dauer
  * dringend hart vorne, niedrigst hart hinten (ohne Pins)
  * Reicht eine Spule laut Rest nicht, gibt es eine Warnung dazu; ein Wechsel in einer "keine Wechsel"-Zone
    trägt den Hinweis am Schritt
  * Gramm je Schritt und je Spule stimmen überein, jede Warnung hat Text und bekannte Ersatzspule
  * Düse: „Düse wechseln: A → B“ steht genau an den Schritten, deren Plate nicht zur gerade eingebauten Düse
    passt (ohne Angabe passt alles, ohne Flussart zählt nur der Durchmesser); die Düsenzeit gehört zum
    Wechselfenster vor dem Start (keine Abwesenheit darin, nicht vor dem Ende des Vorgängers); ein Düsenwechsel
    in einer "keine Wechsel"-Zone trägt den Hinweis; die Summe stimmt mit den Schritten überein
  * Neutral: Ohne Düsenangaben ist der Plan exakt wie ohne das Feature; mit Gewicht 0 und Zeit 0 bleibt die
    Reihenfolge, wie sie ohne Düsen wäre
  * Bündelung: Kostet sonst nichts etwas, gibt es nicht mehr Düsenwechsel als nötig
  * Deterministisch: gleicher Aufruf, gleiches Ergebnis; stabil: das Ergebnis als Basis liefert sich selbst

Mehr Szenarien: PLANNER_FUZZ_SEEDS=5000 tests/run_unit.sh 3.13 -k invariants
"""
import hashlib
import itertools
import os
import random
from dataclasses import replace
from datetime import datetime, time as dtime, timedelta

import pytest

from utils.nozzle import as_key, compatible, nozzle_label
from utils.planner import SLOTS, Config, Item, Problem, absence_intervals, brute_force, nochange_zones, plan

COLS = ['Rot', 'Gelb', 'Grün', 'Orange', 'Schwarz', 'Lila', 'Weiß', 'Blau', 'Grau']
SEEDS = int(os.environ.get('PLANNER_FUZZ_SEEDS') or 250)
# Düsen: Standard, High Flow, anderer Durchmesser, ohne Flussart (passt zu Standard und HF)
STD, HF, BIG, OPEN = ('0.4', 'standard'), ('0.4', 'high_flow'), ('0.6', 'standard'), ('0.4', None)
NOZZLES = [STD, HF, BIG, OPEN]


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


def _nozzle_dimension(seed, items, cfg):
    """Düsen eines Szenarios: je Plate, eingebaute Düse, Wechselzeit und Gewicht.

    Eigener Zufallsgenerator: Kein Wurf hier verschiebt die übrigen Eingaben des Seeds (Plates, AMS,
    Abwesenheiten …) – ein früher gemeldeter Seed stellt weiter denselben Fall nach."""
    rnd = random.Random(f'nozzle-{seed}')
    mode = rnd.choice(['aus', 'aus', 'nur_einstellung', 'zwei', 'zwei', 'gemischt', 'gemischt', 'gemischt'])
    if mode == 'aus':
        return                                      # ganz ohne Düsen, auch die Einstellungen bleiben Standard
    cfg.nozzle = rnd.choice([None, None] + NOZZLES)
    cfg.nozzle_change_s = rnd.choice([0, 600, 1800])
    cfg.nozzle_weight = rnd.choice([0, 1, 3, 10])
    if mode == 'nur_einstellung':
        return                                      # Düse eingebaut und eingestellt, aber keine Plate nennt eine
    pool = rnd.sample(NOZZLES, 2) if mode == 'zwei' else NOZZLES
    share = rnd.choice([0.4, 0.7, 1.0])             # Anteil der Plates mit Düsenangabe
    by_id = {}
    for x in items:
        src = by_id.get(x.id.rsplit('k', 1)[0]) if 'k' in x.id else None
        if src is not None:
            x.nozzle = src.nozzle                   # Kopie: dieselbe Datei, dieselbe Düse
        elif rnd.random() < share:
            x.nozzle = rnd.choice(pool)
        by_id[x.id] = x


def _series_dimension(seed, cfg):
    """Serien mit Gültigkeitszeitraum und ausgefallenen Tagen – eigener Zufallsgenerator wie bei den Düsen."""
    rnd = random.Random(f'series-{seed}')
    day = lambda: datetime(2026, 12, 1).date() + timedelta(days=rnd.randint(-2, 9))  # noqa: E731
    for i, a in enumerate(cfg.absences):
        if a.get('once') or rnd.random() < 0.6:
            continue
        a = cfg.absences[i] = dict(a, skip=[day() for _ in range(rnd.randint(0, 3))])
        if rnd.random() < 0.4:
            a['valid_from'] = day()
        if rnd.random() < 0.4:
            a['valid_until'] = day()


def scenario(seed, nozzles=True, series=True):
    """Alle Eingaben eines Szenarios; `plan(**scenario(seed))` stellt es nach.

    nozzles=False: dasselbe Szenario ohne die Düsen-Dimension (Stand vor dem Düsenwechsel),
    series=False: ohne Gültigkeit und Ausnahmen der Serien (Stand vor dem Wochenkalender)."""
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
    if nozzles:
        _nozzle_dimension(seed, items, cfg)
    if series:
        _series_dimension(seed, cfg)
    return dict(items=items, resources=res, initial_slots=initial, config=cfg, base_order=base,
                replacement_for=replacement_for, buffer_for=(lambda k: 30) if repl_mode == 'fixed' else None,
                slot_hints=hints)


def _copy(sc):
    return dict(sc, items=[Item(**{**x.__dict__}) for x in sc['items']], resources={k: dict(v) for k, v in sc['resources'].items()},
                initial_slots=list(sc['initial_slots']), base_order=list(sc['base_order']))


def nozzle_replay(start, wants):
    """Die Düsenregel nachgespielt: je Schritt (Wechsel (von, nach) oder None, Düse nach dem Schritt).

    start: eingebaute Düse (None = unbekannt → passt), wants: Düse je Plate in Druckreihenfolge.
      * Plate ohne Angabe: kein Wechsel, die Düse bleibt
      * eingebaute Düse unbekannt: kein Wechsel, ab hier gilt die Düse der Plate
      * passt (gleicher Durchmesser; fehlt eine Flussart, zählt nur er): kein Wechsel – war die Flussart der
        eingebauten Düse offen, legt die Plate sie fest
      * sonst: Düsenwechsel"""
    cur = as_key(start)
    out = []
    for want in wants:
        want = as_key(want)
        change = None
        if want is None:
            pass
        elif cur is None:
            cur = want
        elif compatible(cur, want):
            if cur[1] is None and want[1] is not None:
                cur = want
        else:
            change = (cur, want)
            cur = want
        out.append((change, cur))
    return out


def nozzle_text(change):
    """Angezeigter Text eines Düsenwechsels (von, nach)."""
    return f'Düse wechseln: {nozzle_label(change[0], long=True)} → {nozzle_label(change[1], long=True)}'


def is_nozzle_hint(text):
    """Hinweis am Schritt: Düsenwechsel in einer "keine Wechsel"-Zone."""
    return text.startswith('Düsenwechsel direkt vor')


def check_nozzle_step(s, expected, cur):
    """Düsen-Regeln eines Schritts: expected = erwarteter Wechsel (von, nach) oder None, cur = Düse danach."""
    errs = []
    sid = s['id']
    if 'nozzle' not in s or 'nozzle_change' not in s:
        return [f"{sid}: Düse: Schritt ohne 'nozzle'/'nozzle_change'"]
    if as_key(s['nozzle']) != cur:
        errs.append(f"{sid}: Düse nach dem Schritt {s['nozzle']}, erwartet {cur}")
    ch = s['nozzle_change']
    if expected is None:
        if ch:
            errs.append(f"{sid}: Düsenwechsel {ch.get('text')!r}, obwohl die Düse passt")
        if any(is_nozzle_hint(w) for w in s['warnings']):
            errs.append(f"{sid}: Hinweis auf Düsenwechsel in einer Zone ohne Düsenwechsel")
        return errs
    if not ch:
        return errs + [f"{sid}: Düsenwechsel {expected[0]} → {expected[1]} fehlt"]
    if (as_key(ch.get('from')), as_key(ch.get('to'))) != expected:
        errs.append(f"{sid}: Düsenwechsel {ch.get('from')} → {ch.get('to')}, erwartet {expected[0]} → {expected[1]}")
    if (ch.get('from_label'), ch.get('to_label')) != (nozzle_label(expected[0], long=True),
                                                      nozzle_label(expected[1], long=True)):
        errs.append(f"{sid}: Düsen-Beschriftung {ch.get('from_label')!r} → {ch.get('to_label')!r}")
    text = nozzle_text(expected)
    if ch.get('text') != text:
        errs.append(f"{sid}: Düsentext {ch.get('text')!r}, erwartet {text!r}")
    if not s['action_text'].startswith(text):
        errs.append(f"{sid}: action_text beginnt nicht mit dem Düsenwechsel: {s['action_text']!r}")
    if not ch.get('why') or ch['why'] not in s['reasons']:
        errs.append(f"{sid}: Düsenwechsel ohne Begründung (why fehlt oder steht nicht in reasons)")
    return errs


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
    # Düse: Regel über die Druckreihenfolge nachspielen
    nozzle_steps = nozzle_replay(cfg.nozzle, [by_id[s['id']].nozzle for s in steps])
    for s, (nz_change, nz_after) in zip(steps, nozzle_steps):
        item = by_id[s['id']]
        errs += check_nozzle_step(s, nz_change, nz_after)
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
            if a['type'] not in ('in', 'out'):
                # Der Düsenwechsel ist keine AMS-Aktion (eigenes Feld nozzle_change)
                errs.append(f"{s['id']}: unbekannte Aktion {a['type']!r}")
                continue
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
        # Wechsel "jetzt schon" (während des laufenden Drucks) kosten keine Wechselzeit vor dem Start.
        # Wechselfenster direkt vor dem Start: Spuleneinlagen plus Düsenwechsel (nie vorgezogen, nie "jetzt schon")
        n_in = sum(1 for a in s['actions'] if a['type'] == 'in' and not a.get('now'))
        change_total = cfg.change_s * n_in + (cfg.nozzle_change_s if nz_change else 0)
        ch_start = s['start'] - timedelta(seconds=change_total)
        if ch_start < prev_end - timedelta(seconds=1):
            errs.append(f"{s['id']}: Wechsel {ch_start}–{s['start']} beginnt vor dem Ende des Vorgängers {prev_end}")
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
            if (n_in or nz_change) and ch_start < b and s['start'] > a:
                errs.append(f"{s['id']}: Wechsel {ch_start}–{s['start']} überlappt Abwesenheit {a}–{b}")
        if s['end'] != s['start'] + timedelta(seconds=item.duration_s):
            errs.append(f"{s['id']}: Ende passt nicht zur Dauer")
        # Wechsel in einer "keine Wechsel"-Zone (nicht vorgezogen) → Hinweis am Schritt. Es zählt der Beginn
        # des ganzen Wechselfensters: Mit Düsenwechsel fängt auch der Spulenwechsel entsprechend früher an.
        t_change = s['start'] - timedelta(seconds=max(1, change_total))
        in_zone = any(a <= t_change < b for a, b in zones)
        fresh = [a for a in s['actions'] if a['type'] == 'in' and a.get('moved_from') is None]
        if in_zone and fresh and not any('direkt vor' in w and (not is_nozzle_hint(w) or 'Spulenwechsel' in w)
                                         for w in s['warnings']):
            errs.append(f"{s['id']}: Wechsel in einer Zone ohne Hinweis")
        if in_zone and nz_change and not any(is_nozzle_hint(w) for w in s['warnings']):
            errs.append(f"{s['id']}: Düsenwechsel in einer Zone ohne Hinweis")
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
    n_nozzle = sum(1 for change, _ in nozzle_steps if change)
    if r['totals'].get('nozzle_changes') != n_nozzle:
        errs.append(f"totals.nozzle_changes {r['totals'].get('nozzle_changes')} ≠ {n_nozzle} Düsenwechsel im Plan")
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


# ── Düse ─────────────────────────────────────────────────────────────────

def _fingerprint(sc):
    """Alle Eingaben eines Szenarios außer der Düsen-Dimension, als Text."""
    cfg = sc['config']
    repl = [sc['replacement_for'](k, 10) for k in COLS + ['TPU']]
    return repr((
        [(x.id, x.label, x.duration_s, x.resources, sorted(x.grams.items()), x.priority, x.pin, x.external)
         for x in sc['items']],
        sorted((k, sorted(v.items(), key=str)) for k, v in sc['resources'].items()),
        sc['initial_slots'],
        (cfg.now, cfg.mode, cfg.absences, cfg.change_s, cfg.change_value_s, cfg.step_offset, cfg.running_s,
         sorted(cfg.running_needs), cfg.eval_budget, cfg.stability_margin),
        sc['base_order'], sc['slot_hints'], repl, sc['buffer_for']('x') if sc['buffer_for'] else None))


def test_nozzle_dimension_keeps_existing_seeds():
    """Die Düsen-Würfe verschieben keinen bestehenden Seed: Alle übrigen Eingaben sind mit und ohne
    Düsen-Dimension gleich – und gleich dem Stand, bevor es die Dimension gab (festgehaltene Prüfsumme über
    die Seeds 0–119). Schlägt das fehl, zieht ein neuer Wurf aus dem Zufallsgenerator des Szenarios statt
    aus einem eigenen; früher gemeldete Seeds stellen dann andere Fälle nach."""
    digest = hashlib.sha1()
    for seed in range(120):
        plain = scenario(seed, nozzles=False, series=False)
        assert all(x.nozzle is None for x in plain['items'])
        assert (plain['config'].nozzle, plain['config'].nozzle_change_s, plain['config'].nozzle_weight) == (None, 0, 0.0)
        assert _fingerprint(scenario(seed, series=False)) == _fingerprint(plain), f'Seed {seed}: Düsen-Würfe ändern das Szenario'
        digest.update(_fingerprint(plain).encode())
    assert digest.hexdigest() == 'f8b65d41dc2354f760b7b5dea9eaa68a22fba383'


def test_nozzle_dimension_covers_the_cases():
    """Der Generator würfelt alle Fälle: ganz ohne Düsen, nur Einstellungen, zwei Düsen, bunte Mischung,
    eingebaute Düse bekannt/unbekannt, alle Zeiten und Gewichte – und Kopien haben die Düse ihrer Vorlage."""
    seen_nozzles, seen_start, seen_s, seen_w = set(), set(), set(), set()
    plain = settings_only = mixed = needs_change = 0
    for seed in range(400):
        sc = scenario(seed)
        items, cfg = sc['items'], sc['config']
        by_id = {x.id: x for x in items}
        for x in items:
            if 'k' in x.id:
                assert x.nozzle == by_id[x.id.rsplit('k', 1)[0]].nozzle, f'Seed {seed}: Kopie {x.id} mit anderer Düse'
        used = {x.nozzle for x in items} - {None}
        configured = (cfg.nozzle, cfg.nozzle_change_s, cfg.nozzle_weight) != (None, 0, 0.0)
        plain += not used and not configured
        settings_only += not used and configured
        mixed += len(used) >= 3
        needs_change += any(ch for ch, _ in nozzle_replay(cfg.nozzle, [x.nozzle for x in items]))
        seen_nozzles |= used
        seen_start.add(cfg.nozzle)
        seen_s.add(cfg.nozzle_change_s)
        seen_w.add(cfg.nozzle_weight)
    assert seen_nozzles == set(NOZZLES) and seen_start == set(NOZZLES) | {None}
    assert seen_s == {0, 600, 1800} and seen_w == {0, 1, 3, 10}
    assert plain >= 60 and settings_only >= 20 and mixed >= 40 and needs_change >= 120


def test_nozzle_rule_examples():
    """Die Düsenregel an Beispielen (so prüft `check` jeden Plan)."""
    def changes(start, wants):
        return [ch for ch, _ in nozzle_replay(start, wants)]

    # Plate ohne Angabe passt immer und lässt die Düse, wie sie ist
    assert nozzle_replay(HF, [None, HF]) == [(None, HF), (None, HF)]
    # Eingebaute Düse unbekannt: der erste Druck legt sie fest, erst danach wird gewechselt
    assert nozzle_replay(None, [None, STD, HF]) == [(None, None), (None, STD), ((STD, HF), HF)]
    # Abwechselnd kostet jedes Mal, gebündelt einmal
    assert changes(HF, [STD, HF, STD, HF]) == [(HF, STD), (STD, HF), (HF, STD), (STD, HF)]
    assert changes(HF, [HF, HF, STD, STD]) == [None, None, (HF, STD), None]
    # Ohne Flussart zählt nur der Durchmesser: passt zu Standard und HF …
    assert changes(HF, [OPEN, HF]) == [None, None]
    assert changes(STD, [OPEN, HF]) == [None, (STD, HF)]          # … die eingebaute Standard-Düse bleibt Standard
    assert changes(OPEN, [BIG]) == [(OPEN, BIG)]
    # Eingebaute Düse ohne Flussart: der erste Druck mit Flussart legt sie fest
    assert nozzle_replay(OPEN, [HF, STD]) == [(None, HF), ((HF, STD), STD)]
    # Aus JSON (Listen) zurückgelesene Schlüssel zählen gleich
    assert nozzle_replay(['0.4', 'high_flow'], [['0.40', 'high_flow']]) == [(None, HF)]
    assert nozzle_text((HF, STD)) == 'Düse wechseln: 0.4 HF → 0.4 Standard'
    assert nozzle_text((OPEN, BIG)) == 'Düse wechseln: 0.4 → 0.6 Standard'


def _step_view(s):
    """Ein Schritt ohne die Düsenfelder (und ohne das Item-Objekt) – zum Vergleich zweier Pläne."""
    return {k: v for k, v in s.items() if k not in ('item', 'nozzle', 'nozzle_change')}


def _plan_view(r):
    totals = {k: v for k, v in r['totals'].items() if k != 'nozzle_changes'}
    return {'order': r['order'], 'cost': r['cost'], 'steps': [_step_view(s) for s in r['steps']], 'totals': totals,
            'warnings': r['warnings'], 'unplannable': [u['id'] for u in r['unplannable']],
            'manual': [m['id'] for m in r['manual']], 'now_actions': r['now_actions'],
            'search_exhausted': r['search_exhausted']}


@pytest.mark.parametrize('chunk', range(4))
def test_without_nozzle_info_nothing_changes(chunk):
    """Neutral: Nennt keine Plate eine Düse, ist der Plan exakt wie ohne das Feature – egal, welche Düse
    eingebaut ist und was ein Düsenwechsel kosten würde. Bestehende Pläne ändern sich damit nicht."""
    for seed in range(chunk, max(40, SEEDS // 4), 4):
        sc = scenario(seed, nozzles=False)
        rnd = random.Random(f'neutral-{seed}')
        before = plan(**_copy(sc))
        with_cfg = dict(_copy(sc), config=replace(sc['config'], nozzle=rnd.choice(NOZZLES),
                                                  nozzle_change_s=rnd.choice([600, 1800]),
                                                  nozzle_weight=rnd.choice([1, 3, 10])))
        after = plan(**with_cfg)
        assert _plan_view(after) == _plan_view(before), f'Seed {seed}: Plan ohne Düsenangaben ändert sich'
        assert all(not s['nozzle_change'] for s in after['steps']) and after['totals']['nozzle_changes'] == 0


def test_weight_and_time_zero_keep_the_order():
    """Gewicht 0 und Zeit 0: Der Düsenwechsel wird angezeigt, kostet aber nichts – Reihenfolge, Zeiten und
    AMS-Wechsel sind dieselben wie ohne Düsen. Verglichen werden auskonvergierte Pläne: Bei erschöpftem
    Suchbudget hängt das Ergebnis davon ab, wie viele Reihenfolgen als gleich gelten (Plates mit gleichen
    Spulen, aber anderer Düse sind keine Kopien mehr)."""
    compared = shown = 0
    for seed in range(max(120, SEEDS // 2)):
        sc = scenario(seed)
        if not any(x.nozzle for x in sc['items']):
            continue
        free = dict(_copy(sc), config=replace(sc['config'], nozzle_change_s=0, nozzle_weight=0))
        bare = _copy(free)
        for x in bare['items']:
            x.nozzle = None
        with_nozzle, without = plan(**free), plan(**bare)
        if with_nozzle['search_exhausted'] or without['search_exhausted']:
            continue
        compared += 1
        shown += with_nozzle['totals']['nozzle_changes'] > 0
        assert with_nozzle['order'] == without['order'], f'Seed {seed}: Reihenfolge ändert sich trotz Gewicht 0'
        assert with_nozzle['cost'] == pytest.approx(without['cost']), f'Seed {seed}: Kosten trotz Gewicht 0'
        for a, b in zip(with_nozzle['steps'], without['steps']):
            assert (a['start'], a['end'], a['actions'], a['ams_after']) == (b['start'], b['end'], b['actions'], b['ams_after']), \
                f'Seed {seed}: Schritt {a["id"]} ändert sich trotz Gewicht 0 und Zeit 0'
    assert compared >= 20 and shown >= 5


def _bundle_case(seed):
    """Nur die Düse kostet: alle Plates dieselbe Spule (liegt schon im AMS), keine Abwesenheiten, keine Pins,
    gleiche Priorität, Modus "wechsel". Dann ist die beste Reihenfolge die mit den wenigsten Düsenwechseln."""
    rnd = random.Random(f'bundle-{seed}')
    n = rnd.choice([2, 3, 4, 5, 6, 6, 7, 9, 12, 14])
    pool = rnd.sample(NOZZLES, rnd.choice([1, 2, 2, 3, 4]))
    items = [Item(id=f'P{i}', label=f'P{i}', duration_s=rnd.choice([600, 1800, 3600, 7200, 14400]),
                  resources=['Rot'], grams={'Rot': 5},
                  nozzle=None if rnd.random() < 0.15 else rnd.choice(pool)) for i in range(n)]
    cfg = Config(now=datetime(2026, 12, 1, 10, 0), mode='wechsel', absences=[], change_s=300,
                 nozzle=rnd.choice([None] + NOZZLES), nozzle_change_s=rnd.choice([0, 600, 1800]),
                 nozzle_weight=rnd.choice([1, 3, 10]))
    res = {'Rot': {'label': 'Ort 1 (Rot)', 'name': 'Rot', 'short': '1', 'location': '1', 'remaining': None}}
    base = [x.id for x in items]
    rnd.shuffle(base)
    return dict(items=items, resources=res, initial_slots=['Rot', None, None, None], config=cfg, base_order=base)


def _fewest_changes(start, wants):
    """Wenigste Düsenwechsel über alle Reihenfolgen (nur für kleine Fälle)."""
    return min(sum(1 for ch, _ in nozzle_replay(start, perm) if ch) for perm in set(itertools.permutations(wants)))


def test_nozzle_changes_are_bundled():
    """Bündelung: Kostet sonst nichts etwas, plant der Planer Drucke mit gleicher Düse hintereinander – höchstens
    ein Wechsel je verschiedener Düse, einer weniger, wenn die eingebaute Düse unbekannt ist oder zu einer
    davon passt. Kleine Fälle zusätzlich gegen alle Reihenfolgen: genau das Minimum, Kosten wie `brute_force`."""
    for seed in range(max(60, SEEDS // 4)):
        sc = _bundle_case(seed)
        items, cfg = sc['items'], sc['config']
        r = plan(**_copy(sc))
        errs = check(r, sc)
        assert not errs, f'Bündel-Seed {seed}: ' + ' | '.join(errs)
        got = r['totals']['nozzle_changes']
        distinct = {x.nozzle for x in items} - {None}
        fits = cfg.nozzle is None or any(compatible(cfg.nozzle, k) for k in distinct)
        bound = max(0, len(distinct) - (1 if fits else 0))
        assert got <= bound, f'Bündel-Seed {seed}: {got} Düsenwechsel bei {len(distinct)} Düsen (höchstens {bound})'
        if len(items) <= 7:
            best = _fewest_changes(cfg.nozzle, [x.nozzle for x in items])
            assert got == best, f'Bündel-Seed {seed}: {got} Düsenwechsel, möglich wären {best}'
            fresh = _copy(sc)
            _, bf_cost = brute_force(Problem(fresh['items'], fresh['initial_slots'], cfg, fresh['resources']))
            assert r['cost'] == pytest.approx(bf_cost, abs=1e-6), f'Bündel-Seed {seed}: Kosten über dem Optimum'
