"""Düsen-Schlüssel: Normalisierung, Vergleich, Beschriftung."""
from utils.nozzle import (as_key, compatible, flow_from_type_code, norm_diameter, nozzle_key, nozzle_label,
                          plate_nozzle_key)


def test_diameter_from_text_and_number_is_the_same():
    assert norm_diameter('0.40') == norm_diameter(0.4) == norm_diameter(' 0.4 ') == '0.4'
    assert norm_diameter('0.6') == '0.6'
    for bad in (None, '', 'abc', 0, -1, 12):
        assert norm_diameter(bad) is None


def test_key_and_json_roundtrip():
    assert nozzle_key('0.40', 'high_flow') == ('0.4', 'high_flow')
    assert nozzle_key(0.4, 'quatsch') == ('0.4', None)
    assert nozzle_key(None, 'standard') is None
    assert as_key(['0.4', 'standard']) == ('0.4', 'standard')        # aus JSON zurück
    assert as_key({'diameter': 0.4, 'flow': None}) == ('0.4', None)
    assert as_key('0.4') is None and as_key(None) is None


def test_plate_nozzle_key():
    assert plate_nozzle_key([{'diameter': '0.4', 'flow': 'high_flow'}]) == ('0.4', 'high_flow')
    assert plate_nozzle_key([]) is None and plate_nozzle_key(None) is None
    # zwei gleiche Düsen (H2D) sind eine, zwei verschiedene gelten als „ohne Angabe“
    same = [{'diameter': '0.4', 'flow': 'standard'}, {'diameter': '0.40', 'flow': 'standard'}]
    assert plate_nozzle_key(same) == ('0.4', 'standard')
    assert plate_nozzle_key([{'diameter': '0.4', 'flow': 'standard'}, {'diameter': '0.6', 'flow': 'standard'}]) is None


def test_flow_from_type_code():
    assert flow_from_type_code('HS01') == 'standard'
    assert flow_from_type_code('HH01') == 'high_flow'
    assert flow_from_type_code('HE00') == 'high_flow'
    assert flow_from_type_code('HU05') == 'high_flow'
    for unknown in ('hardened_steel', 'stainless_steel', '', None, 'HX01', 'HS'):
        assert flow_from_type_code(unknown) is None


def test_compatible():
    hf, std, open_ = ('0.4', 'high_flow'), ('0.4', 'standard'), ('0.4', None)
    assert compatible(hf, hf) and not compatible(hf, std)
    assert compatible(open_, hf) and compatible(std, open_)          # ohne Flussart zählt nur der Durchmesser
    assert not compatible(open_, ('0.6', None))
    assert compatible(None, hf) and compatible(std, None) and compatible(None, None)


def test_label():
    assert nozzle_label(('0.4', 'high_flow')) == '0.4 HF'
    assert nozzle_label(('0.4', 'standard')) == '0.4'
    assert nozzle_label(('0.4', 'standard'), long=True) == '0.4 Standard'
    assert nozzle_label(('0.4', 'high_flow'), long=True) == '0.4 HF'
    assert nozzle_label(('0.6', None), long=True) == '0.6'
    assert nozzle_label(None) == 'unbekannt'
