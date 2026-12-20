"""Agent-level aggregation for the unified Agent Monitor page.

Every number is derived from persisted run records, monitor summaries, run
journals and live desktop-agent snapshots.  Missing data stays ``None``; rates
are weighted by the real underlying durations/counts, never averaged from
per-task percentages.  No Tk, no network, no model calls.
"""
from __future__ import annotations

import collections
import json
import statistics
import time
from pathlib import Path

import live_monitor as LM
import presentation as P
import runtime_monitor as RM

WINDOWS = (
    ('1h', '近 1 小时', 3600.0),
    ('24h', '近 24 小时', 86400.0),
    ('7d', '近 7 天', 7 * 86400.0),
    ('all', '全部', None),
)
WINDOW_LABELS = {key: label for key, label, _ in WINDOWS}
ACTIVE_STATUSES = ('queued', 'preparing', 'running', 'validating')
STATUS_GROUPS = (
    ('queued', '排队中', ('queued', 'preparing')),
    ('running', '运行中', ('running', 'validating')),
    ('completed', '已完成', ('completed',)),
    ('failed', '失败', ('failed', 'timeout')),
    ('interrupted', '中断', ('cancelled', 'interrupted')),
)
STATUS_GROUP_OF = {status: key for key, _label, statuses in STATUS_GROUPS
                   for status in statuses}
CATEGORY_ORDER = RM.CATEGORY_ORDER
CATEGORY_LABELS = dict(RM.DEFAULT_CONFIG['category_labels'])
HEALTH_NOTE = {
    'normal': '正常', 'suspected': '疑似循环', 'high': '高风险循环',
}


# --------------------------------------------------------------------- helpers
def window_seconds(key):
    for name, _label, seconds in WINDOWS:
        if name == key:
            return seconds
    return None


def status_group(status):
    return STATUS_GROUP_OF.get(status, 'other')


def run_stamp(run):
    """Wall-clock ordering stamp; end > start > created."""
    for key in ('ended_at', 'started_at', 'created_at'):
        value = RM.parse_time(run.get(key))
        if value is not None:
            return value
    return None


def in_window(run, key, now):
    if key in (None, 'all'):
        return True
    if run.get('status') in ACTIVE_STATUSES:
        return True
    limit = window_seconds(key)
    stamp = RM.parse_time(run.get('created_at')) or run_stamp(run)
    if limit is None:
        return True
    if stamp is None:
        return False
    return now - limit <= stamp <= now


def _first_response_seconds(summary):
    first = (summary or {}).get('first_response') or {}
    value = first.get('seconds')
    return float(value) if RM.is_number(value) else None


def request_first_offset(record):
    """First token relative to the request, not to CLI launch."""
    offset = record.get('first_token_seconds_from_request_start')
    if not RM.is_number(offset):
        first, begin = record.get('first_token_at'), record.get('begin_perf')
        if RM.is_number(first) and RM.is_number(begin):
            offset = float(first) - float(begin)
        elif (RM.is_number(record.get('first_token_seconds_from_cli_start'))
              and RM.is_number(record.get('request_offset_seconds'))):
            offset = (record['first_token_seconds_from_cli_start']
                      - record['request_offset_seconds'])
    return float(offset) if RM.is_number(offset) and offset >= 0 else None


def model_wait_time(run, summary):
    """Union of observed request-to-first-token intervals, excluding generation."""
    time_data = summary.get('time') or {}
    if 'observed_model_wait_seconds' in time_data:
        return time_data['observed_model_wait_seconds']
    # Older monitor versions called whole request occupancy "model wait".
    # Use only records with enough data to separate first-token wait.
    records = [r for r in run.get('requests') or [] if isinstance(r, dict)]
    spans = []
    for record in records:
        wait = request_first_offset(record)
        start = record.get('request_offset_seconds')
        if (record.get('response_streamed') is False or wait is None or not RM.is_number(start)
                or not RM.is_number(record.get('duration_seconds'))
                or wait > record['duration_seconds']):
            return None
        spans.append((start, start + wait))
    elapsed = time_data.get('elapsed_seconds', summary.get('elapsed_seconds'))
    if spans and RM.is_number(elapsed) and elapsed > 0:
        return RM.union_seconds(spans, 0.0, elapsed)
    return None


def session_in_window(session, key, now):
    limit = window_seconds(key)
    stamp = session.get('last_event_at')
    return (limit is None or bool(session.get('running')) or
            (RM.is_number(stamp) and now - limit <= stamp <= now))


def request_speed(records):
    """Real measured output speed from completed requests only.

    A request contributes only when the provider reported both the total
    duration and the first-token offset; the generation window is the part
    after the first token.  Buffered responses without that split are skipped
    instead of turning the wait into a fake token burst.
    """
    tokens = seconds = 0.0
    requests = 0
    for record in records or []:
        if not isinstance(record, dict) or record.get('response_streamed') is False:
            continue
        usage = RM.normalize_usage(record.get('usage'))
        duration = record.get('duration_seconds')
        first = request_first_offset(record)
        if usage is None or not RM.is_number(duration) or not RM.is_number(first):
            continue
        generation = float(duration) - first
        output = usage.get('output_tokens')
        if generation <= 0.05 or not RM.is_number(output) or output <= 0:
            continue
        tokens += float(output)
        seconds += generation
        requests += 1
    return {'tokens': tokens, 'seconds': seconds, 'requests': requests,
            'rate': (tokens / seconds if seconds > 0 else None)}


def _primary_cost(summary):
    cost = (summary or {}).get('cost') or {}
    if 'monitor_total' in cost:
        return cost['monitor_total']
    primary = cost.get('primary') or {}
    currency = str(primary.get('currency') or cost.get('currency') or '').upper()
    if currency != 'USD':
        return None
    if RM.is_number(cost.get('direct')) and cost.get('actual_available'):
        return {'amount': float(cost['direct']), 'estimated': False, 'label': '实际扣费'}
    if primary.get('kind') not in ('allowance',) and RM.is_number(primary.get('amount')):
        return {'amount': float(primary['amount']),
                'estimated': bool(primary.get('estimated')),
                'label': primary.get('label') or primary.get('source') or '费用'}
    for key in ('configured', 'list_cost'):
        if RM.is_number(cost.get(key)):
            return {'amount': float(cost[key]), 'estimated': True, 'label': '已报告用量估价'}
    return None


def _tool_snapshot(summary):
    return (summary or {}).get('tools') or {}


def _health(summary):
    return (summary or {}).get('health') or {}


def _median(values):
    values = [float(value) for value in values if RM.is_number(value)]
    return statistics.median(values) if values else None


def _sum_or_none(values):
    values = [float(value) for value in values if RM.is_number(value)]
    return sum(values) if values else None


def row_health(run, summary):
    """Short table label: real evidence only, no invented risk score."""
    health = _health(summary)
    status = run.get('status')
    live = bool((summary or {}).get('live'))
    loop = health.get('loop_state')
    if loop in ('suspected', 'high'):
        return (HEALTH_NOTE[loop], 'warning' if loop == 'suspected' else 'error')
    if live and health.get('stalled') is True:
        return ('停滞', 'error')
    anomalies = health.get('anomalies')
    if status in ('failed', 'timeout'):
        return ('异常', 'error')
    if RM.is_number(anomalies) and anomalies > 0:
        return (f'{int(anomalies)} 次异常', 'warning')
    if live:
        waiting = health.get('waiting')
        if waiting == 'model':
            return ('模型等待', 'normal')
        if waiting == 'tool':
            return ('工具执行', 'normal')
        return ('正常', 'normal')
    if status == 'completed' and RM.is_number(anomalies):
        return ('正常', 'normal')
    if status in ('cancelled', 'interrupted'):
        return ('中断', 'warning')
    if status in ACTIVE_STATUSES:
        return ('等待数据', 'normal')
    return ('—', 'unknown')


def run_row(run, summary, now):
    status = run.get('status')
    first = _first_response_seconds(summary)
    speed = (summary or {}).get('speed') or {}
    tps = (speed.get('tokens_per_second')
           if (summary or {}).get('live') and speed.get('available') else None)
    if not RM.is_number(tps):
        measured = (summary or {}).get('_measured') or request_speed(run.get('requests'))
        tps = measured.get('rate')
    updated = RM.parse_time((summary or {}).get('sampled_at')) or run_stamp(run)
    tools = _tool_snapshot(summary)
    health_text, health_tone = row_health(run, summary)
    return {
        'key': 'run:' + str(run.get('id')),
        'kind': 'run',
        'id': str(run.get('id') or ''),
        'agent': run.get('agent'),
        'agent_label': P.AGENT_NAMES.get(run.get('agent'), run.get('agent')) or '未知 Agent',
        'title': run.get('task_name') or '未命名任务',
        'status': status,
        'status_text': P.status_name(status),
        'status_group': status_group(status),
        'first_seconds': first,
        'tps': float(tps) if RM.is_number(tps) else None,
        'tool_success_rate': tools.get('success_rate'),
        'health_text': health_text,
        'health_tone': health_tone,
        'updated': updated,
        'updated_text': (time.strftime('%m月%d日 %H:%M', time.localtime(updated))
                         if updated is not None else '—'),
        'live': bool((summary or {}).get('live')),
        'elapsed_seconds': run.get('elapsed_seconds'),
    }


def session_row(session, now):
    view = LM.build_view(session, now) or {}
    tools = view.get('tools') or {}
    health = view.get('health') or {}
    loop = health.get('loop_state')
    status = str(session.get('status') or '').strip().lower()
    is_error_status = status in ('error', 'failed', 'timeout', 'stalled')
    is_interrupted = status in ('cancelled', 'interrupted')
    is_abnormal = is_error_status or bool(health.get('stalled')) or loop == 'high'
    if loop in ('suspected', 'high'):
        health_text, tone = HEALTH_NOTE[loop], ('warning' if loop == 'suspected'
                                                else 'error')
    elif health.get('stalled'):
        health_text, tone = '停滞', 'error'
    elif is_error_status:
        health_text, tone = '异常', 'error'
    elif is_interrupted:
        health_text, tone = '中断', 'warning'
    elif view.get('running'):
        health_text, tone = ('工具执行', 'normal') if health.get('pending') else ('正常', 'normal')
    elif health.get('errors'):
        health_text, tone = f"{int(health['errors'])} 次异常", 'warning'
    elif status in ('ended', 'offline') or not view.get('running'):
        health_text, tone = '已结束', 'normal'
    else:
        health_text, tone = '—', 'unknown'
    speed = view.get('speed') or {}
    tps = speed.get('latest_tps')
    updated = session.get('last_event_at')
    if is_abnormal:
        group = 'failed'
    elif is_interrupted:
        group = 'interrupted'
    elif view.get('running') and status not in ('ended', 'offline'):
        group = 'running'
    else:
        group = 'completed'
    return {
        'key': 'session:' + str(view.get('agent_id') or session.get('id')),
        'kind': 'session',
        'id': str(view.get('session_id') or ''),
        'agent': view.get('agent'),
        'agent_label': view.get('agent_name') or view.get('agent') or '—',
        'title': view.get('title') or '未命名会话',
        'status': session.get('status'),
        'status_text': view.get('status_text') or session.get('status_text') or '—',
        'status_group': group,
        'first_seconds': None,
        'tps': float(tps) if RM.is_number(tps) else None,
        'tool_success_rate': tools.get('success_rate'),
        'health_text': health_text,
        'health_tone': tone,
        'updated': updated,
        'updated_text': (time.strftime('%m月%d日 %H:%M',
                                       time.localtime(float(updated)))
                         if RM.is_number(updated) else '—'),
        'live': bool(view.get('running')),
        'elapsed_seconds': view.get('elapsed_seconds'),
    }


# ----------------------------------------------------------------- overview
def build_overview(runs, summary_for, window_key, now):
    """Aggregate one agent scope (or all task agents) over a time window."""
    selected = [run for run in runs if in_window(run, window_key, now)]
    selected.sort(key=lambda run: run_stamp(run) or 0)
    status_counts = collections.Counter(status_group(run.get('status'))
                                       for run in selected)
    first_values = []
    first_series = []
    model_sum = tool_sum = overlap_sum = 0.0
    model_elapsed = tool_elapsed = both_elapsed = 0.0
    model_runs = tool_runs = 0
    speed_tokens = speed_seconds = 0.0
    speed_requests = 0
    speed_series = []
    cost_total = 0.0
    cost_elapsed = cost_rated_total = 0.0
    cost_estimated = False
    cost_runs = 0
    cost_series = []
    tool_counts = collections.Counter()
    category_counts = collections.Counter()
    tokens_output = 0.0
    tokens_known = 0
    anomalies = stalls = recoveries = interruptions = 0
    stalls_seen = recoveries_seen = interruptions_seen = 0
    anomaly_runs = 0
    errors = execution_events = 0
    health_series = []
    loop_states = collections.Counter()
    live_summary = None
    live_run = None
    for run in selected:
        summary = summary_for(run) or {}
        if summary.get('live'):
            live_summary = summary
            live_run = run
        stamp = run_stamp(run) or 0.0
        first = _first_response_seconds(summary)
        if first is not None:
            first_values.append(first)
            first_series.append((stamp, first))
        time_data = summary.get('time') or {}
        elapsed = time_data.get('elapsed_seconds')
        if not RM.is_number(elapsed):
            elapsed = summary.get('elapsed_seconds')
        valid_elapsed = RM.is_number(elapsed) and elapsed > 0
        wait = model_wait_time(run, summary)
        tool_time = time_data.get('tool_seconds')
        model_ok = valid_elapsed and RM.is_number(wait) and 0 <= wait <= elapsed
        tool_ok = (valid_elapsed and time_data.get('tool_available')
                   and RM.is_number(tool_time) and 0 <= tool_time <= elapsed)
        if model_ok:
            model_sum += float(wait)
            model_elapsed += float(elapsed)
            model_runs += 1
        if tool_ok:
            tool_sum += float(tool_time)
            tool_elapsed += float(elapsed)
            tool_runs += 1
        if model_ok and tool_ok:
            overlap = time_data.get('observed_wait_tool_overlap_seconds')
            if RM.is_number(overlap):
                both_elapsed += float(elapsed)
                overlap_sum += float(overlap)
        measured = summary.get('_measured') or request_speed(run.get('requests'))
        if measured['rate'] is not None:
            speed_tokens += measured['tokens']
            speed_seconds += measured['seconds']
            speed_requests += measured['requests']
            speed_series.append((stamp, measured['rate']))
        primary = _primary_cost(summary)
        if primary is not None:
            cost_total += primary['amount']
            cost_estimated = cost_estimated or primary['estimated']
            cost_runs += 1
            if valid_elapsed:
                cost_rated_total += primary['amount']
                cost_elapsed += float(elapsed)
                cost_series.append((stamp, primary['amount'] / float(elapsed) * 60.0))
        tools = _tool_snapshot(summary)
        total = tools.get('total') or 0
        tool_counts['total'] += total
        tool_counts['success'] += tools.get('success') or 0
        tool_counts['failed'] += tools.get('failed') or 0
        tool_counts['in_flight'] += tools.get('in_flight') or 0
        if summary.get('live'):
            tool_counts['live_in_flight'] += tools.get('in_flight') or 0
        tool_counts['repeat'] += tools.get('repeat_count') or 0
        for field in ('no_effect', 'timeout'):
            count = tools.get(field + '_count')
            known = tools.get(field + '_known')
            if not RM.is_number(known):
                known = total if tools.get(field + '_rate') is not None else 0
            if not RM.is_number(count) and tools.get(field + '_rate') == 0 and known:
                count = 0  # older complete ledgers omitted the explicit zero count
            known = min(total, max(0, int(known))) if RM.is_number(count) else 0
            tool_counts[field + '_known'] += known
            if known:
                tool_counts[field] += count
        # Only a real interruption can occupy this state; older summaries
        # lumped interrupted calls into total minus success/failure.
        call_rows = tools.get('calls') or []
        interrupted = tools.get('interrupted')
        if not RM.is_number(interrupted) and len(call_rows) == total:
            interrupted = sum(call.get('status') == 'interrupted' for call in call_rows)
        tool_counts['interrupted'] += interrupted or 0
        for row in tools.get('by_category') or []:
            category_counts[row.get('key') or 'other'] += row.get('count') or 0
        tokens = summary.get('tokens') or {}
        if RM.is_number(tokens.get('output')):
            tokens_output += float(tokens['output'])
            tokens_known += 1
        health = _health(summary)
        if RM.is_number(health.get('anomalies')):
            anomalies += int(health['anomalies'])
            anomaly_runs += 1
            health_series.append((stamp, int(health['anomalies'])))
        if RM.is_number(health.get('stalls')):
            stalls += int(health['stalls'])
            stalls_seen += 1
        if RM.is_number(health.get('recoveries')):
            recoveries += int(health['recoveries'])
            recoveries_seen += 1
        if RM.is_number(health.get('interruptions')):
            interruptions += int(health['interruptions'])
            interruptions_seen += 1
        if run.get('status') in ('cancelled', 'interrupted') and not RM.is_number(
                health.get('interruptions')):
            interruptions += 1
            interruptions_seen += 1
        errors_value = health.get('resolved_errors', health.get('errors'))
        event_count = health.get('execution_events')
        if (RM.is_number(errors_value) and RM.is_number(event_count)
                and 0 <= errors_value <= event_count):
            errors += int(errors_value)
            execution_events += int(event_count)
        state = health.get('loop_state')
        if state in ('normal', 'suspected', 'high'):
            loop_states[state] += 1
    speed_value = None
    speed_basis = 'none'
    speed_available = False
    speed_estimated = False
    speed_note = '暂无可用生成窗口'
    if live_summary is not None:
        live_speed = live_summary.get('speed') or {}
        value = live_speed.get('tokens_per_second')
        if RM.is_number(value) and live_speed.get('available'):
            speed_value = float(value)
            speed_basis = 'live'
            speed_available = True
            speed_estimated = bool(live_speed.get('estimated'))
            seconds = live_speed.get('window_seconds')
            source = ('流式输出估算' if speed_estimated else '已结束请求实测')
            speed_note = (f'{source} · 近 {seconds:g} 秒' if not speed_estimated
                          and RM.is_number(seconds) else source)
            speed_series = list(live_speed.get('series') or [])
        elif speed_seconds > 0:
            speed_value = speed_tokens / speed_seconds
            speed_basis = 'history'
            speed_available = True
            speed_note = f'历史任务加权 · {speed_requests} 次请求'
    elif speed_seconds > 0:
        speed_value = speed_tokens / speed_seconds
        speed_basis = 'history'
        speed_available = True
        speed_note = f'输出 Token ÷ 生成窗口 · {speed_requests} 次请求'
    cost_value = None
    cost_basis = 'none'
    cost_available = False
    cost_note = '暂无 USD 费用数据'
    cost_rate_estimated = False
    if live_summary is not None:
        live_cost = live_summary.get('cost') or {}
        rate = live_cost.get('monitor_rate') or {}
        if rate.get('available') and RM.is_number(rate.get('usd_per_minute')):
            cost_value = float(rate['usd_per_minute'])
            cost_basis = 'live'
            cost_available = True
            cost_rate_estimated = bool(rate.get('estimated'))
            seconds = rate.get('window_seconds')
            cost_note = (f"{rate.get('source') or '已报告用量'} · {seconds:g} 秒窗"
                         if RM.is_number(seconds) else '已报告用量')
            cost_series = list(live_cost.get('monitor_series') or [])
    if not cost_available and cost_elapsed > 0:
        cost_value = cost_rated_total / cost_elapsed * 60.0
        cost_rate_estimated = cost_estimated
        cost_basis = 'history'
        cost_available = True
        basis = '估算或实报混合' if cost_estimated else '实报扣费'
        cost_note = f'{len(cost_series)} 个任务 · {basis} ÷ 运行时长'
    model_ratio = (model_sum / model_elapsed * 100.0) if model_elapsed > 0 else None
    tool_ratio = (tool_sum / tool_elapsed * 100.0) if tool_elapsed > 0 else None
    total_calls = tool_counts['total']
    success = tool_counts['success']
    failed = tool_counts['failed']
    remaining = max(0, total_calls - success - failed)
    interrupted = min(remaining, tool_counts['interrupted'])
    in_flight = min(remaining - interrupted, tool_counts['in_flight'])
    # Closed runs cannot contain in-flight calls; count their unstated outcomes separately.
    in_flight = min(in_flight, tool_counts['live_in_flight'])
    no_effect_known, timeout_known = (tool_counts['no_effect_known'],
                                      tool_counts['timeout_known'])
    no_effect_unknown = total_calls - no_effect_known
    timeout_unknown = total_calls - timeout_known
    health_out = {
        'no_progress_seconds': None,
        'no_progress_note': '当前无运行中任务' if live_summary is None else '无进展计时',
        'anomalies': anomalies if anomaly_runs else None,
        'anomaly_runs': anomaly_runs,
        'error_rate': (errors / execution_events * 100.0
                       if execution_events else None),
        'errors': errors if execution_events else None,
        'execution_events': execution_events,
        'stalls': stalls if stalls_seen else None,
        'stall_runs': stalls_seen,
        'recoveries': recoveries if recoveries_seen else None,
        'recovery_runs': recoveries_seen,
        'interruptions': interruptions if interruptions_seen else None,
        'interruption_runs': interruptions_seen,
        'loop_state': ('high' if loop_states.get('high') else
                       'suspected' if loop_states.get('suspected') else
                       'normal' if loop_states else 'unknown'),
        'loop_suspect_runs': loop_states.get('suspected', 0),
        'loop_high_runs': loop_states.get('high', 0),
        'series': health_series[-16:],
    }
    if live_summary is not None:
        live_health = live_summary.get('health') or {}
        if RM.is_number(live_health.get('no_progress_seconds')):
            health_out['no_progress_seconds'] = float(
                live_health['no_progress_seconds'])
        health_out['no_progress_note'] = (
            live_health.get('last_progress_reason') and
            f"当前任务 · 最近进展：{live_health.get('last_progress_reason')}"
        ) or '当前任务 · 按实时事件计时'
        if live_health.get('stalled') is True:
            health_out['no_progress_note'] = '当前任务停滞 · 无进行中的模型请求或工具调用'
        elif live_health.get('waiting') == 'model':
            health_out['no_progress_note'] = '当前任务模型生成中 · 等待不算卡死'
        elif live_health.get('waiting') == 'tool':
            health_out['no_progress_note'] = '当前任务工具执行中 · 执行不算卡死'
    return {
        'scope': 'runs',
        'window': window_key,
        'task_count': len(selected),
        'active_count': status_counts.get('running', 0) +
        status_counts.get('queued', 0),
        'status_counts': {key: status_counts.get(key, 0)
                          for key, _label, _statuses in STATUS_GROUPS},
        'first_response': {
            'median': _median(first_values),
            'count': len(first_values),
            'available': bool(first_values),
            'series': first_series[-20:],
            'note': (f'{len(first_values)} 个任务有实测首次响应'
                     if first_values else '尚无实测首次响应时刻'),
        },
        'time': {
            'model_ratio': model_ratio,
            'model_available': model_ratio is not None,
            'model_seconds': model_sum if model_runs else None,
            'model_elapsed': model_elapsed if model_elapsed else None,
            'model_runs': model_runs,
            'tool_ratio': tool_ratio,
            'tool_available': tool_ratio is not None,
            'tool_seconds': tool_sum if tool_runs else None,
            'tool_elapsed': tool_elapsed if tool_elapsed else None,
            'tool_runs': tool_runs,
            'overlap_seconds': overlap_sum if both_elapsed else None,
            'note': ('累计有效区间 ÷ 累计运行时长 · 两项独立计算'
                     if (model_runs or tool_runs) else '暂无计时区间'),
        },
        'speed': {
            'tokens_per_second': speed_value,
            'available': speed_available,
            'estimated': speed_estimated,
            'basis': speed_basis,
            'axis': 'duration' if speed_basis == 'live' else 'time',
            'series': speed_series[-80:],
            'note': speed_note,
            'requests': speed_requests,
        },
        'cost': {
            'usd_per_minute': cost_value,
            'available': cost_available,
            'estimated': cost_rate_estimated,
            'total_estimated': cost_estimated,
            'basis': cost_basis,
            'axis': 'duration' if cost_basis == 'live' else 'time',
            'total': cost_total if cost_runs else None,
            'runs': cost_runs,
            'series': cost_series[-80:],
            'note': cost_note,
        },
        'tools': {
            'total': total_calls,
            'success': success,
            'failed': failed,
            'in_flight': in_flight,
            'interrupted': interrupted,
            'unknown': remaining - interrupted - in_flight,
            'repeat': tool_counts['repeat'],
            'no_effect': tool_counts['no_effect'] if no_effect_unknown < total_calls else None,
            'timeout': tool_counts['timeout'] if timeout_unknown < total_calls else None,
            'success_rate': (success / total_calls * 100.0) if total_calls else None,
            'failure_rate': (failed / total_calls * 100.0) if total_calls else None,
            'repeat_rate': (tool_counts['repeat'] / total_calls * 100.0
                            if total_calls else None),
            'no_effect_rate': ((tool_counts['no_effect'] / no_effect_known * 100.0)
                               if no_effect_known
                               else None),
            'timeout_rate': ((tool_counts['timeout'] / timeout_known * 100.0)
                             if timeout_known
                             else None),
            'no_effect_unknown': no_effect_unknown,
            'timeout_unknown': timeout_unknown,
            'by_category': [
                {'key': key, 'label': CATEGORY_LABELS[key],
                 'count': category_counts.get(key, 0),
                 'ratio': (category_counts.get(key, 0) / total_calls * 100.0
                           if total_calls else None)}
                for key in CATEGORY_ORDER
            ],
            'runs': len(selected),
        },
        'health': health_out,
        'tokens_output': tokens_output if tokens_known else None,
        'live_run_id': (live_run or {}).get('id'),
        'live': live_summary is not None,
    }


def build_desktop_overview(source, sessions, window_key, now):
    """Aggregate recent desktop sessions of one adapter (read-only logs)."""
    selected = [session for session in sessions or []
                if session_in_window(session, window_key, now)]
    views = [(session, LM.build_view(session, now) or {})
             for session in selected]
    tool_counts = collections.Counter()
    category_counts = collections.Counter()
    tokens_input = tokens_output = tokens_cached = 0
    token_known = False
    credits = 0.0
    credits_seen = False
    busy = activity = 0.0
    busy_known = False
    anomalies = 0
    anomaly_seen = False
    errors = execution = 0
    loop_states = collections.Counter()
    health_series = []
    speed_series = []
    live_value = None
    live_note = '暂无运行中会话'
    primary = None
    for session, view in views:
        tools = view.get('tools') or {}
        tool_counts['total'] += tools.get('total') or 0
        tool_counts['success'] += tools.get('success') or 0
        tool_counts['failed'] += tools.get('failed') or 0
        tool_counts['in_flight'] += tools.get('pending') or 0
        tool_counts['repeat'] += tools.get('repeat') or 0
        for row in tools.get('by_category') or []:
            category_counts[row.get('key') or 'other'] += row.get('count') or 0
        tokens = view.get('tokens') or {}
        for key, bucket in (('input', 'input'), ('output', 'output'),
                            ('cached', 'cached')):
            value = tokens.get(key)
            if RM.is_number(value):
                token_known = True
        tokens_input += int(tokens.get('input') or 0)
        tokens_output += int(tokens.get('output') or 0)
        tokens_cached += int(tokens.get('cached') or 0)
        if view.get('credits_available') and RM.is_number(view.get('credits')):
            credits += float(view['credits'])
            credits_seen = True
        busy_value = tools.get('busy_seconds')
        activity_value = view.get('activity_seconds')
        if RM.is_number(busy_value) and RM.is_number(activity_value) and activity_value > 0:
            busy += float(busy_value)
            activity += float(activity_value)
            busy_known = True
        health = view.get('health') or {}
        row_errors = int(health.get('errors') or 0)
        if str(session.get('status') or '').lower() in ('error', 'failed', 'timeout') and row_errors == 0:
            row_errors = 1
        if RM.is_number(health.get('errors')) or row_errors > 0:
            anomalies += row_errors
            anomaly_seen = True
            health_series.append((view.get('last_event_at') or 0, row_errors))
        errors += int(health.get('tool_failures') or 0)
        execution += int(tools.get('finished') or 0)
        state = health.get('loop_state')
        if state in ('normal', 'suspected', 'high'):
            loop_states[state] += 1
        speed = view.get('speed') or {}
        rate = speed.get('latest_tps')
        if RM.is_number(rate) and rate > 0:
            speed_series.append((view.get('last_event_at') or 0, float(rate)))
        if view.get('running') and not LM.is_abnormal_session(session, now=now):
            if primary is None or (view.get('last_event_at') or 0) > (
                    primary[1].get('last_event_at') or 0):
                primary = (session, view)
    if primary is not None:
        view = primary[1]
        speed = view.get('speed') or {}
        if RM.is_number(speed.get('latest_tps')):
            live_value = float(speed['latest_tps'])
            live_note = '会话估算 · 请求落盘后更新'
        else:
            live_note = '运行中会话暂无生成窗口'
    stalls_count = sum(1 for _s, v in views if (v.get('health') or {}).get('stalled'))
    health = {
        'no_progress_seconds': (primary[1].get('health') or {}).get(
            'no_progress_seconds') if primary else None,
        'no_progress_note': ('当前会话 · 最近事件计时' if primary
                             else '当前无运行中会话'),
        'anomalies': anomalies if anomaly_seen else None,
        'anomaly_runs': len(health_series),
        'error_rate': ((errors / execution * 100.0) if execution else None),
        'errors': errors if execution else None,
        'execution_events': execution,
        'stalls': stalls_count if stalls_count else None,
        'stall_runs': stalls_count,
        'recoveries': None, 'recovery_runs': 0,
        'interruptions': None, 'interruption_runs': 0,
        'loop_state': ('high' if loop_states.get('high') else
                       'suspected' if loop_states.get('suspected') else
                       'normal' if loop_states else 'unknown'),
        'loop_suspect_runs': loop_states.get('suspected', 0),
        'loop_high_runs': loop_states.get('high', 0),
        'series': health_series[-16:],
    }
    total_calls = tool_counts['total']
    success = tool_counts['success']
    failed = tool_counts['failed']
    finished = success + failed
    return {
        'scope': 'desktop',
        'window': window_key,
        'task_count': len(selected),
        'active_count': sum(1 for s, view in views
                            if view.get('running') and not LM.is_abnormal_session(s, now=now)),
        'status_counts': {},
        'first_response': {'median': None, 'count': 0, 'available': False,
                           'series': [],
                           'note': '会话日志未提供 CLI 首个有效事件时刻'},
        'time': {
            'model_ratio': None, 'model_available': False,
            'model_seconds': None, 'model_elapsed': None, 'model_runs': 0,
            'tool_ratio': (busy / activity * 100.0) if busy_known else None,
            'tool_available': busy_known,
            'tool_seconds': busy if busy_known else None,
            'tool_elapsed': activity if busy_known else None,
            'tool_runs': len(views) if busy_known else 0,
            'overlap_seconds': None,
            'note': ('工具占用 ÷ 会话活跃时长' if busy_known else
                     '会话日志无逐请求计时区间'),
        },
        'speed': {
            'tokens_per_second': live_value,
            'available': live_value is not None,
            'estimated': False,
            'basis': 'live' if live_value is not None else 'none',
            'axis': 'time',
            'series': speed_series,
            'note': live_note,
            'requests': sum(int((view.get('speed') or {}).get('requests') or 0)
                            for _s, view in views),
        },
        'cost': {
            'usd_per_minute': None, 'available': False, 'estimated': False,
            'basis': 'none', 'axis': 'time', 'total': None, 'runs': 0,
            'series': [],
            'credits': credits if credits_seen else None,
            'note': ('会话日志未提供美元计费；WorkBuddy 额度 '
                     f'{credits:.4f}' if credits_seen else
                     '会话日志未提供计费字段'),
        },
        'tools': {
            'total': total_calls, 'success': success, 'failed': failed,
            'in_flight': tool_counts['in_flight'],
            'repeat': tool_counts['repeat'],
            'no_effect': None, 'timeout': None,
            'success_rate': (success / total_calls * 100.0) if total_calls else None,
            'failure_rate': (failed / total_calls * 100.0) if total_calls else None,
            'repeat_rate': (tool_counts['repeat'] / total_calls * 100.0
                            if total_calls else None),
            'no_effect_rate': None, 'timeout_rate': None,
            'no_effect_unknown': total_calls, 'timeout_unknown': total_calls,
            'by_category': [
                {'key': key, 'label': CATEGORY_LABELS[key],
                 'count': category_counts.get(key, 0),
                 'ratio': (category_counts.get(key, 0) / total_calls * 100.0
                           if total_calls else None)}
                for key in CATEGORY_ORDER
            ],
            'runs': len(selected),
        },
        'health': health,
        'tokens_input': tokens_input if token_known else None,
        'tokens_output': tokens_output if token_known else None,
        'tokens_cached': tokens_cached if token_known else None,
        'live_run_id': primary[1].get('agent_id') if primary else None,
        'live': primary is not None,
        'source': source,
    }


# ------------------------------------------------------------------ timelines
RUN_EVENT_TITLES = {
    'run_start': '任务开始',
    'model_request': '模型请求',
    'model_wait': '模型等待 · 请求至首 Token',
    'model_response': '模型响应',
    'first_response': '首个有效响应',
    'agent_result': 'Agent 返回结果',
    'tool_start': '工具调用',
    'tool_end': '工具结束',
    'progress': '有效进展',
    'anomaly': '异常',
    'interrupt': '中断',
    'stall': '停滞',
    'recovery': '恢复',
    'run_end': '任务结束',
}
RUN_EVENT_TONE = {
    'run_start': 'accent', 'run_end': 'accent', 'first_response': 'success',
    'agent_result': 'success', 'progress': 'success', 'tool_start': 'normal',
    'tool_end': 'normal', 'model_request': 'muted', 'model_response': 'normal',
    'anomaly': 'error', 'interrupt': 'error', 'stall': 'warning',
    'recovery': 'success',
}
SESSION_EVENT_TITLES = {
    'prompt': '用户输入', 'response': '模型响应', 'reasoning': '推理更新',
    'tool_start': '工具调用', 'tool_end': '工具结束', 'error': '异常',
}
SESSION_EVENT_TONE = {
    'prompt': 'accent', 'response': 'success', 'reasoning': 'muted',
    'tool_start': 'normal', 'tool_end': 'normal', 'error': 'error',
}


def _event_detail(kind, event):
    detail = []
    if kind == 'model_wait' and RM.is_number(event.get('duration')):
        detail.append(('等待', f"{float(event['duration']):.3f} s"))
    if kind in ('tool_start', 'tool_end'):
        if event.get('name') or event.get('tool'):
            detail.append(('工具', event.get('name') or event.get('tool')))
        if event.get('category'):
            detail.append(('类型', event.get('category')))
        if event.get('status'):
            detail.append(('状态', event.get('status')))
        if RM.is_number(event.get('duration')):
            detail.append(('耗时', f"{float(event['duration']):.3f} s"))
        if event.get('repeat') is True:
            detail.append(('重复调用', '是'))
        if event.get('no_effect') is True:
            detail.append(('无有效结果', '是'))
        if event.get('timeout') is True:
            detail.append(('超时', '是'))
    elif kind == 'first_response':
        if event.get('kind'):
            detail.append(('事件', str(event.get('kind'))))
        if event.get('detail'):
            detail.append(('来源', str(event.get('detail'))))
    elif kind in ('anomaly', 'interrupt'):
        if event.get('kind'):
            detail.append(('类型', str(event.get('kind'))))
        if event.get('detail'):
            detail.append(('说明', str(event.get('detail'))))
    elif kind == 'run_end':
        if event.get('status'):
            detail.append(('状态', P.status_name(event.get('status'))))
        if RM.is_number(event.get('elapsed')):
            detail.append(('历时', f"{float(event['elapsed']):.2f} s"))
    elif kind == 'progress':
        if event.get('name'):
            detail.append(('来源', str(event.get('name'))))
    return detail


def run_timeline(events, limit=320, run_id=None):
    rows = []
    seen = set()
    for event in events or []:
        if not isinstance(event, dict) or (run_id and event.get('run_id') not in (None, run_id)):
            continue
        ident = event.get('event_id')
        if ident and ident in seen:
            continue
        if ident:
            seen.add(ident)
        kind = event.get('type')
        if kind not in RUN_EVENT_TITLES:
            continue
        t = event.get('t')
        if not RM.is_number(t):
            continue
        label = RUN_EVENT_TITLES[kind]
        name = event.get('name') or event.get('tool')
        if name and kind in ('tool_start', 'tool_end', 'progress'):
            label = f'{label} · {name}'
        rows.append({
            't': float(t),
            'key': ident or (float(t), event.get('seq'), kind, name),
            'call_id': event.get('id') or event.get('call_id'),
            'seq': event.get('seq') if RM.is_number(event.get('seq')) else 0,
            'duration': (event.get('duration') if RM.is_number(event.get('duration')) else
                         event.get('elapsed') if kind == 'run_end' else None),
            'ts': str(event.get('ts') or ''),
            'type': kind,
            'title': label,
            'tone': ('error' if event.get('status') in ('failed', 'timeout')
                     or event.get('timeout') else RUN_EVENT_TONE.get(kind, 'normal')),
            'detail': _event_detail(kind, event),
        })
    rows.sort(key=lambda row: (row['t'], row.get('seq', 0)))
    return rows[-limit:]


def session_timeline(events, base_ts, limit=200):
    rows = []
    base = float(base_ts) if RM.is_number(base_ts) else None
    if base is None:
        stamps = [float(event.get('ts')) for event in events or []
                  if RM.is_number(event.get('ts'))]
        base = min(stamps) if stamps else None
    seen = set()
    for event in events or []:
        kind = event.get('kind')
        if kind not in SESSION_EVENT_TITLES:
            continue
        stamp = event.get('ts')
        if not RM.is_number(stamp):
            continue
        key = (stamp, event.get('seq'), kind, event.get('tool'))
        if event.get('seq') is not None:
            if key in seen:
                continue
            seen.add(key)
        detail = []
        if kind in ('tool_start', 'tool_end'):
            if event.get('tool'):
                detail.append(('工具', str(event.get('tool'))))
            if event.get('detail'):
                detail.append(('目标', str(event.get('detail'))[:80]))
            if event.get('status'):
                detail.append(('状态', str(event.get('status'))))
            if RM.is_number(event.get('duration')):
                detail.append(('耗时', f"{float(event['duration']):.3f} s"))
        elif kind == 'error' and event.get('text'):
            detail.append(('说明', str(event.get('text'))[:160]))
        elif event.get('text'):
            detail.append(('内容长度', f'{len(str(event["text"]))} 字符'))
        label = SESSION_EVENT_TITLES[kind]
        if event.get('tool') and kind in ('tool_start', 'tool_end'):
            label = f'{label} · {event["tool"]}'
        rows.append({
            't': (float(stamp) - base) if base is not None else 0.0,
            'key': key,
            'duration': event.get('duration'),
            'ts': time.strftime('%m-%d %H:%M:%S',
                                time.localtime(float(stamp))),
            'type': kind,
            'title': label,
            'tone': SESSION_EVENT_TONE.get(kind, 'normal'),
            'detail': detail,
        })
    rows.sort(key=lambda row: row['t'])
    return rows[-limit:]


def load_run_timeline(data_dir, run_id, tail_bytes=512 * 1024):
    """Read the persisted monitor journal; never invents missing events."""
    if not data_dir or not run_id:
        return []
    path = Path(data_dir) / 'runs' / str(run_id) / 'monitor-events.jsonl'
    try:
        with path.open('rb') as handle:
            handle.seek(0, 2)
            size = handle.tell()
            offset = max(0, size - tail_bytes)
            handle.seek(offset)
            if offset:
                handle.readline()
            raw = handle.read().decode('utf-8', errors='ignore')
    except OSError:
        return []
    events = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            events.append(row)
    return run_timeline(events, run_id=run_id)


# ----------------------------------------------------------------- task views
def build_run_detail(run, summary, data_dir, now, timeline=None):
    """One run in the same metric grammar as the agent overview."""
    summary = summary or {}
    overview = build_overview([run], lambda _run: summary, 'all', now)
    if timeline is None:
        timeline = load_run_timeline(data_dir, run.get('id'))
    calls = ((summary.get('tools') or {}).get('calls') or [])
    # Link real anomaly/tool outcome events by recorded call ID. No guessed blame.
    failures = {row.get('call_id'): row.get('detail') for row in timeline
                if row.get('call_id') and row.get('type') == 'tool_end'}
    calls = [{**call, 'detail': call.get('detail') or failures.get(call.get('id'))}
             for call in calls]
    cost = summary.get('cost') or {}
    primary = cost.get('primary') or {}
    tokens = summary.get('tokens') or {}
    return {
        'kind': 'run',
        'run_id': str(run.get('id') or ''),
        'agent': run.get('agent'),
        'agent_label': summary.get('agent_name') or P.agent_name(run.get('agent')),
        'title': summary.get('task') or run.get('task_name') or '未命名任务',
        'model': summary.get('model') or '—',
        'status': run.get('status') or summary.get('status'),
        'status_text': P.status_name(run.get('status') or summary.get('status')),
        'live': bool(summary.get('live')),
        'started_at': summary.get('started_at') or run.get('started_at'),
        'ended_at': summary.get('ended_at') or run.get('ended_at'),
        'elapsed_seconds': summary.get('elapsed_seconds',
                                       run.get('elapsed_seconds')),
        'metrics': overview,
        'timeline': timeline,
        'timeline_available': bool(timeline),
        'calls': calls,
        'tokens': tokens,
        'cost_rows': {
            'actual': (cost.get('direct') if cost.get('actual_available') else None),
            'allowance': (cost.get('allowance') if cost.get('allowance_available') else None),
            'list': cost.get('list_cost'),
            'configured': cost.get('configured'),
            'primary': primary.get('label') if primary else None,
            'primary_amount': primary.get('amount') if primary else None,
            'complete': bool(tokens.get('usage_complete')),
        },
        'finished': (run.get('status') in STATUS_GROUP_OF
                     and run.get('status') not in ACTIVE_STATUSES
                     and not summary.get('live')),
        'summary': summary,
    }


def build_session_detail(session, source, view, service, now):
    view = view or LM.build_view(session, now) or {}
    overview = build_desktop_overview(source, [session], 'all', now)
    events = session.get('events') or []
    timeline = session_timeline(events, session.get('started_at'))
    calls = []
    if service is not None and hasattr(service, 'tool_calls'):
        try:
            calls = service.tool_calls(view.get('agent_id'))
        except Exception:
            calls = []
    tokens = view.get('tokens') or {}
    return {
        'kind': 'session',
        'run_id': view.get('agent_id') or '',
        'display_id': view.get('session_id') or view.get('agent_id'),
        'agent': view.get('agent'),
        'agent_label': view.get('agent_name'),
        'title': view.get('title'),
        'model': (view.get('model') or '—') + (
            f" · {view['effort']}" if view.get('effort') else ''),
        'status': view.get('status'),
        'status_text': view.get('status_text'),
        'live': bool(view.get('running')),
        'started_at': (time.strftime('%Y-%m-%dT%H:%M:%S',
                                     time.localtime(float(view['started_at'])))
                       if RM.is_number(view.get('started_at')) else None),
        'ended_at': view.get('last_event_at'),
        'elapsed_seconds': view.get('elapsed_seconds'),
        'metrics': overview,
        'timeline': timeline,
        'timeline_available': bool(timeline),
        'calls': calls,
        'tokens': {
            'input': tokens.get('input'), 'output': tokens.get('output'),
            'reasoning': None, 'cache_read': tokens.get('cached'),
            'cache_write': None, 'total': None, 'invalid': None,
            'reasoning_available': False,
            'cache_available': tokens.get('cached') is not None,
            'usage_complete': False,
            'invalid_basis': '桌面会话日志不提供请求级归因',
            'source': 'desktop journal',
        },
        'cost_rows': {
            'actual': None, 'allowance': None, 'list': None, 'configured': None,
            'primary': None, 'primary_amount': None, 'complete': False,
            'credits': view.get('credits') if view.get('credits_available') else None,
        },
        'finished': view.get('status') == 'ended',
        'summary': view,
    }
