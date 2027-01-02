"""Diagnose-Schnittstelle: Token, nur lesend, keine Zugangsdaten, Logdateien."""
import logging
import os

import pytest

PATHS = ['/api/diag', '/api/diag/state', '/api/diag/events', '/api/diag/plates', '/api/diag/plan', '/api/diag/logs']


@pytest.fixture
def diag(app_ctx):
    """Einstellungen mit Zugangsdaten und einem Admin; gibt (settings, token) zurück."""
    import diag_routes
    from models import Settings, User, db
    admin = User(username='diag-admin', password_hash='x', is_admin=True)   # ohne Benutzer leitet die App zum Setup
    db.session.add(admin)
    s = Settings.query.first() or Settings()
    db.session.add(s)
    old = (s.ftp_access_code, s.printer_serial)
    s.ftp_access_code, s.printer_serial = 'geheim-4711', 'SERIE0815X'
    token = diag_routes.create_token(s)
    db.session.commit()
    yield s, token
    s.ftp_access_code, s.printer_serial = old
    diag_routes.revoke_token(s)
    db.session.delete(admin)
    db.session.commit()


def _get(client, path, token):
    return client.get(path, headers={'Authorization': f'Bearer {token}'})


def test_off_by_default_and_token_required(diag, client):
    import diag_routes
    from models import db
    s, token = diag
    assert s.diag_token_hash and token not in s.diag_token_hash
    for path in PATHS:
        assert _get(client, path, token).status_code == 200, path
        assert _get(client, path, token).headers['Cache-Control'] == 'no-store'
        assert client.get(path).status_code == 401
        assert client.get(f'{path}?token={token}').status_code == 401
        assert _get(client, path, 'falsch-ä').status_code == 401
        assert client.post(path, headers={'Authorization': f'Bearer {token}'}).status_code == 405
    diag_routes.revoke_token(s)
    db.session.commit()
    for path in PATHS:
        assert _get(client, path, token).status_code == 404
        # leerer Hash darf nie zu einem leeren Token passen
        assert _get(client, path, '').status_code == 404


def test_all_routes_checked_here(flask_app):
    assert sorted(r.rule for r in flask_app.url_map.iter_rules() if r.endpoint.startswith('diag.')) == sorted(PATHS)


def test_no_secrets(diag, client, flask_app):
    from utils import applog
    s, token = diag
    directory = applog.log_dir(flask_app)
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, 'web.log')
    with open(path, 'w', encoding='utf-8') as f:
        f.write('2027-01-02 12:07:43,901 [x] ERROR Login mit geheim-4711 an SERIE0815X\n')
    try:
        for p in PATHS:
            body = _get(client, p, token).get_data(as_text=True)
            for secret in ('geheim-4711', 'SERIE0815X', s.diag_token_hash, flask_app.config['SECRET_KEY']):
                assert secret not in body, p
        assert 'Login mit *** an ***' in body
    finally:
        os.remove(path)


def test_log_reading(tmp_path):
    from utils import applog
    (tmp_path / 'web.log').write_text('2027-01-02 12:00:00,000 [a] INFO eins\n'
                                      '2027-01-02 12:00:02,000 [a] ERROR drei\nTraceback\n  kaputt\n', encoding='utf-8')
    (tmp_path / 'printsync.log.1').write_text('2027-01-02 11:00:00,000 [b] INFO null\n', encoding='utf-8')
    (tmp_path / 'printsync.log').write_text('2027-01-02 12:00:01,000 [b] WARNING zwei\n', encoding='utf-8')
    d = str(tmp_path)
    words = lambda **kw: [r[3].split(' ')[4].split('\n')[0] for r in applog.read(d, **kw)]  # noqa: E731
    assert words() == ['null', 'eins', 'zwei', 'drei']
    assert words(limit=1) == ['drei'] and 'kaputt' in applog.read(d, limit=1)[0][3]
    assert words(level='WARNING') == ['zwei', 'drei'] and words(query='KAPUTT') == ['drei']
    assert words(since='2027-01-02 12:00:01') == ['zwei', 'drei'] and words(process='printsync') == ['null', 'zwei']


def test_log_file_is_private(tmp_path, flask_app, monkeypatch):
    from utils import applog
    monkeypatch.setitem(flask_app.config, 'INSTANCE_DIR', str(tmp_path))
    handler = applog.setup(flask_app, 'web')
    try:
        logging.getLogger('probe').warning('Hallo ä')
        assert [r[3].endswith('Hallo ä') for r in applog.read(applog.log_dir(flask_app))] == [True]
        assert os.stat(tmp_path / 'logs' / 'web.log').st_mode & 0o777 == 0o600
    finally:
        logging.getLogger().removeHandler(handler)
        handler.close()


def test_token_via_settings_page(flask_app):
    """Ohne dauerhaften App-Kontext: Flask-Login merkt sich den Benutzer sonst über Anfragen hinweg."""
    import re
    from models import Settings, User, db
    with flask_app.app_context():
        users = [User(username='diag-seite-admin', password_hash='x', is_admin=True),
                 User(username='diag-seite-user', password_hash='x', is_admin=False)]
        db.session.add_all(users)
        db.session.commit()
        admin_id, other_id = [u.id for u in users]

    def login(user_id):
        c = flask_app.test_client()
        with c.session_transaction() as sess:
            sess['_user_id'], sess['_fresh'] = str(user_id), True
        return c
    try:
        assert login(other_id).post('/settings/diag-token').status_code == 403
        c = login(admin_id)
        r = c.post('/settings/diag-token')
        token = re.search(r'pccdiag_[\w-]+', r.get_data(as_text=True)).group(0)
        assert r.headers['Cache-Control'] == 'no-store'
        assert _get(flask_app.test_client(), '/api/diag/state', token).status_code == 200
        assert token not in c.get('/settings').get_data(as_text=True)
        with flask_app.app_context():
            stored = Settings.query.first().diag_token_hash
        assert stored and stored not in c.get('/export').get_data(as_text=True)
        c.post('/settings/diag-token', data={'action': 'revoke'})
        assert _get(flask_app.test_client(), '/api/diag/state', token).status_code == 404
    finally:
        with flask_app.app_context():
            for uid in (admin_id, other_id):
                db.session.delete(db.session.get(User, uid))
            db.session.commit()


def test_log_entries_cannot_be_forged(tmp_path, flask_app, monkeypatch):
    """Zeilenumbrüche aus Anfragen täuschen keine Einträge vor, Warnungen ohne Anmeldung fluten die Datei nicht."""
    from utils import applog
    monkeypatch.setitem(flask_app.config, 'INSTANCE_DIR', str(tmp_path))
    fake = '2027-01-02 23:00:00,000 [utils.bambu_mqtt] INFO Drucker meldet: falsch'
    handler = applog.setup(flask_app, 'web')
    try:
        logging.getLogger('utils.security').warning('Pfad %s', f'/x\n{fake}')
        try:
            raise ValueError(f'kaputt\n{fake}')
        except ValueError:
            logging.getLogger('probe').exception('Fehler')
        records = applog.read(applog.log_dir(flask_app))
        assert [r[1] for r in records] == ['WARNING', 'ERROR'] and 'Traceback' in records[1][3]
        for _ in range(50):
            logging.getLogger('utils.security').warning('Flut')
            logging.getLogger('utils.bambu_mqtt').warning('wichtig')
        assert len(applog.read(applog.log_dir(flask_app), query='Flut')) <= 20
        assert len(applog.read(applog.log_dir(flask_app), query='wichtig')) == 50
    finally:
        logging.getLogger().removeHandler(handler)
        handler.close()


def test_sql_errors_hide_values(app_ctx):
    from sqlalchemy import text
    from sqlalchemy.exc import SQLAlchemyError
    from config import _engine_options
    from models import db
    assert _engine_options('postgresql://x')['hide_parameters'] is True
    with pytest.raises(SQLAlchemyError) as err:
        db.session.execute(text('INSERT INTO gibt_es_nicht VALUES (:code)'), {'code': 'neuer-geheimer-code'})
    db.session.rollback()
    assert 'neuer-geheimer-code' not in str(err.value)


def test_odd_parameters(diag, client):
    _, token = diag
    for url in ('events?plate=' + '9' * 30, 'events?plate=-1', 'events?limit=x&q=%25', 'plates?limit=-1&q=_&status=x',
                'logs?limit=' + '9' * 30, 'logs?level=x&since=x&process=../x'):
        assert _get(client, '/api/diag/' + url, token).status_code == 200, url
