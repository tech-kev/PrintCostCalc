"""Routen für den Login über OIDC (Authentik) und die Seite „Konto“ zum Verknüpfen.

/auth/oidc/login     Login starten (GET, Button auf der Login-Seite)
/auth/oidc/callback  Rückkehr von Authentik (GET, ohne CSRF-Formularschutz – state prüft Authlib)
/account             Verknüpfung ansehen, „Mit Authentik verbinden“ / „Verbindung trennen“

Ohne OIDC_ENABLED antworten alle Routen mit 404 und es gibt keinen Button.
"""
import logging
from datetime import datetime, timezone
from functools import wraps

import requests
from authlib.common.errors import AuthlibBaseError
from authlib.integrations.base_client.errors import MismatchingStateError, OAuthError
from flask import abort, current_app, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required, login_user

from models import User, db
from utils import oidc
from utils.security import log_safe

logger = logging.getLogger(__name__)

NO_ACCOUNT_MESSAGE = 'Kein Konto mit diesem Authentik-Login verknüpft. Bitte an den Admin wenden.'
UNAVAILABLE_MESSAGE = ('Authentik ist gerade nicht erreichbar. Bitte später erneut versuchen'
                       ' oder mit Benutzername und Passwort anmelden.')
CONFIG_MESSAGE = 'Die Anmeldung über Authentik ist falsch eingerichtet. Bitte an den Admin wenden.'

_INTENT_KEY = 'oidc_intent'
SESSION_FLAG = 'oidc_login'      # Sitzung wurde über OIDC angemeldet (für RP-Logout)


def oidc_route(f):
    """Ohne OIDC gibt es die Route nicht (404) – noch vor der Anmeldeprüfung."""
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not oidc.enabled():
            abort(404)
        return f(*args, **kwargs)
    return wrapper


def _error(message, status):
    return render_template('oidc_error.html', message=message), status


def _start(intent, back):
    """OIDC-Flow starten. Bei Ausfall: Meldung auf der Ausgangsseite statt 500."""
    try:
        client = oidc.get_client()
        oidc.load_metadata(client)
        session[_INTENT_KEY] = intent
        return client.authorize_redirect(oidc.redirect_uri())
    except oidc.OidcUnavailable:
        flash(UNAVAILABLE_MESSAGE, 'danger')
    except oidc.OidcConfigError:
        flash(CONFIG_MESSAGE, 'danger')
    return redirect(back)


# ── Login ────────────────────────────────────────────────────────────────

@oidc_route
def oidc_login():
    if current_user.is_authenticated:
        return redirect(url_for('calculation_new'))
    return _start({'action': 'login'}, url_for('login'))


@oidc_route
def oidc_callback():
    intent = session.pop(_INTENT_KEY, None) or {'action': 'login'}
    if request.args.get('error'):
        error = request.args.get('error')
        logger.info("OIDC-Login von Authentik abgelehnt: %s", log_safe(error))
        if error == 'access_denied':
            return _error('Authentik hat die Anmeldung abgelehnt – entweder abgebrochen oder dein '
                          'Authentik-Konto ist für PrintCostCalc nicht freigegeben.', 403)
        return _error('Die Anmeldung über Authentik ist fehlgeschlagen. Bitte erneut versuchen.', 400)

    try:
        client = oidc.get_client()
        metadata = oidc.load_metadata(client)
        token = client.authorize_access_token(claims_options=oidc.claims_options(metadata),
                                              leeway=oidc.LEEWAY_SECONDS)
    except MismatchingStateError:
        logger.warning("OIDC-Callback mit unbekanntem state von %s", request.remote_addr)
        return _error('Die Anmeldung ist abgelaufen oder ungültig. Bitte erneut versuchen.', 400)
    except oidc.OidcUnavailable:
        return _error(UNAVAILABLE_MESSAGE, 503)
    except oidc.OidcConfigError:
        return _error(CONFIG_MESSAGE, 500)
    except requests.RequestException as exc:
        logger.warning("OIDC-Token-Abruf fehlgeschlagen: %s", type(exc).__name__)
        return _error(UNAVAILABLE_MESSAGE, 503)
    except (OAuthError, AuthlibBaseError, ValueError, KeyError) as exc:
        # Token ungültig: Signatur, iss, aud, exp/iat, nonce – oder der Code wurde abgelehnt
        logger.warning("OIDC-Token abgelehnt: %s: %s", type(exc).__name__, log_safe(str(exc), 200))
        return _error('Die Antwort von Authentik ist ungültig. Bitte erneut versuchen.', 400)

    claims = token.get('userinfo')
    if not claims or not claims.get('sub'):
        # Ohne ID-Token gibt es keine nonce-Prüfung – nicht anmelden
        logger.warning("OIDC-Antwort ohne ID-Token")
        return _error('Die Antwort von Authentik enthält kein ID-Token.', 400)
    issuer, subject = oidc.normalize_issuer(claims['iss']), claims['sub']

    if not oidc.groups_ok(claims):
        logger.warning("OIDC-Login abgelehnt (Gruppe fehlt) für sub %s", log_safe(subject))
        return _error('Dein Authentik-Konto ist für PrintCostCalc nicht freigegeben. '
                      'Bitte an den Admin wenden.', 403)

    if intent.get('action') == 'link':
        return _finish_link(intent, issuer, subject)
    return _finish_login(issuer, subject, claims, token)


def _finish_login(issuer, subject, claims, token):
    identity = oidc.find_identity(issuer, subject)
    if identity is None:
        try:
            user = oidc.auto_create_user(claims)
        except oidc.LinkError as exc:
            logger.warning("OIDC-Login mit unbekanntem sub %s abgelehnt", log_safe(subject))
            message = NO_ACCOUNT_MESSAGE if str(exc) == 'not-allowed' else str(exc)
            return _error(message, 403)
        logger.info("OIDC: Konto '%s' automatisch angelegt", log_safe(user.username))
        identity = oidc.find_identity(issuer, subject)
    user = db.session.get(User, identity.user_id)

    # Neue Sitzung: alles aus der Zeit vor dem Login verwerfen (Schutz vor Session-Fixation)
    session.clear()
    login_user(user)
    session[SESSION_FLAG] = True
    identity.last_login_at = datetime.now(timezone.utc)
    identity.last_id_token = token.get('id_token') if current_app.config.get('OIDC_RP_LOGOUT') else None
    db.session.commit()
    logger.info("User '%s' logged in via OIDC", log_safe(user.username))
    return redirect(url_for('calculation_new'))


def _finish_link(intent, issuer, subject):
    if not current_user.is_authenticated or current_user.id != intent.get('user_id'):
        return _error('Bitte zuerst mit Benutzername und Passwort anmelden und dann verknüpfen.', 400)
    if issuer != oidc.configured_issuer():
        return _error(CONFIG_MESSAGE, 500)
    try:
        _identity, previous = oidc.link(current_user, subject, issuer)
    except oidc.LinkError as exc:
        logger.warning("OIDC-Verknüpfung für '%s' abgelehnt: %s", log_safe(current_user.username), exc)
        return _error(str(exc), 409)
    logger.info("User '%s' linked OIDC sub %s%s", log_safe(current_user.username), log_safe(subject),
                f' (ersetzt {log_safe(previous)})' if previous else '')
    flash('Dein Konto ist jetzt mit Authentik verbunden.', 'success')
    return redirect(url_for('account'))


# ── Konto: selbst verknüpfen ─────────────────────────────────────────────

@oidc_route
@login_required
def account():
    return render_template('account.html', identity=oidc.identity_for(current_user))


@oidc_route
@login_required
def account_oidc_link():
    return _start({'action': 'link', 'user_id': current_user.id}, url_for('account'))


@oidc_route
@login_required
def account_oidc_unlink():
    if oidc.oidc_only() and not current_user.is_admin:
        flash('Ohne Authentik-Verknüpfung könntest du dich nicht mehr anmelden (nur Login über Authentik).',
              'danger')
        return redirect(url_for('account'))
    if oidc.unlink(current_user):
        logger.info("User '%s' unlinked OIDC", log_safe(current_user.username))
        flash('Die Verbindung zu Authentik wurde getrennt.', 'success')
    return redirect(url_for('account'))


# ── Login-Seite und Abmelden ─────────────────────────────────────────────

def login_page_context():
    """Was die Login-Seite zeigt: OIDC-Button, Passwortformular, Notzugang (/login?local=1)."""
    local = request.args.get('local') == '1'
    return {
        'oidc_button': current_app.config.get('OIDC_BUTTON_LABEL') if oidc.enabled() else None,
        'password_form': not oidc.oidc_only() or local,
        'local_mode': oidc.oidc_only() and local,
    }


def logout_redirect_target(user):
    """Nach dem lokalen Abmelden: Authentik-Abmeldung (nur mit OIDC_RP_LOGOUT und OIDC-Sitzung) oder None."""
    if not session.get(SESSION_FLAG) or not current_app.config.get('OIDC_RP_LOGOUT') or not oidc.enabled():
        return None
    identity = oidc.identity_for(user)
    id_token = identity.last_id_token if identity else None
    url = oidc.end_session_url(id_token)
    if identity and id_token:
        identity.last_id_token = None
        db.session.commit()
    return url


def register(app):
    oidc.init_app(app)
    app.add_url_rule('/auth/oidc/login', 'oidc_login', oidc_login)
    app.add_url_rule(oidc.CALLBACK_PATH, 'oidc_callback', oidc_callback)
    app.add_url_rule('/account', 'account', account)
    app.add_url_rule('/account/oidc/link', 'account_oidc_link', account_oidc_link, methods=['POST'])
    app.add_url_rule('/account/oidc/unlink', 'account_oidc_unlink', account_oidc_unlink, methods=['POST'])
    # Der Callback ist ein GET-Redirect von Authentik ohne CSRF-Token; state/nonce prüft Authlib
    app.extensions['csrf'].exempt(oidc_callback)

    @app.context_processor
    def _oidc_globals():
        return {'oidc_enabled': oidc.enabled()}
