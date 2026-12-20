"""Planer: Düsenwechsel (SOF-164) – bündeln, Zeit, Anwesenheit, Begründung."""
import random
from datetime import datetime, time, timedelta

from utils.planner import NOCHANGE_PENALTY, Config, Item, Problem, brute_force, plan

HF, STD = ('0.4', 'high_flow'), ('0.4', 'standard')
OPEN = ('0.4', None)
NOW = datetime(2026, 12, 1, 8, 0)          # Dienstag
RES = {k: {'label': f'Ort {i} ({k})', 'name': k, 'remaining': None} for i, k in enumerate('ABCDEF', 1)}


def item(i, nozzle, res=('A',), h=1.0, **kw):
    return Item(id=f'P{i}', label=f'P{i}', duration_s=int(h * 3600), resources=list(res),
                grams={r: 5 for r in res}, nozzle=nozzle, **kw)


def cfg(**kw):
    base = dict(now=NOW, nozzle=STD, nozzle_change_s=600, nozzle_weight=3.0)
    base.update(kw)
    return Config(**base)


def run(items, config, initial=('A', None, None, None), **kw):
    return plan(items, dict(RES), list(initial), config, **kw)


def nozzles(r):
    return [st['nozzle'] for st in r['steps']]


def changes(r):
    return [st['n'] for st in r['steps'] if st['nozzle_change']]


def test_alternating_queue_is_bundled():
    items = [item(i, [HF, STD][i % 2]) for i in range(6)]
    r = run(items, cfg())
    assert r['totals']['nozzle_changes'] == 1
    assert nozzles(r) == [STD] * 3 + [HF] * 3          # eingebaute Düse zuerst
    st = r['steps'][3]
    nc = st['nozzle_change']
    assert nc['from'] == STD and nc['to'] == HF
    assert nc['from_label'] == '0.4 Standard' and nc['to_label'] == '0.4 HF'
    assert nc['text'] == 'Düse wechseln: 0.4 Standard → 0.4 HF'
    assert st['action_text'] == 'Düse wechseln: 0.4 Standard → 0.4 HF'      # ohne AMS-Änderung nur die Düse
    assert nc['why'] in st['reasons'] and 'ist für 0.4 HF geslicet' in nc['why']
    assert not any(a.get('type') not in ('in', 'out') for a in st['actions'])
    # Wechselzeit direkt vor dem Start
    assert st['start'] == r['steps'][2]['end'] + timedelta(seconds=600)


def test_installed_nozzle_decides_which_block_comes_first():
    items = [item(i, [HF, STD][i % 2]) for i in range(4)]
    assert nozzles(run(items, cfg(nozzle=HF)))[:2] == [HF, HF]
    assert nozzles(run(items, cfg(nozzle=STD)))[:2] == [STD, STD]


def test_plates_without_nozzle_never_cause_a_change():
    items = [item(0, HF), item(1, None), item(2, HF), item(3, None), item(4, STD)]
    r = run(items, cfg(nozzle=HF))
    assert r['totals']['nozzle_changes'] == 1
    for st in r['steps']:
        if st['item'].nozzle is None:
            assert st['nozzle_change'] is None


def test_unknown_installed_nozzle_no_change_at_first_step():
    items = [item(i, [HF, STD][i % 2]) for i in range(4)]
    r = run(items, cfg(nozzle=None))
    assert r['steps'][0]['nozzle_change'] is None
    assert r['totals']['nozzle_changes'] == 1


def test_open_flow_fits_both_and_then_settles():
    # Eingebaut 0.4 ohne Flussart: die erste Plate passt, danach gilt ihre genaue Düse
    items = [item(0, HF), item(1, HF, pin=1), item(2, STD, pin=2)]
    r = run(items, cfg(nozzle=OPEN))
    assert r['steps'][0]['nozzle_change'] is None and r['steps'][0]['nozzle'] == HF
    assert changes(r) == [3]
    # Plate ohne Flussart passt zu jeder 0.4-Düse
    r = run([item(0, OPEN), item(1, OPEN)], cfg(nozzle=HF))
    assert r['totals']['nozzle_changes'] == 0 and nozzles(r) == [HF, HF]
    # anderer Durchmesser passt nicht
    r = run([item(0, ('0.6', None))], cfg(nozzle=HF))
    assert r['totals']['nozzle_changes'] == 1


def test_list_input_is_normalised():
    r = run([item(0, ['0.40', 'high_flow'])], cfg(nozzle=['0.4', 'standard']))
    assert r['steps'][0]['nozzle'] == HF and r['steps'][0]['nozzle_change']['from'] == STD


def test_change_time_must_fit_before_absence():
    # Abwesenheit ab 09:05; Plate 1 endet 09:00, der Düsenwechsel (10 min) passt nicht mehr davor
    absences = [{'name': 'Weg', 'days': list(range(7)), 'start': time(9, 5), 'end': time(12, 0)}]
    items = [item(0, STD, pin=0), item(1, HF, pin=1)]
    r = run(items, cfg(absences=absences))
    second = r['steps'][1]
    assert second['nozzle_change']
    assert second['start'] == datetime(2026, 12, 1, 12, 10)          # nach der Abwesenheit + Wechselzeit
    # Ohne Düsenwechselzeit startet er direkt (09:00 liegt vor der Abwesenheit)
    r = run(items, cfg(absences=absences, nozzle_change_s=0))
    assert r['steps'][1]['start'] == datetime(2026, 12, 1, 9, 0)


def test_urgent_forces_a_change():
    items = [item(0, STD), item(1, STD), item(2, HF, priority='dringend')]
    r = run(items, cfg())
    assert r['steps'][0]['id'] == 'P2'
    assert r['totals']['nozzle_changes'] == 2


def test_pinned_plate_keeps_its_position_and_is_named():
    items = [item(0, STD), item(1, HF, pin=1), item(2, STD), item(3, STD)]
    r = run(items, cfg())
    assert r['steps'][1]['id'] == 'P1'
    assert r['totals']['nozzle_changes'] == 2
    back = r['steps'][2]['nozzle_change']
    assert back and 'Standard war bis Schritt 1 eingebaut' in back['why']
    assert 'fixiert' in back['why']


def test_comeback_reason_compares_alternative():
    # „dringend“ zieht HF nach vorne, die eingebaute Standard-Düse kommt danach wieder – der Vergleich nennt es
    items = [item(0, STD), item(1, HF, priority='dringend'), item(2, STD)]
    r = run(items, cfg())
    back = next(st for st in r['steps'] if st['nozzle_change'] and st['nozzle_change']['to'] == STD)
    why = back['nozzle_change']['why']
    assert 'stattdessen vor Schritt 1 zu drucken' in why and 'Düsenwechsel' in why and 'dringend' in why


def test_nochange_zone_gives_hint_and_costs():
    # Arbeit ab 10:00 mit „keine Wechsel davor“: Zone 08:00–10:00. Düsenwechsel vor Schritt 2 (09:00) liegt darin.
    absences = [{'name': 'Arbeit', 'days': list(range(7)), 'start': time(10, 0), 'end': time(18, 0),
                 'no_change_before': True}]
    items = [item(0, STD, pin=0, h=0.5), item(1, HF, pin=1, h=0.25)]
    r = run(items, cfg(absences=absences, nozzle_change_s=300))
    st = r['steps'][1]
    assert st['nozzle_change']
    assert any(w.startswith('Düsenwechsel direkt vor Arbeit') for w in st['warnings'])
    # Kosten: Strafe je Düsenwechsel in der Zone = NOCHANGE_PENALTY × Gewicht
    c = cfg(absences=absences, nozzle_change_s=300)
    p = Problem([item(0, STD, pin=0, h=0.5), item(1, HF, pin=1, h=0.25)], ['A', None, None, None], c)
    p_free = Problem([item(0, STD, pin=0, h=0.5), item(1, HF, pin=1, h=0.25)], ['A', None, None, None],
                     cfg(nozzle_change_s=300))
    diff = p.simulate([0, 1]) - p_free.simulate([0, 1])
    assert abs(diff - NOCHANGE_PENALTY * 3.0) < 1e-6


def test_nozzle_change_with_spool_change_in_action_text():
    items = [item(0, STD, res=('A',), pin=0), item(1, HF, res=('B',), pin=1)]
    r = run(items, cfg(), initial=('A', 'C', 'D', 'E'))
    st = r['steps'][1]
    assert st['action_text'].startswith('Düse wechseln: 0.4 Standard → 0.4 HF · ')
    assert 'rein' in st['action_text']
    # Wechselzeit: 1 Einlage (5 min) + Düse (10 min)
    assert st['start'] == r['steps'][0]['end'] + timedelta(seconds=300 + 600)


def test_weight_zero_shows_but_does_not_bundle():
    items = [item(i, [HF, STD][i % 2], res=('ABCDEF'[i],)) for i in range(4)]
    with_w = run([Item(**x.__dict__) for x in items], cfg(nozzle_weight=0.0, nozzle_change_s=0))
    without = run([Item(**{**x.__dict__, 'nozzle': None}) for x in items], cfg(nozzle_change_s=0))
    assert with_w['order'] == without['order']
    assert with_w['totals']['nozzle_changes'] == sum(1 for st in with_w['steps'] if st['nozzle_change']) > 0


def test_neutral_without_nozzles():
    rnd = random.Random(7)
    items = [Item(id=f'P{i}', label=f'P{i}', duration_s=rnd.choice([600, 3600, 7200]),
                  resources=rnd.sample('ABCDEF', rnd.choice([1, 2, 3])), grams={}, priority='normal')
             for i in range(8)]
    absences = [{'name': 'Nacht', 'days': list(range(7)), 'start': time(23, 0), 'end': time(6, 0)}]
    base = run([Item(**x.__dict__) for x in items], Config(now=NOW, absences=absences, mode='nacht'))
    for nz, t, w in [(HF, 600, 3.0), (None, 0, 0.0), (STD, 1200, 10.0)]:
        r = run([Item(**x.__dict__) for x in items],
                Config(now=NOW, absences=absences, mode='nacht', nozzle=nz, nozzle_change_s=t, nozzle_weight=w))
        assert r['order'] == base['order'] and r['cost'] == base['cost']
        assert [s['start'] for s in r['steps']] == [s['start'] for s in base['steps']]
        assert [s['action_text'] for s in r['steps']] == [s['action_text'] for s in base['steps']]
        assert r['totals']['nozzle_changes'] == 0
        # Jeder Schritt druckt mit der eingebauten Düse (unbekannt → None), gewechselt wird nie
        assert all(s['nozzle'] == nz and s['nozzle_change'] is None for s in r['steps'])


def test_small_cases_match_brute_force():
    for seed in range(40):
        rnd = random.Random(seed)
        n = rnd.choice([3, 4, 5])
        items = [Item(id=f'P{i}', label=f'P{i}', duration_s=3600, resources=rnd.sample('ABCDEF', rnd.choice([1, 2])),
                      grams={}, nozzle=rnd.choice([HF, STD, None, OPEN]),
                      priority=rnd.choice(['normal'] * 4 + ['hoch'])) for i in range(n)]
        c = cfg(nozzle=rnd.choice([HF, STD, None]))
        p = Problem(items, ['A', None, None, None], c)
        from utils.planner import optimize
        _, best = optimize(p)
        _, exact = brute_force(Problem(items, ['A', None, None, None], c))
        assert best <= exact + 1e-6, f'Seed {seed}: {best} > {exact}'


def test_bundles_at_most_number_of_distinct_nozzles():
    for seed in range(20):
        rnd = random.Random(seed)
        kinds = [HF, STD, ('0.6', 'standard')][:rnd.choice([2, 3])]
        items = [item(i, rnd.choice(kinds)) for i in range(rnd.choice([4, 6, 8]))]
        r = run(items, cfg(nozzle=rnd.choice(kinds)))
        used = {x.nozzle for x in items}
        assert r['totals']['nozzle_changes'] <= len(used), f'Seed {seed}'


def test_deterministic_and_stable():
    items = [item(i, [HF, STD, None][i % 3], res=(rnd_res,)) for i, rnd_res in zip(range(9), 'ABCABCDEF')]
    r1 = run([Item(**x.__dict__) for x in items], cfg())
    r2 = run([Item(**x.__dict__) for x in items], cfg())
    assert r1['order'] == r2['order'] and r1['cost'] == r2['cost']
    r3 = run([Item(**x.__dict__) for x in items], cfg(), base_order=r1['order'])
    assert r3['order'] == r1['order']


def test_copies_with_different_nozzle_are_not_interchangeable():
    # gleiche Spulen, Dauer, Priorität – nur die Düse unterscheidet: der Cache darf sie nicht gleichsetzen
    p = Problem([item(0, HF), item(1, STD)], ['A', None, None, None], cfg())
    assert p.cls[0] != p.cls[1]
    assert p.cost([0, 1]) != p.cost([1, 0])
    # ohne Gewicht und Zeit bleiben sie austauschbar (wie ohne Düse)
    p0 = Problem([item(0, HF), item(1, STD)], ['A', None, None, None], cfg(nozzle_weight=0, nozzle_change_s=0))
    assert p0.cls[0] == p0.cls[1]


def test_spool_comeback_reason_names_nozzle_difference():
    # D muss für P1 raus und kommt für P2 wieder. P2 vorzuziehen spart eine Einlage, kostet aber einen
    # Düsenwechsel mehr (Standard → HF → Standard) – der Vergleich muss das nennen, sonst bleibt unklar, warum
    items = [item(0, STD, res=('A', 'B', 'C', 'D')), item(1, STD, res=('A', 'B', 'C', 'E')),
             item(2, HF, res=('A', 'B', 'C', 'D'))]
    r = run(items, cfg(), initial=('A', 'B', 'C', 'D'), base_order=['P0', 'P1', 'P2'])
    assert r['order'] == ['P0', 'P1', 'P2']
    whys = [a['why'] for st in r['steps'] for a in st['actions'] if a.get('why')]
    assert any('spart 1 Wechsel' in w and 'kostet aber einen Düsenwechsel mehr' in w for w in whys), whys
    # Gewicht 0 (Düse beeinflusst die Entscheidung nicht → nicht nennen): test_weight_and_time_zero_keep_the_order


def test_reason_for_pinned_step_does_not_compare():
    # Der Wechsel-Schritt selbst ist fixiert – „vorziehen“ ginge nicht, also kein Vergleich (früher stand hier
    # u. U. „das wäre sogar besser, die Suche hat es nicht gefunden“)
    items = [item(0, STD), item(1, HF), item(2, STD, pin=2)]
    r = run(items, cfg(), base_order=['P0', 'P1', 'P2'])
    st = r['steps'][2]
    assert st['id'] == 'P2' and st['nozzle_change']
    why = st['nozzle_change']['why']
    assert why.endswith('(Schritt 3 ist fixiert)') and 'stattdessen' not in why, why


def test_reason_names_pinned_plate_that_would_move():
    # Schritt 5 (HF) vor Schritt 4 zu ziehen, verschöbe die fixierte Plate in Schritt 4 – kein Vergleich, sondern
    # der Hinweis auf sie; Schritt 3 lässt sich ohne Fixierung vergleichen
    items = [item(0, HF), item(1, STD), item(2, HF), item(3, STD, pin=3), item(4, HF)]
    r = run(items, cfg(nozzle=HF, nozzle_weight=0.1), base_order=['P0', 'P1', 'P2', 'P3', 'P4'])
    assert r['order'] == ['P0', 'P1', 'P2', 'P3', 'P4']
    why = {st['id']: (st['nozzle_change'] or {}).get('why') for st in r['steps']}
    assert why['P4'].endswith('(Schritt 4 ist fixiert)') and 'stattdessen' not in why['P4'], why['P4']
    assert why['P3'].endswith('(Schritt 4 ist fixiert)'), why['P3']
    assert 'Schritt 3 stattdessen vor Schritt 2' in why['P2'], why['P2']


def test_reason_with_weight_zero_says_bundling_is_off():
    items = [item(i, [STD, HF][i % 2]) for i in range(4)]
    r = run(items, cfg(nozzle_weight=0, nozzle_change_s=0), base_order=['P0', 'P1', 'P2', 'P3'])
    whys = [st['nozzle_change']['why'] for st in r['steps'] if st['nozzle_change']]
    assert len(whys) == 3
    # ab dem zweiten Wechsel war die Düse schon mal drin – statt „spart einen Düsenwechsel“ der Hinweis
    assert all('spart' not in w and 'stattdessen' not in w for w in whys), whys
    assert all('nach Düse gebündelt wird nicht' in w for w in whys[1:]), whys
