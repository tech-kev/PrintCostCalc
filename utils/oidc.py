"""Login über OIDC (Authentik): Konfiguration, Authlib-Client und Konto-Verknüpfungen.

Grundsätze (siehe README, Abschnitt „Login über Authentik“):
- Authorization Code Flow mit PKCE (S256), state und nonce – alles über Authlib.
- Konten werden ausschließlich über (issuer, sub) zugeordnet, nie über die E-Mail.
- Discovery und JWKS werden erst beim ersten Login geladen (danach im Speicher gehalten).
  Ist Authentik nicht erreichbar, startet die App trotzdem und der Passwort-Login geht weiter.
- Das Modul macht beim Import keine Netzwerkzugriffe; FTP-Worker und CLI importieren app.py mit.
"""
import logging
import re
import secrets
import threading
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit

import requests
from authlib.integrations.flask_client import OAuth
from flask import current_app, url_for

logger = logging.getLogger(__name__)

CALLBACK_PATH = '/auth/oidc/callback'
LEEWAY_SECONDS = 60          # Toleranz für exp/iat
HTTP_TIMEOUT = 10            # Sekunden je Anfrage an Authentik
RETRY_PAUSE = 0.5            # eine Wiederholung bei Netzwerkfehlern

_SUB_RE = re.compile(r'^\S{1,255}$')

_oauth = OAuth()
_clients = {}
_lock = threading.Lock()


class OidcUnavailable(Exception):
    """Authentik (Discovery, JWKS oder Token-Endpunkt) ist nicht erreichbar."""


class OidcConfigError(Exception):
    """Die Antwort von Authentik passt nicht zur Konfiguration (z. B. anderer Issuer)."""


class LinkError(ValueError):
    """Verknüpfung nicht möglich (Meldung ist für Menschen gedacht)."""


# ── Konfiguration ────────────────────────────────────────────────────────

def normalize_issuer(issuer):
    """Issuer ohne abschließenden Schrägstrich – so wird er gespeichert und verglichen."""
    return (issuer or '').strip().rstrip('/')


def _cfg(app=None):
    return (app or current_app).config


def enabled(app=None):
    """OIDC ist an, wenn OIDC_ENABLED gesetzt ist und Issuer und Client-ID konfiguriert sind."""
    cfg = _cfg(app)
    return bool(cfg.get('OIDC_ENABLED') and cfg.get('OIDC_ISSUER') and cfg.get('OIDC_CLIENT_ID'))


def oidc_only(app=None):
    """Nur OIDC-Login (Passwort-Login nur noch für Admins über /login?local=1)."""
    return enabled(app) and bool(_cfg(app).get('OIDC_ONLY'))


def configured_issuer(app=None):
    return normalize_issuer(_cfg(app).get('OIDC_ISSUER'))


def discovery_url(app=None):
    return configured_issuer(app) + '/.well-known/openid-configuration'


def issuer_origin(app=None):
    """https://auth.example.org – für die CSP (form-action), damit Weiterleitungen nach POST gehen."""
    parts = urlsplit(configured_issuer(app))
    if parts.scheme in ('http', 'https') and parts.netloc:
        return f'{parts.scheme}://{parts.netloc}'
    return None


def base_url():
    """Öffentliche Basis-URL der App (APP_BASE_URL) oder – ersatzweise – aus der Anfrage."""
    base = (_cfg().get('APP_BASE_URL') or '').rstrip('/')
    return base or url_for('index', _external=True).rstrip('/')


def redirect_uri():
    base = (_cfg().get('APP_BASE_URL') or '').rstrip('/')
    if base:
        return base + CALLBACK_PATH
    return url_for('oidc_callback', _external=True)


def init_app(app):
    _oauth.init_app(app)
    cfg = app.config
    if cfg.get('OIDC_ENABLED') and not enabled(app):
        logger.error("OIDC_ENABLED ist gesetzt, aber OIDC_ISSUER oder OIDC_CLIENT_ID fehlt – OIDC bleibt aus")
    elif enabled(app):
        if not cfg.get('APP_BASE_URL'):
            logger.warning("APP_BASE_URL fehlt – die redirect_uri wird aus der Anfrage gebildet. "
                           "Hinter einem Reverse Proxy APP_BASE_URL setzen (z. B. https://printcostcalc.example.org)")
        if cfg.get('OIDC_AUTO_CREATE') and not cfg.get('OIDC_ALLOWED_GROUPS'):
            logger.warning("OIDC_AUTO_CREATE ist gesetzt, aber OIDC_ALLOWED_GROUPS ist leer – "
                           "Konten werden nur mit Gruppenprüfung angelegt, also gar nicht")
        logger.info("Login über OIDC aktiv (Issuer %s)", configured_issuer(app))


# ── Authlib-Client ───────────────────────────────────────────────────────

def get_client():
    """Authlib-Client zur aktuellen Konfiguration (wird pro Konfiguration einmal angelegt).

    Der Client hält Discovery und JWKS im Speicher. Unbekannte Schlüssel-IDs (Rotation)
    lösen in Authlib ein erneutes Laden des JWKS aus.
    """
    cfg = _cfg()
    secret = cfg.get('OIDC_CLIENT_SECRET') or ''
    key = (configured_issuer(), cfg.get('OIDC_CLIENT_ID'), secret, cfg.get('OIDC_SCOPES'))
    with _lock:
        client = _clients.get(key)
        if client is None:
            client_kwargs = {
                'scope': cfg.get('OIDC_SCOPES') or 'openid profile email',
                'code_challenge_method': 'S256',
                'default_timeout': HTTP_TIMEOUT,
            }
            if not secret:
                client_kwargs['token_endpoint_auth_method'] = 'none'   # public client
            client = _oauth.register(
                f'oidc{len(_clients)}',
                client_id=cfg.get('OIDC_CLIENT_ID'),
                client_secret=secret or None,
                server_metadata_url=discovery_url(),
                client_kwargs=client_kwargs,
            )
            _clients[key] = client
        return client


def load_metadata(client):
    """Discovery laden (einmal, danach aus dem Speicher). Fehler → OidcUnavailable/OidcConfigError.

    Schlägt das Laden fehl, bleibt nichts im Cache – der nächste Klick versucht es erneut.
    """
    for attempt in (1, 2):
        try:
            metadata = client.load_server_metadata()
            break
        except (requests.RequestException, ValueError) as exc:
            if attempt == 2:
                logger.warning("OIDC-Discovery nicht erreichbar (%s): %s", discovery_url(), type(exc).__name__)
                raise OidcUnavailable() from exc
            time.sleep(RETRY_PAUSE)
    issuer = metadata.get('issuer')
    if normalize_issuer(issuer) != configured_issuer() or not metadata.get('authorization_endpoint') \
            or not metadata.get('token_endpoint') or not metadata.get('jwks_uri'):
        # Nicht cachen: nach einer Korrektur in Authentik soll der nächste Versuch neu laden
        client.server_metadata.clear()
        logger.error("OIDC-Discovery passt nicht zur Konfiguration (issuer=%r, erwartet %r)",
                     issuer, configured_issuer())
        raise OidcConfigError()
    # ID-Token nur mit RS256 (Schlüssel aus dem JWKS) annehmen – egal, was die Discovery anbietet
    metadata['id_token_signing_alg_values_supported'] = ['RS256']
    return metadata


def claims_options(metadata):
    """Prüfregeln fürs ID-Token. Signatur, exp/iat und nonce prüft Authlib selbst.

    aud muss ausdrücklich hier stehen: Authlib prüft aud sonst nur indirekt über azp – ein Token
    mit fremdem aud und passendem azp käme durch.
    """
    return {
        'iss': {'essential': True, 'values': [metadata['issuer']]},
        'aud': {'essential': True, 'values': [_cfg().get('OIDC_CLIENT_ID')]},
        'sub': {'essential': True},
        'exp': {'essential': True},
        'iat': {'essential': True},
    }


def groups_ok(claims):
    """OIDC_ALLOWED_GROUPS (optional): mindestens eine der Gruppen muss im groups-Claim stehen."""
    allowed = _cfg().get('OIDC_ALLOWED_GROUPS') or []
    if not allowed:
        return True
    groups = claims.get('groups') or []
    if not isinstance(groups, list):
        return False
    return bool(set(allowed) & {g for g in groups if isinstance(g, str)})


def end_session_url(id_token=None):
    """URL fürs Abmelden bei Authentik (RP-initiated Logout) oder None (nur lokal abmelden)."""
    if not (enabled() and _cfg().get('OIDC_RP_LOGOUT')):
        return None
    try:
        metadata = load_metadata(get_client())
    except (OidcUnavailable, OidcConfigError):
        return None
    endpoint = metadata.get('end_session_endpoint')
    if not endpoint:
        return None
    from urllib.parse import urlencode
    params = {'client_id': _cfg().get('OIDC_CLIENT_ID'),
              'post_logout_redirect_uri': base_url() + url_for('login')}
    if id_token:
        params['id_token_hint'] = id_token
    return endpoint + ('&' if '?' in endpoint else '?') + urlencode(params)


# ── Verknüpfungen (issuer, sub) ↔ Konto ──────────────────────────────────

def check_subject(subject):
    subject = (subject or '').strip()
    if not _SUB_RE.match(subject):
        raise LinkError('Ungültiger sub (1–255 Zeichen, keine Leerzeichen).')
    return subject


def find_identity(issuer, subject):
    from models import OidcIdentity
    return OidcIdentity.query.filter_by(issuer=normalize_issuer(issuer), subject=subject).first()


def identity_for(user, issuer=None):
    from models import OidcIdentity
    return OidcIdentity.query.filter_by(user_id=user.id,
                                        issuer=normalize_issuer(issuer or configured_issuer())).first()


def link(user, subject, issuer=None):
    """Konto mit (issuer, sub) verknüpfen. Gibt (identity, vorheriger_sub_oder_None) zurück.

    Ein sub, der schon an einem anderen Konto hängt, wird nicht umgehängt (LinkError).
    Hat das Konto für diesen Issuer schon einen anderen sub, wird er ersetzt.
    """
    from models import OidcIdentity, db
    issuer = normalize_issuer(issuer or configured_issuer())
    if not issuer:
        raise LinkError('Kein Issuer bekannt (OIDC_ISSUER setzen oder --issuer angeben).')
    subject = check_subject(subject)
    existing = find_identity(issuer, subject)
    if existing and existing.user_id != user.id:
        raise LinkError('Dieser Authentik-Login ist bereits mit einem anderen Konto verknüpft.')
    if existing:
        return existing, None
    previous = None
    identity = identity_for(user, issuer)
    if identity:
        previous = identity.subject
        identity.subject = subject
        identity.created_at = datetime.now(timezone.utc)
        identity.last_login_at = None
        identity.last_id_token = None
    else:
        identity = OidcIdentity(user_id=user.id, issuer=issuer, subject=subject)
        db.session.add(identity)
    db.session.commit()
    return identity, previous


def unlink(user, issuer=None):
    """Verknüpfung(en) lösen. Ohne Issuer: die zum konfigurierten Issuer, sonst alle. Gibt die Anzahl zurück."""
    from models import OidcIdentity, db
    query = OidcIdentity.query.filter_by(user_id=user.id)
    issuer = normalize_issuer(issuer or configured_issuer())
    if issuer:
        query = query.filter_by(issuer=issuer)
    count = 0
    for identity in query.all():
        db.session.delete(identity)
        count += 1
    db.session.commit()
    return count


def auto_create_user(claims):
    """Neues, einfaches Konto (nie Admin) – nur mit OIDC_AUTO_CREATE und erfüllter Gruppenprüfung.

    Gibt den Benutzer zurück oder wirft LinkError. Ein vorhandenes Konto mit gleichem Namen wird
    nie übernommen (sonst ließe sich ein fremdes Konto kapern).
    """
    from werkzeug.security import generate_password_hash
    from models import OidcIdentity, User, db
    cfg = _cfg()
    if not (cfg.get('OIDC_AUTO_CREATE') and cfg.get('OIDC_ALLOWED_GROUPS') and groups_ok(claims)):
        raise LinkError('not-allowed')
    username = str(claims.get('preferred_username') or claims.get('nickname') or '').strip()[:80]
    if not username:
        raise LinkError('Authentik liefert keinen Benutzernamen (preferred_username). Bitte an den Admin wenden.')
    if User.query.filter_by(username=username).first():
        raise LinkError(f'Es gibt schon ein Konto „{username}“, das nicht mit diesem Authentik-Login '
                        'verknüpft ist. Bitte an den Admin wenden.')
    # Zufälliges, nirgends gespeichertes Passwort: Anmeldung nur über Authentik
    user = User(username=username, is_admin=False,
                password_hash=generate_password_hash(secrets.token_urlsafe(32)))
    db.session.add(user)
    db.session.flush()
    db.session.add(OidcIdentity(user_id=user.id, issuer=normalize_issuer(claims['iss']), subject=claims['sub']))
    db.session.commit()
    return user
