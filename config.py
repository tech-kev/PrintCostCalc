import logging
import os
import secrets

basedir = os.path.abspath(os.path.dirname(__file__))

# Früher als Standard ausgelieferte (öffentlich bekannte) Schlüssel: werden nie verwendet.
INSECURE_SECRET_KEYS = {'printcostcalc-geheim-aendern', 'change-me-to-a-random-secret'}
MIN_SECRET_KEY_LENGTH = 16


def _engine_options(uri):
    if uri.startswith('sqlite'):
        # timeout: Web- und Worker-Prozess schreiben ggf. gleichzeitig in dieselbe SQLite-Datei
        return {'connect_args': {'check_same_thread': False, 'timeout': 30}}
    return {}


def load_secret_key(instance_dir, env_value=None):
    """SECRET_KEY aus der Umgebung – oder zufällig erzeugt und in instance/secret_key gespeichert.

    Mit einem bekannten Schlüssel ließen sich Session-Cookies fälschen (Anmeldung als beliebiger
    Benutzer). Deshalb gibt es keinen festen Standardwert: Fehlt SECRET_KEY, ist er zu kurz oder ist
    es ein früher ausgelieferter Beispielwert, wird einmalig ein zufälliger Schlüssel erzeugt.
    Web- und Worker-Prozess lesen dieselbe Datei (atomar angelegt, kein Wettlauf).
    """
    log = logging.getLogger('config')
    key = (env_value if env_value is not None else os.environ.get('SECRET_KEY') or '').strip()
    if key and key not in INSECURE_SECRET_KEYS and len(key) >= MIN_SECRET_KEY_LENGTH:
        return key
    if key:
        log.warning("SECRET_KEY ist unsicher (Beispielwert oder kürzer als %d Zeichen) und wird ignoriert – "
                    "nutze zufälligen Schlüssel aus instance/secret_key", MIN_SECRET_KEY_LENGTH)
    path = os.path.join(instance_dir, 'secret_key')
    stored = _read_key(path)
    if stored:
        return stored
    os.makedirs(instance_dir, exist_ok=True)
    tmp = f'{path}.{os.getpid()}.tmp'
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as f:
        f.write(secrets.token_hex(32) + '\n')
    try:
        os.link(tmp, path)          # schlägt fehl, wenn ein anderer Prozess schneller war
    except FileExistsError:
        pass
    finally:
        os.unlink(tmp)
    return _read_key(path)


def _read_key(path):
    try:
        with open(path, encoding='utf-8') as f:
            return f.read().strip() or None
    except OSError:
        return None


class Config:
    INSTANCE_DIR = os.environ.get('PCC_INSTANCE_DIR') or os.path.join(basedir, 'instance')
    SECRET_KEY = load_secret_key(INSTANCE_DIR)
    SQLALCHEMY_DATABASE_URI = os.environ.get('DATABASE_URL') or 'sqlite:///' + os.path.join(basedir, 'instance', 'printcostcalc.db')
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = _engine_options(SQLALCHEMY_DATABASE_URI)
    MAX_CONTENT_LENGTH = 50 * 1024 * 1024

    # Cookies: Secure wird bei HTTPS-Anfragen automatisch ergänzt (utils/security.py)
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'
    REMEMBER_COOKIE_HTTPONLY = True
    REMEMBER_COOKIE_SAMESITE = 'Lax'

    # CSRF-Token gilt so lange wie die Sitzung (Seiten bleiben auf dem Handy oft stundenlang offen)
    WTF_CSRF_TIME_LIMIT = None
