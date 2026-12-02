"""Planer: Pflichtszenario, Prioritäten, Nachtmodus, nicht planbare Plates,
Ersatzspule, Brute-Force-Vergleich und Laufzeit."""
import random
import time
from datetime import datetime, time as dtime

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


def test_priorities_override_night_mode():
    items = [it('kurz', 'Rot', h=1), it('lang', 'Rot', h=8), it('D', 'Rot', h=0.5, prio='dringend')]
    cfg = dict(mode='nacht', night_start=dtime(22, 0), night_end=dtime(7, 0), night_min_s=6 * 3600)
    r = plan(items, dict(RES), [None] * 4, Config(now=datetime(2026, 12, 1, 21, 0), **cfg))
    assert r['order'][0] == 'D'


# ── Nachtmodus ───────────────────────────────────────────────────────────

def test_night_mode_puts_long_print_into_night():
    items = [it('lang', 'Rot', h=8), it('k1', 'Rot', h=1), it('k2', 'Rot', h=1), it('k3', 'Rot', h=1)]
    cfg = Config(now=datetime(2026, 12, 1, 20, 0), mode='nacht', night_start=dtime(22, 0),
                 night_end=dtime(7, 0), night_min_s=6 * 3600, change_s=300)
    r = plan(items, dict(RES), ['Rot', None, None, None], cfg, base_order=[x.id for x in items])
    night_steps = [s for s in r['steps'] if s['night']]
    assert [s['id'] for s in night_steps] == ['lang']
    assert any(x.startswith('Nachtdruck, 8h') for x in night_steps[0]['reasons'])
    assert r['totals']['night_bad'] == 0
    # im Modus "wechsel" ist die Reihenfolge egal → bleibt wie gespeichert (lang zuerst)
    r2 = plan(items, dict(RES), ['Rot', None, None, None],
              Config(now=datetime(2026, 12, 1, 20, 0)), base_order=[x.id for x in items])
    assert r2['order'][0] == 'lang'


def test_night_mode_waits_until_morning_after_night_print():
    items = [it('lang', 'Rot', h=7), it('k', 'Rot', h=1)]
    cfg = Config(now=datetime(2026, 12, 1, 22, 30), mode='nacht', night_start=dtime(22, 0),
                 night_end=dtime(7, 0), night_min_s=6 * 3600, change_s=0)
    r = plan(items, dict(RES), ['Rot', None, None, None], cfg, base_order=['lang', 'k'])
    assert r['order'] == ['lang', 'k']
    assert r['steps'][1]['start'] == datetime(2026, 12, 2, 7, 0)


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


def test_spool_runs_out_replacement_is_planned():
    res = dict(RES)
    res['Gelb'] = dict(res['Gelb'], remaining=25)
    items = [it('G1', 'Gelb', grams=10), it('G2', 'Gelb', grams=10), it('G3', 'Gelb', grams=10), it('G4', 'Gelb', grams=10)]
    calls = []

    def repl(key, needed):
        calls.append((key, needed))
        return 'Gelb27', {'label': 'Ort 27 (Gelb)', 'name': 'Gelb', 'short': '27', 'location': '27', 'remaining': 1000}

    r = plan(items, res, [None] * 4, Config(now=NOW), base_order=[x.id for x in items], replacement_for=repl)
    w = r['warnings'][0]
    assert w['text'] == 'Ort 2 (Gelb) reicht nur bis Schritt 2 → vor Schritt 3 Ort 27 (Gelb) einlegen'
    assert calls == [('Gelb', 20)]
    s3 = r['steps'][2]
    assert ins_of(s3) == ['Gelb27']
    assert any('als Ersatz' in x for x in s3['reasons'])
    grams = {g['resource']: g['needed'] for g in r['totals']['grams']}
    assert grams == {'Gelb': 20, 'Gelb27': 20}


def test_spool_runs_out_without_replacement_warns():
    res = dict(RES)
    res['Rot'] = dict(res['Rot'], remaining=5)
    r = plan([it('A', 'Rot', grams=10)], res, [None] * 4, Config(now=NOW), replacement_for=lambda k, n: None)
    assert 'keine Ersatzspule' in r['warnings'][0]['text']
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
                      priority=rnd.choice(['normal'] * 6 + ['hoch', 'dringend'])) for i in range(n)]
        initial = rnd.sample(cols + [None, None, 'unknown:3'], 4)
        cfg = Config(now=datetime(2026, 12, 1, rnd.randint(0, 23), 0), mode=rnd.choice(['wechsel', 'nacht']),
                     night_min_s=rnd.choice([3, 6]) * 3600, change_s=300)
        _, heur = optimize(Problem(items, initial, cfg), base_order=list(range(n)))
        _, exact = brute_force(Problem(items, initial, cfg))
        assert heur == pytest.approx(exact), (seed, n)


def _big(seed=5, n=50):
    rnd = random.Random(seed)
    cols = [f'c{i}' for i in range(14)]
    return [Item(id=i, label=str(i), duration_s=rnd.randint(1, 10) * 1800,
                 resources=rnd.sample(cols, rnd.randint(1, 4)),
                 priority=rnd.choice(['normal'] * 8 + ['hoch', 'dringend'])) for i in range(n)]


@pytest.mark.parametrize('mode', ['wechsel', 'nacht'])
def test_50_plates_under_2_seconds_and_deterministic(mode):
    cfg = lambda: Config(now=datetime(2026, 12, 1, 20, 0), mode=mode)  # noqa: E731
    t = time.perf_counter()
    r1 = plan(_big(), {}, [None] * 4, cfg())
    took = time.perf_counter() - t
    assert took < 2.0, f'{took:.2f}s'
    r2 = plan(_big(), {}, [None] * 4, cfg())
    assert r1['order'] == r2['order'] and r1['cost'] == r2['cost']
