"""Einstellungen für den Düsenwechsel im Planer: Zeit je Wechsel und Gewicht in Spulenwechseln."""
import json
import re
from io import BytesIO

import pytest
from werkzeug.security import generate_password_hash

BASE_FORM = {
    'spoolman_url': 'http://spoolman.test', 'default_markup': '20', 'default_vat': '19', 'currency': '€',
    'default_prep_cost_per_hour': '15', 'default_postprocessing_cost_per_hour': '15',
    'ftp_host': '', 'ftp_access_code': '', 'plan_section': '1', 'plan_mode': 'wechsel',
}


@pytest.fixture
def settings_db(app_ctx):
    from models import Settings, User, db
    if not User.query.filter_by(username='admin').first():
        db.session.add(User(username='admin', password_hash=generate_password_hash('test1234'), is_admin=True))
    s = Settings.query.first() or Settings()
    s.spoolman_url = 'http://spoolman.test'
    s.plan_nozzle_change_minutes, s.plan_nozzle_change_weight = 10.0, 3.0
    db.session.add(s)
    db.session.commit()
    yield db
    s = Settings.query.first()
    s.plan_nozzle_change_minutes, s.plan_nozzle_change_weight = 10.0, 3.0
    db.session.commit()


def login(client):
    r = client.post('/login', data={'username': 'admin', 'password': 'test1234'})
    assert r.status_code == 302


def _save(client, **fields):
    r = client.post('/settings', data={**BASE_FORM, **fields})
    assert r.status_code == 302
    from models import Settings, db
    s = Settings.query.first()
    db.session.refresh(s)
    return s


def _input_value(html, name):
    m = re.search(r'<input[^>]*name="%s"[^>]*>' % re.escape(name), html)
    assert m, f'Eingabefeld {name} fehlt'
    return re.search(r'value="([^"]*)"', m.group(0)).group(1)


def test_defaults_for_a_new_settings_row(app_ctx):
    from models import Settings
    cols = Settings.__table__.c
    assert cols.plan_nozzle_change_minutes.default.arg == 10.0
    assert cols.plan_nozzle_change_weight.default.arg == 3.0


def test_form_saves_and_shows_both_values(settings_db, client):
    login(client)
    s = _save(client, plan_nozzle_change_minutes='15', plan_nozzle_change_weight='2.5')
    assert s.plan_nozzle_change_minutes == 15 and s.plan_nozzle_change_weight == 2.5
    html = client.get('/settings').get_data(as_text=True)
    assert _input_value(html, 'plan_nozzle_change_minutes') == '15'
    assert _input_value(html, 'plan_nozzle_change_weight') == '2.5'
    assert 'Zeit pro Düsenwechsel (min)' in html and '1 Düsenwechsel zählt wie … Spulenwechsel' in html


def test_form_zero_is_allowed_and_negative_becomes_zero(settings_db, client):
    login(client)
    s = _save(client, plan_nozzle_change_minutes='0', plan_nozzle_change_weight='0')
    assert s.plan_nozzle_change_minutes == 0 and s.plan_nozzle_change_weight == 0   # 0 = nur anzeigen, nicht bündeln
    html = client.get('/settings').get_data(as_text=True)
    assert _input_value(html, 'plan_nozzle_change_minutes') == '0'
    assert _input_value(html, 'plan_nozzle_change_weight') == '0'
    s = _save(client, plan_nozzle_change_minutes='-5', plan_nozzle_change_weight='-1')
    assert s.plan_nozzle_change_minutes == 0 and s.plan_nozzle_change_weight == 0


@pytest.mark.parametrize('value', ['', 'abc', 'nan', 'inf'])
def test_form_empty_or_garbage_falls_back_to_default(settings_db, client, value):
    login(client)
    _save(client, plan_nozzle_change_minutes='25', plan_nozzle_change_weight='7')
    s = _save(client, plan_nozzle_change_minutes=value, plan_nozzle_change_weight=value)
    assert s.plan_nozzle_change_minutes == 10 and s.plan_nozzle_change_weight == 3


def test_form_without_the_fields_uses_defaults(settings_db, client):
    login(client)
    _save(client, plan_nozzle_change_minutes='25', plan_nozzle_change_weight='7')
    s = _save(client)
    assert s.plan_nozzle_change_minutes == 10 and s.plan_nozzle_change_weight == 3


def test_other_sections_leave_the_values_alone(settings_db, client):
    """Ohne plan_section (anderes Formular) bleiben die Planer-Einstellungen unverändert."""
    login(client)
    _save(client, plan_nozzle_change_minutes='25', plan_nozzle_change_weight='7')
    form = {k: v for k, v in BASE_FORM.items() if k != 'plan_section'}
    r = client.post('/settings', data=form)
    assert r.status_code == 302
    from models import Settings, db
    s = Settings.query.first()
    db.session.refresh(s)
    assert s.plan_nozzle_change_minutes == 25 and s.plan_nozzle_change_weight == 7


def test_null_in_database_shows_defaults(settings_db, client):
    """Zeile aus einer DB vor der Migration ohne Wert: die Seite zeigt die Standardwerte."""
    from models import Settings, db
    login(client)
    s = Settings.query.first()
    s.plan_nozzle_change_minutes = s.plan_nozzle_change_weight = None
    db.session.commit()
    html = client.get('/settings').get_data(as_text=True)
    assert _input_value(html, 'plan_nozzle_change_minutes') == '10'
    assert _input_value(html, 'plan_nozzle_change_weight') == '3'


def _import(client, data):
    return client.post('/import', data={'import_settings': 'on',
                                        'file': (BytesIO(json.dumps(data).encode()), 'x.json')},
                       content_type='multipart/form-data')


def test_export_and_import_roundtrip(settings_db, client):
    from models import Settings, db
    login(client)
    s = Settings.query.first()
    s.plan_nozzle_change_minutes, s.plan_nozzle_change_weight = 12.0, 4.5
    db.session.commit()
    data = json.loads(client.get('/export').get_data(as_text=True))
    assert data['settings']['plan_nozzle_change_minutes'] == 12.0
    assert data['settings']['plan_nozzle_change_weight'] == 4.5
    s.plan_nozzle_change_minutes, s.plan_nozzle_change_weight = 1.0, 1.0
    db.session.commit()
    assert _import(client, data).status_code == 302
    db.session.refresh(s)
    assert s.plan_nozzle_change_minutes == 12.0 and s.plan_nozzle_change_weight == 4.5


def test_import_clamps_negative_and_skips_garbage(settings_db, client):
    from models import Settings, db
    login(client)
    data = json.loads(client.get('/export').get_data(as_text=True))
    data['settings']['plan_nozzle_change_minutes'] = -3
    data['settings']['plan_nozzle_change_weight'] = 0
    assert _import(client, data).status_code == 302
    s = Settings.query.first()
    db.session.refresh(s)
    assert s.plan_nozzle_change_minutes == 0 and s.plan_nozzle_change_weight == 0
    # Unbrauchbare Werte werden übersprungen, der bisherige Wert bleibt
    s.plan_nozzle_change_minutes, s.plan_nozzle_change_weight = 8.0, 2.0
    db.session.commit()
    data['settings']['plan_nozzle_change_minutes'] = 'abc'
    data['settings']['plan_nozzle_change_weight'] = True
    assert _import(client, data).status_code == 302
    db.session.refresh(s)
    assert s.plan_nozzle_change_minutes == 8.0 and s.plan_nozzle_change_weight == 2.0


def test_import_of_an_old_export_keeps_current_values(settings_db, client):
    """Export-Datei von vor dem Düsenwechsel (ohne die Schlüssel): Werte bleiben, wie sie sind."""
    from models import Settings, db
    login(client)
    s = Settings.query.first()
    s.plan_nozzle_change_minutes, s.plan_nozzle_change_weight = 6.0, 1.5
    db.session.commit()
    data = json.loads(client.get('/export').get_data(as_text=True))
    del data['settings']['plan_nozzle_change_minutes'], data['settings']['plan_nozzle_change_weight']
    assert _import(client, data).status_code == 302
    db.session.refresh(s)
    assert s.plan_nozzle_change_minutes == 6.0 and s.plan_nozzle_change_weight == 1.5
