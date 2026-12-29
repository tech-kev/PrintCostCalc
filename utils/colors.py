"""Farbumrechnung und Farbabstand (CIEDE2000)."""
import math
import re

_HEX = re.compile(r'^[0-9A-Fa-f]{6}$')


def norm_hex(value):
    """'#ffaa00', 'FFAA00FF' → 'FFAA00'; ungültig → ''."""
    if not value:
        return ''
    v = str(value).strip().lstrip('#')
    if len(v) == 8:
        v = v[:6]
    return v.upper() if _HEX.match(v) else ''


def hex_to_rgb(h):
    h = norm_hex(h)
    if not h:
        return None
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _srgb_to_linear(c):
    c = c / 255.0
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def rgb_to_lab(rgb):
    r, g, b = (_srgb_to_linear(c) for c in rgb)
    # sRGB → XYZ (D65)
    x = r * 0.4124564 + g * 0.3575761 + b * 0.1804375
    y = r * 0.2126729 + g * 0.7151522 + b * 0.0721750
    z = r * 0.0193339 + g * 0.1191920 + b * 0.9503041
    xn, yn, zn = 0.95047, 1.0, 1.08883

    def f(t):
        return t ** (1 / 3) if t > 216 / 24389 else (24389 / 27 * t + 16) / 116

    fx, fy, fz = f(x / xn), f(y / yn), f(z / zn)
    return (116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz))


def ciede2000(lab1, lab2):
    """CIEDE2000-Farbabstand (Sharma, Wu, Dalal 2005), kL=kC=kH=1."""
    L1, a1, b1 = lab1
    L2, a2, b2 = lab2
    C1 = math.hypot(a1, b1)
    C2 = math.hypot(a2, b2)
    Cbar = (C1 + C2) / 2
    G = 0.5 * (1 - math.sqrt(Cbar ** 7 / (Cbar ** 7 + 25 ** 7)))
    a1p, a2p = (1 + G) * a1, (1 + G) * a2
    C1p, C2p = math.hypot(a1p, b1), math.hypot(a2p, b2)
    h1p = math.degrees(math.atan2(b1, a1p)) % 360 if C1p else 0.0
    h2p = math.degrees(math.atan2(b2, a2p)) % 360 if C2p else 0.0

    dLp = L2 - L1
    dCp = C2p - C1p
    if C1p * C2p == 0:
        dhp = 0.0
    else:
        dhp = h2p - h1p
        if dhp > 180:
            dhp -= 360
        elif dhp < -180:
            dhp += 360
    dHp = 2 * math.sqrt(C1p * C2p) * math.sin(math.radians(dhp) / 2)

    Lbp = (L1 + L2) / 2
    Cbp = (C1p + C2p) / 2
    if C1p * C2p == 0:
        hbp = h1p + h2p
    elif abs(h1p - h2p) <= 180:
        hbp = (h1p + h2p) / 2
    elif h1p + h2p < 360:
        hbp = (h1p + h2p + 360) / 2
    else:
        hbp = (h1p + h2p - 360) / 2

    T = (1 - 0.17 * math.cos(math.radians(hbp - 30)) + 0.24 * math.cos(math.radians(2 * hbp))
         + 0.32 * math.cos(math.radians(3 * hbp + 6)) - 0.20 * math.cos(math.radians(4 * hbp - 63)))
    d_theta = 30 * math.exp(-(((hbp - 275) / 25) ** 2))
    Rc = 2 * math.sqrt(Cbp ** 7 / (Cbp ** 7 + 25 ** 7))
    Sl = 1 + (0.015 * (Lbp - 50) ** 2) / math.sqrt(20 + (Lbp - 50) ** 2)
    Sc = 1 + 0.045 * Cbp
    Sh = 1 + 0.015 * Cbp * T
    Rt = -math.sin(math.radians(2 * d_theta)) * Rc
    return math.sqrt((dLp / Sl) ** 2 + (dCp / Sc) ** 2 + (dHp / Sh) ** 2
                     + Rt * (dCp / Sc) * (dHp / Sh))


def delta_e(hex1, hex2):
    """ΔE2000 zwischen zwei Hex-Farben; None, wenn eine Farbe fehlt."""
    r1, r2 = hex_to_rgb(hex1), hex_to_rgb(hex2)
    if r1 is None or r2 is None:
        return None
    return ciede2000(rgb_to_lab(r1), rgb_to_lab(r2))


def min_delta_e(hex1, candidates):
    """Kleinster ΔE von hex1 zu einer Liste von Farben (Mehrfarb-Spulen)."""
    best = None
    for c in candidates or []:
        d = delta_e(hex1, c)
        if d is not None and (best is None or d < best):
            best = d
    return best


# Grobe deutsche Farbnamen für Klartext-Begründungen ("Gelb raus …")
_NAMED = [
    ('Schwarz', '000000'), ('Weiß', 'FFFFFF'), ('Grau', '808080'), ('Silber', 'C0C0C0'),
    ('Rot', 'D0021B'), ('Dunkelrot', '8B0000'), ('Orange', 'FF8000'), ('Gelb', 'FFE000'),
    ('Gold', 'D4AF37'), ('Grün', '00A000'), ('Hellgrün', '90EE90'), ('Dunkelgrün', '006400'),
    ('Türkis', '40E0D0'), ('Hellblau', '87CEEB'), ('Blau', '0050C8'), ('Dunkelblau', '00008B'),
    ('Lila', '8000A0'), ('Violett', 'A050E0'), ('Pink', 'FF69B4'), ('Magenta', 'E0008C'),
    ('Braun', '8B4513'), ('Beige', 'F5F5DC'), ('Hautfarbe', 'F0C8A0'),
    # Holz- und Erdtöne (z. B. PLA Wood), sonst landen sie bei Grau
    ('Dunkelbraun', '5C4033'), ('Hellbraun', 'A67B5B'), ('Graubraun', '8E8468'), ('Sand', 'C2B280'),
    ('Oliv', '808000'),
    # Dunkles Blaugrün, landete sonst bei Grau
    ('Petrol', '007080'),
]


def color_name(hex_value):
    rgb = hex_to_rgb(hex_value)
    if rgb is None:
        return 'unbekannt'
    lab = rgb_to_lab(rgb)
    return min(_NAMED, key=lambda n: ciede2000(lab, rgb_to_lab(hex_to_rgb(n[1]))))[0]
