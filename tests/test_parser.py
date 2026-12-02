"""Parser: Plates aus slice_info.config.

Es liegen keine echten Bambu-Dateien in tests/fixtures – die 3MFs werden minimal
nachgebaut (tests/fixtures/make_3mf.py). Liegen echte *.gcode.3mf in tests/fixtures,
werden sie zusätzlich geprüft.
"""
import base64
import glob
import os

import pytest

from tests.conftest import FIXTURES
from tests.fixtures.make_3mf import make_3mf, png
from utils.parser import _parse_3mf


def test_single_color():
    data = make_3mf([{'index': 1, 'prediction': 3723, 'weight': 22.41,
                      'filaments': [{'id': 1, 'type': 'PLA', 'color': '#FFFFFF', 'used_g': 22.41, 'used_m': 7.38,
                                     'tray_info_idx': 'GFA00'}]}])
    r = _parse_3mf(data)
    # alte Rückgabewerte bleiben kompatibel
    assert r['printing_time_hours'] == 1 and r['printing_time_minutes'] == 2
    assert r['filament_weight_grams'] == 22.41
    assert r['filament_type'] == 'PLA'
    assert len(r['preview_images']) == 1 and r['preview_image_base64']
    # neu: Plates
    assert len(r['plates']) == 1
    p = r['plates'][0]
    assert p['index'] == 1 and p['print_seconds'] == 3723 and p['weight_g'] == 22.41
    assert p['filaments'] == [{'slicer_id': 1, 'material': 'PLA', 'color': 'FFFFFF', 'used_g': 22.41,
                               'used_m': 7.38, 'tray_info_idx': 'GFA00'}]


def test_multicolor_plate():
    data = make_3mf([{'index': 1, 'prediction': 7200, 'weight': 50,
                      'filaments': [{'id': 1, 'type': 'PLA', 'color': '#FF0000', 'used_g': 30},
                                    {'id': 3, 'type': 'PETG', 'color': '#00ff00', 'used_g': 20}]}])
    p = _parse_3mf(data)['plates'][0]
    assert [(f['slicer_id'], f['material'], f['color'], f['used_g']) for f in p['filaments']] == [
        (1, 'PLA', 'FF0000', 30.0), (3, 'PETG', '00FF00', 20.0)]
    assert p['filaments'][0]['tray_info_idx'] == ''


def test_multiple_plates_only_sliced_and_preview_by_index():
    """Nur geslicte Plates (prediction > 0); Vorschau über den Plate-Index, nicht die Reihenfolge."""
    colors = {2: (255, 0, 0), 4: (0, 0, 255)}
    data = make_3mf([
        {'index': 4, 'prediction': 600, 'weight': 5, 'filaments': [{'id': 1, 'type': 'PLA', 'color': '#0000FF', 'used_g': 5}]},
        {'index': 1, 'prediction': 0, 'weight': 0, 'filaments': []},
        {'index': 2, 'prediction': 1200, 'weight': 9, 'filaments': [{'id': 2, 'type': 'PLA', 'color': '#FF0000', 'used_g': 9}]},
    ], png_for=colors)
    r = _parse_3mf(data)
    assert [p['index'] for p in r['plates']] == [2, 4]
    by_index = {p['index']: p for p in r['plates']}
    assert base64.b64decode(by_index[2]['preview_image']) == png(colors[2])
    assert base64.b64decode(by_index[4]['preview_image']) == png(colors[4])
    # Gesamtwerte (Altverhalten) summieren nur geslicte Plates
    assert r['filament_weight_grams'] == 14
    assert r['printing_time_minutes'] == 30


def test_project_settings_filaments_are_not_per_plate():
    """project_settings enthält 4 Filamente – die Plate nutzt laut slice_info nur eins."""
    data = make_3mf([{'index': 1, 'prediction': 100, 'weight': 3,
                      'filaments': [{'id': 2, 'type': 'PLA', 'color': '#00FF00', 'used_g': 3}]}])
    p = _parse_3mf(data)['plates'][0]
    assert len(p['filaments']) == 1 and p['filaments'][0]['slicer_id'] == 2


def test_missing_preview_and_weight_fallback():
    data = make_3mf([{'index': 3, 'prediction': 100, 'weight': 0,
                      'filaments': [{'id': 1, 'type': 'PLA', 'color': '#123456', 'used_g': 1.5},
                                    {'id': 2, 'type': 'PLA', 'color': '#654321', 'used_g': 2.5}]}], png_for={})
    p = _parse_3mf(data)['plates'][0]
    assert p['preview_image'] is None
    assert p['weight_g'] == 4.0


def test_broken_file_does_not_crash():
    r = _parse_3mf(b'kein zip')
    assert r['plates'] == []


REAL = sorted(glob.glob(os.path.join(FIXTURES, '*.gcode.3mf')))


@pytest.mark.skipif(not REAL, reason='keine echten *.gcode.3mf in tests/fixtures (siehe README)')
@pytest.mark.parametrize('path', REAL)
def test_real_files(path):
    with open(path, 'rb') as f:
        r = _parse_3mf(f.read())
    assert r['plates'], 'mindestens eine geslicte Plate'
    for p in r['plates']:
        assert p['print_seconds'] > 0
        assert all(f['material'] for f in p['filaments'])
