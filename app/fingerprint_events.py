"""Local short-lived, redacted monitor-to-fingerprint event references (B02).

Strictly outside SCORERS: never persisted to service-audit.sqlite3, never embedded
into sealed reports or exports, and never auto-binds HTTP providers.
"""
from __future__ import annotations

from collections import OrderedDict
from datetime import datetime, timedelta
import hmac
import re
import secrets
import time
from typing import Any

import desktop_probe as DP
import fingerprint_evidence as E
import fingerprint_history as H
import presentation as PR
import probe_runner as PB
import provider_presets

SCHEMA = 'bench-event-ref-1'
DEFAULT_TTL_SECONDS = 1800
MIN_TTL_SECONDS = 60
MAX_TTL_SECONDS = 3600
MAX_EVENTS = 64

AGENT_KEY_RE = re.compile(r'^[a-z0-9][a-z0-9._-]{0,63}$')
EVENT_ID_RE = re.compile(r'^evt-[a-f0-9]{24}$')
SESSION_REF_RE = re.compile(r'^sref-[a-f0-9]{24}$')

# Stricter than E.PRIVATE / E.PRIVATE_TEXT so short keys like "sk-test" or
# embedded paths/emails are always dropped to null before leaving the server.
EVENT_SECRET_RE = re.compile(
    r'(?i)(?:^|\W)(?:oc_)?sk[-_][a-z0-9._-]{2,}'
    r'|bearer\s'
    r'|[\w.+-]+@[\w.-]+\.[a-z]{2,}'
    r'|[a-z]:[\\/]'
    r'|/(?:home|users|mnt|var|tmp)/'
    r'|://'
    r'|(?:api[-_]?key|token|secret|password|authorization)\s*[:=]'
    r'|mcp__[\w-]+'
)

CHANNELS = ('desktop', 'cli', 'unknown')
SOURCE_TYPES = ('monitor_health', 'passive_matrix', 'session_drawer', 'legacy_call')
PROTOCOLS = ('openai', 'responses', 'anthropic', 'gemini')
RISK_LEVELS = ('normal', 'watch', 'degraded', 'insufficient')
ANOMALY_KINDS = (
    'identity_mismatch',
    'degraded_risk',
    'watch_risk',
    'drift_down',
    'cusum_up',
    'context_high',
    'tool_errors',
    'model_errors',
    'stalled',
    'loop_suspected',
)

_ANOMALY_LABELS = {
    'identity_mismatch': '声明与观察型号不一致',
    'degraded_risk': '行为退化风险偏高',
    'watch_risk': '行为存在波动需关注',
    'drift_down': '吞吐速度下降漂移',
    'cusum_up': '指标累积偏移异常',
    'context_high': '上下文占用偏高',
    'tool_errors': '工具调用出现失败',
    'model_errors': '模型接口返回错误',
    'stalled': '会话长时间无进展',
    'loop_suspected': '疑似重复循环调用',
}

_PLACEHOLDER_VALUES = frozenset({
    '—', '-', '未配置', '未获取', '未上报', '未指定', 'unknown', 'none', 'null',
})


def _ensure_store(state) -> tuple[bytes, OrderedDict]:
    with state._lock:
        nonce = getattr(state, '_event_boot_nonce', None)
        if not isinstance(nonce, (bytes, bytearray)) or len(nonce) < 16:
            nonce = secrets.token_bytes(32)
            state._event_boot_nonce = nonce
        refs = getattr(state, '_event_refs', None)
        if not isinstance(refs, OrderedDict):
            refs = OrderedDict(refs) if isinstance(refs, dict) else OrderedDict()
            state._event_refs = refs
        return bytes(nonce), refs


def _clean_str(value: Any, *, max_len: int = 160, reject_placeholders: bool = True) -> str | None:
    if not isinstance(value, str):
        return None
    s = value.strip()
    if not s or len(s) > max_len:
        return None
    if reject_placeholders and s.casefold() in _PLACEHOLDER_VALUES:
        return None
    if not E.public_name(s):
        return None
    if E.PRIVATE_TEXT.search(s) or EVENT_SECRET_RE.search(s):
        return None
    return s


def _clean_protocol(value: Any) -> str | None:
    s = _clean_str(value, max_len=32, reject_placeholders=True)
    if not s:
        return None
    low = s.lower()
    return low if low in PROTOCOLS else None


def _clean_risk_level(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    low = value.strip().lower()
    return low if low in RISK_LEVELS else None


def _clean_risk_score(value: Any) -> int | None:
    if type(value) is bool or not isinstance(value, (int, float)):
        return None
    iv = int(round(value))
    return max(0, min(100, iv))


def _canonical_session_key(agent_key: str, raw_key: Any) -> str:
    s = str(raw_key or '').strip()
    if not s:
        return ''
    prefix = f'{agent_key}:'
    if s.lower().startswith(prefix):
        s = s[len(prefix):].strip()
    return s


def _session_key_of(agent_key: str, sess: dict[str, Any]) -> str:
    sid = str(sess.get('session_id') or '').strip()
    if sid:
        return sid
    return _canonical_session_key(agent_key, sess.get('id'))


def _session_ref(boot_nonce: bytes, raw_key: str) -> str | None:
    if not raw_key:
        return None
    digest = hmac.digest(boot_nonce, raw_key.encode('utf-8'), 'sha256').hex()[:24]
    return f'sref-{digest}'


def _iso_from_epoch(ts: Any, fallback: datetime) -> str:
    try:
        val = float(ts)
        if val > 0:
            return datetime.fromtimestamp(val).astimezone().isoformat(timespec='seconds')
    except (TypeError, ValueError, OSError, OverflowError):
        pass
    return fallback.isoformat(timespec='seconds')


def _is_expired(event_ref: dict[str, Any], expires_mono: float) -> bool:
    if time.monotonic() > expires_mono:
        return True
    try:
        exp_dt = datetime.fromisoformat(str(event_ref.get('expiresAt') or ''))
        if datetime.now().astimezone() > exp_dt:
            return True
    except ValueError:
        return True
    return False


def _detect_anomalies(
    sess: dict[str, Any] | None,
    deg: dict[str, Any] | None,
    declared_raw: str,
    observed_raw: str,
    card: dict[str, Any] | None,
) -> list[str]:
    found: set[str] = set()
    deg = deg or {}

    if deg.get('identityMatched') is False:
        found.add('identity_mismatch')
    elif declared_raw and observed_raw and not E.same_model(declared_raw, observed_raw):
        found.add('identity_mismatch')

    risk_level = _clean_risk_level(deg.get('riskLevel'))
    if risk_level == 'degraded':
        found.add('degraded_risk')
    elif risk_level == 'watch':
        found.add('watch_risk')

    drift = deg.get('drift') if isinstance(deg.get('drift'), dict) else {}
    if drift.get('drifted') is True or drift.get('status') == 'drifted':
        found.add('drift_down')

    cusum = deg.get('cusum') if isinstance(deg.get('cusum'), dict) else {}
    if cusum.get('status') == 'drifted':
        found.add('cusum_up')

    ctx_ratio = None
    if isinstance(sess, dict):
        cr = sess.get('context_ratio')
        if isinstance(cr, (int, float)) and type(cr) is not bool:
            ctx_ratio = float(cr)
        elif sess.get('context_window') and sess.get('last_input_tokens'):
            try:
                ctx_ratio = float(sess['last_input_tokens']) / float(sess['context_window'])
            except (TypeError, ValueError, ZeroDivisionError):
                ctx_ratio = None
    if ctx_ratio is None and isinstance(card, dict):
        cr = card.get('contextRatio')
        if isinstance(cr, (int, float)) and type(cr) is not bool:
            ctx_ratio = float(cr)
    if ctx_ratio is not None and ctx_ratio >= 0.80:
        found.add('context_high')

    if isinstance(sess, dict):
        if int(sess.get('tool_errors') or 0) > 0 or int(sess.get('tool_failures') or 0) > 0:
            found.add('tool_errors')
        if int(sess.get('api_errors') or 0) > 0 or int(sess.get('model_errors') or 0) > 0:
            found.add('model_errors')
        if bool(sess.get('stalled')) or str(sess.get('status') or '').strip().lower() == 'stalled':
            found.add('stalled')
        if (str(sess.get('loop_state') or '').strip().lower() == 'suspected'
                or int(sess.get('repeat_calls') or 0) >= 4):
            found.add('loop_suspected')

    for sig in (deg.get('signals') or []):
        if isinstance(sig, dict):
            code = str(sig.get('key') or sig.get('id') or sig.get('kind') or '').lower()
            if 'loop' in code or 'repeat' in code:
                found.add('loop_suspected')

    return [k for k in ANOMALY_KINDS if k in found][:10]


def _agent_sessions(live: dict[str, Any], agent_key: str) -> list[dict[str, Any]]:
    rows = [
        s for s in (live.get('agents') or [])
        if isinstance(s, dict) and str(s.get('agent') or '').strip().lower() == agent_key
    ]
    rows.sort(key=lambda s: (bool(s.get('running')), float(s.get('last_event_at') or 0)), reverse=True)
    return rows


def _channel_of_session(sess: dict[str, Any], card: dict[str, Any] | None) -> str:
    raw_ch = str(sess.get('channel') or '').strip().lower()
    if raw_ch in ('desktop', 'cli'):
        return raw_ch
    if card:
        has_d = bool(card.get('hasDesktop'))
        has_c = bool(card.get('hasCli'))
        if has_d and not has_c:
            return 'desktop'
        if has_c and not has_d:
            return 'cli'
        rt_ch = str(card.get('runtimeChannel') or '').strip().lower()
        if rt_ch in ('desktop', 'cli'):
            return rt_ch
    return 'unknown'


def _saved_http_providers(state) -> list[dict[str, str]]:
    live = bool(state.use_live_host and not state.is_capture)
    try:
        listing = provider_presets.list_profiles(live=live)
    except Exception:
        listing = {'profiles': []}
    out: list[dict[str, str]] = []
    for item in (listing.get('profiles') or []):
        if not isinstance(item, dict):
            continue
        pid = _clean_str(item.get('id'), max_len=64, reject_placeholders=True)
        if not pid:
            continue
        name = _clean_str(item.get('name'), max_len=64, reject_placeholders=True) or pid
        rev = _clean_str(item.get('revision'), max_len=64, reject_placeholders=False) or ''
        out.append({'id': pid, 'name': name, 'revision': rev})
    return out


def _channel_candidates(
    state,
    agent_key: str,
    event_ref: dict[str, Any] | None,
    card: dict[str, Any] | None,
    status: str,
) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    live = bool(state.use_live_host and not state.is_capture)
    cli_allowed = set(PB.allowed_cli_agents() if live else PB.ALLOWED_CLI_AGENTS)
    desktop_known = {c['key'] for c in DP.desktop_clients() if c.get('key') and c['key'] != 'generic'}

    has_cli = bool(card and card.get('hasCli'))
    has_desktop = bool(card and card.get('hasDesktop'))
    ch_hint = (event_ref or {}).get('channelHint') or 'unknown'
    active_origin = status in ('active', 'ambiguous')

    if agent_key and (has_cli or agent_key in cli_allowed):
        supported_cli = bool(agent_key in cli_allowed and agent_key not in ('dsh', 'dsh-tui'))
        same_origin = bool(
            supported_cli
            and active_origin
            and (ch_hint == 'cli' or (ch_hint == 'unknown' and not has_desktop))
        )
        cli_label = (
            _clean_str((card or {}).get('cliName'), max_len=64, reject_placeholders=True)
            or _clean_str(PR.agent_channel_name(agent_key, 'cli'), max_len=64, reject_placeholders=True)
            or f'{agent_key} CLI'
        )
        reason = (
            '本机 CLI 宿主直接启动（内部请求数未知）'
            if supported_cli
            else '该 CLI 暂不支持锁定请求型号或未接入主动采样'
        )
        candidates.append({
            'mode': 'cli',
            'client': agent_key,
            'label': cli_label,
            'supported': supported_cli,
            'sameOriginProven': same_origin,
            'reason': reason,
        })

    if agent_key and (has_desktop or agent_key in desktop_known):
        desk_label = (
            _clean_str((card or {}).get('desktopName'), max_len=64, reject_placeholders=True)
            or _clean_str(PR.agent_channel_name(agent_key, 'desktop'), max_len=64, reject_placeholders=True)
            or f'{agent_key} 桌面端'
        )
        candidates.append({
            'mode': 'desktop',
            'client': agent_key,
            'label': desk_label,
            'supported': False,
            'sameOriginProven': False,
            'reason': '不支持自动采样，仅可桌面手动回采',
        })

    # HTTP candidate: NEVER auto-preselect a providerId; ALWAYS require explicit pick.
    candidates.append({
        'mode': 'http',
        'providerId': None,
        'label': '自定义 HTTP 服务商（需手动选择）',
        'supported': True,
        'sameOriginProven': False,
        'requiresExplicitPick': True,
        'savedProviders': _saved_http_providers(state),
        'reason': '无法证明与监控会话同一上游，需手动选择渠道（结果仅作独立对照）',
    })
    return candidates


def _build_summary(
    state,
    owner,
    event_ref: dict[str, Any] | None,
    status: str,
    card: dict[str, Any] | None,
) -> dict[str, Any]:
    if not event_ref:
        return {
            'observed': '原监控事件已过期或程序已重启，无法恢复当时上下文',
            'baselineOrigin': '未关联本机 L0 或主动评测基线',
            'missingEvidence': [
                '监控事件引用已超过 30 分钟有效期或程序已重启',
                '请手动选择复测对象或查阅历史记录',
            ],
        }

    obs_m = event_ref.get('observedModel')
    dec_m = event_ref.get('declaredModel')
    anomalies = list(event_ref.get('anomalyKinds') or [])
    if 'identity_mismatch' in anomalies and dec_m and obs_m:
        observed = f'观察到请求声明 {dec_m}，实际返回 {obs_m}'
    elif obs_m and anomalies:
        tags = '、'.join(_ANOMALY_LABELS[k] for k in anomalies[:3] if k in _ANOMALY_LABELS)
        observed = f'观察到模型 {obs_m} 出现异常线索：{tags}'
    elif obs_m:
        observed = f'观察到模型 {obs_m}（来源 {event_ref["agentKey"]}）'
    elif anomalies:
        tags = '、'.join(_ANOMALY_LABELS[k] for k in anomalies[:3] if k in _ANOMALY_LABELS)
        observed = f'观察到 {event_ref["agentKey"]} 出现异常线索：{tags}（型号未公开）'
    else:
        observed = f'观察到 {event_ref["agentKey"]} 监控会话（暂无可用型号摘要）'

    # L0 baseline sample count
    l0_samples = 0
    agent_key = event_ref['agentKey']
    prov_raw = str((card or {}).get('provider') or (event_ref.get('clues') or {}).get('providerHint') or 'local')
    model_key = obs_m or dec_m or 'unknown'
    try:
        for pk in (
            f'{agent_key}:{prov_raw}:{model_key}',
            f'{agent_key}:local:{model_key}',
        ):
            entry = state.fingerprint_engine._get_passive_baseline(pk)
            if entry and int(entry.get('samples') or 0) > l0_samples:
                l0_samples = int(entry.get('samples') or 0)
    except Exception:
        l0_samples = 0

    has_trusted = False
    target_model = obs_m or dec_m
    if target_model:
        try:
            hist = H.history(owner, {'model': target_model, 'tier': 'trusted', 'limit': 1})
            has_trusted = int(hist.get('total') or 0) > 0
        except Exception:
            has_trusted = False

    l0_part = f'基于本机 L0 历史基线（{l0_samples} 样本）' if l0_samples > 0 else '暂无本机 L0 历史基线'
    active_part = '已有同型号主动评测可信基线' if has_trusted else '无同渠道主动评测可信基线'
    baseline_origin = f'{l0_part} · {active_part}'

    missing = ['尚无同条件主动数值与能力证据']
    if event_ref.get('channelHint') != 'cli':
        missing.append('未确认与监控会话同一上游渠道')
    if status == 'ambiguous':
        missing.append('存在多个候选实例或双端渠道，需手动确认核查对象')
    elif status == 'target_missing':
        missing.append('原监控会话已结束或暂不可见，仅保留当时脱敏观察摘要')
    elif status == 'expired':
        missing.append('监控事件引用已超过 30 分钟有效期或程序已重启')

    return {
        'observed': observed,
        'baselineOrigin': baseline_origin,
        'missingEvidence': missing,
    }


def _sanitize_fallback_ref(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    if raw.get('schema') != SCHEMA:
        return None
    eid = raw.get('eventId')
    if not isinstance(eid, str) or not EVENT_ID_RE.fullmatch(eid):
        return None
    agent_key = str(raw.get('agentKey') or '').strip().lower()
    if not AGENT_KEY_RE.fullmatch(agent_key) or not _clean_str(agent_key, max_len=64, reject_placeholders=True):
        return None
    ch = raw.get('channelHint') if raw.get('channelHint') in CHANNELS else 'unknown'
    sref = raw.get('sessionRef')
    if sref is not None and (not isinstance(sref, str) or not SESSION_REF_RE.fullmatch(sref)):
        sref = None
    src_type = raw.get('sourceType') if raw.get('sourceType') in SOURCE_TYPES else 'legacy_call'
    now_dt = datetime.now().astimezone()
    def _clean_iso(v):
        if isinstance(v, str):
            try:
                return datetime.fromisoformat(v).isoformat(timespec='seconds')
            except ValueError:
                pass
        return now_dt.isoformat(timespec='seconds')
    ttl = raw.get('ttlSeconds')
    ttl = ttl if type(ttl) is int and MIN_TTL_SECONDS <= ttl <= MAX_TTL_SECONDS else DEFAULT_TTL_SECONDS
    raw_anoms = raw.get('anomalyKinds') if isinstance(raw.get('anomalyKinds'), list) else []
    anoms = [k for k in ANOMALY_KINDS if k in raw_anoms][:10]
    raw_clues = raw.get('clues') if isinstance(raw.get('clues'), dict) else {}
    cnt = raw_clues.get('activeInstanceCount')
    cnt = max(0, min(999, cnt)) if type(cnt) is int else 0
    return {
        'schema': SCHEMA,
        'eventId': eid,
        'agentKey': agent_key,
        'channelHint': ch,
        'sessionRef': sref,
        'observedAt': _clean_iso(raw.get('observedAt')),
        'issuedAt': _clean_iso(raw.get('issuedAt')),
        'expiresAt': _clean_iso(raw.get('expiresAt')),
        'ttlSeconds': ttl,
        'observedModel': _clean_str(raw.get('observedModel'), max_len=160, reject_placeholders=True),
        'declaredModel': _clean_str(raw.get('declaredModel'), max_len=160, reject_placeholders=True),
        'sourceType': src_type,
        'anomalyKinds': anoms,
        'clues': {
            'providerHint': _clean_str(raw_clues.get('providerHint'), max_len=64, reject_placeholders=True),
            'protocolHint': _clean_protocol(raw_clues.get('protocolHint')),
            'effortHint': _clean_str(raw_clues.get('effortHint'), max_len=32, reject_placeholders=True),
            'riskLevel': _clean_risk_level(raw_clues.get('riskLevel')),
            'riskScore': _clean_risk_score(raw_clues.get('riskScore')),
            'contextWindowSource': _clean_str(raw_clues.get('contextWindowSource'), max_len=32, reject_placeholders=False),
            'activeInstanceCount': cnt,
        },
    }


def _resolve_live(
    state,
    owner,
    boot_nonce: bytes,
    event_ref: dict[str, Any],
    *,
    live: dict[str, Any] | None = None,
    models_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    live = live if isinstance(live, dict) else state._live_snapshot()
    models_payload = models_payload if isinstance(models_payload, dict) else state.build_models_payload()
    cards = [c for c in (models_payload.get('cards') or []) if isinstance(c, dict)]
    agent_key = event_ref['agentKey']
    card = next((c for c in cards if str(c.get('agent') or '').strip().lower() == agent_key), None)
    has_desktop = bool(card and card.get('hasDesktop'))
    has_cli = bool(card and card.get('hasCli'))
    ch_hint = event_ref['channelHint']
    target_sref = event_ref['sessionRef']
    sessions = _agent_sessions(live, agent_key)

    def _inst_from_session(s: dict[str, Any], ch: str) -> dict[str, Any]:
        deg = state.fingerprint_engine.evaluate_session(s, models_cards=cards)
        return {
            'rowKey': f'{agent_key}:{ch}',
            'agent': agent_key,
            'channel': ch,
            'sessionRef': _session_ref(boot_nonce, _session_key_of(agent_key, s)),
            'observedModel': _clean_str(s.get('model'), max_len=160, reject_placeholders=True),
            'riskLevel': _clean_risk_level(deg.get('riskLevel')),
            'runtimeActive': bool(s.get('running', True)),
        }

    def _inst_from_channel(ch: str, *, active: bool) -> dict[str, Any]:
        obs = _clean_str((card or {}).get('observedModel') or (card or {}).get('activeModel'), max_len=160, reject_placeholders=True)
        return {
            'rowKey': f'{agent_key}:{ch}',
            'agent': agent_key,
            'channel': ch,
            'sessionRef': None,
            'observedModel': obs,
            'riskLevel': None,
            'runtimeActive': active,
        }

    instances: list[dict[str, Any]] = []
    status = 'target_missing'

    if target_sref is not None:
        matched = [
            s for s in sessions
            if _session_ref(boot_nonce, _session_key_of(agent_key, s)) == target_sref
        ]
        if not matched:
            status = 'target_missing'
            instances = []
        else:
            sess = matched[0]
            sess_ch = _channel_of_session(sess, card)
            if ch_hint in ('desktop', 'cli'):
                instances = [_inst_from_session(sess, ch_hint)]
                status = 'active'
            elif sess_ch in ('desktop', 'cli'):
                instances = [_inst_from_session(sess, sess_ch)]
                status = 'active'
            elif has_desktop and has_cli:
                instances = [_inst_from_session(sess, 'desktop'), _inst_from_session(sess, 'cli')]
                status = 'ambiguous'
            else:
                instances = [_inst_from_session(sess, 'unknown')]
                status = 'active'
    else:
        if len(sessions) >= 2:
            for s in sessions:
                ch = ch_hint if ch_hint in ('desktop', 'cli') else _channel_of_session(s, card)
                if ch == 'unknown' and has_desktop and has_cli:
                    ch = 'cli' if (card and card.get('cliRuntimeActive') and not card.get('desktopRuntimeActive')) else 'unknown'
                instances.append(_inst_from_session(s, ch))
            status = 'ambiguous'
        elif len(sessions) == 1:
            sess = sessions[0]
            sess_ch = _channel_of_session(sess, card)
            if ch_hint in ('desktop', 'cli'):
                instances = [_inst_from_session(sess, ch_hint)]
                status = 'active'
            elif sess_ch in ('desktop', 'cli'):
                instances = [_inst_from_session(sess, sess_ch)]
                status = 'active'
            elif has_desktop and has_cli:
                instances = [_inst_from_session(sess, 'desktop'), _inst_from_session(sess, 'cli')]
                status = 'ambiguous'
            else:
                instances = [_inst_from_session(sess, 'unknown')]
                status = 'active'
        elif card and card.get('installed'):
            channels = [c for c, ok in (('desktop', has_desktop), ('cli', has_cli)) if ok]
            if ch_hint in channels:
                act = bool(card.get('desktopRuntimeActive') if ch_hint == 'desktop' else card.get('cliRuntimeActive'))
                instances = [_inst_from_channel(ch_hint, active=act)]
                status = 'active'
            elif len(channels) >= 2:
                instances = [
                    _inst_from_channel('desktop', active=bool(card.get('desktopRuntimeActive'))),
                    _inst_from_channel('cli', active=bool(card.get('cliRuntimeActive'))),
                ]
                status = 'ambiguous'
            elif len(channels) == 1:
                ch = channels[0]
                act = bool(card.get('desktopRuntimeActive') if ch == 'desktop' else card.get('cliRuntimeActive'))
                instances = [_inst_from_channel(ch, active=act)]
                status = 'active'
            else:
                status = 'target_missing'
                instances = []
        else:
            status = 'target_missing'
            instances = []

    return {
        'status': status,
        'eventRef': dict(event_ref, clues=dict(event_ref['clues']), anomalyKinds=list(event_ref['anomalyKinds'])),
        'summary': _build_summary(state, owner, event_ref, status, card),
        'instances': instances,
        'channelCandidates': _channel_candidates(state, agent_key, event_ref, card, status),
    }


def issue(state, owner, payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError('事件参数格式无效')

    source_type = payload.get('sourceType', 'monitor_health')
    if source_type not in SOURCE_TYPES:
        raise ValueError('不支持的事件来源类型')

    raw_agent = str(payload.get('agentKey') or '').strip().lower()
    if not AGENT_KEY_RE.fullmatch(raw_agent) or not _clean_str(raw_agent, max_len=64, reject_placeholders=True):
        raise ValueError('无效的监控对象标识')

    raw_ch = payload.get('channelHint', 'unknown')
    if raw_ch is None or raw_ch == '':
        raw_ch = 'unknown'
    if raw_ch not in CHANNELS:
        raise ValueError('无效的来源端提示')

    ttl = payload.get('ttlSeconds', DEFAULT_TTL_SECONDS)
    if type(ttl) is not int or not (MIN_TTL_SECONDS <= ttl <= MAX_TTL_SECONDS):
        raise ValueError('事件有效期需为 60 至 3600 秒')

    raw_session_key = _canonical_session_key(raw_agent, payload.get('rawSessionKey'))

    boot_nonce, refs = _ensure_store(state)
    live = state._live_snapshot()
    models_payload = state.build_models_payload()
    cards = [c for c in (models_payload.get('cards') or []) if isinstance(c, dict)]
    card = next((c for c in cards if str(c.get('agent') or '').strip().lower() == raw_agent), None)
    sessions = _agent_sessions(live, raw_agent)

    matched_sess = None
    if raw_session_key:
        for s in sessions:
            if _session_key_of(raw_agent, s) == raw_session_key:
                matched_sess = s
                break
        session_ref = _session_ref(boot_nonce, _session_key_of(raw_agent, matched_sess) if matched_sess else raw_session_key)
    elif len(sessions) == 1:
        matched_sess = sessions[0]
        session_ref = _session_ref(boot_nonce, _session_key_of(raw_agent, matched_sess))
    else:
        matched_sess = sessions[0] if sessions else None
        session_ref = None

    channel_hint = raw_ch
    if channel_hint == 'unknown' and matched_sess is not None:
        explicit_sess_ch = str(matched_sess.get('channel') or '').strip().lower()
        if explicit_sess_ch in ('desktop', 'cli'):
            channel_hint = explicit_sess_ch
        else:
            inferred = _channel_of_session(matched_sess, card)
            if inferred in ('desktop', 'cli') and not (card and card.get('hasDesktop') and card.get('hasCli')):
                channel_hint = inferred
    elif channel_hint == 'unknown' and card:
        if card.get('hasDesktop') and not card.get('hasCli'):
            channel_hint = 'desktop'
        elif card.get('hasCli') and not card.get('hasDesktop'):
            channel_hint = 'cli'

    deg = state.fingerprint_engine.evaluate_session(matched_sess, models_cards=cards) if matched_sess else {}

    raw_obs_model = str((matched_sess or {}).get('model') or (card or {}).get('observedModel') or '')
    raw_dec_model = str(
        (matched_sess or {}).get('declared_model')
        or (matched_sess or {}).get('request_model')
        or (card or {}).get('defaultModel')
        or ''
    )
    observed_model = _clean_str(raw_obs_model, max_len=160, reject_placeholders=True)
    declared_model = _clean_str(raw_dec_model, max_len=160, reject_placeholders=True)

    anomalies = _detect_anomalies(matched_sess, deg, raw_dec_model, raw_obs_model, card)

    live_params = (matched_sess or {}).get('live_params') if isinstance((matched_sess or {}).get('live_params'), dict) else {}
    raw_provider = live_params.get('provider') or (card or {}).get('provider')
    raw_protocol = live_params.get('protocol') or (card or {}).get('protocol')
    raw_effort = (matched_sess or {}).get('effort') or (card or {}).get('reasoningEffort')
    raw_ctx_src = (matched_sess or {}).get('context_window_source') or (card or {}).get('contextWindowSource')

    active_count = len([s for s in sessions if s.get('running', True)])
    if active_count == 0 and card and card.get('installed'):
        active_count = int(bool(card.get('desktopRuntimeActive'))) + int(bool(card.get('cliRuntimeActive')))
    active_count = max(0, min(999, active_count))

    now_dt = datetime.now().astimezone()
    observed_at = _iso_from_epoch((matched_sess or {}).get('last_event_at'), now_dt)
    issued_at = now_dt.isoformat(timespec='seconds')
    expires_at = (now_dt + timedelta(seconds=ttl)).isoformat(timespec='seconds')
    event_id = 'evt-' + secrets.token_hex(12)

    event_ref = {
        'schema': SCHEMA,
        'eventId': event_id,
        'agentKey': raw_agent,
        'channelHint': channel_hint,
        'sessionRef': session_ref,
        'observedAt': observed_at,
        'issuedAt': issued_at,
        'expiresAt': expires_at,
        'ttlSeconds': ttl,
        'observedModel': observed_model,
        'declaredModel': declared_model,
        'sourceType': source_type,
        'anomalyKinds': anomalies,
        'clues': {
            'providerHint': _clean_str(raw_provider, max_len=64, reject_placeholders=True),
            'protocolHint': _clean_protocol(raw_protocol),
            'effortHint': _clean_str(raw_effort, max_len=32, reject_placeholders=True),
            'riskLevel': _clean_risk_level(deg.get('riskLevel')),
            'riskScore': _clean_risk_score(deg.get('riskScore')),
            'contextWindowSource': _clean_str(raw_ctx_src, max_len=32, reject_placeholders=False),
            'activeInstanceCount': active_count,
        },
    }

    expires_mono = time.monotonic() + ttl
    with state._lock:
        for k in list(refs.keys()):
            ev, exp_m = refs[k]
            if _is_expired(ev, exp_m):
                refs.pop(k, None)
        while len(refs) >= MAX_EVENTS:
            refs.popitem(last=False)
        refs[event_id] = (event_ref, expires_mono)

    resolution = _resolve_live(state, owner, boot_nonce, event_ref, live=live, models_payload=models_payload)
    return {
        'eventRef': dict(event_ref, clues=dict(event_ref['clues']), anomalyKinds=list(event_ref['anomalyKinds'])),
        'resolution': resolution,
    }


def resolve(state, owner, payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError('事件参数格式无效')
    event_id = str(payload.get('eventId') or '').strip()
    if not EVENT_ID_RE.fullmatch(event_id):
        raise ValueError('无效的事件编号')

    boot_nonce, refs = _ensure_store(state)
    entry = None
    expired_ref = None
    with state._lock:
        entry = refs.get(event_id)
        if entry is not None:
            ev, exp_m = entry
            if _is_expired(ev, exp_m):
                refs.pop(event_id, None)
                expired_ref = ev
                entry = None
            else:
                refs.move_to_end(event_id)

    if entry is None:
        ref_out = expired_ref if expired_ref is not None else _sanitize_fallback_ref(payload.get('fallbackEventRef'))
        agent_key = ref_out['agentKey'] if ref_out else ''
        models_payload = state.build_models_payload() if agent_key else {'cards': []}
        cards = [c for c in (models_payload.get('cards') or []) if isinstance(c, dict)]
        card = next((c for c in cards if str(c.get('agent') or '').strip().lower() == agent_key), None) if agent_key else None
        return {
            'status': 'expired',
            'eventRef': dict(ref_out, clues=dict(ref_out['clues']), anomalyKinds=list(ref_out['anomalyKinds'])) if ref_out else None,
            'summary': _build_summary(state, owner, ref_out, 'expired', card),
            'instances': [],
            'channelCandidates': _channel_candidates(state, agent_key, ref_out, card, 'expired'),
        }

    event_ref, _ = entry
    return _resolve_live(state, owner, boot_nonce, event_ref)


def handle(state, owner, payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError('事件请求格式无效')
    action = str(payload.get('action') or '').strip().lower()
    if action == 'issue':
        return issue(state, owner, payload)
    if action == 'resolve':
        return resolve(state, owner, payload)
    raise ValueError('不支持的事件操作')
