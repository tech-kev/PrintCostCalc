"""Spoolman-Client (nur lesend, getestet mit Spoolman 0.22.1).

Es werden ausschließlich GET-Anfragen gestellt – PrintCostCalc schreibt nie in Spoolman.
"""
import threading
import time
from datetime import datetime, timezone

import requests

from utils.colors import norm_hex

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
    }


def get_spools(spoolman_url):
    url = spoolman_url.rstrip('/')
    resp = requests.get(f'{url}/api/v1/spool', timeout=10)
    resp.raise_for_status()
    return [_spool_to_dict(s) for s in resp.json()]


def get_spools_cached(spoolman_url, max_age=CACHE_SECONDS):
    """Spulen mit kurzem Cache (mehrere Anfragen pro Seitenaufruf vermeiden).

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
        spools = get_spools(spoolman_url)
        err = None
    except Exception as e:
        spools = entry['spools'] if entry else []
        err = f'Spoolman nicht erreichbar: {e}'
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
