"""MQTT-Integration gegen einen lokalen Mosquitto als Drucker-Simulator.

TLS (max. 1.2), Benutzer "bblp", Passwort = Zugriffscode. Geprüft werden: Verbindung +
einmaliges pushall, Ablehnung bei falschem Passwort, Verbindungslimit (max_connections)
und Reconnect mit wachsendem Abstand. Läuft im Test-Image (tests/Dockerfile.test), das
Mosquitto mitbringt. Fehlt mosquitto, wird der Test mit Begründung übersprungen.
"""
import json
import os
import shutil
import socket
import subprocess
import threading
import time

import pytest

MOSQUITTO = shutil.which('mosquitto')
PASSWD = shutil.which('mosquitto_passwd')
pytestmark = pytest.mark.skipif(not (MOSQUITTO and PASSWD and shutil.which('openssl')),
                                reason='mosquitto/openssl nicht installiert – Test-Image tests/Dockerfile.test verwenden')

SERIAL = 'TESTSERIAL01'
CODE = 'testcode1'   # nur für den lokalen Testbroker


def free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture(scope='module')
def certs(tmp_path_factory):
    d = tmp_path_factory.mktemp('certs')
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                    '-keyout', str(d / 'key.pem'), '-out', str(d / 'cert.pem'), '-subj', '/CN=simulated-printer'],
                   check=True, capture_output=True)
    pw = d / 'passwd'
    subprocess.run([PASSWD, '-c', '-b', str(pw), 'bblp', CODE], check=True, capture_output=True)
    os.chmod(pw, 0o600)
    return d


class Broker:
    def __init__(self, certs, tmp, max_connections=-1):
        self.port = free_port()
        conf = tmp / f'mosquitto-{self.port}.conf'
        self.log = tmp / f'mosquitto-{self.port}.log'
        conf.write_text('\n'.join([
            'per_listener_settings false', 'allow_anonymous false',
            f'password_file {certs / "passwd"}',
            f'listener {self.port} 127.0.0.1',
            f'certfile {certs / "cert.pem"}', f'keyfile {certs / "key.pem"}',
            'tls_version tlsv1.2',
            f'max_connections {max_connections}',
            f'log_dest file {self.log}', 'log_type all', '']))
        self.proc = subprocess.Popen([MOSQUITTO, '-c', str(conf)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(50):
            try:
                socket.create_connection(('127.0.0.1', self.port), timeout=0.2).close()
                return
            except OSError:
                time.sleep(0.1)
        raise RuntimeError('mosquitto startet nicht: ' + (self.log.read_text() if self.log.exists() else ''))

    def stop(self):
        self.proc.terminate()
        self.proc.wait(5)


class PrinterSimulator:
    """Antwortet auf pushall mit einem vollständigen Bericht, sendet danach Deltas."""

    def __init__(self, port, report):
        import paho.mqtt.client as mqtt
        from utils.bambu_mqtt import tls_context
        self.requests = []
        self.report = report
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id='printer-sim')
        self.client.username_pw_set('bblp', CODE)
        self.client.tls_set_context(tls_context())
        self.connected = threading.Event()
        self.client.on_connect = self._on_connect
        self.client.on_message = self._on_message
        self.client.connect('127.0.0.1', port)
        self.client.loop_start()
        assert self.connected.wait(5), 'Simulator konnte sich nicht verbinden'

    def _on_connect(self, c, u, f, rc, p=None):
        c.subscribe(f'device/{SERIAL}/request')
        self.connected.set()

    def _on_message(self, c, u, msg):
        data = json.loads(msg.payload)
        self.requests.append(data)
        if data.get('pushing', {}).get('command') == 'pushall':
            self.send(self.report)

    def send(self, payload):
        self.client.publish(f'device/{SERIAL}/report', json.dumps(payload))

    def close(self):
        self.client.disconnect()
        self.client.loop_stop()


def wait_for(fn, timeout=10.0, step=0.1):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(step)
    return fn()


@pytest.fixture
def mqtt_settings(app_ctx):
    from models import Settings, WorkerState, db
    s = Settings.query.first() or Settings()
    db.session.add(s)
    st = db.session.get(WorkerState, 1)
    if st:
        st.printer_state = {}
        st.mqtt_status = 'aus'
    db.session.commit()

    def set_(host='127.0.0.1', code=CODE, serial=SERIAL, enabled=True):
        s.ftp_host, s.ftp_access_code, s.printer_serial, s.mqtt_enabled = host, code, serial, enabled
        db.session.commit()
    return set_


def state(flask_app):
    from models import WorkerState, db
    with flask_app.app_context():
        st = db.session.get(WorkerState, 1)
        if st is None:          # Dienst hat seinen Zustand noch nicht geschrieben → weiter warten
            return None, '', {}
        db.session.refresh(st)
        return st.mqtt_status, st.mqtt_error, dict(st.printer_state or {})


REPORT = {'print': {'command': 'push_status', 'gcode_state': 'IDLE', 'subtask_name': '', 'gcode_file': '',
                    'ams': {'tray_exist_bits': '5', 'ams': [{'id': '0', 'tray': [
                        {'id': '0', 'tray_type': 'PLA', 'tray_color': 'FF0000FF', 'tray_info_idx': 'GFA00'},
                        {'id': '1'},
                        {'id': '2', 'tray_type': 'PETG', 'tray_color': '0000FFFF', 'tray_info_idx': 'GFG99'},
                        {'id': '3'}]}]}}}


def test_connect_pushall_and_reports(certs, tmp_path, flask_app, mqtt_settings):
    from utils.bambu_mqtt import MqttService
    broker = Broker(certs, tmp_path)
    sim = PrinterSimulator(broker.port, REPORT)
    svc = MqttService(flask_app, backoff_min=0.2, backoff_max=1.0, port=broker.port, write_interval=0)
    try:
        mqtt_settings()
        svc.tick()
        assert wait_for(lambda: state(flask_app)[0] == 'verbunden'), state(flask_app)
        assert wait_for(lambda: state(flask_app)[2].get('ams_slots'))
        ams = state(flask_app)[2]['ams_slots']
        assert [(a['empty'], a['material'], a['color']) for a in ams] == [
            (False, 'PLA', 'FF0000'), (True, '', ''), (False, 'PETG', '0000FF'), (True, '', '')]
        # genau eine Anfrage, und zwar pushall – keine Steuerbefehle
        time.sleep(0.5)
        assert sim.requests == [{'pushing': {'sequence_id': '0', 'command': 'pushall', 'version': 1, 'push_target': 1}}]
        # inkrementeller Bericht wird gemergt
        sim.send({'print': {'gcode_state': 'RUNNING', 'subtask_name': 'irgendwas', 'mc_percent': 3}})
        assert wait_for(lambda: (state(flask_app)[2].get('job') or {}).get('gcode_state') == 'RUNNING')
        assert state(flask_app)[2]['ams_slots'][0]['material'] == 'PLA'
        # mit unserem TLS-Kontext wird höchstens TLS 1.2 ausgehandelt
        from utils.bambu_mqtt import tls_context
        tls = tls_context().wrap_socket(socket.create_connection(('127.0.0.1', broker.port), timeout=5))
        assert tls.version() == 'TLSv1.2'
        tls.close()
    finally:
        svc.stop()
        sim.close()
        broker.stop()


def test_wrong_password_is_rejected_with_backoff(certs, tmp_path, flask_app, mqtt_settings):
    from utils.bambu_mqtt import MqttService
    broker = Broker(certs, tmp_path)
    svc = MqttService(flask_app, backoff_min=0.3, backoff_max=1.2, port=broker.port, write_interval=0)
    try:
        mqtt_settings(code='falsch')
        svc.tick()
        assert wait_for(lambda: state(flask_app)[0] == 'abgelehnt'), state(flask_app)
        assert 'abgelehnt' in state(flask_app)[1].lower()
        assert wait_for(lambda: len(svc.attempts) >= 4, timeout=8)
        gaps = [b - a for a, b in zip(svc.attempts, svc.attempts[1:])]
        # Abstand wächst (0,3 → 0,6 → 1,2) und ist gedeckelt
        assert gaps[0] >= 0.25 and gaps[1] > gaps[0] * 1.5 and gaps[2] >= 1.1
        assert max(gaps) < 2.5
        # Korrektur des Zugriffscodes → Neustart der Verbindung
        mqtt_settings(code=CODE)
        svc.tick()
        assert wait_for(lambda: state(flask_app)[0] == 'verbunden'), state(flask_app)
    finally:
        svc.stop()
        broker.stop()


def test_connection_limit_and_reconnect(certs, tmp_path, flask_app, mqtt_settings):
    """max_connections 1: Der Simulator belegt die einzige Verbindung (z. B. Bambu Studio)."""
    from utils.bambu_mqtt import MqttService
    broker = Broker(certs, tmp_path, max_connections=1)
    sim = PrinterSimulator(broker.port, REPORT)
    svc = MqttService(flask_app, backoff_min=0.3, backoff_max=1.0, port=broker.port, write_interval=0)
    try:
        mqtt_settings()
        svc.tick()
        assert wait_for(lambda: state(flask_app)[0] in ('getrennt', 'abgelehnt')), state(flask_app)
        assert 'Verbindungslimit' in state(flask_app)[1] or state(flask_app)[0] == 'abgelehnt'
        n = len(svc.attempts)
        assert wait_for(lambda: len(svc.attempts) > n + 1, timeout=5), 'kein erneuter Versuch'
        # andere Verbindung wird frei → Reconnect gelingt
        sim.close()
        assert wait_for(lambda: state(flask_app)[0] == 'verbunden', timeout=10), state(flask_app)
        assert svc.connect_count == 1
    finally:
        svc.stop()
        broker.stop()


def test_disabled_and_unconfigured(flask_app, mqtt_settings):
    from utils.bambu_mqtt import MqttService
    from utils.worker import update_state
    # veralteter Status aus einem früheren Lauf wird beim ersten tick() korrigiert
    update_state(flask_app, mqtt_status='verbunden')
    mqtt_settings(enabled=False)
    MqttService(flask_app).tick()
    assert state(flask_app)[0] == 'aus'
    svc = MqttService(flask_app)
    mqtt_settings(serial='')
    svc.tick()
    assert state(flask_app)[0] == 'nicht konfiguriert'
    mqtt_settings(enabled=False)
    svc.tick()
    assert state(flask_app)[0] == 'aus'
    assert svc._thread is None
