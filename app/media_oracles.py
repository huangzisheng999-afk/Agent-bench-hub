"""Zero-dependency dynamic micro-media oracle generator & deterministic local grader.

Generates tiny, seed-randomized anti-cheating / anti-pipeline probes (M1-M4):
- M1 Image Spatial Oracle (256x256 PNG, 3x3 grid, pure geometry, zero text -> defeats OCR-only relays)
- M2 Audio Acoustic Oracle (16 kHz mono PCM WAV, harmonic high/low chime pattern + optional Layer B composite)
- M3 Video + AV-Sync Oracle (pure-Python ISO-BMFF H.264+AAC MP4 stitched from bundled <60 KB atoms -> 4-state verdict)
- M4 Visual PDF Oracle (minimal valid PDF 1.4 with text-layer code + vector-only shapes -> defeats pdftotext relays)

Uses ONLY Pillow (already in requirements.txt) and Python 3.14 standard library.
"""
from __future__ import annotations

import base64
from functools import lru_cache
import hashlib
import io
import json
import math
from pathlib import Path
import random
import re
import shutil
import struct
import subprocess
import tempfile
import wave
from typing import Any

from PIL import Image, ImageDraw, ImageFilter

DATA_DIR = Path(__file__).resolve().parent / 'data'
MEDIA_ATOMS_DIR = DATA_DIR / 'media_atoms'

# ---------------------------------------------------------------------------
# JSON extraction helper (tolerant of fenced JSON, strict on payload values)
# ---------------------------------------------------------------------------
def _distinct_fields(pairs):
    out={}
    for k,v in pairs:
        if k in out:
            raise ValueError('重复答案字段')
        out[k]=v
    return out


def _finite_json(value):
    raise ValueError('不支持非有限值')


def extract_json_object(text: str) -> dict[str, Any] | None:
    raw = str(text or '').strip()
    if not raw:
        return None
    m_fence = re.search(r'```(?:json)?\s*(\{[\s\S]*?\})\s*```', raw, re.IGNORECASE)
    candidates = [m_fence.group(1)] if m_fence else []
    candidates.append(raw)
    if '{' in raw and '}' in raw:
        start = raw.find('{')
        end = raw.rfind('}')
        if end > start:
            candidates.append(raw[start : end + 1])
    for cand in candidates:
        try:
            parsed = json.loads(cand,object_pairs_hook=_distinct_fields,parse_constant=_finite_json)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            continue
    return None


def _norm_str(val: Any) -> str:
    return re.sub(r'[\s\-]+', '_', str(val or '').strip().lower()).strip('_')


_COLOR_ALIASES = {
    'red': 'red', '红': 'red', '红色': 'red', 'crimson': 'red',
    'blue': 'blue', '蓝': 'blue', '蓝色': 'blue', 'navy': 'blue',
    'green': 'green', '绿': 'green', '绿色': 'green',
    'yellow': 'yellow', '黄': 'yellow', '黄色': 'yellow', 'gold': 'yellow',
    'purple': 'purple', '紫': 'purple', '紫色': 'purple', 'violet': 'purple',
}

_SHAPE_ALIASES = {
    'circle': 'circle', 'round': 'circle', '圆': 'circle', '圆形': 'circle', 'dot': 'circle',
    'square': 'square', 'rect': 'square', 'rectangle': 'square', '方': 'square', '方形': 'square', '正方形': 'square',
    'triangle': 'triangle', '三角': 'triangle', '三角形': 'triangle',
    'star': 'star', '星': 'star', '星形': 'star', '五角星': 'star',
    'diamond': 'diamond', 'rhombus': 'diamond', '菱形': 'diamond',
}

_PITCH_ALIASES = {
    'high': 'high', 'h': 'high', 'hi': 'high', '高': 'high', '高音': 'high',
    'low': 'low', 'l': 'low', 'lo': 'low', '低': 'low', '低音': 'low',
}


def _norm_color(v: Any) -> str:
    s = _norm_str(v)
    return _COLOR_ALIASES.get(s, s)


def _norm_shape(v: Any) -> str:
    s = _norm_str(v)
    return _SHAPE_ALIASES.get(s, s)


def _norm_atom_name(v: Any) -> str:
    s = _norm_str(v)
    parts = [p for p in s.split('_') if p]
    if len(parts) == 2:
        c = _norm_color(parts[0])
        sh = _norm_shape(parts[1])
        return f'{c}_{sh}'
    return s


# ---------------------------------------------------------------------------
# M1: Image Spatial Geometry Oracle (256x256 PNG, 3x3 grid, zero text)
# ---------------------------------------------------------------------------
_M1_COLORS = (
    ('red', (220, 38, 38)),
    ('blue', (37, 99, 235)),
    ('green', (22, 163, 74)),
)
_M1_SHAPES = ('circle', 'triangle', 'square')


def _draw_cell_shape(
    draw: ImageDraw.ImageDraw,
    cx: int,
    cy: int,
    shape: str,
    rgb: tuple[int, int, int],
    radius: int = 24,
) -> None:
    outline = (24, 24, 27)
    if shape == 'circle':
        draw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), fill=rgb, outline=outline, width=2)
    elif shape == 'square':
        s = radius - 2
        draw.rectangle((cx - s, cy - s, cx + s, cy + s), fill=rgb, outline=outline, width=2)
    elif shape == 'triangle':
        pts = [(cx, cy - radius), (cx - radius, cy + radius - 3), (cx + radius, cy + radius - 3)]
        draw.polygon(pts, fill=rgb, outline=outline)
        draw.line(pts + [pts[0]], fill=outline, width=2)


def generate_image_spatial_oracle(seed: int, *, high_res_check: bool = False, relation=False) -> dict[str, Any]:
    """Generate a seed-randomized 3x3 geometric grid PNG (no text anywhere) & answer key."""
    rng = random.Random(int(seed))
    colors = list(_M1_COLORS)
    shapes = list(_M1_SHAPES)
    rng.shuffle(colors)
    rng.shuffle(shapes)

    target_color_name, target_rgb = colors[0]
    other_color_name, other_rgb = colors[1]
    third_color_name, third_rgb = colors[2]

    target_shape = shapes[0]
    other_shape = shapes[1]
    third_shape = shapes[2]

    cells = [(r, c) for r in range(1, 4) for c in range(1, 4)]
    rng.shuffle(cells)

    target_pos = cells[0]
    count_other = rng.randint(2, 4)
    other_cells = cells[1 : 1 + count_other]
    # Add 1-2 extra distinct distractors so total shapes vary across seeds
    extra_n = rng.randint(1, min(2, 9 - 1 - count_other))
    extra_cells = cells[1 + count_other : 1 + count_other + extra_n]

    size = 512 if high_res_check else 256
    step = size // 3
    radius = 48 if high_res_check else 24
    img = Image.new('RGB', (size, size), (255, 255, 255))
    draw = ImageDraw.Draw(img)

    # Draw crisp 3x3 grid border & lines (zero text labels!)
    grid_col = (148, 163, 184)
    draw.rectangle((1, 1, size - 2, size - 2), outline=(71, 85, 105), width=2)
    for k in (1, 2):
        pos = k * step
        draw.line((pos, 0, pos, size), fill=grid_col, width=2)
        draw.line((0, pos, size, pos), fill=grid_col, width=2)

    def center(rc: tuple[int, int]) -> tuple[int, int]:
        r, c = rc
        return int((c - 0.5) * step), int((r - 0.5) * step)

    _draw_cell_shape(draw, *center(target_pos), target_shape, target_rgb, radius=radius)
    for rc in other_cells:
        _draw_cell_shape(draw, *center(rc), other_shape, other_rgb, radius=radius)
    for rc in extra_cells:
        _draw_cell_shape(draw, *center(rc), third_shape, third_rgb, radius=radius)

    buf = io.BytesIO()
    img.save(buf, format='PNG', optimize=True)
    png_bytes = buf.getvalue()

    expected = {
        'target_pos': [target_pos[0], target_pos[1]],
        'count_other': count_other,
    }
    prompt = (
        'Look at this 3x3 grid image (rows 1 to 3 from top to bottom, columns 1 to 3 from left to right). '
        f'1) Find the exact [row, col] position of the single {target_color_name} {target_shape}. '
        f'2) Count how many {other_color_name} {other_shape}s appear in the grid. '
        'Return ONLY a strict JSON object with no extra text: '
        '{"target_pos": [row, col], "count_other": N}'
    )
    if relation:
        expected['same_row']=sum(row==target_pos[0] for row,col in other_cells)
        prompt=prompt.rsplit('}',1)[0]+', "same_row": N}. For same_row, count only the '+other_color_name+' '+other_shape+'s in the same row as the target.'
    return {
        'id': 'image',
        'kind': 'image',
        'seed': int(seed),
        'mimeType': 'image/png',
        'filename': 'probe_image.png',
        'bytes': png_bytes,
        'sizeBytes': len(png_bytes),
        'b64': base64.b64encode(png_bytes).decode('ascii'),
        'sha256': hashlib.sha256(png_bytes).hexdigest()[:16],
        'prompt': prompt,
        'expected': expected,
        'meta': {
            'target': f'{target_color_name} {target_shape}',
            'other': f'{other_color_name} {other_shape}',
            'size': size,
            'randomGuessRate': round(1.0 / (9 * 4), 4),
        },
    }


def grade_image_spatial(text: str, expected: dict[str, Any]) -> dict[str, Any]:
    obj = extract_json_object(text)
    if not obj:
        return {'status': 'capability_fail', 'passed': False, 'parsed': None, 'detail': '未返回有效 JSON'}
    pos = obj.get('target_pos')
    cnt = obj.get('count_other')
    pos_ok = (
        isinstance(pos, list)
        and len(pos) == 2
        and all(type(x) is int for x in pos)
        and [int(pos[0]), int(pos[1])] == list(expected['target_pos'])
    )
    cnt_ok = type(cnt) is int and cnt==expected['count_other']
    if 'same_row' in expected:
        cnt_ok=cnt_ok and type(obj.get('same_row')) is int and obj['same_row']==expected['same_row']
    if pos_ok and cnt_ok:
        return {'status': 'native_pass', 'passed': True, 'parsed': obj, 'detail': '空间坐标与图形计数均精确匹配'}
    if pos_ok or cnt_ok:
        return {
            'status': 'capability_fail',
            'passed': False,
            'parsed': obj,
            'detail': f'仅部分命中（坐标{"✓" if pos_ok else "✗"}，计数{"✓" if cnt_ok else "✗"}）',
        }
    return {'status': 'capability_fail', 'passed': False, 'parsed': obj, 'detail': '空间坐标与计数均未命中'}


# ---------------------------------------------------------------------------
# M2: Audio Acoustic Oracle (16 kHz mono 16-bit PCM WAV, zero external deps)
# ---------------------------------------------------------------------------
def _append_tone(
    pcm_out: list[int],
    *,
    sample_rate: int,
    duration_s: float,
    kind: str,
) -> None:
    n = int(round(sample_rate * duration_s))
    for i in range(n):
        t = i / sample_rate
        u = i / max(1, n - 1)
        if kind == 'silence':
            val = 0.0
        elif kind == 'high':
            # Crisp bright bell-like C6 (1046.5 Hz + 2nd/3rd harmonics)
            env = min(1.0, u / 0.07) * math.exp(-1.8 * u) * min(1.0, (1.0 - u) / 0.10)
            val = 0.80 * env * (
                0.68 * math.sin(2.0 * math.pi * 1046.5 * t)
                + 0.24 * math.sin(2.0 * math.pi * 2093.0 * t)
                + 0.08 * math.sin(2.0 * math.pi * 3139.5 * t)
            )
        elif kind == 'low':
            # Warm deep low tone G3 (196 Hz + 2nd/3rd harmonics)
            env = min(1.0, u / 0.08) * min(1.0, (1.0 - u) / 0.12)
            val = 0.82 * env * (
                0.62 * math.sin(2.0 * math.pi * 196.0 * t)
                + 0.26 * math.sin(2.0 * math.pi * 392.0 * t)
                + 0.12 * math.sin(2.0 * math.pi * 588.0 * t)
            )
        else:
            val = 0.0
        pcm_out.append(max(-32767, min(32767, int(round(val * 32767.0)))))


def _encode_wav_pcm16(samples: list[int], sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(struct.pack(f'<{len(samples)}h', *samples))
    return buf.getvalue()


def generate_audio_acoustic_oracle(seed: int, *, composite: bool = False, rhythm=False) -> dict[str, Any]:
    """Generate a dynamic harmonic high/low chime WAV (defeats Whisper/STT-only relays).

    Layer A (default): 4-5 clear harmonic pulses (high C6 vs low G3) with distinct rhythm.
    Layer B (composite=True): optional digit atom flanked by non-speech chimes (if digit atoms exist).
    """
    rng = random.Random(int(seed))
    sr = 16000
    pcm: list[int] = []

    digits_dir = MEDIA_ATOMS_DIR / 'digits'
    if composite and digits_dir.is_dir():
        digit_files = sorted(digits_dir.glob('*.wav'))
    else:
        digit_files = []

    if composite and digit_files:
        chosen = rng.choice(digit_files)
        digit_label = chosen.stem
        before_high = rng.randint(1, 3)
        after_low = rng.randint(1, 3)
        _append_tone(pcm, sample_rate=sr, duration_s=0.18, kind='silence')
        for _ in range(before_high):
            _append_tone(pcm, sample_rate=sr, duration_s=0.22, kind='high')
            _append_tone(pcm, sample_rate=sr, duration_s=0.18, kind='silence')
        with wave.open(str(chosen), 'rb') as wf:
            raw_frames = wf.readframes(wf.getnframes())
            cnt = len(raw_frames) // 2
            pcm.extend(struct.unpack(f'<{cnt}h', raw_frames))
        _append_tone(pcm, sample_rate=sr, duration_s=0.22, kind='silence')
        for _ in range(after_low):
            _append_tone(pcm, sample_rate=sr, duration_s=0.34, kind='low')
            _append_tone(pcm, sample_rate=sr, duration_s=0.18, kind='silence')
        wav_bytes = _encode_wav_pcm16(pcm, sr)
        expected = {'digit': digit_label, 'before_high': before_high, 'after_low': after_low}
        prompt = (
            'Listen carefully to this audio clip. It contains high-pitched chimes before a spoken digit '
            'and low-pitched tones after the spoken digit. '
            'Return ONLY strict JSON: {"digit": "...", "before_high": N, "after_low": M}'
        )
        return {
            'id': 'audio',
            'kind': 'audio_composite',
            'seed': int(seed),
            'mimeType': 'audio/wav',
            'filename': 'probe_audio_composite.wav',
            'bytes': wav_bytes,
            'sizeBytes': len(wav_bytes),
            'b64': base64.b64encode(wav_bytes).decode('ascii'),
            'sha256': hashlib.sha256(wav_bytes).hexdigest()[:16],
            'prompt': prompt,
            'expected': expected,
            'meta': {'sampleRate': sr, 'durationSec': round(len(pcm) / sr, 2), 'layer': 'B'},
        }

    # Layer A: 5 or 6 distinct high/low harmonic pulses (ensuring both 'high' and 'low' appear; blind guess < 1.7%)
    pulse_count = rng.choice([5, 6])
    while True:
        seq = [rng.choice(['high', 'low']) for _ in range(pulse_count)]
        if 'high' in seq and 'low' in seq:
            break

    _append_tone(pcm, sample_rate=sr, duration_s=0.20, kind='silence')
    gap=rng.randrange(1,pulse_count) if rhythm else -1
    for i,pitch in enumerate(seq,1):
        # High chime is short & bright (0.24s); low tone is longer & deep (0.42s) for clear contrast
        dur = 0.24 if pitch == 'high' else 0.42
        _append_tone(pcm, sample_rate=sr, duration_s=dur, kind=pitch)
        _append_tone(pcm, sample_rate=sr, duration_s=0.90 if i==gap else 0.26, kind='silence')

    wav_bytes = _encode_wav_pcm16(pcm, sr)
    expected = {'pulse_count': pulse_count, 'pitch_sequence': seq}
    prompt = (
        'Listen carefully to this non-speech audio clip. It contains a sequence of distinct sound pulses: '
        'each pulse is either a short high-pitched chime ("high") or a longer low-pitched deep tone ("low"). '
        'Count the total number of pulses and report the pitch sequence in exact order. '
        'Return ONLY a strict JSON object with no extra text: '
        '{"pulse_count": N, "pitch_sequence": ["high", "low", ...]}'
    )
    if rhythm:
        expected['gap_after']=gap
        prompt=prompt.rsplit('}',1)[0]+', "gap_after": N}. Give the 1-based pulse number immediately before the longest internal silence.'
    return {
        'id': 'audio',
        'kind': 'audio',
        'seed': int(seed),
        'mimeType': 'audio/wav',
        'filename': 'probe_audio.wav',
        'bytes': wav_bytes,
        'sizeBytes': len(wav_bytes),
        'b64': base64.b64encode(wav_bytes).decode('ascii'),
        'sha256': hashlib.sha256(wav_bytes).hexdigest()[:16],
        'prompt': prompt,
        'expected': expected,
        'meta': {
            'sampleRate': sr,
            'durationSec': round(len(pcm) / sr, 2),
            'layer': 'A',
            'randomGuessRate': round(1.0 / (2 * (2 ** pulse_count - 2)), 4),
        },
    }


def grade_audio_acoustic(text: str, expected: dict[str, Any]) -> dict[str, Any]:
    obj = extract_json_object(text)
    if not obj:
        return {'status': 'capability_fail', 'passed': False, 'parsed': None, 'detail': '未返回有效 JSON'}

    # Layer B composite grading
    if 'digit' in expected:
        dig_ok = _norm_str(obj.get('digit')) == _norm_str(expected['digit'])
        hi_ok = isinstance(obj.get('before_high'), int) and not isinstance(obj.get('before_high'), bool) and obj['before_high'] == expected['before_high']
        lo_ok = isinstance(obj.get('after_low'), int) and not isinstance(obj.get('after_low'), bool) and obj['after_low'] == expected['after_low']
        if dig_ok and hi_ok and lo_ok:
            return {'status': 'native_pass', 'passed': True, 'parsed': obj, 'detail': '语音数字与非语音提示音全部命中（原生音频）'}
        if dig_ok and not (hi_ok and lo_ok):
            return {'status': 'pipeline_suspect', 'passed': False, 'parsed': obj, 'detail': '仅识别出语音数字、漏掉声学提示音，可能存在转录或声音处理干扰，需复核'}
        return {'status': 'capability_fail', 'passed': False, 'parsed': obj, 'detail': '语音与声学特征均未命中'}

    # Layer A grading
    cnt = obj.get('pulse_count')
    seq_raw = obj.get('pitch_sequence')
    cnt_ok = type(cnt) is int and cnt==expected['pulse_count']
    if 'gap_after' in expected:
        cnt_ok=cnt_ok and type(obj.get('gap_after')) is int and obj['gap_after']==expected['gap_after']
    seq_norm = [_PITCH_ALIASES.get(_norm_str(x), _norm_str(x)) for x in seq_raw] if isinstance(seq_raw, list) else []
    seq_ok = seq_norm == list(expected['pitch_sequence'])
    if cnt_ok and seq_ok:
        return {'status': 'native_pass', 'passed': True, 'parsed': obj, 'detail': '脉冲计数与高低音序列完全命中（原生声学感知）'}
    if cnt_ok:
        return {'status': 'capability_fail', 'passed': False, 'parsed': obj, 'detail': '脉冲总数命中但高低音序列不符'}
    return {'status': 'capability_fail', 'passed': False, 'parsed': obj, 'detail': '未能正确感知声学脉冲与音高序列'}


# ---------------------------------------------------------------------------
# M3: Pure-Python ISO-BMFF (MP4) Stitcher & Video + AV-Sync Oracle
# ---------------------------------------------------------------------------
@lru_cache(maxsize=1)
def _load_media_atoms() -> tuple[dict[str, Any], bytes]:
    manifest_path = MEDIA_ATOMS_DIR / 'manifest.json'
    blob_path = MEDIA_ATOMS_DIR / 'atoms.bin'
    if not manifest_path.is_file() or not blob_path.is_file():
        raise FileNotFoundError(f'Missing bundled media atoms in {MEDIA_ATOMS_DIR}')
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    blob = blob_path.read_bytes()
    return manifest, blob


def _box(btype: bytes, payload: bytes) -> bytes:
    return struct.pack('>I4s', 8 + len(payload), btype) + payload


def _full_box(btype: bytes, version: int, flags: int, payload: bytes) -> bytes:
    vf = ((version & 0xFF) << 24) | (flags & 0xFFFFFF)
    return _box(btype, struct.pack('>I', vf) + payload)


_IDENTITY_MATRIX = struct.pack('>9I', 0x00010000, 0, 0, 0, 0x00010000, 0, 0, 0, 0x40000000)


def _build_video_trak(
    *,
    width: int,
    height: int,
    timescale: int,
    duration: int,
    frame_ticks: int,
    avcc_bytes: bytes,
    sample_sizes: list[int],
    sync_samples_1idx: list[int],
    chunk_offset: int,
) -> bytes:
    tkhd = _full_box(
        b'tkhd', 0, 3,
        struct.pack('>IIIII8sHHHH', 0, 0, 1, 0, duration, b'\x00' * 8, 0, 0, 0, 0)
        + _IDENTITY_MATRIX
        + struct.pack('>II', width << 16, height << 16),
    )
    mdhd = _full_box(b'mdhd', 0, 0, struct.pack('>IIIIHH', 0, 0, timescale, duration, 0x55C4, 0))
    hdlr = _full_box(b'hdlr', 0, 0, struct.pack('>I4s12s', 0, b'vide', b'\x00' * 12) + b'VideoHandler\x00')
    vmhd = _full_box(b'vmhd', 0, 1, struct.pack('>HHHH', 0, 0, 0, 0))
    dref = _full_box(b'dref', 0, 0, struct.pack('>I', 1) + _full_box(b'url ', 0, 1, b''))
    dinf = _box(b'dinf', dref)

    avc1_header = (
        b'\x00' * 6
        + struct.pack('>H', 1)
        + b'\x00' * 16
        + struct.pack('>HHII', width, height, 0x00480000, 0x00480000)
        + struct.pack('>IH', 0, 1)
        + b'\x00' * 32
        + struct.pack('>HH', 0x0018, 0xFFFF)
    )
    avc1 = _box(b'avc1', avc1_header + _box(b'avcC', avcc_bytes))
    stsd = _full_box(b'stsd', 0, 0, struct.pack('>I', 1) + avc1)
    stts = _full_box(b'stts', 0, 0, struct.pack('>III', 1, len(sample_sizes), frame_ticks))
    stss = _full_box(b'stss', 0, 0, struct.pack(f'>I{len(sync_samples_1idx)}I', len(sync_samples_1idx), *sync_samples_1idx))
    stsc = _full_box(b'stsc', 0, 0, struct.pack('>IIII', 1, 1, len(sample_sizes), 1))
    stsz = _full_box(b'stsz', 0, 0, struct.pack(f'>II{len(sample_sizes)}I', 0, len(sample_sizes), *sample_sizes))
    stco = _full_box(b'stco', 0, 0, struct.pack('>II', 1, chunk_offset))

    stbl = _box(b'stbl', stsd + stts + stss + stsc + stsz + stco)
    minf = _box(b'minf', vmhd + dinf + stbl)
    mdia = _box(b'mdia', mdhd + hdlr + minf)
    return _box(b'trak', tkhd + mdia)


def _build_audio_trak(
    *,
    sample_rate: int,
    channels: int,
    duration: int,
    frame_ticks: int,
    esds_bytes: bytes,
    sample_sizes: list[int],
    chunk_offset: int,
) -> bytes:
    tkhd = _full_box(
        b'tkhd', 0, 3,
        struct.pack('>IIIII8sHHHH', 0, 0, 2, 0, duration, b'\x00' * 8, 0, 1, 0x0100, 0)
        + _IDENTITY_MATRIX
        + struct.pack('>II', 0, 0),
    )
    mdhd = _full_box(b'mdhd', 0, 0, struct.pack('>IIIIHH', 0, 0, sample_rate, duration, 0x55C4, 0))
    hdlr = _full_box(b'hdlr', 0, 0, struct.pack('>I4s12s', 0, b'soun', b'\x00' * 12) + b'SoundHandler\x00')
    smhd = _full_box(b'smhd', 0, 0, struct.pack('>HH', 0, 0))
    dref = _full_box(b'dref', 0, 0, struct.pack('>I', 1) + _full_box(b'url ', 0, 1, b''))
    dinf = _box(b'dinf', dref)

    mp4a_header = (
        b'\x00' * 6
        + struct.pack('>H', 1)
        + b'\x00' * 8
        + struct.pack('>HHHHI', channels, 16, 0, 0, sample_rate << 16)
    )
    mp4a = _box(b'mp4a', mp4a_header + _box(b'esds', esds_bytes))
    stsd = _full_box(b'stsd', 0, 0, struct.pack('>I', 1) + mp4a)
    stts = _full_box(b'stts', 0, 0, struct.pack('>III', 1, len(sample_sizes), frame_ticks))
    stsc = _full_box(b'stsc', 0, 0, struct.pack('>IIII', 1, 1, len(sample_sizes), 1))
    stsz = _full_box(b'stsz', 0, 0, struct.pack(f'>II{len(sample_sizes)}I', 0, len(sample_sizes), *sample_sizes))
    stco = _full_box(b'stco', 0, 0, struct.pack('>II', 1, chunk_offset))

    stbl = _box(b'stbl', stsd + stts + stsc + stsz + stco)
    minf = _box(b'minf', smhd + dinf + stbl)
    mdia = _box(b'mdia', mdhd + hdlr + minf)
    return _box(b'trak', tkhd + mdia)


def build_stitched_mp4(video_sequence: list[str], audio_sequence: list[str]) -> bytes:
    """Assemble a valid faststart H.264 + AAC MP4 in pure Python from bundled micro-atoms."""
    if len(video_sequence) != len(audio_sequence) or not video_sequence:
        raise ValueError('video_sequence and audio_sequence must be non-empty and equal length')
    manifest, blob = _load_media_atoms()
    avcc = bytes.fromhex(manifest['avcC_hex'])
    esds = bytes.fromhex(manifest['esds_hex'])
    width = int(manifest['width'])
    height = int(manifest['height'])
    timescale = int(manifest['timescale'])
    v_ticks = int(manifest['videoFrameTicks'])
    a_sr = int(manifest['audioSampleRate'])
    a_ch = int(manifest['audioChannels'])
    a_ticks = int(manifest['audioFrameTicks'])

    v_payload = bytearray()
    v_sizes: list[int] = []
    v_sync_1idx: list[int] = []
    for vid in video_sequence:
        atom = manifest['videoAtoms'][vid]
        for fm in atom['frames']:
            off, sz = int(fm['offset']), int(fm['size'])
            v_payload.extend(blob[off : off + sz])
            v_sizes.append(sz)
            if fm.get('sync'):
                v_sync_1idx.append(len(v_sizes))

    a_payload = bytearray()
    a_sizes: list[int] = []
    for aid in audio_sequence:
        atom = manifest['audioAtoms'][aid]
        for fm in atom['frames']:
            off, sz = int(fm['offset']), int(fm['size'])
            a_payload.extend(blob[off : off + sz])
            a_sizes.append(sz)

    v_duration = len(v_sizes) * v_ticks
    a_duration = len(a_sizes) * a_ticks
    movie_duration = max(v_duration, a_duration)

    ftyp = _box(b'ftyp', b'isom' + struct.pack('>I', 0x200) + b'isomiso2avc1mp41')
    mvhd = _full_box(
        b'mvhd', 0, 0,
        struct.pack('>IIIIIIH10s', 0, 0, timescale, movie_duration, 0x00010000, 0x0100, 0, b'\x00' * 10)
        + _IDENTITY_MATRIX
        + b'\x00' * 24
        + struct.pack('>I', 3),
    )

    def make_moov(v_off: int, a_off: int) -> bytes:
        v_trak = _build_video_trak(
            width=width, height=height, timescale=timescale, duration=v_duration,
            frame_ticks=v_ticks, avcc_bytes=avcc, sample_sizes=v_sizes,
            sync_samples_1idx=v_sync_1idx or [1], chunk_offset=v_off,
        )
        a_trak = _build_audio_trak(
            sample_rate=a_sr, channels=a_ch, duration=a_duration,
            frame_ticks=a_ticks, esds_bytes=esds, sample_sizes=a_sizes,
            chunk_offset=a_off,
        )
        return _box(b'moov', mvhd + v_trak + a_trak)

    # First pass computes exact moov length; second pass patches real mdat chunk offsets
    moov_size = len(make_moov(0, 0))
    v_offset = len(ftyp) + moov_size + 8
    a_offset = v_offset + len(v_payload)
    moov = make_moov(v_offset, a_offset)
    assert len(moov) == moov_size
    mdat = _box(b'mdat', bytes(v_payload) + bytes(a_payload))
    return ftyp + moov + mdat


def generate_video_av_sync_oracle(seed: int, *, use_ffmpeg_watermark: bool = False, transition=False) -> dict[str, Any]:
    """Generate a dynamic 4-second H.264+AAC MP4 testing visual order + audio-video sync."""
    rng = random.Random(int(seed))
    manifest, _ = _load_media_atoms()
    all_visuals = list(manifest['videoAtoms'].keys())
    # Pick 4 distinct visuals in random order
    seq = rng.sample(all_visuals, 4)
    hi_idx, lo_idx = rng.sample(range(4), 2)
    audio_seq = ['silence'] * 4
    audio_seq[hi_idx] = 'high_beep'
    audio_seq[lo_idx] = 'low_beep'

    mp4_bytes = build_stitched_mp4(seq, audio_seq)

    # Optional enhancement when explicitly requested and ffmpeg is installed
    enhanced = False
    if use_ffmpeg_watermark:
        ffmpeg = shutil.which('ffmpeg')
        if ffmpeg:
            try:
                with tempfile.TemporaryDirectory(prefix='ab-vid-') as td:
                    src_p = Path(td) / 'in.mp4'
                    dst_p = Path(td) / 'out.mp4'
                    src_p.write_bytes(mp4_bytes)
                    # Add a tiny corner box per seed without altering audio
                    x_pos = 8 + (int(seed) % 20)
                    cmd = [
                        ffmpeg, '-y', '-loglevel', 'error', '-i', str(src_p),
                        '-vf', f'drawbox=x={x_pos}:y=8:w=6:h=6:color=black@0.4:t=fill',
                        '-c:v', 'libx264', '-profile:v', 'baseline', '-pix_fmt', 'yuv420p',
                        '-c:a', 'copy', '-movflags', '+faststart', str(dst_p),
                    ]
                    subprocess.run(cmd, check=True, timeout=10)
                    mp4_bytes = dst_p.read_bytes()
                    enhanced = True
            except Exception:
                enhanced = False

    expected = {
        'sequence': seq,
        'high_beep_on': seq[hi_idx],
        'low_beep_on': seq[lo_idx],
    }
    allowed_labels = ', '.join(sorted(seq))
    prompt = (
        'Watch and listen to this 4-second video. It displays 4 colored geometric shapes in sequence '
        f'(chosen from: {allowed_labels}), each lasting about 1 second. '
        'During exactly ONE shape you will hear crisp high-pitched chimes ("high_beep_on"), '
        'and during a DIFFERENT shape you will hear a deep low-pitched tone ("low_beep_on"); '
        'the other two shapes are silent. '
        'Return ONLY a strict JSON object with no extra text: '
        '{"sequence": ["color_shape", ...], "high_beep_on": "color_shape", "low_beep_on": "color_shape"}'
    )
    if transition:
        expected['silent_between']=abs(hi_idx-lo_idx)-1
        prompt=prompt.rsplit('}',1)[0]+', "silent_between": N}. Count the silent scenes strictly between the two audible scenes.'
    return {
        'id': 'video_av_sync',
        'kind': 'video',
        'seed': int(seed),
        'mimeType': 'video/mp4',
        'filename': 'probe_video_sync.mp4',
        'bytes': mp4_bytes,
        'sizeBytes': len(mp4_bytes),
        'b64': base64.b64encode(mp4_bytes).decode('ascii'),
        'sha256': hashlib.sha256(mp4_bytes).hexdigest()[:16],
        'prompt': prompt,
        'expected': expected,
        'meta': {
            'durationSec': round(4 * manifest['atomDurationTicks'] / manifest['timescale'], 2),
            'videoCodec': 'avc1',
            'audioCodec': 'mp4a',
            'ffmpegEnhanced': enhanced,
            'randomGuessRate': round(1.0 / (24 * 4 * 3), 4),
        },
    }


def grade_video_av_sync(text: str, expected: dict[str, Any]) -> dict[str, Any]:
    """Four-state grader: native_pass (av_sync), pipeline_suspect (visual only), capability_fail."""
    obj = extract_json_object(text)
    if not obj:
        return {
            'status': 'capability_fail',
            'passed': False,
            'visualPassed': False,
            'avSyncPassed': False,
            'parsed': None,
            'detail': '未返回有效 JSON（无视频感知或拒答）',
        }
    seq_raw = obj.get('sequence')
    seq_norm = [_norm_atom_name(x) for x in seq_raw] if isinstance(seq_raw, list) else []
    vis_ok = seq_norm == list(expected['sequence'])
    hi_ok = _norm_atom_name(obj.get('high_beep_on')) == expected['high_beep_on']
    lo_ok = _norm_atom_name(obj.get('low_beep_on')) == expected['low_beep_on']
    sync_ok = hi_ok and lo_ok
    if 'silent_between' in expected:
        sync_ok=sync_ok and type(obj.get('silent_between')) is int and obj['silent_between']==expected['silent_between']

    if vis_ok and sync_ok:
        return {
            'status': 'native_pass',
            'passed': True,
            'visualPassed': True,
            'avSyncPassed': True,
            'parsed': obj,
            'detail': '4 段画面时序与高低音同步点全部命中（原生音画同步通过）',
        }
    if vis_ok and not sync_ok:
        return {
            'status': 'pipeline_suspect',
            'passed': False,
            'visualPassed': True,
            'avSyncPassed': False,
            'parsed': obj,
            'detail': '画面时序全部正确，但音画同步点未命中（需排除音频未送达与预处理差异）',
        }
    return {
        'status': 'capability_fail',
        'passed': False,
        'visualPassed': False,
        'avSyncPassed': False,
        'parsed': obj,
        'detail': '视频画面时序未命中（无视频感知或网关静默丢弃视频载荷）',
    }


# ---------------------------------------------------------------------------
# M4: Visual PDF Oracle (minimal valid PDF 1.4, text code + vector-only shapes)
# ---------------------------------------------------------------------------
_PDF_COLORS = (
    ('red', (0.86, 0.15, 0.15)),
    ('blue', (0.14, 0.39, 0.92)),
    ('green', (0.09, 0.64, 0.29)),
)
_PDF_SHAPES = ('circle', 'square', 'triangle')
_CODE_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'


def _pdf_vector_shape(shape: str, cx: float, cy: float, r: float, rgb: tuple[float, float, float]) -> str:
    cr, cg, cb = rgb
    lines = [f'{cr:.3f} {cg:.3f} {cb:.3f} rg 0.10 0.10 0.12 RG 1.5 w']
    if shape == 'square':
        lines.append(f'{cx - r:.2f} {cy - r:.2f} {2 * r:.2f} {2 * r:.2f} re B')
    elif shape == 'triangle':
        lines.append(
            f'{cx:.2f} {cy + r:.2f} m '
            f'{cx - r:.2f} {cy - r:.2f} l '
            f'{cx + r:.2f} {cy - r:.2f} l h B'
        )
    elif shape == 'circle':
        # 4 cubic Bezier segments approximating a circle (k = 0.55228475)
        k = r * 0.55228475
        lines.append(
            f'{cx + r:.2f} {cy:.2f} m '
            f'{cx + r:.2f} {cy + k:.2f} {cx + k:.2f} {cy + r:.2f} {cx:.2f} {cy + r:.2f} c '
            f'{cx - k:.2f} {cy + r:.2f} {cx - r:.2f} {cy + k:.2f} {cx - r:.2f} {cy:.2f} c '
            f'{cx - r:.2f} {cy - k:.2f} {cx - k:.2f} {cy - r:.2f} {cx:.2f} {cy - r:.2f} c '
            f'{cx + k:.2f} {cy - r:.2f} {cx + r:.2f} {cy - k:.2f} {cx + r:.2f} {cy:.2f} c h B'
        )
    return '\n'.join(lines)


def _assemble_pdf14(content_stream: bytes, second: bytes | None=None) -> bytes:
    """Build a minimal spec-valid PDF 1.4 with exact xref offsets."""
    objs = [
        b'1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n',
        b'2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n',
        b'3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 420 280] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n',
        b'4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n',
        (
            f'5 0 obj\n<< /Length {len(content_stream)} >>\nstream\n'.encode('ascii')
            + content_stream
            + b'\nendstream\nendobj\n'
        ),
    ]
    if second is not None:
        objs[1]=b'2 0 obj\n<< /Type /Pages /Kids [3 0 R 6 0 R] /Count 2 >>\nendobj\n'
        objs.append(objs[2].replace(b'3 0 obj',b'6 0 obj').replace(b'/Contents 5 0 R',b'/Contents 7 0 R'))
        objs.append(f'7 0 obj\n<< /Length {len(second)} >>\nstream\n'.encode('ascii')+second+b'\nendstream\nendobj\n')
    out = bytearray(b'%PDF-1.4\n%\xe2\xe3\xcf\xd3\n')
    offsets = [0]
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f'xref\n0 {len(offsets)}\n'.encode('ascii'))
    out.extend(b'0000000000 65535 f \n')
    for off in offsets[1:]:
        out.extend(f'{off:010d} 00000 n \n'.encode('ascii'))
    out.extend(
        f'trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n'.encode('ascii')
    )
    return bytes(out)


def generate_visual_pdf_oracle(seed: int, *, multipage=False) -> dict[str, Any]:
    """Generate a 1-page valid PDF 1.4 with text code + vector-only colored shapes."""
    rng = random.Random(int(seed))
    code = ''.join(rng.choice(_CODE_ALPHABET) for _ in range(4))
    color_name, rgb = rng.choice(_PDF_COLORS)
    shape = rng.choice(_PDF_SHAPES)
    count = rng.randint(2, 5)

    # IMPORTANT: Text layer contains ONLY the verification code, ZERO color or shape words!
    ops = [
        'q',
        '0.08 0.08 0.10 rg',
        'BT /F1 20 Tf 36 225 Td (ID: ' + code + ') Tj ET',
    ]
    spacing = 340.0 / count
    r = min(28.0, spacing * 0.34)
    for idx in range(count):
        cx = 40.0 + spacing * (idx + 0.5)
        cy = 115.0
        ops.append(_pdf_vector_shape(shape, cx, cy, r, rgb))
    ops.append('Q')

    content_bytes = ('\n'.join(ops)).encode('ascii')
    pdf_bytes = _assemble_pdf14(content_bytes)
    expected = {'code': code, 'color': color_name, 'shape': shape, 'count': count}
    prompt = (
        'Inspect this 1-page PDF visually. '
        '1) Read the 4-character alphanumeric ID printed at the top. '
        '2) Inspect the row of identical colored geometric shapes drawn below it: identify their color '
        '(red/blue/green), shape (circle/square/triangle), and exact count. '
        'Return ONLY a strict JSON object with no extra text: '
        '{"code": "...", "color": "...", "shape": "...", "count": N}'
    )
    if multipage:
        # Page 2 contains two shapes; match page 1 by fill, NOT by location or text.
        other_rgb=next(c for name,c in _PDF_COLORS if name!=color_name)
        left=rng.choice([True,False])
        page2='\n'.join(['q',_pdf_vector_shape(shape,100,140,38,rgb if left else other_rgb),
                         _pdf_vector_shape(shape,320,140,38,other_rgb if left else rgb),'Q']).encode('ascii')
        pdf_bytes=_assemble_pdf14(content_bytes,page2)
        expected['same_side']='left' if left else 'right'
        prompt=prompt.replace('1-page PDF visually','2-page PDF visually. On page 1').rsplit('}',1)[0]+', "same_side":"left" or "right"}. On page 2 which side matches the page-1 fill color?'
    return {
        'id': 'pdf',
        'kind': 'pdf',
        'seed': int(seed),
        'mimeType': 'application/pdf',
        'filename': 'probe_doc.pdf',
        'bytes': pdf_bytes,
        'sizeBytes': len(pdf_bytes),
        'b64': base64.b64encode(pdf_bytes).decode('ascii'),
        'sha256': hashlib.sha256(pdf_bytes).hexdigest()[:16],
        'prompt': prompt,
        'expected': expected,
        'meta': {'pages': 2 if multipage else 1, 'randomGuessRate': round(1.0 / (32**4 * 3 * 3 * 4), 8)},
    }


def grade_visual_pdf(text: str, expected: dict[str, Any]) -> dict[str, Any]:
    obj = extract_json_object(text)
    if not obj:
        return {'status': 'capability_fail', 'passed': False, 'parsed': None, 'detail': '未返回有效 JSON'}
    code_ok = str(obj.get('code') or '').strip().upper() == str(expected['code']).upper()
    color_ok = _norm_color(obj.get('color')) == expected['color']
    shape_ok = _norm_shape(obj.get('shape')) == expected['shape']
    cnt = obj.get('count')
    cnt_ok = type(cnt) is int and cnt==expected['count']
    if 'same_side' in expected:
        cnt_ok=cnt_ok and _norm_str(obj.get('same_side'))==expected['same_side']
    visual_ok = color_ok and shape_ok and cnt_ok

    if code_ok and visual_ok:
        return {'status': 'native_pass', 'passed': True, 'parsed': obj, 'detail': '文本验证码与纯矢量图形均精确命中（原生视觉 PDF）'}
    if code_ok and not visual_ok:
        return {
            'status': 'pipeline_suspect',
            'passed': False,
            'parsed': obj,
            'detail': '仅读出文本层验证码、矢量图形未命中，需复核视觉承载和预处理',
        }
    return {'status': 'capability_fail', 'passed': False, 'parsed': obj, 'detail': 'PDF 文本与矢量视觉均未命中'}


def generate_oracle(kind: str, seed: int, **kwargs: Any) -> dict[str, Any]:
    k = str(kind or '').strip().lower()
    if k == 'image':
        return generate_image_spatial_oracle(seed, **kwargs)
    if k in ('audio', 'audio_composite'):
        return generate_audio_acoustic_oracle(seed, composite=(k == 'audio_composite' or bool(kwargs.get('composite'))),rhythm=kwargs.get('rhythm',False))
    if k in ('video', 'video_av_sync'):
        return generate_video_av_sync_oracle(seed, **kwargs)
    if k == 'pdf':
        return generate_visual_pdf_oracle(seed,**kwargs)
    raise ValueError(f'Unknown media oracle kind: {kind}')


def grade_oracle(kind: str, text: str, expected: dict[str, Any]) -> dict[str, Any]:
    k = str(kind or '').strip().lower()
    if k == 'image':
        return grade_image_spatial(text, expected)
    if k in ('audio', 'audio_composite'):
        return grade_audio_acoustic(text, expected)
    if k in ('video', 'video_av_sync'):
        return grade_video_av_sync(text, expected)
    if k == 'pdf':
        return grade_visual_pdf(text, expected)
    raise ValueError(f'Unknown media oracle kind: {kind}')


ASSETS_DIR = Path(__file__).resolve().parent / 'assets'
BLACKHOLE_ICO_PATH = ASSETS_DIR / 'blackhole.ico'
BLACKHOLE_PNG_PATH = Path(__file__).resolve().parents[1] / 'web' / 'blackhole-gargantua.png'


@lru_cache(maxsize=1)
def render_blackhole_ico_bytes() -> bytes:
    """Return studio-grade Gargantua RGBA Black Hole .ico (prebuilt multi-size asset, PNG fallback, PIL fallback)."""
    if BLACKHOLE_ICO_PATH.is_file():
        raw = BLACKHOLE_ICO_PATH.read_bytes()
        if len(raw) >= 22:
            reserved, kind, count = struct.unpack_from('<HHH', raw, 0)
            if reserved == 0 and kind == 1 and count >= 6:
                return raw

    if BLACKHOLE_PNG_PATH.is_file():
        img = Image.open(BLACKHOLE_PNG_PATH).convert('RGBA').resize((256, 256), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(
            buf,
            format='ICO',
            sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
        )
        return buf.getvalue()

    # Procedural PIL fallback if bundled icon assets are missing in a minimal test tree
    s = 512
    cx = cy = s / 2.0

    # Helper to draw a smoothly tapered curved plasma ribbon (never blunt cut-off arcs)
    def draw_tapered_arc(
        layer: Image.Image,
        rx: float,
        ry: float,
        a0_deg: float,
        a1_deg: float,
        max_w: float,
        color: tuple[int, int, int, int],
        *,
        steps: int = 72,
        y_off: float = 0.0,
    ) -> None:
        d = ImageDraw.Draw(layer)
        for i in range(steps):
            t = i / max(1, steps - 1)
            # Smooth sin taper at both ends so tips fade gracefully to zero width
            w = max(1.0, max_w * (math.sin(math.pi * t) ** 0.75))
            ang = math.radians(a0_deg + (a1_deg - a0_deg) * t)
            px = cx + math.cos(ang) * rx
            py = cy + y_off + math.sin(ang) * ry
            r = w * 0.5
            alpha = int(color[3] * (0.28 + 0.72 * math.sin(math.pi * t)))
            d.ellipse((px - r, py - r, px + r, py + r), fill=(color[0], color[1], color[2], alpha))

    # 1. Soft circular cosmic ambient halo (stays strictly inside r < 200 so edges never clip!)
    halo = Image.new('RGBA', (s, s), (0, 0, 0, 0))
    hd = ImageDraw.Draw(halo)
    hd.ellipse((78, 78, s - 78, s - 78), fill=(18, 24, 46, 200))
    hd.ellipse((116, 116, s - 116, s - 116), fill=(110, 48, 20, 165))
    hd.ellipse((54, 184, s - 54, s - 184), fill=(255, 132, 38, 175))
    halo = halo.filter(ImageFilter.GaussianBlur(radius=30))

    # 2. Back Einstein-lensing gravitational ring (top & bottom warped accretion halo)
    lensing = Image.new('RGBA', (s, s), (0, 0, 0, 0))
    ld = ImageDraw.Draw(lensing)
    ld.ellipse((128, 102, s - 128, s - 122), outline=(255, 148, 52, 235), width=28)
    ld.ellipse((136, 110, s - 136, s - 130), outline=(255, 224, 158, 245), width=14)
    ld.ellipse((132, 134, s - 132, s - 104), outline=(240, 114, 34, 210), width=22)
    ld.ellipse((142, 142, s - 142, s - 112), outline=(255, 200, 128, 220), width=10)
    # Subtle relativistic blue-white Doppler shimmer on the left edge
    draw_tapered_arc(lensing, 134, 138, 130, 235, 22, (135, 218, 255, 180))
    lensing_glow = lensing.filter(ImageFilter.GaussianBlur(radius=10))
    lensing_sharp = lensing.filter(ImageFilter.GaussianBlur(radius=2.2))

    # 3. Back half of the wide equatorial accretion disk
    disk_back = Image.new('RGBA', (s, s), (0, 0, 0, 0))
    draw_tapered_arc(disk_back, 212, 56, 182, 358, 34, (235, 96, 24, 225))
    draw_tapered_arc(disk_back, 194, 46, 184, 356, 24, (255, 176, 68, 240))
    draw_tapered_arc(disk_back, 174, 38, 188, 352, 14, (255, 242, 206, 250))
    disk_back_glow = disk_back.filter(ImageFilter.GaussianBlur(radius=8))

    # 4. Event horizon shadow sphere + razor-sharp photon ring
    core = Image.new('RGBA', (s, s), (0, 0, 0, 0))
    cd = ImageDraw.Draw(core)
    r_outer = 114
    cd.ellipse((cx - r_outer, cy - r_outer, cx + r_outer, cy + r_outer), fill=(6, 7, 13, 255))
    # Bright inner photon ring hugging the black sphere
    r_pr = 110
    cd.ellipse((cx - r_pr, cy - r_pr, cx + r_pr, cy + r_pr), outline=(255, 222, 154, 250), width=8)
    r_bh = 104
    cd.ellipse((cx - r_bh, cy - r_bh, cx + r_bh, cy + r_bh), fill=(3, 4, 9, 255))
    core_soft = core.filter(ImageFilter.GaussianBlur(radius=1.2))

    # 5. Front half of the incandescent accretion disk slicing across the black hole!
    disk_front = Image.new('RGBA', (s, s), (0, 0, 0, 0))
    draw_tapered_arc(disk_front, 218, 56, 4, 176, 38, (240, 104, 24, 240), y_off=4)
    draw_tapered_arc(disk_front, 202, 48, 8, 172, 24, (255, 184, 72, 255), y_off=4)
    draw_tapered_arc(disk_front, 186, 40, 14, 166, 13, (255, 248, 226, 255), y_off=4)
    # Kinetic swirling plasma vortex wisps (curved tapered highlights)
    draw_tapered_arc(disk_front, 168, 84, 205, 320, 10, (148, 224, 255, 175), y_off=-8)
    draw_tapered_arc(disk_front, 166, 84, 28, 142, 10, (255, 208, 128, 190), y_off=10)
    disk_front_glow = disk_front.filter(ImageFilter.GaussianBlur(radius=7))
    disk_front_crisp = disk_front.filter(ImageFilter.GaussianBlur(radius=1.2))

    # Compose in physical front-to-back order
    canvas = Image.alpha_composite(halo, lensing_glow)
    canvas = Image.alpha_composite(canvas, disk_back_glow)
    canvas = Image.alpha_composite(canvas, lensing_sharp)
    canvas = Image.alpha_composite(canvas, core_soft)
    canvas = Image.alpha_composite(canvas, disk_front_glow)
    canvas = Image.alpha_composite(canvas, disk_front_crisp)

    # Rotate for iconic Interstellar-style diagonal tilt (completely inside safe circular margin!)
    canvas = canvas.rotate(18, resample=Image.Resampling.BICUBIC, expand=False)
    # Enforce silky circular outer fade mask so alpha reaches 0 cleanly before the 512x512 border
    mask = Image.new('L', (s, s), 0)
    md = ImageDraw.Draw(mask)
    md.ellipse((24, 24, s - 24, s - 24), fill=255)
    mask = mask.filter(ImageFilter.GaussianBlur(radius=18))
    r_ch, g_ch, b_ch, a_ch = canvas.split()
    from PIL import ImageChops
    clean_a = ImageChops.multiply(a_ch, mask)
    canvas = Image.merge('RGBA', (r_ch, g_ch, b_ch, clean_a))

    img256 = canvas.resize((256, 256), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img256.save(
        buf,
        format='ICO',
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    return buf.getvalue()
