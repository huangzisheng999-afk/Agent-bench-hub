"""Import just the explicitly tagged solid colors of this release's Penpot board."""
from io import BytesIO
import json
from pathlib import Path, PurePosixPath
import re
from zipfile import ZipFile

PAGE = 'Bench · Superagent 协作'
BOARD_TAG = '[bench-collab-v1]'
KEYS = frozenset(('hero', 'metric', 'team', 'board', 'detail', 'divider', 'accent-bg', 'accent'))
MAX_UPLOAD = 16 * 1024 * 1024
HEX = re.compile(r'#[a-fA-F0-9]{6}\Z')
TAG = re.compile(r'\[bench\.collab\.([a-z-]+)\]\Z')
BASELINE = Path(__file__).with_name('collab-design-baseline.json')


def read_styles(blob):
    baseline = json.loads(BASELINE.read_text(encoding='utf-8'))
    with ZipFile(BytesIO(blob)) as z:
        entries = z.infolist()
        if len(entries) > 4000:
            raise ValueError('Too many ZIP entries')

        def read(info, limit=80_000):
            if info.file_size > limit:
                raise ValueError('Design JSON too large')
            item = json.loads(z.read(info))
            if not isinstance(item, dict):
                raise ValueError('Design object required')
            return item

        manifest = read(z.getinfo('manifest.json'))
        if manifest.get('type') != 'penpot/export-files' or manifest.get('version') != 1:
            raise ValueError('Penpot v1 export required')
        members = [(i, PurePosixPath(i.filename).parts) for i in entries if i.filename.endswith('.json')]
        pages = [(*p[:3], p[3].removesuffix('.json')) for i, p in members
                 if len(p) == 4 and p[0] == 'files' and p[2] == 'pages' and read(i).get('name') == PAGE]
        if len(pages) != 1:
            raise ValueError('Select the collaboration design page')
        shape_infos = [i for i, p in members if len(p) == 5 and p[:-1] == pages[0]]
        if len(shape_infos) > 700 or sum(i.file_size for i in shape_infos) > MAX_UPLOAD:
            raise ValueError('Design page too large')
        shapes = [read(i) for i in shape_infos]
        boards = [s for s in shapes if s.get('type') == 'frame' and str(s.get('name', '')).endswith(BOARD_TAG)]
        if len(boards) != 1 or not boards[0].get('id'):
            raise ValueError('Select the collaboration design board')
        values = {}
        for shape in shapes:
            if shape.get('frameId') != boards[0]['id']:
                continue
            match = TAG.search(str(shape.get('name', '')))
            if not match:
                continue
            key = match[1]
            fills = shape.get('fills')
            swatch = fills[0] if isinstance(fills, list) and len(fills) == 1 and isinstance(fills[0], dict) else {}
            color = swatch.get('fillColor', '')
            if (key not in KEYS or key in values or not isinstance(color, str) or not HEX.fullmatch(color)
                    or swatch.get('fillOpacity', 1) != 1 or swatch.get('fillColorGradient')):
                raise ValueError('Tagged shapes must contain one opaque RGB fill per style')
            values[key] = color.lower()
        if values.keys() != KEYS:
            raise ValueError('Design layers missing')
        return {key: value for key, value in values.items() if baseline.get(key) != value}

