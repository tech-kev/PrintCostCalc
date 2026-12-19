import base64
import logging
import re
import zipfile
import xml.etree.ElementTree as ET
from io import BytesIO

logger = logging.getLogger(__name__)


def parse_file(file_storage):
    filename = file_storage.filename.lower()
    data = file_storage.read()
    logger.debug("Parsing file '%s' (%d bytes)", filename, len(data))
    if filename.endswith('.3mf'):
        return _parse_3mf(data)
    elif filename.endswith('.gcode') or filename.endswith('.gco'):
        return _parse_gcode(data.decode('utf-8', errors='replace'))
    logger.warning("Unsupported file format: '%s'", filename)
    return {'error': 'Unbekanntes Dateiformat'}


# Grenzen gegen Speicherspitzen: große Projekte enthalten G-Code mit Hunderten MB.
GCODE_HEAD_BYTES = 512 * 1024      # Kopf mit "; total estimated time" usw.
MAX_CONFIG_BYTES = 8 * 1024 * 1024
# Schutz vor ZIP-Bomben: Die Größe im ZIP-Verzeichnis begrenzt, wie viel zipfile tatsächlich entpackt.
MAX_PREVIEW_BYTES = 2 * 1024 * 1024     # ein Plate-Vorschaubild (üblich: 20–300 KB)
MAX_PREVIEW_TOTAL = 64 * 1024 * 1024    # alle Vorschaubilder einer Datei zusammen
MAX_PREVIEWS = 64


class _PreviewBudget:
    """Liest Vorschaubilder nur, solange Einzel- und Gesamtgröße im Rahmen bleiben."""

    def __init__(self, zf):
        self.zf = zf
        self.used = 0
        self.count = 0

    def read(self, name):
        try:
            size = self.zf.getinfo(name).file_size
        except KeyError:
            return None
        if (size > MAX_PREVIEW_BYTES or self.used + size > MAX_PREVIEW_TOTAL
                or self.count >= MAX_PREVIEWS):
            logger.warning("Vorschaubild %s übersprungen (%d Bytes, Grenze erreicht)", name, size)
            return None
        self.used += size
        self.count += 1
        return self.zf.read(name)


def _read_config(zf, name):
    """Konfigurationsdatei komplett lesen – nur bis MAX_CONFIG_BYTES."""
    if zf.getinfo(name).file_size > MAX_CONFIG_BYTES:
        raise ValueError(f'{name} ist zu groß')
    return zf.read(name)


def _read_head(zf, name, limit):
    with zf.open(name) as f:
        return f.read(limit).decode('utf-8', errors='replace')


def _parse_3mf(data):
    """3MF auswerten. `data` sind Bytes oder ein Dateiobjekt (z. B. temporäre Datei)."""
    result = {
        'printing_time_hours': None,
        'printing_time_minutes': None,
        'filament_weight_grams': None,
        'preview_image_base64': None,
        'preview_images': [],
        'filament_type': None,
        'plates': [],
        'names': [],
    }
    try:
        zf = zipfile.ZipFile(BytesIO(data) if isinstance(data, (bytes, bytearray)) else data)
    except Exception as e:
        logger.error("Failed to open 3MF archive: %s", e)
        return result

    # Parse slice_info.config first to know which plates were sliced
    if 'Metadata/slice_info.config' in zf.namelist():
        try:
            content = _read_config(zf, 'Metadata/slice_info.config').decode('utf-8', errors='replace')
            _extract_bambu_xml(content, result)
        except Exception:
            pass
        try:
            result['plates'] = extract_plates(zf)
        except Exception as e:
            logger.warning("Plate-Auswertung fehlgeschlagen: %s", e)

    try:
        result['names'] = extract_names(zf)
    except Exception as e:
        logger.debug("Projektnamen nicht lesbar: %s", e)

    # Find thumbnails only for sliced plates
    try:
        sliced = result.get('_sliced_plates', [])
        if sliced:
            plate_pngs = []
            for idx in sorted(sliced):
                name = f'Metadata/plate_{idx}.png'
                if name in zf.namelist():
                    plate_pngs.append(name)
        else:
            plate_pngs = sorted([
                name for name in zf.namelist()
                if re.match(r'Metadata/plate_\d+\.png$', name)
            ])
        if not plate_pngs:
            for name in sorted(zf.namelist()):
                if name.startswith('Metadata/') and name.lower().endswith('.png'):
                    plate_pngs = [name]
                    break
        budget = _PreviewBudget(zf)
        for png in plate_pngs:
            img_data = budget.read(png)
            if img_data is None:
                continue
            b64 = base64.b64encode(img_data).decode('ascii')
            result['preview_images'].append(b64)
        if result['preview_images']:
            result['preview_image_base64'] = result['preview_images'][0]
    except Exception as e:
        logger.debug("Thumbnail extraction failed: %s", e)

    # Übrige Metadaten nur, solange noch Werte fehlen. G-Code wird nie komplett gelesen,
    # sondern nur sein Kopf; sehr große Config-Dateien werden übersprungen.
    for info in zf.infolist():
        name = info.filename
        if not name.endswith(('.config', '.xml', '.gcode')) or name == 'Metadata/slice_info.config':
            continue
        if (result['printing_time_hours'] is not None and result['filament_weight_grams'] is not None
                and result['filament_type'] is not None):
            break
        try:
            if name.endswith('.gcode'):
                content = _read_head(zf, name, GCODE_HEAD_BYTES)
            elif info.file_size <= MAX_CONFIG_BYTES:
                content = zf.read(name).decode('utf-8', errors='replace')
            else:
                continue
            _extract_metadata(content, result)
        except Exception:
            continue

    result.pop('_sliced_plates', None)
    logger.debug("3MF parse result: time=%sh%sm, weight=%sg, type=%s, previews=%d",
                 result['printing_time_hours'], result['printing_time_minutes'],
                 result['filament_weight_grams'], result['filament_type'],
                 len(result['preview_images']))
    return result


MODEL_HEAD_BYTES = 256 * 1024
_MODEL_EXT_RE = re.compile(r'\.(stl|obj|step|stp|3mf|amf)$', re.IGNORECASE)


def extract_names(zf):
    """Interne Namen der 3MF, unter denen der Drucker einen Druck melden kann (subtask_name):
    Projekttitel (3D/3dmodel.model, Metadatum "Title"), Plate-Namen und Objektnamen
    (Metadata/model_settings.config). Der Dateiname auf dem Drucker kann davon abweichen."""
    import html
    names = []
    found = set(zf.namelist())
    if '3D/3dmodel.model' in found:
        head = _read_head(zf, '3D/3dmodel.model', MODEL_HEAD_BYTES)
        names += re.findall(r'<metadata\s+name="Title"\s*>([^<]*)</metadata>', head)
    if 'Metadata/model_settings.config' in found and \
            zf.getinfo('Metadata/model_settings.config').file_size <= MAX_CONFIG_BYTES:
        content = zf.read('Metadata/model_settings.config').decode('utf-8', errors='replace')
        names += re.findall(r'<metadata\s+key="plater_name"\s+value="([^"]*)"', content)
        for obj in re.findall(r'<object\s+id="[^"]*"\s*>(.*?)</object>', content, re.DOTALL):
            m = re.search(r'<metadata\s+key="name"\s+value="([^"]*)"', obj)
            if m:
                names.append(m.group(1))
    out = []
    for n in names:
        n = _MODEL_EXT_RE.sub('', html.unescape(n).strip()).strip()
        if n and n not in out:
            out.append(n[:200])
    return out[:20]


def _attr_float(el, name):
    try:
        return float(el.get(name))
    except (TypeError, ValueError):
        return 0.0


def _norm_color(value):
    """'#FFAA00' / 'FFAA00FF' → 'FFAA00' (Großbuchstaben, ohne Alpha)."""
    if not value:
        return ''
    v = value.strip().lstrip('#').upper()
    if len(v) == 8:
        v = v[:6]
    return v if re.fullmatch(r'[0-9A-F]{6}', v) else ''


_NOZZLE_FLOW_TEXT = {'standard': 'standard', 'high flow': 'high_flow', 'highflow': 'high_flow',
                     'high_flow': 'high_flow'}
_NOZZLE_FLOW_CODE = {'0': 'standard', '1': 'high_flow'}   # Metadatum nozzle_volume_type


def _nozzle_diameter(value):
    """'0.40' → '0.4'; unbrauchbare Werte → None."""
    try:
        d = round(float(str(value).strip()), 2)
    except (TypeError, ValueError):
        return None
    if not 0 < d < 5:
        return None
    return f'{d:g}'


def _nozzle_flow_text(value):
    """volume_type="Standard"/"High Flow" → 'standard'/'high_flow'; Unbekanntes → None."""
    return _NOZZLE_FLOW_TEXT.get(' '.join((value or '').lower().replace('-', ' ').split()))


def _split_list(value):
    return [v for v in re.split(r'[,;\s]+', value or '') if v]


def _plate_nozzles(plate, meta):
    """Düse(n), für die eine Plate geslicet wurde: [{'diameter': '0.4', 'flow': 'standard'|'high_flow'|None}].

    Reihenfolge der Quellen (Bambu Studio 2.x schreibt alle, ältere Slicer nur einen Teil):
      1. <nozzle nozzle_diameter="0.4" volume_type="High Flow"/> je Düse der Plate
      2. Metadaten nozzle_diameters="0.4[,0.4]" und nozzle_volume_type="0|1[,…]"
      3. Attribute nozzle_diameter/volume_type an den <filament>-Einträgen
    Fehlt die Flussart, bleibt sie None (nicht raten); ohne Durchmesser gibt es keinen Eintrag.
    """
    codes = [_NOZZLE_FLOW_CODE.get(c) for c in _split_list(meta.get('nozzle_volume_type'))]

    def meta_flow(pos):
        if len(codes) == 1:
            return codes[0]
        return codes[pos] if pos < len(codes) else None

    out = []
    for pos, el in enumerate(plate.findall('nozzle')):
        d = _nozzle_diameter(el.get('nozzle_diameter'))
        if d is None:
            continue
        flow = _nozzle_flow_text(el.get('volume_type')) if el.get('volume_type') else meta_flow(pos)
        out.append({'diameter': d, 'flow': flow})
    if out:
        return out
    for pos, value in enumerate(_split_list(meta.get('nozzle_diameters'))):
        d = _nozzle_diameter(value)
        if d is not None:
            out.append({'diameter': d, 'flow': meta_flow(pos)})
    if out:
        return out
    for fil in plate.findall('filament'):
        d = _nozzle_diameter(fil.get('nozzle_diameter'))
        if d is None:
            continue
        entry = {'diameter': d, 'flow': _nozzle_flow_text(fil.get('volume_type'))}
        if entry not in out:
            out.append(entry)
    return out


def extract_plates(zf):
    """Plates aus Metadata/slice_info.config (Bambu Studio / OrcaSlicer).

    Pro tatsächlich geslicter Plate (prediction > 0):
      index, print_seconds, weight_g, preview_image (Metadata/plate_<index>.png, base64),
      filaments: [{slicer_id, material, color, used_g, used_m, tray_info_idx}],
      nozzles: [{diameter, flow}] (siehe _plate_nozzles)

    Der Verbrauch kommt ausschließlich aus slice_info.config – die Filamentliste aus
    project_settings gilt fürs ganze Projekt, nicht pro Plate.
    Format: <plate><metadata key="index" value="1"/>…<filament id="1" tray_info_idx="GFA00"
            type="PLA" color="#FFFFFF" used_m="7.38" used_g="22.41"/></plate>
    """
    names = set(zf.namelist())
    if 'Metadata/slice_info.config' not in names:
        return []
    raw = _read_config(zf, 'Metadata/slice_info.config')
    root = ET.fromstring(raw)
    budget = _PreviewBudget(zf)
    plates = []
    for pos, plate in enumerate(root.findall('plate'), start=1):
        meta = {m.get('key'): m.get('value') for m in plate.findall('metadata')}
        try:
            prediction = int(float(meta.get('prediction') or 0))
        except ValueError:
            prediction = 0
        if prediction <= 0:
            continue
        try:
            index = int(meta.get('index'))
        except (TypeError, ValueError):
            index = pos
        try:
            weight = float(meta.get('weight') or 0)
        except ValueError:
            weight = 0.0
        filaments = []
        for fil in plate.findall('filament'):
            try:
                slicer_id = int(fil.get('id'))
            except (TypeError, ValueError):
                slicer_id = len(filaments) + 1
            filaments.append({
                'slicer_id': slicer_id,
                'material': (fil.get('type') or '').strip().upper(),
                'color': _norm_color(fil.get('color')),
                'used_g': round(_attr_float(fil, 'used_g'), 2),
                'used_m': round(_attr_float(fil, 'used_m'), 2),
                'tray_info_idx': fil.get('tray_info_idx') or '',
            })
        preview = None
        png = f'Metadata/plate_{index}.png'
        data = budget.read(png) if png in names else None
        if data is not None:
            preview = base64.b64encode(data).decode('ascii')
        if not weight:
            weight = round(sum(f['used_g'] for f in filaments), 2)
        plates.append({
            'index': index,
            'print_seconds': prediction,
            'weight_g': round(weight, 2),
            'filaments': filaments,
            'nozzles': _plate_nozzles(plate, meta),
            'preview_image': preview,
        })
    plates.sort(key=lambda p: p['index'])
    return plates


def _extract_bambu_xml(content, result):
    """Parse Bambu Studio slice_info.config XML format. Sums only sliced plates."""
    # Find individual plate blocks
    plates = re.findall(r'<plate>(.*?)</plate>', content, re.DOTALL)
    sliced_plate_indices = []
    total_sec = 0
    total_weight = 0.0

    for plate_xml in plates:
        idx_m = re.search(r'<metadata\s+key="index"\s+value="(\d+)"', plate_xml)
        time_m = re.search(r'<metadata\s+key="prediction"\s+value="(\d+)"', plate_xml)
        weight_m = re.search(r'<metadata\s+key="weight"\s+value="([\d.]+)"', plate_xml)

        prediction = int(time_m.group(1)) if time_m else 0
        weight = float(weight_m.group(1)) if weight_m else 0.0

        if prediction > 0:
            plate_idx = int(idx_m.group(1)) if idx_m else len(sliced_plate_indices) + 1
            sliced_plate_indices.append(plate_idx)
            total_sec += prediction
            total_weight += weight

    if total_sec > 0 and result['printing_time_hours'] is None:
        result['printing_time_hours'] = total_sec // 3600
        result['printing_time_minutes'] = (total_sec % 3600) // 60

    if total_weight > 0 and result['filament_weight_grams'] is None:
        result['filament_weight_grams'] = round(total_weight, 2)

    # Store which plates were actually sliced (for thumbnail filtering)
    result['_sliced_plates'] = sliced_plate_indices

    # Filament type: first match
    if result['filament_type'] is None:
        m = re.search(r'<filament\s[^>]*\stype="(\w+)"', content)
        if m:
            result['filament_type'] = m.group(1).upper()


def _extract_metadata(content, result):
    # Print time patterns (GCode comments and config files)
    time_patterns = [
        # BambuStudio GCode: ; total estimated time: 9h 20m 30s
        (r';\s*total estimated time:\s*(?:(\d+)h\s*)?(?:(\d+)m\s*)?(?:(\d+)s)?', 'hms'),
        # BambuStudio GCode: ; model printing time: 9h 12m 34s
        (r';\s*model printing time:\s*(?:(\d+)h\s*)?(?:(\d+)m\s*)?(?:(\d+)s)?', 'hms'),
        # PrusaSlicer: ; estimated printing time (normal mode) = 1h 23m 45s
        # (begrenzt statt ".*?": sonst quadratische Laufzeit bei präparierten Dateien)
        (r'estimated printing time[^\n=]{0,80}=\s*(?:(\d+)d\s*)?(?:(\d+)h\s*)?(?:(\d+)m\s*)?(?:(\d+)s)?', 'dhms'),
        # Generic: TIME: <seconds>
        (r';\s*TIME:\s*(\d+)', 'seconds'),
        # Config key=value: printing_time = <seconds>
        (r'printing_time\s*=\s*(\d+)', 'seconds'),
        (r'print_time\s*=\s*(\d+)', 'seconds'),
    ]
    if result['printing_time_hours'] is None:
        for pattern, fmt in time_patterns:
            m = re.search(pattern, content, re.IGNORECASE)
            if m:
                if fmt == 'hms':
                    result['printing_time_hours'] = int(m.group(1) or 0)
                    result['printing_time_minutes'] = int(m.group(2) or 0)
                elif fmt == 'dhms':
                    days = int(m.group(1) or 0)
                    hours = int(m.group(2) or 0)
                    minutes = int(m.group(3) or 0)
                    result['printing_time_hours'] = days * 24 + hours
                    result['printing_time_minutes'] = minutes
                elif fmt == 'seconds':
                    total_sec = int(m.group(1))
                    result['printing_time_hours'] = total_sec // 3600
                    result['printing_time_minutes'] = (total_sec % 3600) // 60
                break

    # Filament weight patterns
    weight_patterns = [
        r';\s*total filament weight \[g\]\s*:\s*([\d.]+)',
        r'total filament used \[g\]\s*=\s*([\d.]+)',
        r'filament used \[g\]\s*=\s*([\d.]+)',
        r'total filament weight\s*=\s*([\d.]+)',
        r'filament_weight\s*=\s*([\d.]+)',
        r'FilamentUsedG\s*=\s*([\d.]+)',
    ]
    if result['filament_weight_grams'] is None:
        for pattern in weight_patterns:
            m = re.search(pattern, content, re.IGNORECASE)
            if m:
                result['filament_weight_grams'] = round(float(m.group(1)), 2)
                break

    # Filament type patterns
    type_patterns = [
        r';\s*filament_type\s*=\s*(\w+)',
        r'filament_type\s*=\s*(\w+)',
        r'material_type\s*=\s*(\w+)',
        r'FilamentType\s*=\s*(\w+)',
    ]
    if result['filament_type'] is None:
        for pattern in type_patterns:
            m = re.search(pattern, content, re.IGNORECASE)
            if m:
                result['filament_type'] = m.group(1).upper()
                break


_THUMB_BEGIN = re.compile(r'.*;\s*thumbnail(?:\s+begin)?\s+\d+\s+\d+\s*$', re.IGNORECASE)
_THUMB_END = re.compile(r'\s*thumbnail end', re.IGNORECASE)
_PNG_BEGIN = re.compile(r'.*;\s*png begin\s*$', re.IGNORECASE)
_PNG_END = re.compile(r'\s*png end', re.IGNORECASE)


def _last_comment_block(lines, begin_re, end_re):
    """Letzter Block aus Kommentarzeilen zwischen Start- und Endzeile (eine Zeile pro Durchlauf).

    Ersetzt einen regulären Ausdruck mit verschachtelter Wiederholung, der bei präparierten
    Dateien (viele Startzeilen ohne Ende) quadratisch lange lief.
    """
    last, current = None, None
    for line in lines:
        if current is not None:
            if line.startswith(';') and end_re.match(line, 1):
                last, current = current, None
                continue
            if line.startswith(';'):
                current.append(line)
                continue
            current = None
        if begin_re.match(line):
            current = []
    return last


def _parse_gcode(content):
    result = {
        'printing_time_hours': None,
        'printing_time_minutes': None,
        'filament_weight_grams': None,
        'preview_image_base64': None,
        'filament_type': None,
        'plates': [],
    }

    lines = content.split('\n')
    # Standard format: ; thumbnail begin WxH ..., danach Bambu Studio: ; png begin ... ; png end
    for begin, end in ((_THUMB_BEGIN, _THUMB_END), (_PNG_BEGIN, _PNG_END)):
        try:
            block = _last_comment_block(lines, begin, end)
            if block is not None:
                b64_data = ''.join(line.lstrip('; \t') for line in block)
                base64.b64decode(b64_data)
                result['preview_image_base64'] = b64_data
                break
        except Exception:
            pass

    _extract_metadata(content, result)
    logger.debug("GCode parse result: time=%sh%sm, weight=%sg, type=%s, has_preview=%s",
                 result['printing_time_hours'], result['printing_time_minutes'],
                 result['filament_weight_grams'], result['filament_type'],
                 result['preview_image_base64'] is not None)
    return result
