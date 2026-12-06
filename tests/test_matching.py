"""Zuordnung Filament ↔ Spoolman-Spule, Farbabstand, Ersatzspule, Spoolman-Client."""
import itertools
import json
import os
import random

import pytest

from tests.conftest import FIXTURES
from utils.colors import ciede2000, delta_e, norm_hex
from utils.plan_match import (BIG, find_replacement, hungarian, match_filaments, optimal_assignment,
                              parse_locations)
from utils.spoolman import _spool_to_dict, spool_snapshot


@pytest.fixture(scope='module')
def spools():
    """Echte Antwort einer Spoolman-0.22.1-Testinstanz (tests/demo/seed_spoolman.py)."""
    with open(os.path.join(FIXTURES, 'spoolman_0_22_1_spools.json'), encoding='utf-8') as f:
        return [_spool_to_dict(s) for s in json.load(f)]


def by_loc(spools, loc):
    return next(s for s in spools if s['location'] == loc)


def test_spoolman_fields(spools):
    s = by_loc(spools, '1')
    assert s['material'] == 'PLA' and s['color_hex'] == 'C12E1F'
    assert s['remaining_weight'] == 820 and s['used_weight'] == 180 and s['initial_weight'] == 1000
    assert s['filament_id'] and s['vendor'] == 'Bambu Lab' and s['filament_name'] == 'PLA Basic Rot'
    multi = by_loc(spools, '30')
    assert multi['multi_color_hexes'] == ['C0C0C0', 'D4AF37'] and multi['colors'] == ['C0C0C0', 'D4AF37']
    snap = spool_snapshot(s)
    assert {'filament_name', 'vendor', 'material', 'color_hex', 'remaining_weight', 'used_weight',
            'initial_weight', 'at'} <= set(snap)


def test_ciede2000_reference_values():
    # Referenzpaare aus Sharma, Wu, Dalal (2005), Tabelle 1
    assert ciede2000((50, 2.6772, -79.7751), (50, 0, -82.7485)) == pytest.approx(2.0425, abs=1e-4)
    assert ciede2000((50, -1.3802, -84.2814), (50, 0, -82.7485)) == pytest.approx(1.0000, abs=1e-4)
    assert ciede2000((50, 2.5, 0), (73, 25, -18)) == pytest.approx(27.1492, abs=1e-4)
    assert ciede2000((2.0776, 0.0795, -1.135), (0.9033, -0.0636, -0.5514)) == pytest.approx(0.9082, abs=1e-4)
    assert delta_e('FF0000', 'FF0000') == 0
    assert norm_hex('#ffaa00ff') == 'FFAA00'


def test_parse_locations():
    assert parse_locations('/11+1+49_fuchs.gcode.3mf') == ['11', '1', '49']
    assert parse_locations('benchy.gcode.3mf') == []
    assert parse_locations('5_teil_v2.3mf') == ['5']
    assert parse_locations('teil_5+6.3mf') == []


def test_wrong_number_order_is_matched_by_color(spools):
    """Dateiname nennt 1+5+11, die Slicer-Filamente sind aber Weiß, Rot, Schwarz."""
    fils = [{'key': 'a', 'material': 'PLA', 'color': 'F2F2F2'},
            {'key': 'b', 'material': 'PLA', 'color': 'C02A20'},
            {'key': 'c', 'material': 'PLA', 'color': '1C1C1C'}]
    res = match_filaments(fils, spools, ['1', '5', '11'], sure=10, unsure=25)
    assert res['a']['location'] == '11' and res['b']['location'] == '1' and res['c']['location'] == '5'
    assert all(r['state'] == 'auto_sicher' for r in res.values())


def test_material_must_match(spools):
    fils = [{'key': 'w', 'material': 'PLA', 'color': 'F5F5F5'}, {'key': 'p', 'material': 'PETG', 'color': '2060C0'}]
    res = match_filaments(fils, spools, ['12', '11'], sure=10, unsure=25)
    assert res['p']['location'] == '12' and res['w']['location'] == '11'


def test_unsure_color_is_marked(spools):
    """Orange-hell zu Ort 4 (Orange): Material passt, Farbe nur ungefähr → auto_unsicher."""
    res = match_filaments([{'key': 'x', 'material': 'PLA', 'color': 'FFB870'}], spools, ['4'], sure=10, unsure=25)
    assert res['x']['state'] == 'auto_unsicher' and res['x']['location'] == '4'
    assert res['x']['delta_e'] > 10


def test_without_numbers_only_suggestions(spools):
    res = match_filaments([{'key': 'o', 'material': 'PLA', 'color': 'F28C28'}], spools, [], sure=10, unsure=25)
    r = res['o']
    assert r['state'] == 'vorschlag' and r['spool_id'] is None
    assert 1 <= len(r['suggestions']) <= 3
    assert r['suggestions'][0]['location'] == '4'
    # nichts Passendes → keine
    res2 = match_filaments([{'key': 'n', 'material': 'ASA', 'color': 'F28C28'}], spools, [], sure=10, unsure=25)
    assert res2['n']['state'] == 'keine' and res2['n']['suggestions'] == []


def test_suggestions_max_three(spools):
    res = match_filaments([{'key': 'k', 'material': 'PLA', 'color': '202020'}], spools, [], sure=10, unsure=80)
    assert len(res['k']['suggestions']) == 3


def test_more_filaments_than_locations_reuses_sure_spool(spools):
    fils = [{'key': 1, 'material': 'PLA', 'color': 'C12E1F'}, {'key': 2, 'material': 'PLA', 'color': 'C22F20'}]
    res = match_filaments(fils, spools, ['1'], sure=10, unsure=25)
    assert res[1]['location'] == '1' and res[2]['location'] == '1'


def test_hungarian_matches_brute_force():
    rnd = random.Random(7)
    for _ in range(200):
        n, m = rnd.randint(1, 5), rnd.randint(1, 6)
        cost = [[rnd.choice([rnd.uniform(0, 60), BIG]) for _ in range(m)] for _ in range(n)]
        got = optimal_assignment(cost)
        # Brute Force: maximal viele erlaubte Zuordnungen, dann minimale Summe
        best = None
        cols = list(range(m)) + [-1] * n
        for perm in set(itertools.permutations(cols, n)):
            if any(j >= 0 and list(perm).count(j) > 1 for j in perm):
                continue
            if any(j >= 0 and cost[i][j] >= BIG for i, j in enumerate(perm)):
                continue
            key = (-sum(1 for j in perm if j >= 0), sum(cost[i][j] for i, j in enumerate(perm) if j >= 0))
            if best is None or key < best:
                best = key
        gk = (-sum(1 for j in got if j >= 0), sum(cost[i][j] for i, j in enumerate(got) if j >= 0))
        assert gk[0] == best[0] and gk[1] == pytest.approx(best[1])
    assert hungarian([[1, 2], [2, 1]]) == [0, 1]


def test_replacement_prefers_same_filament(spools):
    gelb = by_loc(spools, '2')   # 40 g Rest
    rep = find_replacement(gelb, 100, spools)
    assert rep['location'] == '27' and rep['filament_id'] == gelb['filament_id']
    # nicht genug Rest irgendwo → None
    assert find_replacement(gelb, 5000, spools) is None
    # ohne gleiches Filament: gleiches Material + nahe Farbe
    schwarz = by_loc(spools, '49')
    rep2 = find_replacement(schwarz, 200, spools)
    assert rep2['location'] == '5'


def test_material_variant_after_plus_counts_as_base_material():
    """SOF-108: Spoolman "PLA+WOOD" = PLA (so melden AMS und Slicer PLA Wood); "PLA-CF" bleibt eigenes Material."""
    from utils.plan_match import material_key, material_variant
    assert material_key('PLA+WOOD') == material_key('PLA') == material_key('PLA+') == 'PLA'
    assert material_key('PLA-CF') != material_key('PLA')
    assert material_variant('PLA+WOOD') == 'wood' and material_variant('PLA') == ''
    wood = [{'id': 64, 'location': '64', 'material': 'PLA+WOOD', 'colors': ['918669'], 'remaining_weight': 800}]
    res = match_filaments([{'key': 'w', 'material': 'PLA', 'color': '918669'}], wood, ['64'], sure=10, unsure=25)
    assert res['w']['state'] == 'auto_sicher' and res['w']['location'] == '64'
