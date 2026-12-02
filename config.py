import os

basedir = os.path.abspath(os.path.dirname(__file__))


def _engine_options(uri):
    if uri.startswith('sqlite'):
        # timeout: Web- und Worker-Prozess schreiben ggf. gleichzeitig in dieselbe SQLite-Datei
        return {'connect_args': {'check_same_thread': False, 'timeout': 30}}
    return {}


class Config:
    SECRET_KEY = os.environ.get('SECRET_KEY') or 'printcostcalc-geheim-aendern'
    SQLALCHEMY_DATABASE_URI = os.environ.get('DATABASE_URL') or 'sqlite:///' + os.path.join(basedir, 'instance', 'printcostcalc.db')
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = _engine_options(SQLALCHEMY_DATABASE_URI)
    MAX_CONTENT_LENGTH = 50 * 1024 * 1024
    INSTANCE_DIR = os.environ.get('PCC_INSTANCE_DIR') or os.path.join(basedir, 'instance')
