"""Spoolman-Client (nur lesend, getestet mit Spoolman 0.22.1).

Es werden ausschließlich GET-Anfragen gestellt – PrintCostCalc schreibt nie in Spoolman.
"""
import json
import logging
import threading
import time
from datetime import datetime, timezone

import requests

from utils.colors import norm_hex

logger = logging.getLogger(__name__)

# Extra-Felder von SpoolDesk (https://github.com/tech-kev/spooldesk) – JSON-kodierte Strings
REFILL_KEY = 'refill'
LEERSPULE_KEY = 'leerspule'
SPULENTYP_KEY = 'spulentyp'
VERPACKT_KEY = 'verpackt'
REEL_STANDARD = 'standard'
REEL_ABS_ASA = 'abs_asa'
REEL_TYPE_LABELS = {REEL_STANDARD: 'Standard', REEL_ABS_ASA: 'ABS/ASA'}


def _decode_extra(raw):
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return raw


def reel_type_for_material(material):
    """ABS, ABS-GF, ASA … → 'abs_asa', alles andere 'standard' (wie SpoolDesk)."""
    return REEL_ABS_ASA if (material or '').strip().upper().startswith(('ABS', 'ASA')) else REEL_STANDARD


def parse_number(location):
    """Spulennummer, wenn location eine positive Ganzzahl ist (SpoolDesk-Konvention)."""
    text = str(location or '').strip()
    if not text.isdigit():
        return None
    n = int(text)
    return n if n > 0 else None

_CACHE = {}
_CACHE_LOCK = threading.Lock()
CACHE_SECONDS = 30


def _spool_to_dict(s):
    filament = s.get('filament') or {}
    vendor = filament.get('vendor') or {}
    name_parts = []
    if vendor.get('name'):
        name_parts.append(vendor['name'])
    if filament.get('name'):
        name_parts.append(filament['name'])

    # Price: check spool-level first, then filament-level
    price = s.get('price')
    if price is None or price == 0:
        price = filament.get('price')
    if price is None:
        price = 0

    location = s.get('location') or ''
    multi = [norm_hex(c) for c in (filament.get('multi_color_hexes') or '').split(',') if norm_hex(c)]
    color_hex = norm_hex(filament.get('color_hex'))
    colors = multi or ([color_hex] if color_hex else [])

    extra = {k: _decode_extra(v) for k, v in (s.get('extra') or {}).items()}
    refill = extra.get(REFILL_KEY)
    reel_type = extra.get(SPULENTYP_KEY)
    if reel_type not in REEL_TYPE_LABELS:
        reel_type = reel_type_for_material(filament.get('material'))

    return {
        'id': s.get('id'),
        'name': ' '.join(name_parts) or f"Spule #{s.get('id')}",
        'material': filament.get('material', ''),
        'color_hex': filament.get('color_hex', ''),
        'remaining_weight': s.get('remaining_weight', 0),
        'spool_weight': filament.get('weight', 1000),
        'price': float(price),
        'filament_type': filament.get('material', 'PLA'),
        'location': location,
        # Erweiterungen für die Druckplanung
        'filament_id': filament.get('id'),
        'filament_name': filament.get('name') or '',
        'vendor': vendor.get('name') or '',
        'multi_color_hexes': multi,
        'colors': colors,
        'used_weight': s.get('used_weight'),
        'initial_weight': s.get('initial_weight') if s.get('initial_weight') is not None else filament.get('weight'),
        'archived': bool(s.get('archived')),
        # SpoolDesk: True = Refill, False = mit Spule, None = unbekannt
        'refill': refill if isinstance(refill, bool) else None,
        'leerspule': extra.get(LEERSPULE_KEY) is True,
        'verpackt': extra.get(VERPACKT_KEY) is True,
        'reel_type': reel_type,
    }


def get_spools(spoolman_url, include_archived=False):
    from utils.security import UnsafeTarget, check_spoolman_url
    err = check_spoolman_url(spoolman_url)
    if err:
        raise UnsafeTarget(err)
    url = spoolman_url.rstrip('/')
    params = {'allow_archived': 'true'} if include_archived else None
    resp = requests.get(f'{url}/api/v1/spool', params=params, timeout=10)
    resp.raise_for_status()
    data = resp.json()
    if not isinstance(data, list) or not all(isinstance(s, dict) for s in data):
        raise ValueError('Antwort ist keine Spulenliste')
    return [_spool_to_dict(s) for s in data]


def get_spools_cached(spoolman_url, max_age=CACHE_SECONDS):
    """Spulen mit kurzem Cache (mehrere Anfragen pro Seitenaufruf vermeiden).

    Enthält auch archivierte Spulen (Feld 'archived'): Die Druckplanung braucht sie, um
    weggefallene Zuordnungen zu erkennen und freie Leerspulen zu zählen. Für Auswahl und
    Zuordnung immer nach 'archived' filtern.

    Rückgabe: (spools, fehlertext). Bei Fehlern wird – falls vorhanden – der letzte
    erfolgreiche Stand geliefert, zusammen mit dem Fehlertext.
    """
    if not spoolman_url:
        return [], 'Spoolman ist nicht konfiguriert'
    now = time.monotonic()
    with _CACHE_LOCK:
        entry = _CACHE.get(spoolman_url)
        if entry and now - entry['at'] < max_age:
            return entry['spools'], entry['error']
    try:
        spools = get_spools(spoolman_url, include_archived=True)
        err = None
    except Exception as e:
        from utils.security import describe_request_error
        logger.warning("Spoolman-Abruf fehlgeschlagen: %s", e)
        spools = entry['spools'] if entry else []
        err = f'Spoolman nicht erreichbar: {describe_request_error(e)}'
    with _CACHE_LOCK:
        _CACHE[spoolman_url] = {'at': now, 'spools': spools, 'error': err}
    return spools, err


def clear_cache():
    with _CACHE_LOCK:
        _CACHE.clear()


def spool_snapshot(spool):
    """Momentaufnahme einer Spule für snapshot_assign / snapshot_start."""
    if not spool:
        return None
    return {
        'spool_id': spool.get('id'),
        'location': spool.get('location') or '',
        'filament_name': spool.get('filament_name') or spool.get('name') or '',
        'vendor': spool.get('vendor') or '',
        'material': spool.get('material') or '',
        'color_hex': norm_hex(spool.get('color_hex')),
        'multi_color_hexes': spool.get('multi_color_hexes') or [],
        'remaining_weight': spool.get('remaining_weight'),
        'used_weight': spool.get('used_weight'),
        'initial_weight': spool.get('initial_weight'),
        'at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
    }


# ── Leerspulen (Logik wie SpoolDesk) ─────────────────────────────────────

def free_empty_reels(spools):
    """Freie Leerspulen je Nummer: archiviert, leerspule=true, gültige Nummer und keine aktive
    Spule mit dieser Nummer. Bei mehreren archivierten Spulen derselben Nummer zählt die höchste ID."""
    used = {parse_number(s.get('location')) for s in spools or [] if not s.get('archived')}
    reels = {}
    for s in spools or []:
        if not s.get('archived') or not s.get('leerspule'):
            continue
        n = parse_number(s.get('location'))
        if n is None or n in used:
            continue
        if n not in reels or (s.get('id') or 0) > (reels[n].get('id') or 0):
            reels[n] = s
    return reels


def needs_empty_reel(spool):
    """Refill ohne Spulennummer: braucht beim Auspacken eine freie Leerspule."""
    return bool(spool) and spool.get('refill') is True and parse_number(spool.get('location')) is None


def reel_summary(spools, needed_spool_ids=()):
    """Freie Leerspulen je Typ gegen den Bedarf der genannten Spulen (Refills ohne Nummer)."""
    by_id = {s['id']: s for s in spools or []}
    free = {t: [] for t in REEL_TYPE_LABELS}
    for n, reel in sorted(free_empty_reels(spools).items()):
        free[reel.get('reel_type') or REEL_STANDARD].append(n)
    need = {t: [] for t in REEL_TYPE_LABELS}
    for sid in dict.fromkeys(needed_spool_ids):
        sp = by_id.get(sid)
        if sp and not sp.get('archived') and needs_empty_reel(sp):
            need[sp.get('reel_type') or REEL_STANDARD].append(sid)
    return {t: {'label': REEL_TYPE_LABELS[t], 'free': free[t], 'needed': need[t],
                'ok': len(need[t]) <= len(free[t])} for t in REEL_TYPE_LABELS}
