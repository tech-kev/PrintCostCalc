"""MQTT-Auswertung ohne Netzwerk: Felder, Merge, Zuordnung, Statusübergänge.

Beispiel-Reports: tests/fixtures/bambu_reports_pybambu.json – Auszug aus den Mock-Daten von
ha-bambulab/pybambu (MIT), nur die ausgewerteten Felder.
"""
import copy
import json
import os

import pytest

from tests.conftest import FIXTURES
from utils.bambu_mqtt import (extract_ams, extract_job, match_subtask, merge_report, normalize_name,
                              plate_from_gcode_file, transition)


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
    assert transition({'key': k, 'state': 'FINISH'}, job('FINISH', 'benchy')) == 'finish'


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
