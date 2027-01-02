"""MQTT-Auswertung ohne Netzwerk: Felder, Merge, Zuordnung, Statusübergänge.

Beispiel-Reports: tests/fixtures/bambu_reports_pybambu.json – Auszug aus den Mock-Daten von
ha-bambulab/pybambu (MIT), nur die ausgewerteten Felder.
"""
import copy
import re
import json
import os

import pytest

from tests.conftest import FIXTURES
from utils.bambu_mqtt import (extract_ams, extract_job, extract_nozzle, match_subtask, merge_report,
                              normalize_name, plate_from_gcode_file, transition)


@pytest.fixture(scope='module')
def reports():
    with open(os.path.join(FIXTURES, 'bambu_reports_pybambu.json'), encoding='utf-8') as f:
        return json.load(f)


def test_extract_job_p2s(reports):
    job = extract_job(copy.deepcopy(reports['MOCK-P2S']))
    assert job['gcode_state'] == 'RUNNING'
    assert job['subtask_name'] == 'Rear Dry Pod AMS 2 PRO'      # Leerzeichen am Ende entfernt
    assert job['gcode_file'] == '/data/Metadata/plate_1.gcode'
    assert job['plate_index'] == 1
    assert job['mc_percent'] == 64 and job['mc_remaining_time'] == 62


def test_extract_ams_p2s(reports):
    ams = extract_ams(copy.deepcopy(reports['MOCK-P2S']))
    assert [(a['slot'], a['empty'], a['material'], a['color'], a['tray_info_idx']) for a in ams] == [
        (0, False, 'PLA', 'FFFFFF', 'GFA01'), (1, False, 'PLA', '000000', 'GFA01'),
        (2, False, 'PLA', '000000', 'GFL99'), (3, False, 'PETG', 'FFFFFF', 'GFG99')]


def test_extract_ams_multi_unit_and_no_ams(reports):
    x1 = extract_ams(copy.deepcopy(reports['MOCK-X1CMULTIAMS']))
    assert len(x1) == 4 and all(not a['empty'] for a in x1)
    assert extract_ams(copy.deepcopy(reports['MOCK-P1PNOAMS'])) is None
    assert extract_job(reports['MOCK-P1PNOAMS'])['plate_index'] is None


def test_merge_incremental_reports(reports):
    state = copy.deepcopy(reports['MOCK-P2S'])
    merge_report(state, {'print': {'mc_percent': 70, 'command': 'push_status'}})
    assert state['print']['gcode_state'] == 'RUNNING' and state['print']['mc_percent'] == 70
    # einzelnes Tray ändert sich, die anderen bleiben
    merge_report(state, {'print': {'ams': {'ams': [{'id': '0', 'tray': [
        {'id': '2', 'tray_type': 'PETG', 'tray_color': 'FF0000FF'}]}]}}})
    ams = extract_ams(state)
    assert ams[2]['material'] == 'PETG' and ams[2]['color'] == 'FF0000'
    assert ams[0]['material'] == 'PLA' and ams[3]['material'] == 'PETG'
    # Slot 2 wird leer (tray_exist_bits)
    merge_report(state, {'print': {'ams': {'tray_exist_bits': 'b'}}})
    ams = extract_ams(state)
    assert ams[2]['empty'] and ams[2]['material'] == '' and not ams[1]['empty']
    # Druck endet
    merge_report(state, {'print': {'gcode_state': 'FINISH', 'mc_percent': 100}})
    assert extract_job(state)['gcode_state'] == 'FINISH'
    assert extract_job(state)['subtask_name'] == 'Rear Dry Pod AMS 2 PRO'


def _nozzle_state(info=None, **legacy):
    p = dict(legacy)
    if info is not None:
        p['device'] = {'nozzle': {'exist': 1, 'info': info}}
    return {'print': p}


def test_extract_nozzle_p2s(reports):
    """P2S: Liste unter device.nozzle.info, Typcode mit Flussart (zweites Zeichen)."""
    assert extract_nozzle(copy.deepcopy(reports['MOCK-P2S'])) == {'diameter': '0.4', 'flow': 'standard', 'type': 'HS01'}
    assert extract_nozzle(_nozzle_state([{'id': 0, 'diameter': 0.4, 'type': 'HH01'}])) == {
        'diameter': '0.4', 'flow': 'high_flow', 'type': 'HH01'}
    # Durchmesser als Text, andere Größe; Düse 0 hat Vorrang vor weiteren Einträgen
    assert extract_nozzle(_nozzle_state([{'id': 1, 'diameter': '0.4', 'type': 'HS01'},
                                         {'id': 0, 'diameter': '0.60', 'type': 'HH05'}])) == {
        'diameter': '0.6', 'flow': 'high_flow', 'type': 'HH05'}


def test_extract_nozzle_older_printers(reports):
    """Ältere Modelle wie Bambu Studio: X1C meldet 'HX01' (nur Standard), A1/P1P nur das Material – die Flussart
    steht dort in flag3 (Bits 10–12: 0 = Bambu-Hotend, 1 = E3D High Flow). Ohne flag3 bleibt sie offen."""
    assert extract_nozzle(copy.deepcopy(reports['MOCK-X1CMULTIAMS'])) == {
        'diameter': '0.4', 'flow': 'standard', 'type': 'HX01'}
    for name in ('MOCK-A1', 'MOCK-P1PNOAMS'):
        assert extract_nozzle(copy.deepcopy(reports[name])) == {
            'diameter': '0.4', 'flow': 'standard', 'type': 'stainless_steel'}
    e3d = _nozzle_state(nozzle_diameter='0.4', nozzle_type='hardened_steel')
    e3d['print']['flag3'] = (1 << 10) | 671
    assert extract_nozzle(e3d)['flow'] == 'high_flow'
    # alte X1C-Firmware: device.nozzle.info ist eine Zahl, keine Liste → alte Felder
    old = {'print': {'device': {'nozzle': {'0': {'info': 8, 'temp': 23}, 'info': 69}},
                     'nozzle_diameter': '0.6', 'nozzle_type': 'hardened_steel'}}
    assert extract_nozzle(old) == {'diameter': '0.6', 'flow': None, 'type': 'hardened_steel'}
    # flag3 gilt nur für die alten Felder; ein Typcode hat Vorrang (P2S meldet beides)
    p2s = _nozzle_state(nozzle_diameter='0.4', nozzle_type='HH01')
    p2s['print']['flag3'] = 0
    assert extract_nozzle(p2s)['flow'] == 'high_flow'
    # H2C: Typcode mit angehängtem Durchmesser
    assert extract_nozzle(_nozzle_state(nozzle_diameter='0.4', nozzle_type='HS01-0.4'))['flow'] == 'standard'
    # beim P2S steht der Typcode auch im alten Feld
    assert extract_nozzle(_nozzle_state(nozzle_diameter='0.4', nozzle_type='HH01'))['flow'] == 'high_flow'


@pytest.mark.parametrize('state', [
    {}, {'print': {}}, {'print': {'device': {}}}, {'print': {'device': {'nozzle': None}}},
    _nozzle_state([]), _nozzle_state([{'id': 0, 'diameter': 0, 'type': 'HS01'}]),
    _nozzle_state([{'id': 0, 'type': 'HS01'}]), _nozzle_state(['kaputt']),
    _nozzle_state(nozzle_diameter='', nozzle_type='HS01'), _nozzle_state(nozzle_diameter='abc'),
    _nozzle_state(nozzle_type='hardened_steel'),
])
def test_extract_nozzle_without_usable_diameter(state):
    assert extract_nozzle(state) is None


def test_extract_nozzle_falls_back_to_legacy_fields_and_survives_missing_type():
    # Liste ohne brauchbaren Durchmesser (Düse gerade draußen) → alte Felder, falls vorhanden
    state = _nozzle_state([{'id': 0, 'diameter': 0}], nozzle_diameter='0.4', nozzle_type='HS01')
    assert extract_nozzle(state) == {'diameter': '0.4', 'flow': 'standard', 'type': 'HS01'}
    assert extract_nozzle(_nozzle_state([{'id': 0, 'diameter': 0.4}])) == {'diameter': '0.4', 'flow': None, 'type': ''}
    assert extract_nozzle(_nozzle_state([{'id': 0, 'diameter': 0.4, 'type': None}]))['type'] == ''


def test_merge_incremental_nozzle_reports(reports):
    """Der Drucker meldet nur das geänderte Feld – Durchmesser und Typ werden je Düse (id) zusammengeführt."""
    state = copy.deepcopy(reports['MOCK-P2S'])
    merge_report(state, {'print': {'device': {'nozzle': {'info': [{'id': 0, 'type': 'HH01'}]}}}})
    assert extract_nozzle(state) == {'diameter': '0.4', 'flow': 'high_flow', 'type': 'HH01'}
    merge_report(state, {'print': {'device': {'nozzle': {'info': [{'id': 0, 'diameter': 0.6}]}}}})
    assert extract_nozzle(state) == {'diameter': '0.6', 'flow': 'high_flow', 'type': 'HH01'}
    merge_report(state, {'print': {'mc_percent': 70}})
    assert extract_nozzle(state)['diameter'] == '0.6'


def test_merge_without_tray_exist_bits_uses_metadata():
    state = {}
    merge_report(state, {'print': {'ams': {'ams': [{'id': '0', 'tray': [
        {'id': '0', 'tray_type': 'PLA', 'tray_color': '00FF00FF', 'tray_info_idx': 'GFA00'},
        {'id': '1'}, {'id': '2', 'tray_type': '', 'tray_info_idx': ''}, {'id': '3', 'tray_type': 'Empty'}]}]}}})
    assert [a['empty'] for a in extract_ams(state)] == [False, True, True, True]


@pytest.mark.parametrize('name', [
    'fuchs', 'fuchs.3mf', 'fuchs.gcode.3mf', '/sdcard/fuchs.gcode.3mf', 'Fuchs ', 'fuchs_plate_2', 'fuchs plate 2',
])
def test_normalize_variants(name):
    assert normalize_name(name) == 'fuchs'


def test_match_subtask():
    cands = [(1, '/11+5+1_fuchs.gcode.3mf', [1, 2], True), (2, '/benchy.gcode.3mf', [1], True),
             (3, '/benchy.gcode.3mf', [1], False)]
    assert match_subtask('11+5+1_fuchs', '/data/Metadata/plate_2.gcode', cands) == (1, 2, '')
    assert match_subtask('11+5+1_fuchs.gcode.3mf', '', cands)[:2] == (1, None)
    assert match_subtask('11+5+1_fuchs_plate_1', '', cands) == (1, 1, '')
    assert match_subtask('benchy.3mf', '', cands) == (2, 1, '')      # aktive Datei bevorzugt
    fid, plate, reason = match_subtask('unbekannt', '/data/Metadata/plate_1.gcode', cands)
    assert fid is None and 'keine Datei' in reason
    assert match_subtask('11+5+1_fuchs', '/data/Metadata/plate_7.gcode', cands)[1] is None
    assert plate_from_gcode_file('Metadata/plate_12.gcode') == 12


def test_match_subtask_aliases_gcode_file_and_duration():
    cands = [(1, '/64_MW-RectangularPod.gcode.3mf', [1], True, ['vase4', 'Plate 1']),
             (2, '/68_Shoe_Rack.gcode.3mf', [1, 2], True, [])]
    # Drucker meldet den Projektnamen aus der 3MF statt des Dateinamens
    assert match_subtask('vase4', '/data/Metadata/plate_1.gcode', cands) == (1, 1, '')
    # Dateiname nur im gcode_file
    assert match_subtask('irgendwas', '/sdcard/68_Shoe_Rack.gcode.3mf', cands)[0] == 2
    # Notlösung über die Dauer: eindeutige Datei im Plan
    durations = [(1, 1, 35820), (2, 1, 17220), (2, 2, 17220)]
    assert match_subtask('fremd', '/data/Metadata/plate_1.gcode', cands, remaining_s=35760, durations=durations) == \
        (1, 1, 'über die Druckdauer zugeordnet')
    assert match_subtask('fremd', '/data/Metadata/plate_2.gcode', cands, remaining_s=17200, durations=durations)[:2] == (2, 2)
    # mehrdeutig (zwei Dateien gleich lang) → nicht zuordnen
    fid, _, reason = match_subtask('fremd', '', cands, remaining_s=1000, durations=[(1, 1, 1000), (2, 1, 1010)])
    assert fid is None and 'keine Datei' in reason
    assert match_subtask('fremd', '', cands, remaining_s=5000, durations=durations)[0] is None


def test_match_subtask_same_project_name_in_several_files():
    """Je Plate eine Datei, alle mit demselben Projektnamen: die Datei mit der gemeldeten Plate nehmen."""
    name = 'Tennis Racket Wall Mount with TPU Pads (NO AMS)'
    cands = [(5, '/25_tennisschlaegerhalter.gcode.3mf', [1], True, [name]),
             (4, '/23_TPU_Tennisschlaeger.gcode.3mf', [2], True, [name])]
    assert match_subtask(name, '/data/Metadata/plate_2.gcode', cands) == (4, 2, '')
    assert match_subtask(name, '/data/Metadata/plate_1.gcode', cands) == (5, 1, '')
    # Name nur bei der falschen Datei gelernt → über die Dauer der gemeldeten Plate
    cands = [(5, '/25_tennisschlaegerhalter.gcode.3mf', [1], True, [name]),
             (4, '/23_TPU_Tennisschlaeger.gcode.3mf', [2], True, [])]
    durations = [(5, 1, 3660), (4, 2, 2880)]
    assert match_subtask(name, '/data/Metadata/plate_2.gcode', cands, remaining_s=2900, durations=durations) == \
        (4, 2, 'über die Druckdauer zugeordnet')
    # ohne passende Dauer bleibt es bei der Meldung "nicht geslicet"
    assert match_subtask(name, '/data/Metadata/plate_2.gcode', cands) == (5, None, 'Plate 2 ist in der Datei nicht geslicet')


def test_match_subtask_same_project_several_files_with_plate_1():
    """Gleiches Bambu-Projekt, mehrere Dateien mit Plate 1: nur Plates im Plan, dann die Dauer; ohne Dauer nicht raten."""
    name = 'Platform 9 3/4 Station Clock - Harry Potter Clock'
    cands = [(7, '/58_wallmount.gcode.3mf', [1], True, [name]),
             (6, '/58+10+3_clock.gcode.3mf', [1, 2], True, [name]),
             (5, '/10_zeiger.gcode.3mf', [1], True, [name])]
    gfile = '/data/Metadata/plate_1.gcode'
    # 58_wallmount schon gedruckt (nicht im Plan), clock 1h10, zeiger 40min
    durations = [(6, 1, 4200), (6, 2, 3000), (5, 1, 2400)]
    assert match_subtask(name, gfile, cands, remaining_s=4180, durations=durations)[:2] == (6, 1)
    assert match_subtask(name, gfile, cands, remaining_s=2390, durations=durations)[:2] == (5, 1)
    fid, plate, reason = match_subtask(name, gfile, cands, durations=durations)
    assert fid is None and 'mehrere Dateien' in reason
    # nur noch eine im Plan → eindeutig, auch ohne Dauer
    assert match_subtask(name, gfile, cands, durations=[(6, 1, 4200)])[:2] == (6, 1)


def test_extract_names_from_3mf():
    from tests.fixtures.make_3mf import single
    import zipfile
    from io import BytesIO
    base = single()
    buf = BytesIO()
    with zipfile.ZipFile(BytesIO(base)) as src, zipfile.ZipFile(buf, 'w') as zf:
        for item in src.infolist():
            zf.writestr(item, src.read(item.filename))
        zf.writestr('3D/3dmodel.model', '<?xml version="1.0"?><model><metadata name="Title">vase4</metadata>'
                                        '<metadata name="Designer">x</metadata><resources/></model>')
        zf.writestr('Metadata/model_settings.config',
                    '<config><object id="2">\n<metadata key="name" value="vase4.stl"/>\n<metadata key="extruder" value="1"/>'
                    '</object><plate><metadata key="plater_id" value="1"/><metadata key="plater_name" value="Pod &amp; Deckel"/>'
                    '</plate></config>')
    from utils.parser import _parse_3mf
    assert _parse_3mf(buf.getvalue())['names'] == ['vase4', 'Pod & Deckel']


def test_transitions():
    k = ['fuchs', '/data/Metadata/plate_1.gcode']
    job = lambda st, name='fuchs': {'gcode_state': st, 'subtask_name': name, 'gcode_file': k[1]}  # noqa: E731
    assert transition(None, job('RUNNING')) == 'start'
    assert transition(None, job('FINISH')) is None          # alter Druck beim ersten Kontakt
    assert transition({'key': k, 'state': 'PREPARE'}, job('RUNNING')) == 'start'
    assert transition({'key': k, 'state': 'RUNNING'}, job('RUNNING')) is None
    assert transition({'key': k, 'state': 'PAUSE'}, job('RUNNING')) is None
    assert transition({'key': k, 'state': 'RUNNING'}, job('PAUSE')) is None
    assert transition({'key': k, 'state': 'RUNNING'}, job('FINISH')) == 'finish'
    assert transition({'key': k, 'state': 'FINISH'}, job('FINISH')) is None
    assert transition({'key': k, 'state': 'RUNNING'}, job('FAILED')) == 'failed'
    assert transition({'key': k, 'state': 'RUNNING'}, job('IDLE')) == 'failed'
    assert transition({'key': k, 'state': 'FINISH'}, job('RUNNING', 'benchy')) == 'start'
    # Druck lief komplett, während keine Verbindung bestand
    assert transition({'key': k, 'state': 'FINISH'}, job('FINISH', 'benchy'), fresh=True) == 'finish'
    # Bei bestehender Verbindung: neuer Name, aber noch das Ende des vorigen Drucks
    assert transition({'key': k, 'state': 'FINISH'}, job('FINISH', 'benchy')) is None
    assert transition({'key': k, 'state': 'FAILED'}, job('FAILED', 'benchy')) is None
    # Ende mit geleertem gcode_file gehört trotzdem zum laufenden Druck
    assert transition({'key': k, 'state': 'RUNNING'}, dict(job('FINISH'), gcode_file='')) == 'finish'


# ── Mit Datenbank: Ereignisse setzen Plate-Status ────────────────────────

@pytest.fixture
def plan_db(app_ctx, monkeypatch):
    import utils.spoolman as sm
    from models import (PlanFile, PlanPlate, PlanPlateFilament, PlanPrintEvent, PlanProject, PlanQueueEntry,
                        PrinterFile, Settings, WorkerState, db)
    from tests.fixtures.make_3mf import make_3mf
    from utils.parser import _parse_3mf
    from utils.plan_store import ingest_parse_result
    with open(os.path.join(FIXTURES, 'spoolman_0_22_1_spools.json'), encoding='utf-8') as f:
        raw = json.load(f)
    sm.clear_cache()
    monkeypatch.setattr(sm, 'get_spools', lambda url, include_archived=False: [sm._spool_to_dict(s) for s in raw])
    for model in (PlanPrintEvent, PlanQueueEntry, PlanPlateFilament, PlanPlate, PlanFile, PlanProject, PrinterFile):
        model.query.delete()
    st = db.session.get(WorkerState, 1)
    if st:
        st.printer_state = {}
    s = Settings.query.first() or Settings()
    s.spoolman_url = 'http://spoolman.test'
    db.session.add(s)
    db.session.commit()
    pf = PrinterFile(filename='/11+5+1_fuchs.gcode.3mf', preview_images=[])
    db.session.add(pf)
    db.session.commit()
    plates = [{'index': i, 'prediction': 600, 'weight': 5, 'filaments': [
        {'id': 1, 'type': 'PLA', 'color': '#F5F5F5', 'used_g': 5, 'used_m': 1}]} for i in (1, 2)]
    plan_file = ingest_parse_result(pf, _parse_3mf(make_3mf(plates)))
    yield plan_file
    sm.clear_cache()


@pytest.mark.parametrize('old_end', ['FINISH', 'FAILED'])
def test_new_job_name_before_prepare_is_no_finish(plan_db, flask_app, old_end):
    """Wie am 02.01.2027: Name des neuen Drucks kommt, während Status und Plate noch vom vorigen stammen."""
    from models import PlanPrintEvent, db
    from utils.bambu_mqtt import MqttService
    svc = MqttService(flask_app, write_interval=0)
    svc.handle_report({'print': {'gcode_state': 'RUNNING', 'subtask_name': 'Ultimate Bug catcher',
                                 'gcode_file': '/data/Metadata/plate_1.gcode'}})
    svc.handle_report({'print': {'gcode_state': old_end, 'mc_percent': 100}})
    svc.handle_report({'print': {'subtask_name': '11+5+1_fuchs'}})
    svc.handle_report({'print': {'gcode_state': 'PREPARE', 'mc_percent': 0}})
    svc.handle_report({'print': {'gcode_file': '/data/Metadata/plate_2.gcode'}})
    svc.handle_report({'print': {'gcode_state': 'RUNNING'}})
    p1, p2 = plan_db.plates
    db.session.refresh(p1)
    db.session.refresh(p2)
    assert (p1.status, p1.printed_count, p1.scrap_count) == ('offen', 0, 0)
    assert p2.status == 'druckt'
    assert [e.kind for e in PlanPrintEvent.query.filter(PlanPrintEvent.plate_id.isnot(None))] == ['start']


def test_finish_while_disconnected_counts_once(plan_db, flask_app):
    """Druck lief komplett ohne Verbindung: erst der vollständige Bericht danach zählt, und nur einmal."""
    from models import db
    from utils.bambu_mqtt import MqttService
    svc = MqttService(flask_app)
    svc.tracker = {'key': ['anderer', '/data/Metadata/plate_1.gcode'], 'state': 'FINISH', 'plate_id': None}
    svc.handle_report({'print': {'wifi_signal': '-38dBm'}})     # Teilbericht vor der pushall-Antwort
    full = {'print': {'gcode_state': 'FINISH', 'subtask_name': '11+5+1_fuchs',
                      'gcode_file': '/data/Metadata/plate_2.gcode'}}
    svc.handle_report(full)
    svc.handle_report(full)
    p1, p2 = plan_db.plates
    db.session.refresh(p2)
    assert p2.status == 'gedruckt' and p2.printed_count == 1 and p1.status == 'offen'


def test_partial_report_after_reconnect_decides_nothing(plan_db, flask_app):
    """Nach einer Neuverbindung kommt zuerst nur der neue Name: noch kein Ende – der volle Bericht entscheidet."""
    from models import db
    from utils.bambu_mqtt import MqttService
    p2 = plan_db.plates[1]
    for final, status in (('PREPARE', 'offen'), ('FINISH', 'gedruckt')):
        svc = MqttService(flask_app)
        svc.state = {'print': {'gcode_state': 'FINISH', 'subtask_name': 'anderer', 'gcode_file': '/data/Metadata/plate_2.gcode'}}
        svc.tracker = {'key': ['anderer', '/data/Metadata/plate_2.gcode'], 'state': 'FINISH', 'plate_id': None}
        svc.handle_report({'print': {'subtask_name': '11+5+1_fuchs'}})
        db.session.refresh(p2)
        assert p2.status == 'offen'
        svc.handle_report({'print': {'gcode_state': final, 'subtask_name': '11+5+1_fuchs',
                                     'gcode_file': '/data/Metadata/plate_2.gcode'}})
        db.session.refresh(p2)
        assert p2.status == status


def test_service_handles_reports(plan_db, flask_app):
    from models import PlanPrintEvent, WorkerState, db
    from utils.bambu_mqtt import MqttService
    svc = MqttService(flask_app)
    base = {'print': {'gcode_state': 'RUNNING', 'subtask_name': '11+5+1_fuchs',
                      'gcode_file': '/data/Metadata/plate_2.gcode', 'mc_percent': 1, 'mc_remaining_time': 10,
                      'ams': {'tray_exist_bits': '3', 'ams': [{'id': '0', 'tray': [
                          {'id': '0', 'tray_type': 'PLA', 'tray_color': 'F5F5F5FF', 'tray_info_idx': 'GFA00'},
                          {'id': '1', 'tray_type': 'PLA', 'tray_color': '1A1A1AFF', 'tray_info_idx': 'GFA00'}]}]}}}
    svc.handle_report(base)
    p2 = plan_db.plates[1]
    db.session.refresh(p2)
    assert p2.status == 'druckt' and p2.started_at
    assert p2.filaments[0].snapshot_start['location'] == '11'
    st = db.session.get(WorkerState, 1)
    db.session.refresh(st)
    assert st.printer_state['job']['plan_plate_id'] == p2.id
    assert [a['empty'] for a in st.printer_state['ams_slots']] == [False, False, True, True]

    svc.handle_report({'print': {'mc_percent': 50}})           # inkrementell, kein Übergang
    svc.handle_report({'print': {'gcode_state': 'FINISH', 'mc_percent': 100}})
    db.session.refresh(p2)
    assert p2.status == 'gedruckt' and p2.printed_at
    assert not plan_db.archived                                # Plate 1 noch offen

    # Plate 1: Start + Abbruch → abgebrochen, bleibt planbar
    svc.handle_report({'print': {'gcode_state': 'RUNNING', 'gcode_file': '/data/Metadata/plate_1.gcode'}})
    svc.handle_report({'print': {'gcode_state': 'FAILED'}})
    p1 = plan_db.plates[0]
    db.session.refresh(p1)
    assert p1.status == 'abgebrochen'

    # erneut drucken → fertig → alle gedruckt; Datei bleibt sichtbar (Filter "Gedruckt"), kein Auto-Archiv
    svc.handle_report({'print': {'gcode_state': 'RUNNING'}})
    svc.handle_report({'print': {'gcode_state': 'FINISH'}})
    db.session.refresh(plan_db)
    assert p1.status == 'gedruckt' and not plan_db.archived and plan_db.on_printer

    # nicht zuordenbarer Druck wird protokolliert
    svc.handle_report({'print': {'gcode_state': 'RUNNING', 'subtask_name': 'fremder_druck',
                                 'gcode_file': '/data/Metadata/plate_1.gcode'}})
    ev = PlanPrintEvent.query.filter_by(kind='unmatched').first()
    assert ev and ev.subtask_name == 'fremder_druck'
    kinds = [e.kind for e in PlanPrintEvent.query.order_by(PlanPrintEvent.id)]
    assert kinds == ['start', 'finish', 'start', 'failed', 'start', 'finish', 'unmatched']


def test_tracker_survives_restart(plan_db, flask_app):
    """Nach einem Neustart löst ein bereits verarbeitetes FINISH nichts erneut aus."""
    from models import PlanPrintEvent
    from utils.bambu_mqtt import MqttService
    svc = MqttService(flask_app)
    rep = {'print': {'gcode_state': 'RUNNING', 'subtask_name': '11+5+1_fuchs',
                     'gcode_file': '/data/Metadata/plate_1.gcode'}}
    svc.handle_report(rep)
    svc.handle_report({'print': {'gcode_state': 'FINISH'}})
    n = PlanPrintEvent.query.count()
    svc2 = MqttService(flask_app)
    svc2.tracker = svc2._load_tracker()
    svc2.handle_report({'print': {'gcode_state': 'FINISH', 'subtask_name': '11+5+1_fuchs',
                                  'gcode_file': '/data/Metadata/plate_1.gcode'}})
    assert PlanPrintEvent.query.count() == n


def _run(svc, **p):
    svc.handle_report({'print': p})


def test_alias_from_3mf_and_learning(plan_db, flask_app):
    """Drucker meldet den Projektnamen; Zuordnung über Namen aus der 3MF, sonst über Dauer + Lernen."""
    from models import PlanPlate, PlanPrintEvent, PrinterFile, db
    from tests.fixtures.make_3mf import make_3mf
    from utils.bambu_mqtt import MqttService
    from utils.parser import _parse_3mf
    from utils.plan_store import ingest_parse_result, queue_add
    pod = PrinterFile(filename='/64_MW-RectangularPod.gcode.3mf', preview_images=[])
    db.session.add(pod)
    db.session.commit()
    data = make_3mf([{'index': 1, 'prediction': 35820, 'weight': 90, 'filaments': [
        {'id': 1, 'type': 'PLA', 'color': '#B0A080', 'used_g': 90, 'used_m': 30}]}],
        extra={'3D/3dmodel.model': '<model><metadata name="Title">vase4</metadata></model>'})
    pod_file = ingest_parse_result(pod, _parse_3mf(data))
    db.session.commit()
    svc = MqttService(flask_app)
    _run(svc, gcode_state='RUNNING', subtask_name='vase4', gcode_file='/data/Metadata/plate_1.gcode',
         mc_percent=0, mc_remaining_time=597)
    plate = pod_file.plates[0]
    db.session.refresh(plate)
    assert plate.status == 'druckt'

    # Ohne Namen in der 3MF: über die Dauer (Plate steht im Plan) – Name wird gelernt, Ende passt dann
    svc2 = MqttService(flask_app)
    fuchs1 = plan_db.plates[0]
    queue_add([fuchs1.id])
    plate.status = 'offen'
    db.session.commit()
    _run(svc2, gcode_state='RUNNING', subtask_name='Fuchs Projekt', gcode_file='/data/Metadata/plate_1.gcode',
         mc_percent=0, mc_remaining_time=10)
    db.session.refresh(fuchs1)
    assert fuchs1.status == 'druckt'
    assert 'Fuchs Projekt' in plan_db.name_aliases['learned']
    _run(svc2, gcode_state='FINISH', mc_percent=100, mc_remaining_time=0)
    db.session.refresh(fuchs1)
    assert fuchs1.printed_count == 1
    assert 'über die Druckdauer' in PlanPrintEvent.query.filter_by(kind='start').order_by(PlanPrintEvent.id.desc()).first().message


def test_finish_falls_back_to_single_printing_plate(plan_db, flask_app):
    from models import PlanPrintEvent, db
    from utils.bambu_mqtt import apply_event
    p = plan_db.plates[1]
    p.status = 'druckt'
    db.session.commit()
    assert apply_event('finish', {'subtask_name': 'ganz anders', 'gcode_file': ''}) == p.id
    db.session.refresh(p)
    assert p.printed_count == 1 and 'ganz anders' in plan_db.name_aliases['learned']
    assert not PlanPrintEvent.query.filter_by(kind='unmatched').count()


def test_manual_assignment_learns_name(plan_db, flask_app, client):
    from models import PlanPrintEvent, User, db
    from utils.bambu_mqtt import MqttService
    from werkzeug.security import generate_password_hash
    if not User.query.filter_by(username='mqtt').first():
        db.session.add(User(username='mqtt', password_hash=generate_password_hash('pw123456'), is_admin=True))
        db.session.commit()
    client.post('/login', data={'username': 'mqtt', 'password': 'pw123456'})
    svc = MqttService(flask_app)
    _run(svc, gcode_state='RUNNING', subtask_name='vase4', gcode_file='/data/Metadata/plate_2.gcode')
    ev = PlanPrintEvent.query.filter_by(kind='unmatched').one()
    cands = client.get(f'/api/plan/events/{ev.id}/candidates').get_json()
    p2 = plan_db.plates[1]
    assert p2.id in [c['id'] for c in cands['plates']]
    r = client.post(f'/api/plan/events/{ev.id}/assign', json={'plate_id': p2.id})
    assert r.get_json()['plate_status'] == 'druckt'
    db.session.refresh(ev)
    assert ev.dismissed and 'vase4' in plan_db.name_aliases['learned']
    # Worker übernimmt die laufende Plate nachträglich, Ende wird über den gelernten Namen erkannt
    svc.write_interval = 0
    _run(svc, mc_percent=10)
    assert svc.tracker['plate_id'] == p2.id
    _run(svc, gcode_state='FINISH', mc_percent=100)
    db.session.refresh(p2)
    assert p2.printed_count == 1


def test_running_unmatched_print_is_adopted_once_it_matches(plan_db, flask_app):
    """Druck läuft schon, war beim Start nicht zuordenbar (oder vor einem Neustart) → sobald er passt,
    wird er nachträglich als Start übernommen und der Hinweis ausgeblendet."""
    from models import PlanPrintEvent, db
    from utils.bambu_mqtt import MqttService
    from utils.plan_store import learn_alias
    svc = MqttService(flask_app)
    svc.write_interval = 0
    job = {'print': {'gcode_state': 'RUNNING', 'subtask_name': 'Projektname aus 3MF',
                     'gcode_file': '/data/Metadata/plate_2.gcode', 'mc_percent': 20, 'mc_remaining_time': 8}}
    svc.handle_report(job)
    p2 = plan_db.plates[1]
    db.session.refresh(p2)
    assert p2.status == 'offen' and PlanPrintEvent.query.filter_by(kind='unmatched', dismissed=False).count() == 1
    learn_alias(plan_db, 'Projektname aus 3MF')       # z. B. nach dem Update passt der Name jetzt
    db.session.commit()
    svc.handle_report({'print': {'mc_percent': 21}})
    db.session.refresh(p2)
    assert p2.status == 'druckt' and svc.tracker['plate_id'] == p2.id
    assert PlanPrintEvent.query.filter_by(kind='unmatched', dismissed=False).count() == 0
    from models import WorkerState
    db.session.get(WorkerState, 1).printer_state = {}
    p2.status = 'offen'
    db.session.commit()


def test_unmatched_print_belongs_to_plate_marked_as_printing(plan_db, flask_app):
    """Unbekannter Auftragsname, aber eine Plate wurde von Hand als "druckt" markiert → das ist sie:
    Hinweis "nicht zuordenbar" weg, Name gemerkt."""
    from models import PlanPrintEvent, WorkerState, db
    from utils.bambu_mqtt import MqttService
    from utils.plan_store import set_plate_status
    svc = MqttService(flask_app)
    svc.write_interval = 0
    svc.handle_report({'print': {'gcode_state': 'RUNNING', 'subtask_name': 'soporte drones FPV Skadis',
                                 'gcode_file': '/data/Metadata/plate_1.gcode', 'mc_percent': 0, 'mc_remaining_time': 36}})
    assert PlanPrintEvent.query.filter_by(kind='unmatched', dismissed=False).count() == 1
    p1 = plan_db.plates[0]
    set_plate_status(p1, 'druckt')                  # "Gestartet" am Handy
    db.session.commit()
    svc.handle_report({'print': {'mc_percent': 23}})
    assert svc.tracker['plate_id'] == p1.id
    assert PlanPrintEvent.query.filter_by(kind='unmatched', dismissed=False).count() == 0
    db.session.refresh(plan_db)
    assert 'soporte drones FPV Skadis' in (plan_db.name_aliases or {}).get('learned', [])
    db.session.get(WorkerState, 1).printer_state = {}
    p1.status = 'offen'
    db.session.commit()


def test_unmatched_hint_disappears_when_same_job_is_matched_later(plan_db, flask_app):
    """Erste Meldung beim Start ohne Restzeit/Plate → "nicht zuordenbar"; kurz darauf vollständig und über
    die Dauer zugeordnet → der Hinweis verschwindet."""
    from models import PlanPrintEvent, WorkerState, db
    from utils.bambu_mqtt import MqttService
    from models import PlanQueueEntry
    from utils.plan_store import queue_add, resolve_unmatched_events
    queue_add([plan_db.plates[0].id])                 # Dauer-Zuordnung nur für Plates im Plan
    svc = MqttService(flask_app)
    svc.write_interval = 0
    svc.handle_report({'print': {'gcode_state': 'RUNNING', 'subtask_name': 'soporte drones FPV Skadis',
                                 'gcode_file': '', 'mc_percent': 0, 'mc_remaining_time': 0}})
    assert PlanPrintEvent.query.filter_by(kind='unmatched', dismissed=False).count() == 1
    svc.handle_report({'print': {'gcode_file': '/data/Metadata/plate_1.gcode', 'mc_remaining_time': 10}})
    p1 = plan_db.plates[0]
    db.session.refresh(p1)
    assert p1.status == 'druckt'
    resolve_unmatched_events()
    assert PlanPrintEvent.query.filter_by(kind='unmatched', dismissed=False).count() == 0
    db.session.get(WorkerState, 1).printer_state = {}
    p1.status = 'offen'
    PlanQueueEntry.query.delete()
    db.session.commit()


def test_print_start_never_assigns_spools(plan_db, flask_app):
    """Spulen ordnet allein der Nutzer zu: Druckstart per MQTT ordnet keinen Slot zu – auch nicht, wenn
    Material und Farbe zur geplanten Spule passen. Festgehalten wird nur der Stand laut Zuordnung (ams_start)."""
    from models import PlanAmsSlot, PlanQueueEntry, WorkerState, db
    from utils.bambu_mqtt import MqttService
    from utils.plan_store import queue_add
    p2 = plan_db.plates[1]
    queue_add([p2.id])
    e = PlanQueueEntry.query.filter_by(plate_id=p2.id).first()
    e.snapshot = {'ams_after': ['spool:7', None, None, None]}     # Spule 7 = Weiß (Ort 11)
    PlanAmsSlot.query.update({'mqtt_spool_id': None, 'mqtt_fp': None})
    db.session.commit()
    svc = MqttService(flask_app)
    svc.handle_report({'print': {'gcode_state': 'RUNNING', 'subtask_name': '11+5+1_fuchs',
                                 'gcode_file': '/data/Metadata/plate_2.gcode', 'mc_percent': 1, 'mc_remaining_time': 10,
                                 'ams': {'tray_exist_bits': '1', 'ams': [{'id': '0', 'tray': [
                                     {'id': '0', 'tray_type': 'PLA', 'tray_color': 'F5F5F5FF', 'tray_info_idx': 'GFA00'}]}]}}})
    db.session.refresh(p2)
    db.session.refresh(e)
    assert p2.status == 'druckt'
    assert PlanAmsSlot.query.filter_by(slot=0).first().mqtt_spool_id is None
    assert e.snapshot['ams_start'] == ['unknown:0', None, None, None]
    db.session.get(WorkerState, 1).printer_state = {}
    p2.status = 'offen'
    PlanQueueEntry.query.delete()
    db.session.commit()


def test_print_start_keeps_manual_ams_assignment(plan_db, flask_app):
    """Slot von Hand Spule 8 zugeordnet, der gemerkte Schritt sagt Spule 7 (gleiches Material): beim Druckstart
    bleibt 8 – die Zuordnung ist fest, bis der Drucker den Slot leer meldet (Spule entnommen)."""
    from models import PlanAmsSlot, PlanQueueEntry, WorkerState, db
    from utils.bambu_mqtt import MqttService
    from utils.plan_store import assign_mqtt_slot, clear_stale_mqtt_assignments, queue_add
    tray = {'slot': 0, 'material': 'PLA', 'color': '#F5F5F5', 'tray_info_idx': 'GFA00'}
    p2 = plan_db.plates[1]
    queue_add([p2.id])
    e = PlanQueueEntry.query.filter_by(plate_id=p2.id).first()
    e.snapshot = {'ams_after': ['spool:7', None, None, None]}
    PlanAmsSlot.query.update({'mqtt_spool_id': None, 'mqtt_fp': None})
    db.session.commit()
    svc = MqttService(flask_app)
    report = {'print': {'ams': {'tray_exist_bits': '1', 'ams': [{'id': '0', 'tray': [
        {'id': '0', 'tray_type': 'PLA', 'tray_color': 'F5F5F5FF', 'tray_info_idx': 'GFA00'}]}]}}}
    svc.handle_report(report)
    tray = next(t for t in db.session.get(WorkerState, 1).printer_state['ams_slots'] if t.get('slot') == 0)
    assign_mqtt_slot(0, 8, tray)
    db.session.commit()
    svc.handle_report({'print': {'gcode_state': 'RUNNING', 'subtask_name': '11+5+1_fuchs',
                                 'gcode_file': '/data/Metadata/plate_2.gcode', 'mc_percent': 1, 'mc_remaining_time': 10,
                                 **report['print']}})
    db.session.refresh(p2)
    assert p2.status == 'druckt'
    assert PlanAmsSlot.query.filter_by(slot=0).first().mqtt_spool_id == 8
    # Drucker meldet im Slot etwas anderes (z. B. Farbe am Drucker umgestellt) → Zuordnung bleibt
    svc.handle_report({'print': {'ams': {'tray_exist_bits': '1', 'ams': [{'id': '0', 'tray': [
        {'id': '0', 'tray_type': 'PLA', 'tray_color': '1A1A1AFF', 'tray_info_idx': 'GFL99'}]}]}}})
    assert PlanAmsSlot.query.filter_by(slot=0).first().mqtt_spool_id == 8
    # Drucker meldet den Slot leer → Zuordnung fällt weg
    clear_stale_mqtt_assignments([{'slot': 0, 'empty': True}])
    assert PlanAmsSlot.query.filter_by(slot=0).first().mqtt_spool_id is None
    db.session.get(WorkerState, 1).printer_state = {}
    p2.status = 'offen'
    PlanQueueEntry.query.delete()
    PlanAmsSlot.query.update({'mqtt_spool_id': None, 'mqtt_fp': None})
    db.session.commit()


def _printer_state():
    from models import WorkerState, db
    st = db.session.get(WorkerState, 1)
    db.session.refresh(st)
    return dict(st.printer_state or {})


def test_service_stores_nozzle_and_stamp(plan_db, flask_app):
    """Eingebaute Düse landet in printer_state['nozzle']; der Stempel ändert sich nur bei einer anderen Düse."""
    from utils.bambu_mqtt import MqttService
    svc = MqttService(flask_app, write_interval=3600)       # nichts wird nur wegen des Intervalls geschrieben
    svc.handle_report({'print': {'gcode_state': 'IDLE', 'nozzle_diameter': '0.4', 'nozzle_type': 'HS01',
                                 'device': {'nozzle': {'exist': 1, 'info': [{'id': 0, 'diameter': 0.4, 'type': 'HS01'}]}}}})
    ps = _printer_state()
    assert ps['nozzle'] == {'diameter': '0.4', 'flow': 'standard', 'type': 'HS01'}
    stamp = ps['nozzle_stamp']
    assert stamp

    # gleiche Düse, anderer Fortschritt → kein neuer Stempel (und wegen des Intervalls gar kein Schreiben)
    svc.handle_report({'print': {'mc_percent': 5}})
    assert _printer_state()['nozzle_stamp'] == stamp

    # andere Düse eingebaut → sofort geschrieben, trotz Intervall
    svc.handle_report({'print': {'device': {'nozzle': {'info': [{'id': 0, 'type': 'HH01'}]}}, 'nozzle_type': 'HH01'}})
    ps = _printer_state()
    assert ps['nozzle'] == {'diameter': '0.4', 'flow': 'high_flow', 'type': 'HH01'}
    stamp2 = ps['nozzle_stamp']
    assert stamp2 != stamp

    # Düse gerade draußen (kein brauchbarer Durchmesser) → letzter Wert bleibt, auch beim nächsten Schreiben
    svc.handle_report({'print': {'device': {'nozzle': {'info': [{'id': 0, 'diameter': 0}]}}, 'nozzle_diameter': ''}})
    svc.write_interval = 0
    svc.handle_report({'print': {'mc_percent': 6}})
    ps = _printer_state()
    assert ps['nozzle'] == {'diameter': '0.4', 'flow': 'high_flow', 'type': 'HH01'} and ps['nozzle_stamp'] == stamp2

    # wieder eingesetzt, jetzt 0.6 Standard
    svc.handle_report({'print': {'device': {'nozzle': {'info': [{'id': 0, 'diameter': 0.6, 'type': 'HS01'}]}}}})
    ps = _printer_state()
    assert ps['nozzle'] == {'diameter': '0.6', 'flow': 'standard', 'type': 'HS01'} and ps['nozzle_stamp'] != stamp2
    stamp3 = ps['nozzle_stamp']

    # Neustart des Workers mit derselben Düse → Stempel bleibt (sonst lüden alle Planer-Seiten neu)
    svc2 = MqttService(flask_app)
    svc2.handle_report({'print': {'gcode_state': 'IDLE', 'nozzle_diameter': '0.6', 'nozzle_type': 'HS01'}})
    ps = _printer_state()
    assert ps['nozzle']['diameter'] == '0.6' and ps['nozzle_stamp'] == stamp3


def test_service_without_nozzle_report_writes_no_nozzle(plan_db, flask_app):
    from utils.bambu_mqtt import MqttService
    svc = MqttService(flask_app)
    svc.handle_report({'print': {'gcode_state': 'IDLE', 'mc_percent': 0}})
    ps = _printer_state()
    assert 'nozzle' not in ps and 'nozzle_stamp' not in ps


def test_nozzle_in_plan_header_and_page_stamp(plan_db, flask_app, client):
    """Eingebaute Düse steht im Kopf der Druckplanung (nur bei bestehender Verbindung); ein Düsenwechsel
    ändert den Fingerabdruck der Seiten, damit sie neu laden."""
    from models import Settings, User, db
    from utils.bambu_mqtt import MqttService
    from utils.worker import get_state
    from werkzeug.security import generate_password_hash
    if not User.query.filter_by(username='mqtt').first():
        db.session.add(User(username='mqtt', password_hash=generate_password_hash('pw123456'), is_admin=True))
        db.session.commit()
    client.post('/login', data={'username': 'mqtt', 'password': 'pw123456'})
    s = Settings.query.first()
    st = get_state()
    before = (s.mqtt_enabled, st.mqtt_status)

    def report(payload):
        # Der Dienst schreibt in einer eigenen DB-Session (wie im Worker-Prozess) → hier neu laden
        svc.handle_report(payload)
        db.session.expire_all()
    try:
        s.mqtt_enabled, st.mqtt_status = True, 'verbunden'
        db.session.commit()
        html = client.get('/plan/planner').get_data(as_text=True)
        assert 'data-printer-nozzle' not in html                      # Drucker hat noch nichts gemeldet
        svc = MqttService(flask_app)
        report({'print': {'device': {'nozzle': {'info': [{'id': 0, 'diameter': 0.4, 'type': 'HH01'}]}}}})
        stamp = client.get('/api/plan/status').get_json()['stamp']
        for url in ('/plan', '/plan/planner'):
            html = client.get(url).get_data(as_text=True)
            assert 'data-printer-nozzle><i class="bi bi-funnel"></i> Düse 0.4 HF</span>' in html, url
        report({'print': {'device': {'nozzle': {'info': [{'id': 0, 'type': 'HS01'}]}}}})
        assert client.get('/api/plan/status').get_json()['stamp'] != stamp
        assert 'Düse 0.4 Standard</span>' in client.get('/plan/planner').get_data(as_text=True)
        # Drucker ohne Flussart: nur der Durchmesser, mit Hinweis im Tooltip
        report({'print': {'device': {'nozzle': {'info': [{'id': 0, 'type': 'HT01'}]}}}})
        html = client.get('/plan/planner').get_data(as_text=True)
        assert 'Düse 0.4</span>' in html and 'Flussart nicht gemeldet' in html
        # Verbindung weg → keine (möglicherweise veraltete) Düse im Kopf
        st = get_state()
        st.mqtt_status = 'getrennt'
        db.session.commit()
        html = client.get('/plan/planner').get_data(as_text=True)
        assert 'data-printer-nozzle' not in html
        # … der Planer rechnet aber mit der zuletzt gemeldeten – das steht gekennzeichnet im Kopf
        assert re.search(r'data-assumed-nozzle><i class="bi bi-funnel"></i> Düse 0.4\s*<span[^>]*>\(zuletzt gemeldet\)', html)
        assert 'zuletzt gemeldet' in client.get('/plan/jetzt').get_data(as_text=True)
        assert 'data-assumed-nozzle' not in client.get('/plan').get_data(as_text=True)     # Ordner: ohne Planer
    finally:
        s = Settings.query.first()
        st = get_state()
        s.mqtt_enabled, st.mqtt_status = before
        st.printer_state = {}
        db.session.commit()
