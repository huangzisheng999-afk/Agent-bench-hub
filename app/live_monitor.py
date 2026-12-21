"""View model that feeds live desktop agents into the runtime monitor page.

``live_agents`` owns discovery and journal parsing; this module only derives
labels, availability flags and aggregates from one normalized agent snapshot.
It has no Tk, no I/O and no model calls, so the same numbers can be asserted in
unit tests and rendered by the dashboard without recomputing them.
"""
from __future__ import annotations

import time

from live_agents import CATEGORY_LABELS, EVENT_LABEL, STATUS_TEXT

CATEGORY_KEYS = ('terminal', 'browser', 'mcp', 'filesystem', 'github', 'other')
WINDOW_SECONDS = 60.0
LOOP_WINDOW = 40
LOOP_SUSPECT = 3
LOOP_HIGH = 6
STALL_SECONDS = 120.0
ENDED_STATUSES = ('ended', 'offline')
ABNORMAL_STATUSES = ('error', 'failed', 'timeout', 'cancelled', 'interrupted', 'stalled')


def _snapshot_now(snapshot, now=None):
    if now is not None:
        return _number(now)
    return _number((snapshot or {}).get('generated_at'))


def is_abnormal_session(agent, now=None):
    """True when a session is in an error/stalled/interrupted/high-loop state."""
    if not isinstance(agent, dict):
        return False
    status = str(agent.get('status') or '').strip().lower()
    if status in ABNORMAL_STATUSES:
        return True
    total = int(agent.get('tool_calls') or 0)
    repeat = int(agent.get('repeat_calls') or 0)
    if total >= 8 and repeat >= LOOP_HIGH:
        return True
    ref_now = _number(now)
    if ref_now is not None and bool(agent.get('running')) and status != 'idle':
        last = _number(agent.get('last_event_at'))
        idle = max(0.0, ref_now - last) if last is not None else None
        pending = agent.get('pending') or []
        if idle is not None and idle >= STALL_SECONDS and not pending:
            return True
    return False


def is_live_monitor_eligible(agent, now=None):
    """Any active, non-ended session stays visible in Live Monitor (even with errors or stalls)."""
    if not isinstance(agent, dict):
        return False
    if not bool(agent.get('running')):
        return False
    status = str(agent.get('status') or '').strip().lower()
    if status in ENDED_STATUSES:
        return False
    return True


def ordered_agents(snapshot):
    """Running sessions first, then most recently active."""
    agents = [item for item in (snapshot or {}).get('agents', []) if item]
    return sorted(agents,
                  key=lambda item: (bool(item.get('running')),
                                    item.get('last_event_at') or 0),
                  reverse=True)


def select_agent(snapshot, key='auto', session_id=None, now=None):
    """Resolve a selector key (``auto``, adapter key or full agent id) and optional session.

    Any currently running, non-ended session remains eligible for Live Monitor
    so transient errors or pauses never terminate monitoring prematurely.
    Returns ``None`` when the selected agent (or all agents in ``auto``) has no
    eligible running conversation.
    """
    ref_now = _snapshot_now(snapshot, now)
    agents = [item for item in ordered_agents(snapshot)
              if is_live_monitor_eligible(item, now=ref_now)]
    if not agents:
        return None
    if key not in (None, '', 'auto'):
        scoped = [item for item in agents
                  if item.get('agent') == key or item.get('id') == key]
        if not scoped:
            return None
        agents = scoped
    if session_id:
        match = next((item for item in agents
                      if item.get('id') == session_id or item.get('session_id') == session_id), None)
        if match is not None:
            return match
    live = [item for item in agents
            if item.get('running') and item.get('journal')]
    if live:
        return live[0]
    return agents[0]


def sessions_for_view(snapshot, source_key='auto', active_agent=None, now=None):
    """Ordered switchable running sessions for the currently selected agent only.

    Ended, offline, or abnormal sessions are excluded (they belong in Agent Monitor),
    and sessions from other agents are never mixed into the active switcher.
    """
    ref_now = _snapshot_now(snapshot, now)
    eligible = [item for item in ordered_agents(snapshot)
                if is_live_monitor_eligible(item, now=ref_now)]
    if not eligible:
        return []
    primary = (active_agent if (active_agent and is_live_monitor_eligible(active_agent, now=ref_now))
               else select_agent(snapshot, source_key, now=ref_now))
    if primary is None:
        return []
    primary_agent_key = primary.get('agent')

    if source_key not in (None, '', 'auto'):
        pool = [item for item in eligible
                if item.get('agent') == source_key or item.get('id') == source_key]
    elif primary_agent_key:
        pool = [item for item in eligible if item.get('agent') == primary_agent_key]
    else:
        pool = [primary]

    def summarize(item):
        latest = _number(item.get('model_last_tps'))
        avg = _number(item.get('model_tps'))
        tps = latest if latest is not None else avg
        return {
            'id': item.get('id') or '',
            'session_id': item.get('session_id') or '',
            'agent': item.get('agent') or '',
            'agent_name': item.get('agent_label') or item.get('agent') or '—',
            'title': item.get('title') or item.get('project') or '未命名会话',
            'model': item.get('model') or '—',
            'running': bool(item.get('running')),
            'status': item.get('status') or '',
            'status_text': STATUS_TEXT.get(item.get('status'), item.get('status') or '—'),
            'context_ratio': _number(item.get('context_ratio')),
            'tps': tps,
            'last_event_at': _number(item.get('last_event_at')),
            'other_agent': False,
        }

    return [summarize(item) for item in pool]


def filtered_session_counts(snapshot, source_key='auto', now=None):
    """Count ended and abnormal sessions hidden from Live Monitor for a source."""
    ref_now = _snapshot_now(snapshot, now)
    ended = 0
    abnormal = 0
    for item in (snapshot or {}).get('agents', []) or []:
        if not isinstance(item, dict):
            continue
        if source_key not in (None, '', 'auto') and item.get('agent') != source_key and item.get('id') != source_key:
            continue
        if is_live_monitor_eligible(item, now=ref_now):
            continue
        if is_abnormal_session(item, now=ref_now):
            abnormal += 1
        else:
            ended += 1
    return {'ended': ended, 'abnormal': abnormal}


def running_count(snapshot, key, now=None):
    ref_now = _snapshot_now(snapshot, now)
    return sum(1 for item in (snapshot or {}).get('agents', [])
               if item.get('agent') == key and is_live_monitor_eligible(item, now=ref_now))


def category_rows(agent):
    counts = agent.get('categories') or {}
    total = sum(int(value or 0) for value in counts.values())
    rows = []
    for key in CATEGORY_KEYS:
        count = int(counts.get(key) or 0)
        rows.append({
            'key': key,
            'label': CATEGORY_LABELS.get(key, '其他工具'),
            'count': count,
            'ratio': (count / total * 100.0) if total else None,
        })
    return rows


def tool_name_rows(agent, limit=8):
    counts = agent.get('tools') or {}
    rows = sorted(counts.items(), key=lambda item: item[1], reverse=True)
    total = sum(counts.values())
    return [{
        'name': name,
        'count': count,
        'ratio': (count / total * 100.0) if total else None,
    } for name, count in rows[:limit]]


def _number(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float('inf'), float('-inf')):
        return None
    return number


def _health(agent, now, total, failed, pending):
    last = agent.get('last_event_at')
    idle = max(0.0, now - last) if last else None
    status = agent.get('status') or ''
    running = bool(agent.get('running'))
    api_errors = int(agent.get('api_errors') or 0)
    finished = int(agent.get('tool_successes') or 0) + failed
    error_rate = ((failed + api_errors) / finished * 100.0) if finished else None
    if running and status != 'idle' and idle is not None and idle >= STALL_SECONDS and not pending:
        stalled = True
    else:
        stalled = False
    if pending:
        waiting = 'tool'
    elif status == 'thinking':
        waiting = 'model'
    else:
        waiting = None
    repeat = int(agent.get('repeat_calls') or 0)
    if total >= 8 and repeat >= LOOP_HIGH:
        loop_state = 'high'
        loop_reason = f'最近 {LOOP_WINDOW} 次调用有 {repeat} 次重复工具与目标'
    elif total >= 8 and repeat >= LOOP_SUSPECT:
        loop_state = 'suspected'
        loop_reason = f'最近 {LOOP_WINDOW} 次调用有 {repeat} 次重复工具与目标'
    else:
        loop_state = 'normal'
        loop_reason = '最近工具调用未发现重复模式'
    return {
        'no_progress_seconds': idle,
        'stalled': stalled,
        'waiting': waiting,
        'errors': int(agent.get('tool_errors') or 0),
        'tool_failures': failed,
        'api_errors': api_errors,
        'error_rate': error_rate,
        'loop_state': loop_state,
        'loop_reason': loop_reason,
        'last_error': agent.get('last_error') or '',
        'pending': [dict(item) for item in pending],
    }


def _format_idle_text(idle):
    if idle is None:
        return '—'
    sec = max(0, int(idle))
    if sec < 5:
        return '刚刚'
    if sec < 60:
        return f'{sec} 秒前'
    if sec < 3600:
        return f'{sec // 60:02d}:{sec % 60:02d} 前'
    hours = sec // 3600
    mins = (sec % 3600) // 60
    return f'{hours} 小时 {mins} 分前' if mins else f'{hours} 小时前'


def _cwd_label(agent):
    cwd = str(agent.get('cwd') or '').strip()
    if cwd:
        return cwd
    project = str(agent.get('project') or '').strip()
    sid = str(agent.get('session_id') or '').strip()
    if project and project.lower() != sid.lower():
        return project
    if sid:
        return f'会话 {sid[:8]}'
    return '—'


def build_view(agent, now=None):
    """One render-ready dashboard view; ``None`` when no agent is selected."""
    if not agent:
        return None
    now = time.time() if now is None else now
    started = _number(agent.get('started_at'))
    last = _number(agent.get('last_event_at'))
    elapsed = max(0.0, now - started) if started else None
    idle = max(0.0, now - last) if last else None
    total = int(agent.get('tool_calls') or 0)
    failed = int(agent.get('tool_failures') or 0)
    success = int(agent.get('tool_successes') or 0)
    if success + failed > total:
        success = max(0, total - failed)
    pending = agent.get('pending') or []
    repeat = int(agent.get('repeat_calls') or 0)
    model_rate = _number(agent.get('model_tps'))
    latest_rate = _number(agent.get('model_last_tps'))
    throughput = _number(agent.get('output_tps'))
    if throughput is None:
        throughput = (_number(agent.get('output_rate')) or 0.0) / WINDOW_SECONDS
    has_model_speed = (latest_rate is not None or model_rate is not None)
    # The freshest completed request drives the needle; the pooled value is
    # kept as a secondary reading.
    rate = (latest_rate if latest_rate is not None
            else model_rate if model_rate is not None else throughput)
    usage_series = [row for row in (agent.get('usage_series') or [])
                    if isinstance(row, (list, tuple)) and len(row) == 2]
    speed_series = [row for row in (agent.get('speed_series') or [])
                    if isinstance(row, (list, tuple)) and len(row) == 2]
    running = bool(agent.get('running'))
    context_ratio = _number(agent.get('context_ratio'))
    context_window = _number(agent.get('context_window'))
    used = int(agent.get('last_input_tokens') or 0)
    finished = success + failed
    health = _health(agent, now, total, failed, pending)
    events = []
    for event in agent.get('events') or []:
        row = dict(event)
        kind = row.get('kind') or ''
        row['label'] = EVENT_LABEL.get(kind, kind)
        events.append(row)
    events.reverse()
    credits = _number(agent.get('credits'))
    cached_total = agent.get('cached_tokens')
    input_total = int(agent.get('input_tokens') or 0)
    last_cached = agent.get('last_cached_tokens')
    last_cache_in = agent.get('last_cache_input_tokens')
    last_cache_rate = _number(agent.get('last_cache_rate'))
    if last_cache_rate is None and last_cached is not None and last_cache_in:
        last_cache_rate = round(min(1.0, max(0.0, float(last_cached) / float(last_cache_in))), 4)
    avg_cache_rate = _number(agent.get('avg_cache_rate'))
    if avg_cache_rate is None and cached_total is not None and input_total > 0 and 0 <= int(cached_total) <= input_total:
        avg_cache_rate = round(min(1.0, max(0.0, float(cached_total) / float(input_total))), 4)
    return {
        'source': 'desktop',
        'live': True,
        'run_id': agent.get('id'),
        'agent_id': agent.get('id'),
        'agent': agent.get('agent'),
        'agent_name': agent.get('agent_label') or agent.get('agent') or '—',
        'session_id': agent.get('session_id') or '',
        'project': agent.get('project') or '',
        'cwd': agent.get('cwd') or '',
        'cwd_label': _cwd_label(agent),
        'title': agent.get('title') or agent.get('project') or '未命名会话',
        'model': agent.get('model') or '—',
        'effort': agent.get('effort') or '',
        'status': agent.get('status') or '',
        'status_text': STATUS_TEXT.get(agent.get('status'),
                                       agent.get('status') or '—'),
        'running': running,
        'journal': bool(agent.get('journal')),
        'turns': int(agent.get('turns') or 0),
        'prompts': int(agent.get('prompts') or 0),
        'started_at': started,
        'last_event_at': last,
        'elapsed_seconds': elapsed,
        'idle_seconds': idle,
        'last_activity_text': _format_idle_text(idle),
        'activity_seconds': _number(agent.get('activity_seconds')),
        'tokens': {
            'input': input_total,
            'output': int(agent.get('output_tokens') or 0),
            'cached': int(cached_total or 0),
            'last_input': used,
            'last_cached': int(last_cached) if last_cached is not None else None,
            'last_cache_input': int(last_cache_in) if last_cache_in is not None else None,
            'last_cache_rate': last_cache_rate,
            'avg_cache_rate': avg_cache_rate,
            'context_ratio': context_ratio,
            'context_window': context_window,
        },
        'speed': {
            'tps': rate,
            'model_tps': model_rate,
            'latest_tps': latest_rate,
            'average_tps': model_rate,
            'throughput_tps': round(throughput, 2),
            'has_model_speed': has_model_speed,
            'basis': 'model' if has_model_speed else 'session',
            'requests': int(agent.get('model_requests') or 0),
            'peak': _number(agent.get('model_peak_tps')),
            'generating': bool(agent.get('generating')),
            'generating_seconds': _number(agent.get('generating_seconds')),
            'window_seconds': WINDOW_SECONDS,
            'source': ('已完成的模型请求 · 输出 Token ÷ 本次生成时长'
                       if has_model_speed else
                       '会话吞吐（含等待与工具时间）'),
            'series': speed_series,
            'usage_series': usage_series,
            'available': bool(rate and rate > 0 and running
                              and (has_model_speed or idle is None or idle <= STALL_SECONDS)),
        },
        'tools': {
            'total': total,
            'success': success,
            'failed': failed,
            'finished': finished,
            'pending': len(pending),
            'pending_items': [dict(item) for item in pending],
            'success_rate': (success / finished * 100.0) if finished else None,
            'failure_rate': (failed / finished * 100.0) if finished else None,
            'repeat': repeat,
            'repeat_rate': (repeat / total * 100.0) if total else None,
            'avg_seconds': _number(agent.get('tool_avg_seconds')),
            'busy_seconds': _number(agent.get('tool_busy_seconds')),
            'by_category': category_rows(agent),
            'by_name': tool_name_rows(agent),
        },
        'health': health,
        'events': events,
        'credits': credits,
        'credits_available': credits is not None,
        'malformed_lines': int(agent.get('malformed_lines') or 0),
        'journal_bytes': int(agent.get('journal_bytes') or 0),
    }
