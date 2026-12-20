"""Düsen-Schlüssel: Normalisierung, Vergleich, Beschriftung."""
from utils.nozzle import (as_key, compatible, flow_from_flag3, flow_from_type_code, norm_diameter, nozzle_key, nozzle_label,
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
    # wie Bambu Studio: X1C ('HX01') und A2L ('HA00') haben nur Standard; H2C hängt den Durchmesser an
    assert flow_from_type_code('HX01') == 'standard' and flow_from_type_code('HA00') == 'standard'
    assert flow_from_type_code('HS01-0.4') == 'standard' and flow_from_type_code('HH01-0.6') == 'high_flow'
    assert flow_from_type_code(' hh01 ') == 'high_flow'
    # kein Düsen-Code (Material, Werkzeug wie der Cutter, unbekannte Flussart)
    for unknown in ('hardened_steel', 'stainless_steel', '', None, 'HS', 'CS01', 'HT01', 'HB01', 'HSXX'):
        assert flow_from_type_code(unknown) is None


def test_flow_from_flag3():
    """P1/A1: Bits 10–12 von flag3 – 0 = Bambu-Hotend (Standard), 1 = E3D High Flow (wie Bambu Studio)."""
    assert flow_from_flag3(31) == 'standard' and flow_from_flag3(671) == 'standard'     # A1, P1P (ha-bambulab)
    assert flow_from_flag3(1 << 10) == 'high_flow' and flow_from_flag3((1 << 10) | 671) == 'high_flow'
    assert flow_from_flag3(2 << 10) is None
    for bad in (None, '31', True, 1.5):
        assert flow_from_flag3(bad) is None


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
