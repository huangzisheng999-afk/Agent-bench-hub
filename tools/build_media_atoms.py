"""Generate tiny, self-authored, royalty-free H.264 + AAC media atoms for zero-dependency MP4 stitching.

Run once during development when `ffmpeg` is installed on the host.
The resulting `app/data/media_atoms/{manifest.json,atoms.bin,NOTICE.txt}` bundle is < 60 KB
and lets `app/media_oracles.py` dynamically assemble standards-compliant `avc1` + `mp4a` MP4
files at runtime with pure Python stdlib (zero runtime `ffmpeg` dependency).
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import wave

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / 'app' / 'data' / 'media_atoms'

WIDTH = 160
HEIGHT = 160
TIMESCALE = 16000
VIDEO_FRAMES_PER_ATOM = 4
VIDEO_FRAME_TICKS = 4096  # 4 * 4096 = 16384 ticks = 1.024 s (exact match with 16 AAC frames)
AUDIO_SAMPLE_RATE = 16000
AUDIO_FRAMES_PER_ATOM = 16
AUDIO_FRAME_TICKS = 1024  # 16 * 1024 = 16384 ticks = 1.024 s
ATOM_DURATION_TICKS = VIDEO_FRAMES_PER_ATOM * VIDEO_FRAME_TICKS

VISUAL_SPECS = (
    ('red_circle', 'red', 'circle', (220, 38, 38)),
    ('blue_square', 'blue', 'square', (37, 99, 235)),
    ('green_triangle', 'green', 'triangle', (22, 163, 74)),
    ('yellow_star', 'yellow', 'star', (234, 179, 8)),
    ('purple_diamond', 'purple', 'diamond', (147, 51, 234)),
)


def _draw_shape_frame(shape: str, rgb: tuple[int, int, int]) -> Image.Image:
    img = Image.new('RGB', (WIDTH, HEIGHT), (248, 250, 252))
    draw = ImageDraw.Draw(img)
    cx, cy = WIDTH // 2, HEIGHT // 2
    r = 50
    outline = (24, 24, 27)
    if shape == 'circle':
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=rgb, outline=outline, width=3)
    elif shape == 'square':
        s = 46
        draw.rectangle((cx - s, cy - s, cx + s, cy + s), fill=rgb, outline=outline, width=3)
    elif shape == 'triangle':
        pts = [(cx, cy - 52), (cx - 52, cy + 42), (cx + 52, cy + 42)]
        draw.polygon(pts, fill=rgb, outline=outline)
        draw.line(pts + [pts[0]], fill=outline, width=3)
    elif shape == 'star':
        pts = []
        for i in range(10):
            ang = math.radians(-90 + i * 36)
            rad = 54 if i % 2 == 0 else 23
            pts.append((cx + math.cos(ang) * rad, cy + math.sin(ang) * rad))
        draw.polygon(pts, fill=rgb, outline=outline)
        draw.line(pts + [pts[0]], fill=outline, width=3)
    elif shape == 'diamond':
        pts = [(cx, cy - 54), (cx + 50, cy), (cx, cy + 54), (cx - 50, cy)]
        draw.polygon(pts, fill=rgb, outline=outline)
        draw.line(pts + [pts[0]], fill=outline, width=3)
    else:
        raise ValueError(f'Unknown shape: {shape}')
    return img


def _write_audio_wav(path: Path, kind: str) -> None:
    total_samples = AUDIO_FRAMES_PER_ATOM * AUDIO_FRAME_TICKS  # 16384 samples = 1.024s
    samples = bytearray()
    for i in range(total_samples):
        t = i / AUDIO_SAMPLE_RATE
        val = 0.0
        if kind == 'silence':
            val = 0.0
        elif kind == 'high_beep':
            # Two crisp harmonic high chimes (C6 = 1046.5 Hz + 2nd/3rd harmonics)
            for start, end in ((0.14, 0.40), (0.54, 0.80)):
                if start <= t <= end:
                    u = (t - start) / (end - start)
                    env = min(1.0, u / 0.08) * math.exp(-2.2 * u) * min(1.0, (1.0 - u) / 0.12)
                    sig = (
                        0.68 * math.sin(2.0 * math.pi * 1046.5 * t)
                        + 0.24 * math.sin(2.0 * math.pi * 2093.0 * t)
                        + 0.08 * math.sin(2.0 * math.pi * 3139.5 * t)
                    )
                    val += 0.78 * env * sig
        elif kind == 'low_beep':
            # One warm deep low horn pulse (G3 = 196 Hz + rich harmonics)
            start, end = 0.16, 0.84
            if start <= t <= end:
                u = (t - start) / (end - start)
                env = min(1.0, u / 0.08) * min(1.0, (1.0 - u) / 0.12)
                sig = (
                    0.62 * math.sin(2.0 * math.pi * 196.0 * t)
                    + 0.26 * math.sin(2.0 * math.pi * 392.0 * t)
                    + 0.12 * math.sin(2.0 * math.pi * 588.0 * t)
                )
                val += 0.80 * env * sig
        else:
            raise ValueError(f'Unknown audio kind: {kind}')
        pcm = max(-32767, min(32767, int(round(val * 32767.0))))
        samples.extend(struct.pack('<h', pcm))

    with wave.open(str(path), 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(AUDIO_SAMPLE_RATE)
        wf.writeframes(bytes(samples))


def _iter_boxes(buf: bytes, start: int = 0, end: int | None = None):
    pos = start
    limit = len(buf) if end is None else end
    while pos + 8 <= limit:
        size, btype = struct.unpack_from('>I4s', buf, pos)
        hdr = 8
        if size == 1:
            size = struct.unpack_from('>Q', buf, pos + 8)[0]
            hdr = 16
        elif size == 0:
            size = limit - pos
        if size < hdr or pos + size > limit:
            break
        yield btype.decode('latin1'), pos + hdr, pos + size
        pos += size


def _find_box(buf: bytes, path: tuple[str, ...], start: int = 0, end: int | None = None) -> tuple[int, int]:
    cur_s, cur_e = start, len(buf) if end is None else end
    for name in path:
        found = None
        for btype, s, e in _iter_boxes(buf, cur_s, cur_e):
            if btype == name:
                found = (s, e)
                break
        if found is None:
            raise RuntimeError(f'MP4 box not found: {path} (missing {name})')
        cur_s, cur_e = found
    return cur_s, cur_e


def _extract_single_track(mp4_bytes: bytes, *, is_video: bool) -> dict:
    stbl_s, stbl_e = _find_box(mp4_bytes, ('moov', 'trak', 'mdia', 'minf', 'stbl'))

    # Sample sizes (stsz)
    stsz_s, _ = _find_box(mp4_bytes, ('stsz',), stbl_s, stbl_e)
    sample_size, sample_count = struct.unpack_from('>II', mp4_bytes, stsz_s + 4)
    if sample_size > 0:
        sizes = [sample_size] * sample_count
    else:
        sizes = list(struct.unpack_from(f'>{sample_count}I', mp4_bytes, stsz_s + 12))

    # Chunk offsets (stco)
    stco_s, _ = _find_box(mp4_bytes, ('stco',), stbl_s, stbl_e)
    co_count = struct.unpack_from('>I', mp4_bytes, stco_s + 4)[0]
    chunk_offsets = list(struct.unpack_from(f'>{co_count}I', mp4_bytes, stco_s + 8))

    # Sample-to-chunk (stsc)
    stsc_s, _ = _find_box(mp4_bytes, ('stsc',), stbl_s, stbl_e)
    sc_count = struct.unpack_from('>I', mp4_bytes, stsc_s + 4)[0]
    sc_entries = [
        struct.unpack_from('>III', mp4_bytes, stsc_s + 8 + i * 12)
        for i in range(sc_count)
    ]

    # Map samples to exact byte slices
    samples: list[bytes] = []
    sample_idx = 0
    for chunk_idx_0, offset in enumerate(chunk_offsets):
        chunk_num = chunk_idx_0 + 1
        spc = sc_entries[0][1]
        for first_chunk, samples_per_chunk, _ in sc_entries:
            if chunk_num >= first_chunk:
                spc = samples_per_chunk
        cur_off = offset
        for _ in range(spc):
            if sample_idx >= len(sizes):
                break
            sz = sizes[sample_idx]
            samples.append(mp4_bytes[cur_off : cur_off + sz])
            cur_off += sz
            sample_idx += 1

    # Sync samples (stss) for video
    sync_indices = [0]
    if is_video:
        try:
            stss_s, _ = _find_box(mp4_bytes, ('stss',), stbl_s, stbl_e)
            ss_count = struct.unpack_from('>I', mp4_bytes, stss_s + 4)[0]
            sync_indices = [x - 1 for x in struct.unpack_from(f'>{ss_count}I', mp4_bytes, stss_s + 8)]
        except RuntimeError:
            sync_indices = list(range(len(samples)))

    # Codec config inside stsd
    stsd_s, stsd_e = _find_box(mp4_bytes, ('stsd',), stbl_s, stbl_e)
    entry_start = stsd_s + 8  # version/flags(4) + entry_count(4)
    entry_size, entry_type = struct.unpack_from('>I4s', mp4_bytes, entry_start)
    entry_end = entry_start + entry_size
    if is_video:
        assert entry_type == b'avc1', f'Expected avc1, got {entry_type!r}'
        avcc_s, avcc_e = _find_box(mp4_bytes, ('avcC',), entry_start + 86, entry_end)
        codec_config = mp4_bytes[avcc_s:avcc_e]
    else:
        assert entry_type == b'mp4a', f'Expected mp4a, got {entry_type!r}'
        esds_s, esds_e = _find_box(mp4_bytes, ('esds',), entry_start + 36, entry_end)
        codec_config = mp4_bytes[esds_s:esds_e]

    return {
        'codec_config': codec_config,
        'samples': samples,
        'sync_indices': sync_indices,
    }


def main() -> None:
    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg:
        raise SystemExit('ffmpeg is required to rebuild media atoms')

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    blob = bytearray()
    manifest: dict = {
        'schema': 'agent-bench-media-atoms-v1',
        'width': WIDTH,
        'height': HEIGHT,
        'timescale': TIMESCALE,
        'atomDurationTicks': ATOM_DURATION_TICKS,
        'videoFrameTicks': VIDEO_FRAME_TICKS,
        'audioSampleRate': AUDIO_SAMPLE_RATE,
        'audioChannels': 1,
        'audioFrameTicks': AUDIO_FRAME_TICKS,
        'avcC_hex': '',
        'esds_hex': '',
        'videoAtoms': {},
        'audioAtoms': {},
    }

    with tempfile.TemporaryDirectory(prefix='ab-atoms-') as tmp:
        tmp_path = Path(tmp)
        avcc_ref: bytes | None = None
        for atom_id, color, shape, rgb in VISUAL_SPECS:
            png_path = tmp_path / f'{atom_id}.png'
            mp4_path = tmp_path / f'{atom_id}.mp4'
            _draw_shape_frame(shape, rgb).save(png_path)
            cmd = [
                ffmpeg, '-y', '-loglevel', 'error',
                '-loop', '1', '-i', str(png_path),
                '-frames:v', str(VIDEO_FRAMES_PER_ATOM),
                '-r', '4',
                '-c:v', 'libx264',
                '-profile:v', 'baseline',
                '-level', '3.0',
                '-pix_fmt', 'yuv420p',
                '-g', str(VIDEO_FRAMES_PER_ATOM),
                '-keyint_min', str(VIDEO_FRAMES_PER_ATOM),
                '-bf', '0',
                '-crf', '26',
                '-tune', 'stillimage',
                '-x264-params', 'scenecut=0:ref=1:cabac=0:bframes=0:deblock=0',
                '-movflags', '+faststart',
                str(mp4_path),
            ]
            subprocess.run(cmd, check=True)
            info = _extract_single_track(mp4_path.read_bytes(), is_video=True)
            if avcc_ref is None:
                avcc_ref = info['codec_config']
                manifest['avcC_hex'] = avcc_ref.hex()
            elif info['codec_config'] != avcc_ref:
                raise RuntimeError(f'avcC mismatch on {atom_id}: {info["codec_config"].hex()} != {avcc_ref.hex()}')

            frames = info['samples'][:VIDEO_FRAMES_PER_ATOM]
            assert len(frames) == VIDEO_FRAMES_PER_ATOM
            frame_meta = []
            for idx, sample in enumerate(frames):
                off = len(blob)
                blob.extend(sample)
                frame_meta.append({
                    'offset': off,
                    'size': len(sample),
                    'sync': idx in info['sync_indices'],
                })
            manifest['videoAtoms'][atom_id] = {
                'id': atom_id,
                'color': color,
                'shape': shape,
                'frames': frame_meta,
            }

        esds_ref: bytes | None = None
        for kind in ('silence', 'high_beep', 'low_beep'):
            wav_path = tmp_path / f'{kind}.wav'
            m4a_path = tmp_path / f'{kind}.m4a'
            _write_audio_wav(wav_path, kind)
            cmd = [
                ffmpeg, '-y', '-loglevel', 'error',
                '-i', str(wav_path),
                '-c:a', 'aac',
                '-profile:a', 'aac_low',
                '-ar', str(AUDIO_SAMPLE_RATE),
                '-ac', '1',
                '-b:a', '24k',
                '-movflags', '+faststart',
                str(m4a_path),
            ]
            subprocess.run(cmd, check=True)
            info = _extract_single_track(m4a_path.read_bytes(), is_video=False)
            if esds_ref is None:
                esds_ref = info['codec_config']
                manifest['esds_hex'] = esds_ref.hex()
            elif info['codec_config'] != esds_ref:
                # Normalize bitrate fields inside esds if needed; AudioSpecificConfig must match
                manifest['esds_hex'] = esds_ref.hex()

            # Drop AAC encoder priming frame (frame 0) if ffmpeg emitted >16 frames, then take exact 16 frames
            raw_frames = info['samples']
            if len(raw_frames) > AUDIO_FRAMES_PER_ATOM:
                frames = raw_frames[1 : 1 + AUDIO_FRAMES_PER_ATOM]
            else:
                frames = list(raw_frames)
                while len(frames) < AUDIO_FRAMES_PER_ATOM:
                    frames.append(raw_frames[-1])
            frame_meta = []
            for sample in frames:
                off = len(blob)
                blob.extend(sample)
                frame_meta.append({'offset': off, 'size': len(sample)})
            manifest['audioAtoms'][kind] = {
                'id': kind,
                'frames': frame_meta,
            }

    (OUT_DIR / 'atoms.bin').write_bytes(bytes(blob))
    (OUT_DIR / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    (OUT_DIR / 'NOTICE.txt').write_text(
        'Agent Bench Micro-Media Atoms (self-authored, CC0 / MIT).\n'
        'All geometric visual frames (160x160 H.264 Baseline) and synthesized harmonic audio atoms\n'
        '(16 kHz mono AAC-LC) were generated procedurally by tools/build_media_atoms.py with no\n'
        'third-party copyrighted media assets.\n',
        encoding='utf-8',
    )
    print(f'Generated media atoms in {OUT_DIR}: atoms.bin={len(blob)} bytes')


if __name__ == '__main__':
    main()
