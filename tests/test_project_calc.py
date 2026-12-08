"""Kalkulation aus einem Druckplanungs-Projekt."""
import json

import pytest

from tests.test_plan_module import add_file, fake_spoolman, fil, login, setup_db, spool_list  # noqa: F401


@pytest.fixture
def project(setup_db):
    from models import Calculation, PlanFile, PlanProject, db
    Calculation.query.filter(Calculation.plan_project_id.isnot(None)).delete()
    p = PlanProject(name='Fuchs-Set')
    db.session.add(p)
    db.session.commit()

    a = add_file('a_fuchs.gcode.3mf', [
        {'index': 1, 'prediction': 3600, 'weight': 30, 'filaments': [fil(1, '#1A1A1A', 20), fil(2, '#FF00FF', 10)]},
        {'index': 2, 'prediction': 1800, 'weight': 15, 'filaments': [fil(1, '#1A1A1A', 15)]},
    ])
    b = add_file('b_fuchs.gcode.3mf', [
        {'index': 1, 'prediction': 600, 'weight': 5, 'filaments': [fil(1, '#1A1A1A', 5)]},
    ])
    hidden = add_file('c_kalibrierung.gcode.3mf', [
        {'index': 1, 'prediction': 99999, 'weight': 500, 'filaments': [fil(1, '#1A1A1A', 500)]},
    ])
    for pf in (a, b, hidden):
        pf.project_id = p.id
    hidden.archived = True
    # Plate 1 von A wird zweimal gedruckt; Schwarz → Spule 5, Magenta bleibt ohne Zuordnung
    a.plates[0].quantity = 2
    for plan_file in (a, b, hidden):
        for plate in plan_file.plates:
            for f in plate.filaments:
                if f.color == '1A1A1A':
                    f.spoolman_spool_id, f.match_state = 5, 'manuell'
                else:
                    f.spoolman_spool_id, f.match_state = None, 'keine'
    db.session.commit()
    return db.session.get(PlanProject, p.id)


def test_project_calc_data(project, spool_list):
    from utils.project_calc import project_calc_data
    data = project_calc_data(project, spool_list)
    # 2 × 60 min + 30 min + 10 min, ausgeblendete Datei zählt nicht
    assert (data['printing_time_hours'], data['printing_time_minutes']) == (2, 40)
    assert data['plate_count'] == 3 and data['print_count'] == 4
    black, magenta = data['filaments']
    assert black['plan_key'] == 'spool:5' and black['grams_used'] == 2 * 20 + 15 + 5
    assert black['spool_price'] == 19.99 and black['spool_weight'] == 1000 and not black.get('unassigned')
    assert magenta['unassigned'] and magenta['grams_used'] == 20 and magenta['spool_price'] == 0
    assert data['filament_weight_grams'] == 80
    assert data['unassigned_count'] == 1


def test_merge_keeps_manual_values(project, spool_list):
    from utils.project_calc import merge_filaments, project_calc_data
    new = project_calc_data(project, spool_list)['filaments']
    key = new[1]['plan_key']
    old = [{'plan_key': key, 'name': 'Magenta Rest', 'spool_price': 25.0, 'spool_weight': 750, 'grams_used': 1}]
    merged = merge_filaments(old, new)
    assert merged[1]['name'] == 'Magenta Rest' and merged[1]['spool_price'] == 25.0
    assert merged[1]['grams_used'] == 20 and 'unassigned' not in merged[1]
    assert merged[0] == new[0]


UPLOAD_PLATES = [
    {'index': 1, 'prediction': 3600, 'weight': 35,
     'filaments': [fil(1, '#FFFFFF', 20), fil(2, '#1A1A1A', 10), fil(3, '#C12E1F', 5)]},
    {'index': 2, 'prediction': 600, 'weight': 4, 'filaments': [fil(2, '#1A1A1A', 4)]},
]


def test_upload_filaments_by_location(spool_list):
    """SOF-125: Gewicht pro Filament statt Gesamtgewicht gleichmäßig auf die Orte verteilt."""
    from tests.fixtures.make_3mf import make_3mf
    from utils.parser import _parse_3mf
    from utils.project_calc import upload_calc_filaments
    plates = _parse_3mf(make_3mf(UPLOAD_PLATES))['plates']
    fils = upload_calc_filaments(plates, '11+5+1+2_panda.gcode.3mf', spool_list)
    assert [(f['location'], f['grams_used']) for f in fils] == [('11', 20), ('5', 14), ('1', 5)]
    assert fils[0]['spool_price'] == 19.99 and not any(f.get('unassigned') for f in fils)

    # Ohne Orte: richtige Gewichte, aber ohne Spule
    fils = upload_calc_filaments(plates, 'panda.gcode.3mf', spool_list)
    assert [f['grams_used'] for f in fils] == [20, 14, 5]
    assert all(f['unassigned'] and f['spool_price'] == 0 for f in fils)


def test_parse_file_returns_filaments(setup_db, client):
    from io import BytesIO

    from tests.fixtures.make_3mf import make_3mf
    login(client)
    r = client.post('/api/parse-file', data={'file': (BytesIO(make_3mf(UPLOAD_PLATES)), '11+5+1_panda.3mf')},
                    content_type='multipart/form-data')
    data = r.get_json()
    assert data['filament_weight_grams'] == 39
    assert [(f['location'], f['grams_used']) for f in data['filaments']] == [('11', 20), ('5', 14), ('1', 5)]


def test_create_link_refresh_and_unlink(project, client):
    from models import Calculation, PlanPlate, db
    login(client)
    r = client.get(f'/plan?p={project.id}')
    assert 'Kalkulation erstellen' in r.get_data(as_text=True)

    r = client.get(f'/plan/projekt/{project.id}/kalkulation')
    html = r.get_data(as_text=True)
    assert r.status_code == 200
    assert 'Vorbefüllt aus' in html and 'Fuchs-Set' in html and 'ohne Spulenzuordnung' in html
    assert f'name="plan_project_id" value="{project.id}"' in html

    filaments = [{'name': 'Schwarz', 'grams_used': 60, 'spool_price': 20, 'spool_weight': 1000,
                  'filament_type': 'PLA', 'plan_key': 'spool:5'}]
    r = client.post('/calculation/new', data={
        'job_name': 'Fuchs-Set', 'plan_project_id': str(project.id), 'printing_time_hours': '2',
        'printing_time_minutes': '40', 'filaments_json': json.dumps(filaments), 'vat_percent': '0',
        'markup_percent': '0'})
    assert r.status_code == 302
    calc = Calculation.query.filter_by(plan_project_id=project.id).one()
    assert calc.filament_cost == pytest.approx(1.2)

    html = client.get(f'/plan?p={project.id}').get_data(as_text=True)
    assert f'/calculation/{calc.id}/edit' in html and 'Weitere Kalkulation' in html
    assert 'Aus Projekt aktualisieren' in client.get(f'/calculation/{calc.id}/edit').get_data(as_text=True)

    # Projekt ändern → Aktualisieren zeigt neue Werte, speichert aber noch nichts
    plate = PlanPlate.query.filter_by(file_id=project.files[0].id, plate_index=2).one()
    plate.quantity = 3
    db.session.commit()
    html = client.get(f'/calculation/{calc.id}/from-project').get_data(as_text=True)
    assert 'Mit aktuellen Werten aus' in html and 'value="3"' in html
    db.session.expire_all()
    assert db.session.get(Calculation, calc.id).printing_time_hours == 2

    # Projekt löschen → Kalkulation bleibt, Verknüpfung fällt weg
    assert client.delete(f'/api/plan/projects/{project.id}').status_code == 200
    db.session.expire_all()
    calc = db.session.get(Calculation, calc.id)
    assert calc.plan_project_id is None
    assert 'Aus Projekt aktualisieren' not in client.get(f'/calculation/{calc.id}/edit').get_data(as_text=True)
