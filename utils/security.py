"""Sicherheitsfunktionen: Header/CSP, CSRF, Proxy-Konfiguration, Login-Drosselung, Zielprüfung (SSRF).

Alles, was die App gegen Angriffe von außen härtet, liegt hier gebündelt; app.py ruft nur init_app() auf.
"""
import ipaddress
import logging
import os
import re
import secrets
import socket
import threading
import time
from collections import deque
from urllib.parse import urlsplit

from flask import g, jsonify, request

logger = logging.getLogger(__name__)

MIN_PASSWORD_LENGTH = 12

# CDN für Bootstrap und Bootstrap Icons (siehe templates/base.html und static/sw.js)
CDN = 'https://cdn.jsdelivr.net'


# ── Proxy und Cookies ────────────────────────────────────────────────────

def trusted_proxies():
    """Anzahl vertrauenswürdiger Reverse-Proxys vor der App (PCC_TRUSTED_PROXIES).

    Nur dann wird X-Forwarded-For ausgewertet. Hinter Cloudflare + Nginx Proxy Manager: 2.
    """
    try:
        return max(0, int(os.environ.get('PCC_TRUSTED_PROXIES', '0')))
    except ValueError:
        return 0


_SECURE_ATTR = re.compile(r';\s*secure\s*(;|$)', re.IGNORECASE)


class SecureCookieMiddleware:
    """Setzt bei HTTPS-Anfragen das Secure-Attribut an allen Cookies (Session und "Angemeldet bleiben").

    Statisch geht das nicht: Dieselbe Installation wird oft auch per http://<LAN-IP>:5002 genutzt,
    dort würde ein festes Secure-Cookie den Login verhindern.
    """

    def __init__(self, wsgi_app):
        self.wsgi_app = wsgi_app

    def __call__(self, environ, start_response):
        if environ.get('wsgi.url_scheme') != 'https':
            return self.wsgi_app(environ, start_response)

        def _start_response(status, headers, exc_info=None):
            headers = [(k, v + '; Secure') if k.lower() == 'set-cookie' and not _SECURE_ATTR.search(v) else (k, v)
                       for k, v in headers]
            return start_response(status, headers, exc_info)

        return self.wsgi_app(environ, _start_response)


# ── Security-Header und Content-Security-Policy ─────────────────────────

def csp_nonce():
    if 'csp_nonce' not in g:
        g.csp_nonce = secrets.token_urlsafe(16)
    return g.csp_nonce


def _form_action():
    """'self' – plus Authentik, wenn OIDC an ist: „Mit Authentik verbinden“ und das Abmelden bei
    Authentik sind POST-Formulare, die dorthin weiterleiten; form-action gilt auch für Weiterleitungen."""
    from utils import oidc
    origin = oidc.issuer_origin() if oidc.enabled() else None
    return f"form-action 'self' {origin}" if origin else "form-action 'self'"


def _csp():
    return '; '.join([
        "default-src 'self'",
        f"script-src 'self' 'nonce-{csp_nonce()}' {CDN}",
        # Inline-style-Attribute werden im Markup und von Bootstrap genutzt
        f"style-src 'self' 'unsafe-inline' {CDN}",
        f"font-src 'self' {CDN}",
        "img-src 'self' data: blob:",
        # Der Service Worker lädt die CDN-Dateien per fetch() in den Offline-Cache
        f"connect-src 'self' {CDN}",
        "manifest-src 'self'",
        "worker-src 'self'",
        "object-src 'none'",
        "base-uri 'self'",
        _form_action(),
        "frame-ancestors 'none'",
    ])


def _security_headers(response):
    h = response.headers
    h.setdefault('Content-Security-Policy', _csp())
    h.setdefault('X-Content-Type-Options', 'nosniff')
    h.setdefault('X-Frame-Options', 'DENY')
    # same-origin: Flask-WTF prüft bei HTTPS den Referer gegen den eigenen Host
    h.setdefault('Referrer-Policy', 'same-origin')
    h.setdefault('Permissions-Policy', 'camera=(), microphone=(), geolocation=(), payment=()')
    h.setdefault('Cross-Origin-Opener-Policy', 'same-origin')
    if request.is_secure:
        h.setdefault('Strict-Transport-Security', 'max-age=31536000')
    return response


# ── CSRF ─────────────────────────────────────────────────────────────────

def _csrf_failed(error):
    from flask import flash, redirect, url_for
    logger.warning("CSRF-Prüfung fehlgeschlagen: %s %s (%s)", request.method, log_safe(request.path, 200), error.description)
    message = 'Sitzung abgelaufen oder Anfrage ungültig – bitte die Seite neu laden und erneut versuchen.'
    if request.path.startswith('/api/') or request.is_json or request.accept_mimetypes.best == 'application/json':
        return jsonify({'error': message}), 400
    flash(message, 'warning')
    target = url_for('index')
    ref = request.referrer
    if ref and urlsplit(ref).netloc == request.host:
        target = ref
    return redirect(target)


# ── Login-Drosselung ─────────────────────────────────────────────────────

class LoginThrottle:
    """Fehlversuche pro Benutzername und (falls zuverlässig bestimmbar) pro Client-IP.

    Im Speicher des Web-Prozesses: Es gibt genau einen (gunicorn mit einem Worker).
    """

    WINDOW_SECONDS = 15 * 60
    MAX_PER_USER = 10
    MAX_PER_IP = 30

    def __init__(self):
        self._fails = {}
        self._lock = threading.Lock()

    def _limit(self, key):
        return self.MAX_PER_USER if key[0] == 'user' else self.MAX_PER_IP

    def _recent(self, key, now):
        q = self._fails.get(key)
        if q is None:
            return None
        while q and now - q[0] > self.WINDOW_SECONDS:
            q.popleft()
        if not q:
            del self._fails[key]
            return None
        return q

    def blocked_for(self, keys, now=None):
        """Sekunden bis zum nächsten erlaubten Versuch (0 = erlaubt)."""
        now = time.monotonic() if now is None else now
        wait = 0
        with self._lock:
            for key in keys:
                q = self._recent(key, now)
                if q and len(q) >= self._limit(key):
                    wait = max(wait, self.WINDOW_SECONDS - (now - q[0]))
        return int(wait) + (1 if wait else 0)

    def failed(self, keys, now=None):
        now = time.monotonic() if now is None else now
        with self._lock:
            for key in keys:
                self._recent(key, now)
                self._fails.setdefault(key, deque()).append(now)
            if len(self._fails) > 10000:   # Speicher begrenzen (viele zufällige Benutzernamen)
                for key in list(self._fails)[:5000]:
                    del self._fails[key]

    def succeeded(self, username):
        with self._lock:
            self._fails.pop(('user', username), None)

    def reset(self):
        with self._lock:
            self._fails.clear()


login_throttle = LoginThrottle()


def login_keys(username):
    """Schlüssel für die Drosselung. Die IP zählt nur, wenn sie verlässlich ist:
    direkt verbunden (kein X-Forwarded-For) oder hinter konfigurierten Proxys (PCC_TRUSTED_PROXIES).
    Sonst wäre es die IP des Proxys und ein Angreifer könnte alle anderen aussperren."""
    keys = [('user', (username or '').casefold()[:80])]
    if trusted_proxies() > 0 or 'X-Forwarded-For' not in request.headers:
        keys.append(('ip', request.remote_addr or '?'))
    return keys


def log_safe(value, limit=80):
    """Benutzereingaben für Logzeilen entschärfen (keine Zeilenumbrüche/Steuerzeichen)."""
    return re.sub(r'[\x00-\x1f\x7f]', '?', str(value or ''))[:limit]


# ── Ziele für ausgehende Verbindungen (SSRF) ─────────────────────────────
# Spoolman und der Drucker liegen fast immer im LAN – private Adressen und localhost sind daher
# erlaubt. Gesperrt sind Adressen, die nie ein Spoolman/Drucker sind (Link-Local inkl.
# Cloud-Metadaten 169.254.169.254, Multicast, 0.0.0.0, reservierte Bereiche). Die eigentliche
# Absicherung: Nur Admins dürfen diese Ziele festlegen und testen.

_HOST_RE = re.compile(r'^[A-Za-z0-9._\-]{1,253}$|^\[?[0-9A-Fa-f:.]+\]?$')


def _blocked_ip(ip):
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    # ::1 liegt in ::/8 und gilt für Python als "reserved" – Loopback (z. B. localhost) ist aber erlaubt
    if ip.is_loopback:
        return False
    return ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved


def check_host(host):
    """None, wenn der Host als Ziel erlaubt ist, sonst eine Fehlermeldung."""
    host = (host or '').strip().strip('[]')
    if not host or not _HOST_RE.match(host):
        return 'Ungültiger Hostname'
    try:
        infos = socket.getaddrinfo(host, None)
    except (socket.gaierror, UnicodeError):
        # Nicht auflösbar: keine Gefahr, die Verbindung scheitert ohnehin (z. B. DNS kurz weg)
        return None
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0].split('%', 1)[0])
        except ValueError:
            return 'Ungültige Adresse'
        if _blocked_ip(ip):
            return 'Diese Zieladresse ist nicht erlaubt'
    return None


def check_spoolman_url(url):
    """None, wenn die Spoolman-URL erlaubt ist, sonst eine Fehlermeldung."""
    try:
        parts = urlsplit((url or '').strip())
    except ValueError:
        return 'Ungültige URL'
    if parts.scheme not in ('http', 'https') or not parts.hostname:
        return 'Die URL muss mit http:// oder https:// beginnen'
    try:
        parts.port
    except ValueError:
        return 'Ungültiger Port'
    return check_host(parts.hostname)


def describe_request_error(exc):
    """Fehler beim Abruf von Spoolman als kurze Meldung, ohne Rohtexte der Gegenseite."""
    import requests
    if isinstance(exc, UnsafeTarget):
        return str(exc)
    if isinstance(exc, requests.Timeout):
        return 'Zeitüberschreitung'
    if isinstance(exc, requests.ConnectionError):
        return 'Verbindung abgelehnt oder Host nicht erreichbar'
    if isinstance(exc, requests.HTTPError) and exc.response is not None:
        return f'HTTP-Fehler {exc.response.status_code}'
    if isinstance(exc, (ValueError, TypeError, AttributeError)):
        return 'Antwort ist keine gültige Spoolman-Antwort'
    return 'Unbekannter Fehler'


def describe_ftp_error(exc):
    """Fehler beim FTP-Test als kurze Meldung."""
    import ftplib
    import ssl
    from utils.ftp_sync import PrinterRefused
    if isinstance(exc, (UnsafeTarget, PrinterRefused)):
        return str(exc)
    if isinstance(exc, ftplib.error_perm):
        return 'Anmeldung abgelehnt – Zugriffscode prüfen'
    if isinstance(exc, ssl.SSLError):
        return 'TLS-Fehler bei der Verbindung'
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return 'Zeitüberschreitung'
    if isinstance(exc, OSError):
        return 'Drucker nicht erreichbar'
    return 'Unbekannter Fehler'


class UnsafeTarget(ValueError):
    """Ziel einer ausgehenden Verbindung ist nicht erlaubt."""


# ── Einbindung ───────────────────────────────────────────────────────────

def init_app(app):
    from flask_wtf.csrf import CSRFError, CSRFProtect, generate_csrf
    from werkzeug.middleware.proxy_fix import ProxyFix

    # Reihenfolge: ProxyFix setzt Schema/Client-IP, danach sieht die Cookie-Middleware HTTPS.
    app.wsgi_app = SecureCookieMiddleware(app.wsgi_app)
    # X-Forwarded-Proto wird immer ausgewertet: Gefälscht schadet es nur dem Fälscher selbst
    # (Secure-Cookie über HTTP). X-Forwarded-For nur mit konfigurierten Proxys.
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=trusted_proxies(), x_proto=1)

    CSRFProtect(app)
    app.register_error_handler(CSRFError, _csrf_failed)
    app.after_request(_security_headers)

    @app.context_processor
    def _security_globals():
        return {'csp_nonce': csp_nonce, 'csrf_token': generate_csrf}
