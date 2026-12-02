"""Lokaler Bambu-Drucker-Simulator für Handtests der Druckerüberwachung.

Startet Mosquitto mit TLS (Port 8883, Benutzer bblp) und beantwortet "pushall" mit einem
Bericht (laufender Druck + AMS-Belegung). Benötigt mosquitto, mosquitto_passwd und openssl
(enthalten im Test-Image tests/Dockerfile.test).

    python tests/demo/printer_sim.py --serial DEMO0001 --code demo1234 --job 1_rot-stern --plate 1

In PrintCostCalc dann: Drucker-IP 127.0.0.1, Zugriffscode demo1234, Seriennummer DEMO0001,
"Druckerüberwachung aktiv". Mit --finish-after N wird der Druck nach N Sekunden beendet.
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import paho.mqtt.client as mqtt  # noqa: E402

from utils.bambu_mqtt import tls_context  # noqa: E402

AMS = [('PLA', 'C12E1FFF'), ('PLA', 'F4D03FFF'), ('PLA', '2E8B57FF'), ('PLA', 'F28C28FF')]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--serial', default='DEMO0001')
    ap.add_argument('--code', default='demo1234')
    ap.add_argument('--port', type=int, default=8883)
    ap.add_argument('--job', default='1_rot-stern')
    ap.add_argument('--plate', type=int, default=1)
    ap.add_argument('--finish-after', type=float, default=0)
    args = ap.parse_args()

    d = tempfile.mkdtemp(prefix='bambu-sim-')
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1', '-keyout',
                    f'{d}/key.pem', '-out', f'{d}/cert.pem', '-subj', '/CN=sim'], check=True, capture_output=True)
    subprocess.run(['mosquitto_passwd', '-c', '-b', f'{d}/passwd', 'bblp', args.code], check=True, capture_output=True)
    os.chmod(f'{d}/passwd', 0o600)
    with open(f'{d}/m.conf', 'w') as f:
        f.write(f'per_listener_settings false\nallow_anonymous false\npassword_file {d}/passwd\n'
                f'listener {args.port}\ncertfile {d}/cert.pem\nkeyfile {d}/key.pem\ntls_version tlsv1.2\n')
    broker = subprocess.Popen(['mosquitto', '-c', f'{d}/m.conf'])
    time.sleep(1)

    report = {'print': {
        'command': 'push_status', 'gcode_state': 'RUNNING', 'subtask_name': args.job,
        'gcode_file': f'/data/Metadata/plate_{args.plate}.gcode', 'mc_percent': 37, 'mc_remaining_time': 75,
        'ams': {'tray_exist_bits': 'f', 'ams': [{'id': '0', 'tray': [
            {'id': str(i), 'tray_type': m, 'tray_color': c, 'tray_info_idx': 'GFA00', 'cols': [c]}
            for i, (m, c) in enumerate(AMS)]}]}}}

    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id='bambu-sim')
    c.username_pw_set('bblp', args.code)
    c.tls_set_context(tls_context())

    def on_connect(cl, u, f, rc, p=None):
        cl.subscribe(f'device/{args.serial}/request')

    def on_message(cl, u, msg):
        data = json.loads(msg.payload)
        print('Anfrage:', data, flush=True)
        if data.get('pushing', {}).get('command') == 'pushall':
            cl.publish(f'device/{args.serial}/report', json.dumps(report))

    c.on_connect, c.on_message = on_connect, on_message
    c.connect('127.0.0.1', args.port)
    c.loop_start()
    print(f'Simulator läuft auf Port {args.port} (Seriennummer {args.serial})', flush=True)
    try:
        if args.finish_after:
            time.sleep(args.finish_after)
            c.publish(f'device/{args.serial}/report', json.dumps({'print': {'gcode_state': 'FINISH', 'mc_percent': 100}}))
            print('FINISH gesendet', flush=True)
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        c.loop_stop()
        broker.terminate()


if __name__ == '__main__':
    main()
