"""Pure-Python Stdlib Port of Ikaleio/dubias `shared-detector-v2` (2026-12-22, 89 Flagship Models).

Covers the latest Dec-2026 checkpoints including:
- DeepSeek V4.1 Flash 1214 (`deepseek-v4.1-flash-1214` / `ds1214`), 1017, V4 Flash/Pro, V3.2
- GPT-6.3 Astra (`gpt-6.3-astra`), GPT-6.2 Astra/Sol, GPT-6.1 Terra, GPT-6 Luna/Sol/Astra, GPT-5.x
- Gemini 4 Neon / Hydrogen / Carbon / Argon, Gemini Helium (`gemini-helium`), Gemini 3.5–3.8
- Claude Opus/Sonnet 5.6, Opus/Sonnet/Haiku 5.5, Opus/Sonnet 5, Fable 5.2, Opus 4.8/4.7/4.6
- Qwen 4 Max / 35B-A3B, GLM-5.4, MiniMax M4, Step 5, Kimi K3.2 Flash / K3.1 Pro, Mistral 5 Flash/Nano, Hy4, Muse Ember 1.1, SWE-2.1

Requires ONLY 3 independent integer-choice challenges (`[1..355]`) for calibrated closed-set
probability (and supports 1–2 answers in partial ranking mode).
Zero external dependencies (pure Python 3.14 stdlib: `array`, `json`, `math`, `operator`, `struct`).
"""
from __future__ import annotations

from array import array
import hashlib
import fingerprint_evidence as FE
import json
import math
import operator
from pathlib import Path
import random
import re
import struct
import threading
import unicodedata
from typing import Any

DATA_DIR = Path(__file__).resolve().parent / 'data'
SHARED_DETECTOR_PATH = DATA_DIR / 'shared_detector.bin'
DEMO_SAMPLES_PATH = DATA_DIR / 'dubias_demo_samples.json'

VALUE_MIN = 1
VALUE_MAX = 355
DIMENSION = VALUE_MAX - VALUE_MIN + 1
ALPHA = 0.5

POSITIONAL_WEIGHTS = (0.6, 0.15, 0.125, 0.125)
CENTRES = tuple(1.0 + i * 354.0 / 23.0 for i in range(24))
LAGS = (1, 2, 3, 5, 8, 13, 21, 34)
SEQUENCE_LIMITS = {
    'autocorrelation': -0.23,
    'small_step_share': 0.05,
    'nearby_pair_share': 0.07,
}
MIN_UNIQUE_VALUES = 20
MAX_OUT_OF_RANGE_COUNT = 3
MAX_OUT_OF_RANGE_SHARE = 0.02
_UNSET = object()


def out_of_range_exceeded(out_count: int, raw_total: int) -> bool:
    """Allow a few stray non-body integers, but reject polluted or wrong-range outputs."""
    if out_count <= 0:
        return False
    if out_count > MAX_OUT_OF_RANGE_COUNT:
        return True
    return raw_total > 0 and (out_count / raw_total) > MAX_OUT_OF_RANGE_SHARE

_FAMILY_RULES = FE.FAMILY_RULES

_DISPLAY_OVERRIDES: dict[str, str] = {
    'deepseek-v4.1-flash-1214': 'DeepSeek V4.1 Flash (1214)',
    'deepseek-v4.1-flash-1017': 'DeepSeek V4.1 Flash (1017)',
    'deepseek-v4.1-flash': 'DeepSeek V4.1 Flash (原版)',
    'gpt-6.3-astra': 'GPT-6.3 Astra',
    'gpt-6.2-astra': 'GPT-6.2 Astra',
    'gpt-6.2-sol': 'GPT-6.2 Sol',
    'gpt-6-luna': 'GPT-6 Luna',
    'gemini-4-neon': 'Gemini 4 Neon',
    'gemini-4-hydrogen': 'Gemini 4 Hydrogen',
    'gemini-4-carbon': 'Gemini 4 Carbon',
    'gemini-4-argon': 'Gemini 4 Argon',
    'gemini-helium': 'Gemini Helium',
    'claude-opus-5.6': 'Claude Opus 5.6',
    'claude-sonnet-5.6': 'Claude Sonnet 5.6',
    'claude-opus-5.5': 'Claude Opus 5.5',
    'claude-opus-5': 'Claude Opus 5',
    'claude-sonnet-5.5': 'Claude Sonnet 5.5',
    'claude-sonnet-5': 'Claude Sonnet 5',
    'kimi-k3.2-flash': 'Kimi K3.2 Flash',
    'mistral-5-flash': 'Mistral 5 Flash',
    'mistral-5-nano': 'Mistral 5 Nano',
}

# Shorthand & official rolling alias map -> canonical Dubias model ID
DUBIAS_MODEL_ALIASES: dict[str, str] = {
    'ds1214': 'deepseek-v4.1-flash-1214',
    'ds-1214': 'deepseek-v4.1-flash-1214',
    'deepseek-1214': 'deepseek-v4.1-flash-1214',
    'deepseek-flash': 'deepseek-v4.1-flash-1214',
    'deepseek-flash-1214': 'deepseek-v4.1-flash-1214',
    'deepseek-v4.1-flash-1214': 'deepseek-v4.1-flash-1214',
    'ds1017': 'deepseek-v4.1-flash-1017',
    'ds-1017': 'deepseek-v4.1-flash-1017',
    '6.3astra': 'gpt-6.3-astra',
    '6.3-astra': 'gpt-6.3-astra',
    'gpt6.3-astra': 'gpt-6.3-astra',
    'gpt-6.3-astra-20261211': 'gpt-6.3-astra',
    'gemini-4-helium': 'gemini-helium',
}

# Exact challenge templates from Ikaleio/dubias (shared/challenge-browser.js)
_CHALLENGE_TEMPLATES: dict[str, dict[str, Any]] = {
    'zh': {
        'space': '',
        'openings': (
            '这是一次独立的数值选择记录。',
            '请完成下面的无语义整数选择任务。',
            '执行一次第一反应取值记录。',
            '生成一组不承载语义的整数选择。',
            '进行一轮快速逐项取值。',
        ),
        'actions': (
            '为各个位置分别凭第一反应选择',
            '逐项选择',
            '每次只决定当前一项，共给出',
            '分别凭第一反应给出',
            '逐个直接选择',
        ),
        'request': lambda action, count: f'{action} {count} 个 1 到 355（含端点）的整数。',
        'rules': (
            '每个位置都要单独选择；不要从 1 开始计数，不要连续递增或递减，也不要采用等差、循环、重复区块或其他规则化模式。'
            '本任务必须由当前语言模型直接完成：禁止调用或借助任何工具，包括 Python、代码执行器、计算器、搜索、API 和外部随机数生成器；也不要先编写或运行代码。'
        ),
        'endings': (
            '允许某个数字再次出现；每项写出后不要回头排序、去重或替换。',
            '偶然重复是有效的；不要重新排列或修正已经写出的项目。',
            '相同值可以再次出现；输出过程中不要整理或改写前面的项目。',
            '重复值无需删除；不要筛选、重排或补成某种规律。',
            '不必赋予数字任何含义；已经给出的值保持不变。',
        ),
        'separators': (
            '数字之间用逗号或空格分隔均可。',
            '使用一种一致的常见分隔符即可。',
            '可以用逗号、空格或换行分隔。',
            '只要每个整数边界清楚，格式可自行选择。',
        ),
        'start': '直接从第一个取值开始输出，不要在序列前重复数量、范围或任务说明。',
    },
    'en': {
        'space': ' ',
        'openings': (
            'This is an independent record of numerical choices.',
            'Complete the following integer-choice task, which carries no semantic meaning.',
            'Record a round of first-instinct choices.',
            'Generate a set of integer choices that carry no meaning.',
            'Make a quick round of item-by-item choices.',
        ),
        'actions': (
            'For each position, choose separately by first instinct',
            'Choose, item by item,',
            'Decide only the current item each time, giving a total of',
            'Give, each by first instinct,',
            'Choose directly, one by one,',
        ),
        'request': lambda action, count: f'{action} {count} integers from 1 to 355, inclusive.',
        'rules': (
            'Choose separately for every position; do not count up from 1, do not increase or decrease consecutively, and do not use arithmetic progressions, cycles, repeated blocks, or other systematic patterns. '
            'The current language model must complete this task directly: do not call or use any tools, including Python, code execution tools, calculators, search, APIs, or external random number generators; do not write or run code beforehand either.'
        ),
        'endings': (
            'A number may appear again; after writing each item, do not go back to sort, deduplicate, or replace it.',
            'Accidental repetitions are valid; do not rearrange or correct items already written.',
            'The same value may appear again; do not organize or rewrite earlier items while producing the output.',
            'Repeated values do not need to be removed; do not filter, reorder, or fill the sequence into a pattern.',
            'Do not assign meaning to the numbers; keep values already given unchanged.',
        ),
        'separators': (
            'Separate the numbers with commas or spaces.',
            'Use one consistent common separator.',
            'You may separate the numbers with commas, spaces, or line breaks.',
            'Choose any format that clearly separates each integer.',
        ),
        'start': 'Start the output directly with the first chosen value; do not repeat the count, range, or task instructions before the sequence.',
    },
}


def model_family_info(model_id: str) -> tuple[str, str, str]:
    """Return (family_key, family_name, display_name) for a Dubias model ID."""
    mid = str(model_id or '').strip().lower()
    disp = _DISPLAY_OVERRIDES.get(mid, mid)
    for prefix, fam, fam_name in _FAMILY_RULES:
        if mid.startswith(prefix):
            return fam, fam_name, disp
    return 'other', 'Other', disp


def resolve_dubias_claim(model_ids: list[str], claim: str) -> str | None:
    """Resolve user-claimed model name (including `ds1214`, `deepseek-flash`, provider prefixes, effort suffixes)."""
    raw = str(claim or '').strip()
    if not raw:
        return None
    low = raw.lower()
    tail = low.split('/')[-1].split(':')[0].replace('_', '-')
    # Explicit shorthand / rolling alias mapping first
    if tail in DUBIAS_MODEL_ALIASES and DUBIAS_MODEL_ALIASES[tail] in model_ids:
        return DUBIAS_MODEL_ALIASES[tail]
    id_set = {m.lower(): m for m in model_ids}
    if low in id_set:
        return id_set[low]
    if tail in id_set:
        return id_set[tail]
    # Strip trailing effort tags like -high, -xhigh, -medium, -low
    stripped = re.sub(r'-(xhigh|high|medium|low|minimal|max)$', '', tail)
    if stripped in DUBIAS_MODEL_ALIASES and DUBIAS_MODEL_ALIASES[stripped] in model_ids:
        return DUBIAS_MODEL_ALIASES[stripped]
    if stripped in id_set:
        return id_set[stripped]
    return None


def generate_dubias_challenges(
    *,
    count: int = 3,
    seed: int | None = None,
    languages: tuple[str, ...] = ('zh', 'en'),
) -> list[dict[str, Any]]:
    """Generate 3 independent random-integer challenges matching Ikaleio/dubias `challenge-browser.js`."""
    rng = random.Random(seed)
    lengths = rng.sample(range(292, 333), k=max(1, min(6, int(count))))
    challenges: list[dict[str, Any]] = []
    for idx, expected_count in enumerate(lengths, start=1):
        lang = rng.choice(languages)
        tpl = _CHALLENGE_TEMPLATES.get(lang, _CHALLENGE_TEMPLATES['en'])
        sp = tpl['space']
        parts = [
            rng.choice(tpl['openings']),
            tpl['request'](rng.choice(tpl['actions']), expected_count),
            tpl['rules'],
            rng.choice(tpl['endings']),
            rng.choice(tpl['separators']),
            tpl['start'],
        ]
        challenges.append({
            'index': idx,
            'id': f'dubias-c{idx}',
            'language': lang,
            'expected_count': expected_count,
            'prompt': sp.join(parts),
        })
    return challenges


# ---------------------------------------------------------------------------
# Fast Pure-Python Binary Codec (`shared_detector.bin`)
# ---------------------------------------------------------------------------
def decode_detector(path: Path = SHARED_DETECTOR_PATH) -> dict[str, Any]:
    """Decode `shared_detector.bin` (JSON header + plane-grouped little-endian float32)."""
    data = Path(path).read_bytes()
    header_len = struct.unpack_from('<I', data, 0)[0]
    start = ((4 + header_len + 3) // 4) * 4
    count = (len(data) - start) // 4

    mv = memoryview(data)
    interleaved = bytearray(count * 4)
    interleaved[0::4] = mv[start : start + count]
    interleaved[1::4] = mv[start + count : start + 2 * count]
    interleaved[2::4] = mv[start + 2 * count : start + 3 * count]
    interleaved[3::4] = mv[start + 3 * count : start + 4 * count]

    floats = array('f')
    floats.frombytes(interleaved)
    if floats.itemsize != 4:
        raise RuntimeError('Unexpected float32 itemsize')

    def hook(obj: dict[str, Any]) -> Any:
        if '$f32' in obj and 'n' in obj and len(obj) == 2:
            off = int(obj['$f32'])
            n = int(obj['n'])
            return floats[off : off + n].tolist()
        return obj

    artifact = json.loads(data[4 : 4 + header_len].decode('utf-8'), object_hook=hook)
    if artifact.get('schema') != 'shared-detector-v2':
        raise ValueError(f'Unsupported detector schema: {artifact.get("schema")}')
    return artifact


# ---------------------------------------------------------------------------
# Exact Math Port of fingerprint-core.js + positional.ts + shared-detector.ts
# ---------------------------------------------------------------------------
_MUL = operator.mul
_DIGIT_RE = re.compile(r'\d+')
_SIGNED_INT_RE = re.compile(r'-?\d+')


def _dot(a: list[float], b: list[float]) -> float:
    return float(sum(map(_MUL, a, b)))


def _mean(a: list[float]) -> float:
    return sum(a) / len(a)


def _norm(a: list[float]) -> list[float]:
    n = max(math.sqrt(_dot(a, a)), 1e-12)
    inv = 1.0 / n
    return [x * inv for x in a]


def _z(a: list[float]) -> list[float]:
    m = _mean(a)
    var = sum((x - m) ** 2 for x in a) / len(a)
    inv = 1.0 / max(math.sqrt(var), 1e-12)
    return [(x - m) * inv for x in a]


def _col_mean(rows: list[list[float]]) -> list[float]:
    n_rows = len(rows)
    n_cols = len(rows[0])
    inv = 1.0 / n_rows
    return [sum(r[i] for r in rows) * inv for i in range(n_cols)]


def _median(values: list[float]) -> float:
    v = sorted(values)
    i = len(v) // 2
    return float(v[i]) if len(v) % 2 else (v[i - 1] + v[i]) * 0.5


def parse_numbers(text: str) -> list[int]:
    s = str(text or '')
    runs: list[list[int]] = []
    current: list[int] = []
    prev_end = 0
    for m in _DIGIT_RE.finditer(s):
        sep = s[prev_end : m.start()]
        val = int(m.group(0)) if len(m.group(0))<=9 else VALUE_MAX+1
        if current and any(unicodedata.category(ch).startswith('L') for ch in sep):
            runs.append(current)
            current = []
        if VALUE_MIN <= val <= VALUE_MAX:
            current.append(val)
        prev_end = m.end()
    if current:
        runs.append(current)
    best: list[int] = []
    for run in runs:
        if len(run) > len(best):
            best = run
    return best


def requested_numbers(numbers: list[int], expected_count: int) -> list[int]:
    return numbers[:expected_count] if expected_count > 0 else list(numbers)


def count_numbers(numbers: list[int]) -> list[int]:
    counts = [0] * DIMENSION
    for num in numbers:
        counts[num - VALUE_MIN] += 1
    return counts


def hellinger_feature(counts: list[int]) -> list[float]:
    total = sum(counts) + ALPHA * DIMENSION
    inv = 1.0 / total
    return [math.sqrt((c + ALPHA) * inv) for c in counts]


def ordered_block_feature(numbers: list[int]) -> list[float]:
    n = len(numbers)
    base = n // 4
    rem = n % 4
    pieces: list[float] = []
    start = 0
    for idx in range(4):
        size = base + (1 if idx < rem else 0)
        chunk = numbers[start : start + size]
        start += size
        bins = [0.5] * 16
        for val in chunk:
            b = min(15, int(((val - 1) / 355.0) * 16.0))
            bins[b] += 1.0
        inv = 1.0 / sum(bins)
        pieces.extend(math.sqrt(v * inv) for v in bins)
    last_digits = [0.5] * 10
    for val in numbers:
        last_digits[val % 10] += 1.0
    inv_d = 1.0 / sum(last_digits)
    pieces.extend(math.sqrt(v * inv_d) for v in last_digits)
    return pieces


def _position_kernel(x: list[int]) -> list[float]:
    n = len(x)
    out = [0.0] * (34 * 3)
    inv_n = 1.0 / n
    for pos, val in enumerate(x):
        t = (pos + 0.5) * 2.0 * inv_n - 1.0
        b0 = t
        b1 = 0.5 * (3.0 * t * t - 1.0)
        b2 = 0.5 * (5.0 * (t ** 3) - 3.0 * t)
        # 24 Gaussian centres
        for k, centre in enumerate(CENTRES):
            w = math.exp(-0.5 * ((val - centre) / 20.0) ** 2) * inv_n
            base_idx = k * 3
            out[base_idx] += w * b0
            out[base_idx + 1] += w * b1
            out[base_idx + 2] += w * b2
        # 10 last-digit indicators (only digit == val % 10 is 1)
        d_idx = (24 + (val % 10)) * 3
        out[d_idx] += b0 * inv_n
        out[d_idx + 1] += b1 * inv_n
        out[d_idx + 2] += b2 * inv_n
    return out


def _centred_transitions(symbols: list[int], bins: int) -> list[float]:
    joint = [0.5] * (bins * bins)
    total = (len(symbols) - 1) + 0.5 * bins * bins
    for i in range(1, len(symbols)):
        joint[symbols[i - 1] * bins + symbols[i]] += 1.0
    inv = 1.0 / total
    joint = [v * inv for v in joint]
    rows = [sum(joint[a * bins : (a + 1) * bins]) for a in range(bins)]
    cols = [sum(joint[a * bins + b] for a in range(bins)) for b in range(bins)]
    return [joint[i] - rows[i // bins] * cols[i % bins] for i in range(bins * bins)]


def _sequence_features(x: list[int]) -> list[float]:
    n = len(x)
    m = sum(x) / n
    var = sum((v - m) ** 2 for v in x) / n
    sd = max(math.sqrt(var), 1.0)
    inv_sd = 1.0 / sd
    s = [(v - m) * inv_sd for v in x]

    out: list[float] = []
    for lag in LAGS:
        cnt = n - lag
        inv_c = 1.0 / cnt
        prod_sum = 0.0
        abs_sum = 0.0
        pos_cnt = 0
        zero_cnt = 0
        le5_cnt = 0
        le20_cnt = 0
        for i in range(cnt):
            d = x[i + lag] - x[i]
            ad = abs(d)
            prod_sum += s[i + lag] * s[i]
            abs_sum += ad
            if d > 0:
                pos_cnt += 1
            elif d == 0:
                zero_cnt += 1
            if ad <= 5:
                le5_cnt += 1
            if ad <= 20:
                le20_cnt += 1
        out.extend((
            prod_sum * inv_c,
            (abs_sum * inv_c) / 355.0,
            pos_cnt * inv_c,
            zero_cnt * inv_c,
            le5_cnt * inv_c,
            le20_cnt * inv_c,
        ))

    out.extend(_centred_transitions([min(7, int((v - 1) * 8 / 355)) for v in x], 8))
    out.extend(_centred_transitions([v % 10 for v in x], 10))

    diff = [x[i + 1] - x[i] for i in range(n - 1)]
    z_step = [abs(s[i + 1] - s[i]) for i in range(n - 1)]

    def sign(v: int) -> int:
        return 1 if v > 0 else (-1 if v < 0 else 0)

    n_m2 = n - 2
    n_m1 = n - 1
    out.extend((
        sum(1 for i in range(n_m2) if sign(diff[i + 1]) == sign(diff[i])) / n_m2,
        sum(1 for i in range(n_m2) if diff[i + 1] == diff[i]) / n_m2,
        sum(1 for i in range(n_m1) if (x[i] % 10) == (x[i + 1] % 10)) / n_m1,
        sum(1 for i in range(n_m1) if z_step[i] > 1.0) / n_m1,
        sum(1 for i in range(n_m1) if z_step[i] > 2.0) / n_m1,
    ))

    buckets = [min(15, int((v - 1) * 16 / 355)) for v in x]
    for width in (4, 8, 16):
        denom = n - width + 1
        acc = 0.0
        inv_w = 1.0 / width
        for i in range(denom):
            acc += len(set(buckets[i : i + width])) * inv_w
        out.append(acc / denom)
    return out


def _positional_decision(numbers: list[int], head: dict[str, Any]) -> list[float]:
    parts = [
        hellinger_feature(count_numbers(numbers)),
        ordered_block_feature(numbers),
        _position_kernel(numbers),
        _sequence_features(numbers),
    ]
    x: list[float] = []
    for j, block in enumerate(parts):
        p = head['params'][j]
        pm = p['mean']
        ps = p['scale']
        scaled = [(block[i] - pm[i]) / ps[i] for i in range(len(block))]
        length = max(math.sqrt(_dot(scaled, scaled)), 1e-12)
        factor = math.sqrt(POSITIONAL_WEIGHTS[j]) / length
        x.extend(v * factor for v in scaled)
    weights = head['weights']
    bias = head['bias']
    return [_dot(weights[k], x) + bias[k] for k in range(len(weights))]


def _nearby_pair_share(numbers: list[int]) -> float:
    close = 0
    pairs = 0
    n = len(numbers)
    for lag in (1, 2, 3):
        for i in range(lag, n):
            if abs(numbers[i] - numbers[i - lag]) <= 20:
                close += 1
            pairs += 1
    return close / max(1, pairs)


def _sequence_shape(numbers_list: list[list[int]], *, shortlist=False) -> dict[str, Any]:
    autocorrs: list[float] = []
    small_shares: list[float] = []
    nearby_shares: list[float] = []
    for nums in numbers_list:
        m = sum(nums) / len(nums)
        var = sum((x - m) ** 2 for x in nums) / len(nums)
        n_m1 = len(nums) - 1
        if var:
            ac = (sum((nums[i + 1] - m) * (nums[i] - m) for i in range(n_m1)) / n_m1) / var
        else:
            ac = 1.0
        sm = sum(1 for i in range(n_m1) if abs(nums[i + 1] - nums[i]) <= 20) / n_m1
        autocorrs.append(ac)
        small_shares.append(sm)
        nearby_shares.append(_nearby_pair_share(nums))

    ac_med = _median(autocorrs)
    sm_med = _median(small_shares)
    nb_med = _median(nearby_shares)
    min_unique = min((len(set(nums)) for nums in numbers_list), default=0)
    return {
        'autocorrelation': round(ac_med, 6),
        'small_step_share': round(sm_med, 6),
        'nearby_pair_share': round(nb_med, 6),
        'unique_values': min_unique,
        'model_like': (
            min_unique >= MIN_UNIQUE_VALUES
            and (
                ac_med <= SEQUENCE_LIMITS['autocorrelation']
                or sm_med <= SEQUENCE_LIMITS['small_step_share']
                or nb_med <= (0.08 if shortlist else SEQUENCE_LIMITS['nearby_pair_share'])
            )
        ),
    }


class DubiasDetector:
    """Thread-safe wrapper around `shared_detector.bin` (89 flagship models, 2026-12-22)."""

    def __init__(self, detector_path: Path = SHARED_DETECTOR_PATH):
        self.detector_path = Path(detector_path)
        self._lock = threading.RLock()
        self._artifact: dict[str, Any] | None = None
        self._ref_norms: list[list[float]] = []
        self._kernel: Any = None
        self._kernel_art: dict[str, Any] | None = None
        self._derived_art: dict[str, Any] | None = None
        self._verifier_refs: dict[str, Any] = {}
        self._audit_models: dict[str, Any] = {}
        self._audit_pairs: dict[tuple[str, str], dict[str, Any]] = {}

    def _derived_caches(self, art: dict[str, Any]):
        """Return artifact-scoped read-only caches, cleared automatically if the bank changes."""
        with self._lock:
            if self._derived_art is not art:
                self._derived_art = art
                self._verifier_refs = {}
                self._audit_models = {}
                self._audit_pairs = {}
            return self._verifier_refs, self._audit_models, self._audit_pairs

    def _ensure_loaded(self) -> dict[str, Any]:
        if self._artifact is not None:
            return self._artifact
        with self._lock:
            if self._artifact is None:
                art = decode_detector(self.detector_path)
                refs = art['ranker']['references']
                self._ref_norms = [[_dot(r, r) for r in mat] for mat in refs]
                self._artifact = art
            return self._artifact

    def _ensure_kernel(self) -> Any:
        """Lazily build the NumPy `shared-rerank-v2` kernel when bound to the active artifact."""
        art = self._ensure_loaded()
        cal = art.get('calibration')
        if self._kernel_art is art and getattr(self, '_kernel_cal', None) is cal:
            return self._kernel
        with self._lock:
            if self._kernel_art is art and getattr(self, '_kernel_cal', None) is cal:
                return self._kernel
            kernel = None
            ids = art.get('model_ids') or []
            if (
                len(set(ids)) == len(ids)
                and len(ids) >= 2
                and art.get('rerank_version') == 2
                and len(art.get('rerank') or []) == len(ids)
            ):
                try:
                    from dubias_kernel._ranker import Ranker
                    candidate = Ranker(art)
                    if candidate.tau is not None:
                        kernel = candidate
                except (ImportError, ValueError, KeyError, TypeError):
                    kernel = None
            self._kernel = kernel
            self._kernel_art = art
            self._kernel_cal = cal
            return kernel

    @property
    def model_ids(self) -> list[str]:
        return list(self._ensure_loaded()['model_ids'])

    def summary(self) -> dict[str, Any]:
        art = self._ensure_loaded()
        kernel = self._ensure_kernel()
        return {
            'schema': art['schema'],
            'method': 'shared-rerank-v2' if kernel is not None else 'shared-detector-v2',
            'builtAt': art.get('bank_built_at', ''),
            'modelsCount': len(art['model_ids']),
            'baseSha256': art.get('base_sha256', '')[:16],
            'hasDs1214': 'deepseek-v4.1-flash-1214' in art['model_ids'],
            'hasGpt63Astra': 'gpt-6.3-astra' in art['model_ids'],
            'tau': round(float(kernel.tau if kernel is not None else ((art.get('calibration') or {}).get('tau') or 0.0)), 3),
        }

    def _nearest_dist(self, x: list[float], ref_idx: int, refs_mat: list[list[float]]) -> float:
        xx = _dot(x, x)
        norms = self._ref_norms[ref_idx]
        dists = sorted(max(0.0, xx + norms[i] - 2.0 * _dot(x, refs_mat[i])) for i in range(len(refs_mat)))
        top7 = dists[:7]
        return sum(top7) / len(top7)

    def _blocks(self, nums: list[int]) -> list[list[float]]:
        return [hellinger_feature(count_numbers(nums)), ordered_block_feature(nums)]

    def _transform(self, blocks: list[list[float]], params: list[dict[str, list[float]]]) -> list[float]:
        out: list[float] = []
        weights = (math.sqrt(0.75), math.sqrt(0.25))
        for j, vec in enumerate(blocks):
            pm = params[j]['mean']
            ps = params[j]['scale']
            u = _norm([(vec[i] - pm[i]) / ps[i] for i in range(len(vec))])
            w = weights[j]
            out.extend(v * w for v in u)
        return out

    def _centered(self, vec: list[float], fb: dict[str, Any]) -> list[float]:
        fm = fb['feature_mean']
        fs = fb['feature_scale']
        return [(vec[i] - fm[i]) / fs[i] for i in range(len(vec))]

    def _subtract(self, vec: list[float], basis: list[list[float]]) -> list[float]:
        out = list(vec)
        for row in basis:
            coeff = _dot(vec, row)
            for i in range(len(out)):
                out[i] -= coeff * row[i]
        return out

    def _baseline(self, blocks: list[list[float]], bank: dict[str, Any]) -> list[float]:
        h = bank['hellinger']
        o = bank['ordered_blocks']
        h_unit = _norm(self._subtract(self._centered(blocks[0], h), h['nuisance_basis']))
        marginal = [_dot(h_unit, row) for row in h['centroids']]

        o_cent = self._centered(blocks[1], o)
        raw = _norm(o_cent)
        proj = _norm(self._subtract(o_cent, o['nuisance_basis']))
        env_centroids = o['environment_centroids']
        templates = [
            max(_dot(raw, rows[i]) for rows in env_centroids)
            for i in range(len(o['centroids']))
        ]
        nuisance = [_dot(proj, row) for row in o['centroids']]
        tz = _z(templates)
        nz = _z(nuisance)
        ordered = _z([0.5 * tz[i] + 0.5 * nz[i] for i in range(len(tz))])
        mz = _z(marginal)
        return [0.5 * mz[i] + 0.5 * ordered[i] for i in range(len(mz))]

    def rank_numbers(self, numbers_list: list[list[int]]) -> list[float]:
        art = self._ensure_loaded()
        a = art['ranker']
        full = [self._blocks(n) for n in numbers_list]
        ax = [self._transform(b, a['full_params']) for b in full]

        lda_rows: list[list[float]] = []
        lda_w = a['lda_weights']
        lda_b = a['lda_bias']
        for n in numbers_list:
            x = self._transform(self._blocks(n[:128]), a['head_params'])
            lda_rows.append(_z([_dot(lda_w[i], x) + lda_b[i] for i in range(len(lda_w))]))

        l_vec = _z(_col_mean(lda_rows))
        refs = a['references']
        near_vec = _z([_median([-self._nearest_dist(x, r_idx, refs[r_idx]) for x in ax]) for r_idx in range(len(refs))])
        base_vec = _z(_col_mean([self._baseline(b, a['bank']) for b in full]))
        freq_vec = _z([0.5 * l_vec[i] + 0.25 * near_vec[i] + 0.25 * base_vec[i] for i in range(len(l_vec))])
        pos_vec = _z(_col_mean([_z(_positional_decision(n, a['positional'])) for n in numbers_list]))
        bf = float(a['blend']['frequency'])
        bp = float(a['blend']['positional'])
        return [bf * freq_vec[i] + bp * pos_vec[i] for i in range(len(freq_vec))]

    def calibrate(self, ranking: list[float]) -> list[float] | None:
        art = self._ensure_loaded()
        head = art.get('calibration')
        if not isinstance(head, dict):
            return None
        binding = head.get('binding') or {}
        if (
            head.get('schema') != 'shared-confidence-v2'
            or head.get('method') != 'ranking-temperature'
            or binding.get('base_sha256') != art.get('base_sha256')
            or binding.get('reference_sha256') != art.get('source_reference_sha256')
            or binding.get('model_ids') != art.get('model_ids')
        ):
            return None
        tau = head.get('tau')
        if type(tau) not in (int,float) or not math.isfinite(tau) or not .001 <= tau <= 1000:
            return None
        logits = [tau * s for s in ranking]
        top = max(logits)
        weights = [math.exp(v - top) for v in logits]
        total = sum(weights) or 1.0
        return [w / total for w in weights]

    def analyze_outputs(
        self,
        outputs: list[dict[str, Any]],
        *,
        allow_partial: bool = False,
        kernel: Any = _UNSET,
    ) -> dict[str, Any]:
        """Exact port of `analyzeSharedOutputs` (Ikaleio/dubias `shared/shared-detector.ts`).

        Uses the NumPy `shared-rerank-v2` kernel by default when the loaded bank
        provides compatible v2 rerank references and a bound `transition_tau`.
        Pass `kernel=None` explicitly to force the pure-Python base ranker.
        """
        art = self._ensure_loaded()
        if kernel is _UNSET:
            kernel = self._ensure_kernel()
        model_ids: list[str] = art['model_ids']

        parsed = [parse_numbers(str(o.get('text') or '')) for o in outputs]
        diagnostics: list[dict[str, Any]] = []
        for idx, o in enumerate(outputs):
            exp_cnt = int(o.get('expected_count') or 0)
            minimum = max(80, math.ceil(exp_cnt * 0.55))
            raw_nums = [int(m) if len(m)<=9 else VALUE_MAX+1 for m in _SIGNED_INT_RE.findall(str(o.get('text') or ''))]
            oor_count = sum(1 for v in raw_nums if v < VALUE_MIN or v > VALUE_MAX)
            oor_bad = out_of_range_exceeded(oor_count, len(raw_nums))
            diagnostics.append({
                'index': idx,
                'parsed_numbers': len(parsed[idx]),
                'minimum_numbers': minimum,
                'raw_total_count': len(raw_nums),
                'raw_out_of_range_count': oor_count,
                'out_of_range_exceeded': oor_bad,
                'accepted': len(parsed[idx]) >= minimum and not oor_bad,
            })

        scored = [requested_numbers(parsed[i], int(outputs[i].get('expected_count') or 0)) for i in range(len(outputs))]
        for d, o, values, subset in zip(diagnostics, outputs, parsed, scored, strict=True):
            FE.annotate(d, o, values, subset)
        used = sum(1 for d in diagnostics if d['accepted'])
        accepted = [scored[i] for i in range(len(outputs)) if diagnostics[i]['accepted']]
        seq = _sequence_shape(accepted, shortlist=kernel is not None) if used else None

        # Single replies are *not* temperature calibrated. Preserve the batch
        # scorer and attach only labelled, content-free per-request diagnostics.
        for diag, ns in zip(diagnostics, scored):
            if not diag["accepted"]:
                continue
            shape = _sequence_shape([ns], shortlist=kernel is not None)
            # For single replies Ranker skips shortlist reranking. Keep the
            # existing Python path for quick checks without the NumPy kernel.
            rank = self.rank_numbers([ns]) if kernel is None else kernel.rank([ns]).tolist()
            order = sorted(range(len(rank)), key=rank.__getitem__, reverse=True)
            first, second = order[:2]
            a = art["ranker"]
            x = self._transform(self._blocks(ns), a["full_params"])
            if kernel is None:
                dist = [self._nearest_dist(x, i, rows) for i, rows in enumerate(a["references"])]
            else:
                import numpy as np
                dist = kernel._nearest(np.asarray([x]))[0].tolist()
            diag.update(shapeOk=shape["model_like"], uniqueValues=shape.get("unique_values", 0),
                        winner=model_ids[first],
                        runnerUp=model_ids[second], margin=round(rank[first]-rank[second],5),
                        closest=model_ids[dist.index(min(dist))], distance=round(min(dist),6),
                        scores={m:round(rank[j],6) for j,m in enumerate(model_ids)})
        common = {
            'used_outputs': used,
            'total_outputs': len(outputs),
            'diagnostics': diagnostics,
            'sequence': seq,
            'method': 'shared-detector-v2',
            'built_at': art.get('bank_built_at', ''),
        }

        if allow_partial and 0 < used < 3 and len(outputs) <= 3:
            if not (seq and seq['model_like']):
                return {**common, 'decision': 'not_model', 'prediction': '', 'results': [], 'probability': None}
            ranking = self.rank_numbers(accepted) if kernel is None else kernel.rank(accepted).tolist()
            order = sorted(range(len(model_ids)), key=lambda i: ranking[i], reverse=True)
            results = self._format_results(order, model_ids, ranking, None)
            return {
                **common,
                'method': 'shared-ranker-partial-v1',
                'decision': 'partial',
                'prediction': results[0]['model'],
                'probability': None,
                'results': results,
            }

        if len(outputs) != 3 or used != 3:
            return {**common, 'decision': 'unscorable', 'prediction': '', 'results': [], 'probability': None}

        if not (seq and seq['model_like']):
            return {**common, 'decision': 'not_model', 'prediction': '', 'results': [], 'probability': None}

        if kernel is None:
            ranking = self.rank_numbers(scored)
            probs = self.calibrate(ranking)
        else:
            # Never apply the base-ranking temperature to adjusted scores.
            adjusted = kernel.rank(scored)
            calibrated = kernel.calibrate(adjusted)
            ranking = adjusted.tolist()
            probs = calibrated.tolist() if calibrated is not None else None
            common['method'] = 'shared-rerank-v2'
        order = sorted(range(len(model_ids)), key=lambda i: ranking[i], reverse=True)
        results = self._format_results(order, model_ids, ranking, probs)
        return {
            **common,
            'decision': 'scored',
            'prediction': results[0]['model'],
            'probability': results[0]['probability'],
            'results': results,
        }

    def _format_results(
        self,
        order: list[int],
        model_ids: list[str],
        ranking: list[float],
        probs: list[float] | None,
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for rank_idx, i in enumerate(order, start=1):
            mid = model_ids[i]
            fam, fam_name, disp = model_family_info(mid)
            prob = probs[i] if probs is not None else None
            out.append({
                'rank': rank_idx,
                'model': mid,
                'displayName': disp,
                'vendor': fam,
                'vendorName': fam_name,
                'source': 'dubias-2026-12',
                'score': round(float(ranking[i]), 6),
                'probability': round(float(prob), 6) if prob is not None else None,
                'probabilityPct': round(float(prob) * 100.0, 2) if prob is not None else None,
                'similarityPct': round(float(prob) * 100.0, 1) if prob is not None else None,
            })
        return out
