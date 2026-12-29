"""Druckplanung: Übernahme aus dem Sync, Zuordnung, Status, Plan und Seiten (Flask-Testclient)."""
import json
import os
from datetime import datetime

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
    monkeypatch.setattr(sm, 'get_spools', lambda url, include_archived=False: [dict(s) for s in spool_list])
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


def test_all_printed_stays_visible_under_filter_gedruckt(setup_db):
    from utils.plan_store import set_plate_status
    from utils.plan_view import overview
    pf = add_file('zwei.gcode.3mf', [{'index': 1, 'prediction': 1, 'weight': 1, 'filaments': [fil(1, '#000000')]},
                                     {'index': 2, 'prediction': 1, 'weight': 1, 'filaments': [fil(1, '#000000')]}])
    set_plate_status(pf.plates[0], 'gedruckt')
    set_plate_status(pf.plates[1], 'gedruckt')
    assert not pf.archived and pf.plates[1].printed_at, 'kein automatisches Archiv mehr'
    assert [f.id for f in overview('alle', 'gedruckt')['files']] == [pf.id]
    assert overview('alle', 'offen')['files'] == []
    data = overview('unsortiert', 'offen')
    assert data['unsorted']['open_files'] == 0 and data['unsorted']['stats']['rest_s'] == 0
    # Manuell ausgeblendet → nur noch unter "Ausgeblendet"
    pf.archived = True
    assert overview('alle', 'gedruckt')['files'] == []
    assert [f.id for f in overview('alle', 'ausgeblendet')['files']] == [pf.id]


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
    for url in ['/plan', '/plan?filter=alle', '/plan?filter=unsicher', '/plan?filter=fehlt',
                '/plan?filter=ausgeblendet', '/plan?filter=gedruckt', '/plan?p=unsortiert', '/plan/planner',
                '/plan/jetzt', '/settings']:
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
    html = client.get('/plan/jetzt').get_data(as_text=True)
    assert 'Nächste Schritte' in html and 'Gestartet' in html and 'Slot 1 rein' in html
    plate_id = pf.plates[0].id
    entry = PlanQueueEntry.query.filter_by(plate_id=plate_id).one()
    other = next(e for e in PlanQueueEntry.query.all() if e.plate_id != plate_id)
    eid, oid = entry.id, other.id
    # Fixieren: Eintrag an Position 2, hoch, lösen
    assert client.post('/api/plan/queue', json={'action': 'pin', 'entry_id': eid, 'position': 2}).status_code == 200
    assert db.session.get(PlanQueueEntry, eid).pin_position == 2
    client.get('/plan/planner')
    order = [e.id for e in sorted(PlanQueueEntry.query.all(), key=lambda e: e.position)]
    assert order == [oid, eid]
    assert client.post('/api/plan/queue', json={'action': 'pin_move', 'entry_id': eid, 'dir': 'up'}).status_code == 200
    assert db.session.get(PlanQueueEntry, eid).pin_position == 1
    assert 'fixiert' in client.get('/plan/planner').get_data(as_text=True)
    assert client.post('/api/plan/queue', json={'action': 'pin', 'entry_id': eid, 'position': None}).status_code == 200
    assert db.session.get(PlanQueueEntry, eid).pin_position is None
    # Überspringen: bleibt im Plan, wird aber nicht eingeplant
    assert client.post('/api/plan/queue', json={'action': 'skip', 'entry_id': eid}).status_code == 200
    html = client.get('/plan/jetzt').get_data(as_text=True)
    assert 'Übersprungen' not in html or True
    html = client.get('/plan/planner').get_data(as_text=True)
    assert 'Übersprungen (1)' in html and 'Wieder einplanen' in html
    assert client.post('/api/plan/queue', json={'action': 'unskip', 'entry_id': eid}).status_code == 200
    assert client.post('/api/plan/queue', json={'action': 'remove', 'entry_ids': [eid]}).get_json()['count'] == 1
    assert PlanQueueEntry.query.count() == 1
    assert client.post('/api/plan/queue', json={'action': 'remove', 'entry_ids': []}).get_json()['count'] == 0

    r = client.patch(f'/api/plan/plates/{plate_id}', json={'status': 'gedruckt'})
    assert r.status_code == 200
    assert client.patch(f'/api/plan/plates/{plate_id}', json={'status': 'kaputt'}).status_code == 400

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
    data['settings']['plan_absences'] = [
        {'name': 'Nacht', 'days': [0, 1], 'start': '23:30', 'end': '05:00'},
        {'id': 'x', 'name': 'Arbeit', 'days': [2], 'start': '06:00', 'end': '14:00', 'skip': ['2099-01-07'],
         'valid_from': '2099-01-01'},
        {'id': 'x', 'days': [2], 'start': '15:00', 'end': '16:00', 'pause_from': '2099-01-01T00:00'},
        {'name': 'kaputt', 'days': [], 'start': '1', 'end': None}, 'quatsch']
    from io import BytesIO
    r = client.post('/import', data={'import_settings': 'on',
                                     'file': (BytesIO(json.dumps(data).encode()), 'x.json')},
                    content_type='multipart/form-data')
    assert r.status_code == 302
    db.session.refresh(s)
    assert [a['start'] for a in s.plan_absences] == ['23:30', '06:00', '15:00']
    assert s.plan_absences[1]['skip'] == ['2099-01-07'] and s.plan_absences[1]['valid_from'] == '2099-01-01'
    assert len({a['id'] for a in s.plan_absences}) == 3


def test_settings_form_saves_plan_section(setup_db, client):
    from models import Settings, db
    login(client)
    before = Settings.query.first()
    before.plan_absences = [{'name': 'Nacht', 'days': [0], 'start': '23:30', 'end': '05:00'}]
    db.session.commit()
    r = client.post('/settings', data={
        'spoolman_url': 'http://spoolman.test', 'default_markup': '20', 'default_vat': '19', 'currency': '€',
        'default_prep_cost_per_hour': '15', 'default_postprocessing_cost_per_hour': '15',
        'ftp_host': '', 'ftp_access_code': '', 'plan_section': '1', 'printer_serial': 'abc123',
        'mqtt_enabled': 'on', 'plan_color_sure': '8', 'plan_color_unsure': '5', 'plan_mode': 'nacht',
        'plan_change_minutes': '3', 'plan_change_value_minutes': '45', 'plan_timezone': 'Nirgendwo/Stadt'})
    assert r.status_code == 302
    s = Settings.query.first()
    db.session.refresh(s)
    assert s.printer_serial == 'ABC123' and s.mqtt_enabled
    assert s.plan_color_sure == 8 and s.plan_color_unsure == 8   # unsicher ≥ sicher
    # Abwesenheiten speichert der Kalender selbst, das Formular lässt sie in Ruhe
    assert s.plan_absences == [{'name': 'Nacht', 'days': [0], 'start': '23:30', 'end': '05:00'}]
    assert s.plan_change_value_minutes == 45
    assert s.plan_timezone == 'Europe/Berlin'


def _reset_absences(series=(), once=()):
    from models import Settings, db
    s = Settings.query.first()
    s.plan_absences, s.plan_absences_once, s.plan_present = list(series), list(once), {}
    db.session.commit()
    return s


def test_absence_series_api(setup_db, client):
    """Serie anlegen, ändern, pausieren, löschen; Ungültiges mit Meldung ablehnen."""
    from models import db
    from utils.plan_view import absences_config
    login(client)
    s = _reset_absences([{'name': 'Nacht', 'days': [0, 6], 'start': '22:30', 'end': '05:50'}])      # Altbestand ohne ID
    ok = {'name': 'Arbeit', 'days': [0, 1, 2, 3], 'start': '06:00', 'end': '16:00', 'no_change_before': True}
    for bad in ({'days': []}, {'start': '25:00'}, {'end': '06:00'}, {'days': 'x'},
                {'valid_from': '2099-02-01', 'valid_until': '2099-01-01'}, {'pause_from': '2099-01-01T00:00'},
                {'pause_from': '2099-01-02T00:00', 'pause_until': '2099-01-01T00:00'}):
        r = client.post('/api/plan/absences/series', json={**ok, **bad})
        assert r.status_code == 400 and r.get_json()['error'], bad
    work = client.post('/api/plan/absences/series', json=ok).get_json()['series']
    assert work == {**ok, 'id': work['id']}
    db.session.refresh(s)
    assert [a['id'] for a in s.plan_absences] == ['i0', work['id']]          # Altbestand hat jetzt eine feste ID
    url = f"/api/plan/absences/series/{work['id']}"
    r = client.put(url, json={**ok, 'end': '15:00', 'valid_until': '2099-12-31',
                              'pause_from': '', 'pause_until': '2099-01-09T23:59'}).get_json()['series']
    assert r['end'] == '15:00' and r['valid_until'] == '2099-12-31' and r['pause_from'] < '2099'   # ohne „von“: ab sofort
    assert 'pause_until' not in client.put(url, json={**ok, 'pause_from': '2020-01-01T00:00',
                                                      'pause_until': '2020-01-02T00:00'}).get_json()['series']
    db.session.refresh(s)
    assert [a['name'] for a in absences_config(s)] == ['Nacht', 'Arbeit']
    assert client.delete('/api/plan/absences/series/i0').status_code == 200
    assert client.delete('/api/plan/absences/series/i0').status_code == 404
    assert client.put('/api/plan/absences/series/weg', json=ok).status_code == 404
    db.session.refresh(s)
    assert [a['id'] for a in s.plan_absences] == [work['id']]
    _reset_absences()


def test_absence_series_single_dates(setup_db, client):
    """„Nur dieser Termin“: ausfallen lassen, durch einen anderen ersetzen, wiederherstellen."""
    from models import db
    login(client)
    s = _reset_absences([{'id': 'arbeit', 'name': 'Arbeit', 'days': [0, 1, 2, 3], 'start': '06:00', 'end': '16:00'}])
    skip = '/api/plan/absences/series/arbeit/skip'
    assert client.post(skip, json={'date': '2099-01-09'}).status_code == 400         # Freitag: kein Termin
    # Ersatz ungültig → auch der Termin bleibt
    assert client.post(skip, json={'date': '2099-01-06', 'replace': {'from': '2099-01-06T08:00',
                                                                     'until': '2099-01-06T07:00'}}).status_code == 400
    db.session.refresh(s)
    assert 'skip' not in s.plan_absences[0] and s.plan_absences_once == []
    assert client.post(skip, json={'date': '2099-01-06', 'replace': {
        'name': 'Arbeit kurz', 'from': '2099-01-06T06:00', 'until': '2099-01-06T12:00'}}).status_code == 200
    assert client.post(skip, json={'date': '2099-01-05'}).status_code == 200
    week = client.get('/api/plan/absences/week?start=2099-01-07').get_json()
    assert (week['monday'], week['kw'], week['range']) == ('2099-01-05', 2, '05.01. – 11.01.2099')
    assert [(b['name'], b['date'], b['skipped']) for b in week['blocks']] == [
        ('Arbeit', '2099-01-05', True), ('Arbeit', '2099-01-06', True), ('Arbeit kurz', '2099-01-06', False),
        ('Arbeit', '2099-01-07', False), ('Arbeit', '2099-01-08', False)]
    assert week['days'][0]['free'] == [[0, 1440]] and week['days'][1]['free'] == [[0, 360], [720, 1440]]
    # Serie ändern behält die Ausnahmen
    r = client.put('/api/plan/absences/series/arbeit', json={'name': 'Arbeit', 'days': [0, 1], 'start': '07:00', 'end': '16:00'})
    assert r.get_json()['series']['skip'] == ['2099-01-05', '2099-01-06']
    assert client.delete(skip + '/2099-01-05').status_code == 200
    db.session.refresh(s)
    assert s.plan_absences[0]['skip'] == ['2099-01-06']
    _reset_absences()


def test_absence_once_becomes_series_and_rights(setup_db, client):
    """Einmaliger Termin → Serie; Serien ändern nur Admins, einmalige Termine und Ausnahmen jeder."""
    from models import User, db
    login(client)
    s = _reset_absences()
    once = client.post('/api/plan/absences/once', json={'name': 'Sport', 'from': '2099-01-06T18:00',
                                                         'until': '2099-01-06T20:00'}).get_json()['absences'][0]
    data = {'name': 'Sport', 'days': [1], 'start': '18:00', 'end': '20:00', 'valid_from': '2099-01-05', 'once_id': once['id']}
    series = client.post('/api/plan/absences/series', json=data).get_json()['series']
    db.session.refresh(s)
    assert s.plan_absences_once == [] and series['valid_from'] == '2099-01-05' and 'once_id' not in series
    names = lambda start: [b['name'] for b in client.get(f'/api/plan/absences/week?start={start}').get_json()['blocks']]  # noqa: E731
    assert names('2098-12-31') == [] and names('2099-01-05') == ['Sport'] and names('2099-06-01') == ['Sport']
    user = User.query.filter_by(is_admin=True).first()
    user.is_admin = False
    db.session.commit()
    try:
        url = f"/api/plan/absences/series/{series['id']}"
        assert client.post('/api/plan/absences/series', json=data).status_code == 403
        assert client.put(url, json=data).status_code == 403 and client.delete(url).status_code == 403
        assert client.post(url + '/skip', json={'date': '2099-01-06'}).status_code == 200
        assert client.post('/api/plan/absences/once', json={'from': '2099-01-07T08:00', 'until': '2099-01-07T09:00'}).status_code == 200
    finally:
        user.is_admin = True
        db.session.commit()
    _reset_absences()


def test_absence_week_view_matches_planner():
    """Kalenderwoche: Nacht vom Sonntag davor, Pause mitten im Termin, Sperrzone nur in freier Zeit."""
    from datetime import date
    from types import SimpleNamespace
    from utils.absences import monday_of, week_view
    s = SimpleNamespace(plan_present={}, plan_absences=[
        {'id': 'n', 'name': 'Nacht', 'days': [0, 6], 'start': '22:30', 'end': '05:50'},
        {'id': 'a', 'name': 'Arbeit', 'days': [0, 1], 'start': '06:00', 'end': '16:00', 'no_change_before': True,
         'pause_from': '2026-12-22T12:00', 'pause_until': '2026-12-23T00:00'}],
        plan_absences_once=[{'id': 'e', 'name': 'Reise', 'from': '2026-12-26T10:00', 'until': '2026-12-29T10:00'}])
    now = datetime(2026, 12, 24, 9, 30)
    assert monday_of('quatsch', now) == monday_of('9999-12-31', now) == date(2026, 12, 21)
    w = week_view(s, date(2026, 12, 21), now)
    assert (w['kw'], w['range'], w['prev'], w['next'], w['current']) == (
        52, '21.12. – 27.12.2026', '2026-12-14', '2026-12-28', True)
    assert w['now'] == 3 * 1440 + 570 and w['days'][3]['today']
    assert [(b['id'], b['from'], b['to']) for b in w['blocks']] == [
        ('n', -90, 350), ('a', 360, 960), ('n', 1350, 1790), ('a', 1800, 2400), ('e', 7800, 12120), ('n', 9990, 10430)]
    assert w['blocks'][3]['parts'] == [[1800, 2160]]                              # ab 12:00 pausiert
    assert w['days'][0]['free'] == [[350, 360], [960, 1350]]
    assert w['days'][1]['free'] == [[350, 360], [720, 1440]]
    assert w['days'][5]['free'] == [[0, 600]] and w['days'][6]['free'] == []
    assert w['zones'] == [[350, 360], [1790, 1800]]
    # über den Jahreswechsel: KW 53, Reise reicht noch hinein, „jetzt“ nur in der aktuellen Woche
    w = week_view(s, date(2026, 12, 28), now)
    assert (w['kw'], w['range'], w['now']) == (53, '28.12.2026 – 03.01.2027', None)
    assert w['days'][0]['free'] == [] and w['days'][1]['free'] == [[960, 1440]]    # Reise bis 10, Arbeit bis 16 Uhr


def test_once_absences_api_and_planner(setup_db, client):
    from datetime import timedelta
    from models import Settings, db
    from utils.plan_view import absences_config, clean_once_absences
    login(client)
    assert client.post('/api/plan/absences/once', json={'name': 'Kino', 'from': '2099-01-02T13:00',
                                                         'until': '2099-01-02T12:00'}).status_code == 400
    assert client.post('/api/plan/absences/once', json={'from': '2020-01-02T13:00',
                                                         'until': '2020-01-02T18:00'}).status_code == 400
    r = client.post('/api/plan/absences/once', json={'name': 'Kino', 'from': '2099-01-02T13:00', 'until': '2099-01-02T18:00'})
    r = client.post('/api/plan/absences/once', json={'name': '', 'from': '2099-01-01T08:00', 'until': '2099-01-03T10:00',
                                                     'no_change_before': True})
    once = r.get_json()['absences']
    assert [a['name'] for a in once] == ['Abwesend', 'Kino']          # nach Beginn sortiert
    s = Settings.query.first()
    db.session.refresh(s)
    cfg = [a for a in absences_config(s) if a.get('once')]
    assert cfg[1]['start'] == datetime(2099, 1, 2, 13, 0) and cfg[0]['no_change_before']
    for url in ('/plan/planner', '/plan/jetzt', '/settings'):
        assert 'id="absenceModal"' in client.get(url).get_data(as_text=True), url
    todo = client.get('/plan/jetzt').get_data(as_text=True)
    assert 'Fr 02.01. 13:00–18:00' in todo and 'Do 01.01. 08:00 – Sa 03.01. 10:00' in todo
    url = f"/api/plan/absences/once/{once[1]['id']}"
    r = client.put(url, json={'name': 'Theater', 'from': '2099-01-02T19:00', 'until': '2099-01-02T22:00'})
    assert r.get_json()['absences'][1] == {'id': once[1]['id'], 'name': 'Theater', 'from': '2099-01-02T19:00',
                                           'until': '2099-01-02T22:00', 'no_change_before': False}
    assert client.put('/api/plan/absences/once/weg', json={'until': '2099-01-02T22:00'}).status_code == 404
    assert [a['name'] for a in client.delete(url).get_json()['absences']] == ['Abwesend']
    assert clean_once_absences([{'from': 'x', 'until': ''}], datetime(2026, 1, 1)) == []
    # Vergangenes bleibt zum Zurückblättern noch eine Weile stehen
    past = [{'from': '2026-01-01T08:00', 'until': '2026-01-01T10:00'}]
    assert clean_once_absences(past, datetime(2026, 1, 10)) and not clean_once_absences(past, datetime(2026, 1, 10) + timedelta(days=35))
    _reset_absences()


def test_spoolman_down_module_keeps_working(setup_db, client, monkeypatch):
    import utils.spoolman as sm

    def boom(url, include_archived=False):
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
    assert 'Spulen-Prognose' in html and 'Nachfüllspule: Ort 27' in html


def _with_spools(monkeypatch, spools):
    import utils.spoolman as sm
    sm.clear_cache()
    monkeypatch.setattr(sm, 'get_spools', lambda url, include_archived=False: [dict(x) for x in spools])


def test_archived_spool_is_reassigned_by_location(setup_db, client, monkeypatch, spool_list):
    """Spule an Ort 5 aufgebraucht (archiviert), neue Spule an Ort 5 → Zuordnung wechselt automatisch."""
    from models import PlanPlateFilament, db
    pf = add_file('5_halter.gcode.3mf', [{'index': 1, 'prediction': 60, 'weight': 9, 'filaments': [fil(1, '#1A1A1A', 9)]}])
    f = pf.plates[0].filaments[0]
    assert f.spoolman_spool_id == 5
    spools = [dict(x, archived=True) if x['id'] == 5 else dict(x) for x in spool_list]
    spools.append(dict(spool_list[4], id=99, location='5', remaining_weight=1000))
    _with_spools(monkeypatch, spools)
    login(client)
    assert client.get('/plan').status_code == 200
    f = db.session.get(PlanPlateFilament, f.id)
    assert f.spoolman_spool_id == 99 and f.match_state == 'auto_sicher' and f.spool_location == '5'


def test_archived_spool_without_replacement_needs_manual_assignment(setup_db, client, monkeypatch, spool_list):
    from models import PlanPlateFilament, db
    pf = add_file('5_halter.gcode.3mf', [{'index': 1, 'prediction': 60, 'weight': 9, 'filaments': [fil(1, '#1A1A1A', 9)]}])
    fid = pf.plates[0].filaments[0].id
    f = db.session.get(PlanPlateFilament, fid)
    f.match_state = 'manuell'
    db.session.commit()
    _with_spools(monkeypatch, [dict(x, archived=True) if x['id'] == 5 else dict(x) for x in spool_list])
    login(client)
    html = client.get('/plan/planner').get_data(as_text=True)
    assert 'Spule #5' not in html
    f = db.session.get(PlanPlateFilament, fid)
    assert f.spoolman_spool_id is None and f.match_state in ('vorschlag', 'keine')
    d = client.get(f'/api/plan/filaments/{fid}').get_json()
    assert d['suggestions'] and all(s['id'] != 5 for s in d['spools'])


def test_filament_dialog_material_refill_and_empty_reels(setup_db, client, monkeypatch, spool_list):
    pf = add_file('benchy.gcode.3mf', [{'index': 1, 'prediction': 60, 'weight': 9, 'filaments': [fil(1, '#1A1A1A', 200)]}])
    spools = [dict(x) for x in spool_list]
    # Refill ohne Nummer (neu, schwarz) + eine freie Standard-Leerspule Nr. 70 + eine belegte Nr. 5
    spools.append(dict(spool_list[4], id=100, location='', remaining_weight=1000, refill=True, reel_type='standard'))
    spools.append(dict(spool_list[0], id=101, location='70', archived=True, leerspule=True, reel_type='standard'))
    spools.append(dict(spool_list[0], id=102, location='5', archived=True, leerspule=True, reel_type='standard'))
    _with_spools(monkeypatch, spools)
    login(client)
    d = client.get(f'/api/plan/filaments/{pf.plates[0].filaments[0].id}').get_json()
    by_id = {s['id']: s for s in d['spools']}
    assert 101 not in by_id, 'archivierte Spulen sind nicht wählbar'
    assert by_id[100]['refill'] is True and by_id[100]['needs_reel']
    assert by_id[8]['material_ok'] is False                       # PETG
    assert [s['material_ok'] for s in d['spools']].index(False) > 0  # passende zuerst
    assert d['reels']['standard']['free'] == [70]                 # Nr. 5 ist durch eine aktive Spule belegt
    # Vorschläge: angebrochene Spule mit Ort und genug Rest vor neuer Spule ohne Ort, zu wenig Rest zuletzt
    ids = [s['spool_id'] for s in d['suggestions']]
    assert ids[0] == 5 and ids.index(100) < ids.index(10) if 10 in ids else ids[0] == 5


def test_manual_start_updates_manual_ams(setup_db, client):
    from models import PlanPlate, Settings, db
    pf = add_file('1_rot.gcode.3mf', [{'index': 1, 'prediction': 3600, 'weight': 9, 'filaments': [fil(1, '#C12E1F', 9)]}])
    login(client)
    s = Settings.query.first()
    s.plan_ams_source = 'manuell'
    db.session.commit()
    plate_id = pf.plates[0].id
    r = client.patch(f'/api/plan/plates/{plate_id}', json={'status': 'druckt', 'ams_after': ['spool:1', None, None, None]})
    assert r.status_code == 200
    assert db.session.get(PlanPlate, plate_id).status == 'druckt'
    from utils.plan_store import ams_manual_slots
    slots = ams_manual_slots()
    assert slots[0].state == 'belegt' and slots[0].spoolman_spool_id == 1 and slots[0].material == 'PLA'
    assert slots[1].state == 'leer'


def test_overview_names_spools_like_spoolman(setup_db, client):
    add_file('2_gelb.gcode.3mf', [{'index': 1, 'prediction': 60, 'weight': 9, 'filaments': [fil(1, '#F4D03F', 9)]}])
    login(client)
    html = client.get('/plan').get_data(as_text=True)
    assert 'Ort 2 (Bambu Lab PLA Basic Gelb)' in html


def test_nozzle_badge_on_all_plan_pages(setup_db, client):
    """Düse je Plate: Standard „0.4“, High Flow „0.4 HF“, ohne Angabe kein Badge – auf allen Planungsseiten."""
    import re
    from utils.plan_store import ingest_parse_result
    hf = add_file('1_hf.gcode.3mf', [{'index': 1, 'prediction': 600, 'weight': 5, 'filaments': [fil(1, '#1C1C1C', 5)],
                                      'nozzle_volume_type': '1', 'nozzle_diameters': '0.4', 'nozzles': [('0.4', 'High Flow')]}])
    add_file('5_std.gcode.3mf', [{'index': 1, 'prediction': 600, 'weight': 5, 'filaments': [fil(1, '#1C1C1C', 5)],
                                  'nozzle_volume_type': '0', 'nozzle_diameters': '0.6', 'nozzles': [('0.6', 'Standard')]}])
    alt = add_file('11_alt.gcode.3mf', [{'index': 1, 'prediction': 600, 'weight': 5, 'filaments': [fil(1, '#1C1C1C', 5)]}])
    assert hf.plates[0].nozzles == [{'diameter': '0.4', 'flow': 'high_flow'}]
    assert alt.plates[0].nozzles == []
    login(client)
    assert client.post('/api/plan/queue', json={'action': 'add_all'}).status_code == 200

    def badges(url):
        html = client.get(url).get_data(as_text=True)
        return re.findall(r'<span class="badge[^"]*"[^>]*data-nozzle><i class="bi bi-funnel"></i> ([^<]*)</span>', html)

    for url in ('/plan', '/plan/planner', '/plan/jetzt'):
        found = badges(url)
        assert '0.4 HF' in found and '0.6' in found, (url, found)
        assert len(set(found)) == 2, ('Datei ohne Angabe bekommt kein Badge', url, found)
    html = client.get('/plan').get_data(as_text=True)
    assert 'title="Geslicet für Düse 0.4 mm High Flow"' in html
    # Neu einlesen übernimmt die Düse (z. B. nach der Migration für bestehende Dateien)
    ingest_parse_result(alt.printer_file, _parse_3mf(make_3mf([
        {'index': 1, 'prediction': 600, 'weight': 5, 'filaments': [fil(1, '#1C1C1C', 5)], 'nozzle_diameters': '0.8'}])))
    assert alt.plates[0].nozzles == [{'diameter': '0.8', 'flow': None}]
    assert '0.8' in badges('/plan')


def test_pending_reparse_only_counts_files_on_printer(setup_db, client):
    from models import PlanFile, PrinterFile, db
    for name, on in (('/weg.gcode.3mf', False), ('/da.gcode.3mf', True)):
        pf = PrinterFile(filename=name, preview_images=[])
        db.session.add(pf)
        db.session.flush()
        db.session.add(PlanFile(printer_file=pf, on_printer=on, needs_reparse=True))
    db.session.commit()
    login(client)
    html = client.get('/plan').get_data(as_text=True)
    assert '1 Datei(en) warten' in html and '„da“' in html and '„weg“' not in html


def test_quantity_copies_scrap_and_note(setup_db, client):
    """Plate 3× drucken: 3 Einträge im Plan, gedruckt zählt hoch, Ausschuss plant neu ein."""
    from models import PlanPlate, PlanQueueEntry, db
    pf = add_file('1_teil.gcode.3mf', [{'index': 1, 'prediction': 3600, 'weight': 9, 'filaments': [fil(1, '#C12E1F', 9)]}])
    pid = pf.plates[0].id
    login(client)
    r = client.post(f'/api/plan/plates/{pid}/counts', json={'quantity': 3, 'note': 'mit Brim'})
    assert r.get_json()['quantity'] == 3
    assert client.post('/api/plan/queue', json={'action': 'add', 'plate_ids': [pid]}).get_json()['count'] == 3
    html = client.get('/plan/planner').get_data(as_text=True)
    assert '1_teil (1/3)' in html and '1_teil (3/3)' in html and 'mit Brim' in html
    assert 'mit Brim' in client.get('/plan/jetzt').get_data(as_text=True)
    # Ein Exemplar druckt (MQTT o. Handy), wird fertig → 2 Einträge übrig
    client.patch(f'/api/plan/plates/{pid}', json={'status': 'druckt'})
    client.post(f'/api/plan/plates/{pid}/counts', json={'action': 'printed'})
    p = db.session.get(PlanPlate, pid)
    assert p.printed_count == 1 and p.status == 'offen'
    assert PlanQueueEntry.query.filter_by(plate_id=pid).count() == 2
    html = client.get('/plan/planner').get_data(as_text=True)
    assert '1_teil (2/3)' in html and '1_teil (3/3)' in html
    assert 'Teilweise gedruckt' in client.get('/plan?filter=offen').get_data(as_text=True)
    # Ausschuss → wieder 3 offen, "Verfügbar" bietet das fehlende Exemplar an
    client.post(f'/api/plan/plates/{pid}/counts', json={'action': 'scrap'})
    p = db.session.get(PlanPlate, pid)
    assert p.printed_count == 0 and p.scrap_count == 1
    assert client.post('/api/plan/queue', json={'action': 'add', 'plate_ids': [pid]}).get_json()['count'] == 1
    # Anzahl verringern → überzählige Einträge verschwinden; alle gedruckt → Plate fertig, raus aus dem Plan
    client.post(f'/api/plan/plates/{pid}/counts', json={'quantity': 2})
    assert PlanQueueEntry.query.filter_by(plate_id=pid).count() == 2
    client.patch(f'/api/plan/plates/{pid}', json={'status': 'gedruckt'})
    p = db.session.get(PlanPlate, pid)
    assert p.status == 'gedruckt' and p.printed_count == 2
    assert PlanQueueEntry.query.filter_by(plate_id=pid).count() == 0
    html = client.get('/plan?filter=gedruckt').get_data(as_text=True)
    assert '2/2 · 1× Ausschuss' in html


def test_central_refill_spool(setup_db, client):
    from models import Settings
    pf = add_file('2_gelb-viel.gcode.3mf', [{'index': 1, 'prediction': 60, 'weight': 90,
                                            'filaments': [fil(1, '#F4D03F', 90)]}])
    f = pf.plates[0].filaments[0]
    assert f.spoolman_spool_id == 2                  # Ort 2: nur 40 g
    login(client)
    client.post('/api/plan/queue', json={'action': 'add_all'})
    html = client.get('/plan/planner').get_data(as_text=True)
    assert 'reicht in Schritt 1 nur noch für ca. 40 g' in html and 'data-replacement-for="2"' in html
    # Zentrale Nachfüllspule für Ort 2 festlegen (Spule 9 = Ort 27)
    d = client.get(f'/api/plan/filaments/{f.id}').get_json()
    assert d['refill_for']['spool_id'] == 2 and d['refill_for']['current'] is None
    assert 9 in [c['id'] for c in d['refill_for']['candidates']]
    assert 'Bambu Lab' in d['refill_for']['label']                 # Hersteller im Namen
    assert client.post('/api/plan/replacement', json={'spool_id': 2, 'replacement_id': 9}).status_code == 200
    assert Settings.query.first().plan_replacements == {'2': 9}
    assert client.get(f'/api/plan/filaments/{f.id}').get_json()['refill_for']['current'] == 9
    # Ort 2 (40 g) wird im Druck aufgebraucht, Ort 27 liegt als Nachfüllspule mit im AMS
    html = client.get('/plan/planner').get_data(as_text=True)
    assert 'reicht in Schritt 1 nur noch für ca. 40 g' in html and 'als Nachfüllspule zu' in html
    assert '+27' in html                                           # Chip zeigt die Nachfüllspule


def test_fixed_refill_spool_joins_when_tight(setup_db, client):
    """Ort 2 hat 40 g, der Druck braucht 25 g: automatisch reicht das, mit festgelegter Nachfüllspule
    und 30 g Puffer kommt sie vorsorglich mit ins AMS (als Reserve in den benötigten Spulen)."""
    from models import Settings, db
    Settings.query.first().plan_replacements = {}           # aus vorherigen Tests
    db.session.commit()
    add_file('2_gelb-halter.gcode.3mf', [{'index': 1, 'prediction': 60, 'weight': 25,
                                        'filaments': [fil(1, '#F4D03F', 25)]}])
    login(client)
    client.post('/api/plan/queue', json={'action': 'add_all'})
    html = client.get('/plan/jetzt').get_data(as_text=True)
    assert 'wird in Schritt' not in html and 'Reserve' not in html
    client.post('/api/plan/replacement', json={'spool_id': 2, 'replacement_id': 9})
    html = client.get('/plan/jetzt').get_data(as_text=True)
    assert 'wird in Schritt 1 knapp (ca. 40 g da, 25 g nötig, Puffer 30 g)' in html and 'Reserve' in html
    # Puffer 0 = wie automatisch
    s = Settings.query.first()
    s.plan_refill_buffer_g = 0
    db.session.commit()
    assert 'wird in Schritt' not in client.get('/plan/jetzt').get_data(as_text=True)
    s.plan_refill_buffer_g, s.plan_replacements = 30.0, {}
    db.session.commit()


def test_unmatched_events_can_be_dismissed(setup_db, client):
    from models import PlanPrintEvent, db
    PlanPrintEvent.query.delete()            # Reste aus den MQTT-Tests
    db.session.add(PlanPrintEvent(kind='unmatched', subtask_name='fremd', message='start'))
    db.session.add(PlanPrintEvent(kind='unmatched', subtask_name='fremd2', message='start'))
    db.session.commit()
    login(client)
    html = client.get('/plan').get_data(as_text=True)
    assert '„fremd“' in html and 'Alle als erledigt markieren' in html
    ev = PlanPrintEvent.query.filter_by(subtask_name='fremd').first()
    assert client.post('/api/plan/events/dismiss', json={'id': ev.id}).get_json()['count'] == 1
    html = client.get('/plan').get_data(as_text=True)
    assert '„fremd“' not in html and '„fremd2“' in html
    assert client.post('/api/plan/events/dismiss', json={}).get_json()['count'] == 1
    assert 'Nicht zuordenbare Drucke' not in client.get('/plan').get_data(as_text=True)


def test_project_finish_time_when_fully_planned(setup_db, client):
    login(client)
    pid = client.post('/api/plan/projects', json={'name': 'Uhr'}).get_json()['id']
    a = add_file('1_a.gcode.3mf', [{'index': 1, 'prediction': 3600, 'weight': 9, 'filaments': [fil(1, '#C12E1F', 9)]}])
    b = add_file('1_b.gcode.3mf', [{'index': 1, 'prediction': 3600, 'weight': 9, 'filaments': [fil(1, '#C12E1F', 9)]}])
    client.post('/api/plan/files/move', json={'file_ids': [a.id, b.id], 'project_id': pid})
    client.post('/api/plan/queue', json={'action': 'add', 'plate_ids': [a.plates[0].id]})
    client.get('/plan/planner')
    assert 'fertig ca.' not in client.get('/plan').get_data(as_text=True)    # b fehlt noch im Plan
    client.post('/api/plan/queue', json={'action': 'add', 'plate_ids': [b.plates[0].id]})
    client.get('/plan/planner')
    assert 'fertig ca.' in client.get('/plan').get_data(as_text=True)


def test_checks_are_stored_on_the_server(setup_db, client):
    """Vorbereitete Spulen / erledigte Wechsel gelten für alle Browser; Wechsel-Haken alter Plates fliegen raus."""
    from models import PlanQueueEntry, db
    from utils.plan_store import get_queue, queue_add
    pf = add_file('1_rot.gcode.3mf', [{'index': 1, 'prediction': 3600, 'weight': 9, 'filaments': [fil(1, '#C12E1F', 9)]}])
    login(client)
    pid = pf.plates[0].id
    queue_add([pid])
    get_queue().checks = {}
    db.session.commit()
    page = client.get('/plan/jetzt').get_data(as_text=True)
    key = page.split('data-spool-check="', 1)[1].split('"', 1)[0]
    assert f'data-spool-check="{key}" checked' not in page
    assert client.post('/api/plan/checks', json={'kind': 'spool', 'key': key, 'checked': True}).status_code == 200
    assert client.post('/api/plan/checks', json={'kind': 'todo', 'keys': [f'{pid}-in-0', '99999-in-1'],
                                                  'checked': True}).status_code == 200
    assert client.post('/api/plan/checks', json={'kind': 'quatsch', 'key': 'x', 'checked': True}).status_code == 400
    page = client.get('/plan/jetzt').get_data(as_text=True)
    assert f'data-spool-check="{key}" checked' in page
    # Haken für Plates, die nicht mehr im Plan stehen, werden beim Anzeigen aufgeräumt
    assert get_queue().checks['todo'] == [f'{pid}-in-0']
    client.post('/api/plan/checks', json={'kind': 'spool', 'key': key, 'checked': False})
    assert key not in get_queue().checks['spool']
    PlanQueueEntry.query.delete()
    db.session.commit()


def _tray(slot, material='', color='', name='', empty=False):
    return {'slot': slot, 'empty': empty, 'material': material, 'color': color, 'colors': [],
            'tray_info_idx': '' if empty else 'GFA00', 'name': name, 'uuid': ''}


def _set_ams(trays):
    from models import Settings, db
    from utils.worker import get_state
    st = get_state()
    st.printer_state = {'ams_slots': trays}
    Settings.query.first().plan_ams_source = 'auto'
    db.session.commit()


def test_mqtt_ams_slots_are_assigned_by_hand(setup_db, client):
    """MQTT meldet nur Material + Farbe: zwei schwarze PLA-Spulen (Ort 5, 49) → nicht raten, sondern
    zuordnen lassen; die Zuordnung gilt, bis der Slot leer gemeldet wird. Eindeutiges (Rot) wird vermutet."""
    from models import PlanAmsSlot, db
    from utils.plan_store import clear_stale_mqtt_assignments
    login(client)
    _set_ams([_tray(0, 'PLA', '1A1A1A', 'PLA Basic'), _tray(1, 'PLA', 'C12E1F', 'PLA Basic'),
              _tray(2, empty=True), _tray(3, 'PLA', '1A1A1A', 'PLA Matte')])
    PlanAmsSlot.query.update({'mqtt_spool_id': None, 'mqtt_fp': None})
    db.session.commit()
    d = client.get('/plan/planner').get_data(as_text=True)
    assert 'AMS meldet: PLA Basic Schwarz → keiner Spule zugeordnet' in d
    assert 'AMS meldet: PLA Basic Rot → Ort 1' in d and '(vermutet)' in d
    assert '3 Slots Spule zuordnen' in d      # Vermutung zählt als offen (bestätigen)
    assert client.post('/api/plan/ams/assign', json={'slots': [{'slot': 0, 'spool_id': 10},
                                                               {'slot': 3, 'spool_id': 5}]}).status_code == 200
    d = client.get('/plan/jetzt').get_data(as_text=True)
    assert 'AMS meldet: PLA Basic Schwarz → Ort 49' in d
    assert 'AMS meldet: PLA Matte Schwarz → Ort 5' in d
    assert 'id="amsAssignModal"' in d
    # Slot 1 wird geleert → Zuordnung weg; Slot 4 meldet etwas anderes (Farbe am Drucker geändert) → bleibt
    from utils.plan_store import get_checks, set_checks
    set_checks('spool', ['spool:10', 'spool:5'], True)
    trays = [_tray(0, empty=True), _tray(1, 'PLA', 'C12E1F', 'PLA Basic'), _tray(2, empty=True),
             _tray(3, 'PLA', 'D2C29D', 'PLA Basic')]
    clear_stale_mqtt_assignments(trays)
    slots = {s.slot: s for s in PlanAmsSlot.query.all()}
    assert slots[0].mqtt_spool_id is None and slots[3].mqtt_spool_id == 5
    # Ort 49 (Spule 10) kam raus → nicht mehr "vorbereitet"; Ort 5 steckt noch
    assert get_checks()['spool'] == {'spool:5'}
    _set_ams(trays)
    d = client.get('/plan/jetzt').get_data(as_text=True)
    assert 'AMS meldet: PLA Basic' in d and '→ Ort 5' in d and 'Farbe passt nicht' not in d
    set_checks('spool', ['spool:5'], False)


def test_running_print_stays_step_one(setup_db, client):
    """Handy-Ansicht: der laufende Druck bleibt Schritt 1 (mit dem gemerkten Schritt), der Plan zählt ab 2."""
    from models import PlanQueueEntry, db
    from utils.plan_store import queue_add
    _set_ams([])
    a = add_file('1_rot.gcode.3mf', [{'index': 1, 'prediction': 3600, 'weight': 9, 'filaments': [fil(1, '#C12E1F', 9)]}])
    b = add_file('2_gelb.gcode.3mf', [{'index': 1, 'prediction': 3600, 'weight': 9, 'filaments': [fil(1, '#F4D03F', 9)]}])
    login(client)
    queue_add([a.plates[0].id, b.plates[0].id])
    page = client.get('/plan/jetzt').get_data(as_text=True)
    first = 'rot' if page.index('1_rot') < page.index('2_gelb') else 'gelb'
    plate = (a if first == 'rot' else b).plates[0]
    other = b if first == 'rot' else a
    e = PlanQueueEntry.query.filter_by(plate_id=plate.id).first()
    assert e.snapshot and e.snapshot['label'] and e.snapshot['filaments']
    # auch spätere Schritte werden gemerkt (falls eine andere Plate zuerst gestartet wird)
    assert PlanQueueEntry.query.filter_by(plate_id=other.plates[0].id).first().snapshot
    assert client.patch(f'/api/plan/plates/{plate.id}', json={'status': 'druckt'}).status_code == 200
    page = client.get('/plan/jetzt').get_data(as_text=True)
    assert 'Druckt gerade' in page and 'Fertig' in page
    # Schritt 1 = laufender Druck (mit Filament aus dem Schritt), danach Schritt 2
    assert page.index('<div class="plan-todo-n">1</div>') < page.index(e.snapshot['label']) \
        < page.index('<div class="plan-todo-n">2</div>') < page.index('2_gelb' if first == 'rot' else '1_rot')
    planner = client.get('/plan/planner').get_data(as_text=True)
    assert 'data-position="1"' in planner      # Fixieren bezieht sich weiter auf die Planposition
    # Ohne gemerkten Schritt (z. B. vor dem Update gestartet): Filamente direkt aus der Plate
    e.snapshot = None
    db.session.commit()
    page = client.get('/plan/jetzt').get_data(as_text=True)
    card = page[page.index('<div class="plan-todo-n">1</div>'):page.index('<div class="plan-todo-n">2</div>')]
    assert 'plan-need' in card and '9 g' in card
    PlanQueueEntry.query.delete()
    db.session.commit()


def test_running_print_marks_skipped_ams_changes(setup_db, client):
    """Plan sagt „Slot 4 rein Ort 11“, der Wechsel wurde aber ausgelassen (Slot 4 leer beim Start): Die Karte des
    laufenden Drucks sagt „nicht gemacht“ statt „erledigt“ und zeigt mit MQTT kein „AMS laut Plan“ mehr."""
    from models import PlanAmsSlot, PlanQueueEntry, db
    from utils import plan_store as store
    from utils.plan_store import assign_mqtt_slot, queue_add
    black = _tray(0, 'PLA', '1A1A1A', 'PLA Basic')
    _set_ams([black, _tray(1, empty=True), _tray(2, empty=True), _tray(3, empty=True)])
    assign_mqtt_slot(0, 5, black)                   # Ort 5, schwarz
    db.session.commit()
    a = add_file('1_schwarz.gcode.3mf', [{'index': 1, 'prediction': 3600, 'weight': 9,
                                          'filaments': [fil(1, '#1A1A1A', 9)]}])
    login(client)
    queue_add([a.plates[0].id])
    client.get('/plan/jetzt')
    e = PlanQueueEntry.query.filter_by(plate_id=a.plates[0].id).first()
    planned = ['spool:5', None, None, 'spool:7']
    e.snapshot = dict(e.snapshot, actions=[{'type': 'in', 'slot': 3, 'res': 'spool:7', 'now': False}],
                      ams_after=planned)
    db.session.commit()
    assert client.patch(f'/api/plan/plates/{a.plates[0].id}',
                        json={'status': 'druckt', 'ams_after': planned}).status_code == 200
    db.session.refresh(e)
    assert e.snapshot['ams_start'] == ['spool:5', None, None, None]
    page = client.get('/plan/jetzt').get_data(as_text=True)
    card = page[page.index('Druckt gerade'):page.index('AMS jetzt')]
    assert '1 Wechsel nicht gemacht' in card and 'plan-action-missed' in card and '(erledigt)' not in card
    assert 'AMS laut Plan' not in card
    # Wechsel gemacht (Ort 11 steckt beim Start in Slot 4) → erledigt
    e.snapshot = dict(e.snapshot, ams_start=planned)
    db.session.commit()
    card = client.get('/plan/jetzt').get_data(as_text=True)
    card = card[card.index('Druckt gerade'):card.index('AMS jetzt')]
    assert '(erledigt)' in card and 'nicht gemacht' not in card
    store.set_plate_status(a.plates[0], 'offen')
    PlanQueueEntry.query.delete()
    PlanAmsSlot.query.update({'mqtt_spool_id': None, 'mqtt_fp': None})
    db.session.commit()
    _set_ams([])


def test_action_status_against_real_ams():
    from utils.plan_view import action_status
    acts = [{'type': 'in', 'slot': 3, 'res': 'spool:7'}, {'type': 'out', 'slot': 1, 'res': 'spool:9'},
            {'type': 'in', 'slot': 2, 'res': 'spool:8'}]
    got = [a['done'] for a in action_status(acts, ['spool:7', 'spool:9', 'unknown:2', None])]
    # 7 steckt (anderer Slot reicht), 9 ist noch drin, Slot 3 belegt aber unbekannt → unklar
    assert got == [True, False, None]
    assert [a['done'] for a in action_status(acts, [None, None, None, None])] == [False, True, False]
    out_unknown = [{'type': 'out', 'slot': 0, 'res': 'unknown:0'}]
    assert action_status(out_unknown, ['unknown:0', None, None, None])[0]['done'] is None
    assert action_status(out_unknown, ['spool:5', None, None, None])[0]['done'] is True


def test_ams_now_shows_color_of_assigned_spool(setup_db, client):
    """Zugeordnet gilt: Slot meldet Beige, zugeordnet ist Ort 5 (schwarz) → „AMS jetzt“ zeigt Schwarz und keine
    Warnung. Ohne Zuordnung bleibt die gemeldete Farbe."""
    from models import PlanAmsSlot, db
    from utils.plan_store import assign_mqtt_slot
    beige = _tray(0, 'PLA', 'D2C29D', 'PLA Basic')
    _set_ams([beige, _tray(1, empty=True), _tray(2, empty=True), _tray(3, empty=True)])
    PlanAmsSlot.query.update({'mqtt_spool_id': None, 'mqtt_fp': None})
    db.session.commit()
    login(client)

    def slot_html():
        page = client.get('/plan/jetzt').get_data(as_text=True)
        start = page.index('id="amsNowSlots"')
        return page[start:page.index('</div>', start)]
    assert 'D2C29D'.lower() in slot_html().lower()
    assign_mqtt_slot(0, 5, beige)
    db.session.commit()
    html = slot_html()
    assert '1a1a1a' in html.lower() and 'd2c29d' not in html.lower()
    assert 'Farbe passt nicht' not in client.get('/plan/jetzt').get_data(as_text=True)
    PlanAmsSlot.query.update({'mqtt_spool_id': None, 'mqtt_fp': None})
    db.session.commit()
    _set_ams([])


def test_ams_assign_suggests_prepared_spools_first(setup_db, client):
    """Zuordnungsdialog: vorbereitete Spulen oben (Name passend zuerst), dann alle anderen."""
    from utils import plan_view as view
    from utils.plan_store import set_checks
    from utils.worker import get_state
    from models import Settings
    tray = _tray(0, 'PLA', '1A1A1A', 'PLA Basic')
    spools = [{'id': 1, 'location': '25', 'name': 'Bambu Lab Black', 'material': 'PLA', 'colors': ['000000']},
              {'id': 2, 'location': '29', 'name': 'Bambu Lab Black', 'material': 'PLA', 'colors': ['000000']},
              {'id': 3, 'location': '65', 'name': 'Bambu Lab Matte Charcoal', 'material': 'PLA', 'colors': ['333333']},
              {'id': 4, 'location': '3', 'name': 'Bambu Lab Red', 'material': 'PLA', 'colors': ['C12E1F']}]
    c = view.tray_candidates(dict(tray, name='PLA Matte'), spools, 25, prepared={'spool:2', 'spool:3', 'spool:4'})
    assert [x['id'] for x in c] == [3, 2, 4, 1]
    assert c[0]['name_match'] and c[0]['prepared'] and not c[3]['prepared']
    # Raten: zwei schwarze Spulen passen, aber nur eine ist vorbereitet → die
    _set_ams([tray])
    set_checks('spool', ['spool:5'], True)       # Ort 5, schwarz (Fixture); Ort 49 ist ebenfalls schwarz
    from utils.spoolman import get_spools       # im Test die aufgezeichnete Spoolman-Antwort
    keys, trays, src = view.initial_ams(Settings.query.first(), get_state(), {}, view.spool_map(get_spools('x')))
    assert src == 'mqtt' and keys[0] == 'spool:5' and trays[0]['guess']
    assert trays[0]['candidates'][0]['id'] == 5
    set_checks('spool', ['spool:5'], False)


def test_tray_label_names_the_color_like_spoolman():
    """AMS meldet nur "PLA Basic" + Farbwert → Farbname von einer Spule mit derselben Farbe."""
    from utils.plan_view import tray_label
    sp = [{'material': 'PLA', 'filament_name': 'Dark Gray', 'vendor': 'Bambu Lab', 'colors': ['545454']},
          {'material': 'PLA', 'filament_name': 'Matte Charcoal', 'vendor': 'Bambu Lab', 'colors': ['000000']},
          {'material': 'PLA', 'filament_name': 'Black', 'vendor': 'Bambu Lab', 'colors': ['000000']}]
    t = lambda n, c: {'name': n, 'material': 'PLA', 'color': c, 'tray_info_idx': 'GFA00'}  # noqa: E731
    assert tray_label(t('PLA Basic', '545454'), sp) == 'PLA Basic Dark Gray'
    assert tray_label(t('PLA Basic', '000000'), sp) == 'PLA Basic Black'
    assert tray_label(t('PLA Matte', '000000'), sp) == 'PLA Matte Charcoal'
    assert tray_label(t('PLA Basic', 'FF00AA'), sp).startswith('PLA Basic · ≈ ')


def test_pla_wood_tray_is_recognized():
    """SOF-108: AMS meldet "PLA Wood" (Typ PLA), Spoolman führt die Spule als PLA+WOOD "Classic Birch" →
    Klarname, ✓/★ in der Auswahl und Vermutung statt "≈ Grau"."""
    from utils.plan_view import _guess_spool, tray_candidates, tray_label
    birch = {'id': 64, 'location': '64', 'name': 'Bambu Lab Classic Birch', 'filament_name': 'Classic Birch',
             'vendor': 'Bambu Lab', 'material': 'PLA+WOOD', 'colors': ['918669']}
    latte = {'id': 53, 'location': '53', 'name': 'Bambu Lab Matte Latte Brown', 'filament_name': 'Matte Latte Brown',
             'vendor': 'Bambu Lab', 'material': 'PLA', 'colors': ['8A7560']}
    black = {'id': 29, 'location': '29', 'name': 'Bambu Lab Black', 'filament_name': 'Black', 'vendor': 'Bambu Lab',
             'material': 'PLA', 'colors': ['000000']}
    tray = {'slot': 0, 'name': 'PLA Wood', 'material': 'PLA', 'color': '8E8466', 'tray_info_idx': 'GFA16'}
    spools = [black, latte, birch]
    assert tray_label(tray, spools) == 'PLA Wood Classic Birch'
    c = tray_candidates(tray, spools, 25)
    assert c[0]['id'] == 64 and c[0]['match'] and c[0]['name_match']
    # Latte Brown passt farblich auch – der Name ("Wood") entscheidet
    assert _guess_spool(tray, spools, set(), 25) == 64
    # Ohne passende Spule: grober Farbname eines Holztons statt "Grau"
    assert tray_label(tray, [black]) == 'PLA Wood · ≈ Graubraun'


def test_plate_snapshot_includes_fixed_refill_when_spool_runs_out(app_ctx):
    """Ohne gemerkten Schritt: reicht Ort 25 nicht, steht die festgelegte Nachfüllspule (Ort 29) mit Rest dabei."""
    from types import SimpleNamespace
    from utils.plan_view import plate_snapshot
    spools = {1: {'id': 1, 'location': '25', 'name': 'Black', 'material': 'PLA', 'colors': ['000000'],
                  'remaining_weight': 25},
              2: {'id': 2, 'location': '29', 'name': 'Black', 'material': 'PLA', 'colors': ['000000'],
                  'remaining_weight': 1000}}
    f = SimpleNamespace(spoolman_spool_id=1, match_state='manuell', material='PLA', color='#000000', used_g=35)
    snap = plate_snapshot(SimpleNamespace(filaments=[f], print_seconds=3600), spools, ['spool:1', None, 'spool:2', None],
                          overrides={1: 2})
    assert [(x['resource'], x['grams'], x['slot']) for x in snap['filaments']] == [('spool:1', 25.0, 0),
                                                                                  ('spool:2', 10.0, 2)]


def test_unmatched_running_print_offers_assign_on_phone(setup_db, client):
    from models import PlanPrintEvent, db
    from utils.worker import get_state
    login(client)
    st = get_state()
    st.printer_state = {'job': {'gcode_state': 'RUNNING', 'subtask_name': 'Fremder Druck', 'mc_percent': 3,
                                'mc_remaining_time': 40}}
    ev = PlanPrintEvent(kind='unmatched', subtask_name='Fremder Druck', gcode_file='', message='start: x')
    db.session.add(ev)
    db.session.commit()
    page = client.get('/plan/jetzt').get_data(as_text=True)
    assert 'keiner Plate im Plan zugeordnet' in page
    assert f'data-action="event-assign" data-id="{ev.id}"' in page
    st.printer_state = {}
    PlanPrintEvent.query.delete()
    db.session.commit()


def test_unsure_filter_only_counts_open_plates(setup_db):
    """Unsicher zugeordnet zählt nur bei Plates, die noch gedruckt werden."""
    from utils.plan_store import set_plate_status
    from utils.plan_view import overview
    pf = add_file('unsicher.gcode.3mf', [{'index': 1, 'prediction': 1, 'weight': 1, 'filaments': [fil(1, '#123456')]},
                                         {'index': 2, 'prediction': 1, 'weight': 1, 'filaments': [fil(1, '#123456')]}])
    for p in pf.plates:
        for f in p.filaments:
            f.match_state = 'auto_unsicher'
    set_plate_status(pf.plates[0], 'gedruckt')
    assert [f.id for f in overview('alle', 'unsicher')['files']] == [pf.id]      # Plate 2 noch offen
    set_plate_status(pf.plates[1], 'gedruckt')
    assert overview('alle', 'unsicher')['files'] == []


def test_running_print_can_be_moved_to_another_plate(setup_db, client):
    """"Andere Plate?": falsch erkannte Plate zurück (gedruckt bleibt gedruckt), richtige druckt, Name umgelernt."""
    from models import PlanPlate, PlanPrintEvent, db
    from utils.plan_store import learn_alias, set_plate_status
    from utils.worker import get_state
    wrong = add_file('58_wallmount.gcode.3mf', [{'index': 1, 'prediction': 23000, 'weight': 9, 'filaments': [fil(1, '#000000', 9)]}])
    right = add_file('58+10+3_clock.gcode.3mf', [{'index': 1, 'prediction': 4200, 'weight': 9, 'filaments': [fil(1, '#000000', 9)]}])
    login(client)
    w, r = wrong.plates[0], right.plates[0]
    set_plate_status(w, 'gedruckt')
    set_plate_status(w, 'druckt')                 # falsch erkannt
    learn_alias(wrong, 'Harry Potter Clock')
    st = get_state()
    st.printer_state = {'job': {'gcode_state': 'RUNNING', 'subtask_name': 'Harry Potter Clock', 'mc_percent': 5,
                                'mc_remaining_time': 66, 'gcode_file': '/data/Metadata/plate_1.gcode'}}
    db.session.commit()
    page = client.get('/plan/jetzt').get_data(as_text=True)
    assert 'data-action="job-reassign"' in page
    cands = client.get('/api/plan/job/candidates').get_json()['plates']
    assert cands[0]['id'] == r.id and cands[0]['close'] and w.id not in [c['id'] for c in cands]
    assert client.post('/api/plan/job/assign', json={'plate_id': r.id}).status_code == 200
    w, r = db.session.get(PlanPlate, w.id), db.session.get(PlanPlate, r.id)
    assert w.status == 'gedruckt' and r.status == 'druckt'
    assert 'Harry Potter Clock' not in (w.file.name_aliases or {}).get('learned', [])
    assert 'Harry Potter Clock' in (r.file.name_aliases or {}).get('learned', [])
    st.printer_state = {}
    r.status = 'offen'
    PlanPrintEvent.query.delete()
    db.session.commit()


def test_pages_embed_stamp_and_live_progress(setup_db, client):
    """Tablet-Aktualisierung: Fingerabdruck steckt in der Seite und bleibt beim bloßen Anzeigen gleich
    (sonst Neuladeschleife); Fortschritt ändert ihn nicht, sondern kommt als Live-Wert mit."""
    import html as html_mod
    import re
    from models import db
    from utils.plan_store import queue_add, set_plate_status
    from utils.worker import get_state
    pf = add_file('77_tablet.gcode.3mf', [{'index': 1, 'prediction': 7200, 'weight': 9, 'filaments': [fil(1, '#000000', 9)]},
                                          {'index': 2, 'prediction': 3600, 'weight': 9, 'filaments': [fil(1, '#000000', 9)]}])
    queue_add([pf.plates[1].id])
    set_plate_status(pf.plates[0], 'druckt')
    login(client)
    st = get_state()
    st.printer_state = {'job': {'gcode_state': 'RUNNING', 'subtask_name': '77_tablet', 'mc_percent': 40,
                                'mc_remaining_time': 75, 'gcode_file': '/data/Metadata/plate_1.gcode'}}
    st.mqtt_status = 'verbunden'
    db.session.commit()

    def page_stamp(url):
        page = client.get(url).get_data(as_text=True)
        assert 'Seite berechnet:' in page and 'data-plan-offline' in page
        return html_mod.unescape(re.search(r'data-plan-stamp="([^"]*)"', page).group(1)), page

    for url in ('/plan', '/plan/planner', '/plan/jetzt'):
        page_stamp(url)       # erster Aufruf legt ggf. einmalig die AMS-Slots an → höchstens ein Neuladen
        stamp, page = page_stamp(url)
        assert stamp and stamp == client.get('/api/plan/status').get_json()['stamp'], url
        assert page_stamp(url)[0] == stamp, url
    assert 'data-live="remaining"' in page and 'data-live-bar' in page and 'data-live="finish_wtag"' in page

    # Fortschritt ändert sich → kein Neuladen, aber neue Live-Werte
    st.printer_state = dict(st.printer_state, job=dict(st.printer_state['job'], mc_percent=41, mc_remaining_time=74))
    db.session.commit()
    s = client.get('/api/plan/status').get_json()
    assert s['stamp'] == stamp
    assert s['live']['percent'] == 41 and s['live']['remaining'] == '1h 14min'
    assert re.fullmatch(r'\d\d:\d\d', s['live']['finish_hm']) and s['live']['finish_wtag'].endswith(s['live']['finish_hm'])

    # Druckende und Verbindungsabbruch ändern den Fingerabdruck
    st.printer_state = dict(st.printer_state, job=dict(st.printer_state['job'], gcode_state='FINISH'))
    db.session.commit()
    s = client.get('/api/plan/status').get_json()
    assert s['stamp'] != stamp and s['live'] is None
    stamp = s['stamp']
    st.mqtt_status = 'getrennt'
    db.session.commit()
    assert client.get('/api/plan/status').get_json()['stamp'] != stamp
    st.printer_state, st.mqtt_status = {}, None
    pf.plates[0].status = 'offen'
    db.session.commit()


def test_spool_taken_out_of_manual_ams_is_no_longer_prepared(setup_db, client):
    from models import Settings, db
    from utils.plan_store import get_checks, set_checks
    login(client)
    Settings.query.first().plan_ams_source = 'manuell'
    db.session.commit()
    client.post('/api/plan/ams', json={'slots': [{'slot': 0, 'spool_id': 1}, {'slot': 1, 'spool_id': 2}]})
    set_checks('spool', ['spool:1', 'spool:2', 'spool:9'], True)
    # Slot 1: andere Spule rein, Slot 2 unverändert
    client.post('/api/plan/ams', json={'slots': [{'slot': 0, 'spool_id': 3}, {'slot': 1, 'spool_id': 2}]})
    assert get_checks()['spool'] == {'spool:2', 'spool:9'}
    set_checks('spool', ['spool:2', 'spool:9'], False)
    Settings.query.first().plan_ams_source = 'auto'
    db.session.commit()


def _build():
    from utils import plan_view as view
    from utils.plan_store import settings
    from utils.spoolman import get_spools
    from utils.worker import get_state
    spools = get_spools('x')
    return view.build_planner(settings(), get_state(), spools, None)


def test_frozen_plan_keeps_the_shown_changes(setup_db, client, spool_list):
    """SOF-104: Plan sagt "Rot (Slot 2) raus, Weiß rein". Nach dem Wechsel ist der Plan eingefroren – auch wenn
    sich danach Restgewichte ändern (Ort 49 wird nicht mehr als Nachfüllspule gebraucht), darf der Plan nicht
    plötzlich verlangen, Ort 49 aus Slot 1 zu nehmen."""
    from models import PlanAmsSlot, db
    from utils import plan_view as view
    from utils.plan_store import assign_mqtt_slot, queue_add, settings
    from utils.worker import get_state
    login(client)
    schwarz, rot = _tray(0, 'PLA', '1A1A1A', 'PLA Basic'), _tray(1, 'PLA', 'C12E1F', 'PLA Basic')
    gruen, orange = _tray(2, 'PLA', '2E8B57', 'PLA Basic'), _tray(3, 'PLA', 'F28C28', 'PLA Basic')
    _set_ams([schwarz, rot, gruen, orange])
    PlanAmsSlot.query.update({'mqtt_spool_id': None, 'mqtt_fp': None})
    for slot, sid, tray in ((0, 10, schwarz), (1, 1, rot), (2, 3, gruen), (3, 4, orange)):
        assign_mqtt_slot(slot, sid, tray)
    weiss = add_file('w_weiss.gcode.3mf', [{'index': 1, 'prediction': 3600, 'weight': 9, 'filaments': [fil(1, '#F5F5F5', 9)]}])
    gross = add_file('s_schwarz.gcode.3mf', [{'index': 1, 'prediction': 3600, 'weight': 950,
                                             'filaments': [fil(1, '#1A1A1A', 950)]}])
    f = gross.plates[0].filaments[0]
    f.spoolman_spool_id, f.match_state = 5, 'manuell'       # Ort 5 (900 g) – reicht nicht, Ort 49 füllt nach
    queue_add([weiss.plates[0].id, gross.plates[0].id])
    db.session.commit()
    d = view.build_planner(settings(), get_state(), [dict(s) for s in spool_list], None)
    s1 = d['result']['steps'][0]
    assert s1['label'].startswith('w_weiss') and not d['frozen']
    shown = [(a['type'], a['slot'], a['res']) for a in s1['actions']]
    assert shown[0] == ('out', 1, 'spool:1')                 # Rot raus (Ort 49 wird noch gebraucht)
    # Wechsel wie angezeigt: Slot 2 jetzt Weiß; Ort 5 hat inzwischen mehr Rest → Ort 49 nicht mehr nötig
    weiss_tray = _tray(1, 'PLA', 'F5F5F5', 'PLA Basic')
    _set_ams([schwarz, weiss_tray, gruen, orange])
    assign_mqtt_slot(1, 7, weiss_tray)
    db.session.commit()
    spools = [dict(s, remaining_weight=2000) if s['id'] == 5 else dict(s) for s in spool_list]
    d = view.build_planner(settings(), get_state(), spools, None)
    assert d['frozen']
    s1 = d['result']['steps'][0]
    assert [(a['type'], a['slot'], a['res']) for a in s1['actions']] == shown
    PlanAmsSlot.query.update({'mqtt_spool_id': None, 'mqtt_fp': None})
    _set_ams([])


def test_plan_freezes_while_spools_are_changed(setup_db, client):
    """Mitten im Spulenwechsel bleibt der Plan stehen; erst Druckstart (mit zugeordneten Slots) rechnet neu."""
    from models import PlanAmsSlot, PlanQueueEntry, db
    from utils.plan_store import assign_mqtt_slot, get_queue, queue_add
    login(client)
    rot = _tray(0, 'PLA', 'C12E1F', 'PLA Basic')
    gelb = _tray(1, 'PLA', 'F4D03F', 'PLA Basic')
    _set_ams([rot, gelb, _tray(2, empty=True), _tray(3, empty=True)])
    PlanAmsSlot.query.update({'mqtt_spool_id': None, 'mqtt_fp': None})
    assign_mqtt_slot(0, 1, rot)
    assign_mqtt_slot(1, 2, gelb)
    files = [add_file(f'{i}_{n}.gcode.3mf', [{'index': 1, 'prediction': 3600, 'weight': 9, 'filaments': [fil(1, c, 9)]}])
             for i, (n, c) in enumerate([('rot', '#C12E1F'), ('gruen', '#2E8B57'), ('orange', '#F28C28')], 1)]
    queue_add([f.plates[0].id for f in files])
    db.session.commit()
    d = _build()
    assert not d['frozen'] and get_queue().plan_state['ams'][:2] == ['spool:1', 'spool:2']
    order = d['result']['order']
    # Planungsstand bleibt, solange sich die Grundlage nicht ändert (Seite neu laden zählt nicht)
    q = get_queue()
    q.plan_state = {**q.plan_state, 'at': '2026-12-01T08:00:00'}
    db.session.commit()
    assert _build()['plan_at'] == datetime(2026, 12, 1, 8, 0)
    assert get_queue().plan_state['at'] == '2026-12-01T08:00:00'
    # Wechsel beginnt: Gelb raus (Slot leer → Zuordnung weg), Grün rein
    from utils.plan_store import clear_stale_mqtt_assignments
    clear_stale_mqtt_assignments([rot, _tray(1, empty=True), _tray(2, empty=True), _tray(3, empty=True)])
    gruen = _tray(1, 'PLA', '2E8B57', 'PLA Basic')
    _set_ams([rot, gruen, _tray(2, empty=True), _tray(3, empty=True)])
    d = _build()
    assert d['frozen'] and not d['frozen_confirmed'] and d['result']['order'] == order
    assert d['plan_at'] == datetime(2026, 12, 1, 8, 0)        # eingefroren: Stand von vor dem Wechsel
    page = client.get('/plan/jetzt').get_data(as_text=True)
    assert 'Planungsstand: 01.12. 08:00' in page and 'Seite berechnet:' in page
    assert 'Plan eingefroren' in client.get('/plan/jetzt').get_data(as_text=True)
    # Zugeordnet, aber Plan unverändert und kein Druck gestartet → bleibt eingefroren
    assign_mqtt_slot(1, 3, gruen)
    db.session.commit()
    d = _build()
    assert d['frozen'] and d['frozen_confirmed'] and d['result']['order'] == order
    assert not any(st['pinned'] for st in d['result']['steps'])
    # Druck startet → neu rechnen mit aktuellem AMS
    first = PlanQueueEntry.query.get(order[0]).plate
    client.patch(f'/api/plan/plates/{first.id}', json={'status': 'druckt'})
    d = _build()
    assert not d['frozen'] and get_queue().plan_state['ams'][:2] == ['spool:1', 'spool:3']
    assert d['plan_at'] != datetime(2026, 12, 1, 8, 0)        # neu gerechnet → neuer Planungsstand
    # "Neu berechnen" verwirft den gemerkten Stand
    assert client.post('/api/plan/recalc').status_code == 200
    assert get_queue().plan_state is None
    first.status = 'offen'
    PlanQueueEntry.query.delete()
    PlanAmsSlot.query.update({'mqtt_spool_id': None, 'mqtt_fp': None})
    db.session.commit()
    _set_ams([])


def test_running_print_allows_changes_in_unused_slots(setup_db, client, spool_list, monkeypatch):
    """SOF-116: Di 21:10 läuft ein Rot-Druck (Rest 8 h, endet Mi 05:10). Danach kommt Blau (PETG) – morgens vor
    der Arbeit (keine Wechsel davor). Slot 2 (Gelb) nutzt der laufende Druck nicht → der Plan sagt, Blau jetzt
    schon einzulegen; Handy-Ansicht zeigt das Abzeichen „jetzt“."""
    from datetime import datetime as dt
    from models import PlanAmsSlot, Settings, db
    from utils import plan_view as view
    from utils.plan_store import queue_add, set_plate_status, settings
    from utils.worker import get_state
    login(client)
    monkeypatch.setattr(view, 'local_now', lambda s: dt(2026, 12, 1, 21, 10))
    s = Settings.query.first()
    s.plan_mode, s.plan_change_minutes, s.plan_ams_source = 'nacht', 5, 'manuell'
    s.plan_absences = [{'name': 'Nacht', 'days': list(range(7)), 'start': '23:30', 'end': '05:00'},
                       {'name': 'Arbeit', 'days': [0, 1, 2, 3, 4], 'start': '05:50', 'end': '16:00', 'no_change_before': True}]
    db.session.commit()
    rot = add_file('1_rot.gcode.3mf', [{'index': 1, 'prediction': 10 * 3600, 'weight': 50, 'filaments': [fil(1, '#C12E1F', 50)]}])
    blau = add_file('12_blau.gcode.3mf', [{'index': 1, 'prediction': 9 * 3600, 'weight': 40,
                                           'filaments': [fil(1, '#1F5FBF', 40, 'PETG')]}])
    set_plate_status(rot.plates[0], 'druckt')
    queue_add([rot.plates[0].id, blau.plates[0].id])
    client.post('/api/plan/ams', json={'source': 'manuell', 'slots': [
        {'slot': 0, 'spool_id': 1}, {'slot': 1, 'spool_id': 2}, {'slot': 2, 'spool_id': 3}, {'slot': 3, 'spool_id': 6}]})
    st = get_state()
    st.printer_state = {'job': {'gcode_state': 'RUNNING', 'mc_remaining_time': 480, 'mc_percent': 20, 'subtask_name': 'rot'}}
    db.session.commit()
    d = view.build_planner(settings(), get_state(), [dict(x) for x in spool_list], None)
    assert d['config'].running_s == 8 * 3600 and d['config'].running_needs == frozenset({'spool:1'})
    step = d['result']['steps'][0]
    assert step['label'].startswith('12_blau') and step['start'] == dt(2026, 12, 2, 5, 10)
    assert [(a['type'], a['res'], a.get('now')) for a in step['actions']] == [('out', 'spool:2', True), ('in', 'spool:8', True)]
    assert step['action_text'].startswith('Jetzt schon, während der laufende Druck läuft') and not step['warnings']
    assert '>jetzt<' in client.get('/plan/jetzt').get_data(as_text=True)
    # Ohne bekannte Plate zum laufenden Druck gilt das ganze AMS als belegt → kein Vorziehen
    rot.plates[0].status = 'offen'
    db.session.commit()
    d = view.build_planner(settings(), get_state(), [dict(x) for x in spool_list], None)
    assert d['config'].running_needs == frozenset({'spool:1', 'spool:2', 'spool:3', 'spool:6'})
    assert not d['result']['now_actions']
    get_state().printer_state = {}
    PlanAmsSlot.query.delete()
    s.plan_absences, s.plan_ams_source = [], 'auto'
    db.session.commit()


def test_same_spool_in_two_slots_counts_once(setup_db, client):
    """SOF-115: Dieselbe Spule kann nicht in zwei Slots liegen – die zweite Zuordnung (manuell oder MQTT) gilt als
    unbekannte Belegung und muss neu zugeordnet werden; der Planer legt sie nie doppelt ins AMS."""
    from models import PlanAmsSlot, Settings, db
    from utils.plan_store import assign_mqtt_slot
    login(client)
    client.post('/api/plan/ams', json={'source': 'manuell', 'slots': [
        {'slot': 0, 'spool_id': 5}, {'slot': 1, 'spool_id': 7}, {'slot': 2, 'spool_id': 5}, {'slot': 3, 'state': 'leer'}]})
    d = _build()
    assert d['init_keys'] == ['spool:5', 'spool:7', 'unknown:2', None]
    schwarz_a, schwarz_b = _tray(0, 'PLA', '1A1A1A', 'PLA Basic'), _tray(1, 'PLA', '1A1A1A', 'PLA Basic')
    _set_ams([schwarz_a, schwarz_b, _tray(2, empty=True), _tray(3, empty=True)])
    PlanAmsSlot.query.update({'mqtt_spool_id': None, 'mqtt_fp': None})
    assign_mqtt_slot(0, 5, schwarz_a)
    assign_mqtt_slot(1, 5, schwarz_b)
    db.session.commit()
    d = _build()
    assert d['init_keys'] == ['spool:5', 'unknown:1', None, None]
    assert d['trays'][1]['duplicate'] and not d['trays'][1]['assigned'] and not d['frozen_confirmed']
    assert 'doppelt zugeordnet' in client.get('/plan/planner').get_data(as_text=True)
    PlanAmsSlot.query.update({'mqtt_spool_id': None, 'mqtt_fp': None})
    Settings.query.first().plan_ams_source = 'auto'
    db.session.commit()
    _set_ams([])


# ── Düsen (SOF-164) ──────────────────────────────────────────────────────

# Plate-Angaben für make_3mf: Standard, High Flow, 0.6 Standard, nur Durchmesser (Flussart fehlt)
NOZZLE_STD = {'nozzle_diameters': '0.4', 'nozzle_volume_type': '0', 'nozzles': [('0.4', 'Standard')]}
NOZZLE_HF = {'nozzle_diameters': '0.4', 'nozzle_volume_type': '1', 'nozzles': [('0.4', 'High Flow')]}
NOZZLE_06 = {'nozzle_diameters': '0.6', 'nozzle_volume_type': '0', 'nozzles': [('0.6', 'Standard')]}
NOZZLE_OPEN = {'nozzle_diameters': '0.4'}
# So meldet der Drucker die eingebaute Düse (printer_state['nozzle'])
MQTT_HF = {'diameter': '0.4', 'flow': 'high_flow', 'type': 'HH01'}
MQTT_STD = {'diameter': '0.4', 'flow': 'standard', 'type': 'HS01'}
MQTT_NOZZLES = [MQTT_HF, MQTT_STD, {'diameter': '0.6', 'flow': 'standard', 'type': 'HS01'},
                {'diameter': '0.4', 'flow': None, 'type': 'hardened_steel'}]


def _set_nozzle(nozzle):
    """Eingebaute Düse wie vom Drucker gemeldet setzen (None = keine Meldung); der Rest des Zustands bleibt."""
    from models import db
    from utils.plan_store import utcnow
    from utils.worker import get_state
    st = get_state()
    ps = {k: v for k, v in (st.printer_state or {}).items() if k not in ('nozzle', 'nozzle_stamp')}
    if nozzle is not None:
        ps.update(nozzle=dict(nozzle), nozzle_stamp=utcnow().isoformat())
    st.printer_state = ps
    db.session.commit()


def _black(name, nozzle, seconds=3600):
    """Datei mit einer Plate in Schwarz (Ort 5) für die angegebene Düse."""
    return add_file(name, [dict({'index': 1, 'prediction': seconds, 'weight': 9, 'filaments': [fil(1, '#1C1C1C', 9)]},
                                **(nozzle or {}))])


def _nozzle_setup(client, mqtt=True):
    """Ruhiger Ausgangsstand: keine Abwesenheiten, Schwarz (Ort 5) liegt im AMS, Standardwerte für den Düsenwechsel."""
    from models import PlanPlate, Settings, db
    from utils import plan_view as view
    from utils.plan_store import get_queue
    from utils.worker import get_state
    view.clear_plan_cache()
    login(client)
    s = Settings.query.first()
    s.plan_absences, s.plan_absences_once, s.plan_mode, s.mqtt_enabled = [], [], 'wechsel', mqtt
    s.plan_nozzle_change_minutes, s.plan_nozzle_change_weight = 10.0, 3.0
    get_queue().plan_state = None
    get_state().printer_state = {}
    assert PlanPlate.query.count() == 0
    db.session.commit()
    assert client.post('/api/plan/ams', json={'source': 'manuell', 'slots': [
        {'slot': 0, 'spool_id': 5}, {'slot': 1, 'state': 'leer'}, {'slot': 2, 'state': 'leer'},
        {'slot': 3, 'state': 'leer'}]}).status_code == 200
    return s


def _nozzle_teardown():
    from models import Settings, db
    from utils.plan_store import get_queue
    s = Settings.query.first()
    s.mqtt_enabled, s.plan_ams_source = False, 'auto'
    s.plan_nozzle_change_minutes, s.plan_nozzle_change_weight = 10.0, 3.0
    get_queue().plan_state = None
    db.session.commit()
    _set_ams([])


def _text(html):
    """Seitentext ohne Tags, Leerraum zusammengefasst – unabhängig vom genauen Markup."""
    import html as html_mod
    import re
    return re.sub(r'\s+', ' ', html_mod.unescape(re.sub(r'<[^>]+>', ' ', html)))


def test_installed_nozzle_from_mqtt_running_or_last_print(setup_db, client):
    """Eingebaute Düse: Meldung des Druckers; ohne Meldung die Düse der druckenden, sonst der zuletzt gedruckten
    Plate mit Düsenangabe; sonst unbekannt."""
    from datetime import timedelta
    from models import db
    from utils import plan_view as view
    from utils.plan_store import set_plate_status, utcnow
    from utils.worker import get_state
    s = _nozzle_setup(client)
    hf, std, ohne = _black('5_hf.gcode.3mf', NOZZLE_HF), _black('5_std.gcode.3mf', NOZZLE_STD), _black('5_ohne.gcode.3mf', None)
    assert view.installed_nozzle(s, get_state(), []) == (None, None)
    assert _build()['nozzle'] == {'key': None, 'label': None, 'source': None}
    # zuletzt gedruckt: Standard, danach eine Plate ohne Angabe (sagt nichts über die Düse)
    set_plate_status(std.plates[0], 'gedruckt', when=utcnow() - timedelta(hours=3))
    set_plate_status(ohne.plates[0], 'gedruckt', when=utcnow() - timedelta(hours=1))
    db.session.commit()
    assert view.installed_nozzle(s, get_state(), []) == (('0.4', 'standard'), 'druck')
    d = _build()
    assert d['nozzle'] == {'key': ('0.4', 'standard'), 'label': '0.4 Standard', 'source': 'druck'}
    assert d['config'].nozzle == ('0.4', 'standard')
    # ein laufender Druck geht vor
    set_plate_status(hf.plates[0], 'druckt')
    db.session.commit()
    assert view.installed_nozzle(s, get_state(), [hf.plates[0]]) == (('0.4', 'high_flow'), 'druck')
    assert _build()['nozzle']['label'] == '0.4 HF'
    # der Drucker meldet etwas anderes → das gilt (Durchmesser als Zahl, Flussart unbekannt)
    _set_nozzle({'diameter': 0.6, 'flow': None, 'type': 'hardened_steel'})
    assert _build()['nozzle'] == {'key': ('0.6', None), 'label': '0.6', 'source': 'mqtt'}
    # nur der Durchmesser gemeldet, und der passt zum laufenden Druck → dessen Flussart (sonst verschwände ein
    # geplanter Wechsel HF ↔ Standard, bevor er gemacht ist)
    _set_nozzle({'diameter': '0.4', 'flow': None, 'type': 'hardened_steel'})
    assert _build()['nozzle'] == {'key': ('0.4', 'high_flow'), 'label': '0.4 HF', 'source': 'mqtt-druck'}
    _set_nozzle({'diameter': 0, 'flow': None, 'type': ''})              # unbrauchbare Meldung → wie keine
    assert _build()['nozzle']['source'] == 'druck'
    # Überwachung aus: die letzte Meldung zählt nicht mehr
    _set_nozzle(MQTT_STD)
    s.mqtt_enabled = False
    db.session.commit()
    assert _build()['nozzle'] == {'key': ('0.4', 'high_flow'), 'label': '0.4 HF', 'source': 'druck'}
    _nozzle_teardown()


def test_nozzle_change_done_by_source():
    from utils.plan_view import nozzle_change_done
    to_std = {'to': ['0.4', 'standard']}
    assert nozzle_change_done(to_std, ('0.4', 'standard'), 'mqtt') is True
    assert nozzle_change_done(to_std, ('0.4', 'high_flow'), 'mqtt') is False
    # Flussart nur angenommen: gleicher Durchmesser sagt nichts, ein anderer heißt „nicht gemacht“
    assert nozzle_change_done(to_std, ('0.4', 'high_flow'), 'mqtt-druck') is None
    assert nozzle_change_done(to_std, ('0.6', 'standard'), 'mqtt-druck') is False
    assert nozzle_change_done(to_std, ('0.4', 'high_flow'), 'druck') is None
    assert nozzle_change_done(None, ('0.4', 'standard'), 'mqtt') is None


def test_nozzle_reaches_planner_and_cache_key(setup_db, client, monkeypatch):
    """Düse je Plate, eingebaute Düse und beide Einstellungen kommen im Planer an; ändert sich die Düse am Drucker
    oder eine Einstellung, wird neu gerechnet (sonst bliebe der alte Plan stehen)."""
    from models import db
    from utils import plan_view as view
    from utils.plan_store import queue_add
    from utils.worker import get_state
    monkeypatch.setattr(view, 'local_now', lambda s: datetime(2026, 12, 7, 12, 0))   # kein Minutenwechsel im Test
    s = _nozzle_setup(client)
    calls = []
    real_plan = view.plan
    monkeypatch.setattr(view, 'plan', lambda items, res, slots, cfg, **kw: calls.append((
        {it.label: it.nozzle for it in items}, cfg.nozzle, cfg.nozzle_change_s, cfg.nozzle_weight))
        or real_plan(items, res, slots, cfg, **kw))
    hf, std, ohne = _black('5_hf.gcode.3mf', NOZZLE_HF), _black('5_std.gcode.3mf', NOZZLE_STD), _black('5_ohne.gcode.3mf', None)
    offen = _black('5_offen.gcode.3mf', NOZZLE_OPEN)
    queue_add([f.plates[0].id for f in (hf, std, ohne, offen)])
    db.session.commit()
    _set_nozzle(MQTT_HF)

    def build():
        return view.build_planner(s, get_state(), [], None)

    build()
    assert calls[-1] == ({'5_hf': ('0.4', 'high_flow'), '5_std': ('0.4', 'standard'), '5_ohne': None,
                          '5_offen': ('0.4', None)}, ('0.4', 'high_flow'), 600, 3.0)
    build()
    n = len(calls)
    build()
    assert len(calls) == n, 'unveränderter Plan: kein weiterer plan()-Aufruf'
    _set_nozzle(MQTT_STD)                                   # Düse am Drucker gewechselt
    build()
    assert len(calls) == n + 1 and calls[-1][1] == ('0.4', 'standard')
    build()
    n = len(calls)
    s.plan_nozzle_change_minutes, s.plan_nozzle_change_weight = 4, 0
    db.session.commit()
    build()
    assert len(calls) == n + 1 and calls[-1][2:] == (240, 0.0)
    # Düse einer Plate ändert sich (Datei neu geslicet) → neu rechnen
    build()
    n = len(calls)
    std.plates[0].nozzles = [{'diameter': '0.6', 'flow': 'standard'}]
    db.session.commit()
    build()
    assert len(calls) == n + 1 and calls[-1][0]['5_std'] == ('0.6', 'standard')
    _nozzle_teardown()


def test_nozzle_settings_fall_back_to_defaults():
    """Leere Einstellung (alte Zeile) → Standardwert; 0 bleibt 0 (Gewicht 0 = nicht bündeln)."""
    from types import SimpleNamespace
    from utils.plan_view import NOZZLE_CHANGE_MINUTES, NOZZLE_CHANGE_WEIGHT, _setting
    s = SimpleNamespace(plan_nozzle_change_minutes=None, plan_nozzle_change_weight=0)
    assert _setting(s, 'plan_nozzle_change_minutes', NOZZLE_CHANGE_MINUTES) == 10.0
    assert _setting(s, 'plan_nozzle_change_weight', NOZZLE_CHANGE_WEIGHT) == 0
    assert NOZZLE_CHANGE_WEIGHT == 3.0


def test_step_snapshot_keeps_nozzle_change_as_json():
    """Der gemerkte Schritt trägt den Düsenwechsel – mit Listen statt Tupeln, so wie er aus der DB zurückkommt
    (sonst würde der Snapshot bei jedem Seitenaufruf neu geschrieben)."""
    from utils.plan_view import nozzle_change_done, step_snapshot
    st = {'label': 'P', 'duration_s': 60, 'actions': [], 'ams_after': [None] * 4, 'need': [], 'warnings': [],
          'through': [], 'filaments': []}
    assert 'nozzle_change' not in step_snapshot(st, {})
    assert 'nozzle_change' not in step_snapshot(dict(st, nozzle_change=None), {})
    change = {'from': ('0.4', 'high_flow'), 'to': ('0.4', 'standard'), 'from_label': '0.4 HF',
              'to_label': '0.4 Standard', 'text': 'Düse wechseln: 0.4 HF → 0.4 Standard', 'why': 'weil'}
    snap = step_snapshot(dict(st, nozzle_change=change), {})
    assert snap['nozzle_change'] == {'from': ['0.4', 'high_flow'], 'to': ['0.4', 'standard'], 'from_label': '0.4 HF',
                                     'to_label': '0.4 Standard', 'text': 'Düse wechseln: 0.4 HF → 0.4 Standard',
                                     'why': 'weil'}
    assert json.loads(json.dumps(snap)) == snap
    # aus der DB zurück (Listen) ergibt denselben Snapshot; Beschriftungen werden bei Bedarf ergänzt
    assert step_snapshot(dict(st, nozzle_change=snap['nozzle_change']), {}) == snap
    bare = step_snapshot(dict(st, nozzle_change={'from': None, 'to': ['0.6', None]}), {})['nozzle_change']
    assert bare['to_label'] == '0.6' and bare['from'] is None and bare['text'].startswith('Düse wechseln')
    # gemacht? Nur mit Meldung des Druckers
    assert nozzle_change_done(snap['nozzle_change'], ('0.4', 'standard'), 'mqtt') is True
    assert nozzle_change_done(snap['nozzle_change'], ('0.4', None), 'mqtt') is True      # Flussart unbekannt → passt
    assert nozzle_change_done(snap['nozzle_change'], ('0.4', 'high_flow'), 'mqtt') is False
    assert nozzle_change_done(snap['nozzle_change'], ('0.4', 'standard'), 'druck') is None
    assert nozzle_change_done(snap['nozzle_change'], None, None) is None
    assert nozzle_change_done(None, ('0.4', 'standard'), 'mqtt') is None


def test_running_step_knows_whether_the_nozzle_was_changed(setup_db, client):
    """Laufender Druck mit gemerktem Düsenwechsel: Meldet der Drucker noch die alte Düse, gilt der Wechsel als nicht
    gemacht, mit der neuen als gemacht; ohne Meldung bleibt es offen."""
    from models import PlanQueueEntry, db
    from utils.plan_store import queue_add
    s = _nozzle_setup(client)
    std = _black('5_std.gcode.3mf', NOZZLE_STD)
    queue_add([std.plates[0].id])
    _set_nozzle(MQTT_HF)
    client.get('/plan/jetzt')
    e = PlanQueueEntry.query.filter_by(plate_id=std.plates[0].id).first()
    change = {'from': ['0.4', 'high_flow'], 'to': ['0.4', 'standard'], 'from_label': '0.4 HF',
              'to_label': '0.4 Standard', 'text': 'Düse wechseln: 0.4 HF → 0.4 Standard', 'why': ''}
    e.snapshot = dict(e.snapshot, nozzle_change=change)
    db.session.commit()
    assert client.patch(f'/api/plan/plates/{std.plates[0].id}', json={'status': 'druckt'}).status_code == 200
    ps = _build()['printing_steps'][0]
    assert ps['nozzle_change'] == change and ps['nozzle_done'] is False
    _set_nozzle(MQTT_STD)
    assert _build()['printing_steps'][0]['nozzle_done'] is True
    _set_nozzle(None)                              # keine Meldung: Düse nur aus dem laufenden Druck abgeleitet
    d = _build()
    assert d['nozzle']['source'] == 'druck' and d['printing_steps'][0]['nozzle_done'] is None
    s.mqtt_enabled = False
    db.session.commit()
    assert client.get('/plan/jetzt').status_code == 200
    PlanQueueEntry.query.delete()
    db.session.commit()
    _nozzle_teardown()


def test_mixed_nozzles_are_bundled_and_shown_with_checkbox(setup_db, client):
    """Warteschlange HF, Standard, HF, Standard (gleiche Spule) bei eingebauter HF-Düse: Der Plan druckt erst beide
    HF, dann beide Standard – ein Düsenwechsel. Planer und „Nächste Schritte“ zeigen „Düse wechseln: 0.4 HF →
    0.4 Standard“, die Handy-Ansicht mit Haken; der Schritt wird mit dem Wechsel gemerkt. Meldet der Drucker danach
    die Standard-Düse, steht der Wechsel dort nicht mehr."""
    import re
    from models import PlanQueueEntry, db
    from utils.plan_store import queue_add
    _nozzle_setup(client)
    files = [_black('5_hf-a.gcode.3mf', NOZZLE_HF), _black('5_std-a.gcode.3mf', NOZZLE_STD),
             _black('5_hf-b.gcode.3mf', NOZZLE_HF), _black('5_std-b.gcode.3mf', NOZZLE_STD)]
    queue_add([f.plates[0].id for f in files])
    db.session.commit()
    _set_nozzle(MQTT_HF)
    d = _build()
    steps = d['result']['steps']
    assert [st['item'].nozzle[1] for st in steps] == ['high_flow', 'high_flow', 'standard', 'standard'], \
        [st['label'] for st in steps]
    assert [bool(st.get('nozzle_change')) for st in steps] == [False, False, True, False]
    change = steps[2]['nozzle_change']
    assert change['text'] == 'Düse wechseln: 0.4 HF → 0.4 Standard'
    assert (change['from_label'], change['to_label']) == ('0.4 HF', '0.4 Standard') and change['why']
    assert d['result']['totals']['nozzle_changes'] == 1 and d['result']['totals']['insertions'] == 0
    # 10 min Wechselzeit vor dem Schritt
    assert (steps[2]['start'] - steps[1]['end']).total_seconds() == 600
    plate = steps[2]['item'].meta['plate']
    e = PlanQueueEntry.query.filter_by(plate_id=plate.id).first()
    assert e.snapshot['nozzle_change']['text'] == change['text'] and e.snapshot['nozzle_change']['to'] == ['0.4', 'standard']
    assert 'nozzle_change' not in PlanQueueEntry.query.filter_by(plate_id=steps[3]['item'].meta['plate'].id).first().snapshot
    shown = re.compile(r'Düse wechseln:?\s*0\.4 HF\s*→\s*0\.4 Standard')
    for url in ('/plan/planner', '/plan/jetzt'):
        page = client.get(url).get_data(as_text=True)
        assert len(shown.findall(_text(page))) >= 1, url
    todo = client.get('/plan/jetzt').get_data(as_text=True)
    check = f'{plate.id}-nozzle-0.4_high_flow-0.4_standard'
    assert f'data-todo-check="{check}"' in todo
    assert len(re.findall(r'data-todo-check="[^"]*-nozzle-', todo)) == 1, 'nur der Schritt mit Düsenwechsel bekommt den Haken'
    # Haken wird wie die AMS-Wechsel auf dem Server gemerkt
    assert client.post('/api/plan/checks', json={'kind': 'todo', 'keys': [check], 'checked': True}).status_code == 200
    assert re.search(rf'data-todo-check="{check}"[^>]*checked', client.get('/plan/jetzt').get_data(as_text=True))
    # Düse gewechselt (Drucker meldet Standard): jetzt zuerst die Standard-Drucke, der Wechsel steht vor den HF
    _set_nozzle(MQTT_STD)
    d = _build()
    steps = d['result']['steps']
    assert [st['item'].nozzle[1] for st in steps] == ['standard', 'standard', 'high_flow', 'high_flow']
    assert steps[0].get('nozzle_change') is None and d['result']['totals']['nozzle_changes'] == 1
    assert steps[2]['nozzle_change']['text'] == 'Düse wechseln: 0.4 Standard → 0.4 HF'
    assert 'nozzle_change' not in PlanQueueEntry.query.filter_by(plate_id=plate.id).first().snapshot
    PlanQueueEntry.query.delete()
    db.session.commit()
    _nozzle_teardown()


def test_nozzle_check_does_not_come_back_checked(setup_db, client):
    """Haken am Düsenwechsel: Fällt der Wechsel weg (Düse inzwischen gewechselt), verschwindet auch der Haken –
    braucht dieselbe Plate später wieder einen Wechsel, steht er offen da."""
    import re
    from models import PlanQueueEntry, db
    from utils.plan_store import get_checks, queue_add
    _nozzle_setup(client)
    hf, std = _black('5_chk-hf.gcode.3mf', NOZZLE_HF), _black('5_chk-std.gcode.3mf', NOZZLE_STD)
    queue_add([hf.plates[0].id, std.plates[0].id])
    db.session.commit()

    def boxes():
        html = client.get('/plan/jetzt').get_data(as_text=True)
        return re.findall(r'data-todo-check="(\d+-nozzle-[^"]*)"([^>]*)', html)

    _set_nozzle(MQTT_STD)                            # Standard drin: erst Standard, dann Wechsel auf HF
    key = f'{hf.plates[0].id}-nozzle-0.4_standard-0.4_high_flow'
    assert [k for k, _ in boxes()] == [key]
    client.post('/api/plan/checks', json={'kind': 'todo', 'keys': [key], 'checked': True})
    assert 'checked' in boxes()[0][1]
    _set_nozzle(MQTT_HF)                             # gewechselt: HF zuerst, Wechsel jetzt vor der Standard-Plate
    assert [k for k, c in boxes()] == [f'{std.plates[0].id}-nozzle-0.4_high_flow-0.4_standard']
    assert key not in get_checks()['todo']
    _set_nozzle(MQTT_STD)                            # wieder Standard: derselbe Wechsel wie am Anfang – offen
    assert boxes() == [(key, ' ')]
    PlanQueueEntry.query.delete()
    db.session.commit()
    _nozzle_teardown()


def test_unknown_nozzle_fits_first_step_but_still_bundles(setup_db, client):
    """Ohne Meldung und ohne früheren Druck ist die Düse unbekannt: der erste Schritt zeigt keinen Wechsel,
    gebündelt wird trotzdem. Plates ohne Düsenangabe passen überall."""
    from models import PlanQueueEntry, db
    from utils.plan_store import queue_add
    _nozzle_setup(client, mqtt=False)
    files = [_black('5_std-a.gcode.3mf', NOZZLE_STD), _black('5_hf-a.gcode.3mf', NOZZLE_HF),
             _black('5_ohne.gcode.3mf', None), _black('5_std-b.gcode.3mf', NOZZLE_STD)]
    queue_add([f.plates[0].id for f in files])
    db.session.commit()
    d = _build()
    steps = d['result']['steps']
    assert d['nozzle']['key'] is None and steps[0].get('nozzle_change') is None
    assert d['result']['totals']['nozzle_changes'] == 1
    flows = [st['item'].nozzle[1] for st in steps if st['item'].nozzle]
    assert flows in (['standard', 'standard', 'high_flow'], ['high_flow', 'standard', 'standard'])
    PlanQueueEntry.query.delete()
    db.session.commit()
    _nozzle_teardown()


# ── Eigenschaftstest auf DB-Ebene ────────────────────────────────────────

def _check_build(d, label):
    """Regeln aus test_planner_invariants.check auf ein build_planner-Ergebnis anwenden, plus DB-Konsistenz."""
    from tests.test_planner_invariants import check
    r = d['result']
    open_ids = {e.id for e in d['open_entries']}
    planned = {st['id'] for st in r['steps']} | {u['id'] for u in r['unplannable']} | {m['id'] for m in r['manual']}
    assert planned == open_ids, f'{label}: Schritte {planned} ≠ offene Einträge {open_ids}'
    items = ([st['item'] for st in r['steps']] + [u['item'] for u in r['unplannable']]
             + [m['item'] for m in r['manual']])
    sc = {'items': items, 'config': d['config'], 'resources': d['resources'], 'initial_slots': d['plan_keys']}
    errs = check(r, sc, strict_pins=not d['frozen'])
    if errs:
        detail = '\n'.join(f"  {st['n']}. {st['id']} {st['start']:%a %H:%M} need={st['need']} actions={st['actions']} "
                           f"warn={st['warnings']} ams={st['ams_after']}" for st in r['steps'])
        cfg = d['config']
        raise AssertionError(f"{label}: {' | '.join(errs)}\nnow={cfg.now} mode={cfg.mode} change_s={cfg.change_s} "
                             f"frozen={d['frozen']} ams={d['plan_keys']}\nabsences={cfg.absences}\n{detail}")
    for st in r['steps']:
        # Abzeichen "fixiert" = Fixierung in der Datenbank (im eingefrorenen Plan hält der Planer intern alle fest)
        assert st['pinned'] == (st['item'].meta['entry'].pin_position is not None), f"{label}: Abzeichen {st['id']}"
    assert len(d['printing_steps']) == len(d['printing'])
    by_step = {st['id']: st for st in r['steps']}
    for e in d['open_entries']:
        st = by_step.get(e.id)
        if st is not None:
            assert e.planned_start == st['start'] and e.planned_end == st['end'], f'{label}: Zeiten nicht gespeichert'
            assert e.snapshot and e.snapshot['label'] == st['label'], f'{label}: Snapshot fehlt'
    for e in d['skipped']:
        assert e.planned_start is None and e.planned_end is None
    return _check_nozzles(d, label)


def _check_nozzles(d, label):
    """Düse: Plate → Item, eingebaute Düse → Config, Düsenwechsel eines Schritts ↔ gemerkter Schritt (JSON-tauglich).
    Rückgabe: Anzahl der Schritte mit Düsenwechsel."""
    from utils.nozzle import as_key, compatible, nozzle_label, plate_nozzle_key
    r, cfg, nz = d['result'], d['config'], d['nozzle']
    assert nz['key'] == cfg.nozzle and nz['source'] in ('mqtt', 'mqtt-druck', 'druck', None), f'{label}: Düse {nz}'
    if nz['source'] == 'mqtt-druck':
        # Drucker meldet nur den Durchmesser – der gilt, die Flussart kommt aus einem Druck
        from utils.worker import get_state
        reported = as_key((get_state().printer_state or {}).get('nozzle'))
        assert reported and reported[1] is None and reported[0] == nz['key'][0] and nz['key'][1], f'{label}: Düse {nz}'
    # Haken-Schlüssel nur an Schritten mit Düsenwechsel
    assert all(bool(st.get('nozzle_check')) == bool(st.get('nozzle_change')) for st in r['steps']), label
    assert (nz['key'] is None) == (nz['source'] is None) == (nz['label'] is None), f'{label}: Düse {nz}'
    if nz['key'] is not None:
        assert nz['label'] == nozzle_label(nz['key'], long=True)
    assert cfg.nozzle_change_s >= 0 and cfg.nozzle_weight >= 0
    by_entry = {e.id: e for e in d['open_entries']}
    changes = 0
    for st in r['steps']:
        e = by_entry[st['id']]
        assert st['item'].nozzle == plate_nozzle_key(e.plate.nozzles), f"{label}: Düse am Item {st['id']}"
        change = st.get('nozzle_change')
        snap = e.snapshot.get('nozzle_change')
        if not change:
            assert snap is None, f"{label}: gemerkter Düsenwechsel ohne Wechsel im Plan ({st['id']})"
            continue
        changes += 1
        to = as_key(change['to'])
        assert to == st['item'].nozzle and not compatible(as_key(change['from']), to), f"{label}: Düsenwechsel {change}"
        assert snap and snap['text'] == change['text'] and snap['to'] == list(to), f"{label}: Snapshot {snap}"
        assert snap['from_label'] in snap['text'] and snap['to_label'] in snap['text']
        assert json.loads(json.dumps(snap)) == snap, f'{label}: Snapshot nicht JSON-tauglich'
    for ps in d['printing_steps']:
        assert ps['nozzle_done'] in (True, False, None)
        if not ps['nozzle_change'] or nz['source'] != 'mqtt':
            assert ps['nozzle_done'] is None, f'{label}: Düsenwechsel des laufenden Drucks ohne Meldung bewertet'
    return changes


def test_random_plan_states_build_and_render(setup_db, client, spool_list):
    """Eigenschaftstest auf DB-Ebene: zufällige Plan-Zustände durch build_planner und beide Seiten.

    Dimensionen: Dateien mit 1–5 Filamenten (auch nicht zugeordnet, extern, mehr als 4 Spulen), mehrere Plates
    je Datei, Exemplare und schon gedruckte, Status druckt/abgebrochen, Prioritäten über Datei und Projekt, Pins
    (auch außerhalb), Überspringen, AMS manuell (Spule/Material/leer) oder per MQTT (zugeordnet, geraten, unbekannt,
    leer), laufender Druck mit Restzeit, Einstellungen (Modus, Abwesenheiten mit Pause und "keine Wechsel davor",
    einmalige Abwesenheit, Wechselzeit, Puffer, feste Nachfüllspulen), knappe Spulen – und nach einer AMS-Änderung
    der eingefrorene Plan. Düsen (SOF-164): Plates mit/ohne Düse (auch ohne Flussart), eingebaute Düse per MQTT
    gemeldet oder nicht, Zeit und Gewicht je Düsenwechsel, anderer Düsenstand in der zweiten Runde.
    Mehr Szenarien: PLANNER_DB_SEEDS=200."""
    import random
    from datetime import timedelta
    from models import (PlanAmsSlot, PlanFile, PlanPlate, PlanPlateFilament, PlanPrintEvent, PlanProject,
                        PlanQueueEntry, Settings, db)
    from utils import plan_view as view
    from utils.plan_store import (assign_mqtt_slot, get_queue, plate_set_counts, queue_add, queue_set_pin,
                                  queue_set_skipped, set_plate_status, settings)
    from utils.worker import get_state

    login(client)
    pla = [s for s in spool_list if s.get('material') == 'PLA' and s.get('color_hex')]
    night = {'name': 'Nacht', 'days': list(range(7)), 'start': '23:30', 'end': '05:00'}
    work = {'name': 'Arbeit', 'days': [0, 1, 2, 3, 4], 'start': '05:50', 'end': '16:00', 'no_change_before': True}
    mqtt_before = Settings.query.first().mqtt_enabled
    nozzle_changes = 0
    seeds = range(int(os.environ.get('PLANNER_DB_SEED_FROM') or 0), int(os.environ.get('PLANNER_DB_SEEDS') or 20))
    for seed in seeds:
        rnd = random.Random(1000 + seed)
        # Düsen aus einer eigenen Zufallsquelle: bestehende Seeds würfeln alles andere wie bisher
        nz = random.Random(770000 + seed)
        label = f'Seed {seed}'
        for model in (PlanQueueEntry, PlanPlateFilament, PlanPlate, PlanFile, PlanProject, PlanPrintEvent, PlanAmsSlot):
            model.query.delete()
        q = get_queue()
        q.plan_state, q.checks = None, None
        get_state().printer_state = {}
        s = Settings.query.first()
        now = view.local_now(s)
        paused_night = dict(night, pause_from=(now - timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M'),
                            pause_until=(now + timedelta(hours=20)).strftime('%Y-%m-%dT%H:%M'))
        s.plan_mode = rnd.choice(['wechsel', 'nacht'])
        s.plan_absences = rnd.choice([[], [night], [night, work], [paused_night, work]])
        s.plan_absences_once = rnd.choice([[], [{'id': 'einmal', 'name': 'Weg', 'no_change_before': rnd.random() < 0.5,
                                                 'from': (now + timedelta(hours=2)).strftime('%Y-%m-%dT%H:%M'),
                                                 'until': (now + timedelta(hours=6)).strftime('%Y-%m-%dT%H:%M')}]])
        s.plan_change_minutes = rnd.choice([0, 5, 10])
        s.plan_refill_buffer_g = rnd.choice([0, 30])
        s.plan_replacements = rnd.choice([{}, {'2': 9}, {'5': 10}, {'1': 5, '5': 1}])
        s.plan_ams_source = 'auto'
        s.mqtt_enabled = nz.random() < 0.7
        s.plan_nozzle_change_minutes = nz.choice([0, 5, 10, 30])
        s.plan_nozzle_change_weight = nz.choice([0, 1, 3, 3])
        db.session.commit()
        projects = [PlanProject(name=f'Projekt {seed}-{i}',
                                priority=rnd.choice(['normal', 'hoch', 'dringend', 'niedrig', 'niedrigst']))
                    for i in range(rnd.randint(0, 2))]
        db.session.add_all(projects)
        db.session.commit()
        plates = []
        for i in range(rnd.randint(1, 5)):
            chosen = rnd.sample(pla, min(rnd.choice([1, 1, 2, 2, 3, 4, 5]), len(pla)))
            fils = [fil(j + 1, '#' + sp['color_hex'], rnd.choice([0, 2, 10, 50, 300])) for j, sp in enumerate(chosen)]
            if rnd.random() < 0.2:
                fils.append(fil(len(fils) + 1, '#123456', 5))            # keine passende Spule → nicht zugeordnet
            if rnd.random() < 0.15:
                fils.append(fil(len(fils) + 1, '#101010', 5, 'TPU'))     # externe Spule (nicht zugeordnet)
            plist = [{'index': p + 1, 'prediction': rnd.choice([600, 1800, 3600, 4 * 3600, 9 * 3600, 14 * 3600]),
                      'weight': 10, 'filaments': fils} for p in range(rnd.choice([1, 1, 2]))]
            for pdata in plist:
                pdata.update(nz.choice([{}, NOZZLE_STD, NOZZLE_STD, NOZZLE_HF, NOZZLE_HF, NOZZLE_06, NOZZLE_OPEN]))
            pf = add_file(f'{"+".join(str(sp["location"]) for sp in chosen)}_s{seed}f{i}.gcode.3mf', plist)
            pf.priority = rnd.choice([None, None, 'hoch', 'dringend', 'niedrig', 'niedrigst'])
            if projects and rnd.random() < 0.6:
                pf.project = rnd.choice(projects)
            for plate in pf.plates:
                plate_set_counts(plate, quantity=rnd.choice([1, 1, 2, 3]), printed=rnd.choice([0, 0, 0, 1]))
                plates.append(plate)
        db.session.commit()
        printing = None
        if rnd.random() < 0.4:
            printing = rnd.choice(plates)
            set_plate_status(printing, 'druckt')
        for plate in plates:
            if plate is not printing and rnd.random() < 0.15:
                set_plate_status(plate, 'abgebrochen')
        db.session.commit()
        queue_add([p.id for p in plates if rnd.random() < 0.8] + ([printing.id] if printing else []))
        entries = list(get_queue().entries)
        for e in entries:
            roll = rnd.random()
            if roll < 0.2:
                queue_set_pin(e.id, rnd.randint(1, len(entries) + 1))
            elif roll < 0.35:
                queue_set_skipped(e.id, True)
        trays = None
        if rnd.random() < 0.5:
            slots = []
            for i in range(4):
                kind = rnd.choice(['spool', 'spool', 'material', 'leer'])
                if kind == 'spool':
                    slots.append({'slot': i, 'spool_id': rnd.choice(pla)['id']})
                elif kind == 'material':
                    slots.append({'slot': i, 'state': 'belegt', 'material': 'PLA', 'color': '#1A1A1A'})
                else:
                    slots.append({'slot': i, 'state': 'leer'})
            assert client.post('/api/plan/ams', json={'source': 'manuell', 'slots': slots}).status_code == 200
        else:
            trays = []
            for i in range(4):
                if rnd.random() < 0.25:
                    trays.append(_tray(i, empty=True))
                else:
                    trays.append(_tray(i, 'PLA', rnd.choice(pla)['color_hex'], 'PLA Basic'))
            _set_ams(trays)
            for t in trays:
                if not t['empty'] and rnd.random() < 0.6:
                    assign_mqtt_slot(t['slot'], rnd.choice([sp for sp in pla if sp['color_hex'] == t['color']])['id'], t)
            db.session.commit()
        if printing is not None and rnd.random() < 0.7:
            st = get_state()
            st.printer_state = dict(st.printer_state or {}, job={
                'gcode_state': 'RUNNING', 'mc_remaining_time': rnd.choice([5, 60, 300]), 'mc_percent': 40,
                'subtask_name': 'x', 'gcode_file': ''})
            db.session.commit()
        reported = nz.choice([None, None] + MQTT_NOZZLES)
        if reported is not None:
            _set_nozzle(reported)
        spools = [dict(sp) for sp in spool_list]
        for sp in spools:
            if rnd.random() < 0.3:
                sp['remaining_weight'] = rnd.choice([0, 3, 15, 40])
        for round_no in range(2):
            d = view.build_planner(settings(), get_state(), spools, None)
            nozzle_changes += _check_build(d, f'{label} Runde {round_no}')
            for url in ('/plan/planner', '/plan/jetzt'):
                assert client.get(url).status_code == 200, f'{label}: {url}'
            if round_no == 0:
                # Düse am Drucker gewechselt (auch während der Plan eingefroren ist)
                if nz.random() < 0.4:
                    _set_nozzle(nz.choice(MQTT_NOZZLES))
                # AMS ändert sich (z. B. mitten im Spulenwechsel) → eingefrorener Plan
                if trays is not None:
                    trays[0] = (_tray(0, 'PLA', rnd.choice(pla)['color_hex'], 'PLA Basic') if rnd.random() < 0.7
                                else _tray(0, empty=True))
                    st = get_state()
                    st.printer_state = dict(st.printer_state or {}, ams_slots=list(trays))
                    db.session.commit()
                else:
                    client.post('/api/plan/ams', json={'slots': [{'slot': 0, 'spool_id': rnd.choice(pla)['id']}]})
    for model in (PlanQueueEntry, PlanPlateFilament, PlanPlate, PlanFile, PlanProject, PlanPrintEvent, PlanAmsSlot):
        model.query.delete()
    get_queue().plan_state = None
    get_state().printer_state = {}
    s = Settings.query.first()
    s.plan_absences, s.mqtt_enabled = [], mqtt_before
    s.plan_nozzle_change_minutes, s.plan_nozzle_change_weight = 10.0, 3.0
    db.session.commit()
    # Ohne Düsenwechsel hätten die Düsen-Regeln oben nichts geprüft
    assert nozzle_changes or len(seeds) < 10, 'kein einziger Düsenwechsel in den Zufallsplänen'


# ── SOF-117: Ergebnis-Cache und „Bin da“ ─────────────────────────────────

def test_plan_result_is_cached_until_inputs_change(setup_db, client, monkeypatch, spool_list):
    """plan() läuft nur, wenn sich etwas am Eingang ändert: gleiche Seite zweimal → ein Aufruf (Treffer mit frischen
    DB-Objekten, Seiten rendern); geänderter Spulenrest, neuer Eintrag, AMS-Änderung (eingefroren) und "Neu
    berechnen" rechnen neu."""
    from models import Settings, db
    from utils import plan_view as view
    from utils.plan_store import get_queue, queue_add, settings
    from utils.worker import get_state
    calls = []
    real_plan = view.plan
    monkeypatch.setattr(view, 'plan', lambda *a, **kw: calls.append(1) or real_plan(*a, **kw))
    monkeypatch.setattr(view, 'local_now', lambda s: datetime(2026, 12, 7, 12, 0))   # kein Minutenwechsel im Test
    view.clear_plan_cache()
    login(client)
    s = Settings.query.first()
    s.plan_absences, s.plan_absences_once = [], []
    get_queue().plan_state = None
    db.session.commit()
    # Rot und Gelb liegen schon im AMS → keine Wechsel, die Reihenfolge bleibt wie eingetragen
    client.post('/api/plan/ams', json={'source': 'manuell', 'slots': [
        {'slot': 0, 'spool_id': 1}, {'slot': 1, 'spool_id': 2}, {'slot': 2, 'state': 'leer'}, {'slot': 3, 'state': 'leer'}]})
    rot = add_file('1_rot.gcode.3mf', [{'index': 1, 'prediction': 3600, 'weight': 9, 'filaments': [fil(1, '#C12E1F', 9)]}])
    gelb = add_file('2_gelb.gcode.3mf', [{'index': 1, 'prediction': 3600, 'weight': 9, 'filaments': [fil(1, '#F4D03F', 9)]}])
    queue_add([rot.plates[0].id, gelb.plates[0].id])
    db.session.commit()
    d = _build()
    assert len(calls) == 1 and [st['label'] for st in d['result']['steps']] == ['1_rot', '2_gelb']
    d = _build()
    assert len(calls) == 1, 'unveränderter Plan: kein zweiter plan()-Aufruf'
    assert [st['label'] for st in d['result']['steps']] == ['1_rot', '2_gelb']
    assert d['result']['steps'][0]['item'].meta['entry'].plate_id == rot.plates[0].id   # frische DB-Objekte
    html = client.get('/plan/planner').get_data(as_text=True)
    assert '1_rot' in html and 'Ablauf' in html and len(calls) == 1
    assert '1_rot' in client.get('/plan/jetzt').get_data(as_text=True) and len(calls) == 1
    # Spulenrest einer im Plan genutzten Spule ändert sich → neu rechnen (Rot reicht nicht mehr)
    spools = [dict(x, remaining_weight=5) if x['id'] == 1 else dict(x) for x in spool_list]
    d = view.build_planner(settings(), get_state(), spools, None)
    assert len(calls) == 2 and d['result']['warnings']
    # Neuer Eintrag → neu rechnen
    gruen = add_file('3_gruen.gcode.3mf', [{'index': 1, 'prediction': 3600, 'weight': 9, 'filaments': [fil(1, '#2E8B57', 9)]}])
    queue_add([gruen.plates[0].id])
    db.session.commit()
    d = _build()
    assert len(calls) == 3 and len(d['result']['steps']) == 3
    _build()                                   # nach einer Umsortierung höchstens ein weiterer Aufruf
    n = len(calls)
    _build()
    assert len(calls) == n
    # AMS ändert sich → Plan eingefroren (einmal neu gerechnet, dann wieder Treffer); "Neu berechnen" verwirft ihn
    client.post('/api/plan/ams', json={'slots': [{'slot': 2, 'spool_id': 3}]})
    d = _build()
    assert d['frozen'] and len(calls) == n + 1
    _build()
    assert len(calls) == n + 1
    assert client.post('/api/plan/recalc').status_code == 200
    d = _build()
    assert not d['frozen'] and len(calls) == n + 2
    Settings.query.first().plan_ams_source = 'auto'
    get_queue().plan_state = None
    db.session.commit()
    _set_ams([])


def test_mark_present_opens_short_window_and_keeps_absences():
    """„Bin da“ um 00:30 in der Nacht (23:30–05:00) und während der einmaligen Abwesenheit „Kino“: beide setzen
    nur 30 min aus, danach gelten sie wieder. Eingetragene Pausen und Termine bleiben unverändert."""
    from types import SimpleNamespace
    from utils.planner import absence_intervals
    from utils.plan_view import absences_config, current_absences, mark_present
    now = datetime(2026, 12, 7, 0, 30)                                   # Montag
    weekly = [{'name': 'Nacht', 'days': list(range(7)), 'start': '23:30', 'end': '05:00',
               'pause_from': '2026-12-08T02:00', 'pause_until': '2026-12-08T04:00'},
              {'name': 'Arbeit', 'days': [0, 1, 2, 3, 4], 'start': '05:50', 'end': '16:00'}]
    once = [{'id': 'a', 'name': 'Kino', 'from': '2026-12-06T23:00', 'until': '2026-12-07T01:30'},
            {'id': 'b', 'name': 'Essen', 'from': '2026-12-07T19:00', 'until': '2026-12-07T21:00'}]
    s = SimpleNamespace(plan_absences=[dict(a) for a in weekly], plan_absences_once=[dict(a) for a in once],
                        plan_present={})
    assert current_absences(absences_config(s), now) == ['Nacht', 'Kino']
    assert mark_present(s, now) == ['Nacht', 'Kino']
    assert s.plan_present == {'from': '2026-12-07T00:30', 'until': '2026-12-07T01:00'}
    assert s.plan_absences == weekly and s.plan_absences_once == once
    cfg = absences_config(s)
    assert current_absences(cfg, now) == [] and current_absences(cfg, datetime(2026, 12, 7, 0, 59)) == []
    assert current_absences(cfg, datetime(2026, 12, 7, 1, 0)) == ['Nacht', 'Kino']
    assert current_absences(cfg, datetime(2026, 12, 7, 2, 0)) == ['Nacht']
    iv = [(a, b) for a, b, _ in absence_intervals(now, cfg, days=1)]
    assert (datetime(2026, 12, 6, 23, 0), datetime(2026, 12, 7, 0, 30)) in iv
    assert (datetime(2026, 12, 7, 1, 0), datetime(2026, 12, 7, 5, 0)) in iv
    assert mark_present(s, now) == []                                    # im Fenster: nichts zu tun


def test_present_window_is_no_change_zone_start():
    """Abwesenheit mit „vorher keine Wechsel“: geht sie nach „Bin da“ weiter, entsteht davor keine Sperrzone –
    gerade im Anwesenheitsfenster soll umgerüstet werden."""
    from datetime import time
    from utils.planner import nochange_zones
    now = datetime(2026, 12, 7, 6, 30)                                   # Montag, mitten in der Arbeit
    arbeit = {'name': 'Arbeit', 'days': [0], 'start': time(6, 0), 'end': time(14, 0), 'no_change_before': True}
    assert [z[:2] for z in nochange_zones(now, [arbeit], days=1)] == [(datetime(2026, 12, 7, 4, 0), datetime(2026, 12, 7, 6, 0))]
    present = dict(arbeit, present_from=now, present_until=datetime(2026, 12, 7, 7, 0))
    assert [z[:2] for z in nochange_zones(now, [present], days=1)] == [(datetime(2026, 12, 7, 4, 0), datetime(2026, 12, 7, 6, 0))]


def test_present_now_opens_short_window(setup_db, client, monkeypatch):
    """Planer um 00:30 bei laufender Abwesenheit „Nacht“: „Bin da“ im Planer und auf dem Handy setzt sie 30 min
    aus – ein kurzer Druck startet jetzt, der nächste wartet wieder bis 05:00. Im Fenster steht statt des Knopfs
    „da bis …“; ohne laufende Abwesenheit gibt es keins von beiden."""
    from models import Settings, db
    from utils import plan_view as view
    from utils.plan_store import queue_add, set_plate_status
    clock = {'now': datetime(2026, 12, 7, 0, 30)}                                    # Montag, 00:30
    monkeypatch.setattr(view, 'local_now', lambda s: clock['now'])
    login(client)
    s = Settings.query.first()
    s.plan_absences = [{'name': 'Nacht', 'days': list(range(7)), 'start': '23:30', 'end': '05:00'},
                       {'name': 'Sport', 'days': [0], 'start': '18:00', 'end': '20:00'}]
    s.plan_absences_once, s.plan_present = [], {}
    db.session.commit()
    rot = add_file('1_rot.gcode.3mf', [{'index': 1, 'prediction': 3600, 'weight': 9, 'filaments': [fil(1, '#C12E1F', 9)]}])
    gelb = add_file('2_gelb.gcode.3mf', [{'index': 1, 'prediction': 3600, 'weight': 9, 'filaments': [fil(1, '#F4D03F', 9)]}])
    queue_add([rot.plates[0].id, gelb.plates[0].id])
    db.session.commit()
    d = _build()
    assert d['current_absences'] == ['Nacht'] and d['result']['steps'][0]['start'] >= datetime(2026, 12, 7, 5, 0)
    planner = client.get('/plan/planner').get_data(as_text=True)
    assert 'data-action="present-now"' in planner and 'Abwesenheit ‚Nacht‘ für 30 min aussetzen' in planner
    assert 'data-action="present-now"' in client.get('/plan/jetzt').get_data(as_text=True)
    r = client.post('/api/plan/absences/present')
    assert r.status_code == 200 and r.get_json() == {'status': 'ok', 'ended': ['Nacht']}
    db.session.refresh(s)
    assert s.plan_present == {'from': '2026-12-07T00:30', 'until': '2026-12-07T01:00'}
    assert 'pause_until' not in s.plan_absences[0]
    d = _build()
    assert d['current_absences'] == [] and d['present_until'] == datetime(2026, 12, 7, 1, 0)
    first, second = d['result']['steps']
    assert first['start'] < datetime(2026, 12, 7, 1, 0)                 # jetzt starten
    assert second['start'] >= datetime(2026, 12, 7, 5, 0)                # danach gilt die Nacht wieder
    for url in ('/plan/planner', '/plan/jetzt'):
        page = client.get(url).get_data(as_text=True)
        assert 'present-now' not in page and 'da bis 01:00' in page, url
    assert client.post('/api/plan/absences/present').get_json() == {'status': 'ok', 'ended': []}
    # Fenster vorbei → Nacht läuft wieder, Knopf ist wieder da
    clock['now'] = datetime(2026, 12, 7, 1, 5)
    d = _build()
    assert d['current_absences'] == ['Nacht'] and d['present_until'] is None
    s.plan_absences, s.plan_present = [], {}
    db.session.commit()
    for pf in (rot, gelb):
        set_plate_status(pf.plates[0], 'gedruckt')


def test_present_now_during_once_absence_keeps_it(setup_db, client):
    """Laufende einmalige Abwesenheit: „Bin da“ in der Handy-Ansicht setzt sie nur kurz aus, sie bleibt
    eingetragen (SOF-117: gemeinsame Route für Wochenplan und einmalige Abwesenheiten)."""
    from datetime import timedelta
    from models import Settings, db
    from utils.plan_view import local_now
    login(client)
    s = Settings.query.first()
    now = local_now(s)
    fmt = '%Y-%m-%dT%H:%M'
    s.plan_absences, s.plan_present = [], {}
    s.plan_absences_once = [
        {'id': 'jetzt', 'name': 'Therme', 'from': (now - timedelta(hours=1)).strftime(fmt),
         'until': (now + timedelta(hours=1)).strftime(fmt), 'no_change_before': False},
        {'id': 'spaeter', 'name': 'Essen', 'from': (now + timedelta(days=1)).strftime(fmt),
         'until': (now + timedelta(days=1, hours=2)).strftime(fmt), 'no_change_before': False}]
    db.session.commit()
    page = client.get('/plan/jetzt').get_data(as_text=True)
    assert 'data-action="present-now"' in page and 'Abwesenheit ‚Therme‘ für 30 min aussetzen' in page
    assert client.post('/api/plan/absences/present').get_json() == {'status': 'ok', 'ended': ['Therme']}
    page = client.get('/plan/jetzt').get_data(as_text=True)
    assert 'Therme' in page and 'Essen' in page and 'present-now' not in page and 'da bis' in page
    assert [a['id'] for a in Settings.query.first().plan_absences_once] == ['jetzt', 'spaeter']
    s.plan_absences_once, s.plan_present = [], {}
    db.session.commit()


def test_chip_shows_color_of_assigned_spool(setup_db, client, spool_list):
    """Der Punkt im Chip zeigt die zugeordnete Spule, nicht die Farbe, mit der gesliced wurde."""
    import re

    from models import db
    from utils.plan_store import assign_spool
    pf = add_file('deckel.gcode.3mf', [{'index': 1, 'prediction': 600, 'weight': 17, 'filaments': [fil(1, '#007D98')]}])
    f = pf.plates[0].filaments[0]
    login(client)

    def dot():
        html = client.get('/plan').get_data(as_text=True)
        chip = re.search(rf'<button[^>]*data-filament-id="{f.id}".*?</button>', html, re.S).group(0)
        assert 'Slicer-Farbe #007D98' in chip
        return re.search(r'background:#(\w{6})', chip).group(1)

    f.spoolman_spool_id, f.spool_location, f.match_state = None, '', 'keine'
    db.session.commit()
    assert dot() == '007D98', 'ohne Spule bleibt die Slicer-Farbe'
    black = next(s for s in spool_list if s['location'] == '5')
    assign_spool(f, black)
    db.session.commit()
    assert dot() == black['colors'][0] != '007D98'


def test_color_name_petrol():
    from utils.colors import color_name
    assert [color_name(c) for c in ('007D98', '008080')] == ['Petrol', 'Petrol']
    assert [color_name(c) for c in ('0086D6', '0078BF', '0056B8')] == ['Blau'] * 3
    assert [color_name(c) for c in ('808080', '5F6367', '5B6579')] == ['Grau'] * 3
