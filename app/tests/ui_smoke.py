"""Temporary-fixture UI smoke test for the unified Agent Monitor.

Run:
    python tests/ui_smoke.py [--no-screenshot]

It never touches the real data directory: AGENT_BENCH_HOME points at a temp
folder and no model or network call is made.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMP = Path(tempfile.mkdtemp(prefix='agent-monitor-ui-'))
os.environ['AGENT_BENCH_HOME'] = str(TEMP / 'app')
os.environ['AGENT_BENCH_SMOKE'] = '1'
sys.path.insert(0, str(ROOT))

from bench_core import Store  # noqa: E402
from observations import ObservationCollector  # noqa: E402
import runtime_monitor as RM  # noqa: E402


def iso_from(now, seconds_ago):
    stamp = dt.datetime.fromtimestamp(now - seconds_ago).astimezone()
    return stamp.isoformat(timespec='seconds')


def usage(prompt, completion, reasoning=0, cache=0,
          allowance=0.002, list_cost=0.004):
    return {
        'prompt_tokens': prompt, 'completion_tokens': completion,
        'total_tokens': prompt + completion,
        'prompt_tokens_details': {'cached_tokens': cache},
        'completion_tokens_details': {'reasoning_tokens': reasoning},
        'cost': 0.0,
        'opencode': {'billing_source': 'go', 'allowance': allowance,
                     'list_cost': list_cost,
                     'tokens': {'input': prompt, 'output': completion,
                                'reasoning': reasoning, 'cache_read': cache,
                                'cache_write_5m': 0, 'cache_write_1h': 0}},
    }


def write_journal(folder, run_id, events):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / 'monitor-events.jsonl'
    with path.open('w', encoding='utf-8') as handle:
        for event in events:
            handle.write(json.dumps(event, ensure_ascii=False) + '\n')


def build_fixture():
    now = time.time()
    app_home = TEMP / 'app'
    (app_home / 'data').mkdir(parents=True, exist_ok=True)
    store = Store(home=app_home)
    run = {
        'id': 'demo-monitor-run-0001', 'batch_id': 'demo', 'agent': 'codebuddy',
        'repeat': 1, 'task_name': '运行时监控示例任务', 'status': 'completed',
        'created_at': iso_from(now, 600),
        'started_at': iso_from(now, 599),
        'ended_at': iso_from(now, 580),
        'grade': 'ungraded', 'spec': {'prompt': '[demo]'},
        'model': {'label': 'CodeBuddy', 'request_model': 'deepseek-v4.1-flash',
                  'selected_model': 'custom-local:deepseek-v4.1-flash'},
        'metrics': {'input_tokens': 3200, 'output_tokens': 420,
                    'reasoning_tokens': 90, 'cache_read_tokens': 1400,
                    'cache_write_tokens': 0, 'total_tokens': 3620,
                    'usage_complete': True, 'ttft_seconds': 3.0,
                    'api_seconds': 9.0, 'request_count': 3},
    }
    observer = ObservationCollector('pi')
    monitor = RM.RunMonitor(run, begin_perf=1000.0)
    monitor.note_agent_event(
        {'type': 'message_update',
         'message': {'content': [{'type': 'text', 'text': '开始处理任务'}]}},
        1003.0)

    def tool(ident, name, args, start, end, result, error=False):
        observer.consume({'type': 'tool_execution_start', 'toolCallId': ident,
                          'toolName': name, 'args': args})
        monitor.sync_tools(observer, start)
        observer.consume({'type': 'tool_execution_end', 'toolCallId': ident,
                          'isError': error, 'result': result})
        monitor.sync_tools(observer, end)

    tool('c1', 'Bash', {'command': 'npm test'}, 1004, 1006, 'tests passed')
    tool('c2', 'Read', {'path': 'src/main.py'}, 1007, 1009, 'file content')
    tool('c3', 'Read', {'path': 'src/main.py'}, 1010, 1011, 'file content')
    tool('c4', 'mcp__appworld__search', {'q': 'spotify'}, 1012, 1015,
         'permission denied', True)
    tool('c5', 'Write', {'path': 'out.txt'}, 1016, 1017, '')
    records = []
    for index, (begin, end, prompt, completion, reasoning, cache) in enumerate((
            (1001.0, 1004.0, 1000, 100, 20, 0),
            (1004.0, 1007.0, 1100, 140, 30, 700),
            (1007.0, 1010.0, 1100, 180, 40, 700))):
        records.append({
            'id': f'r{index}', 'begin_perf': begin, 'ended_at_perf': end,
            'duration_seconds': end - begin, 'first_token_at': begin + 1.0,
            'first_content_at': begin + 1.1, 'stream_char_total': 420,
            'stream_events': 20,
            'usage': usage(prompt, completion, reasoning, cache),
            'request_model': 'deepseek-v4.1-flash',
            'tool_call_ids': ['c1', 'c2', 'c3', 'c4', 'c5'] if index == 2 else [],
        })
    summary = monitor.finish(run, records, 'completed', 1020.0)
    run['monitor'] = summary
    run['requests'] = records
    run['observations'] = observer.snapshot()
    store.save(run)
    folder = app_home / 'data/runs' / run['id']
    journal = []
    for event in monitor.events:
        row = dict(event)
        row['ts'] = iso_from(now, 600 - float(row.get('t') or 0))
        journal.append(row)
    write_journal(folder, run['id'], journal)

    failed = {
        'id': 'demo-monitor-run-0002', 'batch_id': 'demo', 'agent': 'qoder',
        'repeat': 1, 'task_name': '权限受限的检索任务', 'status': 'failed',
        'created_at': iso_from(now, 2400),
        'started_at': iso_from(now, 2399),
        'ended_at': iso_from(now, 2300),
        'error': 'permission denied',
        'model': {'label': 'Qoder', 'request_model': 'deepseek-v4.1-flash'},
        'metrics': {'input_tokens': 900, 'output_tokens': 40,
                    'total_tokens': 940, 'usage_complete': True},
        'monitor': {
            'version': RM.VERSION, 'run_id': 'demo-monitor-run-0002',
            'agent': 'qoder', 'agent_name': 'Qoder',
            'model': 'deepseek-v4.1-flash', 'task': '权限受限的检索任务',
            'status': 'failed', 'elapsed_seconds': 99.0, 'live': False,
            'first_response': {'seconds': 2.4, 'kind': 'tool_call'},
            'time': {'elapsed_seconds': 99.0, 'model_wait_seconds': 40.0,
                     'model_wait_ratio': 40.4, 'model_available': True,
                     'tool_seconds': 12.0, 'tool_ratio': 12.1,
                     'tool_available': True, 'overlap_seconds': 1.0},
            'tokens': {'input': 900, 'output': 40, 'reasoning': None,
                       'cache_read': 0, 'cache_write': 0, 'total': 940,
                       'invalid': 12, 'invalid_estimated': True,
                       'invalid_basis': '失败调用后的输出', 'reports': 2,
                       'complete': True, 'usage_complete': True,
                       'reasoning_available': False, 'cache_available': True},
            'speed': {'tokens_per_second': 30.0, 'measured': 30.0,
                      'estimated': False, 'status': 'measured',
                      'available': True, 'peak': 42.0, 'series': []},
            'cost': {'primary': {'amount': 0.003, 'currency': 'USD',
                                 'estimated': False, 'label': '实际扣费'},
                     'direct': 0.003, 'actual_available': True,
                     'allowance': 0.002, 'allowance_available': True,
                     'rate': {'usd_per_minute': 0.0018, 'available': True,
                              'estimated': False}, 'series': []},
            'tools': {'total': 4, 'success': 2, 'failed': 2, 'in_flight': 0,
                      'success_rate': 50.0, 'failure_rate': 50.0,
                      'repeat_count': 1, 'repeat_rate': 25.0,
                      'no_effect_count': 2, 'no_effect_rate': 50.0,
                      'no_effect_unknown': 0, 'timeout_count': 0,
                      'timeout_rate': 0.0, 'timeout_unknown': 0,
                      'by_category': [
                          {'key': 'terminal', 'label': 'Terminal / CLI',
                           'count': 2, 'ratio': 50.0},
                          {'key': 'filesystem', 'label': 'Filesystem',
                           'count': 1, 'ratio': 25.0},
                          {'key': 'mcp', 'label': 'MCP', 'count': 1,
                           'ratio': 25.0}],
                      'calls': [
                          {'id': 'f1', 'name': 'Bash', 'category': 'terminal',
                           'category_label': 'Terminal / CLI',
                           'status': 'failed', 'duration': 4.0, 'repeat': False,
                           'no_effect': True, 'timeout': False, 'started': 3.0},
                          {'id': 'f2', 'name': 'mcp__search',
                           'category': 'mcp', 'category_label': 'MCP',
                           'status': 'failed', 'duration': 2.0, 'repeat': True,
                           'no_effect': True, 'timeout': False, 'started': 8.0},
                      ]},
            'health': {'no_progress_seconds': None, 'anomalies': 3,
                       'errors': 3, 'execution_events': 8, 'error_rate': 37.5,
                       'loop_state': 'suspected', 'loop_reason': '重复检索',
                       'stalls': None, 'recoveries': None, 'interruptions': 0,
                       'waiting': None, 'stalled': None},
            'sources': ['persisted run requests'],
        },
        'requests': [],
    }
    store.save(failed)
    cancelled = {
        'id': 'demo-monitor-run-0003', 'batch_id': 'demo', 'agent': 'pi',
        'repeat': 1, 'task_name': '被取消的测试任务', 'status': 'cancelled',
        'created_at': iso_from(now, 8600),
        'started_at': iso_from(now, 8599),
        'ended_at': iso_from(now, 8550),
        'model': {'label': 'Pi', 'request_model': 'deepseek-v4.1-flash'},
        'metrics': {'input_tokens': 200, 'output_tokens': 10,
                    'total_tokens': 210},
    }
    store.save(cancelled)
    return run


def live_fixture():
    now = time.time()
    started = now - 1860.0

    def event(seq, offset, kind, **fields):
        row = {'seq': seq, 'ts': started + offset, 'kind': kind}
        row.update(fields)
        return row

    events = [
        event(1, 12, 'prompt', text='检查实时监控数据接入'),
        event(2, 20, 'reasoning', text='先读取本机 Agent 会话日志'),
        event(3, 26, 'tool_start', tool='Read', detail='live_agents.py',
              status='running'),
        event(4, 28, 'tool_end', tool='Read', detail='live_agents.py',
              status='success', duration=1.8),
        event(5, 44, 'response', text='已接入 Qoder 与 WorkBuddy 的会话日志。'),
        event(6, 60, 'tool_start', tool='Bash', detail='pytest -q',
              status='running'),
        event(7, 67, 'tool_end', tool='Bash', detail='pytest -q',
              status='success', duration=7.2),
        event(8, 95, 'reasoning', text='再核对上下文与工具失败率'),
        event(9, 120, 'error', text='Grep: permission denied'),
        event(10, 138, 'tool_start', tool='Grep', detail='TODO',
              status='running'),
        event(11, 139, 'tool_end', tool='Grep', detail='TODO',
              status='error', duration=1.1),
        event(12, 160, 'response', text='实时面板已显示 Token、工具与健康指标。'),
    ]
    recent = [
        {'id': 't9', 'name': 'Bash', 'detail': 'pytest -q',
         'category': 'terminal', 'start': now - 7, 'end': None,
         'status': 'running', 'chars': 0, 'duration': None},
        {'id': 't8', 'name': 'Edit', 'detail': 'ui_monitor.py',
         'category': 'filesystem', 'start': now - 120, 'end': now - 116,
         'status': 'success', 'chars': 420, 'duration': 4.0},
        {'id': 't7', 'name': 'Read', 'detail': 'live_monitor.py',
         'category': 'filesystem', 'start': now - 150, 'end': now - 148,
         'status': 'success', 'chars': 900, 'duration': 2.0},
    ]
    agent = {
        'id': 'workbuddy:demo-session-0001',
        'agent': 'workbuddy', 'agent_label': 'WorkBuddy', 'edition': '国内版',
        'accent': 'moss', 'session_id': 'demo-session-0001',
        'path': 'C:/demo/projects/demo/demo-session-0001.jsonl',
        'project': 'demo-project', 'cwd': 'D:/demo',
        'title': '实时监控数据接入验证', 'model': 'deepseek-v4.2-preview',
        'effort': 'max', 'context_window': 1000000,
        'running': True, 'status': 'tool', 'status_text': '工具执行中',
        'generating': True, 'generating_seconds': 8.4,
        'age_seconds': 7, 'started_at': started, 'last_event_at': now - 7,
        'activity_seconds': 1853.0,
        'turns': 6, 'prompts': 6, 'tool_calls': 46,
        'tool_errors': 1, 'tool_successes': 44, 'tool_failures': 1,
        'api_errors': 0, 'tool_busy_seconds': 548.8,
        'tool_avg_seconds': 13.4, 'repeat_calls': 2,
        'last_error': 'Grep: permission denied', 'last_tool': 'Bash',
        'tools': {'Bash': 24, 'Read': 8, 'Edit': 6, 'Grep': 5, 'WebSearch': 3},
        'categories': {'terminal': 24, 'filesystem': 19, 'browser': 3},
        'input_tokens': 2841200, 'output_tokens': 154200,
        'cached_tokens': 2560000, 'last_input_tokens': 184000,
        'last_cached_tokens': 168200, 'last_cache_input_tokens': 184000,
        'last_cache_rate': 0.9141, 'avg_cache_rate': 0.901,
        'context_ratio': 0.184, 'output_rate': 3240.0, 'output_tps': 54.0,
        'model_tps': 78.4, 'model_last_tps': 81.2, 'model_peak_tps': 96.0,
        'model_requests': 3, 'model_window_seconds': 180.0,
        'usage_series': [[now - 50 + i * 5, 44 + i * 2] for i in range(10)],
        'credits': 0.42,
        'pending': [{'name': 'Bash', 'detail': 'pytest -q', 'start': now - 7}],
        'recent_tools': recent,
        'events': events,
        'malformed_lines': 0, 'journal_bytes': 4800000,
        'journal': True, 'active': True, 'pid': 4242, 'exe': 'WorkBuddy.exe',
    }
    codex_agent = {
        'id': 'codex:demo-codex-0001',
        'agent': 'codex', 'agent_label': 'Codex', 'edition': '',
        'accent': 'slate', 'session_id': 'demo-codex-0001',
        'path': 'C:/demo/.codex/sessions/2026/11/28/rollout-demo.jsonl',
        'project': 'agent-bench', 'cwd': 'D:/agent-bench',
        'title': '接入全量本机 CLI 与实时模型参数', 'model': 'gpt-6-luna',
        'effort': 'max', 'context_window': 258400,
        'live_params': {
            'provider': 'openai_http', 'protocol': 'OpenAI Responses',
            'sandbox': 'danger-full-access', 'approval': 'never',
            'collaboration_mode': 'default', 'service_tier': 'default',
        },
        'running': True, 'status': 'thinking', 'status_text': '模型生成中',
        'generating': True, 'generating_seconds': 4.2,
        'age_seconds': 3, 'started_at': started + 400, 'last_event_at': now - 3,
        'activity_seconds': 1450.0, 'turns': 9, 'prompts': 9,
        'tool_calls': 31, 'tool_errors': 0, 'tool_successes': 31,
        'tool_failures': 0, 'api_errors': 0, 'tool_busy_seconds': 180.0,
        'tool_avg_seconds': 5.8, 'repeat_calls': 0, 'last_error': '',
        'last_tool': 'exec', 'tools': {'exec': 20, 'read': 11},
        'categories': {'terminal': 20, 'filesystem': 11},
        'input_tokens': 412000, 'output_tokens': 48600,
        'cached_tokens': 290000, 'last_input_tokens': 73400,
        'last_cached_tokens': 64200, 'last_cache_input_tokens': 73400,
        'last_cache_rate': 0.8747, 'avg_cache_rate': 0.7039,
        'context_ratio': 0.284, 'output_rate': 5640.0, 'output_tps': 94.0,
        'model_tps': 94.2, 'model_last_tps': 98.6, 'model_peak_tps': 112.0,
        'model_requests': 5, 'model_window_seconds': 180.0,
        'usage_series': [[now - 40 + i * 5, 180 + i * 10] for i in range(8)],
        'speed_series': [[now - 40 + i * 5, 86.0 + i * 1.8] for i in range(8)],
        'credits': None, 'pending': [], 'recent_tools': [], 'events': [],
        'malformed_lines': 0, 'journal_bytes': 1240000,
        'journal': True, 'active': True, 'pid': 11840, 'exe': 'codex.exe',
    }
    codex_agent_2 = {
        'id': 'codex:demo-codex-0002',
        'agent': 'codex', 'agent_label': 'Codex', 'edition': '',
        'accent': 'slate', 'session_id': 'demo-codex-0002',
        'path': 'C:/demo/.codex/sessions/2026/11/28/rollout-demo-2.jsonl',
        'project': 'phone-ad', 'cwd': 'D:/PhoneAD',
        'title': '模块依赖与单测巡检（会话 2）', 'model': 'gpt-6.2-sol',
        'effort': 'high', 'context_window': 475000,
        'live_params': {
            'provider': 'openai_http', 'protocol': 'OpenAI Responses',
            'sandbox': 'workspace-write', 'approval': 'on-request',
            'collaboration_mode': 'default', 'service_tier': 'default',
        },
        'running': True, 'status': 'waiting', 'status_text': '等待输入',
        'generating': False, 'generating_seconds': None,
        'age_seconds': 28, 'started_at': started + 200, 'last_event_at': now - 28,
        'activity_seconds': 1520.0, 'turns': 11, 'prompts': 11,
        'tool_calls': 22, 'tool_errors': 0, 'tool_successes': 22,
        'tool_failures': 0, 'api_errors': 0, 'tool_busy_seconds': 110.0,
        'tool_avg_seconds': 5.0, 'repeat_calls': 0, 'last_error': '',
        'last_tool': 'read', 'tools': {'read': 14, 'exec': 8},
        'categories': {'filesystem': 14, 'terminal': 8},
        'input_tokens': 890000, 'output_tokens': 31200,
        'cached_tokens': 640000, 'last_input_tokens': 232381,
        'context_ratio': 232381 / 475000.0, 'output_rate': 4344.0, 'output_tps': 72.4,
        'model_tps': 69.8, 'model_last_tps': 72.4, 'model_peak_tps': 88.0,
        'model_requests': 6, 'model_window_seconds': 180.0,
        'usage_series': [[now - 40 + i * 5, 140 + i * 7] for i in range(8)],
        'speed_series': [[now - 40 + i * 5, 64.0 + i * 1.2] for i in range(8)],
        'credits': None, 'pending': [], 'recent_tools': [], 'events': [],
        'malformed_lines': 0, 'journal_bytes': 980000,
        'journal': True, 'active': True, 'pid': 11840, 'exe': 'codex.exe',
    }
    antigravity_agent = {
        'id': 'antigravity:demo-agy-0001',
        'agent': 'antigravity', 'agent_label': 'Antigravity', 'edition': '',
        'accent': 'cobalt', 'session_id': 'demo-agy-0001',
        'path': 'C:/demo/.gemini/antigravity/brain/demo/transcript.jsonl',
        'project': 'agent-bench', 'cwd': 'D:/agent-bench',
        'title': '全量本机 Agent 接入与验收', 'model': 'gemini-4-hydrogen-high',
        'effort': 'high', 'context_window': 1000000,
        'live_params': {
            'provider': 'Google Antigravity', 'protocol': 'Gemini Agent RPC',
            'thinking_mode': 'adaptive', 'auto_exec': 'eager',
        },
        'running': True, 'status': 'thinking', 'status_text': '模型生成中',
        'generating': True, 'generating_seconds': 3.1,
        'age_seconds': 2, 'started_at': started + 900, 'last_event_at': now - 2,
        'activity_seconds': 950.0, 'turns': 5, 'prompts': 5,
        'tool_calls': 18, 'tool_errors': 0, 'tool_successes': 18,
        'tool_failures': 0, 'api_errors': 0, 'tool_busy_seconds': 95.0,
        'tool_avg_seconds': 5.2, 'repeat_calls': 0, 'last_error': '',
        'last_tool': 'edit_file', 'tools': {'edit_file': 10, 'run_command': 8},
        'categories': {'filesystem': 10, 'terminal': 8},
        'input_tokens': 245000, 'output_tokens': 26400,
        'cached_tokens': 120000, 'last_input_tokens': 372000,
        'last_cached_tokens': 330000, 'last_cache_input_tokens': 372000,
        'last_cache_rate': 0.8871, 'avg_cache_rate': 0.4898,
        'context_ratio': 0.372, 'output_rate': 4320.0, 'output_tps': 72.0,
        'model_tps': 74.5, 'model_last_tps': 76.4, 'model_peak_tps': 88.0,
        'model_requests': 4, 'model_window_seconds': 180.0,
        'usage_series': [[now - 35 + i * 5, 140 + i * 12] for i in range(7)],
        'speed_series': [[now - 35 + i * 5, 68.0 + i * 1.4] for i in range(7)],
        'credits': None, 'pending': [], 'recent_tools': [], 'events': [],
        'malformed_lines': 0, 'journal_bytes': 640000,
        'journal': True, 'active': True, 'pid': 24910, 'exe': 'Antigravity.exe',
    }
    antigravity_agent_2 = {
        'id': 'antigravity:demo-agy-0002',
        'agent': 'antigravity', 'agent_label': 'Antigravity', 'edition': '',
        'accent': 'cobalt', 'session_id': 'demo-agy-0002',
        'path': 'C:/demo/.gemini/antigravity/brain/demo2/transcript.jsonl',
        'project': 'weather-ui', 'cwd': 'D:/agent-bench',
        'title': '雪天仪表盘动效回归（会话 2）', 'model': 'gemini-4-neon-high',
        'effort': 'high', 'context_window': 1000000,
        'live_params': {
            'provider': 'Google Antigravity', 'protocol': 'Gemini Agent RPC',
            'thinking_mode': 'adaptive', 'auto_exec': 'eager',
        },
        'running': True, 'status': 'waiting', 'status_text': '等待输入',
        'generating': False, 'generating_seconds': None,
        'age_seconds': 19, 'started_at': started + 700, 'last_event_at': now - 19,
        'activity_seconds': 640.0, 'turns': 4, 'prompts': 4,
        'tool_calls': 12, 'tool_errors': 0, 'tool_successes': 12,
        'tool_failures': 0, 'api_errors': 0, 'tool_busy_seconds': 52.0,
        'tool_avg_seconds': 4.3, 'repeat_calls': 0, 'last_error': '',
        'last_tool': 'read_file', 'tools': {'read_file': 8, 'run_command': 4},
        'categories': {'filesystem': 8, 'terminal': 4},
        'input_tokens': 196000, 'output_tokens': 19200,
        'cached_tokens': 140000, 'last_input_tokens': 142000,
        'context_ratio': 0.142, 'output_rate': 6876.0, 'output_tps': 114.6,
        'model_tps': 108.4, 'model_last_tps': 114.6, 'model_peak_tps': 126.0,
        'model_requests': 4, 'model_window_seconds': 180.0,
        'usage_series': [[now - 35 + i * 5, 160 + i * 14] for i in range(7)],
        'speed_series': [[now - 35 + i * 5, 98.0 + i * 2.5] for i in range(7)],
        'credits': None, 'pending': [], 'recent_tools': [], 'events': [],
        'malformed_lines': 0, 'journal_bytes': 480000,
        'journal': True, 'active': True, 'pid': 24910, 'exe': 'Antigravity.exe',
    }
    qoder_agent = {
        'id': 'qoder:demo-qoder-0001',
        'agent': 'qoder', 'agent_label': 'Qoder', 'edition': '',
        'accent': 'sage', 'session_id': 'demo-qoder-0001',
        'path': 'C:/demo/.qoder/projects/demo/demo-qoder-0001.jsonl',
        'project': 'demo-project', 'cwd': 'D:/demo',
        'title': '桌面控件性能巡检', 'model': 'deepseek-v4.1-flash',
        'effort': 'max', 'context_window': 1000000,
        'live_params': {
            'provider': 'OpenCode Go', 'protocol': 'OpenAI Chat Completions',
            'max_output_tokens': 384000, 'thinking_mode': 'enabled',
        },
        'running': True, 'status': 'waiting', 'status_text': '等待输入',
        'generating': False, 'generating_seconds': None,
        'age_seconds': 24, 'started_at': started + 500, 'last_event_at': now - 24,
        'activity_seconds': 1320.0, 'turns': 4, 'prompts': 4,
        'tool_calls': 12, 'tool_errors': 0, 'tool_successes': 12,
        'tool_failures': 0, 'api_errors': 0, 'tool_busy_seconds': 64.0,
        'tool_avg_seconds': 5.3, 'repeat_calls': 0, 'last_error': '',
        'last_tool': 'Read', 'tools': {'Read': 8, 'Bash': 4},
        'categories': {'filesystem': 8, 'terminal': 4},
        'input_tokens': 168000, 'output_tokens': 19400,
        'cached_tokens': 98000, 'last_input_tokens': 89000,
        'context_ratio': 0.089, 'output_rate': 2880.0, 'output_tps': 48.0,
        'model_tps': 64.2, 'model_last_tps': 66.8, 'model_peak_tps': 79.0,
        'model_requests': 3, 'model_window_seconds': 180.0,
        'usage_series': [[now - 30 + i * 5, 110 + i * 8] for i in range(6)],
        'speed_series': [[now - 30 + i * 5, 60.0 + i * 1.2] for i in range(6)],
        'credits': None, 'pending': [], 'recent_tools': [], 'events': [],
        'malformed_lines': 0, 'journal_bytes': 420000,
        'journal': True, 'active': True, 'pid': 52020, 'exe': 'Qoder.exe',
    }
    dsh_agent = {
        'id': 'dsh:demo-dsh-0001',
        'agent': 'dsh', 'agent_label': 'DeepSeek Harness', 'edition': '',
        'accent': 'harbor', 'session_id': 'demo-dsh-0001',
        'path': 'C:/demo/.dsh/sessions/demo/demo-dsh-0001/session.v4.jsonl.zstd',
        'project': 'harness-audit', 'cwd': 'D:/agent-bench',
        'title': 'DSH 压缩会话流验证', 'model': 'deepseek-v4-flash',
        'effort': 'high', 'context_window': 128000,
        'live_params': {
            'provider': 'deepseek-official', 'protocol': 'DeepSeek Harness',
            'max_output_tokens': 65536, 'sandbox': 'workspace-write',
            'approval': 'ask', 'temperature': 0.2,
        },
        'running': True, 'status': 'waiting', 'status_text': '等待输入',
        'generating': False, 'generating_seconds': None,
        'age_seconds': 40, 'started_at': started + 1100, 'last_event_at': now - 40,
        'activity_seconds': 720.0, 'turns': 3, 'prompts': 3,
        'tool_calls': 9, 'tool_errors': 0, 'tool_successes': 9,
        'tool_failures': 0, 'api_errors': 0, 'tool_busy_seconds': 32.0,
        'tool_avg_seconds': 3.5, 'repeat_calls': 0, 'last_error': '',
        'last_tool': 'read', 'tools': {'read': 9},
        'categories': {'filesystem': 9},
        'input_tokens': 62000, 'output_tokens': 8400,
        'cached_tokens': 31000, 'last_input_tokens': 24500,
        'context_ratio': 0.191, 'output_rate': 2400.0, 'output_tps': 40.0,
        'model_tps': 58.0, 'model_last_tps': 61.5, 'model_peak_tps': 70.0,
        'model_requests': 2, 'model_window_seconds': 180.0,
        'usage_series': [[now - 25 + i * 5, 90 + i * 6] for i in range(5)],
        'speed_series': [[now - 25 + i * 5, 55.0 + i * 1.5] for i in range(5)],
        'credits': None, 'pending': [], 'recent_tools': [], 'events': [],
        'malformed_lines': 0, 'journal_bytes': 96000,
        'journal': True, 'active': True, 'pid': 31204, 'exe': 'DSH Tauri.exe',
    }
    antigravity_ended = {
        'id': 'antigravity:demo-agy-0003',
        'agent': 'antigravity', 'agent_label': 'Antigravity', 'edition': '',
        'accent': 'cobalt', 'session_id': 'demo-agy-0003',
        'path': 'C:/demo/.gemini/antigravity/brain/demo3/transcript.jsonl',
        'project': 'agent-bench', 'cwd': 'D:/agent-bench',
        'title': '主题色板与图标对照（已结束）', 'model': 'gemini-4-hydrogen-high',
        'effort': 'high', 'context_window': 1000000,
        'live_params': {'provider': 'Google Antigravity', 'protocol': 'Gemini Agent RPC'},
        'running': False, 'status': 'ended', 'status_text': '会话已结束',
        'generating': False, 'generating_seconds': None,
        'age_seconds': 780, 'started_at': started - 1200, 'last_event_at': now - 780,
        'activity_seconds': 420.0, 'turns': 3, 'prompts': 3,
        'tool_calls': 8, 'tool_errors': 0, 'tool_successes': 8,
        'tool_failures': 0, 'api_errors': 0, 'tool_busy_seconds': 24.0,
        'tool_avg_seconds': 3.0, 'repeat_calls': 0, 'last_error': '',
        'last_tool': 'read_file', 'tools': {'read_file': 5, 'edit_file': 3},
        'categories': {'filesystem': 8},
        'input_tokens': 84000, 'output_tokens': 9200,
        'cached_tokens': 41000, 'last_input_tokens': 62000,
        'context_ratio': 0.062, 'output_rate': 0.0, 'output_tps': 0.0,
        'model_tps': 78.0, 'model_last_tps': 82.0, 'model_peak_tps': 95.0,
        'model_requests': 3, 'model_window_seconds': 180.0,
        'usage_series': [], 'speed_series': [],
        'credits': None, 'pending': [], 'recent_tools': [], 'events': [],
        'malformed_lines': 0, 'journal_bytes': 180000,
        'journal': True, 'active': False, 'pid': 24910, 'exe': 'Antigravity.exe',
    }
    antigravity_error = {
        'id': 'antigravity:demo-agy-0004',
        'agent': 'antigravity', 'agent_label': 'Antigravity', 'edition': '',
        'accent': 'cobalt', 'session_id': 'demo-agy-0004',
        'path': 'C:/demo/.gemini/antigravity/brain/demo4/transcript.jsonl',
        'project': 'agent-bench', 'cwd': 'D:/agent-bench',
        'title': '上游配额超限异常会话', 'model': 'gemini-4-hydrogen-high',
        'effort': 'high', 'context_window': 1000000,
        'live_params': {'provider': 'Google Antigravity', 'protocol': 'Gemini Agent RPC'},
        'running': True, 'status': 'error', 'status_text': '最近一次调用失败',
        'generating': False, 'generating_seconds': None,
        'age_seconds': 14, 'started_at': started + 300, 'last_event_at': now - 14,
        'activity_seconds': 210.0, 'turns': 2, 'prompts': 2,
        'tool_calls': 6, 'tool_errors': 3, 'tool_successes': 4,
        'tool_failures': 2, 'api_errors': 1, 'tool_busy_seconds': 18.0,
        'tool_avg_seconds': 3.0, 'repeat_calls': 0,
        'last_error': 'HTTP 429 rate limit exceeded',
        'last_tool': 'run_command', 'tools': {'run_command': 4, 'read_file': 2},
        'categories': {'terminal': 4, 'filesystem': 2},
        'input_tokens': 54000, 'output_tokens': 3100,
        'cached_tokens': 12000, 'last_input_tokens': 38000,
        'context_ratio': 0.038, 'output_rate': 0.0, 'output_tps': 0.0,
        'model_tps': 62.0, 'model_last_tps': 58.0, 'model_peak_tps': 72.0,
        'model_requests': 2, 'model_window_seconds': 180.0,
        'usage_series': [], 'speed_series': [],
        'credits': None, 'pending': [], 'recent_tools': [], 'events': [
            event(1, 310, 'prompt', text='排查测试脚本超时问题'),
            event(2, 325, 'error', text='HTTP 429 rate limit exceeded'),
        ],
        'malformed_lines': 0, 'journal_bytes': 92000,
        'journal': True, 'active': False, 'pid': 24910, 'exe': 'Antigravity.exe',
    }
    claude_ended = {
        'id': 'claude:demo-claude-0001',
        'agent': 'claude', 'agent_label': 'Claude CLI', 'edition': '',
        'accent': 'clay', 'session_id': 'demo-claude-0001',
        'path': 'C:/demo/.claude/projects/demo/demo-claude-0001.jsonl',
        'project': 'agent-bench', 'cwd': 'D:/agent-bench',
        'title': '静态代码审计（已结束）', 'model': 'claude-opus-4-1',
        'effort': 'high', 'context_window': 200000,
        'live_params': {'provider': 'anthropic', 'protocol': 'Anthropic Messages'},
        'running': False, 'status': 'ended', 'status_text': '会话已结束',
        'generating': False, 'generating_seconds': None,
        'age_seconds': 960, 'started_at': started - 1500, 'last_event_at': now - 960,
        'activity_seconds': 310.0, 'turns': 4, 'prompts': 4,
        'tool_calls': 7, 'tool_errors': 0, 'tool_successes': 7,
        'tool_failures': 0, 'api_errors': 0, 'tool_busy_seconds': 28.0,
        'tool_avg_seconds': 4.0, 'repeat_calls': 0, 'last_error': '',
        'last_tool': 'Read', 'tools': {'Read': 5, 'Bash': 2},
        'categories': {'filesystem': 5, 'terminal': 2},
        'input_tokens': 72000, 'output_tokens': 6400,
        'cached_tokens': 30000, 'last_input_tokens': 41000,
        'context_ratio': 0.205, 'output_rate': 0.0, 'output_tps': 0.0,
        'model_tps': 54.0, 'model_last_tps': 56.0, 'model_peak_tps': 64.0,
        'model_requests': 4, 'model_window_seconds': 180.0,
        'usage_series': [], 'speed_series': [],
        'credits': None, 'pending': [], 'recent_tools': [], 'events': [],
        'malformed_lines': 0, 'journal_bytes': 115000,
        'journal': True, 'active': False, 'pid': None, 'exe': None,
    }
    sources = [
        {'key': 'codex', 'label': 'Codex', 'edition': '', 'accent': 'slate',
         'kind': 'Desktop + CLI', 'root': 'C:/demo/.codex', 'running': True,
         'pids': [11840], 'main_pid': 11840, 'exe': 'codex.exe', 'session_count': 2,
         'running_sessions': 2, 'last_event_at': now - 3,
         'active_session': 'demo-codex-0001', 'model': 'gpt-6-luna',
         'effort': 'max', 'context_window': 258400, 'status': 'thinking'},
        {'key': 'claude', 'label': 'Claude CLI', 'edition': '', 'accent': 'clay',
         'kind': 'CLI', 'root': 'C:/demo/.claude', 'running': False,
         'pids': [], 'main_pid': None, 'exe': None, 'session_count': 1,
         'running_sessions': 0, 'last_event_at': now - 960,
         'active_session': None, 'model': '—', 'status': 'offline'},
        {'key': 'antigravity', 'label': 'Antigravity', 'edition': '', 'accent': 'cobalt',
         'kind': 'Desktop + Agent', 'root': 'C:/demo/.gemini/antigravity', 'running': True,
         'pids': [24910], 'main_pid': 24910, 'exe': 'Antigravity.exe', 'session_count': 4,
         'running_sessions': 2, 'last_event_at': now - 2,
         'active_session': 'demo-agy-0001', 'model': 'gemini-4-hydrogen-high',
         'effort': 'high', 'context_window': 1000000, 'status': 'thinking'},
        {'key': 'qoder', 'label': 'Qoder', 'edition': '', 'accent': 'sage',
         'kind': 'Desktop + CLI', 'root': 'C:/demo/.qoder', 'running': True,
         'pids': [52020], 'main_pid': 52020, 'exe': 'Qoder.exe', 'session_count': 1,
         'running_sessions': 1, 'last_event_at': now - 24,
         'active_session': 'demo-qoder-0001', 'model': 'deepseek-v4.1-flash',
         'effort': 'max', 'context_window': 1000000, 'status': 'waiting'},
        {'key': 'codebuddy', 'label': 'CodeBuddy', 'edition': '', 'accent': 'moss',
         'kind': 'CLI', 'root': 'C:/demo/.codebuddy', 'running': False,
         'pids': [], 'main_pid': None, 'exe': None, 'session_count': 0,
         'running_sessions': 0, 'last_event_at': None,
         'active_session': None, 'model': '—', 'status': 'offline'},
        {'key': 'workbuddy', 'label': 'WorkBuddy', 'edition': '国内版',
         'accent': 'moss', 'kind': 'Desktop', 'root': 'C:/demo/.workbuddy',
         'running': True, 'pids': [200, 201], 'main_pid': 200,
         'exe': 'WorkBuddy.exe', 'session_count': 1, 'running_sessions': 1,
         'last_event_at': now - 7, 'active_session': 'demo-session-0001',
         'model': 'deepseek-v4.2-preview', 'effort': 'max',
         'context_window': 1000000, 'status': 'tool'},
        {'key': 'workbuddy-ai', 'label': 'WorkBuddy AI', 'edition': '国际版',
         'accent': 'teal', 'kind': 'Desktop', 'root': 'C:/demo/.workbuddy-ai',
         'running': False, 'pids': [], 'main_pid': None, 'exe': None,
         'session_count': 0, 'running_sessions': 0, 'last_event_at': None,
         'active_session': None, 'model': '—', 'status': 'offline'},
        {'key': 'pi', 'label': 'Pi Desktop', 'edition': '', 'accent': 'ochre',
         'kind': 'Desktop + CLI', 'root': 'C:/demo/.pi', 'running': False,
         'pids': [], 'main_pid': None, 'exe': None, 'session_count': 0,
         'running_sessions': 0, 'last_event_at': None,
         'active_session': None, 'model': '—', 'status': 'offline'},
        {'key': 'opencode', 'label': 'OpenCode', 'edition': '', 'accent': 'plum',
         'kind': 'Desktop + CLI', 'root': 'C:/demo/.local/share/opencode', 'running': False,
         'pids': [], 'main_pid': None, 'exe': None, 'session_count': 0,
         'running_sessions': 0, 'last_event_at': None,
         'active_session': None, 'model': '—', 'status': 'offline'},
        {'key': 'dsh', 'label': 'DeepSeek Harness', 'edition': '', 'accent': 'harbor',
         'kind': 'Desktop + CLI', 'root': 'C:/demo/.dsh', 'running': True,
         'pids': [31204], 'main_pid': 31204, 'exe': 'DSH Tauri.exe',
         'session_count': 1, 'running_sessions': 1, 'last_event_at': now - 40,
         'active_session': 'demo-dsh-0001', 'model': 'deepseek-v4-flash',
         'effort': 'high', 'context_window': 128000, 'status': 'waiting'},
        {'key': 'zcode', 'label': 'ZCode', 'edition': '', 'accent': 'umber',
         'kind': 'Desktop + CLI', 'root': 'C:/demo/.zcode', 'running': False,
         'pids': [], 'main_pid': None, 'exe': None, 'session_count': 0,
         'running_sessions': 0, 'last_event_at': None,
         'active_session': None, 'model': '—', 'status': 'offline'},
        {'key': 'trae-cn', 'label': 'Trae CN', 'edition': '', 'accent': 'pine',
         'kind': 'Desktop + CLI', 'root': 'C:/demo/.trae-cn', 'running': True,
         'pids': [41920], 'main_pid': 41920, 'exe': 'Trae CN.exe',
         'session_count': 0, 'running_sessions': 0, 'last_event_at': None,
         'active_session': None, 'model': '—', 'status': 'idle'},
        {'key': 'ollama', 'label': 'Ollama', 'edition': '', 'accent': 'ash',
         'kind': 'Local CLI', 'root': 'C:/demo/.ollama', 'running': False,
         'pids': [], 'main_pid': None, 'exe': None, 'session_count': 0,
         'running_sessions': 0, 'last_event_at': None,
         'active_session': None, 'model': '—', 'status': 'offline'},
    ]
    all_agents = [agent, codex_agent, codex_agent_2, antigravity_agent, antigravity_agent_2, antigravity_ended, antigravity_error, claude_ended, qoder_agent, dsh_agent]
    return {
        'generated_at': now, 'scan_seconds': 0.08,
        'sources': sources, 'agents': all_agents, 'events': list(reversed(events)),
        'totals': {
            'sources': len(sources),
            'running': sum(1 for s in sources if s['running']),
            'agents': len(all_agents),
            'live_agents': sum(1 for a in all_agents if a['running']),
            'tool_calls': sum(a['tool_calls'] for a in all_agents),
            'output_tokens': sum(a['output_tokens'] for a in all_agents),
        },
        'error': '',
    }


def models_fixture():
    """Synthetic default configuration snapshots for all 13 local agents & CLIs."""
    stamp = iso_from(time.time(), 15)
    base_skills = [
        {'name': 'mainland-mirror-download', 'present': True, 'global_rule': True},
        {'name': 'tool-recovery-first', 'present': True, 'global_rule': True},
    ]
    caps_full = {'tools': True, 'reasoning': True, 'structured_output': True}

    def row(agent, label, kind, ver, model, provider, protocol, ctx, out, eff,
            source, *, thinking=None, params=None, caps=caps_full, skills=base_skills):
        return {
            'agent': agent, 'label': label, 'kind': kind, 'installed': True,
            'cli_version': ver, 'config_source': source, 'provider': provider,
            'protocol': protocol, 'selected_model': model, 'request_model': model,
            'default_model': model, 'active_model': model,
            'context_window': ctx, 'max_output_tokens': out,
            'reasoning_effort': eff, 'thinking_mode': thinking,
            'runtime_params': dict(params or {}), 'capabilities': caps,
            'skills': list(skills), 'captured_at': stamp,
            'runtime_active': False, 'runtime_state': 'stopped',
            'runtime_status_text': '未运行 · 默认模型', 'model_source': 'default',
        }

    return {
        'codex': row('codex', 'Codex', 'Desktop + CLI', 'codex-cli 0.163.0',
                     'gpt-6.2-sol', 'openai_http', 'OpenAI Responses',
                     475000, 128000, 'high', '~/.codex/config.toml',
                     thinking='adaptive', params={'service_tier': 'default', 'approval': 'never'}),
        'claude': row('claude', 'Claude CLI', 'CLI', '2.1.325 (Claude Code)',
                      'deepseek-v4.1-flash', 'OpenCode Go', 'Anthropic Messages',
                      1000000, 64000, 'max', '~/.claude/settings.json',
                      thinking='always', params={'speed': 'standard'}),
        'antigravity': row('antigravity', 'Antigravity', 'Desktop + Agent', '44.9.1',
                           'gemini-4-neon-high', 'Google Antigravity', 'Gemini Agent RPC',
                           1000000, 65536, 'high', '~/.gemini/config/config.json',
                           thinking='adaptive', params={'auto_exec': 'eager'}),
        'qoder': row('qoder', 'Qoder', 'Desktop + CLI', 'Desktop 0.5.21',
                     'deepseek-v4.1-flash', 'OpenCode Go', 'OpenAI Chat Completions',
                     1000000, 384000, 'max', '~/.qoder/settings.json',
                     thinking='enabled'),
        'codebuddy': row('codebuddy', 'CodeBuddy', 'CLI', '2.184.0',
                         'deepseek-v4.1-flash', 'OpenCode Go', 'OpenAI Chat Completions',
                         1000000, 384000, 'max', '~/.codebuddy/models.json',
                         thinking='enabled'),
        'workbuddy': row('workbuddy', 'WorkBuddy', 'Desktop', '5.11.3',
                         'deepseek-v4.1-flash', 'WorkBuddy 云端', 'OpenAI Chat Completions',
                         1000000, 384000, 'max', '~/.workbuddy/models.json',
                         thinking='enabled'),
        'workbuddy-ai': row('workbuddy-ai', 'WorkBuddy AI', 'Desktop', '5.11.7',
                            'deepseek-v4.1-flash', 'WorkBuddy AI Cloud', 'WorkBuddy Cloud',
                            256000, 64000, 'high', '~/.workbuddy-ai/settings.json',
                            thinking='enabled'),
        'pi': row('pi', 'Pi', 'Desktop + CLI', '1.5.2',
                  'deepseek-v4.1-flash', 'OpenCode Go', 'openai-completions',
                  1000000, 384000, 'max', '~/.pi/agent/models.json',
                  thinking='enabled', params={'temperature': 0.2, 'top_p': 0.95}),
        'opencode': row('opencode', 'OpenCode', 'Desktop + CLI', '2.2.7',
                        'deepseek-v4.1-flash', 'OpenCode Go', 'OpenCode Agent SDK',
                        1000000, 384000, 'max', '~/.local/share/opencode/opencode.db',
                        thinking='enabled', params={'agent_mode': 'build'}),
        'dsh': row('dsh', 'DeepSeek Harness', 'Desktop + CLI', '0.34.0',
                   'deepseek-v4-flash', 'deepseek-official', 'DeepSeek Harness',
                   128000, 65536, 'high', '~/.dsh/settings.yaml.imported',
                   thinking='enabled', params={'sandbox': 'workspace-write', 'approval': 'ask'}),
        'zcode': row('zcode', 'ZCode', 'Desktop + CLI', '3.18.2',
                     'GLM-5.3', 'account:zai-individual-coding-plan', 'ZCode Agent API',
                     200000, 64000, 'high', '~/.zcode/v2/provider_config.json',
                     thinking='enabled'),
        'trae-cn': row('trae-cn', 'Trae CN', 'Desktop + CLI', '3.4.24',
                       'Trae Auto', 'Trae CN Cloud', 'Trae IDE Agent',
                       200000, 32000, 'auto', '~/AppData/Roaming/Trae CN/User/settings.json',
                       params={'channel': 'stable'}),
        'ollama': row('ollama', 'Ollama', 'Local CLI', '0.40.16',
                      'qwen3-coder:latest', 'Ollama Local', 'Ollama REST / OpenAI',
                      131072, 16384, 'none', '~/.ollama/models/manifests',
                      params={'local_models': 0}, caps={'tools': True, 'reasoning': False}),
    }


class FakeLiveService:
    """Snapshot-only service so the smoke test never reads real agent dirs."""

    def __init__(self, snapshot):
        self._snapshot = snapshot
        self._scan_seq = 1

    def snapshot(self):
        return {**self._snapshot, 'scan_seq': self._scan_seq,
                'generated_at': self._snapshot.get('generated_at') or time.time()}

    def refresh_once(self):
        self._scan_seq += 1
        return None

    def start(self):
        return None

    def stop(self):
        return None

    def tool_calls(self, agent_id, category=None, limit=200):
        calls = []
        for call in self._snapshot['agents'][0]['recent_tools']:
            if category and call.get('category') != category:
                continue
            calls.append({
                'started': (call.get('start') or 0) - self._snapshot['agents'][0]['started_at'],
                'name': call['name'],
                'category': call['category'],
                'category_label': call['category'],
                'status': ('failed' if call['status'] == 'error' else
                           'completed' if call['status'] == 'success' else
                           'running'),
                'duration': call.get('duration'), 'repeat': False,
                'no_effect': None, 'timeout': False,
            })
        return calls



def _capture_window(app, path):
    """Render the Tk toplevel with PrintWindow; independent of z-order."""
    import ctypes
    from ctypes import wintypes
    from PIL import Image
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    hwnd = int(app.winfo_id())
    parent = user32.GetParent(ctypes.c_void_p(hwnd))
    if parent:
        hwnd = parent
    rect = wintypes.RECT()
    user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(rect))
    width = rect.right - rect.left
    height = rect.bottom - rect.top
    if width <= 0 or height <= 0:
        raise RuntimeError('bad window rect')
    hdc = user32.GetWindowDC(ctypes.c_void_p(hwnd))
    mem = gdi32.CreateCompatibleDC(hdc)
    bmp = gdi32.CreateCompatibleBitmap(hdc, width, height)
    old = gdi32.SelectObject(mem, bmp)
    try:
        if not user32.PrintWindow(ctypes.c_void_p(hwnd), mem, 2):
            gdi32.BitBlt(mem, 0, 0, width, height, hdc, 0, 0, 0x00CC0020)

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [('biSize', wintypes.DWORD), ('biWidth', wintypes.LONG),
                        ('biHeight', wintypes.LONG), ('biPlanes', wintypes.WORD),
                        ('biBitCount', wintypes.WORD),
                        ('biCompression', wintypes.DWORD),
                        ('biSizeImage', wintypes.DWORD),
                        ('biXPelsPerMeter', wintypes.LONG),
                        ('biYPelsPerMeter', wintypes.LONG),
                        ('biClrUsed', wintypes.DWORD),
                        ('biClrImportant', wintypes.DWORD)]

        class BITMAPINFO(ctypes.Structure):
            _fields_ = [('bmiHeader', BITMAPINFOHEADER),
                        ('bmiColors', wintypes.DWORD * 3)]

        info = BITMAPINFO()
        info.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        info.bmiHeader.biWidth = width
        info.bmiHeader.biHeight = -height
        info.bmiHeader.biPlanes = 1
        info.bmiHeader.biBitCount = 32
        info.bmiHeader.biCompression = 0
        size = width * height * 4
        buf = ctypes.create_string_buffer(size)
        gdi32.GetDIBits(mem, bmp, 0, height, buf, ctypes.byref(info), 0)
        image = Image.frombuffer('RGBA', (width, height), buf.raw,
                                 'raw', 'BGRA', 0, 1).convert('RGB')
        image.save(path)
    finally:
        gdi32.SelectObject(mem, old)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mem)
        user32.ReleaseDC(ctypes.c_void_p(hwnd), hdc)


def main():
    # WebView2 also imports the fixture builders on embedded Python (without Tk).
    import tkinter as tk

    screenshot = '--no-screenshot' not in sys.argv
    run = build_fixture()
    from app import BenchApp

    app = BenchApp(preview=True, smoke=False)
    real_live = getattr(app, 'live_service', None)
    if real_live is not None:
        real_live.stop()
    fake_live = FakeLiveService(live_fixture())
    app.live_service = fake_live
    app.models = models_fixture()
    app.render_models(app.models)
    try:
        app.attributes('-topmost', True)
        app.lift()
        app.focus_force()
    except tk.TclError:
        pass
    page = app.agent_page
    legacy = app.monitor_page
    shots = []
    failures = []
    assert app.current_page_key() == 'agent'
    app.select_page('monitor')

    def assert_page(label):
        canvas = page.overview
        assert canvas.winfo_exists(), f'{label}: overview scene missing'
        assert not canvas.winfo_children(), (
            f'{label}: overview still owns native children')
        rows = page.tree.get_children()
        assert rows, f'{label}: task table is empty'
        counts = [page.tree.set(row, 'task') for row in rows]
        assert all(counts), f'{label}: task cells are blank'
        assert page.count_var.get(), f'{label}: count label is empty'
        if page._drawer_open:
            assert page.drawer.visible, f'{label}: drawer not visible'
            assert page.drawer.scene.detail, f'{label}: drawer has no detail'
            texts = [page.drawer.scene.itemcget(item, 'text')
                     for item in page.drawer.scene.find_all()
                     if page.drawer.scene.type(item) == 'text']
            assert any('任务详情' not in str(text) for text in texts), (
                f'{label}: drawer rendered no text')
        assert page.scroller._region[2] == page.scroller.canvas.winfo_width(), label
        assert page.scroller.canvas.xview() == (0.0, 1.0)
        if page.tree.xview()[1] < .999:
            assert page.hbar.winfo_ismapped()
        if page._drawer_open and page.winfo_width() / page.scale >= 1100:
            assert page.main.winfo_x() + page.main.winfo_width() < page.drawer.winfo_x(), (
                label, 'desktop drawer covers overview')

    def assert_legacy(label):
        canvas = legacy._scroll.canvas
        assert canvas.winfo_width() > 1, f'{label}: live monitor not laid out'
        scene = legacy.live_panel if legacy._mode == 'live' else legacy.run_scene
        assert not scene.winfo_children(), (
            f'{label}: live scene still owns native children')

    def grab(name):
        try:
            key = app.current_page_key()
            if key == 'agent':
                assert_page(name)
            elif key == 'monitor':
                assert_legacy(name)
        except AssertionError as error:
            print('ASSERT_FAILED', error)
            raise
        if not screenshot:
            return
        try:
            for widget in app.winfo_children():
                if isinstance(widget, tk.Toplevel):
                    try:
                        widget.destroy()
                    except tk.TclError:
                        pass
            app.focus_set()
            app.update_idletasks()
            app.update()
            path = TEMP / name
            _capture_window(app, str(path))
            shots.append(str(path))
        except Exception as error:
            print('SCREENSHOT_FAILED', error)

    def select_first():
        rows = page.tree.get_children()
        if rows:
            page.tree.selection_set(rows[0])
            page.open_detail()

    def click_second():
        key = page.tree.get_children()[1]
        old_filters = (page._scope, page._range, page._search, page._status)
        x, y, w, h = page.tree.bbox(key)
        page.tree.event_generate('<ButtonPress-1>', x=x + 8, y=y + h // 2)
        page.tree.event_generate('<ButtonRelease-1>', x=x + 8, y=y + h // 2)
        assert page.drawer.scene.detail['run_id'] == key.removeprefix('run:')
        assert old_filters == (page._scope, page._range, page._search, page._status)

    def verify_scope_and_queries():
        def choose(key):
            assert key in dict(page.scope_rail.options)
            page.scope_rail.invoke(key)
        choose('agent:qoder')
        assert len(page._base_rows) == page.overview.view['task_count'] == 1
        assert all(row['agent'] == 'qoder' for row in page._base_rows)
        row = page._base_rows[0]
        page.search_var.set(row['id'])
        page._search_now()
        assert page.tree.get_children() == (row['key'],)
        page.search_var.set('nonexistent')
        page._search_now()
        assert not page.tree.get_children()
        page.search_var.set('')
        page._search_now()
        choose('all')
        page._sort_by('tps')
        values = [page.tree.set(key, 'tps') for key in page.tree.get_children()]
        assert values[0] != '—' and values[-1] == '—', values
        page._sort_by('updated')

    def verify_pagination():
        current = page._base_rows
        try:
            basis = current[0]
            page._base_rows = [{**basis, 'key': f'fixture:{i}', 'id': f'{i:04d}'}
                               for i in range(4 * page.PAGE_SIZE + 1)]
            page._apply_filters()
            assert len(page.tree.get_children()) == page.PAGE_SIZE
            assert page._page_count == 5
            page._change_page(4)
            assert len(page.tree.get_children()) == 1
        finally:
            page._base_rows = current
            page._pagination = 0
            page.refresh(force=True)

    def verify_live():
        nonlocal run
        class Active:
            def is_alive(self):
                return True
        test_run = dict(run, id='smoke-live-run', status='running', ended_at=None)
        real = app.runner.live_snapshot
        live_tps = 26.0
        def sample(run_id):
            if run_id != test_run['id']:
                return None
            return {'run_id': run_id, 'agent': test_run['agent'],
                    'status': 'running', 'live': True, 'elapsed_seconds': 14,
                    'speed': {'tokens_per_second': live_tps, 'available': True,
                              'estimated': True, 'series': [(12, 21), (14, live_tps)]}}
        try:
            app.runner.thread = Active()
            app.runner.live_snapshot = sample
            app.apply_run_event(test_run)
            page.refresh(force=True)
            assert page.overview.view['live_run_id'] == test_run['id']
            page.open_detail(test_run['id'])
            assert not page.drawer.scene.detail['finished']
            assert page.drawer.scene.detail['metrics']['speed']['tokens_per_second'] == 26.0
            live_tps = 40.0
            app._monitor_run_sample = None
            page.refresh()
            assert page.drawer.scene.detail['metrics']['speed']['tokens_per_second'] == 40.0
            app.apply_run_event(dict(test_run, status='completed'))
            page.note_run_event(test_run['id'])
            page.refresh(force=True)
            assert page.drawer.scene.detail['finished']
            assert page.overview.view['live_run_id'] is None
        finally:
            app.runner.thread = None
            app.runner.live_snapshot = real
            app._monitor_run_sample = None
            page.close_drawer(restore_focus=False)
            app.refresh_runs(reload=True)

    def desktop_scope():
        page.scope_rail.invoke('desktop:workbuddy')

    def close_drawer():
        page.close_drawer()

    def narrow():
        app.geometry('1180x760')

    def wide():
        app.geometry('1480x920')

    steps = [
        (900, lambda: grab('monitor-live.png')),
        (300, lambda: app.select_page('agent')),
        (400, lambda: grab('agent-monitor.png')),
        (300, select_first),
        (500, lambda: grab('agent-monitor-detail.png')),
        (250, lambda: page.drawer.page.canvas.yview_moveto(0.42)),
        (350, lambda: grab('agent-monitor-detail-timeline.png')),
        (250, lambda: page.drawer.page.canvas.yview_moveto(1.0)),
        (350, lambda: grab('agent-monitor-detail-bottom.png')),
        (250, lambda: page.drawer.page.canvas.yview_moveto(0.0)),
        (350, click_second),
        (250, close_drawer),
        (300, verify_scope_and_queries),
        (300, verify_pagination),
        (400, verify_live),
        (300, lambda: page._set_range('1h')),
        (350, lambda: grab('agent-monitor-range.png')),
        (300, lambda: page._set_range('24h')),
        (300, desktop_scope),
        (400, select_first),
        (500, lambda: grab('agent-monitor-desktop.png')),
        (300, narrow),
        (500, lambda: grab('agent-monitor-narrow.png')),
        (350, lambda: app.geometry('760x650')),
        (500, lambda: grab('agent-monitor-overlay-760.png')),
        (250, lambda: page._on_escape()),
        (450, lambda: page.scroller.canvas.yview_moveto(1)),
        (350, lambda: grab('agent-monitor-table-760.png')),
        (300, wide),
        (350, lambda: page._on_escape()),
        (300, lambda: app.select_page('models')),
        (400, lambda: grab('models.png')),
        (300, lambda: app.select_page('collab')),
        (400, lambda: grab('collab.png')),
        (300, lambda: app.select_page('personalize')),
        (400, lambda: grab('personalize.png')),
    ]

    def run_step(index=0):
        if index >= len(steps):
            app.close()
            return
        delay, action = steps[index]

        def execute():
            try:
                action()
            except Exception as error:
                failures.append(error)
                app.after(0, app.close)
            else:
                app.after(40, lambda: run_step(index + 1))

        app.after(delay, execute)

    run_step()
    app.mainloop()
    print('FIXTURE', TEMP)
    for path in shots:
        print('SCREENSHOT', path)
    if failures:
        raise failures[0]
    print('UI_SMOKE_OK')


if __name__ == '__main__':
    main()
