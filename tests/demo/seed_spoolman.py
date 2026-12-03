"""Legt Testdaten in einer LOKALEN Spoolman-Testinstanz an (nicht in einer echten!).

    docker run -d --name pcc-spoolman -p 127.0.0.1:7912:8000 ghcr.io/donkie/spoolman:0.22.1
    python tests/demo/seed_spoolman.py http://127.0.0.1:7912

PrintCostCalc selbst liest Spoolman nur. Dieses Skript dient ausschließlich dazu, eine
Wegwerf-Instanz für Tests und Screenshots zu füllen.
"""
import json
import sys

import requests

URL = (sys.argv[1] if len(sys.argv) > 1 else 'http://127.0.0.1:7912').rstrip('/') + '/api/v1'

FILAMENTS = [
    # name, material, color_hex, multi
    ('PLA Basic Rot', 'PLA', 'C12E1F', None),
    ('PLA Basic Gelb', 'PLA', 'F4D03F', None),
    ('PLA Basic Grün', 'PLA', '2E8B57', None),
    ('PLA Basic Orange', 'PLA', 'F28C28', None),
    ('PLA Basic Schwarz', 'PLA', '1A1A1A', None),
    ('PLA Basic Lila', 'PLA', '7B3FA0', None),
    ('PLA Basic Weiß', 'PLA', 'F5F5F5', None),
    ('PETG HF Blau', 'PETG', '1F5FBF', None),
    ('PLA Silk Dual Silber/Gold', 'PLA', None, 'C0C0C0,D4AF37'),
]
SPOOLS = [
    # filament index, location, remaining
    (0, '1', 820), (1, '2', 40), (2, '3', 640), (3, '4', 300), (4, '5', 900), (5, '6', 510),
    (6, '11', 950), (7, '12', 700), (1, '27', 1000), (4, '49', 120), (8, '30', 760),
]


def post(path, data):
    r = requests.post(URL + path, json=data, timeout=10)
    r.raise_for_status()
    return r.json()


def main():
    vendor = post('/vendor', {'name': 'Bambu Lab'})
    fil_ids = []
    for name, material, color, multi in FILAMENTS:
        data = {'name': name, 'vendor_id': vendor['id'], 'material': material, 'density': 1.24,
                'diameter': 1.75, 'weight': 1000, 'spool_weight': 250, 'price': 19.99}
        if color:
            data['color_hex'] = color
        if multi:
            data['multi_color_hexes'] = multi
            data['multi_color_direction'] = 'coaxial'
        fil_ids.append(post('/filament', data)['id'])
    for fi, loc, rem in SPOOLS:
        post('/spool', {'filament_id': fil_ids[fi], 'location': loc, 'remaining_weight': rem})
    # SpoolDesk-Felder: Refill ohne Nummer (neu) + freie Leerspule Nr. 70 (archiviert)
    for key, name in (('refill', 'Refill'), ('leerspule', 'Leerspule'), ('verpackt', 'Verpackt')):
        requests.post(f'{URL}/field/spool/{key}', json={'name': name, 'field_type': 'boolean'}, timeout=10)
    post('/spool', {'filament_id': fil_ids[4], 'remaining_weight': 1000, 'extra': {'refill': 'true', 'verpackt': 'true'}})
    post('/spool', {'filament_id': fil_ids[0], 'remaining_weight': 1000, 'extra': {'refill': 'false', 'verpackt': 'true'}})
    reel = post('/spool', {'filament_id': fil_ids[6], 'location': '70', 'remaining_weight': 0,
                           'extra': {'leerspule': 'true', 'refill': 'false'}})
    requests.patch(f'{URL}/spool/{reel["id"]}', json={'archived': True}, timeout=10).raise_for_status()
    spools = requests.get(URL + '/spool', timeout=10).json()
    print(json.dumps(spools[0], indent=2, ensure_ascii=False))
    print(f'{len(spools)} Spulen angelegt')


if __name__ == '__main__':
    main()
