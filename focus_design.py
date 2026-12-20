"""Bound design values for the monitor-focus Demo. No design file is extracted."""
from io import BytesIO
import json
from pathlib import Path
import re
from zipfile import ZipFile

HEX = re.compile(r'#[0-9a-fA-F]{6}')
MAX_UPLOAD = 10 * 1024 * 1024

PAGE = 'Agent Bench · 苔石工作台'
BASELINE = Path(__file__).with_name('focus-baseline.json')
KEYS = frozenset('sidebar brand nav source banner gauge metrics analysis track bar scope table drawer model warning meter provider providerpick customapi sixcell sixproof'.split())
LINES={'arc','ice','rain','cloud','sun','sunlight','beam'}
TAG = re.compile(r'\[bench\.focus\.([a-z]+)\]$')


def read_focus(blob):
    baseline = json.loads(BASELINE.read_text('utf8'))
    with ZipFile(BytesIO(blob)) as archive:
        files = archive.infolist()
        if len(files) > 8500 or sum(f.file_size for f in files) > 3 * MAX_UPLOAD:
            raise ValueError('Design too large')

        def read(info):
            if info.file_size > 250000:
                raise ValueError('Shape too large')
            obj = json.loads(archive.read(info))
            if not isinstance(obj, dict):
                raise ValueError('Object required')
            return obj

        manifest = read(archive.getinfo('manifest.json'))
        if manifest.get('type') != 'penpot/export-files' or manifest.get('version') != 1:
            raise ValueError('Penpot standard export required')
        from control_design import PAGE as CONTROLS, read_controls
        pages = [(f.filename[:-5]+'/',read(f).get('name')) for f in files
                 if re.fullmatch(r'files/[^/]+/pages/[^/]+\.json',f.filename)]
        if len(pages)==1 and pages[0][1]==CONTROLS:
            return {'controls': read_controls(read(f) for f in files
                    if f.filename.startswith(pages[0][0]) and f.filename.endswith('.json'))}
        if len(pages) == 1:
            import instrument_design
            prefix, name = pages[0]
            try:
                if name in (instrument_design.PAGE, instrument_design.RAIN_PAGE,
                            instrument_design.LEGACY_RAIN_PAGE, instrument_design.SNOW_PAGE):
                    return {'instruments': instrument_design.read_instruments(
                        (read(f) for f in files if f.filename.startswith(prefix) and f.filename.endswith('.json')),
                        rain=name in (instrument_design.RAIN_PAGE, instrument_design.LEGACY_RAIN_PAGE),
                        legacy=name == instrument_design.LEGACY_RAIN_PAGE,
                        snow=name == instrument_design.SNOW_PAGE)}
                if original := instrument_design.read_original(blob, name):
                    return {'instruments': original}
            except (IndexError, AttributeError, OverflowError) as exc:
                raise ValueError('Invalid instrument properties') from exc
        pages = [prefix for prefix,name in pages if name==PAGE]
        if len(pages) != 1:
            raise ValueError('Missing design page')
        values = {}
        for f in files:
            if not f.filename.startswith(pages[0]) or not f.filename.endswith('.json'):
                continue
            item = read(f)
            match = TAG.search(str(item.get('name','')))
            if not match:
                continue
            key = match[1]
            # Obsolete paint tags are inert in earlier workbench exports.
            if key in ('mist','bolt'):
                continue
            if key in values: raise ValueError('Duplicate binding')
            if key in LINES:
                if item.get('type')!='path': raise ValueError('Path required')
                channel = 'fill' if key in ('cloud','sun','sunlight') else 'stroke'
                if key=='beam' and item.get('fills') and not item.get('strokes'):
                    channel='fill'
                parts=item.get(channel+'s')
                if not isinstance(parts,list) or len(parts)!=1 or not isinstance(parts[0],dict):
                    raise ValueError('Solid paint required')
                paint=parts[0]
                if key=='beam':
                    opacity=paint.get(channel+'Opacity',1)
                    if type(opacity) not in (int,float) or not 0<=opacity<=1:
                        raise ValueError('Invalid beam opacity')
                    values[key]=opacity
                    continue
                if key == 'sunlight' or (key=='cloud' and paint.get('fillColorGradient')):
                    gradient=paint.get('fillColorGradient')
                    stops=gradient.get('stops') if isinstance(gradient,dict) else None
                    if not isinstance(stops,list) or not stops or not isinstance(stops[0],dict):
                        raise ValueError('Gradient required')
                    start=stops[0].get('color')
                    if not isinstance(start,str) or not HEX.fullmatch(start): raise ValueError('Invalid gradient')
                    values[key]=start.lower()
                    continue
                color=paint.get(channel+'Color')
                if not isinstance(color,str) or not HEX.fullmatch(color) or paint.get(channel+'ColorGradient'):
                    raise ValueError('Solid color required')
                values[key]=color.lower()
                if key=='arc':
                    w=paint.get('strokeWidth')
                    if type(w) not in (int,float) or not 10<=w<=18: raise ValueError('Arc width outside bounds')
                    values['width']=round(w,4)
                continue
            if key not in KEYS or item.get('type') != 'rect':
                raise ValueError('Unexpected bound layer')
            fills = item.get('fills')
            fill = fills[0] if isinstance(fills,list) and len(fills)==1 and isinstance(fills[0],dict) else {}
            color = fill.get('fillColor','')
            if (not isinstance(color,str) or not HEX.fullmatch(color) or fill.get('fillOpacity',1) != 1
                    or fill.get('fillColorGradient') or fill.get('fillImage')):
                raise ValueError('One opaque solid color required')
            values[key] = color.lower()
            if key == 'banner':
                corners = [item.get(f'r{i}',0) for i in range(1,5)]
                r = corners[0]
                if type(r) not in (int,float) or not 0 <= r <= 32 or any(x != r for x in corners):
                    raise ValueError('Use uniform 0 to 32 px radii')
                values['radius'] = f'{r:g}px'
        if values.keys() != KEYS | LINES | {'radius','width'}:
            raise ValueError('Missing layers')
        changed = {key:v for key,v in values.items() if baseline[key]!=v}
        if 'width' in changed:
            changed['width'] *= 14/baseline['width']
        return changed
