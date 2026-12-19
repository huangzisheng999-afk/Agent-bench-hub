"""Build local editable Penpot boards for the official Agent icon catalog & UI surfaces."""
from __future__ import annotations

from hashlib import blake2b
from io import BytesIO
import json
from pathlib import Path
import sys
import uuid
from zipfile import ZIP_DEFLATED, ZipFile

from PIL import Image

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
if str(HERE / 'app') not in sys.path:
    sys.path.insert(0, str(HERE / 'app'))

import agent_icons as AI
from build_sunny_penpot import P
from palette import palette

OUT = HERE / 'bench-official-agent-icons.penpot'
TEMPLATE = HERE / 'bench-five-checks.penpot'
NAME = 'Agent Bench · 官方 Agent 图标库与渠道分轨'
PAGE = '官方图标与实测视图'
P.NS = uuid.UUID('4b68c3d0-2026-1218-a9f0-010203040506')


def package() -> Path:
    pal = palette('spring', 'clear-day')
    page = P.Page(0, PAGE)
    media: dict[str, tuple[str, str, bytes, int, int]] = {}
    media_by_tag: dict[str, tuple[str, int, int]] = {}

    def ensure_media(tag: str, raw: bytes) -> tuple[str, int, int]:
        if tag in media_by_tag:
            return media_by_tag[tag]
        mid, oid = P.uid('media/' + tag), P.uid('blob/' + tag)
        with Image.open(BytesIO(raw)) as im:
            iw, ih = im.size
        media[mid] = (oid, tag, raw, iw, ih)
        media_by_tag[tag] = (mid, iw, ih)
        return mid, iw, ih

    def draw_icon(art, x: float, y: float, size: float, key: str, channel: str, label_name: str):
        raw = AI.asset(key, channel)
        if not raw:
            return
        spec = AI.CATALOG[key][channel]
        tag = f'{key}-{channel}' if 'file' in spec else f'{key}-desktop'
        mid, iw, ih = ensure_media(tag, raw)
        shape = art.rect(x, y, size, size, None, name=label_name)
        shape['fills'] = [dict(
            fillOpacity=1,
            fillImage=dict(id=mid, width=iw, height=ih, mtype='image/png', keepAspectRatio=True),
        )]
        return shape

    # Artboard 1: Complete Official Icon Catalog (Desktop vs CLI track + Fallback)
    keys = list(AI.CATALOG.keys())
    cols = 4
    card_w, card_h, gap_x, gap_y = 310, 124, 16, 16
    rows = (len(keys) + cols - 1) // cols
    art1_w = 48 + cols * card_w + (cols - 1) * gap_x
    art1_h = 112 + rows * card_h + (rows - 1) * gap_y + 24

    art1 = page.frame('catalog', '官方 Agent 图标库 · 桌面端 / CLI 分轨与沿用', 0, 0, art1_w, art1_h)
    art1.frame['fills'] = [P.ink(pal['bg'])]
    art1.label(24, 22, 'Agent Bench · 官方图标库（安装对应端后展示 · 未安装不透出）', 18, pal['ink'], True)
    art1.label(24, 52, f"共收录 {len(keys)} 个品牌 · 独立 CLI 图标：Claude CLI / Pi CLI · 其余 CLI 沿用官方桌面端图标（排除 Bun/Node 运行时图标）",
               12, pal['muted'], False)

    for idx, key in enumerate(keys):
        meta = AI.CATALOG[key]
        col, row = idx % cols, idx // cols
        cx = 24 + col * (card_w + gap_x)
        cy = 96 + row * (card_h + gap_y)
        card = art1.rect(cx, cy, card_w, card_h, pal['surface'], 14, pal['border'], f'{meta["label"]} · 图标卡')
        card['strokes'][0]['strokeWidth'] = 1

        # Desktop mark slot
        draw_icon(art1, cx + 16, cy + 16, 38, key, 'desktop', f'{meta["label"]} · 桌面版官方图标')
        art1.label(cx + 66, cy + 16, meta['label'], 14, pal['ink'], True)
        distinct = 'file' in meta['cli']
        sub = '独立 CLI 图标' if distinct else 'CLI 沿用桌面端'
        art1.label(cx + 66, cy + 38, f'{key} · {sub}', 11, pal['muted'], False)

        # CLI channel preview pill on bottom row of card
        pill_bg = pal['chipSuccessBg'] if distinct else pal['surfaceAlt']
        pill_ink = pal['success'] if distinct else pal['muted']
        pill = art1.rect(cx + 16, cy + 72, card_w - 32, 34, pill_bg, 9, pal['border'], f'{meta["label"]} · CLI 轨道')
        pill['strokes'][0]['strokeWidth'] = 1
        draw_icon(art1, cx + 26, cy + 80, 18, key, 'cli', f'{meta["label"]} · CLI 图标')
        cli_text = f"CLI: {meta['cli']['file']}" if distinct else 'CLI: 沿用桌面端官方图标'
        art1.label(cx + 52, cy + 81, cli_text, 11, pill_ink, distinct)

    # Artboard 2: Demo Surface Specimens (Models Cards, Collab Members, Select & Monitor Rail)
    art2 = page.frame('surfaces', 'Demo 实测界面 · 卡片 / 协作 / 筛选器图标位', art1_w + 64, 0, 960, 620)
    art2.frame['fills'] = [P.ink(pal['bg'])]
    art2.label(24, 22, 'Demo 实测呈现 · 各页面图标绑定规范', 18, pal['ink'], True)
    art2.label(24, 50, '按安装通道按需渲染：桌面端 / CLI 独立图标 / 筛选器与协作工作端联动', 12, pal['muted'], False)

    # Monitor source rail strip
    rail = art2.rect(24, 92, 912, 48, pal['sourceSurface'], 12, pal['border'], '实时监控 · 数据源轨道')
    rail['strokes'][0]['strokeWidth'] = 1
    rx = 36
    for key, label_txt in [('codex', 'Codex 2'), ('antigravity', 'Antigravity 2'), ('qoder', 'Qoder 1'), ('workbuddy', 'WorkBuddy 1'), ('dsh', 'DeepSeek Harness 1')]:
        chip_w = 128 if key != 'dsh' else 174
        chip = art2.rect(rx, 101, chip_w, 30, pal['sourceChip'], 999, pal['sourceChipBorder'], f'数据源 · {label_txt}')
        chip['strokes'][0]['strokeWidth'] = 1
        draw_icon(art2, rx + 10, 108, 16, key, 'auto', f'数据源图标 · {key}')
        art2.label(rx + 32, 108, label_txt, 12, pal['ink'], True)
        rx += chip_w + 10

    # Models Agent cards (Claude CLI only, CodeBuddy CLI only, Pi Desktop+CLI, OpenCode Desktop+CLI)
    specimens = [
        ('claude', 'Claude CLI', 'CLI · 版本 2.1.325', 'cli', False),
        ('codebuddy', 'CodeBuddy', 'CLI · 版本 2.184.0', 'cli', False),
        ('pi', 'Pi', '桌面端 + CLI · 版本 1.5.2', 'desktop', True),
        ('opencode', 'OpenCode', '桌面端 + CLI · 版本 2.2.7', 'desktop', False),
    ]
    for i, (key, title, subtitle, main_ch, show_inline_cli) in enumerate(specimens):
        mx = 24 + (i % 2) * 462
        my = 160 + (i // 2) * 142
        mcard = art2.rect(mx, my, 446, 126, pal['surface'], 14, pal['border'], f'模型卡片 · {title}')
        mcard['strokes'][0]['strokeWidth'] = 1
        draw_icon(art2, mx + 18, my + 18, 38, key, main_ch, f'卡片主图标 · {title}')
        art2.label(mx + 68, my + 18, title, 15, pal['ink'], True)
        if show_inline_cli:
            art2.label(mx + 68, my + 42, '桌面端 +', 12, pal['muted'], False)
            draw_icon(art2, mx + 124, my + 42, 15, key, 'cli', f'{title} · 行内 CLI 图标')
            art2.label(mx + 144, my + 42, 'CLI · 版本 1.5.2', 12, pal['muted'], False)
        else:
            art2.label(mx + 68, my + 42, subtitle, 12, pal['muted'], False)
        pill = art2.rect(mx + 18, my + 78, 72, 26, pal['chipSuccessBg'], 999, None, f'{title} · 状态标签')
        art2.label(mx + 30, my + 83, '已安装', 11, pal['success'], True)

    # Collab member strip (Codex master, Pi CLI, Qoder, WorkBuddy Desktop fallback)
    collab_box = art2.rect(24, 456, 912, 134, pal['surface'], 14, pal['border'], '多 Agent 协作 · 成员卡')
    collab_box['strokes'][0]['strokeWidth'] = 1
    art2.label(42, 472, '协作成员（CLI 优先 · 仅桌面端时沿用桌面图标）', 13, pal['ink'], True)
    members = [
        ('codex', '路由主控', 'Codex · 就绪', 'cli'),
        ('pi', 'Pi', '执行中 1 单 · 已接入', 'cli'),
        ('qoder', 'Qoder', '空闲 · 已接入', 'cli'),
        ('workbuddy', 'WorkBuddy 国内版', '空闲 · 桌面图标沿用', 'desktop'),
    ]
    for j, (key, title, desc, ch) in enumerate(members):
        bx = 42 + j * 222
        by = 504
        m = art2.rect(bx, by, 210, 68, pal['surfaceAlt'], 12, pal['border'], f'协作成员 · {title}')
        m['strokes'][0]['strokeWidth'] = 1
        draw_icon(art2, bx + 14, by + 22, 24, key, ch, f'协作头像 · {title}')
        art2.label(bx + 48, by + 16, title, 12, pal['ink'], True)
        art2.label(bx + 48, by + 36, desc, 11, pal['muted'], False)

    with ZipFile(TEMPLATE) as archive:
        old = json.loads(archive.read('manifest.json'))['files'][0]
        template = json.loads(archive.read(f"files/{old['id']}.json"))
    fid = P.uid('file')
    meta = {k: template[k] for k in ('features', 'version', 'migrations') if k in template}
    meta.update(id=fid, name=NAME, revn=0, vern=0, isShared=False, options={})
    root = 'files/' + fid
    pref = root + '/pages/' + page.id
    with ZipFile(OUT, 'w', ZIP_DEFLATED) as z:
        P.WRITE(z, 'manifest.json', dict(
            type='penpot/export-files', version=1, generatedBy='bench-official-agent-icons/1',
            files=[dict(id=fid, name=NAME, features=meta['features'])], relations=[],
        ))
        P.WRITE(z, root + '.json', meta)
        P.WRITE(z, pref + '.json', dict(id=page.id, index=0, name=page.name, background=pal['bg']))
        for k, o in page.objects.items():
            assert all(v in page.objects for v in o.get('shapes', []))
            P.WRITE(z, pref + '/' + k + '.json', o)
        for mid, (oid, kind, blob, iw, ih) in media.items():
            P.WRITE(z, root + '/media/' + mid + '.json', dict(
                id=mid, mediaId=oid, name=kind, isLocal=True, mtype='image/png', width=iw, height=ih,
            ))
            P.WRITE(z, 'objects/' + oid + '.json', dict(
                id=oid, hash='blake2b:' + blake2b(blob, digest_size=32).hexdigest(),
                size=len(blob), bucket='file-media-object', contentType='image/png',
            ))
            z.writestr('objects/' + oid + '.png', blob)

    with ZipFile(OUT) as z:
        assert z.testzip() is None
    print(f'PENPOT_OK {OUT.name}: {len(page.objects)} native objects · {len(media)} official icon assets')
    return OUT


if __name__ == '__main__':
    package()
