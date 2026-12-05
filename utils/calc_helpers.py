import math
import re


def _float(val, default=0):
    try:
        f = float(val)
    except (TypeError, ValueError, OverflowError):
        return default
    # NaN/Unendlich würden Berechnung, Anzeige und PDF zerlegen
    return f if math.isfinite(f) else default


def _text(val, limit=200, default=''):
    """Freitext aus Formular/JSON: nur Zeichenketten oder Zahlen, gekürzt."""
    if val is None or isinstance(val, (bool, dict, list)):
        return default
    return str(val).strip()[:limit]


_B64_RE = re.compile(r'^[A-Za-z0-9+/=\s]*$')


def clean_images(images, limit=64):
    """Vorschaubilder (Base64) – alles andere fällt weg."""
    if not isinstance(images, list):
        return []
    return [i for i in images if isinstance(i, str) and i and _B64_RE.match(i)][:limit]


def clean_image(image):
    return image if isinstance(image, str) and image and _B64_RE.match(image) else None


def clean_other_costs(items):
    """Sonstige Kosten: [{name, cost}] mit Text und Zahl."""
    if not isinstance(items, list):
        return []
    return [{'name': _text(i.get('name'), 200), 'cost': _float(i.get('cost'), 0)}
            for i in items[:100] if isinstance(i, dict)]


_FIL_NUMBERS = ('spool_price', 'spool_weight', 'grams_used', 'cost')


def clean_filaments(items):
    """Filamentzeilen: Zahlenfelder als Zahl, übrige Felder nur einfache Werte (Text gekürzt)."""
    if not isinstance(items, list):
        return []
    out = []
    for item in items[:64]:
        if not isinstance(item, dict):
            continue
        fil = {}
        for key, value in list(item.items())[:40]:
            key = _text(key, 40)
            if not key:
                continue
            if key in _FIL_NUMBERS:
                fil[key] = _float(value, 0)
            elif isinstance(value, (bool, int)) or value is None:
                fil[key] = value
            elif isinstance(value, float):
                fil[key] = _float(value, 0)
            elif isinstance(value, str):
                fil[key] = value.strip()[:200]
        out.append(fil)
    return out


def _recalculate(calc):
    total_hours = calc.printing_time_hours + calc.printing_time_minutes / 60.0

    # Filament cost: from filaments array if present, else from single fields
    filaments = calc.filaments or []
    if filaments:
        fil_total = 0
        for fil in filaments:
            if not isinstance(fil, dict):
                continue
            sw = _float(fil.get('spool_weight'), 0)
            if sw > 0:
                cost = (_float(fil.get('grams_used'), 0) / sw) \
                    * _float(fil.get('spool_price'), 0) \
                    * (1 + calc.markup_percent / 100)
                fil['cost'] = round(cost, 4)
            else:
                fil['cost'] = 0
            fil_total += fil['cost']
        calc.filament_cost = round(fil_total, 4)
    else:
        if calc.spool_weight and calc.spool_weight > 0:
            calc.filament_cost = round(
                (calc.filament_weight_grams / calc.spool_weight)
                * calc.spool_price * (1 + calc.markup_percent / 100), 4)
        else:
            calc.filament_cost = 0

    if calc.electricity_enabled:
        calc.electricity_cost = round(
            (calc.power_consumption / 1000) * total_hours * calc.energy_cost_per_kwh, 4)
    else:
        calc.electricity_cost = 0

    if calc.labor_enabled:
        calc.labor_cost = round(
            (calc.prep_time_minutes / 60 * calc.prep_cost_per_hour)
            + (calc.postprocessing_time_minutes / 60 * calc.postprocessing_cost_per_hour), 4)
    else:
        calc.labor_cost = 0

    if (calc.machine_enabled and calc.machine_return_years
            and calc.machine_return_years > 0
            and calc.machine_daily_hours and calc.machine_daily_hours > 0):
        calc.machine_cost = round(
            (calc.machine_purchase_price * (1 + calc.machine_repair_percent / 100))
            / (calc.machine_return_years * 365 * calc.machine_daily_hours)
            * total_hours, 4)
    else:
        calc.machine_cost = 0

    other_total = sum(item.get('cost', 0) for item in (calc.other_costs or [])
                      if isinstance(item, dict))
    subtotal = (calc.filament_cost + calc.electricity_cost
                + calc.labor_cost + calc.machine_cost + other_total)
    calculated = round(subtotal * (1 + calc.vat_percent / 100), 2)
    if calc.final_price_override is not None and calc.final_price_override > 0:
        calc.total_price = calc.final_price_override
    else:
        calc.total_price = calculated
