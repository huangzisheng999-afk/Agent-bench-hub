"""Declarative flagship model capability profiles and clean prompt-token overhead baselines.

Loads bundled `app/data/model_profiles.json` and optional isolated user overrides under
`AGENT_BENCH_HOME/data/model-profile-overrides.json`.
Reuses `dubias_detector.DUBIAS_MODEL_ALIASES` so rolling aliases (`ds1214`, `6.3-astra`, etc.)
resolve consistently across Dubias, Pamela, and Model-Specific Probes.
"""
from __future__ import annotations

from copy import deepcopy
from functools import lru_cache
import json
import os
from pathlib import Path
import re
from typing import Any

import dubias_detector as DD

DATA_DIR = Path(__file__).resolve().parent / 'data'
PROFILES_PATH = DATA_DIR / 'model_profiles.json'

VALID_CAP_LEVELS = ('native', 'limited', 'protocol_dependent', 'none')
MODALITY_LABELS = {
    'image': '图像空间',
    'audio': '原生声学音频',
    'video': '原生视频时序',
    'av_sync': '音画跨模态同步',
    'pdf': '原生视觉 PDF',
}


@lru_cache(maxsize=2)
def _load_bundled(path_str: str) -> dict[str, Any]:
    return json.loads(Path(path_str).read_text(encoding='utf-8'))


@lru_cache(maxsize=2)
def _bundled_index(path_str: str):
    reg = _load_bundled(path_str)
    profiles = reg.get('profiles') or []
    by_id: dict[str, dict[str, Any]] = {}
    compiled: list[tuple[dict[str, Any], tuple[re.Pattern[str], ...]]] = []
    for item in profiles:
        pid = str(item.get('id') or '').lower()
        if pid and pid not in by_id:
            by_id[pid] = item
        pats = tuple(re.compile(pat, re.IGNORECASE) for pat in (item.get('patterns') or []))
        if pats:
            compiled.append((item, pats))
    return reg, by_id, tuple(compiled)


def load_registry(path: Path = PROFILES_PATH) -> dict[str, Any]:
    return deepcopy(_load_bundled(str(Path(path).resolve())))


_FALLBACK_OVERRIDES_PATH: Path | None = None


def set_default_overrides_path(path: Path | str | None) -> None:
    """Register fallback override path when AGENT_BENCH_HOME is unset."""
    global _FALLBACK_OVERRIDES_PATH
    _FALLBACK_OVERRIDES_PATH = Path(path).expanduser().resolve() if path else None


def _default_overrides_path() -> Path | None:
    home = os.environ.get('AGENT_BENCH_HOME', '').strip()
    if home:
        return Path(home).expanduser().resolve() / 'data' / 'model-profile-overrides.json'
    return _FALLBACK_OVERRIDES_PATH


def overrides_path_for(owner: Any) -> Path | None:
    """Resolve the authoritative override file path for a ModelIdentifier / service owner."""
    runs_path = getattr(owner, 'runs_store_path', None)
    if runs_path is not None:
        candidate = Path(runs_path).expanduser().resolve().parent / 'model-profile-overrides.json'
        if candidate.is_file():
            return candidate
        default = _default_overrides_path()
        if default is not None and default.is_file():
            return default
        return candidate
    return _default_overrides_path()


def load_user_overrides(overrides_path: Path | None = None) -> dict[str, Any]:
    p = overrides_path if overrides_path is not None else _default_overrides_path()
    if p is None or not Path(p).is_file():
        return {}
    try:
        raw = json.loads(Path(p).read_text(encoding='utf-8'))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def save_user_override(
    profile_id: str,
    patch: dict[str, Any],
    *,
    overrides_path: Path | None = None,
) -> dict[str, Any]:
    """Persist a user override for a profile's expected capabilities or disabled checks."""
    pid = str(profile_id or '').strip()
    if not pid:
        raise ValueError('profile_id 不能为空')
    p = overrides_path if overrides_path is not None else _default_overrides_path()
    if p is None:
        raise ValueError('未配置用户数据目录，无法保存画像覆盖')
    cur = load_user_overrides(p)
    entry = dict(cur.get(pid) or {})
    if isinstance(patch.get('capabilities'), dict):
        caps = dict(entry.get('capabilities') or {})
        for k, v in patch['capabilities'].items():
            if k in MODALITY_LABELS and v in VALID_CAP_LEVELS:
                caps[k] = v
        entry['capabilities'] = caps
    if isinstance(patch.get('disabledProbes'), list):
        entry['disabledProbes'] = [str(x).strip() for x in patch['disabledProbes'] if str(x).strip()]
    if 'confidence' in patch:
        entry['confidence'] = 'user_override'
    else:
        entry['confidence'] = 'user_override'
    cur[pid] = entry
    Path(p).parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(p).with_suffix('.tmp')
    tmp.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(p)
    return entry


def normalize_model_tail(model_name: str) -> str:
    raw = str(model_name or '').strip().lower()
    if not raw:
        return ''
    tail = raw.split('/')[-1].split(':')[0].replace('_', '-')
    tail = DD.DUBIAS_MODEL_ALIASES.get(tail, tail)
    # Strip trailing effort suffix if present
    stripped = re.sub(r'-(xhigh|high|medium|low|minimal|max)$', '', tail)
    if stripped in DD.DUBIAS_MODEL_ALIASES:
        return DD.DUBIAS_MODEL_ALIASES[stripped]
    return tail


def _clone_json(obj: Any) -> Any:
    """Fast deep copy for JSON-shaped dicts/lists (avoids copy.deepcopy memo overhead)."""
    if isinstance(obj, dict):
        return {k: _clone_json(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_clone_json(v) for v in obj]
    return obj


def _apply_override(profile: dict[str, Any], override: dict[str, Any] | None) -> dict[str, Any]:
    out = _clone_json(profile)
    if not override:
        return out
    if isinstance(override.get('capabilities'), dict):
        caps = dict(out.get('capabilities') or {})
        for k, v in override['capabilities'].items():
            if k in MODALITY_LABELS and v in VALID_CAP_LEVELS:
                caps[k] = v
        out['capabilities'] = caps
    if isinstance(override.get('disabledProbes'), list):
        disabled = set(str(x) for x in override['disabledProbes'])
        out['disabledProbes'] = sorted(disabled)
        out['recommendedProbes'] = [x for x in (out.get('recommendedProbes') or []) if x not in disabled]
    out['confidence'] = 'user_override'
    out['userOverrideApplied'] = True
    return out


def resolve_profile(
    claimed_model: str,
    *,
    overrides: dict[str, Any] | None = None,
    overrides_path: Path | None = None,
    endpoint_metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Match a claimed model string to its declarative capability profile, enriched by real endpoint metadata."""
    reg, by_id, compiled = _bundled_index(str(PROFILES_PATH.resolve()))
    ov_map = overrides if overrides is not None else load_user_overrides(overrides_path)
    tail = normalize_model_tail(claimed_model)

    matched = None
    if tail:
        # 1. Exact profile id match
        matched = by_id.get(tail)
        # 2. Precompiled regex pattern match
        if matched is None:
            for item, pats in compiled:
                if any(pat.search(tail) for pat in pats):
                    matched = item
                    break

    if matched is None:
        fam, vendor_name, disp = DD.model_family_info(tail or claimed_model)
        matched = {
            'id': 'generic-unknown',
            'displayName': disp or claimed_model or '通用 / 未建档模型',
            'family': fam if fam != 'other' else 'default',
            'vendorName': vendor_name,
            'patterns': [],
            'preferredProtocols': ['openai', 'responses', 'anthropic', 'gemini'],
            'capabilities': {
                'image': 'protocol_dependent',
                'audio': 'protocol_dependent',
                'video': 'protocol_dependent',
                'av_sync': 'protocol_dependent',
                'pdf': 'protocol_dependent',
            },
            'primitives': [],
            'recommendedProbes': ['image'],
            'negativeBoundaryProbes': [],
            'downgradeTargets': [],
            'distinguishesNote': '该型号未在内置特异画像库精确建档，将按通用能力与上下文纯净度执行观测。',
            'confidence': 'observed',
            'verifiedAt': reg.get('verifiedAt', ''),
            'matched': False,
        }
        out = matched
    else:
        out = _clone_json(matched)
        out['matched'] = True
        # Preserve vendor/family nuance for multi-vendor vision-video group
        if out.get('id') == 'vision-video-flagships' and tail:
            fam, vendor_name, _ = DD.model_family_info(tail)
            if fam != 'other':
                out['family'] = fam
                out['vendorName'] = vendor_name

    if isinstance(endpoint_metadata, dict) and endpoint_metadata:
        out['endpointMetadata'] = _clone_json(endpoint_metadata)
        if not out.get('matched'):
            in_mods = set(endpoint_metadata.get('inputModalities') or [])
            ep_caps = endpoint_metadata.get('capabilities') if isinstance(endpoint_metadata.get('capabilities'), dict) else {}
            caps = dict(out.get('capabilities') or {})
            rec_probes: list[str] = []
            for mod_key, probe_key in (('image', 'image'), ('audio', 'audio'), ('video', 'video_av_sync'), ('pdf', 'pdf')):
                if mod_key in in_mods or ep_caps.get(mod_key) is True:
                    caps[mod_key] = 'native'
                    if probe_key not in rec_probes:
                        rec_probes.append(probe_key)
                elif ep_caps.get(mod_key) is False:
                    caps[mod_key] = 'none'
            if in_mods or any(k in ep_caps for k in ('image', 'audio', 'video', 'pdf')):
                out['capabilities'] = caps
                # An explicit text-only declaration is not a request to test an image.
                out['recommendedProbes'] = rec_probes
                out['confidence'] = 'endpoint_metadata'
                out['distinguishesNote'] = '能力声明来自目标接口 /models 实时返回元数据（非静态画像猜测）。'

    # Apply local exceptions last. Disabling one probe must not discard
    # unrelated endpoint declarations and restore the generic image default.
    if ov_map.get(matched['id']):
        out = _apply_override(out, ov_map[matched['id']])

    # Check deprecated alias notice (e.g. gemini-4-argon -> gemini-4-carbon)
    dep_map = out.get('deprecatedAliases') or {}
    out['deprecatedRedirectTarget'] = dep_map.get(tail, '')
    out['specVersion'] = reg.get('specVersion', '')
    out['claimedNormalized'] = tail
    return out


def clean_overhead_range(
    family: str,
    protocol: str,
    *,
    registry: dict[str, Any] | None = None,
) -> tuple[int, int]:
    """Return expected clean (no-system, no-tools) empty-prompt token count range [low, high]."""
    reg = registry if registry is not None else _load_bundled(str(PROFILES_PATH.resolve()))
    table = reg.get('cleanOverheadBaselines') or {}
    fam = str(family or 'default').strip().lower()
    proto = str(protocol or 'openai').strip().lower()
    fam_tbl = table.get(fam) or {}
    default_tbl = table.get('default') or {}
    rng = fam_tbl.get(proto) or default_tbl.get(proto) or [5, 25]
    return int(rng[0]), int(rng[1])


_SERIES_META: dict[str, tuple[str, tuple[str, ...]]] = {
    'openai': ('OpenAI · GPT 系列', ('gpt', 'openai', 'chatgpt')),
    'google': ('Google · Gemini 系列', ('gemini', 'google')),
    'anthropic': ('Anthropic · Claude 系列', ('claude', 'anthropic')),
    'deepseek': ('DeepSeek 系列', ('deepseek', 'ds', '深度求索')),
    'qwen': ('Alibaba · Qwen 系列', ('qwen', 'alibaba', 'ali', '千问', '通义')),
    'zhipu': ('Zhipu · GLM 系列', ('glm', 'zhipu', 'z.ai', '智谱', '清言')),
    'moonshot': ('Moonshot · Kimi 系列', ('kimi', 'moonshot', '月之暗面')),
    'mistral': ('Mistral 系列', ('mistral',)),
    'xai': ('xAI · Grok 系列', ('grok', 'xai')),
    'tencent': ('Tencent · Hunyuan (Hy) 系列', ('hy', 'hunyuan', 'tencent', '混元', '腾讯')),
    'minimax': ('MiniMax 系列', ('minimax', 'abab')),
    'stepfun': ('StepFun · Step 系列', ('step', 'stepfun', '阶跃')),
    'bytedance': ('ByteDance · Seed 系列', ('seed', 'bytedance', 'doubao', '豆包', '字节')),
    'xiaomi': ('Xiaomi · MiMo 系列', ('mimo', 'xiaomi', '小米')),
    'meta': ('Meta · Muse 系列', ('muse', 'meta')),
    'cognition': ('Cognition · SWE 系列', ('swe', 'cognition')),
    'amazon': ('Amazon · Ergo 系列', ('ergo', 'amazon')),
}

_SERIES_ORDER: tuple[str, ...] = tuple(_SERIES_META.keys())

_FALLBACK_CATALOG_IDS: tuple[str, ...] = (
    'gpt-6.3-astra', 'gpt-6.2-astra', 'gpt-6.2-sol', 'gpt-6.1-terra', 'gpt-6-astra', 'gpt-6-sol', 'gpt-6-luna', 'gpt-5.6-sol', 'gpt-5.5', 'gpt-4o',
    'gemini-4-neon', 'gemini-4-hydrogen', 'gemini-4-carbon', 'gemini-4-argon', 'gemini-3.8-flash', 'gemini-2.5-pro',
    'claude-opus-5.5', 'claude-sonnet-5.5', 'claude-haiku-5.5', 'claude-opus-5', 'claude-sonnet-5', 'claude-opus-4.8',
    'deepseek-v4.1-flash-1214', 'deepseek-v4.1-flash-1017', 'deepseek-v4.1-flash', 'deepseek-v4-pro', 'deepseek-v3.2',
    'qwen4-max', 'qwen4-35b-a3b', 'qwen3.8-omni-flash', 'qwen3.8-max-0902', 'qwen3.8-flash',
    'glm-5.4', 'glm-5.3', 'glm-5.2', 'kimi-k3.1-pro', 'kimi-k3', 'grok-4.7', 'grok-4.6', 'hy4', 'hy4-flash',
    'minimax-m4', 'step-5', 'seed-2.1-turbo', 'mimo-v2.6-pro', 'muse-ember-1.1', 'swe-2.1', 'ergo-1.0',
)


def _catalog_sort_key(mid: str) -> tuple[int, int, int, int, int, str]:
    """Sort models within a series: newest major/minor version, newest date stamp, flagship tier first."""
    low = mid.lower()
    # Version tuple (matches gpt-6.3, qwen4, minimax-m4, hy4, kimi-k3.1, deepseek-v4.1; ignores 35b/27b & 4-digit dates)
    ver_m = re.search(r'(?:^|-|[a-z])(\d{1,2})(?:\.(\d{1,2}))?(?=$|-|o$)', low)
    major = int(ver_m.group(1)) if ver_m else (4 if low == 'gemini-helium' else 0)
    minor = int(ver_m.group(2)) if (ver_m and ver_m.group(2)) else 0
    date_m = re.search(r'-(\d{4})$', low)
    date_val = int(date_m.group(1)) if date_m else 0
    # Tier ranking for flagship-first ordering (bare flagship outranks flash/lite/preview variants)
    if any(t in low for t in ('astra', 'neon', 'opus', 'omni', '-max')):
        tier = 6
    elif any(t in low for t in ('hydrogen', 'helium', 'sonnet', '-sol', '-pro', 'wonder', 'ember')):
        tier = 5
    elif any(t in low for t in ('preview', 'lite', 'mini', 'nano', '27b', '35b')):
        tier = 1
    elif any(t in low for t in ('argon', 'fable', 'turbo', 'flashx')):
        tier = 2
    elif any(t in low for t in ('terra', 'carbon', 'luna', 'haiku', 'flash')):
        tier = 3
    else:
        tier = 4
    non_preview = 0 if ('preview' in low or 'lite' in low or 'mini' in low) else 1
    return (-major, -minor, -date_val, -tier, -non_preview, low)


def _capability_short_tag(prof: dict[str, Any]) -> tuple[str, str]:
    if not prof.get('matched'):
        return '', 'muted'
    caps = prof.get('capabilities') or {}
    if caps.get('av_sync') == 'native' and caps.get('audio') == 'native':
        return '全模态', 'ok'
    if caps.get('video') == 'native':
        return '视觉+视频', 'accent'
    if caps.get('image') == 'native' and caps.get('pdf') == 'native':
        return '图+PDF', 'accent'
    if caps.get('image') == 'native':
        return '原生视觉', 'accent'
    if caps.get('image') == 'none':
        return '纯文本', 'muted'
    return '', 'muted'


@lru_cache(maxsize=1)
def _build_model_catalog() -> tuple[dict[str, Any], ...]:
    try:
        model_ids = list(DD.DubiasDetector().model_ids)
    except Exception:
        model_ids = list(_FALLBACK_CATALOG_IDS)
    seen: set[str] = set()
    unique_ids: list[str] = []
    for mid in model_ids:
        k = str(mid or '').strip()
        if k and k.lower() not in seen:
            seen.add(k.lower())
            unique_ids.append(k)

    # Reverse alias map: canonical model_id -> shorthand aliases (e.g. ds1214)
    alias_map: dict[str, list[str]] = {}
    for alias, canon in DD.DUBIAS_MODEL_ALIASES.items():
        if alias != canon:
            alias_map.setdefault(canon, []).append(alias)

    # Group by family in preferred order
    grouped: dict[str, list[str]] = {}
    for mid in unique_ids:
        fam, _, _ = DD.model_family_info(mid)
        grouped.setdefault(fam, []).append(mid)

    ordered_fams = [f for f in _SERIES_ORDER if f in grouped] + [f for f in sorted(grouped) if f not in _SERIES_ORDER]
    out: list[dict[str, Any]] = []
    for fam in ordered_fams:
        series_label, keywords = _SERIES_META.get(fam, (f'{fam.upper()} 系列', (fam,)))
        for mid in sorted(grouped[fam], key=_catalog_sort_key):
            _, vendor_name, disp = DD.model_family_info(mid)
            prof = resolve_profile(mid, overrides={})
            cap_tag, cap_tone = _capability_short_tag(prof)
            out.append({
                'id': mid,
                'displayName': disp,
                'family': fam,
                'vendorName': vendor_name,
                'seriesLabel': series_label,
                'keywords': list(keywords),
                'aliases': sorted(alias_map.get(mid, [])),
                'profileId': prof.get('id') if prof.get('matched') else '',
                'capTag': cap_tag,
                'capTone': cap_tone,
            })
    return tuple(out)


def list_profiles(*, overrides_path: Path | None = None) -> dict[str, Any]:
    reg = _load_bundled(str(PROFILES_PATH.resolve()))
    ov_map = load_user_overrides(overrides_path)
    items = [_apply_override(p, ov_map.get(p['id'])) for p in (reg.get('profiles') or [])]
    return {
        'schema': reg.get('schema'),
        'specVersion': reg.get('specVersion'),
        'verifiedAt': reg.get('verifiedAt'),
        'cleanOverheadBaselines': _clone_json(reg.get('cleanOverheadBaselines') or {}),
        'modalityLabels': dict(MODALITY_LABELS),
        'profiles': items,
        'catalog': [dict(entry) for entry in _build_model_catalog()],
    }


def recommend_suite(
    claimed_model: str,
    *,
    protocol: str = 'openai',
    mode: str = 'http',
    include_negative: bool = False,
    include_pollution: bool = True,
    include_multimodal: bool = True,
    overrides_path: Path | None = None,
    endpoint_metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return recommended probes, estimated step count, and protocol hints for a claimed model."""
    prof = resolve_profile(
        claimed_model,
        overrides_path=overrides_path,
        endpoint_metadata=endpoint_metadata,
    )
    proto = str(protocol or 'openai').strip().lower()
    m = str(mode or 'http').strip().lower()

    disabled = set(prof.get('disabledProbes') or [])
    mm_probes: list[str] = []
    if include_multimodal:
        mm_probes = list(prof.get('recommendedProbes', ['image']))
        if include_negative:
            for neg in prof.get('negativeBoundaryProbes') or []:
                if neg not in mm_probes:
                    mm_probes.append(neg)
        if m == 'http' and proto == 'anthropic':
            disabled.update(('audio', 'video_av_sync'))
        if m != 'http':
            disabled.add('primitives')
        mm_probes = [x for x in mm_probes if x not in disabled]

    poll_probes: list[str] = []
    if include_pollution:
        if m == 'http':
            poll_probes = ['c1_overhead', 'c2_drift', 'c3_system', 'c4_ghost_tools', 'c5_canary', 'c6_retention']
        elif m in ('cli', 'desktop'):
            # The workbench only schedules the isolated canary on a host.
            poll_probes = ['c5_canary']
        if 'c1_overhead' in disabled:
            disabled.add('c2_drift')
        poll_probes = [x for x in poll_probes if x not in disabled]

    # Rough request count estimate
    mm_steps = len(mm_probes)
    poll_steps = 0
    if 'c1_overhead' in poll_probes:
        poll_steps += 1
    if 'c2_drift' in poll_probes:
        poll_steps += 1
    if 'c3_system' in poll_probes:
        poll_steps += 2
    if 'c4_ghost_tools' in poll_probes:
        poll_steps += 1
    if 'c5_canary' in poll_probes:
        poll_steps += 2
    if 'c6_retention' in poll_probes:
        poll_steps += 1

    suggest_files_api = (
        m == 'http'
        and prof.get('id') == 'gpt-6.3-astra'
        and proto == 'responses'
    )
    preferred = prof.get('preferredProtocols') or ['openai']
    protocol_hint = ''
    if m == 'http' and preferred and proto not in preferred:
        protocol_hint = f'该型号推荐优先使用 {preferred[0].upper()} 原生协议以验证专属原语。'

    return {
        'profile': prof,
        'multimodalProbes': mm_probes,
        'pollutionProbes': poll_probes,
        'estimatedRequests': mm_steps + poll_steps,
        'suggestFilesApi': suggest_files_api,
        'protocolHint': protocol_hint,
        'cleanOverheadRange': list(clean_overhead_range(prof.get('family', 'default'), proto)),
    }
