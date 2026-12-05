"""Update aus der Weboberfläche: Auftragsdatei, Status/Log, Knopf nur für Admins."""
import os

from werkzeug.security import generate_password_hash

from utils import updater


def test_request_status_and_log(tmp_path):
    root = str(tmp_path)
    assert updater.status(root) == {'state': None, 'at': '', 'log': ''}
    assert updater.request(root)
    assert os.path.exists(tmp_path / 'instance' / 'update.request')
    assert updater.status(root)['state'] == 'requested'
    assert not updater.request(root), 'kein zweites Update, solange eins angefordert ist'
    # systemd hat übernommen: Auftrag weg, Status/Log von update.sh (mit Farbcodes)
    os.remove(tmp_path / 'instance' / 'update.request')
    (tmp_path / 'instance' / 'update.status').write_text('running 2026-12-04T10:00:00+01:00\n')
    (tmp_path / 'instance' / 'update.log').write_text('\x1b[0;32m✔\x1b[0m  Datenbank gesichert\n')
    st = updater.status(root)
    assert st['state'] == 'running' and st['log'] == '✔  Datenbank gesichert'
    assert not updater.request(root)
    (tmp_path / 'instance' / 'update.status').write_text('ok 2026-12-04T10:01:00+01:00\n')
    assert updater.status(root)['state'] == 'ok' and updater.request(root)


def test_version_of_this_checkout():
    v = updater.version(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    assert v is None or (v['rev'] and v['date'])


def _user(name, admin):
    from models import User, db
    u = User.query.filter_by(username=name).first()
    if not u:
        u = User(username=name, password_hash=generate_password_hash('test1234'), is_admin=admin)
        db.session.add(u)
        db.session.commit()
    return u


def test_update_button_only_for_admins_and_triggers_request(app_ctx, client, monkeypatch, tmp_path):
    _user('admin', True)
    _user('gast', False)
    monkeypatch.setattr(updater, 'available', lambda: True)
    monkeypatch.setattr(app_ctx, 'root_path', str(tmp_path))
    client.post('/login', data={'username': 'gast', 'password': 'test1234'})
    assert 'updateCard' not in client.get('/settings').get_data(as_text=True)
    assert client.post('/api/update').status_code == 403
    client.post('/logout')
    client.post('/login', data={'username': 'admin', 'password': 'test1234'})
    assert 'Jetzt aktualisieren' in client.get('/settings').get_data(as_text=True)
    r = client.post('/api/update')
    assert r.status_code == 200 and r.get_json()['state'] == 'requested'
    assert os.path.exists(tmp_path / 'instance' / 'update.request')
    assert client.post('/api/update').status_code == 409
    monkeypatch.setattr(updater, 'available', lambda: False)
    assert 'noch nicht eingerichtet' in client.get('/settings').get_data(as_text=True)
