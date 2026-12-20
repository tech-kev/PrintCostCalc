"""Düse als vergleichbarer Schlüssel: (Durchmesser, Flussart).

Durchmesser als Text ohne Nullen am Ende ('0.4'), Flussart 'standard' | 'high_flow' | None (unbekannt).
Die 3MF liefert den Durchmesser als Text ('0.40'), der Drucker per MQTT als Zahl (0.4) – hier wird beides
gleich normalisiert, damit Plate und eingebaute Düse vergleichbar sind.

Fehlt die Flussart auf einer Seite, passt die Düse zu Standard und High Flow.
"""

FLOWS = ('standard', 'high_flow')
_FLOW_SHORT = {'standard': '', 'high_flow': 'HF'}
_FLOW_LONG = {'standard': 'Standard', 'high_flow': 'HF'}


def norm_diameter(value):
    """'0.40' / 0.4 → '0.4'; unbrauchbare Werte → None."""
    try:
        d = round(float(str(value).strip()), 2)
    except (TypeError, ValueError):
        return None
    if not 0 < d < 5:
        return None
    return f'{d:g}'


def nozzle_key(diameter, flow=None):
    """(Durchmesser, Flussart) oder None, wenn der Durchmesser fehlt."""
    d = norm_diameter(diameter)
    if d is None:
        return None
    return (d, flow if flow in FLOWS else None)


def as_key(value):
    """Schlüssel aus Tupel, Liste (JSON) oder {'diameter', 'flow'}; sonst None."""
    if isinstance(value, dict):
        return nozzle_key(value.get('diameter'), value.get('flow'))
    if isinstance(value, (list, tuple)) and len(value) == 2:
        return nozzle_key(value[0], value[1])
    return None


def plate_nozzle_key(nozzles):
    """Düse einer Plate aus plan_plate.nozzles ([{'diameter', 'flow'}]).

    Ohne Angabe None (passt zu jeder Düse). Mehrere verschiedene Düsen (z. B. H2D) gelten ebenfalls als
    „ohne Angabe“ – der Planer kennt nur eine eingebaute Düse."""
    keys = []
    for n in nozzles or []:
        k = as_key(n)
        if k is not None and k not in keys:
            keys.append(k)
    return keys[0] if len(keys) == 1 else None


# Zweites Zeichen des Typcodes → Flussart (wie Bambu Studio, DevNozzleSystem.cpp: _str2_nozzle_flow_type).
# A/X melden A2L bzw. X1C – dort gibt es nur Standard. U = TPU High Flow zählt als High Flow; T/B (andere
# Bauformen) bleiben offen.
_FLOW_CODES = {'S': 'standard', 'A': 'standard', 'X': 'standard', 'H': 'high_flow', 'E': 'high_flow',
               'U': 'high_flow'}


def flow_from_type_code(code):
    """Flussart aus dem Typcode des Druckers: 'HS01' → 'standard', 'HH01' → 'high_flow'.

    Aufbau wie in Bambu Studio: erstes Zeichen H = Düse (andere Buchstaben sind Werkzeuge wie der Cutter),
    zweites die Flussart, dann zwei Ziffern für das Material; der H2C hängt den Durchmesser an ('HS01-0.4').
    Ältere Modelle melden nur das Material ('hardened_steel', 'stainless_steel') → None."""
    code = (code or '').strip().split('-', 1)[0].upper()
    if len(code) != 4 or code[0] != 'H' or not code[2:].isdigit():
        return None
    return _FLOW_CODES.get(code[1])


def flow_from_flag3(flag3):
    """Flussart aus print.flag3 (P1/A1 ohne Typcode): Bits 10–12 = 0 Bambu-Hotend (Standard), 1 = E3D High Flow
    – so wertet es Bambu Studio aus (DeviceManager.cpp, flag_e3d). Sonst None."""
    if isinstance(flag3, bool) or not isinstance(flag3, int):
        return None
    return {0: 'standard', 1: 'high_flow'}.get((flag3 >> 10) & 0b111)


def compatible(a, b):
    """Passt Düse a zu Düse b? None passt zu allem; fehlt die Flussart, zählt nur der Durchmesser."""
    if a is None or b is None:
        return True
    return a[0] == b[0] and (a[1] is None or b[1] is None or a[1] == b[1])


def nozzle_label(key, long=False):
    """'0.4 HF' / '0.4' (Badge) bzw. mit long=True '0.4 HF' / '0.4 Standard'; ohne Flussart '0.4'."""
    key = as_key(key)
    if key is None:
        return 'unbekannt'
    flow = (_FLOW_LONG if long else _FLOW_SHORT).get(key[1], '')
    return f'{key[0]} {flow}'.strip()
