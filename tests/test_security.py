"""Sicherheits-Härtung: SECRET_KEY, CSRF, Cookies/Header, Login-Drosselung, Admin-Rechte, SSRF, Import, Parser."""
import io
import json
import os
import re
import stat
import time
import zipfile

import pytest
from werkzeug.security import generate_password_hash

from utils import security
from utils.security import check_host, check_spoolman_url, login_throttle

PW = 'sicheres-passwort-123'


def _user(name, admin):
    from models import User, db
    u = User.query.filter_by(username=name).first()
    if not u:
        u = User(username=name, password_hash=generate_password_hash(PW), is_admin=admin)
        db.session.add(u)
        db.session.commit()
    return u


@pytest.fixture
def users(app_ctx):
    login_throttle.reset()
    _user('sec-admin', True)
    _user('sec-gast', False)
    yield
    login_throttle.reset()


def _login(client, name):
    return client.post('/login', data={'username': name, 'password': PW})


@pytest.fixture
def csrf_on(flask_app):
    flask_app.config['WTF_CSRF_ENABLED'] = True
    yield
    flask_app.config['WTF_CSRF_ENABLED'] = False


def _token(client, path='/login'):
    html = client.get(path).get_data(as_text=True)
    return re.search(r'name="csrf-token" content="([^"]+)"', html).group(1)


# ── SECRET_KEY ───────────────────────────────────────────────────────────

def test_known_or_short_secret_keys_are_replaced_by_stored_random_key(tmp_path):
    from config import load_secret_key
    inst = str(tmp_path / 'instance')
    for bad in ('printcostcalc-geheim-aendern', 'change-me-to-a-random-secret', 'kurz', ''):
        key = load_secret_key(inst, env_value=bad)
        assert key and key != bad and len(key) == 64
    assert load_secret_key(inst, env_value='') == key, 'gespeicherter Schlüssel bleibt gleich'
    mode = stat.S_IMODE(os.stat(os.path.join(inst, 'secret_key')).st_mode)
    assert mode == 0o600
    assert load_secret_key(inst, env_value='x' * 32) == 'x' * 32, 'eigener, ausreichend langer Schlüssel gilt'


# ── CSRF ─────────────────────────────────────────────────────────────────

def test_form_post_without_csrf_token_is_rejected(users, client, csrf_on):
    r = client.post('/login', data={'username': 'sec-admin', 'password': PW})
    assert r.status_code == 302
    with client.session_transaction() as sess:
        assert '_user_id' not in sess, 'ohne Token keine Anmeldung'
    token = _token(client)
    r = client.post('/login', data={'username': 'sec-admin', 'password': PW, 'csrf_token': token})
    assert r.status_code == 302 and r.headers['Location'].endswith('/calculation/new')


def test_api_post_without_csrf_header_is_rejected_with_json(users, client, csrf_on):
    token = _token(client)
    client.post('/login', data={'username': 'sec-gast', 'password': PW, 'csrf_token': token})
    r = client.post('/api/calculations', json={'job_name': 'x'})
    assert r.status_code == 400 and 'error' in r.get_json()
    token = _token(client, '/calculations')
    r = client.post('/api/calculations', json={'job_name': 'x'}, headers={'X-CSRFToken': token})
    assert r.status_code == 201


def test_logout_only_via_post(users, client):
    _login(client, 'sec-gast')
    assert client.get('/logout').status_code == 405
    assert client.post('/logout').status_code == 302


# ── Cookies und Header ───────────────────────────────────────────────────

def test_cookie_flags_and_security_headers(users, client):
    r = _login(client, 'sec-gast')
    cookie = r.headers.get('Set-Cookie')
    assert 'HttpOnly' in cookie and 'SameSite=Lax' in cookie and 'Secure' not in cookie
    page = client.get('/calculations')
    h = page.headers
    assert h['X-Frame-Options'] == 'DENY' and h['X-Content-Type-Options'] == 'nosniff'
    assert h['Referrer-Policy'] == 'same-origin'
    assert 'Strict-Transport-Security' not in h, 'kein HSTS über HTTP'
    csp = h['Content-Security-Policy']
    nonce = re.search(r"'nonce-([^']+)'", csp).group(1)
    assert "frame-ancestors 'none'" in csp and "object-src 'none'" in csp and 'unsafe-inline' not in csp.split('style-src')[0]
    html = page.get_data(as_text=True)
    inline = re.findall(r'<script(?![^>]*\bsrc=)([^>]*)>', html)
    assert inline and all(f'nonce="{nonce}"' in attrs for attrs in inline)


def test_https_behind_proxy_sets_secure_cookie_and_hsts(users, client):
    r = client.post('/login', data={'username': 'sec-gast', 'password': PW},
                    headers={'X-Forwarded-Proto': 'https'})
    assert 'Secure' in r.headers['Set-Cookie']
    assert r.headers['Strict-Transport-Security'].startswith('max-age=')


def test_templates_have_no_inline_event_handlers():
    root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'templates')
    for name in os.listdir(root):
        text = open(os.path.join(root, name), encoding='utf-8').read()
        assert not re.search(r'\son[a-z]+\s*=\s*["\']', text), name
        assert '<script>' not in text, f'{name}: Inline-Skript ohne Nonce'


# ── Login-Drosselung ─────────────────────────────────────────────────────

def test_login_is_throttled_per_username(users, client):
    for _ in range(login_throttle.MAX_PER_USER):
        assert client.post('/login', data={'username': 'sec-gast', 'password': 'falsch'}).status_code == 200
    r = client.post('/login', data={'username': 'sec-gast', 'password': PW})
    assert r.status_code == 429, 'gesperrt – auch mit richtigem Passwort'
    assert _login(client, 'sec-admin').status_code == 302, 'andere Benutzer sind nicht betroffen'


def test_throttle_window_expires():
    t = security.LoginThrottle()
    keys = [('user', 'x')]
    for i in range(t.MAX_PER_USER):
        t.failed(keys, now=100.0 + i)
    assert t.blocked_for(keys, now=110.0) > 0
    assert t.blocked_for(keys, now=100.0 + t.WINDOW_SECONDS + 10) == 0


def test_ip_key_only_when_client_ip_is_reliable(flask_app, monkeypatch):
    with flask_app.test_request_context('/login', environ_base={'REMOTE_ADDR': '10.0.0.5'}):
        assert ('ip', '10.0.0.5') in security.login_keys('a')
    with flask_app.test_request_context('/login', headers={'X-Forwarded-For': '1.2.3.4'}):
        assert [k[0] for k in security.login_keys('a')] == ['user'], 'Proxy-IP ohne Konfiguration nicht zählen'
    monkeypatch.setenv('PCC_TRUSTED_PROXIES', '2')
    with flask_app.test_request_context('/login', headers={'X-Forwarded-For': '1.2.3.4'}):
        assert [k[0] for k in security.login_keys('a')] == ['user', 'ip']


# ── Passwortregeln ───────────────────────────────────────────────────────

def test_short_passwords_are_rejected(users, client):
    from models import User
    _login(client, 'sec-admin')
    client.post('/admin/users', data={'username': 'sec-kurz', 'password': '1234'})
    assert User.query.filter_by(username='sec-kurz').first() is None
    client.post('/admin/users', data={'username': 'sec-lang', 'password': 'x' * 12})
    assert User.query.filter_by(username='sec-lang').first() is not None


# ── Admin-Rechte für globale Einstellungen ───────────────────────────────

def test_global_settings_are_admin_only(users, client):
    _login(client, 'sec-gast')
    for method, path in [('get', '/settings'), ('post', '/settings'), ('get', '/printers/new'),
                         ('post', '/printers/new'), ('get', '/api/spoolman/test?url=http://192.168.1.2'),
                         ('get', '/api/ftp/test?host=192.168.1.3&code=x')]:
        assert getattr(client, method)(path).status_code == 403, path
    page = client.get('/printers').get_data(as_text=True)
    assert 'Neues Profil' not in page
    assert '/settings' not in client.get('/calculations').get_data(as_text=True)
    data = json.loads(client.get('/export').get_data(as_text=True))
    assert 'settings' not in data


def test_export_never_contains_ftp_access_code(users, client):
    from app import get_settings
    from models import db
    s = get_settings()
    s.ftp_access_code = 'GEHEIM123'
    db.session.commit()
    _login(client, 'sec-admin')
    text = client.get('/export').get_data(as_text=True)
    assert 'GEHEIM123' not in text and 'ftp_access_code' not in text
    assert 'spoolman_url' in json.loads(text)['settings']


# ── Ziele ausgehender Verbindungen (SSRF) ────────────────────────────────

@pytest.mark.parametrize('url', ['http://169.254.169.254/latest', 'http://0.0.0.0:7912', 'file:///etc/passwd',
                                 'ftp://192.168.0.5', 'http://[ff02::1]/', 'http:///x', 'http://224.0.0.1'])
def test_forbidden_spoolman_targets(url):
    assert check_spoolman_url(url) is not None


@pytest.mark.parametrize('url', ['http://192.168.0.10:7912', 'http://localhost:7912', 'https://spoolman.lan',
                                 'http://10.0.0.3', 'http://[::1]:7912', 'http://127.0.0.1:7912'])
def test_lan_spoolman_targets_are_allowed(url):
    assert check_spoolman_url(url) is None


def test_ftp_host_validation():
    assert check_host('192.168.0.176') is None
    assert check_host('169.254.1.1') is not None
    assert check_host('drucker;rm -rf') is not None


def test_spoolman_test_rejects_metadata_address(users, client):
    _login(client, 'sec-admin')
    r = client.get('/api/spoolman/test?url=http://169.254.169.254')
    assert r.status_code == 400


def test_settings_do_not_store_forbidden_targets(users, client):
    from app import get_settings
    _login(client, 'sec-admin')
    client.post('/settings', data={'spoolman_url': 'http://169.254.169.254', 'ftp_host': '169.254.0.1',
                                   'default_markup': '20', 'currency': '€'})
    s = get_settings()
    assert s.spoolman_url != 'http://169.254.169.254' and s.ftp_host != '169.254.0.1'


def test_spoolman_error_does_not_reflect_remote_text(monkeypatch):
    import requests
    from utils import spoolman as sm

    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {'geheim': '<script>x</script>'}

    monkeypatch.setattr(requests, 'get', lambda *a, **k: Resp())
    sm.clear_cache()
    spools, err = sm.get_spools_cached('http://192.168.0.10:7912')
    assert spools == [] and 'script' not in err and 'geheim' not in err


# ── Import ───────────────────────────────────────────────────────────────

def _import(client, payload, **flags):
    data = {'file': (io.BytesIO(json.dumps(payload).encode()), 'x.json')}
    data.update({k: 'on' for k in flags})
    return client.post('/import', data=data, content_type='multipart/form-data')


def test_import_coerces_profile_numbers(users, client):
    from models import PrinterProfile
    _login(client, 'sec-admin')
    _import(client, {'printer_profiles': [{'name': 'XSS-Profil', 'power_consumption': '1;alert(1)//',
                                           'purchase_price': 'abc', 'energy_cost_per_kwh': 0.5}]},
            import_profiles=True)
    p = PrinterProfile.query.filter_by(name='XSS-Profil').first()
    assert p.power_consumption == 100 and p.purchase_price == 0 and p.energy_cost_per_kwh == 0.5
    html = client.get('/calculation/new').get_data(as_text=True)
    assert 'alert(1)' not in html


def test_import_settings_skips_invalid_values_and_requires_admin(users, client):
    from app import get_settings
    _login(client, 'sec-gast')
    _import(client, {'settings': {'currency': 'GAST'}}, import_settings=True)
    assert get_settings().currency != 'GAST'
    client.post('/logout')
    _login(client, 'sec-admin')
    _import(client, {'settings': {'currency': 'CHF', 'default_vat': 'viel', 'plan_mode': 'kaputt',
                                  'spoolman_url': 'http://169.254.169.254', 'plan_absences': 'x'}},
            import_settings=True)
    s = get_settings()
    assert s.currency == 'CHF' and s.default_vat != 'viel' and s.plan_mode in ('wechsel', 'nacht')
    assert s.spoolman_url != 'http://169.254.169.254' and isinstance(s.plan_absences, list)


def test_calculation_data_is_sanitized(users, client):
    _login(client, 'sec-gast')
    r = client.post('/api/calculations', json={
        'uuid': 'keine-uuid', 'job_name': 'Test', 'other_costs': [{'name': '"><img src=x>', 'cost': 'NaN'}, 'kaputt'],
        'final_price_override': 'abc', 'preview_image': 'nicht base64 <>'})
    d = r.get_json()
    assert r.status_code == 201 and re.fullmatch(r'[0-9a-f-]{36}', d['uuid'])
    assert d['other_costs'] == [{'name': '"><img src=x>', 'cost': 0.0}]
    assert d['final_price_override'] is None and d['preview_image'] is None


# ── Parser: ZIP-Bombe und präparierter G-Code ────────────────────────────

def test_oversized_preview_images_are_skipped():
    from utils.parser import MAX_PREVIEW_BYTES, _parse_3mf
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('Metadata/plate_1.png', b'\0' * (MAX_PREVIEW_BYTES + 1))   # komprimiert winzig
        zf.writestr('Metadata/plate_2.png', b'\x89PNG klein')
    result = _parse_3mf(buf.getvalue())
    assert len(result['preview_images']) == 1


def test_gcode_parsing_is_linear_for_crafted_input():
    from utils.parser import _parse_gcode
    content = '; thumbnail 1 1\n' * 60000 + 'estimated printing time ' * 20000 + '\n'
    start = time.monotonic()
    _parse_gcode(content)
    assert time.monotonic() - start < 3


def test_gcode_thumbnail_still_found():
    from utils.parser import _parse_gcode
    content = 'G28\n; thumbnail begin 2 2\n; QUJD\n; REVG\n; thumbnail end\n; estimated printing time (normal mode) = 1h 2m 3s\n'
    r = _parse_gcode(content)
    assert r['preview_image_base64'] == 'QUJDREVG'
    assert r['printing_time_hours'] == 1 and r['printing_time_minutes'] == 2


def test_ping_works_without_login(client):
    r = client.get('/api/ping')
    assert r.status_code == 204 and r.headers['Cache-Control'] == 'no-store'
