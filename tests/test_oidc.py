"""Login über OIDC (Authentik) gegen einen lokalen Mock-IdP.

Der Mock-IdP ist ein echter HTTP-Server (Discovery, JWKS, Token-Endpunkt) mit RSA-Testschlüssel.
Er prüft wie Authentik den PKCE-Verifier (S256), die redirect_uri und die Client-Anmeldung.
"""
import base64
import hashlib
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest
from authlib.jose import JsonWebKey, jwt
from werkzeug.security import generate_password_hash

from utils import oidc
from utils.security import login_throttle

PW = 'sicheres-passwort-123'
CLIENT_ID = 'pcc-client'
CLIENT_SECRET = 'pcc-secret'
BASE_URL = 'https://printcostcalc.example.org'
SUB_KEVIN = 'a' * 64
SUB_FREMD = 'b' * 64


# ── Mock-IdP ─────────────────────────────────────────────────────────────

class MockIdP:
    def __init__(self):
        self.key = JsonWebKey.generate_key('RSA', 2048, is_private=True, options={'kid': 'k1'})
        self.codes = {}
        self.requests = []
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), self._handler())
        self.base = f'http://127.0.0.1:{self.server.server_port}'
        self.issuer = self.base + '/application/o/printcostcalc/'
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def metadata(self):
        return {
            'issuer': self.issuer,
            'authorization_endpoint': self.base + '/application/o/authorize/',
            'token_endpoint': self.base + '/application/o/token/',
            'jwks_uri': self.base + '/application/o/printcostcalc/jwks/',
            'end_session_endpoint': self.base + '/application/o/printcostcalc/end-session/',
            'id_token_signing_alg_values_supported': ['RS256', 'HS256'],
            'code_challenge_methods_supported': ['S256'],
        }

    def id_token(self, nonce, sub, claims=None, key=None):
        now = int(time.time())
        payload = {'iss': self.issuer, 'sub': sub, 'aud': CLIENT_ID, 'exp': now + 300, 'iat': now,
                   'nonce': nonce, 'preferred_username': 'kevin', 'email': 'printcostcalc@example.org',
                   'groups': ['Admins', 'Familie'], 'amr': ['pwd', 'mfa']}
        payload.update(claims or {})
        payload = {k: v for k, v in payload.items() if v is not None}
        signer = key or self.key
        return jwt.encode({'alg': 'RS256', 'kid': signer.kid}, payload, signer).decode()

    def _handler(idp):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _json(self, status, data):
                body = json.dumps(data).encode()
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                idp.requests.append(('GET', self.path))
                if self.path == '/application/o/printcostcalc/.well-known/openid-configuration':
                    return self._json(200, idp.metadata())
                if self.path == '/application/o/printcostcalc/jwks/':
                    return self._json(200, {'keys': [idp.key.as_dict(is_private=False, use='sig', alg='RS256')]})
                return self._json(404, {})

            def do_POST(self):
                idp.requests.append(('POST', self.path))
                length = int(self.headers.get('Content-Length') or 0)
                form = {k: v[0] for k, v in parse_qs(self.rfile.read(length).decode()).items()}
                if self.path != '/application/o/token/':
                    return self._json(404, {})
                auth = self.headers.get('Authorization', '')
                expected = 'Basic ' + base64.b64encode(f'{CLIENT_ID}:{CLIENT_SECRET}'.encode()).decode()
                if auth != expected:
                    return self._json(401, {'error': 'invalid_client'})
                grant = idp.codes.pop(form.get('code'), None)
                if form.get('grant_type') != 'authorization_code' or grant is None:
                    return self._json(400, {'error': 'invalid_grant'})
                verifier = form.get('code_verifier', '')
                challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
                if challenge != grant['code_challenge'] or form.get('redirect_uri') != grant['redirect_uri']:
                    return self._json(400, {'error': 'invalid_grant', 'error_description': 'PKCE/redirect_uri'})
                return self._json(200, {'access_token': 'at-123', 'token_type': 'Bearer', 'expires_in': 300,
                                        'refresh_token': 'rt-123', 'id_token': grant['id_token']})
        return Handler


@pytest.fixture(scope='module')
def idp():
    server = MockIdP()
    yield server
    server.server.shutdown()


OIDC_KEYS = ('OIDC_ENABLED', 'OIDC_ISSUER', 'OIDC_CLIENT_ID', 'OIDC_CLIENT_SECRET', 'OIDC_SCOPES',
             'OIDC_BUTTON_LABEL', 'OIDC_AUTO_CREATE', 'OIDC_ALLOWED_GROUPS', 'OIDC_ONLY', 'OIDC_RP_LOGOUT',
             'APP_BASE_URL')


@pytest.fixture
def oidc_cfg(flask_app):
    """OIDC-Einstellungen nur für einen Test ändern."""
    saved = {k: flask_app.config.get(k) for k in OIDC_KEYS}
    yield flask_app.config
    flask_app.config.update(saved)


@pytest.fixture
def oidc_on(oidc_cfg, idp):
    oidc_cfg.update(OIDC_ENABLED=True, OIDC_ISSUER=idp.issuer, OIDC_CLIENT_ID=CLIENT_ID,
                    OIDC_CLIENT_SECRET=CLIENT_SECRET, OIDC_SCOPES='openid profile email',
                    OIDC_BUTTON_LABEL='Mit Authentik anmelden', OIDC_AUTO_CREATE=False, OIDC_ALLOWED_GROUPS=[],
                    OIDC_ONLY=False, OIDC_RP_LOGOUT=False, APP_BASE_URL=BASE_URL)
    return oidc_cfg


def _user(name, admin=False):
    from models import User, db
    u = User.query.filter_by(username=name).first()
    if not u:
        u = User(username=name, password_hash=generate_password_hash(PW), is_admin=admin)
        db.session.add(u)
        db.session.commit()
    return u


@pytest.fixture
def users(app_ctx):
    from models import OidcIdentity, User, db
    login_throttle.reset()
    kevin = _user('oidc-kevin', True)
    _user('oidc-gast', False)
    OidcIdentity.query.delete()
    db.session.commit()
    yield kevin
    OidcIdentity.query.delete()
    User.query.filter(User.username.in_(['kevin', 'neu'])).delete()
    db.session.commit()
    login_throttle.reset()


def _link(username, sub, issuer):
    from models import User
    oidc.link(User.query.filter_by(username=username).first(), sub, issuer)


def _start(client, path='/auth/oidc/login', method='get'):
    r = getattr(client, method)(path)
    assert r.status_code == 302, r.get_data(as_text=True)[:500]
    url = urlsplit(r.headers['Location'])
    return url, {k: v[0] for k, v in parse_qs(url.query).items()}


def _flow(client, idp, sub=SUB_KEVIN, claims=None, key=None, state=None, nonce=None,
          start='/auth/oidc/login', method='get'):
    """Login über den Mock-IdP: Start → (Authentik) → Callback. Gibt die Callback-Antwort zurück."""
    url, q = _start(client, start, method)
    assert url.path == '/application/o/authorize/'
    code = f'code-{time.time_ns()}'
    idp.codes[code] = {'code_challenge': q['code_challenge'], 'redirect_uri': q['redirect_uri'],
                       'id_token': idp.id_token(nonce or q['nonce'], sub, claims, key)}
    return client.get(f'/auth/oidc/callback?code={code}&state={state or q["state"]}')


def _logged_in_as(client):
    with client.session_transaction() as s:
        return s.get('_user_id')


# ── Grundfälle ───────────────────────────────────────────────────────────

def test_authorize_request_uses_pkce_state_nonce_and_base_url(users, oidc_on, idp, client):
    url, q = _start(client)
    assert q['response_type'] == 'code' and q['client_id'] == CLIENT_ID
    assert q['code_challenge_method'] == 'S256' and len(q['code_challenge']) >= 43
    assert q['state'] and q['nonce']
    assert q['redirect_uri'] == BASE_URL + '/auth/oidc/callback'
    assert q['scope'] == 'openid profile email'


def test_linked_sub_logs_in(users, oidc_on, idp, client):
    _link('oidc-kevin', SUB_KEVIN, idp.issuer)
    r = _flow(client, idp)
    assert r.status_code == 302 and r.headers['Location'].endswith('/calculation/new')
    assert _logged_in_as(client) == str(users.id)
    assert client.get('/calculations').status_code == 200
    from models import OidcIdentity
    identity = OidcIdentity.query.filter_by(subject=SUB_KEVIN).one()
    assert identity.last_login_at is not None
    assert identity.last_id_token is None, 'ohne RP-Logout kein Token speichern'
    # Lokale Daten bleiben: Benutzername/Rolle werden nicht aus dem Token übernommen
    assert users.username == 'oidc-kevin' and users.is_admin


def test_login_starts_new_session(users, oidc_on, idp, client):
    _link('oidc-kevin', SUB_KEVIN, idp.issuer)
    with client.session_transaction() as s:
        s['fremd'] = 'untergeschoben'
    _flow(client, idp)
    with client.session_transaction() as s:
        assert 'fremd' not in s and s.get('oidc_login') is True
        assert not any(k.startswith('_state_') for k in s), 'state-Daten aufgeräumt'


def test_tokens_are_not_stored_in_session_cookie(users, oidc_on, idp, client):
    _link('oidc-kevin', SUB_KEVIN, idp.issuer)
    _flow(client, idp)
    with client.session_transaction() as s:
        dump = json.dumps(dict(s), default=str)
    assert 'at-123' not in dump and 'rt-123' not in dump and 'eyJ' not in dump


def test_unknown_sub_is_rejected(users, oidc_on, idp, client):
    r = _flow(client, idp, sub=SUB_FREMD)
    assert r.status_code == 403
    assert 'Kein Konto mit diesem Authentik-Login verknüpft. Bitte an den Admin wenden.' in r.get_data(as_text=True)
    assert _logged_in_as(client) is None


def test_no_linking_by_email_or_username(users, oidc_on, idp, client):
    # Benutzername und E-Mail im Token passen zu einem Konto – trotzdem kein Login ohne Verknüpfung
    r = _flow(client, idp, sub=SUB_FREMD, claims={'preferred_username': 'oidc-kevin', 'email': 'oidc-kevin'})
    assert r.status_code == 403 and _logged_in_as(client) is None


@pytest.mark.parametrize('case', ['state', 'nonce', 'aud', 'aud_with_azp', 'expired', 'no_exp', 'iss', 'signature',
                                  'iat_future', 'no_nonce'])
def test_invalid_responses_are_rejected(users, oidc_on, idp, client, case):
    _link('oidc-kevin', SUB_KEVIN, idp.issuer)
    now = int(time.time())
    kwargs = {
        'state': {'state': 'falscher-state'},
        'nonce': {'nonce': 'falsche-nonce'},
        'aud': {'claims': {'aud': 'anderer-client'}},
        'aud_with_azp': {'claims': {'aud': ['anderer-client'], 'azp': CLIENT_ID}},
        'no_exp': {'claims': {'exp': None}},
        'no_nonce': {'claims': {'nonce': None}},
        'expired': {'claims': {'exp': now - 120, 'iat': now - 600}},
        'iss': {'claims': {'iss': 'https://evil.example.org/application/o/printcostcalc/'}},
        'signature': {'key': JsonWebKey.generate_key('RSA', 2048, is_private=True, options={'kid': 'k1'})},
        'iat_future': {'claims': {'iat': now + 600, 'exp': now + 900}},
    }[case]
    r = _flow(client, idp, **kwargs)
    assert r.status_code == 400, r.get_data(as_text=True)[:300]
    assert _logged_in_as(client) is None


def test_hs256_token_is_rejected(users, oidc_on, idp, client):
    """Nur RS256: ein mit dem Client-Secret (HS256) signiertes Token zählt nicht."""
    _link('oidc-kevin', SUB_KEVIN, idp.issuer)
    url, q = _start(client)
    now = int(time.time())
    token = jwt.encode({'alg': 'HS256'}, {'iss': idp.issuer, 'sub': SUB_KEVIN, 'aud': CLIENT_ID, 'exp': now + 300,
                                          'iat': now, 'nonce': q['nonce']}, CLIENT_SECRET.encode()).decode()
    idp.codes['hs'] = {'code_challenge': q['code_challenge'], 'redirect_uri': q['redirect_uri'], 'id_token': token}
    r = client.get(f'/auth/oidc/callback?code=hs&state={q["state"]}')
    assert r.status_code == 400 and _logged_in_as(client) is None


def test_clock_skew_within_60_seconds_is_accepted(users, oidc_on, idp, client):
    _link('oidc-kevin', SUB_KEVIN, idp.issuer)
    now = int(time.time())
    r = _flow(client, idp, claims={'exp': now - 30, 'iat': now - 330})
    assert r.status_code == 302 and _logged_in_as(client) == str(users.id)


def test_unknown_key_id_reloads_jwks(users, oidc_on, idp, client):
    """Schlüssel-Rotation: unbekannte kid → JWKS neu laden, danach klappt die Prüfung."""
    _link('oidc-kevin', SUB_KEVIN, idp.issuer)
    assert _flow(client, idp).status_code == 302           # JWKS mit k1 im Cache
    client.post('/logout')
    old = idp.key
    idp.key = JsonWebKey.generate_key('RSA', 2048, is_private=True, options={'kid': 'k2'})
    try:
        r = _flow(client, idp)
        assert r.status_code == 302 and _logged_in_as(client) == str(users.id)
    finally:
        idp.key = old


def test_error_from_authentik_shows_page(users, oidc_on, idp, client):
    _start(client)
    r = client.get('/auth/oidc/callback?error=access_denied&state=x')
    assert r.status_code == 403 and 'nicht freigegeben' in r.get_data(as_text=True)


def test_callback_works_with_csrf_protection_enabled(users, oidc_on, idp, client, flask_app):
    _link('oidc-kevin', SUB_KEVIN, idp.issuer)
    flask_app.config['WTF_CSRF_ENABLED'] = True
    try:
        r = _flow(client, idp)
    finally:
        flask_app.config['WTF_CSRF_ENABLED'] = False
    assert r.status_code == 302 and _logged_in_as(client) == str(users.id)


# ── Passwort-Login, Schalter, Ausfall ────────────────────────────────────

def test_password_login_still_works_with_oidc(users, oidc_on, client):
    page = client.get('/login').get_data(as_text=True)
    assert 'Mit Authentik anmelden' in page and 'name="password"' in page
    r = client.post('/login', data={'username': 'oidc-gast', 'password': PW})
    assert r.status_code == 302 and r.headers['Location'].endswith('/calculation/new')


def test_without_oidc_enabled_no_button_and_no_routes(users, oidc_cfg, idp, client):
    oidc_cfg.update(OIDC_ENABLED=False, OIDC_ISSUER=idp.issuer, OIDC_CLIENT_ID=CLIENT_ID)
    page = client.get('/login').get_data(as_text=True)
    assert 'Authentik' not in page and 'oidc' not in page
    for path in ('/auth/oidc/login', '/auth/oidc/callback?code=x&state=y', '/account'):
        assert client.get(path).status_code == 404, path
    client.post('/login', data={'username': 'oidc-gast', 'password': PW})
    assert client.get('/account').status_code == 404
    assert client.post('/account/oidc/link').status_code == 404
    assert 'Authentik' not in client.get('/calculations').get_data(as_text=True)
    assert "form-action 'self';" in client.get('/calculations').headers['Content-Security-Policy']


def test_enabled_without_issuer_counts_as_disabled(users, oidc_on, client):
    oidc_on['OIDC_ISSUER'] = ''
    assert client.get('/auth/oidc/login').status_code == 404
    assert 'Authentik' not in client.get('/login').get_data(as_text=True)


def _closed_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_authentik_unreachable_password_login_works_and_button_shows_error(users, oidc_on, client, monkeypatch):
    monkeypatch.setattr(oidc, 'RETRY_PAUSE', 0)
    oidc_on['OIDC_ISSUER'] = f'http://127.0.0.1:{_closed_port()}/application/o/printcostcalc/'
    assert client.get('/login').status_code == 200
    r = client.get('/auth/oidc/login')
    assert r.status_code == 302 and r.headers['Location'].endswith('/login')
    page = client.get('/login').get_data(as_text=True)
    assert 'Authentik ist gerade nicht erreichbar' in page
    r = client.post('/login', data={'username': 'oidc-gast', 'password': PW})
    assert r.status_code == 302 and r.headers['Location'].endswith('/calculation/new')


def test_discovery_with_wrong_issuer_is_not_used(users, oidc_on, idp, client, monkeypatch):
    real = idp.metadata
    monkeypatch.setattr(idp, 'metadata', lambda: dict(real(), issuer='https://evil.example.org/'))
    oidc_on['OIDC_SCOPES'] = 'openid profile email groups'     # eigener Client, frische Discovery
    r = client.get('/auth/oidc/login')
    assert r.status_code == 302 and r.headers['Location'].endswith('/login')
    assert 'falsch eingerichtet' in client.get('/login').get_data(as_text=True)


def test_oidc_only_hides_password_form_with_admin_emergency_access(users, oidc_on, client):
    oidc_on['OIDC_ONLY'] = True
    page = client.get('/login').get_data(as_text=True)
    assert 'Mit Authentik anmelden' in page and 'name="password"' not in page
    assert client.post('/login', data={'username': 'oidc-kevin', 'password': PW}).status_code == 403
    # Notzugang: /login?local=1 nur für Admins
    assert 'name="password"' in client.get('/login?local=1').get_data(as_text=True)
    r = client.post('/login?local=1', data={'username': 'oidc-gast', 'password': PW})
    assert r.status_code == 200 and _logged_in_as(client) is None
    r = client.post('/login?local=1', data={'username': 'oidc-kevin', 'password': PW})
    assert r.status_code == 302 and _logged_in_as(client) == str(users.id)


def test_oidc_only_without_oidc_enabled_keeps_password_login(users, oidc_cfg, client):
    oidc_cfg.update(OIDC_ENABLED=False, OIDC_ONLY=True)
    r = client.post('/login', data={'username': 'oidc-gast', 'password': PW})
    assert r.status_code == 302


def test_existing_sessions_survive_enabling_oidc(users, oidc_cfg, idp, client):
    oidc_cfg['OIDC_ENABLED'] = False
    client.post('/login', data={'username': 'oidc-gast', 'password': PW})
    assert client.get('/api/calculations').status_code == 200
    oidc_cfg.update(OIDC_ENABLED=True, OIDC_ISSUER=idp.issuer, OIDC_CLIENT_ID=CLIENT_ID)
    assert client.get('/api/calculations').status_code == 200
    assert client.get('/calculations').status_code == 200


# ── Gruppen und Auto-Anlegen ─────────────────────────────────────────────

def test_allowed_groups_rejects_linked_user_without_group(users, oidc_on, idp, client):
    _link('oidc-kevin', SUB_KEVIN, idp.issuer)
    oidc_on['OIDC_ALLOWED_GROUPS'] = ['Admins']
    r = _flow(client, idp, claims={'groups': ['Familie']})
    assert r.status_code == 403 and _logged_in_as(client) is None
    assert _flow(client, idp).status_code == 302


def test_auto_create_only_with_group_and_never_admin(users, oidc_on, idp, client):
    from models import User
    oidc_on['OIDC_AUTO_CREATE'] = True
    # ohne OIDC_ALLOWED_GROUPS: kein Anlegen
    assert _flow(client, idp, sub=SUB_FREMD, claims={'preferred_username': 'neu'}).status_code == 403
    assert User.query.filter_by(username='neu').first() is None
    oidc_on['OIDC_ALLOWED_GROUPS'] = ['Familie']
    r = _flow(client, idp, sub=SUB_FREMD, claims={'preferred_username': 'neu', 'groups': ['Familie']})
    assert r.status_code == 302
    user = User.query.filter_by(username='neu').one()
    assert not user.is_admin and _logged_in_as(client) == str(user.id)


def test_auto_create_never_takes_over_existing_username(users, oidc_on, idp, client):
    oidc_on.update(OIDC_AUTO_CREATE=True, OIDC_ALLOWED_GROUPS=['Admins'])
    r = _flow(client, idp, sub=SUB_FREMD, claims={'preferred_username': 'oidc-kevin'})
    assert r.status_code == 403 and 'nicht mit diesem Authentik-Login' in r.get_data(as_text=True)
    assert _logged_in_as(client) is None


# ── Selbst verknüpfen (Konto-Seite) ──────────────────────────────────────

def _password_login(client, name='oidc-kevin'):
    return client.post('/login', data={'username': name, 'password': PW})


def test_self_link_from_account_page(users, oidc_on, idp, client):
    _password_login(client)
    assert 'Mit Authentik verbinden' in client.get('/account').get_data(as_text=True)
    r = _flow(client, idp, start='/account/oidc/link', method='post')
    assert r.status_code == 302 and r.headers['Location'].endswith('/account')
    assert oidc.identity_for(users).subject == SUB_KEVIN
    assert 'Verbunden' in client.get('/account').get_data(as_text=True)
    # Danach geht der Login über Authentik
    client.post('/logout')
    assert _flow(client, idp).status_code == 302 and _logged_in_as(client) == str(users.id)


def test_self_link_rejects_sub_of_other_account(users, oidc_on, idp, client):
    _link('oidc-gast', SUB_KEVIN, idp.issuer)
    _password_login(client)
    r = _flow(client, idp, start='/account/oidc/link', method='post')
    assert r.status_code == 409 and 'anderen Konto' in r.get_data(as_text=True)
    assert oidc.identity_for(users) is None


def test_self_unlink(users, oidc_on, idp, client):
    _link('oidc-kevin', SUB_KEVIN, idp.issuer)
    _password_login(client)
    assert client.post('/account/oidc/unlink').status_code == 302
    assert oidc.identity_for(users) is None


def test_link_needs_login(users, oidc_on, client):
    r = client.post('/account/oidc/link')
    assert r.status_code == 302 and '/login' in r.headers['Location']


def test_csp_allows_form_redirect_to_authentik(users, oidc_on, idp, client):
    _password_login(client)
    csp = client.get('/account').headers['Content-Security-Policy']
    assert f"form-action 'self' {idp.base}" in csp


# ── Abmelden ─────────────────────────────────────────────────────────────

def test_logout_is_local_by_default(users, oidc_on, idp, client):
    _link('oidc-kevin', SUB_KEVIN, idp.issuer)
    _flow(client, idp)
    r = client.post('/logout')
    assert r.status_code == 302 and r.headers['Location'].endswith('/login')
    assert _logged_in_as(client) is None


def test_rp_logout_redirects_to_end_session(users, oidc_on, idp, client):
    from models import OidcIdentity
    oidc_on['OIDC_RP_LOGOUT'] = True
    _link('oidc-kevin', SUB_KEVIN, idp.issuer)
    _flow(client, idp)
    id_token = OidcIdentity.query.filter_by(subject=SUB_KEVIN).one().last_id_token
    assert id_token
    r = client.post('/logout')
    url = urlsplit(r.headers['Location'])
    q = {k: v[0] for k, v in parse_qs(url.query).items()}
    assert url.path == '/application/o/printcostcalc/end-session/'
    assert q['id_token_hint'] == id_token and q['post_logout_redirect_uri'] == BASE_URL + '/login'
    assert _logged_in_as(client) is None
    from models import db
    db.session.expire_all()
    assert OidcIdentity.query.filter_by(subject=SUB_KEVIN).one().last_id_token is None


def test_rp_logout_not_for_password_sessions(users, oidc_on, client):
    oidc_on['OIDC_RP_LOGOUT'] = True
    _password_login(client)
    assert client.post('/logout').headers['Location'].endswith('/login')


# ── CLI ──────────────────────────────────────────────────────────────────

def test_cli_link_and_unlink(users, oidc_on, idp, capsys, client):
    import manage_users
    manage_users.cmd_link_oidc('oidc-kevin', SUB_KEVIN)
    assert 'verknüpft' in capsys.readouterr().out
    identity = oidc.identity_for(users)
    assert identity.subject == SUB_KEVIN and identity.issuer == idp.issuer.rstrip('/')
    assert _flow(client, idp).status_code == 302 and _logged_in_as(client) == str(users.id)
    client.post('/logout')

    # sub, der schon an einem anderen Konto hängt, wird nicht umgehängt
    with pytest.raises(SystemExit):
        manage_users.cmd_link_oidc('oidc-gast', SUB_KEVIN)
    assert 'anderen Konto' in capsys.readouterr().out
    with pytest.raises(SystemExit):
        manage_users.cmd_link_oidc('gibt-es-nicht', SUB_FREMD)
    with pytest.raises(SystemExit):
        manage_users.cmd_link_oidc('oidc-gast', 'mit leerzeichen')

    manage_users.cmd_list()
    assert SUB_KEVIN in capsys.readouterr().out

    manage_users.cmd_unlink_oidc('oidc-kevin')
    assert 'gelöst' in capsys.readouterr().out
    assert oidc.identity_for(users) is None
    assert _flow(client, idp).status_code == 403
    manage_users.cmd_unlink_oidc('oidc-kevin')
    assert 'nicht mit Authentik verknüpft' in capsys.readouterr().out


def test_cli_link_replaces_previous_sub(users, oidc_on, idp, capsys):
    import manage_users
    manage_users.cmd_link_oidc('oidc-kevin', SUB_KEVIN)
    manage_users.cmd_link_oidc('oidc-kevin', SUB_FREMD)
    assert f'vorher {SUB_KEVIN}' in capsys.readouterr().out
    assert oidc.identity_for(users).subject == SUB_FREMD


def test_deleting_user_removes_identity(users, oidc_on, idp):
    from models import OidcIdentity, User, db
    _link('oidc-gast', SUB_FREMD, idp.issuer)
    db.session.delete(User.query.filter_by(username='oidc-gast').one())
    db.session.commit()
    assert OidcIdentity.query.filter_by(subject=SUB_FREMD).first() is None


# ── Konfiguration ────────────────────────────────────────────────────────

def test_cli_reads_installer_dotenv_without_overriding(tmp_path, monkeypatch):
    import manage_users
    env = tmp_path / '.env'
    env.write_text('# Kommentar\nPCC_T_ISSUER="https://idp/app/"\nPCC_T_KEEP=aus-datei\nkaputt\n')
    monkeypatch.delenv('PCC_T_ISSUER', raising=False)
    monkeypatch.setenv('PCC_T_KEEP', 'aus-umgebung')
    manage_users._load_dotenv(str(env))
    import os
    assert os.environ['PCC_T_ISSUER'] == 'https://idp/app/'
    assert os.environ['PCC_T_KEEP'] == 'aus-umgebung'
    monkeypatch.delenv('PCC_T_ISSUER')


def test_client_secret_from_file(tmp_path, monkeypatch):
    from config import env_bool, read_secret
    secret = tmp_path / 'secret'
    secret.write_text('aus-datei\n')
    monkeypatch.delenv('PCC_T_SECRET', raising=False)
    monkeypatch.setenv('PCC_T_SECRET_FILE', str(secret))
    assert read_secret('PCC_T_SECRET') == 'aus-datei'
    monkeypatch.setenv('PCC_T_SECRET', 'direkt')
    assert read_secret('PCC_T_SECRET') == 'direkt'
    monkeypatch.setenv('PCC_T_BOOL', 'true')
    assert env_bool('PCC_T_BOOL') and not env_bool('PCC_T_FEHLT')
