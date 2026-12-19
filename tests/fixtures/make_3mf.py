"""Minimal nachgebaute Bambu-3MF-Dateien für Tests.

Es liegen keine echten Druckdateien im Repository. Diese Funktionen erzeugen ZIPs mit
Metadata/slice_info.config (Format wie Bambu Studio 1.9/2.x) und einfarbigen PNG-Vorschauen
pro Plate (Metadata/plate_<index>.png).
"""
import struct
import zipfile
import zlib
from io import BytesIO


def png(rgb=(200, 80, 40), size=16):
    """Einfarbiges PNG ohne externe Bibliotheken."""
    w = h = size
    raw = b''.join(b'\x00' + bytes(rgb) * w for _ in range(h))

    def chunk(tag, data):
        return (struct.pack('>I', len(data)) + tag + data
                + struct.pack('>I', zlib.crc32(tag + data) & 0xFFFFFFFF))

    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b''))


def slice_info(plates):
    """plates: [{'index': 1, 'prediction': 3600, 'weight': 12.3,
                 'filaments': [{'id': 1, 'type': 'PLA', 'color': '#FF0000', 'used_g': 12.3, 'used_m': 4.1,
                                'tray_info_idx': 'GFA00'}]}]

    Düse (optional, wie Bambu Studio 2.x auf einem P2S):
      'nozzle_diameters': '0.4', 'nozzle_volume_type': '1'   → <metadata key=…/>
      'nozzles': [('0.4', 'High Flow')]                       → <nozzle nozzle_diameter="0.4" volume_type="High Flow"/>
      Filament: 'nozzle_diameter': '0.40', 'volume_type': 'Standard' → Attribute am <filament>"""
    out = ['<?xml version="1.0" encoding="UTF-8"?>', '<config>', '  <header>',
           '    <header_item key="X-BBL-Client-Type" value="slicer"/>',
           '    <header_item key="X-BBL-Client-Version" value="02.01.01.52"/>', '  </header>']
    for p in plates:
        out.append('  <plate>')
        out.append(f'    <metadata key="index" value="{p["index"]}"/>')
        if 'nozzle_volume_type' in p:
            out.append(f'    <metadata key="nozzle_volume_type" value="{p["nozzle_volume_type"]}"/>')
        out.append('    <metadata key="printer_model_id" value="N7"/>')
        if 'nozzle_diameters' in p:
            out.append(f'    <metadata key="nozzle_diameters" value="{p["nozzle_diameters"]}"/>')
        out.append(f'    <metadata key="prediction" value="{p.get("prediction", 0)}"/>')
        out.append(f'    <metadata key="weight" value="{p.get("weight", 0)}"/>')
        out.append('    <metadata key="outside" value="false"/>')
        out.append('    <object identify_id="101" name="Teil" skipped="false" />')
        for f in p.get('filaments', []):
            tray = f' tray_info_idx="{f["tray_info_idx"]}"' if f.get('tray_info_idx') else ''
            nozzle = ''.join(f' {k}="{f[k]}"' for k in ('nozzle_diameter', 'volume_type') if k in f)
            out.append(f'    <filament id="{f["id"]}"{tray} type="{f["type"]}" color="{f["color"]}"{nozzle} '
                       f'used_m="{f.get("used_m", 1.0)}" used_g="{f.get("used_g", 1.0)}" />')
        for i, (diameter, volume_type) in enumerate(p.get('nozzles', [])):
            vt = f' volume_type="{volume_type}"' if volume_type is not None else ''
            out.append(f'    <nozzle id="{i}" extruder_id="{i + 1}" nozzle_diameter="{diameter}"{vt}/>')
        out.append('    <warning msg="bed_temperature_too_high_than_filament" level="1" error_code ="1000C001"  />')
        out.append('  </plate>')
    out.append('</config>')
    return '\n'.join(out)


def make_3mf(plates, png_for=None, extra_pngs=(), extra=None):
    """ZIP-Bytes einer .gcode.3mf. png_for: {plate_index: (r,g,b)} (Standard: alle Plates).
    extra: weitere Dateien {pfad: inhalt}."""
    buf = BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('[Content_Types].xml', '<?xml version="1.0"?><Types/>')
        zf.writestr('Metadata/slice_info.config', slice_info(plates))
        # project_settings enthält die Filamentliste des ganzen Projekts (nicht pro Plate)
        zf.writestr('Metadata/project_settings.config',
                    '{"filament_type": ["PLA", "PLA", "PETG", "PLA"], "filament_colour": ["#FF0000", "#00FF00", "#0000FF", "#FFFFFF"]}')
        for p in plates:
            idx = p['index']
            rgb = (png_for or {}).get(idx, (40 * idx % 255, 120, 200))
            if png_for is None or idx in png_for:
                zf.writestr(f'Metadata/plate_{idx}.png', png(rgb))
                zf.writestr(f'Metadata/plate_{idx}.gcode', f'; plate {idx}\n')
        for name in extra_pngs:
            zf.writestr(name, png((1, 2, 3)))
        for name, content in (extra or {}).items():
            zf.writestr(name, content)
    return buf.getvalue()


def single(color='#FF0000', material='PLA', grams=10.0, seconds=3600):
    return make_3mf([{'index': 1, 'prediction': seconds, 'weight': grams,
                      'filaments': [{'id': 1, 'type': material, 'color': color, 'used_g': grams, 'used_m': grams / 3}]}])
