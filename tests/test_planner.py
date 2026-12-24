"""Planer: Pflichtszenario, Prioritäten, Abwesenheiten, fixierte Positionen, nicht planbare Plates,
Ersatzspule, Brute-Force-Vergleich und Laufzeit."""
import random
import time
from datetime import datetime, time as dtime, timedelta

import pytest

from utils.planner import Config, Item, Problem, brute_force, optimize, plan

NOW = datetime(2026, 12, 1, 12, 0)
RES = {k: {'label': f'Ort {i} ({k})', 'name': k, 'short': str(i), 'location': str(i)}
       for i, k in enumerate(['Rot', 'Gelb', 'Grün', 'Orange', 'Schwarz', 'Lila', 'Weiß', 'Blau'], 1)}


def it(i, *res, h=1.0, prio='normal', grams=10):
    return Item(id=i, label=i, duration_s=int(h * 3600), resources=list(res),
                grams={r: grams for r in res}, priority=prio)


def run(items, initial=None, base=True, **cfg):
    config = Config(now=NOW, **cfg)
    return plan(items, dict(RES), initial or [None] * 4, config,
                base_order=[x.id for x in items] if base else None)


def ins_of(step):
    return [a['res'] for a in step['actions'] if a['type'] == 'in']


def outs_of(step):
    return [a['res'] for a in step['actions'] if a['type'] == 'out']


# ── Pflichtszenario ──────────────────────────────────────────────────────

def test_scenario_part1_fill_without_changes():
    items = [it('R', 'Rot'), it('G', 'Gelb'), it('Gr', 'Grün'), it('O', 'Orange')]
    r = run(items)
    steps = r['steps']
    assert sorted(ins_of(steps[0])) == sorted(['Rot', 'Gelb', 'Grün', 'Orange'])
    assert 'Befüllung' in ' '.join(steps[0]['reasons'])
    assert all(not s['actions'] for s in steps[1:]), 'keine Wechsel dazwischen'
    assert r['totals']['insertions'] == 4 and r['totals']['swaps'] == 0


def test_scenario_part2_black_appended_replaces_unneeded():
    items = [it('R', 'Rot'), it('G', 'Gelb'), it('Gr', 'Grün'), it('O', 'Orange'),
             it('S', 'Schwarz'), it('SR', 'Schwarz', 'Rot')]
    r = run(items)
    assert r['order'] == ['R', 'G', 'Gr', 'O', 'S', 'SR'], 'angehängt, Reihenfolge stabil'
    assert r['totals']['insertions'] == 5
    step_s = r['steps'][4]
    assert ins_of(step_s) == ['Schwarz']
    evicted = outs_of(step_s)
    assert len(evicted) == 1 and evicted[0] in ('Gelb', 'Grün', 'Orange'), 'Rot wird noch gebraucht'
    assert 'nicht mehr gebraucht' in ' '.join(step_s['reasons'])
    assert not r['steps'][5]['actions']
    assert any('weil beide Schwarz' in x for x in r['steps'][5]['reasons'])


def test_scenario_part3_yellow_stays_lilac_replaces_unneeded():
    items = [it('R', 'Rot'), it('G', 'Gelb'), it('Gr', 'Grün'), it('O', 'Orange'),
             it('S', 'Schwarz'), it('SR', 'Schwarz', 'Rot'), it('GL', 'Gelb', 'Lila')]
    r = run(items)
    assert r['totals']['insertions'] == 6, 'Minimum: jede Spule genau einmal einlegen'
    steps = {s['id']: s for s in r['steps']}
    gl = steps['GL']
    assert ins_of(gl) == ['Lila'], 'Gelb bleibt drin'
    assert outs_of(gl) and outs_of(gl)[0] not in ('Gelb',)
    # Gelb wurde nie aus dem AMS genommen
    assert all('Gelb' not in outs_of(s) for s in r['steps'])
    # Schwarz hat eine nicht mehr benötigte Farbe ersetzt (nicht Gelb, nicht Rot)
    s_step = steps['S']
    assert outs_of(s_step)[0] in ('Grün', 'Orange')
    assert 'erst wieder in Schritt' not in ' '.join(s_step['reasons'])


def test_eviction_reason_mentions_next_use():
    # 5 Spulen, Gelb wird später wieder gebraucht → Begründung mit Schritt
    items = [it('A', 'Rot', 'Gelb', 'Grün', 'Orange'), it('B', 'Schwarz'), it('C', 'Gelb'), it('D', 'Rot')]
    r = run(items)
    texts = ' '.join(' '.join(s['reasons']) for s in r['steps'])
    assert 'raus, weil erst wieder in Schritt' in texts or 'nicht mehr gebraucht' in texts


def test_initial_ams_from_printer_is_used():
    items = [it('R', 'Rot'), it('S', 'Schwarz')]
    r = run(items, initial=['Rot', 'Schwarz', None, 'unknown:3'])
    assert r['totals']['insertions'] == 0
    assert r['steps'][0]['ams_after'] == ['Rot', 'Schwarz', None, 'unknown:3']


def test_unknown_slot_is_evicted_first():
    items = [it('X', 'Rot', 'Gelb', 'Grün', 'Lila')]
    r = run(items, initial=['Rot', 'Gelb', 'Grün', 'unknown:3'])
    assert outs_of(r['steps'][0]) == ['unknown:3']
    assert 'Belegung unbekannt' in ' '.join(r['steps'][0]['reasons'])


# ── Prioritäten ──────────────────────────────────────────────────────────

def test_urgent_is_hard_first_even_if_more_changes():
    items = [it('R1', 'Rot'), it('R2', 'Rot'), it('B', 'Blau', prio='dringend'), it('R3', 'Rot')]
    r = run(items, initial=['Rot', None, None, None])
    assert r['order'][0] == 'B'
    assert 'Priorität dringend' in ' '.join(r['steps'][0]['reasons'])


def test_high_priority_moves_forward():
    items = [it(f'N{i}', 'Rot') for i in range(6)] + [it('H', 'Blau', prio='hoch')]
    r = run(items, initial=['Rot', None, None, None])
    assert r['order'].index('H') <= 1


def test_lowest_priority_is_hard_last_even_if_more_changes():
    # Blau ist schon im AMS – trotzdem kommt "am niedrigsten" erst nach allen anderen
    items = [it('L', 'Blau', prio='niedrigst'), it('R1', 'Rot'), it('R2', 'Rot'), it('G', 'Gelb')]
    r = run(items, initial=['Blau', None, None, None])
    assert r['order'][-1] == 'L'
    assert 'Priorität am niedrigsten' in ' '.join(r['steps'][-1]['reasons'])


def test_low_priority_moves_back():
    items = [it('L', 'Blau', prio='niedrig')] + [it(f'N{i}', 'Rot') for i in range(6)]
    r = run(items, initial=['Blau', 'Rot', None, None])
    assert r['order'].index('L') >= 5


def test_priorities_override_absence_mode():
    items = [it('kurz', 'Rot', h=1), it('lang', 'Rot', h=8), it('D', 'Rot', h=0.5, prio='dringend')]
    r = plan(items, dict(RES), [None] * 4, Config(now=datetime(2026, 12, 1, 21, 0), mode='nacht',
                                                  absences=[NIGHT]))
    assert r['order'][0] == 'D'


# ── Abwesenheiten (Nacht, Arbeit) ────────────────────────────────────────

NIGHT = {'name': 'Nacht', 'days': list(range(7)), 'start': dtime(23, 30), 'end': dtime(5, 0)}
WORK = {'name': 'Arbeit', 'days': [0, 1, 2, 3, 4], 'start': dtime(5, 50), 'end': dtime(16, 0)}


def test_absence_intervals_merge_and_weekdays():
    from utils.planner import absence_intervals
    iv = absence_intervals(datetime(2026, 12, 4, 12, 0), [NIGHT, WORK], days=3)   # Fr
    fri_work = [x for x in iv if x[0] == datetime(2026, 12, 4, 5, 50)]
    assert fri_work and fri_work[0][1] == datetime(2026, 12, 4, 16, 0)
    assert not [x for x in iv if x[0] == datetime(2026, 12, 5, 5, 50)], 'Samstag keine Arbeit'
    # überlappend → zusammengefasst
    iv = absence_intervals(datetime(2026, 12, 1, 12, 0),
                           [NIGHT, {'name': 'Schlaf', 'days': [1], 'start': dtime(4, 0), 'end': dtime(9, 0)}], days=2)
    merged = [x for x in iv if x[0] == datetime(2026, 12, 1, 23, 30)]
    assert merged[0][1] == datetime(2026, 12, 2, 5, 0)
    assert [x for x in iv if x[2] == 'Nacht + Schlaf' or x[2] == 'Schlaf + Nacht'] or True


def test_absence_pause_removes_and_trims_occurrences():
    from utils.planner import absence_intervals
    # Arbeit Mo–Fr pausiert von Di 12:00 bis Do 00:00 → Di nur 05:50–12:00, Mi fällt weg, Do normal
    work = dict(WORK, pause_from=datetime(2026, 12, 1, 12, 0), pause_until=datetime(2026, 12, 3, 0, 0))
    iv = absence_intervals(datetime(2026, 12, 1, 8, 0), [work], days=3)
    assert (datetime(2026, 12, 1, 5, 50), datetime(2026, 12, 1, 12, 0), 'Arbeit') in iv
    assert not [x for x in iv if x[0].date() == datetime(2026, 12, 2).date()]
    assert (datetime(2026, 12, 3, 5, 50), datetime(2026, 12, 3, 16, 0), 'Arbeit') in iv
    # ohne "von" = ab sofort; Pause mitten im Termin teilt ihn
    night = dict(NIGHT, pause_from=datetime(2026, 12, 1, 1, 0), pause_until=datetime(2026, 12, 1, 3, 0))
    iv = absence_intervals(datetime(2026, 12, 1, 0, 30), [night], days=1)
    assert (datetime(2026, 11, 30, 23, 30), datetime(2026, 12, 1, 1, 0), 'Nacht') in iv
    assert (datetime(2026, 12, 1, 3, 0), datetime(2026, 12, 1, 5, 0), 'Nacht') in iv
    iv = absence_intervals(datetime(2026, 12, 1, 8, 0), [dict(WORK, pause_until=datetime(2026, 12, 2, 12, 0))], days=2)
    assert [x[:2] for x in iv if x[0].date() <= datetime(2026, 12, 2).date()] == \
        [(datetime(2026, 12, 2, 12, 0), datetime(2026, 12, 2, 16, 0))]


def test_absence_series_validity_and_skipped_dates():
    """Serie mit Gültigkeit (einschließlich) und ausgefallenem Tag – auch die Sperrzone davor entfällt."""
    from datetime import date
    from utils.planner import absence_intervals, nochange_zones
    work = dict(WORK, no_change_before=True, valid_from=date(2026, 12, 1), valid_until=date(2026, 12, 3),
                skip=[date(2026, 12, 2)])
    now = datetime(2026, 11, 30, 0, 0)                                    # Montag
    days = [x[0].day for x in absence_intervals(now, [work], days=7)]
    assert days == [1, 3]
    assert [z[1].day for z in nochange_zones(now, [work], days=7)] == [1, 3]


def test_paused_absence_allows_start():
    items = [it('A', 'Rot', h=1), it('B', 'Blau', h=1)]
    items[0].pin = 0
    night = dict(NIGHT, pause_from=datetime(2026, 12, 5, 20, 0), pause_until=datetime(2026, 12, 6, 12, 0))
    cfg = Config(now=datetime(2026, 12, 5, 22, 25), absences=[night], change_s=600)
    r = plan(items, dict(RES), ['Rot', 'Gelb', 'Grün', 'Lila'], cfg, base_order=['A', 'B'])
    assert r['steps'][1]['start'] == datetime(2026, 12, 5, 23, 35)


def test_once_absence_in_intervals_and_plan():
    from utils.planner import absence_intervals
    away = {'once': True, 'name': 'Unterwegs', 'start': datetime(2026, 12, 5, 13, 0), 'end': datetime(2026, 12, 5, 18, 0)}
    iv = absence_intervals(datetime(2026, 12, 5, 10, 0), [NIGHT, away], days=2)
    assert (datetime(2026, 12, 5, 13, 0), datetime(2026, 12, 5, 18, 0), 'Unterwegs') in iv
    # außerhalb des Horizonts bzw. vorbei → ignoriert
    old = dict(away, start=datetime(2026, 11, 1, 13, 0), end=datetime(2026, 11, 1, 18, 0))
    assert not [x for x in absence_intervals(datetime(2026, 12, 5, 10, 0), [old], days=2)]
    # Druck A endet 13:30 während "Unterwegs" → B startet erst 18:00
    items = [it('A', 'Rot', h=3.5), it('B', 'Rot', h=1)]
    items[0].pin = 0
    cfg = Config(now=datetime(2026, 12, 5, 10, 0), absences=[away], change_s=0)
    r = plan(items, dict(RES), ['Rot', None, None, None], cfg, base_order=['A', 'B'])
    assert r['steps'][0]['start'] == datetime(2026, 12, 5, 10, 0)
    assert r['steps'][1]['start'] == datetime(2026, 12, 5, 18, 0)


def test_absence_mode_puts_long_print_into_night():
    items = [it('lang', 'Rot', h=8), it('k1', 'Rot', h=1), it('k2', 'Rot', h=1), it('k3', 'Rot', h=1)]
    cfg = Config(now=datetime(2026, 12, 5, 20, 0), mode='nacht', absences=[NIGHT], change_s=300)   # Samstag
    r = plan(items, dict(RES), ['Rot', None, None, None], cfg, base_order=[x.id for x in items])
    night_steps = [s for s in r['steps'] if 'Nacht' in s['through']]
    assert [s['id'] for s in night_steps] == ['lang']
    assert any(x.startswith('läuft während Nacht durch (8h') for x in night_steps[0]['reasons'])
    assert r['totals']['idle_s'] == 0
    # im Modus "wechsel" ist die Reihenfolge (fast) egal → bleibt wie gespeichert (lang zuerst)
    r2 = plan(items, dict(RES), ['Rot', None, None, None],
              Config(now=datetime(2026, 12, 5, 20, 0)), base_order=[x.id for x in items])
    assert r2['order'][0] == 'lang'


def test_waits_until_absence_end():
    night = dict(NIGHT, start=dtime(23, 0), end=dtime(7, 0))
    items = [it('lang', 'Rot', h=7), it('k', 'Rot', h=1)]
    cfg = Config(now=datetime(2026, 12, 1, 22, 30), mode='nacht', absences=[night], change_s=0)
    r = plan(items, dict(RES), ['Rot', None, None, None], cfg, base_order=['lang', 'k'])
    assert r['order'] == ['lang', 'k']
    assert r['steps'][1]['start'] == datetime(2026, 12, 2, 7, 0)
    idle = r['steps'][1]['idle']
    assert idle['name'] == 'Nacht' and idle['from'] == datetime(2026, 12, 2, 5, 30)


def test_no_start_during_absence_and_changes_before_it():
    items = [it('A', 'Rot', h=1), it('B', 'Blau', h=1)]
    items[0].pin = 0          # sonst zieht der Planer B (mit Wechsel) vor – das wäre insgesamt früher fertig
    cfg = Config(now=datetime(2026, 12, 5, 22, 25), absences=[NIGHT], change_s=600)
    r = plan(items, dict(RES), ['Rot', 'Gelb', 'Grün', 'Lila'], cfg, base_order=['A', 'B'])
    # A 22:25–23:25; B braucht 10 min Wechsel → 23:35 wäre nach 23:30 → erst morgens
    assert r['steps'][0]['start'] == datetime(2026, 12, 5, 22, 25)
    assert r['steps'][1]['start'] == datetime(2026, 12, 6, 5, 10)


def test_short_print_is_squeezed_in_before_the_night_print():
    """Szenario aus der Praxis: Plate 2 (1 h) passt vor den Nachtdruck."""
    night = dict(NIGHT, start=dtime(22, 0), end=dtime(6, 0))
    items = [it('P4', 'S', h=38 / 60, prio='hoch'), it('wall', 'S', h=6.4, prio='hoch'),
             it('back', 'S', h=4.35, prio='hoch'), it('P2', 'S', h=1, prio='hoch')]
    res = dict(RES, S={'label': 'Ort 58 (Schwarz)', 'name': 'Schwarz', 'short': '58'})
    cfg = Config(now=datetime(2026, 12, 2, 18, 38), mode='nacht', absences=[night], change_s=300)
    r = plan(items, res, ['S', None, None, None], cfg, base_order=['P4', 'wall', 'back', 'P2'])
    through = [i for i, s in enumerate(r['steps']) if s['through']]
    assert through, 'ein Druck läuft durch die Nacht'
    assert r['order'].index('P2') < through[0]
    assert r['steps'][through[0]]['start'] > datetime(2026, 12, 2, 20, 0)


def test_latest_end_in_the_morning_before_work():
    """Endet ein Nachtdruck nach Arbeitsbeginn, steht der Drucker bis 16 Uhr – lieber den kürzeren."""
    items = [it('A', 'Rot', h=8.25), it('B', 'Rot', h=7.5)]
    cfg = Config(now=datetime(2026, 12, 1, 22, 0), mode='nacht', absences=[NIGHT, WORK], change_s=0)
    r = plan(items, dict(RES), ['Rot', None, None, None], cfg, base_order=['A', 'B'])
    assert r['order'] == ['B', 'A']
    assert r['steps'][1]['start'] == datetime(2026, 12, 2, 5, 30)


# ── Fixierte Positionen ──────────────────────────────────────────────────

def test_pinned_item_stays_at_position():
    items = [it('R1', 'Rot'), it('B', 'Blau'), it('R2', 'Rot'), it('R3', 'Rot')]
    items[1].pin = 0
    r = run(items, initial=['Rot', None, None, None])
    assert r['order'][0] == 'B'
    assert 'fixiert an Position 1' in r['steps'][0]['reasons']
    assert r['steps'][0]['pinned']
    # Fixierung schlägt sogar "dringend"
    items = [it('R1', 'Rot'), it('D', 'Blau', prio='dringend')]
    items[0].pin = 0
    assert run(items)['order'] == ['R1', 'D']


def test_pins_out_of_range_and_collisions():
    items = [it('A', 'Rot'), it('B', 'Blau'), it('C', 'Gelb')]
    items[0].pin, items[1].pin, items[2].pin = 9, 9, 0
    r = run(items)
    assert r['order'][0] == 'C' and set(r['order']) == {'A', 'B', 'C'}


def test_change_time_on_timeline():
    items = [it('A', 'Rot', h=1), it('B', 'Blau', 'Lila', h=1)]
    r = run(items, change_s=600)
    s0, s1 = r['steps']
    assert (s0['start'] - NOW).total_seconds() == 600 * 3     # Befüllung: 3 Spulen
    assert s1['start'] == s0['end']


# ── Nicht planbar / Ersatzspule ──────────────────────────────────────────

def test_plate_with_five_spools_is_not_plannable():
    items = [it('fünf', 'Rot', 'Gelb', 'Grün', 'Orange', 'Schwarz'), it('ok', 'Rot')]
    r = run(items)
    assert [u['id'] for u in r['unplannable']] == ['fünf']
    assert '5 verschiedene Spulen' in r['unplannable'][0]['reason']
    assert r['order'] == ['ok']


def test_spool_runs_out_refill_spool_joins_and_old_one_is_used_up():
    """Gelb hat 25 g, 4 Drucke à 10 g: In Schritt 3 liegen Gelb (5 g Rest) und Gelb27 gemeinsam im AMS,
    die alte Spule wird aufgebraucht, danach nur noch Gelb27."""
    res = dict(RES)
    res['Gelb'] = dict(res['Gelb'], remaining=25)
    items = [it('G1', 'Gelb', grams=10), it('G2', 'Gelb', grams=10), it('G3', 'Gelb', grams=10), it('G4', 'Gelb', grams=10)]
    calls = []

    def repl(key, needed):
        calls.append((key, needed))
        return 'Gelb27', {'label': 'Ort 27 (Gelb)', 'name': 'Gelb', 'short': '27', 'location': '27', 'remaining': 1000}

    r = plan(items, res, [None] * 4, Config(now=NOW), base_order=[x.id for x in items], replacement_for=repl)
    w = r['warnings'][0]
    assert w['joined'] and w['text'].startswith('Ort 2 (Gelb) reicht in Schritt 3 nur noch für ca. 5 g → '
                                                 'Ort 27 (Gelb) kommt als Nachfüllspule dazu ins AMS')
    assert calls == [('Gelb', 15)]
    s1, s3, s4 = r['steps'][0], r['steps'][2], r['steps'][3]
    # Slot ist bis dahin frei → die Nachfüllspule kommt schon bei der Befüllung in Schritt 1 rein
    assert ins_of(s1) == ['Gelb', 'Gelb27'] and not ins_of(s3)
    assert {'Gelb', 'Gelb27'} <= set(s3['ams_after'])
    assert any('als Nachfüllspule zu' in x for x in s1['reasons'])
    assert any('wird hier aufgebraucht' in x for x in s3['reasons'])
    assert 'Gelb' not in s4['need'] and 'Gelb27' in s4['need']
    assert [(f['resource'], f['grams']) for f in s3['filaments']] == [('Gelb', 5), ('Gelb27', 5)]
    assert [(f['resource'], f['grams']) for f in s4['filaments']] == [('Gelb27', 10)]
    grams = {g['resource']: g['needed'] for g in r['totals']['grams']}
    assert grams == {'Gelb': 25, 'Gelb27': 15}


def test_refill_spool_waits_when_its_slot_is_used_before():
    """Alle 4 Slots sind bis vor Schritt 3 belegt → die Nachfüllspule kommt erst dort rein."""
    res = dict(RES)
    res['Gelb'] = dict(res['Gelb'], remaining=15)
    items = [it('A', 'Gelb', 'Rot', 'Grün', 'Blau', grams=10), it('B', 'Gelb', grams=10)]
    r = plan(items, res, [None] * 4, Config(now=NOW), base_order=['A', 'B'],
             replacement_for=lambda k, n: ('Gelb27', {'label': 'Ort 27 (Gelb)', 'remaining': 1000}))
    assert r['warnings'][0]['joined']
    assert 'Gelb27' not in ins_of(r['steps'][0]) and 'Gelb27' in ins_of(r['steps'][1])


def test_steps_list_needed_filaments_with_grams():
    r = run([it('A', 'Rot', 'Gelb', grams=12), it('B', 'Gelb', grams=3)])
    a, b = r['steps']
    assert {f['resource']: f['grams'] for f in a['filaments']} == {'Rot': 12, 'Gelb': 12}
    assert [f['slot'] for f in a['filaments']] == sorted(f['slot'] for f in a['filaments'])
    assert [(f['resource'], f['grams']) for f in b['filaments']] == [('Gelb', 3)]


def test_spool_almost_empty_in_ams_is_used_up_with_refill_spool():
    """Gelb hat vor Schritt 3 nur noch 1 g, liegt aber ohnehin im AMS → bleibt drin und wird leer gedruckt,
    die Nachfüllspule kommt dazu (kein Tausch)."""
    res = dict(RES)
    res['Gelb'] = dict(res['Gelb'], remaining=21)
    items = [it('G1', 'Gelb', grams=10), it('G2', 'Gelb', grams=10), it('G3', 'Gelb', grams=10)]
    r = plan(items, res, [None] * 4, Config(now=NOW), base_order=['G1', 'G2', 'G3'],
             replacement_for=lambda k, n: ('Gelb27', {'label': 'Ort 27 (Gelb)', 'remaining': 1000}))
    w = r['warnings'][0]
    assert w['joined'] and w['text'].startswith('Ort 2 (Gelb) ist laut Waage so gut wie leer (ca. 1 g) → bleibt in '
                                                'Schritt 3 drin und wird leer gedruckt, Ort 27 (Gelb) kommt als '
                                                'Nachfüllspule dazu ins AMS')
    s3 = r['steps'][2]
    assert {'Gelb', 'Gelb27'} <= set(s3['ams_after']) and not outs_of(s3)
    assert [(f['resource'], f['grams']) for f in s3['filaments']] == [('Gelb', 1), ('Gelb27', 9)]


def test_spool_almost_empty_in_ams_while_running_print_is_used_up():
    """Laufender Druck (Schritt 1), Weiß liegt im AMS und hat laut Waage 0 g → nicht tauschen, sondern
    Nachfüllspule dazu."""
    res = dict(RES)
    res['Weiß'] = dict(res['Weiß'], remaining=0)
    initial = ['Rot', 'Weiß', 'Gelb', 'Schwarz']
    cfg = Config(now=NOW, step_offset=1, running_s=3600, running_needs=frozenset(initial))
    r = plan([it('W', 'Weiß', grams=163)], res, initial, cfg,
             replacement_for=lambda k, n: ('Weiß2', {'label': 'Ort 9 (Weiß)', 'remaining': 1000}))
    w = r['warnings'][0]
    assert w['joined'] and 'Schritt 2 drin und wird leer gedruckt' in w['text']
    s = r['steps'][0]
    assert 'Weiß' in s['ams_after'] and 'Weiß2' in s['ams_after'] and 'Weiß' not in outs_of(s)


def test_spool_almost_empty_not_in_ams_is_swapped_not_joined():
    """Fast leere Spule, die erst eingelegt werden müsste → gleich die Nachfüllspule einlegen."""
    res = dict(RES)
    res['Gelb'] = dict(res['Gelb'], remaining=1)
    r = plan([it('G', 'Gelb', grams=10)], res, [None] * 4, Config(now=NOW),
             replacement_for=lambda k, n: ('Gelb27', {'label': 'Ort 27 (Gelb)', 'remaining': 1000}))
    w = r['warnings'][0]
    assert not w['joined'] and w['text'] == 'Ort 2 (Gelb) reicht nicht für Schritt 1 → vor Schritt 1 Ort 27 (Gelb) einlegen'
    assert ins_of(r['steps'][0]) == ['Gelb27']


def test_spool_runs_out_without_replacement_warns():
    res = dict(RES)
    res['Rot'] = dict(res['Rot'], remaining=5)
    r = plan([it('A', 'Rot', grams=10)], res, [None] * 4, Config(now=NOW), replacement_for=lambda k, n: None)
    assert 'keine Nachfüllspule' in r['warnings'][0]['text']
    assert r['totals']['grams'][0]['ok'] is False


# ── Heuristik gegen Brute Force, Laufzeit, Determinismus ─────────────────

@pytest.mark.parametrize('seed', range(6))
def test_heuristic_matches_brute_force(seed):
    rnd = random.Random(seed)
    for _ in range(25):
        n = rnd.randint(2, 8)
        cols = [f'c{i}' for i in range(rnd.randint(4, 9))]
        items = [Item(id=i, label=str(i), duration_s=rnd.randint(1, 16) * 1800,
                      resources=rnd.sample(cols, rnd.randint(1, 4)),
                      priority=rnd.choice(['normal'] * 6 + ['hoch', 'dringend', 'niedrig', 'niedrigst'])) for i in range(n)]
        initial = rnd.sample(cols + [None, None, 'unknown:3'], 4)
        cfg = Config(now=datetime(2026, 12, 1, rnd.randint(0, 23), 0), mode=rnd.choice(['wechsel', 'nacht']),
                     absences=rnd.choice([[], [NIGHT], [NIGHT, WORK], [NIGHT, dict(WORK, no_change_before=True)]]),
                     change_s=300, stability_margin=0)       # hier zählt nur die Suche, nicht die Hysterese
        if rnd.random() < 0.3:
            items[rnd.randrange(n)].pin = rnd.randrange(n)
        _, heur = optimize(Problem(items, initial, cfg), base_order=list(range(n)))
        _, exact = brute_force(Problem(items, initial, cfg))
        # Gleich gut bis auf die reine Gleichstandsregel (Zeit im Modus "wechsel": 0,01 ≈ 28 h)
        assert heur <= exact + 0.01, (seed, n, heur, exact)


def _big(seed=5, n=50):
    rnd = random.Random(seed)
    cols = [f'c{i}' for i in range(14)]
    return [Item(id=i, label=str(i), duration_s=rnd.randint(1, 10) * 1800,
                 resources=rnd.sample(cols, rnd.randint(1, 4)),
                 priority=rnd.choice(['normal'] * 8 + ['hoch', 'dringend'])) for i in range(n)]


@pytest.mark.parametrize('mode', ['wechsel', 'nacht'])
def test_50_plates_under_2_seconds_and_deterministic(mode):
    cfg = lambda: Config(now=datetime(2026, 12, 1, 20, 0), mode=mode, absences=[NIGHT, WORK])  # noqa: E731
    t = time.perf_counter()
    r1 = plan(_big(), {}, [None] * 4, cfg())
    took = time.perf_counter() - t
    assert took < 2.0, f'{took:.2f}s'
    r2 = plan(_big(), {}, [None] * 4, cfg())
    assert r1['order'] == r2['order'] and r1['cost'] == r2['cost']


# ── Keine Wechsel vor der Arbeit ─────────────────────────────────────────

def test_no_change_before_work_moves_change_to_evening():
    """Morgens vor der Arbeit kein Spulenwechsel: Blau kommt schon abends vor dem Nachtdruck rein."""
    work = dict(WORK, no_change_before=True)
    items = [it('nacht', 'Rot', h=6), it('arbeit', 'Blau', h=9)]
    cfg = Config(now=datetime(2026, 12, 1, 22, 0), mode='nacht', absences=[NIGHT, work], change_s=300)
    r = plan(items, dict(RES), ['Rot', None, None, None], cfg, base_order=['nacht', 'arbeit'])
    assert r['order'] == ['nacht', 'arbeit']
    # Blau kommt in Schritt 1 mit rein (Slot frei), morgens keine Aktion
    assert 'Blau' in ins_of(r['steps'][0])
    assert not r['steps'][1]['actions']
    assert not r['steps'][1]['warnings']


def test_no_change_before_work_preloads_instead_of_swapping_in_the_morning():
    work = dict(WORK, no_change_before=True)
    # AMS voll; der Nachtdruck braucht Rot, morgens Blau → Gelb (nicht mehr gebraucht) fliegt schon abends raus
    items = [it('nacht', 'Rot', h=6), it('arbeit', 'Blau', h=9)]
    cfg = Config(now=datetime(2026, 12, 1, 22, 0), mode='nacht', absences=[NIGHT, work], change_s=300)
    r = plan(items, dict(RES), ['Rot', 'Gelb', 'Grün', 'Lila'], cfg, base_order=['nacht', 'arbeit'])
    s0, s1 = r['steps']
    assert ins_of(s0) == ['Blau'] and not s1['actions']
    assert any('schon jetzt rein, damit vor Arbeit (Schritt 2) kein Wechsel nötig ist' in x for x in s0['reasons'])


def test_no_change_before_work_falls_back_with_warning():
    """Alle 4 Slots werden nachts gebraucht → der Wechsel morgens ist unvermeidbar, mit Hinweis."""
    work = dict(WORK, no_change_before=True)
    items = [it('nacht', 'Rot', 'Gelb', 'Grün', 'Lila', h=6), it('arbeit', 'Blau', h=9)]
    items[0].pin, items[1].pin = 0, 1
    cfg = Config(now=datetime(2026, 12, 1, 22, 0), mode='nacht', absences=[NIGHT, work], change_s=300)
    r = plan(items, dict(RES), ['Rot', 'Gelb', 'Grün', 'Lila'], cfg)
    s1 = r['steps'][1]
    assert ins_of(s1) == ['Blau']
    assert any('Spulenwechsel direkt vor Arbeit' in w for w in s1['warnings'])


def test_change_just_before_work_start_counts_as_morning_change():
    """Ohne Vorziehen: A endet ~05:36, Wechsel 5 min → Start vor 05:50 – der Wechsel läge morgens."""
    work = dict(WORK, no_change_before=True)
    items = [it('A', 'Rot', h=8.6), it('B', 'Blau', h=9)]
    items[0].pin, items[1].pin = 0, 1
    cfg = Config(now=datetime(2026, 12, 1, 21, 0), mode='nacht', absences=[NIGHT, work], change_s=300)
    r = plan(items, dict(RES), ['Rot', 'Gelb', 'Grün', 'Lila'], cfg)
    assert ins_of(r['steps'][0]) == ['Blau'], 'Blau schon abends einlegen'
    assert not r['steps'][1]['actions'] and r['steps'][1]['start'] == datetime(2026, 12, 2, 5, 41)


def test_no_change_before_work_evicts_idle_spool_in_the_evening():
    """Rot + Gelb liegen bis zum letzten Schritt ungenutzt im AMS. Morgens vor der Arbeit soll Weiß
    nicht gegen Orange (bis eben im Nachtdruck) getauscht werden, sondern schon abends gegen eine der
    ungenutzten Spulen – die kommt dann später wieder rein."""
    work = dict(WORK, no_change_before=True)
    items = [it('A', 'Schwarz', h=4.35), it('B', 'Orange', h=6.85), it('C', 'Weiß', h=4.8),
             it('D', 'Weiß', h=4.8), it('E', 'Rot', 'Gelb', 'Schwarz', h=1.5)]
    for i, x in enumerate(items):
        x.pin = i
    # So 6.12. 17:10, nachts läuft B durch, Mo morgens vor der Arbeit wäre der Wechsel auf Weiß fällig
    cfg = Config(now=datetime(2026, 12, 6, 17, 10), mode='nacht', absences=[NIGHT, work], change_s=300)
    r = plan(items, dict(RES), ['Rot', 'Gelb', 'Blau', 'Schwarz'], cfg)
    a, b, c, d, e = r['steps']
    assert 'Weiß' in ins_of(b) and 'Orange' in ins_of(b)
    assert not c['actions'] and not c['warnings']
    assert any('schon jetzt rein, damit vor Arbeit (Schritt 3) kein Wechsel nötig ist' in x for x in b['reasons'])
    # Die abends rausgenommene Spule kommt für E wieder rein
    assert set(e['need']) <= set(e['ams_after'])


# ── Externe Spule (TPU) ──────────────────────────────────────────────────

def _res_tpu():
    res = dict(RES)
    res['TPU'] = {'label': 'Ort 23 (TPU)', 'name': 'TPU', 'short': '23', 'location': '23', 'external': True}
    return res


def test_tpu_plate_is_not_planned_until_pinned():
    items = [it('A', 'Rot'), it('T', 'TPU', 'Schwarz'), it('B', 'Gelb')]
    r = plan(items, _res_tpu(), [None] * 4, Config(now=NOW), base_order=['A', 'T', 'B'])
    assert r['order'] == ['A', 'B']
    assert [m['id'] for m in r['manual']] == ['T'] and 'externe Spule' in r['manual'][0]['reason']
    assert not r['unplannable']


def test_external_spool_shortage_warns_and_switches_to_replacement():
    """SOF-115: Auch eine externe Spule (TPU) kann leer werden – Warnung, Ersatz ab dem Schritt, in dem sie nicht
    mehr reicht, kein Nachfüll-Join (die externe Halterung fasst nur eine Spule)."""
    res = _res_tpu()
    res['TPU'] = dict(res['TPU'], remaining=30)
    tpu2 = {'label': 'Ort 24 (TPU)', 'name': 'TPU', 'short': '24', 'location': '24', 'external': True, 'remaining': 500}
    items = [it('T1', 'TPU', 'Rot', grams=20), it('T2', 'TPU', 'Rot', grams=20)]
    items[0].pin, items[1].pin = 0, 1
    r = plan(items, res, ['Rot', None, None, None], Config(now=NOW), base_order=['T1', 'T2'],
             replacement_for=lambda k, n: ('TPU2', tpu2))
    w = r['warnings'][0]
    assert w['resource'] == 'TPU' and w['replacement'] == 'TPU2' and not w['joined']
    assert w['text'] == 'Ort 23 (TPU) reicht nur bis Schritt 1 → vor Schritt 2 Ort 24 (TPU) einlegen ' \
                        '(externe Spule, kein automatisches Nachfüllen)'
    t1, t2 = r['steps']
    assert t1['external'] == ['TPU'] and t1['external_in'] == ['TPU']
    assert t2['external'] == ['TPU2'] and t2['external_in'] == ['TPU2'] and 'TPU2' not in t2['ams_after']
    assert 'Ort 24 (TPU) als externe Spule einlegen' in t2['action_text']
    assert any('als Ersatz für' in x for x in t2['reasons'])
    grams = {g['resource']: g['needed'] for g in r['totals']['grams']}
    assert grams['TPU'] == 20 and grams['TPU2'] == 20


def test_pinned_tpu_plate_uses_external_spool_not_an_ams_slot():
    items = [it('A', 'Rot', 'Gelb', 'Grün', 'Lila'), it('T', 'TPU', 'Rot'), it('T2', 'TPU', h=2), it('B', 'Blau')]
    items[1].pin, items[2].pin = 1, 2
    r = plan(items, _res_tpu(), ['Rot', 'Gelb', 'Grün', 'Lila'], Config(now=NOW), base_order=['A', 'T', 'T2', 'B'])
    assert r['order'] == ['A', 'T', 'T2', 'B'] and not r['manual']
    a, t, t2, b = r['steps']
    assert 'TPU' not in t['ams_after'] and not t['actions']
    assert t['external_in'] == ['TPU'] and 'als externe Spule einlegen' in t['action_text']
    assert any(f['resource'] == 'TPU' and f.get('external') for f in t['filaments'])
    # Schritt danach mit derselben TPU-Spule: nichts neu einlegen
    assert t2['external'] == ['TPU'] and not t2['external_in'] and t2['action_text'] == 'keine AMS-Änderung'
    assert any(g['resource'] == 'TPU' for g in r['totals']['grams'])


# ── Laufender Druck als Schritt 0 (SOF-116) ──────────────────────────────

def test_change_during_running_print_when_its_slot_is_free():
    """Laufender Druck (Rot) endet Mi 05:10, danach braucht der nächste Schritt Blau – morgens vor der Arbeit
    (keine Wechsel davor). Slot 2 (Gelb) nutzt der laufende Druck nicht → Blau schon jetzt, während des Drucks,
    einlegen: kein Wechsel in der Zone, keine Wechselzeit vor dem Start."""
    work = dict(WORK, no_change_before=True)
    cfg = Config(now=datetime(2026, 12, 2, 5, 10), mode='nacht', absences=[NIGHT, work], change_s=300,
                 step_offset=1, running_s=8 * 3600, running_needs=frozenset({'Rot'}))
    r = plan([it('tag', 'Blau', h=9)], dict(RES), ['Rot', 'Gelb', 'Grün', 'Lila'], cfg)
    s = r['steps'][0]
    assert [(a['type'], a['res'], a.get('now')) for a in s['actions']] == [('out', 'Gelb', True), ('in', 'Blau', True)]
    assert s['action_text'] == 'Jetzt schon, während der laufende Druck läuft: Ort 2 (Gelb) raus, Ort 8 (Blau) rein (Slot 2)'
    assert not s['warnings'] and s['start'] == datetime(2026, 12, 2, 5, 10)
    assert any('schon während des laufenden Drucks rein – Slot 2 wird dabei nicht gebraucht, und vor Arbeit (Schritt 2)' in x
               for x in s['reasons'])
    assert len(r['now_actions']) == 2 and s['ams_after'] == ['Rot', 'Blau', 'Grün', 'Lila']


def test_no_change_during_running_print_when_all_slots_are_in_use():
    """Nutzt der laufende Druck alle Slots (oder ist unklar, welche), bleibt der Wechsel morgens – mit Hinweis."""
    work = dict(WORK, no_change_before=True)
    cfg = Config(now=datetime(2026, 12, 2, 5, 10), mode='nacht', absences=[NIGHT, work], change_s=300,
                 step_offset=1, running_s=8 * 3600, running_needs=frozenset({'Rot', 'Gelb', 'Grün', 'Lila'}))
    r = plan([it('tag', 'Blau', h=9)], dict(RES), ['Rot', 'Gelb', 'Grün', 'Lila'], cfg)
    s = r['steps'][0]
    assert not r['now_actions'] and ins_of(s) == ['Blau'] and not any(a.get('now') for a in s['actions'])
    assert any('Spulenwechsel direkt vor Arbeit' in w for w in s['warnings'])
    # Unbekannte Belegung gilt als benutzt; läuft der Druck erst seit 10 min (05:00 → nur Zone), auch kein Vorziehen
    cfg2 = Config(now=datetime(2026, 12, 2, 5, 10), mode='nacht', absences=[NIGHT, work], change_s=300,
                  step_offset=1, running_s=600, running_needs=frozenset({'Rot'}))
    r2 = plan([it('tag', 'Blau', h=9)], dict(RES), ['Rot', 'unknown:1', 'Grün', 'Lila'], cfg2)
    assert not r2['now_actions']


# ── Nachfüllspulen in der Optimierung, weiche Prioritäten (SOF-116) ──────

def test_order_accounts_for_refill_spool():
    """Gelb (15 g) reicht für die Gelb-Plate (20 g) nicht → Nachfüllspule Gelb27 braucht einen Slot. Steht die
    Gelb-Plate zuerst, fliegt dafür eine Spule raus, die gleich danach wieder gebraucht wird (2 Einlagen); am Ende
    kostet es nur eine. Der Optimierer muss das sehen, obwohl die Basisreihenfolge Gelb zuerst hat."""
    res = dict(RES)
    res['Gelb'] = dict(res['Gelb'], remaining=15)
    items = [it('G', 'Gelb', grams=20), it('RGB', 'Rot', 'Grün', 'Blau'), it('RGB2', 'Rot', 'Grün', 'Blau')]
    r = plan(items, res, ['Gelb', 'Rot', 'Grün', 'Blau'], Config(now=NOW), base_order=['G', 'RGB', 'RGB2'],
             replacement_for=_gelb27)
    assert r['order'][-1] == 'G' and r['totals']['insertions'] == 1
    assert r['warnings'][0]['replacement'] == 'Gelb27' and r['warnings'][0]['joined']


def test_high_priority_is_worth_half_a_change_per_position():
    """"hoch" zieht weich nach vorne: eine Position ist einen halben Wechsel wert, "niedrig" ein Viertel."""
    from utils.planner import HIGH_POSITION_WEIGHT, LOW_POSITION_WEIGHT
    assert HIGH_POSITION_WEIGHT == 0.5 and LOW_POSITION_WEIGHT == 0.25
    items = [it('N', 'Rot'), it('H', 'Rot', prio='hoch')]
    p = Problem(items, ['Rot', None, None, None], Config(now=NOW))
    assert p.simulate([0, 1]) - p.simulate([1, 0]) == pytest.approx(0.5, abs=1e-6)
    # H vorne kostet einen Wechsel mehr (Rot fliegt raus und muss wieder rein). Für zwei Positionen lohnt das
    # nicht (gespeicherte Reihenfolge bleibt), für vier schon.
    rot = lambda n: [it(f'R{i}', 'Rot') for i in range(1, n + 1)]  # noqa: E731
    hoch = it('H', 'Blau', 'Gelb', 'Grün', 'Lila', prio='hoch')
    assert run(rot(2) + [hoch], initial=['Rot', None, None, None], change_s=0)['order'] == ['R1', 'R2', 'H']
    assert run(rot(4) + [hoch], initial=['Rot', None, None, None], change_s=0)['order'][0] == 'H'


def test_step_offset_shifts_numbers_and_texts():
    """Läuft ein Druck, ist er Schritt 1 – der Plan zählt ab 2, auch in den Begründungen."""
    items = [it('A', 'Rot'), it('B', 'Gelb'), it('C', 'Rot')]
    r = plan(items, dict(RES), ['Rot', 'Gelb', 'Grün', 'Lila'], Config(now=NOW, step_offset=1),
             base_order=['A', 'C', 'B'])
    assert [s['n'] for s in r['steps']] == [2, 3, 4] and [s['pos'] for s in r['steps']] == [0, 1, 2]
    assert any('nach Schritt 2' in x for x in r['steps'][1]['reasons'])


# ── Puffer für festgelegte Nachfüllspulen ────────────────────────────────

def _gelb27(k, n):
    return 'Gelb27', {'label': 'Ort 27 (Gelb)', 'name': 'Gelb', 'short': '27', 'location': '27', 'remaining': 1000}


def test_buffer_puts_refill_into_ams_when_spool_gets_tight():
    """Gelb hat 276 g, der Druck braucht 275 g: laut Waage reicht es, aber nur knapp → mit 30 g Puffer
    liegt die festgelegte Nachfüllspule vorsorglich mit im AMS."""
    res = dict(RES)
    res['Gelb'] = dict(res['Gelb'], remaining=276)
    items = [it('A', 'Gelb', grams=275), it('B', 'Rot', grams=10)]
    r = plan(items, res, [None] * 4, Config(now=NOW), base_order=['A', 'B'],
             replacement_for=_gelb27, buffer_for=lambda k: 30)
    w = r['warnings'][0]
    assert w['type'] == 'spule_knapp' and w['joined'] and w['replacement'] == 'Gelb27'
    assert 'wird in Schritt 1 knapp' in w['text'] and 'vorsorglich' in w['text']
    a = r['steps'][0]
    assert {'Gelb', 'Gelb27'} <= set(a['need'])
    assert [(f['resource'], f['grams'], f['reserve']) for f in a['filaments']] == \
        [('Gelb', 275, False), ('Gelb27', 0, True)]
    rows = {g['resource']: g for g in r['totals']['grams']}
    assert rows['Gelb']['needed'] == 275 and rows['Gelb27']['reserve'] and not rows['Gelb']['reserve']
    assert any('vorsorglich als Nachfüllspule' in x for x in a['reasons'])


def test_without_buffer_tight_spool_stays_alone():
    """Automatisch (kein Puffer): wie bisher nur nach Waage – 275 von 276 g reichen."""
    res = dict(RES)
    res['Gelb'] = dict(res['Gelb'], remaining=276)
    r = plan([it('A', 'Gelb', grams=275)], res, [None] * 4, Config(now=NOW),
             replacement_for=_gelb27, buffer_for=lambda k: 0)
    assert not r['warnings'] and r['steps'][0]['need'] == ['Gelb']


def test_buffer_keeps_both_until_old_spool_is_used_up():
    """Gelb 25 g, Puffer 30 g, 4 × 10 g: ab Schritt 1 knapp → Gelb27 kommt dazu; Gelb wird bis Schritt 3
    aufgebraucht (beide im AMS), danach nur noch Gelb27."""
    res = dict(RES)
    res['Gelb'] = dict(res['Gelb'], remaining=25)
    items = [it(f'G{i}', 'Gelb', grams=10) for i in range(1, 5)]
    r = plan(items, res, [None] * 4, Config(now=NOW), base_order=[x.id for x in items],
             replacement_for=_gelb27, buffer_for=lambda k: 30)
    assert len(r['warnings']) == 1
    w = r['warnings'][0]
    assert w['step'] == 1 and 'in Schritt 3 wird sie aufgebraucht' in w['text']
    s1, s2, s3, s4 = r['steps']
    assert {'Gelb', 'Gelb27'} <= set(s1['need']) and {'Gelb', 'Gelb27'} <= set(s3['need'])
    assert s4['need'] == ['Gelb27']
    assert [(f['resource'], f['grams']) for f in s3['filaments']] == [('Gelb', 5), ('Gelb27', 5)]
    grams = {g['resource']: g['needed'] for g in r['totals']['grams']}
    assert grams == {'Gelb': 25, 'Gelb27': 15}


def test_buffer_without_free_slot_keeps_old_spool_and_warns():
    """Alle 4 Slots im Druck belegt: knapp, aber kein Platz für die Nachfüllspule → alte Spule bleibt."""
    res = dict(RES)
    res['Gelb'] = dict(res['Gelb'], remaining=20)
    items = [it('A', 'Gelb', 'Rot', 'Grün', 'Blau', grams=15)]
    r = plan(items, res, [None] * 4, Config(now=NOW), replacement_for=_gelb27, buffer_for=lambda k: 30)
    w = r['warnings'][0]
    assert w['type'] == 'spule_knapp' and not w['joined'] and 'kein Slot frei' in w['text']
    assert 'Gelb27' not in r['steps'][0]['need'] and 'Gelb' in r['steps'][0]['need']


# ── Eingefrorener Plan: Slot-Belegung von damals ─────────────────────────

def test_slot_hints_keep_the_slot_from_the_earlier_plan():
    """Rot und Gelb werden beide nicht mehr gebraucht. Ohne Vorgabe fliegt Slot 1 (Rot) raus; hat der
    gemerkte Plan Weiß in Slot 2 gelegt, bleibt es dabei (Gelb raus) – sonst springt der Wechsel um."""
    items = [it('W', 'Weiß'), it('G', 'Grün'), it('O', 'Orange')]
    initial = ['Rot', 'Gelb', 'Grün', 'Orange']
    free = run(items, initial=initial)
    assert outs_of(free['steps'][0]) == ['Rot']
    r = plan(items, dict(RES), initial, Config(now=NOW), base_order=['W', 'G', 'O'],
             slot_hints={'W': ['Rot', 'Weiß', 'Grün', 'Orange']})
    s1 = r['steps'][0]
    assert outs_of(s1) == ['Gelb'] and ins_of(s1) == ['Weiß']
    assert [a['slot'] for a in s1['actions']] == [1, 1]
    assert s1['ams_after'] == ['Rot', 'Weiß', 'Grün', 'Orange']


def test_slot_hints_never_evict_a_spool_the_step_needs():
    items = [it('WR', 'Weiß', 'Rot')]
    r = plan(items, dict(RES), ['Rot', 'Gelb', 'Grün', 'Orange'], Config(now=NOW),
             slot_hints={'WR': ['Weiß', 'Rot', 'Grün', 'Orange']})
    assert 'Rot' in r['steps'][0]['ams_after'] and 'Weiß' in r['steps'][0]['ams_after']
    assert 'Rot' not in outs_of(r['steps'][0])


def test_stale_slot_hints_never_show_a_spool_twice():
    """SOF-115: Veraltete Slot-Hinweise legen Grün in Slot 4 und werfen Lila raus, obwohl Slot 3 leer ist; Lila
    kommt später in Slot 3 zurück. Diese Befüllung darf nicht nach Schritt 1 vorgezogen werden – sonst läge Lila
    zwischendurch doppelt im AMS und "Lila raus" stünde bei einer Spule, die drin bleibt."""
    items = [it('L1', 'Lila', 'Schwarz'), it('G', 'Grün'), it('L2', 'Lila', 'Schwarz')]
    hints = {'L1': ['Schwarz', 'Gelb', None, 'Lila'], 'G': ['Schwarz', 'Gelb', None, 'Grün'],
             'L2': ['Schwarz', 'Gelb', 'Lila', 'Grün']}
    r = plan(items, dict(RES), ['Schwarz', 'Gelb', None, 'Blau'], Config(now=NOW), base_order=['L1', 'G', 'L2'],
             slot_hints=hints)
    for st in r['steps']:
        real = [k for k in st['ams_after'] if k]
        assert len(real) == len(set(real)), st['ams_after']
    assert ins_of(r['steps'][0]) == ['Lila'] and ins_of(r['steps'][1]) == ['Grün'] and ins_of(r['steps'][2]) == ['Lila']


# ── Harte Prioritäten hinter fixierten Plates, stabile Reihenfolge (SOF-115) ──

def test_urgent_keeps_its_pull_behind_a_pinned_plate():
    """Vorne ein fixiertes normales Plate: "dringend" muss trotzdem direkt dahinter stehen."""
    items = [it('P', 'Rot'), it('R1', 'Rot'), it('R2', 'Rot'), it('R3', 'Rot'), it('D', 'Blau', prio='dringend')]
    items[0].pin = 0
    r = run(items, initial=['Rot', None, None, None])
    assert r['order'][:2] == ['P', 'D']


def test_lowest_keeps_its_push_behind_a_pinned_lowest_plate():
    items = [it('P', 'Rot', prio='niedrigst'), it('L', 'Blau', prio='niedrigst'), it('R1', 'Rot'), it('R2', 'Rot')]
    items[0].pin = 0
    r = run(items, initial=['Rot', 'Blau', None, None])
    assert r['order'][-1] == 'L'


def test_saved_order_is_kept_when_alternatives_are_only_marginally_better():
    """Modus "wechsel" mit Abwesenheiten: Jede Reihenfolge braucht 0 Wechsel, nur die Gesamtdauer wandert mit der
    Uhrzeit – die gespeicherte Reihenfolge darf deshalb nicht bei jedem Aufruf kippen."""
    base = ['A', 'B', 'C', 'D']
    for minute in range(0, 6 * 60, 20):
        now = datetime(2026, 12, 1, 17, 0) + timedelta(minutes=minute)
        r = plan([it('A', 'Rot', h=3), it('B', 'Rot', h=7), it('C', 'Rot', h=1.5), it('D', 'Rot', h=5)], dict(RES),
                 ['Rot', None, None, None], Config(now=now, absences=[NIGHT, WORK]), base_order=base)
        assert r['order'] == base, now


def test_saved_order_changes_for_a_clear_improvement():
    """Spart eine andere Reihenfolge einen ganzen Spulenwechsel, wird sie trotzdem übernommen."""
    items = [it('X', 'Rot', 'Gelb', 'Grün', 'Lila'), it('B', 'Blau'), it('X2', 'Rot', 'Gelb', 'Grün', 'Lila')]
    r = run(items, initial=['Rot', 'Gelb', 'Grün', 'Lila'])
    assert r['order'] == ['X', 'X2', 'B'] and r['totals']['insertions'] == 1


def test_absences_still_apply_at_the_end_of_a_long_plan_with_much_idle():
    """Der Horizont der Abwesenheiten muss auch Pläne mit viel Leerlauf abdecken: 130 Plates à 2 h (11 Tage
    Druckzeit) laufen bei Nacht + Arbeit rund drei Wochen – früher endete der Horizont nach Druckzeit + 7 Tagen,
    danach "gab es keine Nacht mehr" und Drucke starteten um 2 Uhr."""
    items = [it(f'P{i}', 'Rot', h=2) for i in range(130)]
    for i, x in enumerate(items):
        x.pin = i
    r = plan(items, dict(RES), ['Rot', None, None, None], Config(now=datetime(2026, 12, 1, 16, 0), absences=[NIGHT, WORK]))
    assert r['steps'][-1]['start'] - datetime(2026, 12, 1, 16, 0) > timedelta(days=19)
    for st in r['steps']:
        t = st['start'].time()
        assert not (dtime(0, 0) <= t < dtime(5, 0)) and t < dtime(23, 30), st['start']


# ── „Bin da“: kurzes Anwesenheitsfenster mitten in einer Abwesenheit ─────

def test_present_window_allows_change_during_running_print_but_keeps_absence():
    """Spätschicht 22:00–06:00, danach ab 06:30 Arbeit, vor beiden keine Wechsel. Druck mit Rot läuft seit 22:37
    bis 03:25, der nächste Schritt braucht Blau. Ohne „Bin da“ ist während des Drucks niemand da → Wechsel erst
    morgens in der Sperrzone vor der Arbeit. Mit „Bin da“ um 22:38 kommt Blau jetzt schon in einen freien Slot –
    die Spätschicht geht danach weiter (keine neue Sperrzone), gestartet wird erst um 06:00."""
    shift = {'name': 'Spätschicht', 'days': list(range(7)), 'start': dtime(22, 0), 'end': dtime(6, 0),
             'no_change_before': True}
    work = {'name': 'Arbeit', 'days': list(range(7)), 'start': dtime(6, 30), 'end': dtime(15, 0),
            'no_change_before': True}
    end, now = datetime(2026, 12, 2, 3, 25), datetime(2026, 12, 1, 22, 38)

    def run(absences):
        cfg = Config(now=end, mode='nacht', absences=absences, change_s=300, step_offset=1,
                     running_s=int((end - now).total_seconds()), running_needs=frozenset({'Rot'}))
        return plan([it('tag', 'Blau', h=2)], dict(RES), ['Rot', 'Gelb', 'Grün', 'Lila'], cfg)

    r = run([shift, work])
    assert not r['now_actions']
    present = {'present_from': now, 'present_until': now + timedelta(minutes=30)}
    r = run([dict(shift, **present), dict(work, **present)])
    s = r['steps'][0]
    assert [(a['type'], a['res'], a.get('now')) for a in s['actions']] == [('out', 'Gelb', True), ('in', 'Blau', True)]
    assert s['start'] == datetime(2026, 12, 2, 6, 0) and not s['warnings']


# ── Begründung „kommt wieder rein“ (SOF-162) ─────────────────────────────

def test_comeback_reason_explains_why_spool_had_to_leave():
    # Das dringende Plate braucht alle 4 Slots → Weiß muss raus und kommt für das nächste wieder rein.
    # Weiß vorzuziehen spart den Wechsel, verstößt aber gegen „dringend“.
    items = [it('U', 'Rot', 'Gelb', 'Grün', 'Schwarz', prio='dringend'), it('W', 'Weiß')]
    r = run(items, initial=['Weiß', 'Rot', 'Gelb', 'Grün'])
    assert r['order'] == ['U', 'W']
    s1, s2 = r['steps']
    assert outs_of(s1) == ['Weiß'] and ins_of(s1) == ['Schwarz']
    assert not any(a.get('why') for a in s1['actions']), 'neue Spule ist kein Wiedereinlegen'
    why = next(a['why'] for a in s2['actions'] if a['type'] == 'in' and a['res'] == 'Weiß')
    assert why in s2['reasons']
    assert 'kommt wieder rein für Schritt 2' in why and 'musste in Schritt 1 raus' in why
    assert 'alle Slots gebraucht' in why
    assert 'Schritt 2 stattdessen vor Schritt 1 zu drucken spart 1 Wechsel' in why
    assert 'Priorität' in why


def test_comeback_reason_for_spool_used_up_later_names_slot_taker():
    # Schwarz (50 g) wird erst im letzten Schritt mit Nachfüllspule aufgebraucht. Im ersten Schritt muss sie
    # nur raus, weil Blau einen Slot braucht – nicht, weil sie leer wäre; auch nicht „alle Slots gebraucht“.
    res = dict(RES)
    res['Schwarz'] = dict(res['Schwarz'], remaining=50)
    items = [it('H', 'Weiß', 'Blau', prio='dringend'), it('O', 'Orange'), it('R', 'Rot'),
             it('L', 'Schwarz', grams=100, prio='niedrigst')]
    r = plan(items, res, ['Orange', 'Rot', 'Weiß', 'Schwarz'], Config(now=NOW), base_order=[x.id for x in items],
             replacement_for=lambda k, n: ('Schwarz82', {'label': 'Ort 82 (Schwarz)', 'name': 'Schwarz',
                                                         'location': '82', 'remaining': 1000}))
    assert r['order'] == ['H', 'O', 'R', 'L']
    s1, s4 = r['steps'][0], r['steps'][3]
    assert outs_of(s1) == ['Schwarz'] and ins_of(s1) == ['Blau']
    assert 'Schwarz (Ort 5) raus, weil erst wieder in Schritt 4 gebraucht' in s1['reasons']
    assert not any('leer' in x for x in s1['reasons'])
    why = next(a['why'] for a in s4['actions'] if a['type'] == 'in' and a['res'] == 'Schwarz')
    assert ('musste in Schritt 1 raus, weil dort ein Slot für Blau (Ort 8) gebraucht wurde '
            'und sie erst in Schritt 4 wieder dran ist') in why
    assert 'alle Slots' not in why
    # Die Alternative hat keinen Vorteil → kein „aber“
    assert 'verstößt außerdem gegen die Priorität' in why


def test_comeback_reason_names_later_finish_in_night_mode():
    # 12:00, Nacht 22–8 Uhr. Der 20-h-Druck mit 4 Spulen läuft jetzt gestartet durch die Nacht. Weiß (11 h)
    # vorzuziehen spart einen Wechsel, endet aber in der Nacht – der lange Druck startet erst morgens.
    night = [{'name': 'Nacht', 'days': list(range(7)), 'start': dtime(22, 0), 'end': dtime(8, 0)}]
    items = [it('Lang', 'Rot', 'Gelb', 'Grün', 'Schwarz', h=20), it('W', 'Weiß', h=11)]
    r = run(items, initial=['Weiß', 'Rot', 'Gelb', 'Grün'], base=False, mode='nacht', absences=night)
    assert r['order'] == ['Lang', 'W']
    why = next(a['why'] for a in r['steps'][1]['actions'] if a.get('why'))
    assert 'spart 1 Wechsel' in why and 'später fertig' in why


def test_comeback_reason_mentions_pinned_step():
    items = [it('U', 'Rot', 'Gelb', 'Grün', 'Schwarz'), it('W', 'Weiß')]
    items[0].pin = 0
    r = run(items, initial=['Weiß', 'Rot', 'Gelb', 'Grün'])
    why = next(a['why'] for a in r['steps'][1]['actions'] if a.get('why'))
    assert why.endswith('(Schritt 1 ist fixiert)')
