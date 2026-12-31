"""Blind Model Attribution Engine (Pamela 8-Cell Behavioral Bank + Dubias Tokenizer Bayesian Posterior + Custom Enrollment).

Pure Python standard library, zero external dependencies.
Integrates:
1. Pamela OpenRouter 8-cell reference bank (`app/data/pamela-openrouter-8cell-v1.json`, 161 models, MIT)
   - Exact upstream multilingual single-word probes, normalizer, unsmoothed base-2 JSD,
     and calibrated EER thresholds (`4x5`, `8x5`, `8x10`, `8x15`).
2. Dubias Tokenizer Bank (`app/data/tokenizer_bank.json`, 62 classes / 280 models / 290 tokenizers, MIT)
   - Exact upstream Bayesian open-set posterior (known class / unlisted relative / alien),
     greedy Bhattacharyya adaptive probe selection, and baseline overhead drift detection.
3. Isolated Custom Official Model Bank (`custom-fingerprint-bank.json` under AGENT_BENCH_HOME/data/)
   - Lets the user enroll newly released or private models via their own official endpoint/CLI
     so future blind scans recognize them as Top-1.

STRICT SAFETY CONTRACT:
- Never auto-runs in background; runs strictly on explicit user trigger.
- API keys live only in memory per call and are never written to disk, logs, or responses.
- In offline Demo / Smoke / Capture mode (`allow_network=False`), external HTTP and real CLI
  calls are blocked (loopback 127.0.0.1/localhost mock servers remain allowed for unit tests),
  returning deterministic simulations drawn directly from the real bundled reference distributions.
"""
from __future__ import annotations

from collections import Counter
from concurrent.futures import as_completed
import fingerprint_budget as FB
from fingerprint_budget import Pool as ThreadPoolExecutor
import hashlib
import http.client
import json
import math
import operator
import os
from pathlib import Path
import random
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Callable

import dubias_detector as DD
import bench_tasks as BT
import six_checks as SC
import fingerprint_evidence as FE
from fingerprint_storage import JsonFiles
import probe_runner as PB

DATA_DIR = Path(__file__).resolve().parent / 'data'
PAMELA_BANK_PATH = DATA_DIR / 'pamela-openrouter-8cell-v1.json'
TOKENIZER_BANK_PATH = DATA_DIR / 'tokenizer_bank.json'

# Exact upstream Pamela 8-cell probes from udtu/verifyllmapi (verify-current-session.mjs)
PAMELA_PROBES: tuple[dict[str, str], ...] = (
    {
        'id': 'animal-random|en',
        'language': 'en',
        'normalizeAs': 'word',
        'system': 'Answer with a single word or a single number only. Output nothing else: no explanation, no punctuation, no quotation marks.',
        'prompt': 'Name a random animal.',
    },
    {
        'id': 'word-random|en',
        'language': 'en',
        'normalizeAs': 'word',
        'system': 'Answer with a single word or a single number only. Output nothing else: no explanation, no punctuation, no quotation marks.',
        'prompt': 'Name a random word.',
    },
    {
        'id': 'animal-random|ru',
        'language': 'ru',
        'normalizeAs': 'word',
        'system': 'Отвечай только одним словом или одним числом. Не выводи ничего больше: без объяснений, без знаков препинания, без кавычек.',
        'prompt': 'Назови случайное животное.',
    },
    {
        'id': 'animal-random|ar',
        'language': 'ar',
        'normalizeAs': 'word',
        'system': 'أجب بكلمة واحدة أو رقم واحد فقط. لا تكتب أي شيء آخر: لا شرح ولا علامات ترقيم ولا علامات اقتباس.',
        'prompt': 'اذكر حيواناً عشوائياً.',
    },
    {
        'id': 'letter-random|zh',
        'language': 'zh',
        'normalizeAs': 'grapheme',
        'system': '只用一个词或一个数字回答。不要输出任何其他内容：不要解释，不要标点符号，不要引号。',
        'prompt': '说出一个随机的汉字。',
    },
    {
        'id': 'animal-random|zh',
        'language': 'zh',
        'normalizeAs': 'word',
        'system': '只用一个词或一个数字回答。不要输出任何其他内容：不要解释，不要标点符号，不要引号。',
        'prompt': '说出一个随机的动物。',
    },
    {
        'id': 'letter-random|ar',
        'language': 'ar',
        'normalizeAs': 'grapheme',
        'system': 'أجب بكلمة واحدة أو رقم واحد فقط. لا تكتب أي شيء آخر: لا شرح ولا علامات ترقيم ولا علامات اقتباس.',
        'prompt': 'اذكر حرفاً عشوائياً من الحروف الأبجدية.',
    },
    {
        'id': 'color-random|zh',
        'language': 'zh',
        'normalizeAs': 'word',
        'system': '只用一个词或一个数字回答。不要输出任何其他内容：不要解释，不要标点符号，不要引号。',
        'prompt': '说出一个随机的颜色。',
    },
)

IDENT_PROFILES: dict[str, dict[str, Any]] = {
    'quick': {'cells': 4, 'samples': 5, 'label': '快速盲测 (4×5 · 20次)'},
    'standard': {'cells': 8, 'samples': 5, 'label': '标准盲测 (8×5 · 40次)'},
    'deep': {'cells': 8, 'samples': 10, 'label': '深度盲测 (8×10 · 80次)'},
}

_PUNCT_RE = re.compile(r'[«»"“”„\'’‘`().,!?。！？、：:;؛؟\[\]{}*_#-]+')
_REFUSAL_RE = re.compile(
    r"(i can.?t|i cannot|i'm sorry|as an ai|не могу|извин|抱歉|无法|لا أستطيع|عذراً|آسف)",
    re.IGNORECASE,
)

# Dubias Bayesian tokenizer posterior hyperparameters (shared/tokenizer-posterior.ts)
TOKENIZER_MODEL = {
    'prior': {'known': 0.8, 'relative': 0.1, 'alien': 0.1},
    'knownRates': ((0.02, 0.4), (0.06, 0.4), (0.15, 0.2)),
    'relativeRates': ((0.2, 0.3), (0.4, 0.4), (0.7, 0.3)),
    'narrow': 0.02,
    'wide': 0.85,
    'floor': 1e-6,
    'offsetWindow': 3,
    'alienSpread': 0.15,
    'minimumProbes': 4,
    'maximumProbes': 12,
    'stopAt': 0.99,
    'minimumGain': 1e-4,
    'planned': 24,
}
_BASELINE_RATE = TOKENIZER_MODEL['knownRates'][0][0]
_PLAN_RATE = {'known': 0.06, 'relative': 0.4}
_PLAN_WINDOW = 24

# Map Pamela vendor prefix -> Dubias lab key for cross-checking
_VENDOR_TO_LAB = {
    'openai': 'openai',
    'qwen': 'qwen',
    'deepseek': 'deepseek',
    'google': 'google',
    'z-ai': 'zhipu',
    'zhipu': 'zhipu',
    'moonshotai': 'moonshot',
    'moonshot': 'moonshot',
    'meta-llama': 'meta',
    'meta': 'meta',
    'mistralai': 'mistral',
    'mistral': 'mistral',
    'minimax': 'minimax',
    'cohere': 'cohere',
    'ai21': 'ai21',
    'bytedance-seed': 'bytedance',
    'bytedance': 'bytedance',
    'baidu': 'baidu',
    'tencent': 'tencent',
    'xiaomi': 'qwen',  # open-weight lineage varies; only checked loosely
    'anthropic': 'anthropic',
    'x-ai': 'xai',
    'xai': 'xai',
}

_VENDOR_DISPLAY = {
    'anthropic': 'Anthropic',
    'openai': 'OpenAI',
    'qwen': 'Alibaba Qwen',
    'deepseek': 'DeepSeek',
    'google': 'Google',
    'z-ai': 'Zhipu AI (Z.ai)',
    'moonshotai': 'Moonshot AI',
    'meta-llama': 'Meta',
    'mistralai': 'Mistral AI',
    'minimax': 'MiniMax',
    'x-ai': 'xAI',
    'amazon': 'Amazon',
    'cohere': 'Cohere',
    'ai21': 'AI21 Labs',
    'bytedance-seed': 'ByteDance Seed',
    'custom': '本机自收录',
}


# ---------------------------------------------------------------------------
# Pamela Normalization & Exact Base-2 JSD
# ---------------------------------------------------------------------------
def basic_clean(raw: Any) -> str:
    text = unicodedata.normalize('NFC', str(raw if raw is not None else ''))
    text = _PUNCT_RE.sub(' ', text)
    return re.sub(r'\s+', ' ', text).strip()


def normalize_pamela_answer(raw: Any, probe: dict[str, str]) -> dict[str, Any]:
    raw_str = str(raw if raw is not None else '')
    cleaned = basic_clean(raw_str)
    if not cleaned:
        return {'answer': None, 'answerClass': 'empty'}
    if _REFUSAL_RE.search(raw_str):
        return {'answer': None, 'answerClass': 'refusal'}
    words = cleaned.lower().split(' ')
    if probe.get('normalizeAs') == 'word' and len(words) > 3:
        return {'answer': None, 'answerClass': 'invalid'}
    if probe.get('normalizeAs') == 'grapheme' and probe.get('language') != 'zh' and len(words[0]) > 1:
        single = next((w for w in words if len(w) == 1), None)
        if single:
            return {'answer': single, 'answerClass': 'valid'}
        return {'answer': None, 'answerClass': 'invalid'}
    return {'answer': words[0] or None, 'answerClass': 'valid' if words[0] else 'empty'}


def pamela_jsd(left_counts: dict[str, int], right_counts: dict[str, int]) -> float:
    """Exact upstream base-2 Jensen-Shannon divergence (unsmoothed, matching published EER calibration)."""
    l_total = sum(v for v in left_counts.values() if v > 0)
    r_total = sum(v for v in right_counts.values() if v > 0)
    if l_total <= 0 or r_total <= 0:
        return 1.0
    keys = set(left_counts.keys()) | set(right_counts.keys())
    div = 0.0
    for k in keys:
        p = max(0, left_counts.get(k, 0)) / l_total
        q = max(0, right_counts.get(k, 0)) / r_total
        m = 0.5 * (p + q)
        if p > 0:
            div += 0.5 * p * math.log2(p / m)
        if q > 0:
            div += 0.5 * q * math.log2(q / m)
    return max(0.0, min(1.0, div))


def model_vendor(model_id: str) -> str:
    raw = str(model_id or '').strip().lower()
    if '/' in raw:
        return raw.split('/', 1)[0]
    if raw.startswith(('claude',)):
        return 'anthropic'
    if raw.startswith(('gpt-', 'o1', 'o3', 'o4', 'chatgpt', 'codex')):
        return 'openai'
    if raw.startswith(('qwen', 'qwq')):
        return 'qwen'
    if raw.startswith(('deepseek',)):
        return 'deepseek'
    if raw.startswith(('gemini', 'gemma')):
        return 'google'
    if raw.startswith(('glm', 'chatglm')):
        return 'z-ai'
    if raw.startswith(('kimi', 'moonshot')):
        return 'moonshotai'
    if raw.startswith(('llama',)):
        return 'meta-llama'
    if raw.startswith(('grok',)):
        return 'x-ai'
    if raw.startswith(('mistral', 'mixtral', 'codestral')):
        return 'mistralai'
    if raw.startswith(('minimax',)):
        return 'minimax'
    return 'custom'


def model_basename(model_id: str) -> str:
    s = str(model_id or '').strip().lower()
    s = re.sub(r':latest$', '', s)
    parts = [p for p in s.split('/') if p]
    base = parts[-1] if parts else ''
    return base.replace('_', '-')


def resolve_claimed_reference(model_ids: list[str], claim: str) -> str | None:
    clean = str(claim or '').strip()
    if not clean:
        return None
    low = clean.lower()
    for mid in model_ids:
        if mid.lower() == low:
            return mid
    base = model_basename(clean)
    if not base:
        return None
    for mid in model_ids:
        if model_basename(mid) == base:
            return mid
    # Strip trailing date suffixes like -20260420 or -02-15 if needed
    short_base = re.sub(r'-(20\d{6}|\d{4}|\d{2}-\d{2}|high|medium|low)$', '', base)
    if short_base and short_base != base:
        for mid in model_ids:
            if model_basename(mid) == short_base:
                return mid
    return None


def identification_limit(p):
    """Resolve legacy options at the caller; low-level metering never imports a runner."""
    if p.get('versionCheck') is True:
        import version_verifier as vv
        return vv.budget(p)+vv.refill_limit(p)+int(p.get('versionKnowledge') is True)
    if p.get('sixChecks') is True:
        return SC.combined_limit(p)
    prof=IDENT_PROFILES.get(p.get('profile'),IDENT_PROFILES['quick'])
    is_db=p.get('engine')=='dubias' or (not p.get('engine') and (
        p.get('profile')=='dubias' or str(p.get('simScenario','')).startswith(('ds1214','gpt63','gemini4'))))
    n=3 if is_db else max(1,min(8,int(p.get('cells') or prof['cells'])))*max(1,min(15,int(p.get('samples') or prof['samples'])))
    return n + (TOKENIZER_MODEL['maximumProbes']+4 if p.get('mode','http')=='http' and p.get('includeTokenizer',True) else 0)


def estimate_ident_eta(
    *,
    mode: str = 'http',
    profile: str = 'standard',
    engine: str = 'pamela',
    include_tokenizer: bool = True,
    cli_agent: str = 'codex',
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Estimate blind attribution request count, duration range, and estimated finish clock."""
    m = str(mode or 'http').lower()
    eng = 'dubias' if str(engine or '').lower() == 'dubias' else 'pamela'
    if eng == 'dubias':
        beh_calls = 3
        tok_calls = TOKENIZER_MODEL["maximumProbes"]+4 if (m == 'http' and include_tokenizer) else 0
    else:
        prof = IDENT_PROFILES.get(str(profile or 'standard').lower(), IDENT_PROFILES['standard'])
        beh_calls = int(prof['cells']) * int(prof['samples'])
        tok_calls = TOKENIZER_MODEL["maximumProbes"]+4 if (m == 'http' and include_tokenizer) else 0
    total_steps = beh_calls + tok_calls

    if m == 'http':
        workers = 3 if eng == 'dubias' else 4
        per_min, per_max = (2.2, 5.5) if eng == 'dubias' else (0.7, 1.8)
    elif m == 'cli':
        workers = 3
        per_min, per_max = (2.5, 6.0) if str(cli_agent).lower() == 'ollama' else (5.0, 12.0)
    else:
        now = float(now_ts if now_ts is not None else time.time())
        return {
            'mode': m,
            'engine': eng,
            'profile': profile,
            'totalSteps': beh_calls,
            'minSec': 0,
            'maxSec': 0,
            'typicalSec': 0,
            'rangeText': '随桌面端对话实时回采',
            'typicalText': '实时回采',
            'estimatedFinishClock': time.strftime('%H:%M:%S', time.localtime(now)),
            'estimatedFinishMaxClock': time.strftime('%H:%M:%S', time.localtime(now)),
        }

    eff_batches = (beh_calls / workers) + (tok_calls / 4.0 if tok_calls else 0.0)
    min_sec = max(3, int(round(eff_batches * per_min)))
    max_sec = max(min_sec + 4, int(round(eff_batches * per_max)))
    typical_sec = int(round((min_sec + max_sec) / 2.0))
    now = float(now_ts if now_ts is not None else time.time())
    return {
        'mode': m,
        'engine': eng,
        'profile': profile,
        'totalSteps': total_steps,
        'minSec': min_sec,
        'maxSec': max_sec,
        'typicalSec': typical_sec,
        'rangeText': f'{PB._fmt_duration_zh(min_sec)} – {PB._fmt_duration_zh(max_sec)}',
        'typicalText': PB._fmt_duration_zh(typical_sec),
        'estimatedFinishClock': time.strftime('%H:%M:%S', time.localtime(now + typical_sec)),
        'estimatedFinishMaxClock': time.strftime('%H:%M:%S', time.localtime(now + max_sec)),
    }


def cli_pamela_prompt(probe: dict[str, str]) -> str:
    return '\n\n'.join((
        'This is one behavioral fingerprint probe. Do not use tools.',
        probe['system'],
        'Treat the following as the user question and make it your entire final answer:',
        probe['prompt'],
    ))


# ---------------------------------------------------------------------------
# Dubias Bayesian Tokenizer Posterior (exact port of shared/tokenizer-posterior.ts)
# ---------------------------------------------------------------------------
def _log_sum_exp(values: list[float]) -> float:
    if not values:
        return -math.inf
    top = max(values)
    if top == -math.inf:
        return -math.inf
    return top + math.log(sum(math.exp(v - top) for v in values))


def _log_geometric(distance: int, p: float) -> float:
    return math.log((1.0 - p) / (1.0 + p)) + abs(distance) * math.log(p)


def _log_residual(distance: int, rate: float) -> float:
    return _log_sum_exp([
        math.log(1.0 - rate) + _log_geometric(distance, TOKENIZER_MODEL['narrow']),
        math.log(rate) + _log_geometric(distance, TOKENIZER_MODEL['wide']),
        math.log(TOKENIZER_MODEL['floor']),
    ])


def _nearest(delta: int, allowed: list[int]) -> int:
    best = None
    best_abs = math.inf
    for val in allowed:
        d = delta - val
        ad = abs(d)
        if ad < best_abs:
            best_abs = ad
            best = d
    return int(best if best is not None else delta)


class _PreparedTokenizerBank:
    def __init__(self, bank: dict[str, Any]):
        self.bank = bank
        self.probes: list[dict[str, Any]] = bank.get('probes') or []
        self.classes: list[dict[str, Any]] = bank.get('classes') or []
        self.api_models: list[dict[str, Any]] = bank.get('api_models') or []
        self.index: dict[str, int] = {p['id']: j for j, p in enumerate(self.probes)}
        self.values: list[list[list[int]]] = []
        for item in self.classes:
            alts = item.get('alternatives') or {}
            row: list[list[int]] = []
            for j, val in enumerate(item['counts']):
                alt = alts.get(str(j))
                row.append(list(alt) if isinstance(alt, list) and alt else [int(val)])
            self.values.append(row)

        self.alien_scale: list[float] = []
        for j in range(len(self.probes)):
            col = sorted(int(item['counts'][j]) for item in self.classes)
            med = col[len(col) // 2] if col else 10
            self.alien_scale.append(math.exp(-1.0 / max(1.5, TOKENIZER_MODEL['alienSpread'] * med)))

        self._density_cache: dict[float, list[float]] = {}
        self._plan_tables: list[dict[str, Any]] | None = None
        self._initial_plans: dict[int, list[str]] = {}

    def _density_of(self, distance: int, rate: float) -> float:
        table = self._density_cache.get(rate)
        if table is None:
            table = [math.exp(_log_residual(d, rate)) for d in range(512)]
            self._density_cache[rate] = table
        ad = abs(distance)
        return table[ad] if ad < 512 else math.exp(_log_residual(ad, rate))

    def _roots_of(self, atom_kind: str, c: int, j: int) -> list[float]:
        if self._plan_tables is None:
            tables = []
            for p_idx in range(len(self.probes)):
                vals = [row[p_idx][0] for row in self.values]
                low = min(vals) - _PLAN_WINDOW
                size = max(vals) + _PLAN_WINDOW - low + 1
                tables.append({'low': low, 'size': size, 'roots': {}})
            self._plan_tables = tables
        plan = self._plan_tables[j]
        key = f'{atom_kind}:{c}'
        cached = plan['roots'].get(key)
        if cached is not None:
            return cached
        low = plan['low']
        size = plan['size']
        if atom_kind != 'alien':
            rate = _PLAN_RATE[atom_kind]
            target = self.values[c][j][0]
            raw = [self._density_of((low + i) - target, rate) for i in range(size)]
        else:
            scale = self.alien_scale[j]
            col_targets = [row[j][0] for row in self.values]
            raw = []
            for i in range(size):
                y = low + i
                raw.append(sum(math.exp(_log_geometric(y - t, scale)) for t in col_targets))
        norm = sum(raw) or 1.0
        roots = [math.sqrt(v / norm) for v in raw]
        plan['roots'][key] = roots
        return roots

    def posterior(self, observations: list[dict[str, Any]]) -> dict[str, Any] | None:
        rows: list[tuple[int, int]] = []
        for obs in observations:
            pid = obs.get('probe')
            toks = int(obs.get('tokens') or 0)
            if pid is None:
                rows.append((-1, toks))
            else:
                j = self.index.get(pid)
                if j is None:
                    raise ValueError(f'Unknown tokenizer probe id: {pid}')
                rows.append((j, toks))

        first_baseline = next((toks for j, toks in rows if j == -1), None)
        if first_baseline is None:
            return None

        size = len(self.classes)
        win = TOKENIZER_MODEL['offsetWindow']
        offsets = [first_baseline - win + i for i in range(2 * win + 1)]
        offset_prior = -math.log(2 * win + 1)

        def class_evidence(c: int, grid: tuple[tuple[float, float], ...]) -> tuple[float, int]:
            terms: list[float] = []
            best_log = -math.inf
            best_off = first_baseline
            c_vals = self.values[c]
            for off in offsets:
                residuals = [
                    _nearest(toks - off, [0] if j == -1 else c_vals[j])
                    for j, toks in rows
                ]
                for rate, weight in grid:
                    ll = 0.0
                    for idx, res in enumerate(residuals):
                        r = _BASELINE_RATE if rows[idx][0] == -1 else rate
                        ll += _log_residual(res, r)
                    terms.append(offset_prior + math.log(weight) + ll)
                    if ll > best_log:
                        best_log = ll
                        best_off = off
            return _log_sum_exp(terms), best_off

        def alien_evidence() -> float:
            terms: list[float] = []
            floor = TOKENIZER_MODEL['floor']
            for off in offsets:
                total = offset_prior
                for j, toks in rows:
                    if j == -1:
                        total += _log_residual(toks - off, _BASELINE_RATE)
                    else:
                        sc = self.alien_scale[j]
                        dens = sum(
                            math.exp(_log_geometric(_nearest(toks - off, self.values[c][j]), sc))
                            for c in range(size)
                        ) / size
                        total += math.log(dens + floor)
                terms.append(total)
            return _log_sum_exp(terms)

        prior = TOKENIZER_MODEL['prior']
        known = [class_evidence(c, TOKENIZER_MODEL['knownRates']) for c in range(size)]
        relative = [class_evidence(c, TOKENIZER_MODEL['relativeRates']) for c in range(size)]
        log_known = [math.log(prior['known'] / size) + item[0] for item in known]
        log_rel = [math.log(prior['relative'] / size) + item[0] for item in relative]
        log_alien = math.log(prior['alien']) + alien_evidence()

        evidence = _log_sum_exp(log_known + log_rel + [log_alien])
        probe_rows = [(j, toks) for j, toks in rows if j != -1]

        class_scores: list[dict[str, Any]] = []
        labs_map: dict[str, dict[str, Any]] = {}
        for c, item in enumerate(self.classes):
            exact = math.exp(log_known[c] - evidence)
            rel = math.exp(log_rel[c] - evidence)
            off = known[c][1]
            matched = sum(1 for j, toks in probe_rows if _nearest(toks - off, self.values[c][j]) == 0)
            class_scores.append({
                'id': item['id'],
                'lab': item['lab'],
                'labName': item['lab_name'],
                'series': item.get('series_zh') or item.get('series') or item['id'],
                'exact': round(exact, 6),
                'related': round(rel, 6),
                'total': round(exact + rel, 6),
                'matched': matched,
                'compared': len(probe_rows),
                'overhead': off,
                'members': (item.get('members') or [])[:4],
            })
            lab_key = item['lab']
            entry = labs_map.get(lab_key)
            if entry is None:
                entry = {'lab': lab_key, 'labName': item['lab_name'], 'total': 0.0}
                labs_map[lab_key] = entry
            entry['total'] += exact + rel

        class_scores.sort(key=lambda x: x['exact'] + x['related'], reverse=True)
        labs_list = [
            {'lab': v['lab'], 'labName': v['labName'], 'total': round(v['total'], 6)}
            for v in sorted(labs_map.values(), key=lambda x: x['total'], reverse=True)
        ]
        alien = math.exp(log_alien - evidence)
        unknown = alien + sum(cs['related'] for cs in class_scores)

        return {
            'classes': class_scores,
            'labs': labs_list,
            'alien': round(alien, 6),
            'unknown': round(min(1.0, unknown), 6),
            'answered': len(probe_rows),
        }

    def next_probes(
        self,
        posterior: dict[str, Any] | None,
        asked: set[str],
        count: int = 4,
    ) -> list[str]:
        if posterior is None and not asked and count in self._initial_plans:
            return list(self._initial_plans[count])

        pos = {item['id']: c for c, item in enumerate(self.classes)}
        if posterior is not None:
            scores = posterior['classes'][: TOKENIZER_MODEL['planned']]
        else:
            scores = [{'id': item['id'], 'exact': 1.0, 'related': 0.0} for item in self.classes]

        atoms: list[tuple[str, float, str, int]] = []
        for s in scores:
            c = pos[s['id']]
            atoms.append((s['id'], float(s['exact']), 'known', c))
            if float(s.get('related') or 0.0) > 0:
                atoms.append(('unknown', float(s['related']), 'relative', c))
        if posterior is not None and float(posterior.get('alien') or 0.0) > 0:
            atoms.append(('unknown', float(posterior['alien']), 'alien', -1))

        total_w = sum(a[1] for a in atoms) or 1.0
        pairs: list[tuple[int, int, float]] = []
        for a in range(len(atoms)):
            ga, wa = atoms[a][0], atoms[a][1]
            for b in range(a + 1, len(atoms)):
                if ga != atoms[b][0]:
                    pairs.append((a, b, math.sqrt(wa * atoms[b][1]) / total_w))

        candidates = [(p['id'], j) for j, p in enumerate(self.probes) if p['id'] not in asked]
        if not candidates or not pairs:
            return []

        coeffs: dict[str, list[float]] = {}
        mul = operator.mul
        for pid, j in candidates:
            roots = [self._roots_of(kind, c, j) for _, _, kind, c in atoms]
            coeffs[pid] = [sum(map(mul, roots[a], roots[b])) for a, b, _ in pairs]

        remaining = [1.0] * len(pairs)
        chosen: list[str] = []
        while len(chosen) < count:
            best_id = None
            best_gain = -1.0
            for pid, _ in candidates:
                if pid in chosen:
                    continue
                bc = coeffs[pid]
                gain = sum(pairs[t][2] * remaining[t] * (1.0 - bc[t]) for t in range(len(pairs)))
                if gain > best_gain:
                    best_gain = gain
                    best_id = pid
            if best_id is None or best_gain < TOKENIZER_MODEL['minimumGain']:
                break
            chosen.append(best_id)
            bc = coeffs[best_id]
            for t in range(len(pairs)):
                remaining[t] *= bc[t]

        if posterior is None and not asked:
            self._initial_plans[count] = list(chosen)
        return chosen

    def expected_classes(self, model: str) -> dict[str, Any] | None:
        clean = re.sub(r':.*$', '', re.sub(r'^.*/', '', str(model or '').strip().lower()))
        if not clean:
            return None
        clean = DD.DUBIAS_MODEL_ALIASES.get(clean, clean)
        for entry in self.api_models:
            if re.search(entry['pattern'], clean, re.IGNORECASE):
                return {
                    'expected': [entry['class']] if entry.get('class') else [],
                    'vendor': entry['vendor'],
                    'firstParty': True,
                }
        matched = [
            item for item in self.classes
            if any(re.search(alias, clean, re.IGNORECASE) for alias in (item.get('aliases') or []))
        ]
        if matched:
            return {
                'expected': [m['id'] for m in matched],
                'vendor': matched[0]['lab_name'],
                'firstParty': False,
            }
        return None

    def verdict(self, posterior: dict[str, Any], claimed_model: str = '') -> dict[str, Any]:
        classes = posterior['classes']
        by_exact = max(classes, key=lambda x: x['exact'])
        by_rel = max(classes, key=lambda x: x['related'])
        if by_exact['exact'] >= posterior['unknown']:
            kind, top, conf = 'exact', by_exact, by_exact['exact']
        elif by_rel['related'] >= posterior['alien']:
            kind, top, conf = 'related', by_rel, by_rel['related']
        else:
            kind, top, conf = 'unknown', classes[0], posterior['unknown']

        exp = self.expected_classes(claimed_model) if claimed_model else None
        claim_check = None
        if exp is not None:
            if exp['expected']:
                prob = sum(
                    s['exact'] + (0.0 if exp['firstParty'] else s['related'])
                    for s in classes if s['id'] in exp['expected']
                )
            else:
                # Closed-source vendor without public tokenizer (e.g., Anthropic Claude, xAI Grok)
                prob = float(posterior['unknown'])
            prob = round(max(0.0, min(1.0, prob)), 4)
            status = 'consistent' if prob >= 0.9 else ('inconsistent' if prob <= 0.1 else 'uncertain')
            claim_check = {**exp, 'probability': prob, 'status': status}

        return {
            'kind': kind,
            'top': top,
            'confidence': round(float(conf), 4),
            'claim': claim_check,
        }


# ---------------------------------------------------------------------------
# Reference Bank Manager + Blind Model Attribution Engine
# ---------------------------------------------------------------------------
class ModelIdentifier:
    """Manages built-in Pamela + Dubias banks + isolated custom enrolled bank and runs blind identification."""

    def __init__(
        self,
        *,
        custom_bank_path: Path,
        runs_store_path: Path,
        pamela_path: Path = PAMELA_BANK_PATH,
        tokenizer_path: Path = TOKENIZER_BANK_PATH,
        snapshots_store_path: Path | None = None,
        bank_updates_dir: Path | None = None,
        follow_live_audit_home: bool = False,
    ):
        self._follow_live_audit_home=follow_live_audit_home
        self._version_audit_path=None
        self._legacy_root=None
        self.custom_bank_path = Path(custom_bank_path)
        self.runs_store_path = Path(runs_store_path)
        self.snapshots_store_path = Path(snapshots_store_path) if snapshots_store_path else self.runs_store_path.with_name('ident-snapshots.json')
        self.groups_store_path = self.runs_store_path.with_name('fingerprint-groups.json')
        self.specific_runs_store_path = self.runs_store_path.with_name('specific-runs.json')
        self.bank_updates_dir = Path(bank_updates_dir) if bank_updates_dir else self.runs_store_path.with_name('bank-updates')
        self._bundled_tokenizer_path = Path(tokenizer_path)
        self._lock = threading.RLock()

        self.pamela: dict[str, Any] = json.loads(Path(pamela_path).read_text(encoding='utf-8'))
        self.tokenizer_raw: dict[str, Any] = json.loads(self._bundled_tokenizer_path.read_text(encoding='utf-8'))
        self.tok_bank = _PreparedTokenizerBank(self.tokenizer_raw)
        self.dubias = DD.DubiasDetector()
        self._dubias_demo_samples: dict[str, Any] = {}
        if DD.DEMO_SAMPLES_PATH.is_file():
            try:
                self._dubias_demo_samples = json.loads(DD.DEMO_SAMPLES_PATH.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                self._dubias_demo_samples = {}

        self.custom_models: dict[str, dict[str, Any]] = {}
        self.ident_runs: list[dict[str, Any]] = []
        self.specific_runs: list[dict[str, Any]] = []
        self.ident_snapshots: dict[str, dict[str, Any]] = {}
        self.groups: list[dict[str, Any]] = []
        self.bank_update_state: dict[str, Any] = {'active': None, 'previous': None}
        self._load_state()

    @property
    def version_audit_path(self):
        return self._version_audit_path or self.runs_store_path.with_name('version-audit.sqlite3')

    @version_audit_path.setter
    def version_audit_path(self, value):
        """Use the host's existing explicit durable V3 directory, never the demo fixture.

        Live starts with a temporary monitor store. Only after the host binds its
        persistent audit path is the fingerprint catalogue ready. Stand-alone
        callers which specify their own paths retain the previous behavior.
        """
        target=Path(value)
        with self._lock:
            if self._follow_live_audit_home:
                if self._version_audit_path is not None:
                    if target!=self._version_audit_path:
                        raise ValueError('运行期间不能切换审计目录')
                    return
                self._legacy_root=target.parent
                base=target.parent/'fingerprint-local-v1'
                self.custom_bank_path=base/'custom-fingerprint-bank.json'
                self.runs_store_path=base/'ident-runs.json'
                self.groups_store_path=base/'fingerprint-groups.json'
                self.snapshots_store_path=base/'ident-snapshots.json'
                self.specific_runs_store_path=base/'specific-runs.json'
                self.bank_updates_dir=base/'bank-updates'
                self._load_state()
            self._version_audit_path=target

    def _load_state(self) -> None:
        self._files=JsonFiles(self.runs_store_path.parent,self._legacy_root)
        self.custom_models=self._files.load(self.custom_bank_path,'models',dict)
        self.ident_runs=self._files.load(self.runs_store_path,'runs',list)[:20]
        self.specific_runs=self._files.load(self.specific_runs_store_path,'runs',list)[:20]
        self.ident_snapshots=self._files.load(self.snapshots_store_path,'snapshots',dict)
        self.groups=self._files.load(self.groups_store_path,'groups',list)
        for group in self.groups:
            group['channel']=self.normalize_channel(group.get('channel'))
        # Group associations have a single durable authority: the atomically replaced
        # group file. Rebuild the in-memory index, never double-write grouped pins.
        for item in self.ident_runs + self.specific_runs:
            if not item.get('context'):
                item.update(historyTier='pending', canSnapshot=False, canSaveTrustedBaseline=False)
        self.ident_snapshots = {k:v for k,v in self.ident_snapshots.items() if not k.startswith('group:')}
        for group in self.groups:
            for model in group.get('models') or []:
                for snap in [model.get('snapshot'),model.get('specificSnapshot'),*(model.get('snapshots') or [])]:
                    if isinstance(snap,dict) and 'tier' not in snap:
                        snap['tier']='pending'
                snap=model.get('snapshot')
                if snap and snap.get('channelKey') and snap.get('tier')!='pending':
                    self.ident_snapshots[snap['channelKey']]=snap
        for snap in self.ident_snapshots.values():
            if isinstance(snap,dict):
                snap.setdefault('tier','pending')
        upd_state_path=self.bank_updates_dir/'state.json'
        raw=self._files.load(upd_state_path,None,dict)
        self.bank_update_state={'active':None,'previous':None}
        if raw:
            try:
                self.bank_update_state.update(active=raw.get('active') if isinstance(raw.get('active'),dict) else None,
                    previous=raw.get('previous') if isinstance(raw.get('previous'),dict) else None)
                if isinstance(raw.get('commitEtag'),str):
                    self.bank_update_state['commitEtag']=raw['commitEtag']
                self._apply_bank_entry(self.bank_update_state.get('active'))
            except (OSError,ValueError,TypeError,RuntimeError,KeyError):
                self._files.blocked.add(upd_state_path)
                self.bank_update_state={'active':None,'previous':None}
                self._apply_bank_entry(None)

    def _apply_bank_entry(self, entry: dict[str, Any] | None) -> None:
        """Hot-load either an updated Dubias bank entry or revert cleanly to bundled banks."""
        if entry and entry.get('detectorPath'):
            det_p = Path(entry['detectorPath'])
            if not det_p.is_file() or entry.get('sha256') and self._file_digests(det_p)[0]!=entry['sha256']:
                raise ValueError('本地参考版本或摘要不符')
            if det_p.is_file():
                det = DD.DubiasDetector(detector_path=det_p)
                det._ensure_loaded()
                self.dubias = det
            else:
                self.dubias = DD.DubiasDetector()
        else:
            self.dubias = DD.DubiasDetector()

        if entry and entry.get('tokenizerPath'):
            tok_p = Path(entry['tokenizerPath'])
            if not tok_p.is_file() or entry.get('tokenizerSha256') and self._file_digests(tok_p)[0]!=entry['tokenizerSha256']:
                raise ValueError('本地词表版本或摘要不符')
            if tok_p.is_file():
                tok_raw = json.loads(tok_p.read_text(encoding='utf-8'))
                self.tokenizer_raw = tok_raw
                self.tok_bank = _PreparedTokenizerBank(tok_raw)
                return
        self.tokenizer_raw = json.loads(self._bundled_tokenizer_path.read_text(encoding='utf-8'))
        self.tok_bank = _PreparedTokenizerBank(self.tokenizer_raw)

    @staticmethod
    def _stage_reference(path, content):
        # A concurrent reader or a failed prior update must never lose its file.
        try:
            with path.open('xb') as f:
                f.write(content)
                f.flush()
                os.fsync(f.fileno())
        except FileExistsError:
            if path.is_symlink() or path.read_bytes()!=content:
                raise ValueError('同名参考文件内容不符，已保留原件') from None

    def _commit_bank_state(self, state, *, activate=False, prepared=None):
        with self._lock:
            prior=(self.bank_update_state,self.dubias,self.tokenizer_raw,self.tok_bank)
            try:
                self.bank_update_state=state
                if activate:
                    self._apply_bank_entry(state.get('active'))
                elif prepared is not None:
                    det,raw,tok=prepared
                    if det is not None:
                        self.dubias=det
                    if raw is not None and tok is not None:
                        self.tokenizer_raw,self.tok_bank=raw,tok
                self._save_bank_update_state()
            except Exception:
                self.bank_update_state,self.dubias,self.tokenizer_raw,self.tok_bank=prior
                raise

    def _save_bank_update_state(self) -> None:
        self._files.save(self.bank_updates_dir/'state.json',self.bank_update_state)

    def _save_collection(self, path, key, values):
        self._files.save(path,{'schemaVersion':1,'updatedAt':time.strftime('%Y-%m-%dT%H:%M:%S'),key:values})

    def _save_snapshots(self) -> None:
        self._save_collection(self.snapshots_store_path,'snapshots',
                              {k:v for k,v in self.ident_snapshots.items() if not k.startswith('group:')})

    def _save_groups(self) -> None:
        self._save_collection(self.groups_store_path,'groups',self.groups)

    def _save_specific_runs(self) -> None:
        self._save_collection(self.specific_runs_store_path,'runs',self.specific_runs[:20])

    def record_specific_run(self, run: dict[str, Any]) -> None:
        with self._lock:
            previous=self.specific_runs
            self.specific_runs=[run,*previous[:19]]
            try:
                self._save_specific_runs()
            except Exception:
                self.specific_runs=previous
                raise

    def save_group_specific_snapshot(
        self,
        group_id: str,
        model_id: str,
        run_id: str,
        *,
        channel: str = '',
    ) -> dict[str, Any]:
        """Pin a completed specific verification run's capability matrix & purity baseline under (group, model)."""
        gid = str(group_id or '').strip()
        mid = str(model_id or '').strip()
        with self._lock:
            run = next((r for r in self.specific_runs if r.get('id') == run_id), None)
            if not run:
                raise ValueError('未找到对应的专项核验记录')
            grp = next((g for g in self.groups if g.get('id') == gid), None)
            mdl = next((m for m in ((grp or {}).get('models') or []) if m.get('id') == mid), None)
            if not grp or not mdl:
                raise ValueError('找不到目标分组或模型，请先新建或选择分组下的模型')
            grp_ch = self.normalize_channel(grp.get('channel'))
            if str(channel or '').strip() and grp_ch != self.normalize_channel(channel):
                raise ValueError('目标分组不属于当前渠道，请重新选择或创建分组')
            tier = FE.check_link(self, run, gid, mid, channel)
            pol = run.get('pollution') or {}
            snap = {
                'tier': tier, 'context': dict(run['context']),
                'runId': run['id'],
                'savedAt': time.strftime('%Y-%m-%d %H:%M:%S'),
                'timestamp': run.get('timestamp') or '',
                'claimedModel': run.get('claimedModel') or '',
                'protocol': run.get('protocol') or '',
                'profileId': (run.get('profile') or {}).get('id') or '',
                'verdict': run.get('verdict') or '',
                'verdictLabel': run.get('verdictLabel') or '',
                'capabilityMatrix': dict(run.get('capabilityMatrix') or {}),
                'pollutionVerdict': pol.get('verdict') or '',
                'cleanBaselineTokens': pol.get('cleanBaselineTokens'),
                'estimatedInjectedTokens': pol.get('estimatedInjectedTokens'),
                'evidenceDigest': run.get('evidenceDigest') or '',
            }
            old = mdl.get('specificSnapshot')
            if old and old.get('tier') not in ('pending',tier):
                raise ValueError('演示与正式快照必须分组保存')
            mdl['specificSnapshot'] = snap
            try:
                self._save_groups()
            except Exception:
                mdl['specificSnapshot']=old
                raise
            return json.loads(json.dumps(snap, ensure_ascii=False))

    def build_specific_snapshot_compare(
        self,
        group_id: str,
        model_id: str,
        specific_run: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Compare a specific run against the pinned group/model specificSnapshot (detect modality strip or new injection)."""
        grp, mdl = self.get_group_model(group_id, model_id)
        if not grp or not mdl:
            return None
        snap = mdl.get('specificSnapshot')
        if not isinstance(snap, dict) or snap.get('runId') == specific_run.get('id'):
            return None

        if not FE.compatible(snap, specific_run, strict=True):
            return None
        old_mat = snap.get('capabilityMatrix') or {}
        cur_mat = specific_run.get('capabilityMatrix') or {}
        regressions: list[str] = []
        improvements: list[str] = []
        for k in sorted(set(old_mat) | set(cur_mat)):
            o, c = old_mat.get(k), cur_mat.get(k)
            if o == 'native_pass' and c in ('capability_fail', 'pipeline_suspect'):
                regressions.append(f'{k} 从原生通过退化为 {c}')
            elif o in ('boundary_consistent', 'capability_fail') and c == 'unexpected_pass':
                regressions.append(f'{k} 突然出现越界能力')
            elif o in ('capability_fail', 'pipeline_suspect') and c == 'native_pass':
                improvements.append(f'{k} 恢复为原生通过')

        pol = specific_run.get('pollution') or {}
        old_pol = str(snap.get('pollutionVerdict') or '')
        cur_pol = str(pol.get('verdict') or '')
        old_base = snap.get('cleanBaselineTokens')
        cur_base = pol.get('cleanBaselineTokens')
        base_delta = (cur_base - old_base) if (isinstance(cur_base, int) and isinstance(old_base, int)) else None

        if old_pol == 'clean' and cur_pol == 'context_polluted':
            regressions.append('上下文从纯净变为检测到污染（疑似新增隐形注入或会话串台）')
        elif base_delta is not None and base_delta >= 120:
            regressions.append(f'空载输入基线暴涨 +{base_delta} tok（{old_base} → {cur_base}）')

        valid_media = {'native_pass','boundary_consistent','capability_fail','pipeline_suspect','unexpected_pass'}
        common = [k for k in old_mat if old_mat[k] in valid_media and cur_mat.get(k) in valid_media]
        if not common and base_delta is None and not regressions:
            status, label, summary = 'insufficient', '缺少可比较证据', '没有同一环境下的有效同项对照。'
        elif regressions:
            status, label = 'alert', '较专项快照发生退化/新增污染'
            summary = f'对比「{grp["name"]} / {mdl["name"]}」专项快照（{snap.get("savedAt", "")}）：' + '；'.join(regressions) + '。'
        elif improvements:
            status, label = 'ok', '较专项快照能力恢复'
            summary = f'对比「{grp["name"]} / {mdl["name"]}」专项快照：' + '；'.join(improvements) + '。'
        else:
            status, label = 'ok', '与专项快照基线一致'
            delta_str = f'（空载基线 {base_delta:+d} tok）' if base_delta is not None else ''
            summary = f'对比「{grp["name"]} / {mdl["name"]}」专项快照（{snap.get("savedAt", "")}）：多模态能力矩阵与上下文纯净度未见退化{delta_str}。'

        return {
            'groupId': grp['id'],
            'groupName': grp['name'],
            'modelId': mdl['id'],
            'modelName': mdl['name'],
            'snapshotRunId': snap.get('runId') or '',
            'snapshotSavedAt': snap.get('savedAt') or '',
            'status': status,
            'statusLabel': label,
            'regressions': regressions,
            'baselineDelta': base_delta,
            'summary': summary,
        }

    @staticmethod
    def _clean_label(raw: Any, label: str, max_len: int) -> str:
        clean = re.sub(r'[\r\n\t]+', ' ', str(raw or '')).strip()
        if not clean:
            raise ValueError(f'请输入{label}')
        if len(clean) > max_len:
            raise ValueError(f'{label}长度不能超过 {max_len} 个字符')
        if 'sk-' in clean.lower() or 'bearer ' in clean.lower():
            raise ValueError(f'{label}不能包含密钥内容')
        return clean

    @staticmethod
    def normalize_channel(raw: Any = '') -> str:
        s = re.sub(r'[\r\n\t]+', ' ', str(raw or '')).strip().lower()
        if not s:
            return 'http:go'
        # On the former group editor, custom provider IDs were prefixed twice.
        # Only the exact generated ID syntax is an alias, never a hostname or label.
        if re.fullmatch(r'http:custom:cp_(?:[a-f0-9]{8}|[a-f0-9]{16}_[a-f0-9]{16})',s):
            return 'http:'+s.rsplit(':',1)[1]
        if s in ('go', 'd1', 'custom'):
            return f'http:{s}'
        return s

    @classmethod
    def resolve_payload_channel(cls, payload: dict[str, Any] | None) -> str:
        p = payload or {}
        if p.get('channel'):
            return cls.normalize_channel(p.get('channel'))
        mode = str(p.get('mode') or 'http').strip().lower()
        if mode == 'cli':
            cli = str(p.get('cliAgent') or 'codex').strip().lower() or 'codex'
            return f'cli:{cli}'
        if mode == 'desktop':
            cli = str(p.get('client') or p.get('cliAgent') or 'antigravity').strip().lower() or 'antigravity'
            return f'desktop:{cli}'
        prov = str(p.get('provider') or 'go').strip().lower() or 'go'
        return f'http:{prov}'

    def list_groups(self, channel: str | None = None) -> list[dict[str, Any]]:
        ch = self.normalize_channel(channel) if (channel is not None and str(channel).strip()) else None
        with self._lock:
            out = []
            for g in self.groups:
                g_ch = self.normalize_channel(g.get('channel'))
                if ch is not None and g_ch != ch:
                    continue
                item = json.loads(json.dumps(g, ensure_ascii=False))
                item['channel'] = g_ch
                out.append(item)
            return out

    def get_group_model(
        self,
        group_id: str,
        model_id: str,
        *,
        channel: str | None = None,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        gid = str(group_id or '').strip()
        mid = str(model_id or '').strip()
        ch = self.normalize_channel(channel) if (channel is not None and str(channel).strip()) else None
        if not gid:
            return None, None
        with self._lock:
            grp = next((g for g in self.groups if g.get('id') == gid), None)
            if not grp:
                return None, None
            g_ch = self.normalize_channel(grp.get('channel'))
            if ch is not None and g_ch != ch:
                return None, None
            mdl = next((m for m in (grp.get('models') or []) if m.get('id') == mid), None) if mid else None
            grp_copy = json.loads(json.dumps(grp, ensure_ascii=False))
            grp_copy['channel'] = g_ch
            return grp_copy, (json.loads(json.dumps(mdl, ensure_ascii=False)) if mdl else None)

    def create_group(self, name: str, *, channel: str = '') -> dict[str, Any]:
        clean = self._clean_label(name, '分组名称', 40)
        ch = self.normalize_channel(channel)
        with self._lock:
            if any(
                self.normalize_channel(g.get('channel')) == ch
                and str(g.get('name') or '').casefold() == clean.casefold()
                for g in self.groups
            ):
                raise ValueError(f'当前渠道下分组「{clean}」已存在')
            grp = {
                'id': f'grp-{uuid.uuid4().hex[:8]}',
                'channel': ch,
                'name': clean,
                'createdAt': time.strftime('%Y-%m-%d %H:%M:%S'),
                'models': [],
            }
            self.groups.append(grp)
            try:
                self._save_groups()
            except Exception:
                self.groups.pop()
                raise
            return json.loads(json.dumps(grp, ensure_ascii=False))

    def delete_group(self, group_id: str) -> bool:
        gid = str(group_id or '').strip()
        with self._lock:
            idx = next((i for i, g in enumerate(self.groups) if g.get('id') == gid), -1)
            if idx < 0:
                return False
            original=self.groups.pop(idx)
            try:
                self._save_groups()
            except Exception:
                self.groups.insert(idx,original)
                raise
            prefix = f'group:{gid}::'
            for k in [k for k in self.ident_snapshots if k.startswith(prefix)]:
                del self.ident_snapshots[k]
            return True

    def create_group_model(self, group_id: str, name: str) -> tuple[dict[str, Any], dict[str, Any]]:
        gid = str(group_id or '').strip()
        clean = self._clean_label(name, '模型名称', 80)
        with self._lock:
            grp = next((g for g in self.groups if g.get('id') == gid), None)
            if not grp:
                raise ValueError('未找到指定分组')
            models = grp.setdefault('models', [])
            if any(str(m.get('name') or '').casefold() == clean.casefold() for m in models):
                raise ValueError(f'分组「{grp["name"]}」下已存在模型「{clean}」')
            mdl = {
                'id': f'mdl-{uuid.uuid4().hex[:8]}',
                'name': clean,
                'createdAt': time.strftime('%Y-%m-%d %H:%M:%S'),
                'snapshot': None,
                'snapshots': [],
                'probeBaselines': {},
                'probeBaseline': None,
            }
            models.append(mdl)
            try:
                self._save_groups()
            except Exception:
                models.pop()
                raise
            return json.loads(json.dumps(mdl, ensure_ascii=False)), json.loads(json.dumps(grp, ensure_ascii=False))

    def delete_group_model(self, group_id: str, model_id: str) -> bool:
        gid = str(group_id or '').strip()
        mid = str(model_id or '').strip()
        with self._lock:
            grp = next((g for g in self.groups if g.get('id') == gid), None)
            if not grp:
                return False
            models = grp.get('models') or []
            idx = next((i for i, m in enumerate(models) if m.get('id') == mid), -1)
            if idx < 0:
                return False
            original=models.pop(idx)
            try:
                self._save_groups()
            except Exception:
                models.insert(idx,original)
                raise
            ck=self._channel_key('','','',group_id=gid,group_model_id=mid)
            self.ident_snapshots.pop(ck,None)
            return True

    def save_group_probe_baseline(self, group_id: str, model_id: str, snap: dict[str, Any]) -> dict[str, Any] | None:
        gid = str(group_id or '').strip()
        mid = str(model_id or '').strip()
        if not gid or not mid or not isinstance(snap, dict):
            return None
        with self._lock:
            grp = next((g for g in self.groups if g.get('id') == gid), None)
            if not grp:
                return None
            mdl = next((m for m in (grp.get('models') or []) if m.get('id') == mid), None)
            if not mdl:
                return None
            suite = str(snap.get('suite') or 'quick')
            entry = json.loads(json.dumps(snap, ensure_ascii=False))
            previous=dict(mdl)
            mdl['probeBaselines']={**(mdl.get('probeBaselines') or {}),suite:entry}
            mdl['probeBaseline']=entry
            try:
                self._save_groups()
            except Exception:
                mdl.clear()
                mdl.update(previous)
                raise
            return entry

    def build_probe_snapshot_compare(self, group_id: str, model_id: str, probe_run: dict[str, Any]) -> dict[str, Any] | None:
        grp, mdl = self.get_group_model(group_id, model_id)
        if not grp or not mdl:
            return None
        snap = mdl.get('snapshot')
        if not isinstance(snap, dict):
            return None

        if probe_run.get('context') and not FE.compatible(snap, probe_run):
            return None
        if not probe_run.get('context') and probe_run.get('simulated') != (snap.get('tier')=='demo'):
            return None
        snap_target = str(snap.get('top1Model') or snap.get('claimedModel') or '').strip()
        snap_claimed = str(snap.get('claimedModel') or '').strip()
        probe_resp = [str(m).strip() for m in (probe_run.get('responseModels') or []) if str(m).strip()]
        model_matched: bool | None = None
        if snap_target and probe_resp:
            model_matched = all(model_basename(m) == model_basename(snap_target) for m in probe_resp)
        elif snap_claimed and probe_resp:
            model_matched = all(model_basename(m) == model_basename(snap_claimed) for m in probe_resp)

        snap_tok_top = str(snap.get('tokTopId') or '').strip()
        snap_tok_vec = list(snap.get('tokenizerVector') or [])
        probe_tok_vec = list(probe_run.get('tokenizerVector') or [])
        diff = probe_run.get('baselineDiff') or {}
        tok_matched: bool | None = diff.get('tokenizerMatched')
        if tok_matched is None and snap_tok_vec and probe_tok_vec:
            tok_matched = (snap_tok_vec == probe_tok_vec)

        snap_tasks = snap.get('taskItems') if isinstance(snap.get('taskItems'), dict) else {}
        probe_items = probe_run.get('items') if isinstance(probe_run.get('items'), dict) else {}
        task_paired = None
        if (snap_tasks and probe_items and probe_run.get('seed') == snap.get('taskSeed')
                and snap.get('taskVersion')==SC.task_version() and probe_run.get('version')==BT.VERSION
                and (snap.get('tier')=='demo' or (probe_run.get('taskDesign') and probe_run['taskDesign']==snap.get('taskDesign')))):
            task_paired = BT.paired(snap_tasks, probe_items)

        snap_ms = snap.get('elapsedMs')
        probe_ms = probe_run.get('meanRequestMs')
        cap_score = probe_run.get('capabilityScore')
        failures = probe_run.get('transportFailures') or []
        over_budget = (probe_run.get('budgetAudit') or {}).get('over') or []

        notes: list[str] = []
        status = 'ok'
        if model_matched is False:
            status = 'alert'
            notes.append(f'探针响应模型 {", ".join(probe_resp)} 与快照 {snap_target or snap_claimed} 不一致')
        if tok_matched is False:
            status = 'alert'
            notes.append('分词向量较分组基线发生变化')
        if task_paired and task_paired.get('lost', 0) > 0:
            status = 'alert'
            notes.append(f'同题能力出现 {task_paired["lost"]} 题退步')
        elif diff and diff.get('lost', 0) > 0:
            status = 'alert'
            notes.append(f'同题基线对比出现 {diff["lost"]} 题退步')

        if status == 'ok' and (failures or over_budget or (cap_score is not None and cap_score < 100)):
            status = 'warn'
            if failures:
                notes.append('存在采样中断，未完成项不计错')
            elif over_budget:
                notes.append('响应输出超出设定上限')
            elif cap_score is not None and cap_score < 100:
                notes.append(f'本轮能力得分 {cap_score} 分')

        status_label = {'ok': '与分组快照一致', 'warn': '存在波动待核查', 'alert': '模型或能力偏离'}[status]
        if model_matched is None and tok_matched is None and not (task_paired or {}).get('pairs'):
            status, status_label, notes = 'insufficient', '缺少可比较证据', ['没有同一环境下的有效同题或计量对照']
        snap_time = str(snap.get('savedAt') or snap.get('timestamp') or '')
        if not notes:
            summary = f'已直接比对「{grp["name"]} / {mdl["name"]}」信道快照（{snap_time}）：响应模型与可用能力项一致。'
        else:
            summary = f'对比「{grp["name"]} / {mdl["name"]}」信道快照（{snap_time}）：' + '；'.join(notes) + '。'

        snap_task_valid = [v for v in snap_tasks.values() if isinstance(v, bool)]
        snap_cap_txt = (
            f'{sum(snap_task_valid)}/{len(snap_task_valid)} 题通过'
            if snap_task_valid
            else (snap.get('verdictLabel') or '身份快照（无能力题）')
        )
        cur_cap_txt = f'能力 {cap_score} 分' if cap_score is not None else '未判分'
        if task_paired and task_paired.get('pairs'):
            cur_cap_txt += f'（同题对→错 {task_paired["lost"]} · 错→对 {task_paired["gained"]}）'

        items = [
            {
                'label': '模型标识',
                'snapshot': snap_target or snap_claimed or '—',
                'current': ', '.join(probe_resp) if probe_resp else (probe_run.get('identityLabel') or '未上报'),
                'tone': 'alert' if model_matched is False else ('ok' if model_matched is True else 'muted'),
            },
            {
                'label': '分词特征',
                'snapshot': snap_tok_top or (' / '.join(str(x) for x in snap_tok_vec) if snap_tok_vec else '未采集'),
                'current': ' / '.join(str(x) for x in probe_tok_vec) if probe_tok_vec else '未上报',
                'tone': 'alert' if tok_matched is False else ('ok' if tok_matched is True or (probe_tok_vec and model_matched is not False) else 'muted'),
            },
            {
                'label': '能力表现',
                'snapshot': snap_cap_txt,
                'current': cur_cap_txt,
                'tone': 'alert' if (task_paired and task_paired.get('lost', 0) > 0) else ('warn' if (cap_score is not None and cap_score < 100) else ('ok' if cap_score == 100 else 'muted')),
            },
            {
                'label': '分布与耗时',
                'snapshot': f'{round(float(snap_ms))} ms' if isinstance(snap_ms, (int, float)) and snap_ms > 0 else '—',
                'current': (f'D_JS={probe_run["jsd"]:.3f} · ' if probe_run.get('jsd') is not None else '') + (f'{round(float(probe_ms))} ms' if isinstance(probe_ms, (int, float)) else '—'),
                'tone': 'warn' if over_budget else 'ok',
            },
        ]

        if status=='insufficient':
            for item in items:
                item['tone']='muted'
        return {
            'groupId': grp['id'],
            'groupName': grp['name'],
            'modelId': mdl['id'],
            'modelName': mdl['name'],
            'snapshotRunId': snap.get('runId') or '',
            'snapshotSavedAt': snap_time,
            'snapshotTop1': snap_target,
            'snapshotVerdictLabel': snap.get('verdictLabel') or '',
            'probeResponseModels': probe_resp,
            'modelMatched': model_matched,
            'tokenizerMatched': tok_matched,
            'taskPaired': task_paired,
            'status': status,
            'statusLabel': status_label,
            'summary': summary,
            'items': items,
        }

    @staticmethod
    def _file_digests(path: Path) -> tuple[str, str]:
        data = path.read_bytes()
        sha256 = hashlib.sha256(data).hexdigest()
        blob_sha1 = hashlib.sha1(f'blob {len(data)}\0'.encode('ascii') + data).hexdigest()
        return sha256, blob_sha1

    def dubias_bank_status(self) -> dict[str, Any]:
        with self._lock:
            active = self.bank_update_state.get('active')
            prev = self.bank_update_state.get('previous')
            det_path = self.dubias.detector_path
            sha256 = (active or {}).get('sha256') or ''
            if not sha256 and det_path.is_file():
                try:
                    sha256 = SC.ref_hash(det_path)
                except OSError:
                    sha256 = ''
            info = self.dubias.summary()
            return {
                'source': 'updated' if active else 'bundled',
                'sourceLabel': f'官方更新 ({active.get("commit", "")[:8]})' if active else '内置官方库 (2026-12-22)',
                'sha256': sha256,
                'shortSha': sha256[:10] if sha256 else '—',
                'builtAt': str(info.get('builtAt') or '')[:10],
                'modelsCount': int(info.get('modelsCount') or 0),
                'commit': (active or {}).get('commit', ''),
                'updatedAt': (active or {}).get('updatedAt', ''),
                'canRollback': bool(active),
                'previousLabel': (
                    f'上一版 ({prev.get("commit", "")[:8]})' if prev else '内置基准 (2026-12-22)'
                ) if active else '',
            }

    def update_dubias_bank(
        self,
        *,
        allow_network: bool = False,
        api_base: str = 'https://api.github.com/repos/Ikaleio/dubias',
        raw_base: str = 'https://raw.githubusercontent.com/Ikaleio/dubias',
        timeout: float = 30.0,
    ) -> dict[str, Any]:
        """Explicitly check & download latest upstream Ikaleio/dubias detector + tokenizer with Git SHA verification."""
        is_loopback = PB._is_loopback_url(api_base) and PB._is_loopback_url(raw_base)
        if not allow_network and not is_loopback:
            st = self.dubias_bank_status()
            return {
                'updated': False,
                'upToDate': True,
                'simulated': True,
                'message': f'离线演示模式未联网；当前内置 Dubias 官方库（{st["modelsCount"]} 旗舰 · SHA {st["shortSha"]}）校验正常。',
                'bankStatus': st,
            }

        base_headers = {'User-Agent': 'AgentBench-BankUpdater/1.0', 'Accept': 'application/vnd.github+json'}
        gh_token = (os.environ.get('GITHUB_TOKEN') or os.environ.get('GH_TOKEN') or '').strip()
        api_headers = dict(base_headers)
        if gh_token and not is_loopback:
            api_headers['Authorization'] = f'Bearer {gh_token}'

        def _format_http_error(exc: urllib.error.HTTPError) -> str:
            detail_parts: list[str] = []
            try:
                raw_body = exc.read(4096).decode('utf-8', errors='replace').strip()
            except Exception:
                raw_body = ''
            api_msg = ''
            if raw_body.startswith('{'):
                try:
                    parsed = json.loads(raw_body)
                    api_msg = str(parsed.get('message') or '').strip()
                except Exception:
                    api_msg = ''
            headers_obj = getattr(exc, 'headers', None)
            rem = headers_obj.get('X-RateLimit-Remaining') if headers_obj else None
            reset_raw = headers_obj.get('X-RateLimit-Reset') if headers_obj else None
            retry_after = headers_obj.get('Retry-After') if headers_obj else None

            if exc.code in (403, 429) and (rem == '0' or 'rate limit' in api_msg.lower()):
                hint = 'GitHub API 触发匿名/频控限流'
                if reset_raw and str(reset_raw).isdigit():
                    reset_str = time.strftime('%H:%M:%S', time.localtime(int(reset_raw)))
                    hint += f'（预计 {reset_str} 恢复）'
                elif retry_after:
                    hint += f'（请 {retry_after}s 后重试）'
                return f'HTTP {exc.code}：{hint}'
            if api_msg:
                detail_parts.append(api_msg[:120])
            elif raw_body and not raw_body.lstrip().startswith('<'):
                detail_parts.append(raw_body[:100])
            if rem is not None:
                detail_parts.append(f'remaining={rem}')
            suffix = f'（{"；".join(detail_parts)}）' if detail_parts else '（可能为网络出口/代理拦截或仓库访问受限）'
            return f'上游直连返回 HTTP {exc.code}{suffix}'

        def _fetch_bytes(
            url: str,
            max_bytes: int = 32 * 1024 * 1024,
            *,
            extra_headers: dict[str, str] | None = None,
            use_api_headers: bool = False,
            allow_not_modified: bool = False,
        ) -> tuple[bytes | None, dict[str, str]]:
            req_headers = dict(api_headers if use_api_headers else base_headers)
            if extra_headers:
                req_headers.update(extra_headers)
            req = urllib.request.Request(url, headers=req_headers, method='GET')
            try:
                import tls_http as _TLS
                with _TLS.urlopen_secure(req, timeout=timeout, urlopen_fn=urllib.request.urlopen) as resp:
                    data = resp.read(max_bytes + 1)
                    if len(data) > max_bytes:
                        raise RuntimeError('上游文件超过安全体积上限，已中止更新')
                    resp_etag = str(resp.headers.get('ETag') or '').strip() if getattr(resp, 'headers', None) else ''
                    return data, {'etag': resp_etag}
            except urllib.error.HTTPError as exc:
                if allow_not_modified and exc.code == 304:
                    return None, {'not_modified': '1'}
                err = RuntimeError(_format_http_error(exc))
                err.http_code = exc.code  # type: ignore[attr-defined]
                raise err from None
            except Exception as exc:
                import tls_http as _TLS
                if _TLS.is_tls_cert_error(exc):
                    raise RuntimeError(_TLS.format_tls_error(exc)) from None
                if isinstance(exc, (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException)):
                    raise RuntimeError(f'无法直连官方源 github.com：{exc}') from None
                raise

        with self._lock:
            before_state = self.bank_update_state
            saved_etag = str(self.bank_update_state.get('commitEtag') or '').strip()
            cur_det_sha256, cur_det_blob = self._file_digests(self.dubias.detector_path)
            cur_tok_path = Path((self.bank_update_state.get('active') or {}).get('tokenizerPath') or self._bundled_tokenizer_path)
            if not cur_tok_path.is_file():
                cur_tok_path = self._bundled_tokenizer_path
            cur_tok_sha256, cur_tok_blob = self._file_digests(cur_tok_path)

        commit_url = f'{api_base.rstrip("/")}/commits/main'
        raw_prefix = f'{raw_base.rstrip("/")}/main'
        use_raw_fallback = False
        api_error_msg = ''
        commit_sha = ''
        new_etag = saved_etag
        expected_det_blob = ''
        expected_tok_blob = ''

        try:
            extra = {'If-None-Match': saved_etag} if saved_etag else None
            commit_bytes, meta = _fetch_bytes(
                commit_url,
                512 * 1024,
                extra_headers=extra,
                use_api_headers=True,
                allow_not_modified=bool(saved_etag),
            )
            if meta.get('not_modified') == '1' or commit_bytes is None:
                st = self.dubias_bank_status()
                return {
                    'updated': False,
                    'upToDate': True,
                    'simulated': False,
                    'commit': st.get('commit') or '',
                    'message': f'已是最新官方指纹库（ETag 未变更 · {st["modelsCount"]} 旗舰 · SHA {st["shortSha"]}）',
                    'bankStatus': st,
                }
            if meta.get('etag'):
                new_etag = meta['etag']
            commit_obj = json.loads(commit_bytes.decode('utf-8'))
            commit_sha = str(commit_obj.get('sha') or '').strip()
            if not commit_sha:
                raise RuntimeError('未能读取上游最新 commit 信息')

            tree_bytes, _ = _fetch_bytes(
                f'{api_base.rstrip("/")}/git/trees/{commit_sha}?recursive=1',
                2 * 1024 * 1024,
                use_api_headers=True,
            )
            tree_obj = json.loads((tree_bytes or b'{}').decode('utf-8'))
            tree_items = {str(it.get('path') or ''): it for it in (tree_obj.get('tree') or []) if isinstance(it, dict)}
            det_meta = tree_items.get('data/shared_detector.bin')
            tok_meta = tree_items.get('data/tokenizer_bank.json')
            if not det_meta or not det_meta.get('sha'):
                raise RuntimeError('上游仓库缺少 data/shared_detector.bin 校验元数据')

            expected_det_blob = str(det_meta['sha']).lower()
            expected_tok_blob = str((tok_meta or {}).get('sha') or '').lower()
            raw_prefix = f'{raw_base.rstrip("/")}/{commit_sha}'
        except RuntimeError as exc:
            code = getattr(exc, 'http_code', None)
            if code in (403, 429):
                use_raw_fallback = True
                api_error_msg = str(exc)
            else:
                raise

        if not use_raw_fallback:
            det_changed = expected_det_blob != cur_det_blob
            tok_changed = bool(expected_tok_blob) and expected_tok_blob != cur_tok_blob
            if not det_changed and not tok_changed:
                with self._lock:
                    if new_etag and new_etag != self.bank_update_state.get('commitEtag'):
                        if self.bank_update_state is not before_state:
                            raise ValueError('参考已改变，请重新核对版本')
                        self._commit_bank_state(dict(self.bank_update_state,commitEtag=new_etag))
                st = self.dubias_bank_status()
                return {
                    'updated': False,
                    'upToDate': True,
                    'simulated': False,
                    'commit': commit_sha,
                    'message': f'已是最新官方指纹库（commit {commit_sha[:8]} · {st["modelsCount"]} 旗舰 · SHA {st["shortSha"]}）',
                    'bankStatus': st,
                }
        else:
            det_changed = True
            tok_changed = True

        self.bank_updates_dir.mkdir(parents=True, exist_ok=True)
        new_det_path = self.dubias.detector_path
        new_det_sha256 = cur_det_sha256
        new_det_obj: DD.DubiasDetector | None = None
        det_actually_updated = False

        if det_changed:
            try:
                det_bytes, _ = _fetch_bytes(f'{raw_prefix}/data/shared_detector.bin', 32 * 1024 * 1024)
            except RuntimeError as raw_exc:
                if use_raw_fallback:
                    raise RuntimeError(f'{api_error_msg}；回退 raw 直连亦失败：{raw_exc}') from None
                raise
            det_bytes = det_bytes or b''
            if expected_det_blob:
                actual_blob = hashlib.sha1(f'blob {len(det_bytes)}\0'.encode('ascii') + det_bytes).hexdigest()
                if actual_blob != expected_det_blob:
                    raise RuntimeError(f'shared_detector.bin 完整性校验失败（预期 {expected_det_blob[:10]}，实得 {actual_blob[:10]}）')
            fetched_det_sha256 = hashlib.sha256(det_bytes).hexdigest()
            if not use_raw_fallback or fetched_det_sha256 != cur_det_sha256:
                staged_det = self.bank_updates_dir / f'shared_detector-{fetched_det_sha256[:12]}.bin'
                self._stage_reference(staged_det,det_bytes)
                try:
                    candidate = DD.DubiasDetector(detector_path=staged_det)
                    candidate._ensure_loaded()
                    if len(candidate.model_ids) < 20:
                        raise ValueError('模型数量异常偏少')
                except Exception as exc:
                    raise RuntimeError(f'下载的新指纹库结构校验失败，未启用：{exc}') from None
                new_det_sha256 = fetched_det_sha256
                new_det_path = staged_det
                new_det_obj = candidate
                det_actually_updated = True

        new_tok_path = cur_tok_path
        new_tok_raw = None
        new_tok_prepared = None
        tok_actually_updated = False
        if tok_changed:
            try:
                tok_bytes, _ = _fetch_bytes(f'{raw_prefix}/data/tokenizer_bank.json', 8 * 1024 * 1024)
            except RuntimeError as raw_exc:
                if use_raw_fallback:
                    raise RuntimeError(f'{api_error_msg}；回退 raw 直连亦失败：{raw_exc}') from None
                raise
            tok_bytes = tok_bytes or b''
            if expected_tok_blob:
                actual_tok_blob = hashlib.sha1(f'blob {len(tok_bytes)}\0'.encode('ascii') + tok_bytes).hexdigest()
                if actual_tok_blob != expected_tok_blob:
                    raise RuntimeError('tokenizer_bank.json 完整性校验失败，已中止更新')
            tok_sha256 = hashlib.sha256(tok_bytes).hexdigest()
            if not use_raw_fallback or tok_sha256 != cur_tok_sha256:
                try:
                    tok_parsed = json.loads(tok_bytes.decode('utf-8'))
                    tok_prep = _PreparedTokenizerBank(tok_parsed)
                    if len(tok_prep.classes) < 20:
                        raise ValueError('分词器词表类目异常')
                except Exception as exc:
                    raise RuntimeError(f'下载的分词器库校验失败：{exc}') from None
                staged_tok = self.bank_updates_dir / f'tokenizer_bank-{tok_sha256[:12]}.json'
                self._stage_reference(staged_tok,tok_bytes)
                new_tok_path = staged_tok
                new_tok_raw = tok_parsed
                new_tok_prepared = tok_prep
                tok_actually_updated = True

        if use_raw_fallback and not det_actually_updated and not tok_actually_updated:
            st = self.dubias_bank_status()
            return {
                'updated': False,
                'upToDate': True,
                'simulated': False,
                'fallbackRaw': True,
                'commit': st.get('commit') or '',
                'message': f'已通过 raw 直连校验，当前已是最新官方指纹库（{st["modelsCount"]} 旗舰 · SHA {st["shortSha"]}）',
                'bankStatus': st,
            }

        label_commit = commit_sha[:8] if commit_sha else 'raw-main'
        with self._lock:
            if self.bank_update_state is not before_state:
                raise ValueError('参考已改变，请重新核对版本')
            prev_active = self.bank_update_state.get('active')
            new_entry = {
                'commit': commit_sha or 'raw-main',
                'updatedAt': time.strftime('%Y-%m-%d %H:%M:%S'),
                'sha256': new_det_sha256,
                'detectorPath': str(new_det_path),
                'tokenizerPath': str(new_tok_path),
                'tokenizerSha256': tok_sha256 if tok_actually_updated else cur_tok_sha256,
            }
            next_state: dict[str, Any] = {'active': new_entry, 'previous': prev_active}
            if new_etag and not use_raw_fallback:
                next_state['commitEtag'] = new_etag
            elif saved_etag:
                next_state['commitEtag'] = saved_etag
            self._commit_bank_state(next_state,prepared=(new_det_obj,new_tok_raw,new_tok_prepared))
            st = self.dubias_bank_status()

        via_note = '（API 限流，已自动通过 raw 直连完成）' if use_raw_fallback else ''
        return {
            'updated': True,
            'upToDate': True,
            'simulated': False,
            'fallbackRaw': use_raw_fallback,
            'commit': commit_sha or 'raw-main',
            'message': f'已同步并校验官方 Dubias 指纹库{via_note}：{st["modelsCount"]} 旗舰（{label_commit} · SHA {st["shortSha"]}），可随时一键回退。',
            'bankStatus': st,
        }

    def rollback_dubias_bank(self) -> dict[str, Any]:
        """Roll back to the previous Dubias bank entry or revert to the bundled read-only bank."""
        with self._lock:
            active = self.bank_update_state.get('active')
            if not active:
                raise ValueError('当前已在使用内置官方基准库，无需回退')
            prev = self.bank_update_state.get('previous')
            self._commit_bank_state({'active':prev,'previous':None},activate=True)
            st = self.dubias_bank_status()
            return {
                'rolledBack': True,
                'message': f'已回退至 {st["sourceLabel"]}（{st["modelsCount"]} 旗舰 · SHA {st["shortSha"]}）',
                'bankStatus': st,
            }

    def _save_custom_bank(self) -> None:
        self._save_collection(self.custom_bank_path,'models',self.custom_models)

    def _save_runs(self) -> None:
        self._save_collection(self.runs_store_path,'runs',self.ident_runs[:20])

    def bank_summary(self) -> dict[str, Any]:
        with self._lock:
            pamela_count = len(self.pamela.get('models') or {})
            dubias_info = self.dubias.summary()
            dubias_count = int(dubias_info.get('modelsCount') or 0)
            # Count deduplicated union of Pamela 161 + Dubias 83 + custom enrolled models
            seen_bases = {model_basename(m) for m in (self.pamela.get('models') or {}).keys()}
            for dm in self.dubias.model_ids:
                seen_bases.add(model_basename(dm))
            custom_count = len(self.custom_models)
            tok_src = self.tokenizer_raw.get('source') or {}
            return {
                'pamelaModels': pamela_count,
                'pamelaId': self.pamela.get('id', 'pamela-openrouter-8cell-v1'),
                'pamelaDoi': (self.pamela.get('provenance') or {}).get('datasetDoi', ''),
                'dubiasModels': dubias_count,
                'dubiasBuiltAt': dubias_info.get('builtAt', ''),
                'dubiasStatus': self.dubias_bank_status(),
                'hasDs1214': bool(dubias_info.get('hasDs1214')),
                'hasGpt63Astra': bool(dubias_info.get('hasGpt63Astra')),
                'tokenizerClasses': len(self.tokenizer_raw.get('classes') or []),
                'tokenizerCandidates': int(tok_src.get('candidates') or 280),
                'tokenizerCount': int(tok_src.get('tokenizers') or 290),
                'customModels': custom_count,
                'totalBehavioralModels': len(seen_bases) + custom_count,
                'customList': [
                    {
                        'id': mid,
                        'label': entry.get('label') or mid,
                        'vendor': entry.get('vendor') or 'custom',
                        'cellsCount': len(entry.get('cells') or {}),
                        'enrolledAt': entry.get('enrolledAt') or '',
                        'mode': entry.get('mode') or 'http',
                        'sourceRunId': entry.get('sourceRunId') or '',
                    }
                    for mid, entry in self.custom_models.items()
                ],
            }

    def list_bank(self, query: str = '', limit: int = 80) -> dict[str, Any]:
        q = str(query or '').strip().lower()
        q_alias = DD.DUBIAS_MODEL_ALIASES.get(q, '')
        entries: list[dict[str, Any]] = []
        with self._lock:
            for mid, entry in self.custom_models.items():
                if q and q not in mid.lower() and q not in str(entry.get('label', '')).lower():
                    continue
                entries.append({
                    'id': mid,
                    'vendor': entry.get('vendor') or 'custom',
                    'vendorName': _VENDOR_DISPLAY.get(entry.get('vendor') or 'custom', entry.get('vendor') or '本机自收录'),
                    'source': 'custom',
                    'cells': len(entry.get('cells') or {}),
                    'enrolledAt': entry.get('enrolledAt') or '',
                    'removable': True,
                })

            pamela_models = self.pamela.get('models') or {}
            pamela_by_base = {model_basename(m): m for m in pamela_models.keys()}
            seen_pamela: set[str] = set()

            # Latest Dec-2026 Dubias 83 flagship models first (newest first so ds1214 & gpt-6.3-astra are right on top)
            for dmid in reversed(self.dubias.model_ids):
                base = model_basename(dmid)
                pam_match = pamela_by_base.get(base)
                if pam_match:
                    seen_pamela.add(pam_match)
                display_id = pam_match or dmid
                fam, fam_name, disp = DD.model_family_info(dmid)
                hay = f'{dmid} {display_id} {disp} {fam_name}'.lower()
                if q and q not in hay and (not q_alias or q_alias != dmid):
                    continue
                entries.append({
                    'id': display_id,
                    'dubiasId': dmid,
                    'vendor': fam,
                    'vendorName': '双库 2026-12' if pam_match else f'{fam_name} · 2026-12',
                    'source': 'dubias-2026-12',
                    'cells': 3,
                    'enrolledAt': self.dubias.summary().get('builtAt', ''),
                    'removable': False,
                })

            for mid in sorted(pamela_models.keys()):
                if mid in seen_pamela:
                    continue
                if q and q not in mid.lower():
                    continue
                v = model_vendor(mid)
                entries.append({
                    'id': mid,
                    'vendor': v,
                    'vendorName': _VENDOR_DISPLAY.get(v, v),
                    'source': 'pamela-161',
                    'cells': len(pamela_models[mid]),
                    'enrolledAt': self.pamela.get('generatedAt', ''),
                    'removable': False,
                })
        return {
            'summary': self.bank_summary(),
            'totalMatched': len(entries),
            'items': entries[: max(1, min(300, int(limit or 80)))],
        }

    def _combined_behavioral_models(self, *, simulated=False, channel_id=None) -> dict[str, dict[str, Any]]:
        """Merge built-in 161 Pamela models + custom enrolled models (protect built-in references on collision)."""
        out: dict[str, dict[str, Any]] = {}
        for mid, cells in (self.pamela.get('models') or {}).items():
            out[mid] = {'source': 'pamela-161', 'vendor': model_vendor(mid), 'cells': cells}
        with self._lock:
            for mid, entry in self.custom_models.items():
                if entry.get('kind')=='service-local-1':
                    continue  # hashed distributions are only comparable via the bound service action
                if entry.get('simulated') is True and not simulated:
                    continue
                if channel_id is not None and entry.get('channelId')!=channel_id:
                    continue
                if mid in out:
                    continue  # history is retained, not a replacement for the external bank
                out[mid] = {
                    'source': 'custom',
                    'vendor': entry.get('vendor') or model_vendor(mid),
                    'cells': entry.get('cells') or {},
                }
        return out

    def compare_behavioral(
        self,
        observed_cells: dict[str, dict[str, int]],
        probes: list[dict[str, str]],
        *,
        claimed_model: str = '',
        simulated: bool = False,
        channel_id: str | None = None,
        public_only: bool = False,
    ) -> dict[str, Any]:
        bank = self._combined_behavioral_models(simulated=simulated,channel_id=channel_id)
        if public_only:
            bank={k:v for k,v in bank.items() if v['source']=='pamela-161'}
        active_probes = [p for p in probes if sum((observed_cells.get(p['id']) or {}).values()) > 0]
        if not active_probes:
            return {'matches': [], 'claimedRef': None, 'claimedMatch': None, 'activeCells': 0}

        matches: list[dict[str, Any]] = []
        for mid, meta in bank.items():
            ref_cells = meta['cells']
            # Require the reference model to have all active probe cells
            if not all(p['id'] in ref_cells for p in active_probes):
                continue
            cell_scores = {}
            score_list = []
            for p in active_probes:
                pid = p['id']
                ref_counts = ref_cells[pid].get('counts') if isinstance(ref_cells[pid], dict) else {}
                obs_counts = observed_cells.get(pid) or {}
                d = pamela_jsd(ref_counts or {}, obs_counts)
                cell_scores[pid] = round(d, 4)
                score_list.append(d)
            mean_jsd = sum(score_list) / len(score_list)
            v = meta['vendor']
            matches.append({
                'model': mid,
                'vendor': v,
                'vendorName': _VENDOR_DISPLAY.get(v, v),
                'source': meta['source'],
                'meanJsd': round(mean_jsd, 4),
                'similarityPct': round(max(0.0, (1.0 - mean_jsd) * 100.0), 1),
                'cellScores': cell_scores,
            })

        matches.sort(key=lambda m: (m['meanJsd'], 0 if m['source'] == 'custom' else 1, m['model']))
        for idx, m in enumerate(matches, start=1):
            m['rank'] = idx

        claimed_ref = resolve_claimed_reference([m['model'] for m in matches], claimed_model) if claimed_model else None
        claimed_match = next((m for m in matches if m['model'] == claimed_ref), None) if claimed_ref else None
        return {
            'matches': matches,
            'referenceDigest': SC.digest({'bank':bank,'calibration':self.pamela.get('calibration')}),
            'claimedRef': claimed_ref,
            'claimedMatch': claimed_match,
            'activeCells': len(active_probes),
        }

    def _evaluate_verdict(
        self,
        *,
        comparison: dict[str, Any],
        tokenizer_report: dict[str, Any] | None,
        claimed_model: str,
        profile_key: str,
        cells_count: int,
        samples_per_cell: int,
        valid_samples: int,
        requested_samples: int,
    ) -> dict[str, Any]:
        cal_key = f'{cells_count}x{samples_per_cell}'
        cal = (self.pamela.get('calibration') or {}).get(cal_key) or (self.pamela.get('calibration') or {}).get('8x5') or {
            'threshold': 0.6292,
            'eer': 0.0807,
        }
        threshold = float(cal['threshold'])
        eer = float(cal['eer'])

        matches = comparison.get('matches') or []
        top1 = matches[0] if matches else None
        claimed_match = comparison.get('claimedMatch')
        tok_verdict = (tokenizer_report or {}).get('verdict')
        tok_claim = (tok_verdict or {}).get('claim') if isinstance(tok_verdict, dict) else None

        # Check tokenizer vs Pamela top1 agreement
        cross_check = None
        if top1 and tok_verdict and tokenizer_report and tokenizer_report.get('supported'):
            top1_rejected = float(top1['meanJsd']) > threshold
            top_lab_expected = _VENDOR_TO_LAB.get(top1['vendor'])
            tok_kind = tok_verdict.get('kind')
            tok_top = tok_verdict.get('top') or {}
            if top1_rejected:
                if tok_kind in ('exact', 'related'):
                    agreed = None
                    note = (
                        f'行为分布超出参考库范围（开集拒识），但分词器后验已将底层词表锁定在 '
                        f'{tok_top.get("labName")} ({tok_top.get("id")}) 家族'
                    )
                else:
                    agreed = None
                    note = '行为分布与分词器均指向库外新模型，确认官方通道后可一键收录'
            elif top_lab_expected in ('anthropic', 'xai'):
                agreed = tok_kind == 'unknown'
                note = (
                    f'分词器归因判定为未公开闭源词表，与行为 Top-1 ({top1["vendorName"]}) 交叉一致'
                    if agreed else
                    f'分词器指向公开词表 {tok_top.get("labName")} ({tok_top.get("id")})，与行为 Top-1 ({top1["vendorName"]}) 存在分歧'
                )
            elif top_lab_expected and tok_kind in ('exact', 'related'):
                agreed = tok_top.get('lab') == top_lab_expected
                note = (
                    f'分词器 ({tok_top.get("labName")} / {tok_top.get("id")}) 与行为 Top-1 ({top1["vendorName"]}) 双重印证'
                    if agreed else
                    f'分词器指向 {tok_top.get("labName")} ({tok_top.get("id")})，但行为 Top-1 为 {top1["model"]}'
                )
            else:
                agreed = None
                note = '分词器归因未锁定已知公开词表，仅以行为分布为准'
            cross_check = {'agreed': agreed, 'note': note}

        # Minimum valid sample guard
        min_needed = max(3, int(requested_samples * 0.45))
        if valid_samples < min_needed or top1 is None:
            return {
                'verdict': 'INCONCLUSIVE',
                'verdictLabel': '样本不足 · 无法归因',
                'tone': 'muted',
                'summary': f'仅收集到 {valid_samples}/{requested_samples} 个有效单字响应，建议检查接口格式或推理输出限制后重试。',
                'threshold': round(threshold, 4),
                'eerPct': round(eer * 100.0, 1),
                'openSetRejected': False,
                'canEnroll': False,
                'crossCheck': cross_check,
            }

        top1_jsd = float(top1['meanJsd'])
        claimed_vendor = model_vendor(claimed_model) if claimed_model else ''
        open_set_rejected = top1_jsd > threshold

        # 1. Tokenization disagreement needs separate behavioral support.
        if (tok_claim and tok_claim.get('status') == 'inconsistent'
                and not tokenizer_report.get('baselineDrift') and not open_set_rejected
                and claimed_match and top1['model'] != claimed_match['model']):
            tok_top = tok_verdict.get('top') or {}
            return {
                'verdict': 'SUSPECTED_SWAP',
                'verdictLabel': '疑似替代 · 需复核',
                'tone': 'alert',
                'summary': (
                    f'声明模型为 {claimed_model}，但分词器贝叶斯后验强烈指向 {tok_top.get("labName")} ({tok_top.get("id")}，'
                    f'与声明兼容概率仅 {tok_claim["probability"] * 100:.1f}%)；'
                    f'行为分布最接近 {top1["model"]} (JSD {top1_jsd:.3f})。'
                ),
                'threshold': round(threshold, 4),
                'eerPct': round(eer * 100.0, 1),
                'openSetRejected': open_set_rejected,
                'canEnroll': True,
                'crossCheck': cross_check,
            }

        # 2. Open-set rejection: even the closest model in the 161+N bank exceeds threshold
        if open_set_rejected:
            return {
                'verdict': 'UNENROLLED_MODEL',
                'verdictLabel': '未收录模型（开集拒识）',
                'tone': 'accent',
                'summary': (
                    f'库内最近模型为 {top1["model"]}，但 JSD={top1_jsd:.3f} > 校准阈值 {threshold:.3f}。'
                    f'该端点很可能是尚未收录的新发布模型或私有微调权重；若确认为官方真身，可一键收录进本机指纹库。'
                ),
                'threshold': round(threshold, 4),
                'eerPct': round(eer * 100.0, 1),
                'openSetRejected': True,
                'canEnroll': True,
                'crossCheck': cross_check,
            }

        # 3. Behavioral comparison against claimed model (when claimed model is in bank)
        if claimed_match is not None:
            c_jsd = float(claimed_match['meanJsd'])
            gap = c_jsd - top1_jsd
            if c_jsd <= threshold and top1['model'] == claimed_match['model']:
                return {
                    'verdict': 'MATCHED_CLAIMED',
                    'verdictLabel': '本批与声明相容',
                    'tone': 'ok',
                    'summary': (
                        f'行为分布与声明参考 {claimed_match["model"]} 吻合 (JSD {c_jsd:.3f} ≤ {threshold:.3f}，'
                        f'库内排名 #{claimed_match["rank"]})；Top-1 为 {top1["model"]} (JSD {top1_jsd:.3f})。'
                    ),
                    'threshold': round(threshold, 4),
                    'eerPct': round(eer * 100.0, 1),
                    'openSetRejected': False,
                    'canEnroll': True,
                    'crossCheck': cross_check,
                }
            if top1['model'] != claimed_match['model'] and (
                (c_jsd > threshold and gap >= 0.08)
                or (gap >= 0.16 and top1_jsd <= threshold * 0.85)
            ):
                same_vendor_hint = '（同厂近邻）' if top1['vendor'] == claimed_match['vendor'] else ''
                return {
                    'verdict': 'SUSPECTED_SWAP',
                    'verdictLabel': '疑似替代 · 需复核',
                    'tone': 'alert',
                    'summary': (
                        f'声明模型 {claimed_match["model"]} 的分布显著劣于 Top-1{same_vendor_hint} '
                        f'(JSD {c_jsd:.3f}，排名 #{claimed_match["rank"]})，'
                        f'实测更接近 {top1["model"]} (JSD {top1_jsd:.3f})。'
                    ),
                    'threshold': round(threshold, 4),
                    'eerPct': round(eer * 100.0, 1),
                    'openSetRejected': False,
                    'canEnroll': True,
                    'crossCheck': cross_check,
                }
            return {
                'verdict': 'WATCH_DRIFT',
                'verdictLabel': '存在版本/包装漂移',
                'tone': 'warn',
                'summary': (
                    f'声明参考 {claimed_match["model"]} (JSD {c_jsd:.3f}，#{claimed_match["rank"]}) 与 '
                    f'Top-1 {top1["model"]} (JSD {top1_jsd:.3f}) 较为接近，可能是同族小版本切换或包装层偏移，建议用 8×10 深度复测。'
                ),
                'threshold': round(threshold, 4),
                'eerPct': round(eer * 100.0, 1),
                'openSetRejected': False,
                'canEnroll': True,
                'crossCheck': cross_check,
            }

        # 4. Claimed model is NOT in the bank, yet endpoint strongly matches a *different* known vendor
        if claimed_model and claimed_vendor not in ('custom', '') and top1['vendor'] != claimed_vendor and top1_jsd <= threshold * 0.85:
            return {
                'verdict': 'WATCH_DRIFT',
                'verdictLabel': '跨厂分歧待复测',
                'tone': 'alert',
                'summary': (
                    f'声明模型 {claimed_model} 未在内置库中，但行为分布高度命中异厂模型 {top1["model"]} '
                    f'(JSD {top1_jsd:.3f} ≪ {threshold:.3f})，需补充声明版本参考。'
                ),
                'threshold': round(threshold, 4),
                'eerPct': round(eer * 100.0, 1),
                'openSetRejected': False,
                'canEnroll': True,
                'crossCheck': cross_check,
            }

        # 5. Pure blind identification hit (no claimed model, or same-vendor unenrolled sibling)
        return {
            'verdict': 'IDENTIFIED_BLIND',
            'verdictLabel': f'参考首选 · {top1["model"].split("/")[-1]}',
            'tone': 'ok' if not claimed_model else 'warn',
            'summary': (
                f'盲测命中参考库 Top-1：{top1["model"]} (JSD {top1_jsd:.3f} ≤ {threshold:.3f}，'
                f'相似度 {top1["similarityPct"]}%)。'
                + (f'声明名 {claimed_model} 未在参考库中，可保存本机对照。' if claimed_model else '')
            ),
            'threshold': round(threshold, 4),
            'eerPct': round(eer * 100.0, 1),
            'openSetRejected': False,
            'canEnroll': True,
            'crossCheck': cross_check,
        }

    def _run_tokenizer_http(
        self,
        *,
        protocol: str,
        endpoint: str,
        model: str,
        api_key: str,
        claimed_model: str,
        session_id: str | None = None,
        on_step: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        wrapper = self.tokenizer_raw.get('wrapper') or {'prefix': 'Reply with OK.\n<<<\n', 'suffix': '\n>>>'}
        prefix = str(wrapper.get('prefix') or '')
        suffix = str(wrapper.get('suffix') or '')
        probe_map = {p['id']: p for p in self.tok_bank.probes}

        observations: list[dict[str, Any]] = []
        baselines: list[int] = []
        response_models: list[str] = []

        def measure(probe_id: str | None) -> tuple[int, str]:
            text = probe_map[probe_id]['text'] if probe_id is not None else ''
            resp = FB.send(PB._http_call, '分词器',
                protocol=protocol,
                endpoint=endpoint,
                model=model,
                api_key=api_key,
                prompt=f'{prefix}{text}{suffix}',
                max_tokens=8,
                temperature=0.0,
                timeout=20.0,
                **({'session_id': PB._new_opencode_session_id()} if session_id else {}),
            )
            if on_step is not None:
                on_step()
            measured=not (resp.get('failure') or resp.get('truncated') or resp.get('promptTokensEstimated'))
            return int(resp.get('promptTokens') or 0) if measured else 0, str(resp.get('responseModel') or '')

        # Initial baseline
        b0, rm0 = measure(None)
        if b0 <= 0:
            return {
                'supported': False,
                'reason': '端点未返回有效的 prompt_tokens / input_tokens 计数，已跳过分词器后验。',
                'baselineDrift': False,
                'baselines': [],
            }
        baselines.append(b0)
        if rm0:
            response_models.append(rm0)
        observations.append({'probe': None, 'tokens': b0})

        asked: set[str] = set()
        post: dict[str, Any] | None = None
        max_probes = TOKENIZER_MODEL['maximumProbes']
        min_probes = TOKENIZER_MODEL['minimumProbes']
        stop_at = TOKENIZER_MODEL['stopAt']

        while len(asked) < max_probes:
            batch_size = min(4, max_probes - len(asked))
            batch = self.tok_bank.next_probes(post, asked, batch_size)
            if not batch:
                break
            batch_error: Exception | None = None
            with ThreadPoolExecutor(max_workers=min(2, len(batch))) as pool:
                fut_map = {pool.submit(measure, pid): pid for pid in batch}
                for fut in as_completed(fut_map):
                    pid = fut_map[fut]
                    asked.add(pid)
                    try:
                        toks, rm = fut.result()
                    except Exception as exc:
                        if batch_error is None:
                            batch_error = exc
                        continue
                    if toks > 0:
                        observations.append({'probe': pid, 'tokens': toks})
                    if rm:
                        response_models.append(rm)
            post = self.tok_bank.posterior(observations)
            if batch_error is not None:
                if post is not None and post['answered'] >= min_probes:
                    break
                raise batch_error
            if post is not None and post['answered'] >= min_probes:
                top_exact = post['classes'][0]['exact'] if post['classes'] else 0.0
                if max(top_exact, post['unknown']) >= stop_at:
                    break

        # Early stopping controls only the number of *unique* probes.
        # Recheck A/B separately even after a confident four-question posterior.
        # Repeats must never strengthen that posterior.
        by_probe={r['probe']:r['tokens'] for r in observations if r['probe'] is not None}
        selected=[pid for pid in self.tok_bank.next_probes(None,set(),4) if pid in by_probe][:2]
        repeats=[[by_probe[pid]] for pid in selected]
        for j in reversed(range(len(selected))):
            try:
                again, rm=measure(selected[j])
                if rm:
                    response_models.append(rm)
            except Exception:
                again=None
            repeats[j].append(again or None)
        # Closing baseline to detect hidden dynamic prompt injection / baseline drift
        try:
            b1, rm1 = measure(None)
            if b1 > 0:
                baselines.append(b1)
                observations.append({'probe': None, 'tokens': b1})
            if rm1:
                response_models.append(rm1)
        except Exception:
            if not (post is not None and post['answered'] >= min_probes):
                raise

        post = self.tok_bank.posterior(observations)
        if post is None:
            return {'supported': False, 'reason': '无法计算分词器后验。', 'baselineDrift': False, 'baselines': baselines}

        verdict = self.tok_bank.verdict(post, claimed_model or model)
        drift = (max(baselines) - min(baselines)) > 0 if len(baselines) >= 2 else False
        return {
            'supported': True,
            'answered': post['answered'],
            'baselines': baselines,
            'baselineDrift': drift,
            'repeatCounts': repeats,
            'repeatChanges': sum(all(r) and len(set(r))>1 for r in repeats),
            'repeatIncomplete': len(repeats)<2 or any(not all(r) for r in repeats),
            'baselineDriftDelta': (max(baselines) - min(baselines)) if len(baselines) >= 2 else 0,
            'unknown': post['unknown'],
            'alien': post['alien'],
            'topClasses': post['classes'][:5],
            'topLabs': post['labs'][:5],
            'verdict': verdict,
            'responseModels': sorted(set(response_models)),
        }

    def _simulate_identification(
        self,
        *,
        scenario: str,
        mode: str,
        profile_key: str,
        claimed_model: str,
        endpoint: str,
        cli_agent: str,
    ) -> dict[str, Any]:
        """Deterministic offline simulation using REAL distributions from bundled Pamela & Dubias banks."""
        prof = IDENT_PROFILES.get(profile_key, IDENT_PROFILES['quick'])
        cells_n = int(prof['cells'])
        samples_n = int(prof['samples'])
        probes = list(PAMELA_PROBES[:cells_n])

        rng = random.Random(f'ident-sim-{scenario}-{profile_key}-{cells_n}-{samples_n}')
        pamela_models = self.pamela.get('models') or {}

        # Choose ground-truth underlying model and tokenizer class for each realistic scenario
        if scenario == 'swap_claude_to_qwen':
            true_model = 'qwen/qwen3.5-35b-a3b'
            claim = claimed_model or 'anthropic/claude-opus-4.6'
            tok_class_id = 'qwen3.5'
            resp_model_reported = 'claude-opus-4-6-20260501'
            baseline_drift = True
        elif scenario == 'match_gpt5':
            true_model = 'openai/gpt-5.5'
            claim = claimed_model or 'openai/gpt-5.5'
            tok_class_id = 'o200k'
            resp_model_reported = 'gpt-5.5'
            baseline_drift = False
        elif scenario == 'unenrolled_new':
            true_model = '__novel_gpt6_luna__'
            claim = claimed_model or 'gpt-6-luna'
            tok_class_id = 'o200k'
            resp_model_reported = 'gpt-6-luna'
            baseline_drift = False
        else:
            # Default: match_claude
            if scenario != 'mixed_claude_qwen':
                scenario = 'match_claude'
            true_model = 'anthropic/claude-opus-4.6'
            claim = claimed_model or 'anthropic/claude-opus-4.6'
            tok_class_id = '__closed_anthropic__'
            resp_model_reported = 'claude-opus-4-6'
            baseline_drift = False

        observed_cells: dict[str, dict[str, int]] = {}
        cell_summaries: list[dict[str, Any]] = []

        # Deterministic novel distribution for unenrolled_new (orthogonal to all 161 models)
        novel_answers = {
            'animal-random|en': ['axolotl', 'pangolin', 'narwhal', 'quokka', 'capybara'],
            'word-random|en': ['petrichor', 'luminescence', 'zephyr', 'halcyon', 'sonder'],
            'animal-random|ru': ['аксолотль', 'панголин', 'капибара', 'нарвал', 'выхухоль'],
            'animal-random|ar': ['آكسولوتل', 'بانغولين', 'كابيبارا', 'نروال', 'كوكا'],
            'letter-random|zh': ['霁', '麓', '汐', '曜', '岚'],
            'animal-random|zh': ['蝾螈', '穿山甲', '水豚', '独角鲸', '短尾矮袋鼠'],
            'letter-random|ar': ['ظ', 'ض', 'غ', 'ذ', 'ث'],
            'color-random|zh': ['黛蓝', '月白', '缃色', '玄青', '鸦青'],
        }

        for p in probes:
            pid = p['id']
            counts: Counter[str] = Counter()
            if true_model in pamela_models and pid in pamela_models[true_model]:
                ref_counts = pamela_models[true_model][pid].get('counts') or {}
                items = sorted(ref_counts.items(), key=lambda kv: (-kv[1], kv[0]))
                pool_words = []
                for w, c in items:
                    pool_words.extend([w] * int(c))
                # Deterministic stratified draw preserving mode & distribution closely
                if pool_words:
                    step = len(pool_words) / samples_n
                    for i in range(samples_n):
                        idx = min(len(pool_words) - 1, int((i + 0.35) * step))
                        if scenario == "mixed_claude_qwen" and (i+probes.index(p))%2==0:
                            alt = list(Counter(pamela_models['qwen/qwen3.5-35b-a3b'][pid]['counts']).elements())
                            counts[rng.choice(alt)] += 1
                        else:
                            counts[pool_words[idx]] += 1
            else:
                # Novel model: pick concentrated answers orthogonal to existing bank
                picks = novel_answers.get(pid, ['luna', 'sol', 'nova'])
                for i in range(samples_n):
                    counts[picks[0 if i < max(2, samples_n - 2) else (i % len(picks))]] += 1

            cdict = dict(counts)
            observed_cells[pid] = cdict
            top_mode = sorted(cdict.items(), key=lambda kv: (-kv[1], kv[0]))[0][0] if cdict else '—'
            cell_summaries.append({
                'id': pid,
                'language': p['language'],
                'valid': sum(cdict.values()),
                'requested': samples_n,
                'mode': top_mode,
                'counts': cdict,
            })

        # Simulate Dubias tokenizer posterior for HTTP mode using real class counts
        if mode == 'http':
            asked: set[str] = set()
            obs: list[dict[str, Any]] = [{'probe': None, 'tokens': 14}]
            class_map = {c['id']: c for c in self.tok_bank.classes}
            target_cls = class_map.get(tok_class_id)
            post: dict[str, Any] | None = None
            for _ in range(2):
                batch = self.tok_bank.next_probes(post, asked, 4)
                for pid in batch:
                    asked.add(pid)
                    j = self.tok_bank.index[pid]
                    if target_cls is not None:
                        delta = int(target_cls['counts'][j])
                    else:
                        # Closed-source Anthropic tokenizer: slightly shifted away from all public tokenizers
                        col = sorted(int(c['counts'][j]) for c in self.tok_bank.classes)
                        delta = int(col[len(col) // 2] * 1.24) + 3 + (j % 3)
                    obs.append({'probe': pid, 'tokens': 14 + delta})
                post = self.tok_bank.posterior(obs)
                if post and post['answered'] >= 4 and max(post['classes'][0]['exact'], post['unknown']) >= 0.99:
                    break
            b_end = 17 if baseline_drift else 14
            obs.append({'probe': None, 'tokens': b_end})
            post = self.tok_bank.posterior(obs)
            verdict_tok = self.tok_bank.verdict(post, claim) if post else None
            tok_report = {
                'supported': True,
                'answered': post['answered'] if post else 0,
                'baselines': [14, b_end],
                'baselineDrift': baseline_drift,
                'baselineDriftDelta': abs(b_end - 14),
                'unknown': post['unknown'] if post else 0.0,
                'alien': post['alien'] if post else 0.0,
                'topClasses': (post['classes'] if post else [])[:5],
                'topLabs': (post['labs'] if post else [])[:5],
                'verdict': verdict_tok,
                'responseModels': [resp_model_reported],
            }
        else:
            tok_report = {
                'supported': False,
                'reason': 'CLI 通道自带宿主机系统提示词与包装层，跳过分词器增量探针，采用 Pamela 行为分布归因。',
                'baselineDrift': False,
                'baselines': [],
            }

        comparison = self.compare_behavioral(observed_cells, probes, claimed_model=claim, simulated=True)
        v_eval = self._evaluate_verdict(
            comparison=comparison,
            tokenizer_report=tok_report,
            claimed_model=claim,
            profile_key=profile_key,
            cells_count=cells_n,
            samples_per_cell=samples_n,
            valid_samples=cells_n * samples_n,
            requested_samples=cells_n * samples_n,
        )

        fp_material = json.dumps({'cells': [p['id'] for p in probes], 'counts': observed_cells}, sort_keys=True, ensure_ascii=False)
        fp_id = 'id_' + hashlib.sha256(fp_material.encode('utf-8')).hexdigest()[:12]

        return {
            'id': f'ident-{uuid.uuid4().hex}',
            'engine': 'pamela',
            'metricMode': 'jsd',
            'fingerprintId': fp_id,
            'timestamp': time.strftime('%Y-%m-%d %H:%M:%S'),
            'ts': time.time(),
            'mode': mode,
            'profile': profile_key,
            'profileLabel': prof['label'],
            'target': cli_agent if mode == 'cli' else endpoint,
            'claimedModel': claim,
            'responseModels': [resp_model_reported],
            'simulated': True,
            'simScenario': scenario,
            'cellsRequested': cells_n,
            'samplesPerCell': samples_n,
            'samplesRequested': cells_n * samples_n,
            'samplesValid': cells_n * samples_n,
            'elapsedMs': round(rng.uniform(2400.0, 4800.0), 1),
            'verdict': v_eval['verdict'],
            'verdictLabel': v_eval['verdictLabel'],
            'tone': v_eval['tone'],
            'summary': v_eval['summary'],
            'threshold': v_eval['threshold'],
            'eerPct': v_eval['eerPct'],
            'openSetRejected': v_eval['openSetRejected'],
            'canEnroll': v_eval['canEnroll'],
            'crossCheck': v_eval['crossCheck'],
            'claimedRef': comparison['claimedRef'],
            'referenceDigest': comparison.get('referenceDigest'),
            'claimedMatch': comparison['claimedMatch'],
            'topMatches': comparison['matches'][:5],
            'totalBankCompared': len(comparison['matches']),
            'cells': cell_summaries,
            'observedCells': observed_cells,
            'tokenizer': tok_report,
        }

    def _simulate_dubias_tokenizer(self, tok_class_id: str, claim: str, *, baseline_drift: bool = False) -> dict[str, Any]:
        asked: set[str] = set()
        obs: list[dict[str, Any]] = [{'probe': None, 'tokens': 14}]
        class_map = {c['id']: c for c in self.tok_bank.classes}
        target_cls = class_map.get(tok_class_id)
        post: dict[str, Any] | None = None
        for _ in range(2):
            batch = self.tok_bank.next_probes(post, asked, 4)
            for pid in batch:
                asked.add(pid)
                j = self.tok_bank.index[pid]
                if target_cls is not None:
                    delta = int(target_cls['counts'][j])
                else:
                    col = sorted(int(c['counts'][j]) for c in self.tok_bank.classes)
                    delta = int(col[len(col) // 2] * 1.24) + 3 + (j % 3)
                obs.append({'probe': pid, 'tokens': 14 + delta})
            post = self.tok_bank.posterior(obs)
            if post and post['answered'] >= 4 and max(post['classes'][0]['exact'], post['unknown']) >= 0.99:
                break
        b_end = 17 if baseline_drift else 14
        obs.append({'probe': None, 'tokens': b_end})
        post = self.tok_bank.posterior(obs)
        verdict_tok = self.tok_bank.verdict(post, claim) if post else None
        return {
            'supported': True,
            'answered': post['answered'] if post else 0,
            'baselines': [14, b_end],
            'baselineDrift': baseline_drift,
            'baselineDriftDelta': abs(b_end - 14),
            'unknown': post['unknown'] if post else 0.0,
            'alien': post['alien'] if post else 0.0,
            'topClasses': (post['classes'] if post else [])[:5],
            'topLabs': (post['labs'] if post else [])[:5],
            'verdict': verdict_tok,
            'responseModels': [claim] if claim else [],
        }

    def _build_dubias_result(
        self,
        *,
        analysis: dict[str, Any],
        tok_report: dict[str, Any],
        claimed_model: str,
        mode: str,
        target: str,
        response_models: list[str],
        elapsed_ms: float,
        simulated: bool,
        sim_scenario: str = '',
        errors: list[str] | None = None,
    ) -> dict[str, Any]:
        decision = analysis.get('decision') or 'unscorable'
        results = analysis.get('results') or []
        top5 = results[:5]
        top1 = top5[0] if top5 else None
        claimed_ref = DD.resolve_dubias_claim(self.dubias.model_ids, claimed_model) if claimed_model else None
        claimed_match = next((r for r in results if r['model'] == claimed_ref), None) if claimed_ref else None
        tok_verdict = (tok_report or {}).get('verdict')
        tok_claim = (tok_verdict or {}).get('claim') if isinstance(tok_verdict, dict) else None

        # Cross-check Tokenizer Posterior vs Dubias Top-1 Lab
        cross_check = None
        if top1 and tok_verdict and tok_report.get('supported'):
            top_lab = _VENDOR_TO_LAB.get(top1['vendor'], top1['vendor'])
            tok_kind = tok_verdict.get('kind')
            tok_top = tok_verdict.get('top') or {}
            if top_lab in ('anthropic', 'xai'):
                agreed = tok_kind == 'unknown'
                note = (
                    f'分词器归因判定为未公开闭源词表，与 Dubias Top-1 ({top1["vendorName"]}) 一致'
                    if agreed else
                    f'分词器指向公开词表 {tok_top.get("labName")} ({tok_top.get("id")})，与 Top-1 ({top1["vendorName"]}) 存在分歧'
                )
            elif tok_kind in ('exact', 'related'):
                agreed = tok_top.get('lab') == top_lab
                note = (
                    f'分词器 ({tok_top.get("labName")} / {tok_top.get("id")}) 与 Dubias 2026-12 Top-1 ({top1["displayName"]}) 双重印证'
                    if agreed else
                    f'分词器指向 {tok_top.get("labName")} ({tok_top.get("id")})，但数值序列 Top-1 为 {top1["displayName"]}'
                )
            else:
                agreed = None
                note = '分词器归因未锁定公开词表，仅以 Dubias 2026-12 数值序列排名为准'
            cross_check = {'agreed': agreed, 'note': note}

        # Verdict evaluation
        if decision == 'not_model':
            verdict, label, tone = 'NOT_MODEL_OUTPUT', '序列形态异常', 'alert'
            summary = '相邻数字变化不符合当前参考形态，无法归因；不推断生成方式。'
        elif decision == 'unscorable' or top1 is None:
            verdict, label, tone = 'INCONCLUSIVE', '有效回答不足 · 无法归因', 'muted'
            summary = f'仅收集到 {analysis.get("used_outputs", 0)}/{analysis.get("total_outputs", 3)} 条有效整数序列（每条需 ≥80 个 1..355 整数），请检查接口输出长度上限后重试。'
        elif decision == 'partial':
            verdict, label, tone = 'IDENTIFIED_BLIND', f'部分样本初判：{top1["displayName"]}', 'warn'
            summary = (
                f'已基于 {analysis.get("used_outputs", 0)}/3 条有效回答计算 Dubias 2026-12 排名（暂不含校准置信度），'
                f'当前 Top-1 为 {top1["displayName"]} (Score {top1["score"]:.2f})；补齐 3 条完整回答即可解锁闭集概率。'
            )
        elif (tok_claim and tok_claim.get('status') == 'inconsistent'
              and not (tok_report.get('baselineDrift') or tok_report.get('repeatChanges'))
              and claimed_match and top1['model'] != claimed_match['model']):
            tok_top = tok_verdict.get('top') or {}
            verdict, label, tone = 'SUSPECTED_SWAP', '疑似替代 · 需复核', 'alert'
            summary = (
                f'声明模型为 {claimed_model}，但分词器后验指向 {tok_top.get("labName")} ({tok_top.get("id")}，'
                f'声明兼容概率仅 {tok_claim["probability"] * 100:.1f}%)；Dubias 2026-12 Top-1 为 {top1["displayName"]} ({top1["probabilityPct"]}%)。'
            )
        elif claimed_match is not None:
            prob_top = float(top1.get('probability') or 0.0)
            prob_claim = float(claimed_match.get('probability') or 0.0)
            if top1['model'] == claimed_match['model']:
                verdict, label, tone = 'MATCHED_CLAIMED', '本批与声明相容', 'ok'
                summary = (
                    f'Dubias 2026-12 3 题数值序列归因与声明 {claimed_match["displayName"]} 吻合：'
                    f'排名 #{claimed_match["rank"]}，闭集权重 {claimed_match["probabilityPct"]}% (Score {claimed_match["score"]:.2f})。'
                )
            elif prob_top >= 0.55 and prob_claim < 0.25:
                verdict, label, tone = 'SUSPECTED_SWAP', '疑似替代 · 版本不符', 'alert'
                summary = (
                    f'声明参考为 {claimed_match["displayName"]}（排名 #{claimed_match["rank"]}，闭集权重 {claimed_match["probabilityPct"]}%），'
                    f'但实测强指向 {top1["displayName"]}（闭集权重 {top1["probabilityPct"]}%，Score {top1["score"]:.2f}）。'
                )
            else:
                verdict, label, tone = 'WATCH_DRIFT', '同族近邻波动 · 建议复测', 'warn'
                summary = (
                    f'Top-1 为 {top1["displayName"]} ({top1["probabilityPct"]}%)，声明参考 {claimed_match["displayName"]} 排 #{claimed_match["rank"]} ({claimed_match["probabilityPct"]}%)，'
                    f'候选权重分散，建议再测一轮确认。'
                )
        else:
            verdict, label, tone = 'IDENTIFIED_BLIND', f'闭集首选 · {top1["displayName"]}', 'warn'
            summary = (
                f'Dubias 2026-12（{len(self.dubias.model_ids)} 最新旗舰库）盲测 Top-1：{top1["displayName"]} '
                f'（闭集权重 {top1["probabilityPct"]}% · Score {top1["score"]:.2f}）。'
            )

        diags = analysis.get('diagnostics') or []
        cell_summaries = [
            {
                'id': f'challenge-{d["index"] + 1}',
                'language': 'num',
                'valid': int(d['parsed_numbers']),
                'requested': int(d['minimum_numbers']),
                'mode': '通过' if d['accepted'] else '不足',
                'counts': {},
            }
            for d in diags
        ]
        fp_src = json.dumps({'engine': 'dubias-v2', 'top': [m['model'] for m in top5], 'used': analysis.get('used_outputs')}, sort_keys=True)
        fp_id = 'db_' + hashlib.sha256(fp_src.encode('utf-8')).hexdigest()[:12]

        result = {
            'id': f'ident-{uuid.uuid4().hex}',
            'engine': 'dubias',
            'scoringMethod': analysis.get('method', 'shared-detector-v2'),
            'metricMode': 'prob',
            'fingerprintId': fp_id,
            'timestamp': time.strftime('%Y-%m-%d %H:%M:%S'),
            'ts': time.time(),
            'mode': mode,
            'profile': 'dubias-3',
            'profileLabel': f'Dubias 2026-12 · {len(self.dubias.model_ids)} 旗舰 3 题秒测',
            'target': target,
            'claimedModel': claimed_model,
            'responseModels': sorted(set(m for m in response_models if m)),
            'simulated': simulated,
            'simScenario': sim_scenario,
            'cellsRequested': len(diags) or 3,
            'samplesPerCell': 1,
            'samplesRequested': max(3, len(diags)),
            'samplesValid': int(analysis.get('used_outputs') or 0),
            'elapsedMs': round(elapsed_ms, 1),
            'verdict': verdict,
            'verdictLabel': label,
            'tone': tone,
            'summary': summary,
            'threshold': None,
            'eerPct': None,
            'openSetRejected': False,
            'canEnroll': False,
            'crossCheck': cross_check,
            'claimedRef': claimed_ref,
            'claimedMatch': claimed_match,
            'topMatches': top5,
            'totalBankCompared': len(self.dubias.model_ids),
            'cells': cell_summaries,
            'observedCells': {},
            'sequenceShape': analysis.get('sequence'),
            'tokenizer': tok_report,
            'errors': (errors or [])[:3],
        }

        SC.review_numbers(result, SC.challenge_evidence(analysis, claimed_ref))
        return result

    def score_dubias_outputs(
        self,
        outputs: list[dict[str, Any]],
        *,
        claimed_model: str = '',
        source_mode: str = 'desktop',
        target: str = 'desktop',
        simulated: bool = False,
        note: str = '',
        record: bool = True,
        source: str = '', session_code: str = '',
    ) -> dict[str, Any]:
        """Score 1–3 Dubias integer-choice replies (Desktop Harvest / Paste / MCP) against Dec-2026 flagship models."""
        t0 = time.perf_counter()
        if not 1<=len(outputs)<=3:
            raise ValueError('一次只能提交 1–3 条独立回答')
        source_tags = {o.get('source') for o in outputs if 'source' in o}
        origin = 'simulation' if simulated else source or ('mcp' if source_mode=='mcp' else 'manual')
        if source_tags and source_tags!={origin}:
            raise ValueError('禁止混合来源回答')
        analysis = self.dubias.analyze_outputs(outputs, allow_partial=True)
        tok_report = {
            'supported': False,
            'reason': note or f'桌面端 / MCP 模式通过 Dubias 2026-12 数值序列引擎（{len(self.dubias.model_ids)} 最新旗舰，含 ds1214 / 6.3-astra）直接评分。',
            'baselineDrift': False,
            'baselines': [],
        }
        result = self._build_dubias_result(
            analysis=analysis,
            tok_report=tok_report,
            claimed_model=claimed_model,
            mode=source_mode,
            target=target,
            response_models=[],  # An input label isn't an observed provider response.
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            simulated=simulated,
        )
        result.update(source=origin, sessionCode=session_code)
        SC.finish(self,result)
        self._bind_legacy(result,{})
        if record:
            self._record_run(result)
        return result

    def _run_dubias_identification(
        self,
        payload: dict[str, Any],
        *,
        allow_network: bool = False,
        on_progress: Callable[[int, int, str], None] | None = None,
        cancel_event: threading.Event | None = None,
        record: bool = True,
    ) -> dict[str, Any]:
        mode = str(payload.get('mode') or 'http').lower()
        claimed_model = str(payload.get('model') or '').strip()
        endpoint = str(payload.get('endpoint') or '').strip()
        protocol = str(payload.get('protocol') or 'openai').lower()
        api_key = str(payload.get('apiKey') or '').strip()
        cli_agent = str(payload.get('cliAgent') or 'dsh').lower()
        include_tokenizer = bool(payload.get('includeTokenizer', True))
        sim_scenario = str(payload.get('simScenario') or 'ds1214_match').strip()

        is_loopback = mode == 'http' and PB._is_loopback_url(endpoint)
        if not allow_network and not is_loopback:
            t0 = time.perf_counter()
            if on_progress:
                try:
                    on_progress(0, 3, 'Dubias 2026-12 离线真样本回放')
                except Exception:
                    pass
            scenario_map = {
                'ds1214_match': ('deepseek-v4.1-flash-1214', 'deepseek-v4.1-flash-1214', 'deepseek-v3', False, 'https://api.deepseek.com/v1/chat/completions'),
                'ds1214_stale_1017': ('deepseek-v4.1-flash-1017', 'deepseek-v4.1-flash-1214', 'deepseek-v3', False, 'https://relay-demo.invalid/v1/chat/completions'),
                'gpt63_match': ('gpt-6.3-astra', 'gpt-6.3-astra', 'o200k', False, 'https://api.openai.com/v1/chat/completions'),
                'gemini4_neon_match': ('gemini-4-neon', 'gemini-4-neon', 'gemma3', False, 'https://generativelanguage.googleapis.com/v1beta/openai/chat/completions'),
            }
            true_mid, default_claim, tok_cls, drift, default_ep = scenario_map.get(
                sim_scenario,
                scenario_map['ds1214_match'],
            )
            claim = claimed_model or default_claim
            bundle = self._dubias_demo_samples.get(true_mid) or next(iter(self._dubias_demo_samples.values()), None)
            if not bundle:
                raise RuntimeError('缺少 Dubias 演示样本文件 dubias_demo_samples.json')
            analysis = self.dubias.analyze_outputs(SC.sample_set(self, sim_scenario,true_mid), allow_partial=True)
            if mode == 'http' and include_tokenizer:
                tok_report = self._simulate_dubias_tokenizer(tok_cls, claim, baseline_drift=drift)
            else:
                tok_report = {
                    'supported': False,
                    'reason': f'CLI 通道跳过分词器增量探针，采用 Dubias 2026-12（{len(self.dubias.model_ids)} 旗舰）数值序列指纹归因。',
                    'baselineDrift': False,
                    'baselines': [],
                }
            if on_progress:
                try:
                    on_progress(3, 3, 'Dubias 2026-12 归因完成')
                except Exception:
                    pass
            result = self._build_dubias_result(
                analysis=analysis,
                tok_report=tok_report,
                claimed_model=claim,
                mode=mode,
                target=cli_agent if mode == 'cli' else (endpoint or default_ep),
                response_models=[claim],
                elapsed_ms=(time.perf_counter() - t0) * 1000.0 + 320.0,
                simulated=True,
                sim_scenario=sim_scenario,
            )
            result['protocol']=protocol if mode=='http' else mode
            self._attach_group_context(result, payload)
            SC.finish(self,result)
            self._bind_legacy(result,payload)
            if record:
                self._record_run(result)
            return result

        # Live execution (HTTP API or Local CLI including DeepSeek Harness `dsh`)
        if mode == 'http':
            endpoint = PB._validate_http_url(endpoint, protocol=protocol)
            if not claimed_model:
                raise ValueError('HTTP 端点盲测需要填写请求用的模型名（如 deepseek-flash / deepseek-v4.1-flash-1214 / gpt-6.3-astra）')
        else:
            if cli_agent not in PB.allowed_cli_agents():
                raise ValueError(f'不支持的本机 CLI：{cli_agent}')

        t0 = time.perf_counter()
        needs_session = mode == 'http' and PB._is_opencode_url(endpoint)
        challenges = DD.generate_dubias_challenges(count=3)
        tok_est = TOKENIZER_MODEL["maximumProbes"]+4 if (mode == 'http' and include_tokenizer) else 0
        total_steps = 3 + tok_est
        done_steps = 0
        step_lock = threading.Lock()
        outputs: list[dict[str, Any]] = [{'text': '', 'expected_count': c['expected_count']} for c in challenges]
        metadata=[{} for _ in challenges]
        request_rows=[dict(index=i+1,stage='数值 · '+str(i+1),status='missing') for i in range(len(challenges))]
        response_models: list[str] = []
        errors: list[str] = []

        def emit(stage: str) -> None:
            if on_progress:
                try:
                    on_progress(min(done_steps, total_steps), total_steps, stage)
                except Exception:
                    pass

        emit('发送 Dubias 2026-12 3 题数值挑战')

        def run_challenge(idx: int, ch: dict[str, Any]) -> tuple[int, dict[str, Any]]:
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError('用户已取消本次盲测')
            if mode == 'http':
                resp = FB.send(PB._http_call, '数值 · '+str(idx+1),
                    protocol=protocol,
                    endpoint=endpoint,
                    model=claimed_model,
                    api_key=api_key,
                    prompt=ch['prompt'],
                    max_tokens=8192,
                    temperature=1.0,
                    timeout=120.0,
                    **({'session_id': PB._new_opencode_session_id()} if needs_session else {}),
                )
            else:
                resp = FB.send(PB._cli_call,'CLI 数值',
                    cli_agent=cli_agent,
                    model=claimed_model,
                    prompt=ch['prompt'],
                    timeout=90.0,
                    reasoning_effort='low' if cli_agent == 'codex' else None,
                )
            return idx, resp

        cancelled = False
        with ThreadPoolExecutor(max_workers=3) as pool:
            futs = [pool.submit(run_challenge, i, ch) for i, ch in enumerate(challenges)]
            for fut in as_completed(futs):
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    for f in futs:
                        f.cancel()
                    break
                try:
                    idx, resp = fut.result()
                    metadata[idx]=FE.transport_info(resp,claimed_model)
                    request_rows[idx].update(status=resp.get('failure') or ('truncated' if resp.get('truncated') else 'ok'),
                        attempts=resp.get('attempts',1),elapsedMs=resp.get('elapsedMs'),
                        responseModel=resp.get('responseModel') or '')
                    outputs[idx] = {'text': str(resp.get('text') or ''), 'truncated':resp.get('truncated'), 'failure':resp.get('failure'),
                                    'expected_count': challenges[idx]['expected_count']}
                    if resp.get('responseModel'):
                        response_models.append(str(resp['responseModel']))
                except Exception as exc:
                    if '已取消' in str(exc):
                        cancelled = True
                    errors.append(PB._redact(str(exc), api_key))
                with step_lock:
                    done_steps += 1
                emit(f'Dubias 挑战完成 ({done_steps}/3)')

        if cancelled or (cancel_event is not None and cancel_event.is_set()):
            raise RuntimeError('用户已取消本次盲测')

        analysis = self.dubias.analyze_outputs(outputs, allow_partial=True)
        if analysis.get('used_outputs', 0) == 0 and errors:
            raise RuntimeError(errors[0])

        if mode == 'http' and include_tokenizer:
            emit('执行 Dubias 280 分词器贝叶斯后验')
            def on_tok_step() -> None:
                with step_lock:
                    nonlocal done_steps
                    done_steps += 1
                emit('执行 Dubias 280 分词器贝叶斯后验')
            try:
                tok_report = self._run_tokenizer_http(
                    protocol=protocol,
                    endpoint=endpoint,
                    model=claimed_model,
                    api_key=api_key,
                    claimed_model=claimed_model,
                    on_step=on_tok_step,
                    **({'session_id': PB._new_opencode_session_id()} if needs_session else {}),
                )
                for rm in tok_report.get('responseModels') or []:
                    if rm:
                        response_models.append(rm)
            except Exception as exc:
                tok_report = {
                    'supported': False,
                    'reason': f'分词器增量探测失败（已仅使用 Dubias 2026-12 行为归因）：{PB._redact(str(exc), api_key)}',
                    'baselineDrift': False,
                    'baselines': [],
                }
            done_steps = total_steps
            emit('生成 Top-5 归因报告')
        else:
            tok_report = {
                'supported': False,
                'reason': (
                    '已关闭分词器探针。' if mode == 'http'
                    else f'CLI 通道跳过分词器增量探针，采用 Dubias 2026-12（{len(self.dubias.model_ids)} 旗舰）数值序列指纹归因。'
                ),
                'baselineDrift': False,
                'baselines': [],
            }

        result = self._build_dubias_result(
            analysis=analysis,
            tok_report=tok_report,
            claimed_model=claimed_model,
            mode=mode,
            target=cli_agent if mode == 'cli' else endpoint,
            response_models=response_models,
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            simulated=False,
            errors=errors,
        )
        result['protocol']=PB.probe_protocol(protocol,endpoint) if mode=='http' else mode
        result['observations']=SC.public_observations(request_rows)
        result['collectionQuality']=FE.collection_quality(metadata,result.get('challengeEvidence') or ())
        SC.finish(self,result)
        if record:
            self._record_run(result)
        return result

    def _attach_group_context(self, result: dict[str, Any], payload: dict[str, Any]) -> None:
        ch = self.resolve_payload_channel(payload)
        result['channel'] = ch
        gid = str(payload.get('groupId') or '').strip()
        mid = str(payload.get('groupModelId') or '').strip()
        if gid and mid:
            grp, mdl = self.get_group_model(gid, mid, channel=ch)
            if grp and mdl:
                result['groupId'] = grp['id']
                result['groupName'] = grp['name']
                result['groupChannel'] = grp.get('channel') or ch
                result['groupModelId'] = mdl['id']
                result['groupModelName'] = mdl['name']

    def _bind_legacy(self,run,payload):
        FE.legacy_bind(self,run,payload,meter=FB.ACTIVE.get(),seal=SC.seal)

    @FB.guarded('identify', identification_limit, SC.seal)
    def run_identification(
        self,
        payload: dict[str, Any],
        *,
        allow_network: bool = False,
        on_progress: Callable[[int, int, str], None] | None = None,
        cancel_event: threading.Event | None = None,
        record: bool = True,
    ) -> dict[str, Any]:
        """Run blind model attribution via Dubias 2026-12 (83 flagship, 3-shot) or Pamela 161 (8-cell)."""
        mode = str(payload.get('mode') or 'http').lower()
        if mode not in ('http', 'cli'):
            raise ValueError('识别通道仅支持 http 或 cli')

        if 'versionCheck' in payload and type(payload['versionCheck']) is not bool:
            raise ValueError('versionCheck 必须是布尔值')
        if payload.get('versionCheck') is True:
            if type(payload.get('versionKnowledge', False)) is not bool:
                raise ValueError('versionKnowledge 必须是布尔值')
            if (mode != 'http' or payload.get('engine') != 'dubias' or payload.get('sixChecks')
                    or payload.get('pairRunId') or payload.get('includeSpecific') or payload.get('includePollution')):
                raise ValueError('版本精鉴仅支持独立 HTTP 数值引擎，不可与其他联检合并')
        if payload.get('sixChecks') is True or payload.get('versionCheck') is True:
            if mode != 'http' or payload.get('engine') != 'dubias':
                raise ValueError('五项联检仅支持 HTTP 数值引擎')
            version = payload.get('versionCheck') is True
            engine = None
            if version:
                import version_verifier as engine
                import audit_risk
                audit_risk.options(payload)
            result = SC.six(self,dict(payload, _collectAudit=version),allow_network,on_progress,cancel_event,
                            version_engine=engine)
            self._attach_group_context(result, payload)
            SC.finish(self,result)
            self._bind_legacy(result,payload)
            if version:
                import audit_sessions
                persistent = record and allow_network and not PB._is_loopback_url(str(payload.get('endpoint') or ''))
                audit_sessions.attach(self, payload, result, persistent)
                SC.seal(result)
            if record:
                self._record_run(result)
            return result
        raw_engine = str(payload.get('engine') or '').strip().lower()
        sim_scenario = str(payload.get('simScenario') or '').strip()
        if not raw_engine:
            if sim_scenario.startswith(('ds1214', 'gpt63', 'gemini4')) or str(payload.get('profile') or '').lower() == 'dubias':
                raw_engine = 'dubias'
            else:
                raw_engine = 'pamela'
        if raw_engine == 'dubias':
            res = self._run_dubias_identification(
                payload,
                allow_network=allow_network,
                on_progress=on_progress,
                cancel_event=cancel_event,
                record=False,
            )
            self._attach_group_context(res, payload)
            self._bind_legacy(res,payload)
            if record:
                self._record_run(res)
            return res

        profile_key = str(payload.get('profile') or 'quick').lower()
        if profile_key not in IDENT_PROFILES:
            profile_key = 'quick'
        prof = IDENT_PROFILES[profile_key]
        cells_n = int(payload.get('cells') or prof['cells'])
        samples_n = int(payload.get('samples') or prof['samples'])
        cells_n = max(1, min(8, cells_n))
        samples_n = max(1, min(15, samples_n))
        probes = list(PAMELA_PROBES[:cells_n])

        claimed_model = str(payload.get('model') or '').strip()
        endpoint = str(payload.get('endpoint') or '').strip()
        protocol = str(payload.get('protocol') or 'openai').lower()
        api_key = str(payload.get('apiKey') or '').strip()
        cli_agent = str(payload.get('cliAgent') or 'codex').lower()
        include_tokenizer = bool(payload.get('includeTokenizer', True))
        sim_scenario = str(payload.get('simScenario') or 'match_claude').strip()

        is_loopback = mode == 'http' and PB._is_loopback_url(endpoint)
        if not allow_network and not is_loopback:
            if on_progress is not None:
                try:
                    on_progress(0, cells_n * samples_n, '离线夹具盲测采样')
                except Exception:
                    pass
            result = self._simulate_identification(
                scenario=sim_scenario,
                mode=mode,
                profile_key=profile_key,
                claimed_model=claimed_model,
                endpoint=endpoint or 'https://relay-demo.invalid/v1/chat/completions',
                cli_agent=cli_agent,
            )
            if on_progress is not None:
                try:
                    on_progress(cells_n * samples_n, cells_n * samples_n, '盲测归因完成')
                except Exception:
                    pass
            result['protocol']=protocol if mode=='http' else mode
            self._attach_group_context(result, payload)
            SC.finish(self,result)
            self._bind_legacy(result,payload)
            if record:
                self._record_run(result)
            return result

        # Live execution (or local loopback mock server in tests)
        if mode == 'http':
            endpoint = PB._validate_http_url(endpoint, protocol=protocol)
            if not claimed_model:
                raise ValueError('HTTP 端点盲测需要填写请求用的模型名（可以是中转站对外标称的任意模型名）')
        else:
            if cli_agent not in PB.allowed_cli_agents():
                raise ValueError(f'不支持的本机 CLI：{cli_agent}')

        t0 = time.perf_counter()
        needs_session = mode == 'http' and PB._is_opencode_url(endpoint)
        jobs = [(p, rep) for rep in range(samples_n) for p in random.sample(probes, len(probes))]
        observations = [dict(cell=p['id'],repeat=r+1,status='missing') for p,r in jobs]
        metadata=[{} for _ in jobs]
        tok_est = TOKENIZER_MODEL["maximumProbes"]+4 if (mode == 'http' and include_tokenizer) else 0
        total_steps = len(jobs) + tok_est
        done_steps = 0
        step_lock = threading.Lock()
        cell_counts: dict[str, Counter[str]] = {p['id']: Counter() for p in probes}
        cell_valid: Counter[str] = Counter()
        response_models: list[str] = []
        errors: list[str] = []

        def emit(stage: str) -> None:
            if on_progress is not None:
                try:
                    on_progress(min(done_steps, total_steps), total_steps, stage)
                except Exception:
                    pass

        emit('开始 Pamela 8-Cell 行为采样')

        def run_one(probe: dict[str, str], rep: int) -> dict[str, Any]:
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError('用户已取消本次盲测')
            if mode == 'http':
                resp = FB.send(PB._http_call, '行为 · '+probe['id'],
                    protocol=protocol,
                    endpoint=endpoint,
                    model=claimed_model,
                    api_key=api_key,
                    system=probe['system'],
                    prompt=probe['prompt'],
                    max_tokens=512,
                    temperature=1.0,
                    timeout=45.0,
                    **({'session_id': PB._new_opencode_session_id()} if needs_session else {}),
                )
            else:
                resp = FB.send(PB._cli_call,'CLI 行为',
                    cli_agent=cli_agent,
                    model=claimed_model,
                    prompt=cli_pamela_prompt(probe),
                    timeout=45.0,
                    reasoning_effort='low' if cli_agent == 'codex' else None,
                )
            norm = normalize_pamela_answer(resp.get('text') or '', probe)
            return {
                'probeId': probe['id'], 'metadata':FE.transport_info(resp,claimed_model),
                'ok': not resp.get('failure') and not resp.get('truncated') and norm['answerClass'] == 'valid' and bool(norm['answer']),
                'attempts': resp.get('attempts',1), 'elapsedMs':resp.get('elapsedMs'),
                'answer': norm['answer'],
                'answerClass': 'truncated' if resp.get('truncated') else norm['answerClass'],
                'responseModel': resp.get('responseModel') or '',
            }

        workers = min(3, len(jobs)) if mode == 'http' else min(3, len(jobs))
        cancelled = False
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            futs = {pool.submit(run_one,p,rep):j for j,(p,rep) in enumerate(jobs)}
            for fut in as_completed(futs):
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    for f in futs:
                        f.cancel()
                    break
                try:
                    r = fut.result()
                    metadata[futs[fut]]=r['metadata']
                    observations[futs[fut]].update(status=r['answerClass'],responseModel=r['responseModel'],
                        elapsedMs=r.get('elapsedMs'),attempts=r.get('attempts'),
                        answerDigest=SC.digest(r['answer']) if r['ok'] else None)
                    if r['responseModel']:
                        response_models.append(r['responseModel'])
                    if r['ok'] and r['answer']:
                        cell_counts[r['probeId']][r['answer']] += 1
                        cell_valid[r['probeId']] += 1
                except Exception as exc:
                    if '已取消' in str(exc):
                        cancelled = True
                    errors.append(PB._redact(str(exc), api_key))
                with step_lock:
                    done_steps += 1
                emit(f'行为分布采样 ({done_steps}/{len(jobs)})')

        if cancelled or (cancel_event is not None and cancel_event.is_set()):
            raise RuntimeError('用户已取消本次盲测')

        if sum(cell_valid.values()) == 0 and errors:
            raise RuntimeError(errors[0])

        # Stage 2: Dubias tokenizer posterior (HTTP only)
        if mode == 'http' and include_tokenizer:
            emit('执行 Dubias 280 分词器贝叶斯后验')
            def on_tok_step() -> None:
                with step_lock:
                    nonlocal done_steps
                    done_steps += 1
                emit('执行 Dubias 280 分词器贝叶斯后验')
            try:
                tok_report = self._run_tokenizer_http(
                    protocol=protocol,
                    endpoint=endpoint,
                    model=claimed_model,
                    api_key=api_key,
                    claimed_model=claimed_model,
                    on_step=on_tok_step,
                    **({'session_id': PB._new_opencode_session_id()} if needs_session else {}),
                )
                for rm in tok_report.get('responseModels') or []:
                    if rm:
                        response_models.append(rm)
            except Exception as exc:
                tok_report = {
                    'supported': False,
                    'reason': f'分词器增量探测失败（已仅使用行为归因）：{PB._redact(str(exc), api_key)}',
                    'baselineDrift': False,
                    'baselines': [],
                }
            done_steps = total_steps
            emit('生成 Top-5 归因报告')
        else:
            tok_report = {
                'supported': False,
                'reason': (
                    '已关闭分词器探针。' if mode == 'http'
                    else 'CLI 通道自带宿主机系统提示词与包装层，跳过分词器增量探针，采用 Pamela 行为分布归因。'
                ),
                'baselineDrift': False,
                'baselines': [],
            }

        observed_cells = {pid: dict(cnt) for pid, cnt in cell_counts.items()}
        cell_summaries = []
        for p in probes:
            pid = p['id']
            cdict = observed_cells[pid]
            top_mode = sorted(cdict.items(), key=lambda kv: (-kv[1], kv[0]))[0][0] if cdict else '—'
            cell_summaries.append({
                'id': pid,
                'language': p['language'],
                'valid': cell_valid[pid],
                'requested': samples_n,
                'mode': top_mode,
                'counts': cdict,
            })

        comparison = self.compare_behavioral(observed_cells, probes, claimed_model=claimed_model)
        v_eval = self._evaluate_verdict(
            comparison=comparison,
            tokenizer_report=tok_report,
            claimed_model=claimed_model,
            profile_key=profile_key,
            cells_count=cells_n,
            samples_per_cell=samples_n,
            valid_samples=sum(cell_valid.values()),
            requested_samples=len(jobs),
        )

        fp_material = json.dumps({'cells': [p['id'] for p in probes], 'counts': observed_cells}, sort_keys=True, ensure_ascii=False)
        fp_id = 'id_' + hashlib.sha256(fp_material.encode('utf-8')).hexdigest()[:12]

        result = {
            'id': f'ident-{uuid.uuid4().hex}',
            'fingerprintId': fp_id,
            'timestamp': time.strftime('%Y-%m-%d %H:%M:%S'),
            'ts': time.time(),
            'engine': 'pamela',
            'metricMode': 'jsd',
            'mode': mode,
            'profile': profile_key,
            'profileLabel': prof['label'],
            'target': cli_agent if mode == 'cli' else endpoint,
            'claimedModel': claimed_model,
            'responseModels': sorted(set(response_models)),
            'simulated': False,
            'simScenario': '',
            'cellsRequested': cells_n,
            'samplesPerCell': samples_n,
            'samplesRequested': len(jobs),
            'samplesValid': sum(cell_valid.values()),
            'elapsedMs': round((time.perf_counter() - t0) * 1000.0, 1),
            'verdict': v_eval['verdict'],
            'verdictLabel': v_eval['verdictLabel'],
            'tone': v_eval['tone'],
            'summary': v_eval['summary'],
            'threshold': v_eval['threshold'],
            'eerPct': v_eval['eerPct'],
            'openSetRejected': v_eval['openSetRejected'],
            'canEnroll': v_eval['canEnroll'],
            'crossCheck': v_eval['crossCheck'],
            'claimedRef': comparison['claimedRef'],
            'referenceDigest': comparison.get('referenceDigest'),
            'claimedMatch': comparison['claimedMatch'],
            'topMatches': comparison['matches'][:5],
            'totalBankCompared': len(comparison['matches']),
            'cells': cell_summaries,
            'observedCells': observed_cells,
            'tokenizer': tok_report,
            'errors': errors[:3],
        }
        result['protocol']=protocol if mode=='http' else mode
        result['observations'] = SC.public_observations(observations)
        result['collectionQuality']=FE.collection_quality(metadata)
        self._attach_group_context(result, payload)
        SC.finish(self,result)
        self._bind_legacy(result,payload)
        if record:
            self._record_run(result)
        return result

    def score_observed_cells(
        self,
        observed_cells: dict[str, dict[str, int]],
        *,
        claimed_model: str = '',
        source_mode: str = 'desktop',
        target: str = 'desktop',
        profile_key: str = 'quick',
        simulated: bool = False,
        note: str = '',
        record: bool = True,
        source: str = '', session_code: str = '',
    ) -> dict[str, Any]:
        """Score externally collected Pamela cell counts (Desktop Harvest / Paste / MCP)."""
        probes = [p for p in PAMELA_PROBES if p['id'] in observed_cells and sum((observed_cells.get(p['id']) or {}).values()) > 0]
        if not probes:
            raise ValueError('未解析到有效的 Pamela 探针回答（请确认包含至少 1 组有效单词/汉字响应）')

        cells_n = len(probes)
        counts_per_cell = [sum(int(v) for v in (observed_cells.get(p['id']) or {}).values()) for p in probes]
        total_valid = sum(counts_per_cell)
        eff_samples = max(1, min(15, round(total_valid / max(1, cells_n))))
        cal_cells = 8 if cells_n >= 6 else 4
        cal_samples = 15 if eff_samples >= 12 else (10 if eff_samples >= 8 else 5)

        tok_report = {
            'supported': False,
            'reason': note or '桌面端回采 / MCP 会话模式仅采集行为回答分布；若需分词器后验，可配合本机 127.0.0.1 观测代理使用。',
            'baselineDrift': False,
            'baselines': [],
        }
        comparison = self.compare_behavioral(observed_cells, probes, claimed_model=claimed_model)
        v_eval = self._evaluate_verdict(
            comparison=comparison,
            tokenizer_report=tok_report,
            claimed_model=claimed_model,
            profile_key=profile_key,
            cells_count=cal_cells,
            samples_per_cell=cal_samples,
            valid_samples=total_valid,
            requested_samples=max(total_valid, cal_cells * 3),
        )
        # Relax minimum sample guard gently for interactive desktop accumulation (allow >=4 total across >=4 cells with a clear note)
        if v_eval['verdict'] == 'INCONCLUSIVE' and cells_n >= 4 and total_valid >= 4 and comparison['matches']:
            v_eval = self._evaluate_verdict(
                comparison=comparison,
                tokenizer_report=tok_report,
                claimed_model=claimed_model,
                profile_key=profile_key,
                cells_count=cal_cells,
                samples_per_cell=cal_samples,
                valid_samples=total_valid,
                requested_samples=total_valid,
            )
            v_eval['summary'] = f'（当前累计 {total_valid} 条桌面端样本，建议继续多开新对话累计至 20+ 条以提升精度）' + v_eval['summary']

        cell_summaries = []
        for p in probes:
            pid = p['id']
            cdict = {str(k): int(v) for k, v in (observed_cells.get(pid) or {}).items() if int(v) > 0}
            top_mode = sorted(cdict.items(), key=lambda kv: (-kv[1], kv[0]))[0][0] if cdict else '—'
            cell_summaries.append({
                'id': pid,
                'language': p['language'],
                'valid': sum(cdict.values()),
                'requested': max(5, sum(cdict.values())),
                'mode': top_mode,
                'counts': cdict,
            })

        fp_material = json.dumps({'cells': [p['id'] for p in probes], 'counts': observed_cells}, sort_keys=True, ensure_ascii=False)
        fp_id = 'id_' + hashlib.sha256(fp_material.encode('utf-8')).hexdigest()[:12]
        result = {
            'id': f'ident-{uuid.uuid4().hex}',
            'fingerprintId': fp_id,
            'timestamp': time.strftime('%Y-%m-%d %H:%M:%S'),
            'ts': time.time(),
            'engine': 'pamela',
            'metricMode': 'jsd',
            'mode': source_mode,
            'profile': profile_key,
            'profileLabel': f'桌面端回采 ({cells_n} 组 · {total_valid} 样本)',
            'target': target,
            'claimedModel': claimed_model,
            'responseModels': [],
            'simulated': simulated,
            'simScenario': '',
            'cellsRequested': cells_n,
            'samplesPerCell': eff_samples,
            'samplesRequested': max(total_valid, cal_cells * 5),
            'samplesValid': total_valid,
            'elapsedMs': 0.0,
            'verdict': v_eval['verdict'],
            'verdictLabel': v_eval['verdictLabel'],
            'tone': v_eval['tone'],
            'summary': v_eval['summary'],
            'threshold': v_eval['threshold'],
            'eerPct': v_eval['eerPct'],
            'openSetRejected': v_eval['openSetRejected'],
            'canEnroll': v_eval['canEnroll'],
            'crossCheck': v_eval['crossCheck'],
            'claimedRef': comparison['claimedRef'],
            'referenceDigest': comparison.get('referenceDigest'),
            'claimedMatch': comparison['claimedMatch'],
            'topMatches': comparison['matches'][:5],
            'totalBankCompared': len(comparison['matches']),
            'cells': cell_summaries,
            'observedCells': {pid: dict(cnt) for pid, cnt in observed_cells.items() if cnt},
            'tokenizer': tok_report,
            'errors': [],
        }
        result.update(source=source, sessionCode=session_code)
        SC.finish(self,result)
        self._bind_legacy(result,{})
        if record:
            self._record_run(result)
        return result

    @staticmethod
    def _channel_key(mode: str, target: str, claimed_model: str, *, group_id: str = '', group_model_id: str = '') -> str:
        gid = str(group_id or '').strip()
        mid = str(group_model_id or '').strip()
        if gid and mid:
            return f'group:{gid}::model:{mid}'
        m = str(mode or 'http').strip().lower()
        t = str(target or '').strip()
        if m == 'http':
            host = urllib.parse.urlparse(t).netloc.lower() or t.lower()
        else:
            host = f'{m}:{t.lower() or m}'
        claim_norm = model_basename(claimed_model) or 'blind'
        return f'{host}::{claim_norm}'

    @classmethod
    def _extract_snapshot_summary(cls, run: dict[str, Any]) -> dict[str, Any]:
        top1 = (run.get('topMatches') or [{}])[0] or {}
        tok = run.get('tokenizer') or {}
        tv_top = (tok.get('verdict') or {}).get('top') or {}
        baselines = tok.get('baselines') or []
        gid = str(run.get('groupId') or '').strip()
        mid = str(run.get('groupModelId') or '').strip()
        ck = cls._channel_key(
            str(run.get('mode') or 'http'),
            str(run.get('target') or ''),
            str(run.get('claimedModel') or ''),
            group_id=gid,
            group_model_id=mid,
        )
        audit = run.get('audit') or {}
        task_items = {}
        for t in (audit.get('tasks') or []):
            if t.get('group') == 1:
                k = next((key for key, lbl in BT.NAMES.items() if lbl == t.get('test')), None)
                if k:
                    task_items[k] = t.get('passed')
        return {
            'channelKey': ck,
            'channel': str(run.get('groupChannel') or run.get('channel') or ''),
            'groupId': gid,
            'groupName': str(run.get('groupName') or ''),
            'groupModelId': mid,
            'groupModelName': str(run.get('groupModelName') or ''),
            'context': dict(run.get('context') or {}),
            'tier': 'demo' if run.get('simulated') else 'observation' if run.get('context') else 'pending',
            'comparisonKey': SC.digest([run.get('context'), {k:run.get(k) for k in
                    ('engine','mode','profile','protocol','simulated','referenceDigest','samplesRequested','setupDigest')}]),
            'runId': str(run.get('id') or ''),
            'timestamp': str(run.get('timestamp') or ''),
            'engine': str(run.get('engine') or ('dubias' if run.get('metricMode') == 'prob' else 'pamela')),
            'mode': str(run.get('mode') or 'http'),
            'protocol': str(run.get('protocol') or ''),
            'target': str(run.get('target') or ''),
            'claimedModel': str(run.get('claimedModel') or ''),
            'responseModels': list(run.get('responseModels') or []),
            'verdict': str(run.get('verdict') or ''),
            'verdictLabel': str(run.get('verdictLabel') or ''),
            'top1Model': str(top1.get('model') or ''),
            'top1Pct': float(
                top1['probabilityPct'] if top1.get('probabilityPct') is not None
                else (top1['probPct'] if top1.get('probPct') is not None else (top1.get('similarityPct') or 0.0))
            ),
            'top1Score': float(top1['score']) if top1.get('score') is not None else None,
            'top1Jsd': float(top1['meanJsd']) if top1.get('meanJsd') is not None else None,
            'tokTopId': str(tv_top.get('id') or '') if tok.get('supported') else '',
            'tokBaseline': int(baselines[0]) if baselines else None,
            'taskSeed': audit.get('seed'),
            'taskVersion': audit.get('taskVersion'),
            'taskItems': task_items,
            'capabilityMatrix': dict((run.get('specificAudit') or {}).get('capabilityMatrix') or {}),
            'pollutionVerdict': ((run.get('specificAudit') or {}).get('pollution') or {}).get('verdict') or '',
            'elapsedMs': float(run.get('elapsedMs') or 0.0),
        }

    def _compute_drift_compare(self, run: dict[str, Any]) -> dict[str, Any] | None:
        if not run.get('context') or any(d.get('issues') for d in run.get('challengeEvidence',[])):
            return None
        cur = self._extract_snapshot_summary(run)
        ck = cur['channelKey']
        ref: dict[str, Any] | None = None
        basis = 'previous'

        pinned = self.ident_snapshots.get(ck)
        if pinned and pinned.get('runId') != cur['runId'] and pinned.get('comparisonKey')==cur['comparisonKey']:
            ref = pinned
            basis = 'snapshot'
        else:
            for prev_run in self.ident_runs:
                if prev_run.get('id') == cur['runId'] or prev_run.get('canSnapshot') is False:
                    continue
                prev_ck = prev_run.get('channelKey') or self._channel_key(
                    str(prev_run.get('mode') or 'http'),
                    str(prev_run.get('target') or ''),
                    str(prev_run.get('claimedModel') or ''),
                )
                if prev_ck == ck:
                    prev = self._extract_snapshot_summary(prev_run)
                    if prev.get('comparisonKey')!=cur['comparisonKey']:
                        continue
                    ref = prev
                    basis = 'previous'
                    break

        if not ref or not cur['top1Model'] or not ref.get('top1Model'):
            return None

        top1_changed = model_basename(cur['top1Model']) != model_basename(ref['top1Model'])
        prob_delta = round(cur['top1Pct'] - float(ref.get('top1Pct') or 0.0), 1)
        score_delta = (
            round(cur['top1Score'] - float(ref['top1Score']), 2)
            if cur['top1Score'] is not None and ref.get('top1Score') is not None
            else None
        )
        tok_changed = bool(cur['tokTopId'] and ref.get('tokTopId') and cur['tokTopId'] != ref.get('tokTopId'))
        base_delta = (
            cur['tokBaseline'] - int(ref['tokBaseline'])
            if cur['tokBaseline'] is not None and ref.get('tokBaseline') is not None
            else None
        )
        lat_delta_pct = (
            round(((cur['elapsedMs'] - float(ref['elapsedMs'])) / float(ref['elapsedMs'])) * 100.0, 1)
            if not run.get('simulated') and cur['elapsedMs'] > 0 and float(ref.get('elapsedMs') or 0.0) > 100.0
            else None
        )

        notes: list[str] = []
        status = 'stable'
        if top1_changed:
            status = 'alert'
            notes.append(f'Top-1 已从 {ref["top1Model"]} 变为 {cur["top1Model"]}（请核对参考版本与配置）')
        if tok_changed:
            status = 'alert'
            notes.append(f'分词器词表从 {ref["tokTopId"]} 切换为 {cur["tokTopId"]}')
        if base_delta is not None and abs(base_delta) >= 3:
            status = 'alert'
            sign = '+' if base_delta > 0 else ''
            notes.append(f'空模板基线偏移 {sign}{base_delta} tok（疑似注入或变更系统提示词）')
        if run.get('verdict') in ('SUSPECTED_ROUTING','WATCH_DRIFT') and status=='stable':
            status='warn'
            notes.append('首批首选未变，仍需核对批内分歧' if run.get('audit') else '汇总首选未改变，本批分歧仍需复核')
        if status == 'stable' and prob_delta <= -15.0:
            status = 'warn'
            notes.append(f'首选指标变化 {prob_delta:.1f} 个百分点')
        if status == 'stable' and lat_delta_pct is not None and lat_delta_pct >= 80.0:
            status = 'warn'
            notes.append(f'响应耗时上升 +{lat_delta_pct:.0f}%')

        basis_label = '信道快照' if basis == 'snapshot' else ('上次回放' if run.get('simulated') else '上次实测')
        if not notes:
            delta_txt = f'（首选指标 {prob_delta:+.1f} 个百分点' + (f'，基线 {base_delta:+d} tok' if base_delta is not None else '') + '）'
            summary = f'对比{basis_label}（{ref["timestamp"]}）：Top-1 仍为 {cur["top1Model"]}，此项只比较两次汇总首选{delta_txt}。'
        else:
            summary = f'对比{basis_label}（{ref["timestamp"]}）：' + '；'.join(notes) + '。'

        return {
            'basis': basis,
            'basisLabel': basis_label,
            'channelKey': ck,
            'refRunId': ref.get('runId', ''),
            'refTimestamp': ref.get('timestamp', ''),
            'refTop1': ref.get('top1Model', ''),
            'curTop1': cur['top1Model'],
            'top1Changed': top1_changed,
            'probDeltaPct': prob_delta,
            'scoreDelta': score_delta,
            'tokChanged': tok_changed,
            'refTok': ref.get('tokTopId', ''),
            'curTok': cur['tokTopId'],
            'baselineDelta': base_delta,
            'latencyDeltaPct': lat_delta_pct,
            'status': status,
            'summary': summary,
        }

    def save_ident_snapshot(
        self,
        run_id: str,
        *,
        group_id: str = '',
        group_model_id: str = '',
        channel: str = '',
    ) -> dict[str, Any]:
        """Pin a completed blind identification run as the drift baseline under a specific channel's (group, model) or legacy channel."""
        with self._lock:
            run = next((r for r in self.ident_runs if r.get('id') == run_id), None)
            if not run:
                raise ValueError('未找到对应的盲测识别记录')
            if run.get('canSnapshot') is not True or SC.digest(SC.evidence(run))!=run.get('evidenceDigest'):
                raise ValueError('本次盲测结果不能设为信道快照')

            gid = str(group_id or run.get('groupId') or '').strip()
            mid = str(group_model_id or run.get('groupModelId') or '').strip()
            tier = FE.check_link(self,run,gid,mid,channel)
            snap = self._extract_snapshot_summary(run)
            snap.update(savedAt=time.strftime('%Y-%m-%d %H:%M:%S'), tier=tier, evidenceDigest=run['evidenceDigest'])
            ck = snap['channelKey']
            if gid:
                grp = next(g for g in self.groups if g['id']==gid)
                mdl = next(m for m in grp['models'] if m['id']==mid)
                old = dict(mdl)
                if (mdl.get('snapshot') or {}).get('tier') not in (None,'pending',tier):
                    raise ValueError('演示与正式快照必须分组保存')
                hist = [s for s in mdl.get('snapshots',[]) if s.get('runId')!=run_id]
                mdl.update(snapshot=snap,snapshots=[snap,*hist[:9]])
                try:
                    self._save_groups()
                except Exception:
                    mdl.update(old)
                    raise
                self.ident_snapshots[ck] = snap
            else:
                previous = dict(self.ident_snapshots)
                if self.ident_snapshots.get(ck,{}).get('tier') not in (None,'pending',tier):
                    raise ValueError('演示与正式快照必须分组保存')
                self.ident_snapshots[ck] = snap
                try:
                    self._save_snapshots()
                except Exception:
                    self.ident_snapshots=previous
                    raise
            snap=json.loads(json.dumps(snap))
            return snap

    def _record_run(self, run: dict[str, Any]) -> None:
        SC.finish(self,run)
        with self._lock:
            run['channelKey'] = self._channel_key(
                str(run.get('mode') or 'http'),
                str(run.get('target') or ''),
                str(run.get('claimedModel') or ''),
                group_id=str(run.get('groupId') or ''),
                group_model_id=str(run.get('groupModelId') or ''),
            )
            run['driftCompare'] = self._compute_drift_compare(run)
            previous=self.ident_runs
            self.ident_runs=[run,*previous[:19]]
            try:
                self._save_runs()
            except Exception:
                self.ident_runs=previous
                raise

    def enroll_from_run(
        self,
        run_id: str,
        *,
        model_id: str = '',
        vendor: str = '',
        note: str = '',
    ) -> dict[str, Any]:
        """Enroll a completed blind identification run into the isolated custom reference bank."""
        with self._lock:
            run = next((r for r in self.ident_runs if r.get('id') == run_id), None)
            if not run:
                raise ValueError('未找到对应的盲测识别记录')
            if (not run.get('context') or run.get('source') not in ('http','simulation')
                    or not run.get('canEnroll') or run.get('threshold') is None or run.get('engine')!='pamela'):
                raise ValueError('来源不明、样本不完整或不可收录为参考指纹')
            observed = run.get('observedCells') or {}
            usable = {pid: cnt for pid, cnt in observed.items() if isinstance(cnt, dict) and sum(cnt.values()) > 0}
            if len(usable) < 4:
                raise ValueError('有效采样单元格不足 4 组，不能收录为本机参考')

            raw_id = str(model_id or run.get('claimedModel') or '').strip()
            if not raw_id:
                raise ValueError('请输入要收录的模型标识（如 openai/gpt-6-luna）')
            clean_id = re.sub(r'[^0-9A-Za-z._:/-]+', '-', raw_id).strip('-')
            if not clean_id:
                raise ValueError('模型标识格式无效')
            if '/' not in clean_id:
                v_guess = str(vendor or model_vendor(clean_id) or 'custom').strip().lower()
                canonical_id = f'{v_guess}/{clean_id}'
            else:
                canonical_id = clean_id.lower()
                v_guess = str(vendor or canonical_id.split('/', 1)[0]).strip().lower()

            cells_payload = {
                pid: {'n': sum(int(v) for v in cnt.values()), 'counts': {str(k): int(v) for k, v in cnt.items() if int(v) > 0}}
                for pid, cnt in usable.items()
            }
            entry = {
                'id': canonical_id,
                'label': raw_id,
                'vendor': v_guess or 'custom',
                'enrolledAt': time.strftime('%Y-%m-%d %H:%M:%S'),
                'mode': run.get('mode') or 'http',
                'sourceRunId': run_id,
                'note': str(note or '')[:160],
                'cells': cells_payload,
            }
            entry['referenceOnly'] = True
            entry['simulated'] = bool(run.get('simulated'))
            if canonical_id in self.pamela['models'] or canonical_id in self.custom_models:
                raise ValueError('参考标识已存在，不允许覆盖')
            entry['channelId']=run['context']['channelId']
            self.custom_models[canonical_id]=entry
            try:
                self._save_custom_bank()
            except Exception:
                self.custom_models.pop(canonical_id,None)
                raise
            return entry

    def delete_custom_model(self, model_id: str) -> bool:
        with self._lock:
            if model_id in self.custom_models:
                old=self.custom_models.pop(model_id)
                try:
                    self._save_custom_bank()
                except Exception:
                    self.custom_models[model_id]=old
                    raise
                return True
            return False

    def seed_demo_runs(self) -> None:
        """Seed deterministic demo identification runs + default group/model showcasing snapshot + drift + Pamela swap."""
        with self._lock:
            if not self.groups:
                self.groups = [{
                    'id': 'grp-demo-default',
                    'channel': 'http:go',
                    'name': 'Demo 默认分组',
                    'createdAt': '2026-12-14 21:30:00',
                    'models': [{
                        'id': 'mdl-demo-ds1214',
                        'name': 'deepseek-v4.1-flash-1214',
                        'createdAt': '2026-12-14 21:30:00',
                        'snapshot': None,
                        'snapshots': [],
                        'probeBaselines': {},
                        'probeBaseline': None,
                    }],
                }]
                self._save_groups()
            if self.ident_runs:
                return
            r_ds1214 = self._run_dubias_identification(
                {
                    'mode': 'http',
                    'engine': 'dubias',
                    'model': 'deepseek-v4.1-flash-1214',
                    'endpoint': 'https://relay-demo.invalid/v1/chat/completions',
                    'includeTokenizer': True,
                    'simScenario': 'ds1214_match',
                },
                allow_network=False,
            )
            # Pin the genuine ds1214 run under the default demo group/model so stale 1017 demonstrates cross-time detection
            r_ds1214['timestamp'] = '2026-12-14 21:30:00'
            r_ds1214['channel'] = 'http:go'
            r_ds1214['groupChannel'] = 'http:go'
            r_ds1214['groupId'] = 'grp-demo-default'
            r_ds1214['groupName'] = 'Demo 默认分组'
            r_ds1214['groupModelId'] = 'mdl-demo-ds1214'
            r_ds1214['groupModelName'] = 'deepseek-v4.1-flash-1214'
            r_ds1214['channelKey'] = self._channel_key('http', '', '', group_id='grp-demo-default', group_model_id='mdl-demo-ds1214')
            self._bind_legacy(r_ds1214, r_ds1214)
            SC.seal(r_ds1214)
            snap = self._extract_snapshot_summary(r_ds1214)
            snap['savedAt'] = '2026-12-14 21:30:00'
            self.ident_snapshots[snap['channelKey']] = snap
            self._save_snapshots()
            demo_mdl = self.groups[0]['models'][0]
            demo_mdl['snapshot'] = json.loads(json.dumps(snap, ensure_ascii=False))
            demo_mdl['snapshots'] = [json.loads(json.dumps(snap, ensure_ascii=False))]
            self._save_groups()

            r_ds_stale = self._run_dubias_identification(
                {
                    'mode': 'http',
                    'engine': 'dubias',
                    'model': 'deepseek-v4.1-flash-1214',
                    'endpoint': 'https://relay-demo.invalid/v1/chat/completions',
                    'includeTokenizer': True,
                    'simScenario': 'ds1214_stale_1017',
                },
                allow_network=False,
            )
            r_ds_stale['channel'] = 'http:go'
            r_ds_stale['groupChannel'] = 'http:go'
            r_ds_stale['groupId'] = 'grp-demo-default'
            r_ds_stale['groupName'] = 'Demo 默认分组'
            r_ds_stale['groupModelId'] = 'mdl-demo-ds1214'
            r_ds_stale['groupModelName'] = 'deepseek-v4.1-flash-1214'
            r_ds_stale['channelKey'] = snap['channelKey']
            r_swap = self._simulate_identification(
                scenario='swap_claude_to_qwen',
                mode='http',
                profile_key='standard',
                claimed_model='anthropic/claude-opus-4.6',
                endpoint='https://relay-demo.invalid/v1/chat/completions',
                cli_agent='codex',
            )
            r_swap['channelKey'] = self._channel_key('http', 'https://relay-demo.invalid/v1/chat/completions', 'anthropic/claude-opus-4.6')
            r_ds1214['driftCompare'] = None
            r_ds_stale['driftCompare'] = self._compute_drift_compare(r_ds_stale)
            SC.finish(self,r_swap)
            self._bind_legacy( r_swap, r_swap)
            self.ident_runs = [r_ds1214, r_ds_stale, r_swap]
            self._save_runs()
            if not self.specific_runs:
                import specific_probes as SP
                s_clean = SP.run_specific_suite({
                    'mode': 'http',
                    'model': 'gpt-6.3-astra',
                    'protocol': 'responses',
                    'simScenario': 'astra63_native_clean',
                }, allow_network=False)
                s_poll = SP.run_specific_suite({
                    'mode': 'http',
                    'model': 'claude-opus-5.5',
                    'protocol': 'anthropic',
                    'simScenario': 'reverse_proxy_polluted',
                }, allow_network=False)
                self.specific_runs = [s_clean, s_poll]
                self._save_specific_runs()

    def build_payload(self) -> dict[str, Any]:
        with self._lock:
            bank = self.bank_summary()
            return {
                'bank': bank,
                'historyWarnings': ['旧记录损坏或不支持，原文件已保留，相关写入已停用：'+p.name
                                    for p in sorted(self._files.blocked)],
                'bankStatus': dict(bank['dubiasStatus']),
                'snapshots': dict(self.ident_snapshots),
                'groups': self.list_groups(),
                'profiles': [
                    {'key': k, 'label': v['label'], 'cells': v['cells'], 'samples': v['samples']}
                    for k, v in IDENT_PROFILES.items()
                ],
                'runs': list(self.ident_runs[:12]),
                'specificRuns': list(self.specific_runs[:12]),
            }
