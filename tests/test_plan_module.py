"""Druckplanung: Übernahme aus dem Sync, Zuordnung, Status, Plan und Seiten (Flask-Testclient)."""
import json
import os

import pytest
from werkzeug.security import generate_password_hash

from tests.conftest import FIXTURES
from tests.fixtures.make_3mf import make_3mf
from utils.parser import _parse_3mf


@pytest.fixture(scope='module')
def spool_list():
    from utils.spoolman import _spool_to_dict
    with open(os.path.join(FIXTURES, 'spoolman_0_22_1_spools.json'), encoding='utf-8') as f:
        return [_spool_to_dict(s) for s in json.load(f)]


@pytest.fixture(autouse=True)
def fake_spoolman(monkeypatch, spool_list):
    """Spoolman wird nur gelesen – im Test liefert get_spools die aufgezeichnete Antwort."""
    import utils.spoolman as sm
    sm.clear_cache()
    monkeypatch.setattr(sm, 'get_spools', lambda url: [dict(s) for s in spool_list])
    yield
    sm.clear_cache()


@pytest.fixture
def setup_db(app_ctx):
    from models import (PlanFile, PlanPlate, PlanPlateFilament, PlanProject, PlanQueueEntry, PrinterFile,
                        Settings, User, db)
    for model in (PlanQueueEntry, PlanPlateFilament, PlanPlate, PlanFile, PlanProject, PrinterFile):
        model.query.delete()
    if not User.query.filter_by(username='admin').first():
        db.session.add(User(username='admin', password_hash=generate_password_hash('test1234'), is_admin=True))
    s = Settings.query.first() or Settings()
    s.spoolman_url = 'http://spoolman.test'
    db.session.add(s)
    db.session.commit()
    return db


def add_file(name, plates):
    from models import PrinterFile, db
    from utils.plan_store import ingest_parse_result
    pf = PrinterFile(filename='/' + name, preview_images=[])
    db.session.add(pf)
    db.session.commit()
    return ingest_parse_result(pf, _parse_3mf(make_3mf(plates)))


def fil(i, color, g=10, mat='PLA'):
    return {'id': i, 'type': mat, 'color': color, 'used_g': g, 'used_m': 1}


def test_ingest_and_auto_match(setup_db):
    pf = add_file('11+5+1_fuchs.gcode.3mf', [
        {'index': 1, 'prediction': 3600, 'weight': 30, 'filaments': [fil(1, '#1C1C1C'), fil(2, '#C02A20'), fil(3, '#F2F2F2')]},
        {'index': 2, 'prediction': 600, 'weight': 5, 'filaments': [fil(2, '#C02A20', 5)]}])
    assert [p.plate_index for p in pf.plates] == [1, 2]
    p1 = pf.plates[0]
    locs = {f.slicer_filament_id: (f.spool_location, f.match_state) for f in p1.filaments}
    assert locs == {1: ('5', 'auto_sicher'), 2: ('1', 'auto_sicher'), 3: ('11', 'auto_sicher')}
    snap = p1.filaments[0].snapshot_assign
    assert snap['location'] == '5' and snap['remaining_weight'] == 900 and snap['material'] == 'PLA'


def test_reingest_keeps_status_and_manual(setup_db, spool_list):
    from models import db
    from utils.plan_store import assign_spool, ingest_parse_result, set_plate_status
    plates = [{'index': 1, 'prediction': 100, 'weight': 1, 'filaments': [fil(1, '#F28C28')]}]
    pf = add_file('benchy.gcode.3mf', plates)
    f = pf.plates[0].filaments[0]
    assert f.match_state == 'vorschlag' and f.suggestions[0]['location'] == '4'
    assign_spool(f, next(s for s in spool_list if s['location'] == '4'))
    set_plate_status(pf.plates[0], 'abgebrochen')
    db.session.commit()
    ingest_parse_result(pf.printer_file, _parse_3mf(make_3mf(plates)))
    f = pf.plates[0].filaments[0]
    assert f.match_state == 'manuell' and f.spool_location == '4' and f.snapshot_assign
    assert pf.plates[0].status == 'abgebrochen'


def test_mark_presence(setup_db):
    from utils.plan_store import mark_presence
    a = add_file('a.gcode.3mf', [{'index': 1, 'prediction': 1, 'weight': 1, 'filaments': [fil(1, '#000000')]}])
    b = add_file('b.gcode.3mf', [{'index': 1, 'prediction': 1, 'weight': 1, 'filaments': [fil(1, '#000000')]}])
    mark_presence(['/a.gcode.3mf'])
    assert a.on_printer and not b.on_printer


def test_all_printed_archives_file(setup_db):
    from utils.plan_store import set_plate_status
    pf = add_file('zwei.gcode.3mf', [{'index': 1, 'prediction': 1, 'weight': 1, 'filaments': [fil(1, '#000000')]},
                                     {'index': 2, 'prediction': 1, 'weight': 1, 'filaments': [fil(1, '#000000')]}])
    set_plate_status(pf.plates[0], 'gedruckt')
    assert not pf.archived
    set_plate_status(pf.plates[1], 'gedruckt')
    assert pf.archived and pf.plates[1].printed_at


def login(client):
    r = client.post('/login', data={'username': 'admin', 'password': 'test1234'})
    assert r.status_code == 302


def test_pages_and_api(setup_db, client):
    from models import PlanPlateFilament, PlanQueueEntry, db
    pf = add_file('5+1_schild.gcode.3mf', [{'index': 1, 'prediction': 7200, 'weight': 40,
                                            'filaments': [fil(1, '#C12E1F', 10), fil(2, '#1A1A1A', 30)]}])
    add_file('2+6_drache.gcode.3mf', [{'index': 1, 'prediction': 3600, 'weight': 20,
                                       'filaments': [fil(1, '#F4D03F', 10), fil(2, '#7B3FA0', 10)]}])
    login(client)
    for url in ['/plan', '/plan?filter=alle', '/plan?filter=unsicher', '/plan?filter=fehlt&archiv=1',
                '/plan?p=unsortiert', '/plan/planner', '/settings']:
        assert client.get(url).status_code == 200, url

    r = client.post('/api/plan/projects', json={'name': 'Deko', 'priority': 'hoch'})
    pid = r.get_json()['id']
    assert client.post('/api/plan/files/move', json={'file_ids': [pf.id], 'project_id': pid}).status_code == 200
    assert client.get(f'/plan?p={pid}&filter=alle').status_code == 200
    db.session.refresh(pf)
    assert pf.project_id == pid

    f = pf.plates[0].filaments[0]
    d = client.get(f'/api/plan/filaments/{f.id}').get_json()
    assert d['material'] == 'PLA' and d['spools'] and d['live']['location'] == '1'
    spool_27 = next(s for s in d['spools'] if s['location'] == '27')
    assert client.post(f'/api/plan/filaments/{f.id}/assign', json={'spool_id': spool_27['id']}).status_code == 200
    f = db.session.get(PlanPlateFilament, f.id)
    assert f.match_state == 'manuell' and f.spool_location == '27' and f.snapshot_assign['location'] == '27'

    r = client.post('/api/plan/queue', json={'action': 'add_all'})
    assert r.get_json()['count'] == 2
    html = client.get('/plan/planner').get_data(as_text=True)
    assert 'Ablauf' in html and 'Spuleneinlagen' in html
    plate_id = pf.plates[0].id
    assert client.post('/api/plan/queue', json={'action': 'remove', 'plate_ids': [plate_id]}).get_json()['count'] == 1
    assert PlanQueueEntry.query.count() == 1

    r = client.patch(f'/api/plan/plates/{plate_id}', json={'status': 'gedruckt'})
    assert r.get_json()['archived'] is True
    assert client.patch(f'/api/plan/plates/{plate_id}', json={'status': 'druckt'}).status_code == 400

    r = client.post('/api/plan/ams', json={'source': 'manuell', 'slots': [
        {'slot': 0, 'state': 'belegt', 'material': 'PLA', 'color': '#F4D03F'},
        {'slot': 1, 'spool_id': spool_27['id']}, {'slot': 2, 'state': 'leer'}]})
    assert r.status_code == 200
    html = client.get('/plan/planner').get_data(as_text=True)
    assert 'manuell' in html
    assert client.get('/api/plan/status').get_json()['stamp']


def test_export_import_contains_plan_settings(setup_db, client):
    from models import Settings, db
    login(client)
    s = Settings.query.first()
    s.plan_mode = 'nacht'
    s.printer_serial = 'TESTSERIAL'
    db.session.commit()
    data = json.loads(client.get('/export').get_data(as_text=True))
    assert data['settings']['plan_mode'] == 'nacht' and data['settings']['printer_serial'] == 'TESTSERIAL'
    data['settings']['plan_night_start'] = '23:30'
    from io import BytesIO
    r = client.post('/import', data={'import_settings': 'on',
                                     'file': (BytesIO(json.dumps(data).encode()), 'x.json')},
                    content_type='multipart/form-data')
    assert r.status_code == 302
    db.session.refresh(s)
    assert s.plan_night_start == '23:30'


def test_settings_form_saves_plan_section(setup_db, client):
    from models import Settings, db
    login(client)
    r = client.post('/settings', data={
        'spoolman_url': 'http://spoolman.test', 'default_markup': '20', 'default_vat': '19', 'currency': '€',
        'default_prep_cost_per_hour': '15', 'default_postprocessing_cost_per_hour': '15',
        'ftp_host': '', 'ftp_access_code': '', 'plan_section': '1', 'printer_serial': 'abc123',
        'mqtt_enabled': 'on', 'plan_color_sure': '8', 'plan_color_unsure': '5', 'plan_mode': 'nacht',
        'plan_night_start': '21:00', 'plan_night_end': 'kaputt', 'plan_night_min_hours': '5',
        'plan_change_minutes': '3', 'plan_timezone': 'Nirgendwo/Stadt'})
    assert r.status_code == 302
    s = Settings.query.first()
    db.session.refresh(s)
    assert s.printer_serial == 'ABC123' and s.mqtt_enabled
    assert s.plan_color_sure == 8 and s.plan_color_unsure == 8   # unsicher ≥ sicher
    assert s.plan_night_start == '21:00' and s.plan_night_end == '07:00'
    assert s.plan_timezone == 'Europe/Berlin'


def test_spoolman_down_module_keeps_working(setup_db, client, monkeypatch):
    import utils.spoolman as sm

    def boom(url):
        raise ConnectionError('Verbindung verweigert')
    sm.clear_cache()
    monkeypatch.setattr(sm, 'get_spools', boom)
    pf = add_file('3_baum.gcode.3mf', [{'index': 1, 'prediction': 60, 'weight': 3, 'filaments': [fil(1, '#2E8B57')]}])
    assert pf.plates[0].filaments[0].match_state == 'keine'     # ohne Spoolman keine Zuordnung
    login(client)
    for url in ['/plan?filter=alle', '/plan/planner']:
        r = client.get(url)
        assert r.status_code == 200 and 'Spoolman nicht erreichbar' in r.get_data(as_text=True)
    d = client.get(f'/api/plan/filaments/{pf.plates[0].filaments[0].id}').get_json()
    assert d['spools'] == [] and 'nicht erreichbar' in d['spoolman_error']


def test_overview_shows_forecast_with_replacement(setup_db, client):
    add_file('2_gelb-viel.gcode.3mf', [{'index': 1, 'prediction': 60, 'weight': 90,
                                        'filaments': [fil(1, '#F4D03F', 90)]}])
    login(client)
    html = client.get('/plan?filter=alle').get_data(as_text=True)
    assert 'Spulen-Prognose' in html and 'Ersatz: Ort 27' in html
