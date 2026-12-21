"""L0 passive degradation & statistical drift detector for AgentBench.

Pure Python standard library, zero network calls, zero external dependencies.
Combines deterministic coding-agent behavioral metrics (tool self-correction,
loop repetition, reasoning depth, cache/context health, token efficiency) with
Page-Hinkley and CUSUM sequential change-point detection plus explicit
confounder guards to prevent false "nerfed" alarms.
"""
from __future__ import annotations

from collections import Counter
import math
import re
import statistics
from typing import Any

SCHEMA_ERROR_RE = re.compile(
    r'json|schema|parse|malformed|invalid[\s_-]?arg|unexpected[\s_-]?token|'
    r'syntax[\s_-]?error|patch[\s_-]?failed|apply_patch|tool[\s_-]?arg|'
    r'format[\s_-]?error|参数错误|解析失败|格式错误',
    re.I,
)

HIGH_EFFORT_VALUES = frozenset({'high', 'xhigh', 'max', 'very_high', 'deep', 'extended'})


def _num(value: Any) -> float | None:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(v) or math.isinf(v):
        return None
    return v


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2.0


def _std(values: list[float], mean: float) -> float:
    if len(values) < 2:
        return 0.0
    var = sum((x - mean) ** 2 for x in values) / (len(values) - 1)
    return math.sqrt(max(0.0, var))


class PageHinkleyDetector:
    """Sequential Page-Hinkley change-point detector.

    Detects abrupt or gradual mean shifts in a metric stream (such as TPS
    drop, score decline, or error-rate spike) while tolerating single-sample
    jitter via ``delta`` and ``min_samples``.
    """

    def __init__(
        self,
        *,
        delta: float = 0.05,
        threshold: float = 0.45,
        min_samples: int = 6,
        direction: str = 'down',
    ):
        self.delta = float(delta)
        self.threshold = float(threshold)
        self.min_samples = max(3, int(min_samples))
        self.direction = 'up' if direction == 'up' else 'down'

    def evaluate(self, series: list[float], *, reference_mean: float | None = None) -> dict[str, Any]:
        clean = [float(x) for x in series if _num(x) is not None]
        n = len(clean)
        if n < self.min_samples:
            return {
                'method': 'Page-Hinkley',
                'status': 'insufficient',
                'drifted': False,
                'direction': self.direction,
                'stat': 0.0,
                'threshold': self.threshold,
                'samples': n,
                'minSamples': self.min_samples,
                'changeIndex': None,
            }

        # Normalize against reference mean so thresholds stay scale-free.
        # When an explicit reference_mean is supplied, compare against that fixed
        # baseline mean so a session that starts already slow is still detected;
        # otherwise use online running_mean to detect in-stream change points.
        explicit_ref = reference_mean is not None and abs(reference_mean) > 1e-9
        ref = float(reference_mean) if explicit_ref else None
        if ref is None:
            head = clean[: max(3, n // 3)]
            ref = sum(head) / len(head)
        scale = max(abs(ref), 1.0)
        norm = [x / scale for x in clean]
        ref_norm = ref / scale

        running_mean = norm[0]
        cum_sum = 0.0
        min_cum = 0.0
        max_ph = 0.0
        change_idx: int | None = None

        for idx, val in enumerate(norm):
            running_mean = running_mean + (val - running_mean) / (idx + 1)
            mu = ref_norm if explicit_ref else running_mean
            diff = (val - mu - self.delta) if self.direction == 'up' else (mu - val - self.delta)
            cum_sum += diff
            if cum_sum < min_cum:
                min_cum = cum_sum
            ph = cum_sum - min_cum
            if ph > max_ph:
                max_ph = ph
            if idx + 1 >= self.min_samples and ph > self.threshold and change_idx is None:
                change_idx = idx

        drifted = change_idx is not None
        return {
            'method': 'Page-Hinkley',
            'status': 'drifted' if drifted else 'stable',
            'drifted': drifted,
            'direction': self.direction,
            'stat': round(max_ph, 4),
            'threshold': self.threshold,
            'samples': n,
            'minSamples': self.min_samples,
            'changeIndex': change_idx,
        }


class CusumDetector:
    """Two-sided standardized CUSUM detector against a reference mean & sigma."""

    def __init__(self, *, slack: float = 0.5, threshold: float = 3.5, min_samples: int = 5):
        self.slack = float(slack)
        self.threshold = float(threshold)
        self.min_samples = max(3, int(min_samples))

    def evaluate(
        self,
        series: list[float],
        *,
        baseline_mean: float | None = None,
        baseline_std: float | None = None,
    ) -> dict[str, Any]:
        clean = [float(x) for x in series if _num(x) is not None]
        n = len(clean)
        if n < self.min_samples:
            return {
                'method': 'CUSUM',
                'status': 'insufficient',
                'direction': 'none',
                'pos': 0.0,
                'neg': 0.0,
                'threshold': self.threshold,
                'samples': n,
            }

        head = clean[: max(3, n // 2)]
        mu = baseline_mean if baseline_mean is not None else (sum(head) / len(head))
        sigma = baseline_std if (baseline_std is not None and baseline_std > 1e-6) else _std(head, mu)
        if sigma < 1e-6:
            sigma = max(abs(mu) * 0.12, 1.0)

        s_pos = 0.0
        s_neg = 0.0
        max_pos = 0.0
        max_neg = 0.0
        for val in clean:
            z = (val - mu) / sigma
            s_pos = max(0.0, s_pos + z - self.slack)
            s_neg = max(0.0, s_neg - z - self.slack)
            max_pos = max(max_pos, s_pos)
            max_neg = max(max_neg, s_neg)

        direction = 'none'
        status = 'stable'
        if max_neg > self.threshold and max_neg >= max_pos:
            direction = 'down'
            status = 'drifted'
        elif max_pos > self.threshold:
            direction = 'up'
            status = 'drifted'

        return {
            'method': 'CUSUM',
            'status': status,
            'direction': direction,
            'pos': round(max_pos, 3),
            'neg': round(max_neg, 3),
            'threshold': self.threshold,
            'samples': n,
        }


def _extract_speed_values(session: dict[str, Any]) -> list[float]:
    series = session.get('speed_series') or []
    out: list[float] = []
    for row in series:
        if isinstance(row, (list, tuple)) and len(row) == 2:
            val = _num(row[1])
            if val is not None and val > 0:
                out.append(val)
        else:
            val = _num(row)
            if val is not None and val > 0:
                out.append(val)
    return out


def _tool_correction_stats(session: dict[str, Any]) -> dict[str, Any]:
    """Compute tool error-to-correction ratio & schema error signals."""
    events = session.get('events') or []
    recent_tools = session.get('recent_tools') or []

    tool_outcomes: list[tuple[str, str]] = []
    schema_errors = 0
    for ev in events:
        if not isinstance(ev, dict):
            continue
        kind = str(ev.get('kind') or '')
        text = str(ev.get('text') or ev.get('detail') or '')
        if kind == 'tool_end':
            tool_outcomes.append((str(ev.get('tool') or ''), str(ev.get('status') or '')))
            if ev.get('status') == 'error' and SCHEMA_ERROR_RE.search(text):
                schema_errors += 1
        elif kind == 'error' and SCHEMA_ERROR_RE.search(text):
            schema_errors += 1

    if not tool_outcomes and recent_tools:
        # live_agents.py produces recent_tools in chronological (oldest-first) order.
        # Only reverse if explicit start timestamps show newest-first ordering.
        ordered_tools = [item for item in recent_tools if isinstance(item, dict)]
        starts = [_num(item.get('start')) for item in ordered_tools]
        valid_starts = [s for s in starts if s is not None]
        if len(valid_starts) >= 2 and valid_starts[0] > valid_starts[-1]:
            ordered_tools = list(reversed(ordered_tools))
        for item in ordered_tools:
            st = str(item.get('status') or '')
            if st in ('success', 'error'):
                tool_outcomes.append((str(item.get('name') or ''), st))
                err_txt = str(item.get('error') or '')
                if st == 'error' and err_txt and SCHEMA_ERROR_RE.search(err_txt):
                    schema_errors += 1

    last_err = str(session.get('last_error') or '')
    if last_err and SCHEMA_ERROR_RE.search(last_err) and schema_errors == 0:
        schema_errors = 1

    error_episodes = 0
    recovered_episodes = 0
    consecutive_errors = 0
    max_consecutive_errors = 0
    in_error = False
    for _, st in tool_outcomes:
        if st == 'error':
            consecutive_errors += 1
            max_consecutive_errors = max(max_consecutive_errors, consecutive_errors)
            if not in_error:
                error_episodes += 1
                in_error = True
        elif st == 'success':
            if in_error:
                recovered_episodes += 1
                in_error = False
            consecutive_errors = 0

    recovery_rate = (recovered_episodes / error_episodes) if error_episodes > 0 else None
    return {
        'errorEpisodes': error_episodes,
        'recoveredEpisodes': recovered_episodes,
        'recoveryRate': round(recovery_rate, 3) if recovery_rate is not None else None,
        'maxConsecutiveErrors': max_consecutive_errors,
        'schemaErrors': schema_errors,
        'observedOutcomes': len(tool_outcomes),
    }


def _reasoning_stats(session: dict[str, Any]) -> dict[str, Any]:
    events = session.get('events') or []
    turns = int(session.get('turns') or 0)
    effort = str(session.get('effort') or '').strip().lower()
    reasoning_events = [
        ev for ev in events
        if isinstance(ev, dict) and str(ev.get('kind') or '') == 'reasoning'
    ]
    chars = [len(str(ev.get('text') or '').strip()) for ev in reasoning_events]
    avg_chars = (sum(chars) / len(chars)) if chars else None
    density = (len(reasoning_events) / max(1, turns)) if (events and turns > 0) else None
    high_effort = effort in HIGH_EFFORT_VALUES
    return {
        'effort': effort or '',
        'highEffort': high_effort,
        'eventCount': len(reasoning_events),
        'hasEventStream': bool(events),
        'avgChars': round(avg_chars, 1) if avg_chars is not None else None,
        'density': round(density, 3) if density is not None else None,
    }


def evaluate_session_degradation(
    session: dict[str, Any] | None,
    *,
    baseline: dict[str, Any] | None = None,
    declared_model: str | None = None,
    config_default_model: str | None = None,
    is_demo: bool = False,
) -> dict[str, Any]:
    """Evaluate L0 passive degradation & drift signals for one live session.

    Returns an explainable payload suitable for both Page 1 (会话健康) and
    Page 6 (模型指纹). Never claims degradation without sufficient evidence.
    """
    if not isinstance(session, dict):
        return {
            'riskLevel': 'insufficient',
            'riskScore': 0,
            'label': '暂无会话',
            'summary': '当前没有可供分析的活跃会话',
            'signals': [],
            'evidence': [],
            'confounders': [],
            'drift': {'method': 'Page-Hinkley', 'status': 'insufficient', 'samples': 0},
            'cusum': {'method': 'CUSUM', 'status': 'insufficient', 'samples': 0},
            'metrics': {},
        }

    turns = int(session.get('turns') or 0)
    tool_calls = int(session.get('tool_calls') or 0)
    tool_failures = int(session.get('tool_failures') or 0)
    tool_successes = int(session.get('tool_successes') or 0)
    api_errors = int(session.get('api_errors') or 0)
    repeat_calls = int(session.get('repeat_calls') or 0)
    input_tokens = int(session.get('input_tokens') or 0)
    output_tokens = int(session.get('output_tokens') or 0)
    cached_tokens = int(session.get('cached_tokens') or 0)
    ctx_ratio = _num(session.get('context_ratio'))
    tps = _num(session.get('model_last_tps')) or _num(session.get('model_tps')) or _num(session.get('output_tps'))
    pending = session.get('pending') or []
    observed_model = str(session.get('model') or '').strip()
    # True route mismatch compares the session's own requested model (or explicit declared_model)
    # against the observed response model; differing from global config default_model is a normal override.
    req_model = str(session.get('declared_model') or session.get('request_model') or declared_model or '').strip()
    cfg_default = str(config_default_model or '').strip()

    finished_tools = tool_successes + tool_failures
    fail_rate = (tool_failures / finished_tools) if finished_tools > 0 else 0.0
    repeat_rate = (repeat_calls / tool_calls) if tool_calls > 0 else 0.0
    avg_cache_rate = _num(session.get('avg_cache_rate'))
    if avg_cache_rate is None and input_tokens > 0 and session.get('cached_tokens') is not None and 0 <= cached_tokens <= input_tokens:
        avg_cache_rate = min(1.0, max(0.0, cached_tokens / input_tokens))
    last_cache_rate = _num(session.get('last_cache_rate'))
    if last_cache_rate is None:
        lc = _num(session.get('last_cached_tokens'))
        li = _num(session.get('last_cache_input_tokens'))
        if lc is not None and li is not None and li > 0 and 0 <= lc <= li:
            last_cache_rate = min(1.0, max(0.0, lc / li))
    cache_rate = last_cache_rate if last_cache_rate is not None else avg_cache_rate
    out_per_turn = (output_tokens / turns) if turns > 0 else None

    tool_corr = _tool_correction_stats(session)
    reasoning = _reasoning_stats(session)
    speed_vals = _extract_speed_values(session)

    base_tps = _num((baseline or {}).get('tpsMedian'))
    base_tps_std = _num((baseline or {}).get('tpsStd'))
    base_cache = _num((baseline or {}).get('cacheHitRate'))
    base_out = _num((baseline or {}).get('outputPerTurn'))

    ph_delta = 0.10 if (base_tps is not None and base_tps > 0) else 0.06
    ph = PageHinkleyDetector(delta=ph_delta, threshold=0.45, min_samples=6, direction='down').evaluate(
        speed_vals, reference_mean=base_tps,
    )
    cusum = CusumDetector(slack=0.5, threshold=3.5, min_samples=5).evaluate(
        speed_vals, baseline_mean=base_tps, baseline_std=base_tps_std,
    )

    confounders: list[str] = []
    if is_demo:
        confounders.append('当前为离线演示夹具（模拟基线，未联网）')
    if ctx_ratio is not None and ctx_ratio >= 0.80:
        confounders.append(f'上下文占用已达 {ctx_ratio * 100:.1f}%，长上下文容易引发自然减速或注意力下降')
    if turns < 3 and tool_calls < 4:
        confounders.append('当前会话样本轮次偏少（<3 轮），仅展示已记录事件')
    if pending:
        confounders.append(f'存在 {len(pending)} 个运行中工具，暂排除瞬时等待影响')

    signals: list[dict[str, Any]] = []
    evidence: list[str] = []
    score = 0.0

    # 1. Model Identity / Silent Route Drift (passive)
    identity_mismatch = (
        bool(req_model) and bool(observed_model)
        and observed_model != '—'
        and req_model.lower().split('/')[-1].split(':')[-1] != observed_model.lower().split('/')[-1].split(':')[-1]
    )
    session_override = (
        not identity_mismatch
        and bool(cfg_default) and bool(observed_model)
        and observed_model != '—'
        and cfg_default.lower() != observed_model.lower()
        and cfg_default.lower() not in observed_model.lower()
        and observed_model.lower() not in cfg_default.lower()
    )
    if identity_mismatch:
        signals.append({
            'key': 'identity',
            'label': '请求/实测模型一致性',
            'value': f'{observed_model} ≠ {req_model}',
            'status': 'alert',
            'detail': f'会话请求 {req_model}，实测响应 {observed_model}（需核对模型别名或路由）',
        })
        evidence.append(f'模型标识不同：请求 {req_model}，实测为 {observed_model}')
    elif session_override:
        signals.append({
            'key': 'identity',
            'label': '请求/实测模型一致性',
            'value': f'{observed_model}（会话指定）',
            'status': 'ok',
            'detail': f'当前会话指定使用 {observed_model}，非静默换模',
        })
    else:
        signals.append({
            'key': 'identity',
            'label': '请求/实测模型一致性',
            'value': observed_model if observed_model and observed_model != '—' else '未上报',
            'status': 'ok' if (observed_model and observed_model != '—') else 'muted',
            'detail': '会话实测模型与声明一致' if req_model and observed_model and observed_model != '—' else '缺少可比请求或响应标识',
        })

    # 2. Tool Loop & Self-Correction Drift
    if tool_calls >= 6 and (repeat_calls >= 5 or repeat_rate >= 0.22):
        pts = 28.0 if repeat_calls >= 6 else 18.0
        score += pts
        signals.append({
            'key': 'tool_loop',
            'label': '工具循环 / 自纠',
            'value': f'重复 {repeat_calls} 次 · 失败 {fail_rate * 100:.1f}%',
            'status': 'alert',
            'detail': f'高频重复工具调用（占比 {repeat_rate * 100:.1f}%），疑似进入无进展循环',
        })
        evidence.append(f'工具循环异常：共 {tool_calls} 次调用中重复 {repeat_calls} 次')
    elif finished_tools >= 4 and (fail_rate >= 0.25 or tool_corr['maxConsecutiveErrors'] >= 3 or tool_corr['schemaErrors'] >= 2):
        score += 20.0
        signals.append({
            'key': 'tool_loop',
            'label': '工具循环 / 自纠',
            'value': f'失败 {fail_rate * 100:.1f}% · 连错 {tool_corr["maxConsecutiveErrors"]}',
            'status': 'warn',
            'detail': f'工具错误率偏高或出现连续失败/格式异常（Schema 错误 {tool_corr["schemaErrors"]} 次）',
        })
        evidence.append(f'工具执行漂移：失败率 {fail_rate * 100:.1f}%，最大连错 {tool_corr["maxConsecutiveErrors"]} 次')
    else:
        rec_txt = (
            f'自纠 {int(tool_corr["recoveryRate"] * 100)}%'
            if tool_corr['recoveryRate'] is not None else f'成功率 {(1.0 - fail_rate) * 100:.1f}%'
        )
        signals.append({
            'key': 'tool_loop',
            'label': '工具循环 / 自纠',
            'value': rec_txt if finished_tools > 0 else '无工具调用',
            'status': 'ok' if finished_tools > 0 else 'muted',
            'detail': '工具调用及出错后恢复处于正常区间',
        })

    # Visibility depends on the client, not just on inference effort.
    signals.append(dict(key='reasoning', label='思考事件可见性',
                        value=f"{reasoning['eventCount']} 次" if reasoning['hasEventStream'] else '未采集',
                        status='muted', detail='仅记录日志可见事件，不据此判断推理预算。'))

    # 4. Cache Hit & Token Efficiency / TPS Drift
    tps_delta_pct = None
    if tps is not None and base_tps and base_tps > 0:
        tps_delta_pct = ((tps - base_tps) / base_tps) * 100.0

    cache_collapsed = (
        turns >= 4
        and input_tokens >= 20_000
        and avg_cache_rate is not None
        and ((base_cache is not None and base_cache >= 0.45 and avg_cache_rate < 0.12)
             or (base_cache is None and avg_cache_rate == 0.0 and input_tokens >= 80_000))
    )
    if cache_collapsed:
        signals.append({
            'key': 'cache',
            'label': '提示词缓存命中',
            'value': f'{avg_cache_rate * 100:.1f}%',
            'status': 'warn',
            'detail': '长会话多轮交互中缓存命中异常偏低，建议结合模型身份与上下文复核',
        })
        evidence.append(f'缓存命中骤降：{input_tokens:,} 输入中缓存仅 {avg_cache_rate * 100:.1f}%')
    else:
        signals.append({
            'key': 'cache',
            'label': '提示词缓存命中',
            'value': f'{cache_rate * 100:.1f}%' if cache_rate is not None else '—',
            'status': 'ok' if (cache_rate is not None and cache_rate >= 0.2) else 'muted',
            'detail': (
                f'最近一次调用 {last_cache_rate * 100:.1f}% · 会话平均 {avg_cache_rate * 100:.1f}%'
                if (last_cache_rate is not None and avg_cache_rate is not None)
                else ('仅展示会话上报缓存计量' if cache_rate is not None else '暂无缓存统计')
            ),
        })

    # 5. Output Efficiency & Statistical Speed Change-Point (Page-Hinkley / CUSUM)
    out_collapsed = (
        turns >= 4
        and out_per_turn is not None
        and base_out is not None
        and base_out >= 150
        and out_per_turn < base_out * 0.35
    )
    ref_median = (
        base_tps if (base_tps is not None and base_tps > 0)
        else (float(statistics.median(speed_vals)) if len(speed_vals) >= 2 else None)
    )
    tail_window = speed_vals[-min(5, len(speed_vals)):] if speed_vals else []
    tail_tps = (sum(tail_window) / len(tail_window)) if tail_window else None
    eff_tps = tps if tps is not None else tail_tps
    if ref_median and eff_tps is not None and tail_tps is not None and eff_tps >= ref_median > tail_tps:
        eff_tps = tail_tps

    if ph['drifted'] or (cusum['status'] == 'drifted' and cusum['direction'] == 'down'):
        score += 16.0
        if ref_median and eff_tps is not None:
            drop_pct = ((ref_median - eff_tps) / ref_median) * 100.0
            if drop_pct > 0.5:
                drift_detail = f'较中位（{ref_median:.1f} tok/s）下降 {drop_pct:.1f}%，当前 {eff_tps:.1f} tok/s（样本 {ph["samples"]} 点）'
            else:
                drift_detail = f'较中位（{ref_median:.1f} tok/s）变化 {((eff_tps - ref_median) / ref_median) * 100:+.1f}%，当前 {eff_tps:.1f} tok/s（样本 {ph["samples"]} 点）'
        else:
            drift_detail = f'检测到生成速度持续下行（样本 {ph["samples"]} 点）'
        signals.append({
            'key': 'speed_drift',
            'label': '时序速度变点',
            'value': f'PH {ph["stat"]:.2f} · 下降漂移',
            'status': 'warn',
            'detail': drift_detail,
        })
        evidence.append(f'时序变点告警：生成速度呈持续下行（PH={ph["stat"]:.2f}）')
    elif cusum['status'] == 'drifted' and cusum['direction'] == 'up':
        if ref_median and eff_tps is not None:
            up_pct = max(0.0, ((eff_tps - ref_median) / ref_median) * 100.0)
            up_detail = f'较中位（{ref_median:.1f} tok/s）上升 {up_pct:.1f}%，当前 {eff_tps:.1f} tok/s'
        else:
            up_detail = '生成速度较中位持续上行'
        signals.append(dict(key='speed_drift', label='吞吐变点', value='上行漂移', status='muted', detail=up_detail))
    elif out_collapsed:
        signals.append({
            'key': 'speed_drift',
            'label': '产出效率',
            'value': f'{out_per_turn:.0f} tok/轮',
            'status': 'warn',
            'detail': f'单轮有效产出较基线（{base_out:.0f} tok/轮）显著缩水',
        })
        evidence.append(f'单轮产出缩水：{out_per_turn:.0f} vs 基线 {base_out:.0f} tok/轮')
    else:
        speed_txt = f'{tps:.1f} tok/s' if tps is not None else '—'
        if tps_delta_pct is not None:
            speed_txt += f' ({tps_delta_pct:+.0f}%)'
        if ref_median and eff_tps is not None:
            norm_detail = f'较中位（{ref_median:.1f} tok/s）变化 {((eff_tps - ref_median) / ref_median) * 100:+.1f}%，未见持续掉速'
        else:
            norm_detail = '速度平稳，未见持续掉速'
        signals.append({
            'key': 'speed_drift',
            'label': '吞吐与变点',
            'value': speed_txt,
            'status': 'ok' if tps is not None else 'muted',
            'detail': norm_detail,
        })

    if api_errors >= 2:
        score += 12.0
        evidence.append(f'接口异常 {api_errors} 次，需关注网关限流或回退')

    # Health only: tool friction, sustained slowdown and API errors.
    insufficient = turns < 2 and tool_calls < 3
    score_int = int(round(min(100.0, score)))
    if insufficient:
        risk_level, label = 'insufficient', '样本不足'
    elif score_int >= 44:
        risk_level, label = 'degraded', '运行异常'
    elif score_int >= 20:
        risk_level, label = 'watch', '轻度关注'
    else:
        risk_level, label = 'normal', '未见异常'

    summary = (
        '；'.join(evidence[:2]) if evidence
        else ('样本积累中，暂未触发运行告警' if insufficient else '未触发运行告警；未评估回答质量')
    )

    return {
        'riskLevel': risk_level,
        'riskScore': score_int,
        'label': label,
        'summary': summary,
        'signals': signals,
        'evidence': evidence,
        'confounders': confounders,
        'drift': ph,
        'cusum': cusum,
        'metrics': {
            'turns': turns,
            'toolCalls': tool_calls,
            'failRate': round(fail_rate, 4),
            'repeatRate': round(repeat_rate, 4),
            'cacheHitRate': round(cache_rate, 4) if cache_rate is not None else None,
            'lastCacheHitRate': round(last_cache_rate, 4) if last_cache_rate is not None else None,
            'avgCacheHitRate': round(avg_cache_rate, 4) if avg_cache_rate is not None else None,
            'outputPerTurn': round(out_per_turn, 1) if out_per_turn is not None else None,
            'tps': round(tps, 2) if tps is not None else None,
            'tpsDeltaPct': round(tps_delta_pct, 1) if tps_delta_pct is not None else None,
            'reasoningDensity': reasoning['density'],
            'recoveryRate': tool_corr['recoveryRate'],
            'schemaErrors': tool_corr['schemaErrors'],
        },
    }
