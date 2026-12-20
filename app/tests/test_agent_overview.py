"""Aggregation tests for the unified Agent Monitor (fixtures only)."""
from __future__ import annotations

import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path

import agent_overview as AO


def iso(seconds_ago, now):
    return (dt.datetime.fromtimestamp(now - seconds_ago)
            .astimezone().isoformat(timespec='seconds'))


def make_run(run_id, agent, status, now, seconds_ago=60, **extra):
    run = {
        'id': run_id, 'agent': agent, 'status': status,
        'task_name': '任务 ' + run_id,
        'created_at': iso(seconds_ago, now),
        'started_at': iso(seconds_ago - 1, now),
        'ended_at': (iso(seconds_ago - 20, now)
                     if status not in AO.ACTIVE_STATUSES else None),
        'elapsed_seconds': 20.0,
    }
    run.update(extra)
    return run


def make_summary(run, *, first=None, model=None, tool=None, elapsed=100.0,
                 tools=None, health=None, tokens=None, cost=None, speed=None,
                 requests=None, live=False, status=None):
    return {
        'run_id': run['id'], 'agent': run['agent'], 'live': live,
        'status': status or run['status'],
        'elapsed_seconds': elapsed,
        'first_response': ({'seconds': first, 'kind': 'tool_call'}
                           if first is not None else None),
        'time': {
            'elapsed_seconds': elapsed,
            'model_wait_seconds': model[0] if model else None,
            'observed_model_wait_seconds': model[0] if model else None,
            'model_wait_ratio': (model[0] / model[1] * 100.0) if model else None,
            'model_available': bool(model),
            'tool_seconds': tool[0] if tool else None,
            'tool_ratio': (tool[0] / tool[1] * 100.0) if tool else None,
            'tool_available': bool(tool),
            'overlap_seconds': 0.0,
        },
        'tools': tools or {
            'total': 0, 'success': 0, 'failed': 0, 'in_flight': 0,
            'repeat_count': 0, 'no_effect_count': 0,
            'no_effect_rate': None, 'timeout_rate': None,
            'success_rate': None, 'failure_rate': None,
            'repeat_rate': None, 'by_category': [],
        },
        'health': health or {
            'anomalies': 0, 'errors': 0, 'execution_events': 0,
            'error_rate': None, 'stalls': None, 'recoveries': None,
            'interruptions': None, 'loop_state': 'normal',
            'no_progress_seconds': None,
        },
        'tokens': tokens or {'output': 100, 'input': 1000},
        'cost': cost or {'primary': None, 'rate': {'available': False}},
        'speed': speed or {'tokens_per_second': None, 'available': False,
                           'estimated': False, 'series': []},
        'requests': requests or [],
    }


class OverviewTests(unittest.TestCase):
    def setUp(self):
        self.now = 1_800_000_000.0
        self.runs = [make_run('a', 'codebuddy', 'completed', self.now),
                     make_run('b', 'qoder', 'completed', self.now, 120)]

    def test_time_ratios_are_weighted_not_averaged(self):
        summaries = {
            'a': make_summary(self.runs[0], model=(10.0, 100.0),
                              tool=(5.0, 100.0), elapsed=100.0),
            'b': make_summary(self.runs[1], model=(60.0, 300.0),
                              tool=(30.0, 300.0), elapsed=300.0),
        }
        view = AO.build_overview(self.runs, lambda run: summaries.get(run['id']), 'all', self.now)
        # 70 / 400 = 17.5 %, not the mean of 10 % and 20 %.
        self.assertAlmostEqual(view['time']['model_ratio'], 17.5, places=4)
        self.assertAlmostEqual(view['time']['tool_ratio'], 8.75, places=4)
        self.assertEqual(view['time']['model_runs'], 2)

    def test_missing_time_intervals_stay_unavailable(self):
        summaries = {
            'a': make_summary(self.runs[0]),
            'b': make_summary(self.runs[1]),
        }
        view = AO.build_overview(self.runs, lambda run: summaries.get(run['id']), 'all', self.now)
        self.assertIsNone(view['time']['model_ratio'])
        self.assertFalse(view['time']['model_available'])
        self.assertIsNone(view['first_response']['median'])

    def test_first_response_median_and_series(self):
        runs = [make_run(f'r{i}', 'pi', 'completed', self.now, 300 + i)
                for i in range(3)]
        summaries = {
            f'r{i}': make_summary(run, first=value)
            for i, (run, value) in enumerate(zip(runs, (1.0, 2.0, 100.0)))
        }
        view = AO.build_overview(runs, lambda run: summaries.get(run['id']), 'all', self.now)
        self.assertEqual(view['first_response']['median'], 2.0)
        self.assertEqual(view['first_response']['count'], 3)
        self.assertEqual(len(view['first_response']['series']), 3)

    def test_tool_rates_are_count_weighted(self):
        summaries = {
            'a': make_summary(self.runs[0], tools={
                'total': 10, 'success': 9, 'failed': 1, 'in_flight': 0,
                'repeat_count': 2, 'no_effect_count': 1,
                'no_effect_rate': 10.0, 'timeout_rate': 0.0,
            }),
            'b': make_summary(self.runs[1], tools={
                'total': 2, 'success': 0, 'failed': 2, 'in_flight': 0,
                'repeat_count': 0, 'no_effect_count': 0,
                'no_effect_rate': 0.0, 'timeout_rate': 0.0,
            }),
        }
        view = AO.build_overview(self.runs, lambda run: summaries.get(run['id']), 'all', self.now)
        tools = view['tools']
        self.assertEqual(tools['total'], 12)
        self.assertAlmostEqual(tools['success_rate'], 9 / 12 * 100.0)
        self.assertAlmostEqual(tools['failure_rate'], 3 / 12 * 100.0)
        self.assertAlmostEqual(tools['repeat_rate'], 2 / 12 * 100.0)
        # 1/12 vs 0/2 -> 8.33 %, not the mean of the two task percentages.
        self.assertAlmostEqual(tools['no_effect_rate'], 1 / 12 * 100.0)

    def test_unmeasured_tool_rates_are_not_zero(self):
        summaries = {
            'a': make_summary(self.runs[0], tools={
                'total': 4, 'success': 2, 'failed': 1, 'in_flight': 1,
                'repeat_count': 0, 'no_effect_count': 0,
                'no_effect_rate': None, 'timeout_rate': None,
            }),
        }
        view = AO.build_overview(self.runs[:1], lambda run: summaries.get(run['id']), 'all', self.now)
        self.assertIsNone(view['tools']['no_effect_rate'])
        self.assertIsNone(view['tools']['timeout_rate'])
        self.assertEqual(view['tools']['no_effect_unknown'], 4)

    def test_status_groups_and_window(self):
        recent = make_run('recent', 'pi', 'completed', self.now, 60)
        old = make_run('old', 'pi', 'completed', self.now, 3 * 86400)
        active = make_run('active', 'pi', 'running', self.now, 10 * 86400)
        runs = [recent, old, active]
        summaries = {run['id']: make_summary(run) for run in runs}
        view = AO.build_overview(runs, lambda run: summaries.get(run['id']), '1h', self.now)
        self.assertEqual(view['task_count'], 2)  # recent + always-active
        self.assertEqual(view['status_counts']['running'], 1)
        view_all = AO.build_overview(runs, lambda run: summaries.get(run['id']), 'all', self.now)
        self.assertEqual(view_all['task_count'], 3)
        self.assertEqual(view_all['status_counts']['completed'], 2)

    def test_cost_rate_uses_total_cost_over_total_time(self):
        cost_a = {'primary': {'amount': 0.02, 'currency': 'USD',
                              'estimated': False, 'label': '实际扣费'},
                  'direct': 0.02, 'actual_available': True}
        cost_b = {'primary': {'amount': 0.06, 'currency': 'USD',
                              'estimated': False, 'label': '实际扣费'},
                  'direct': 0.06, 'actual_available': True}
        summaries = {
            'a': make_summary(self.runs[0], cost=cost_a, elapsed=60.0),
            'b': make_summary(self.runs[1], cost=cost_b, elapsed=180.0),
        }
        view = AO.build_overview(self.runs, lambda run: summaries.get(run['id']), 'all', self.now)
        self.assertAlmostEqual(view['cost']['usd_per_minute'],
                               0.08 / 240.0 * 60.0, places=6)
        self.assertAlmostEqual(view['cost']['total'], 0.08, places=6)

    def test_token_speed_uses_real_generation_windows(self):
        requests = [
            {'duration_seconds': 11.0,
             'first_token_seconds_from_cli_start': 105.0, 'request_offset_seconds': 100.0,
             'usage': {'prompt_tokens': 100, 'completion_tokens': 60}},
            {'duration_seconds': 4.0,
             'first_token_seconds_from_request_start': 2.0,
             'usage': {'prompt_tokens': 100, 'completion_tokens': 40}},
            # Buffered response: no first-token split -> skipped, not a burst.
            {'duration_seconds': 8.0, 'first_token_seconds_from_cli_start': None,
             'usage': {'prompt_tokens': 100, 'completion_tokens': 500}},
        ]
        measured = AO.request_speed(requests)
        self.assertEqual(measured['requests'], 2)
        self.assertAlmostEqual(measured['rate'], 100.0 / 8.0)
        self.runs[0]['requests'] = requests
        summaries = {'a': make_summary(self.runs[0])}
        view = AO.build_overview(self.runs[:1], lambda run: summaries.get(run['id']), 'all', self.now)
        self.assertAlmostEqual(view['speed']['tokens_per_second'], 12.5,
                               places=4)

    def test_cli_relative_first_token_is_not_a_request_duration(self):
        record = {'duration_seconds': 11.0, 'first_token_seconds_from_cli_start': 2.0,
                  'usage': {'prompt_tokens': 10, 'completion_tokens': 24}}
        self.assertIsNone(AO.request_speed([record])['rate'])
        record.update(first_token_seconds_from_request_start=3.0)
        self.assertEqual(AO.request_speed([record])['rate'], 3.0)

    def test_legacy_model_occupancy_is_not_labeled_as_wait(self):
        run = self.runs[0]
        summary = make_summary(run, model=(70.0, 100.0), tool=(15.0, 100.0))
        summary['version'] = 1
        summary['time'].pop('observed_model_wait_seconds')
        view = AO.build_overview([run], lambda _run: summary, 'all', self.now)
        self.assertIsNone(view['time']['model_ratio'])
        self.assertEqual(view['time']['tool_ratio'], 15.0)
        run['requests'] = [
            {'request_offset_seconds': 2.0, 'duration_seconds': 20.0,
             'first_token_seconds_from_request_start': 3.0},
            {'request_offset_seconds': 4.0, 'duration_seconds': 10.0,
             'first_token_seconds_from_request_start': 7.0},
        ]
        view = AO.build_overview([run], lambda _run: summary, 'all', self.now)
        self.assertEqual(view['time']['model_seconds'], 9.0)
        self.assertEqual(view['time']['model_ratio'], 9.0)

    def test_tool_rates_exclude_unknowns_and_keep_interruptions_separate(self):
        tools = {'total': 5, 'success': 2, 'failed': 1, 'in_flight': 2,
                 'interrupted': 1, 'repeat_count': 2, 'no_effect_count': 1,
                 'no_effect_known': 2, 'timeout_count': 1, 'timeout_known': 4}
        summary = make_summary(self.runs[0], tools=tools)
        view = AO.build_overview(self.runs[:1], lambda _run: summary, 'all', self.now)['tools']
        self.assertEqual(view['in_flight'], 0)
        self.assertEqual(view['interrupted'], 1)
        self.assertEqual(view['unknown'], 1)
        self.assertEqual(view['no_effect_rate'], 50.0)
        self.assertEqual(view['timeout_rate'], 25.0)
        self.assertEqual(view['success_rate'], 40.0)

    def test_cost_does_not_blend_unpriced_time_or_allowance(self):
        costs = [{'primary': {'amount': 9.0, 'kind': 'allowance', 'currency': 'USD'}},
                 {'primary': {'amount': .03, 'kind': 'configured', 'currency': 'USD',
                              'estimated': True}}]
        summaries = {run['id']: make_summary(run, cost=cost, elapsed=60.0)
                     for run, cost in zip(self.runs, costs)}
        view = AO.build_overview(self.runs, lambda run: summaries[run['id']], 'all', self.now)
        self.assertEqual(view['cost']['total'], .03)
        self.assertEqual(view['cost']['usd_per_minute'], .03)
        self.assertTrue(view['cost']['estimated'])

    def test_non_terminal_status_cannot_publish_summary(self):
        run = make_run('queued', 'pi', 'queued', self.now)
        detail = AO.build_run_detail(run, {}, None, self.now)
        self.assertFalse(detail['finished'])
        self.assertEqual(detail['status'], 'queued')

    def test_live_unknowns_are_none_not_zero(self):
        live = make_summary(self.runs[0], live=True)
        live['health']['anomalies'] = None
        live['health']['stalls'] = None
        view = AO.build_overview(self.runs[:1], lambda _run: live, 'all',
                                 self.now)
        self.assertIsNone(view['health']['anomalies'])
        self.assertIsNone(view['health']['stalls'])
        self.assertIsNone(view['health']['interruptions'])


class TimelineTests(unittest.TestCase):
    def test_run_timeline_reads_real_events(self):
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder)
            run_dir = data / 'runs' / 'run-1'
            run_dir.mkdir(parents=True)
            events = [
                {'t': 0.0, 'ts': '2026-11-19T20:00:00+08:00',
                 'type': 'run_start'},
                {'t': 4.5, 'ts': '2026-11-19T20:00:04+08:00',
                 'type': 'first_response', 'kind': 'tool_call'},
                {'t': 5.0, 'ts': '2026-11-19T20:00:05+08:00',
                 'type': 'tool_start', 'name': 'Bash', 'category': 'terminal'},
                {'t': 6.2, 'ts': '2026-11-19T20:00:06+08:00',
                 'type': 'tool_end', 'name': 'Bash', 'category': 'terminal',
                 'status': 'failed', 'duration': 1.2, 'repeat': False,
                 'no_effect': True},
                {'t': 9.0, 'ts': '2026-11-19T20:00:09+08:00',
                 'type': 'run_end', 'status': 'failed', 'elapsed': 9.0},
            ]
            with (run_dir / 'monitor-events.jsonl').open('w',
                                                         encoding='utf-8') as handle:
                for event in events:
                    handle.write(json.dumps(event) + '\n')
                handle.write('not-json\n')
            rows = AO.load_run_timeline(data, 'run-1')
            self.assertEqual(len(rows), 5)
            self.assertEqual(rows[1]['title'], '首个有效响应')
            self.assertEqual(rows[3]['tone'], 'error')
            self.assertTrue(any(label == '无有效结果'
                                for label, _value in rows[3]['detail']))
            missing = AO.load_run_timeline(data, 'missing-run')
            self.assertEqual(missing, [])

    def test_timeline_reorders_and_deduplicates_only_matching_run(self):
        events = [
            {'event_id': 'r:3', 'seq': 3, 't': .6, 'type': 'tool_end', 'run_id': 'r',
             'call_id': 'read', 'duration': .42, 'status': 'failed'},
            {'event_id': 'r:1', 'seq': 1, 't': .6, 'type': 'model_wait', 'run_id': 'r'},
            {'event_id': 'other:1', 'seq': 1, 't': .2, 'type': 'run_end', 'run_id': 'other'},
        ]
        result = AO.run_timeline(events + events[:1], run_id='r')
        self.assertEqual([row['key'] for row in result], ['r:1', 'r:3'])
        self.assertEqual(result[-1]['duration'], .42)
        self.assertEqual(result[-1]['call_id'], 'read')

    def test_session_timeline_uses_real_times(self):
        base = 1_800_000_000.0
        events = [
            {'seq': 1, 'ts': base, 'kind': 'prompt', 'text': 'hi'},
            {'seq': 2, 'ts': base + 3.5, 'kind': 'tool_start', 'tool': 'Read'},
            {'seq': 3, 'ts': base + 5.0, 'kind': 'tool_end', 'tool': 'Read',
             'status': 'success', 'duration': 1.5},
            {'seq': 4, 'ts': base + 8.0, 'kind': 'error',
             'text': 'permission denied'},
        ]
        rows = AO.session_timeline(events, base)
        self.assertEqual(len(rows), 4)
        self.assertAlmostEqual(rows[1]['t'], 3.5)
        self.assertEqual(rows[1]['title'], '工具调用 · Read')
        self.assertEqual(rows[3]['tone'], 'error')


class DesktopTests(unittest.TestCase):
    def test_desktop_overview_aggregates_sessions_and_keeps_cost_unavailable(self):
        now = 1_800_000_000.0
        sessions = [{
            'id': 'workbuddy:s1', 'agent': 'workbuddy',
            'agent_label': 'WorkBuddy', 'session_id': 's1',
            'running': True, 'status': 'tool', 'status_text': '工具执行中',
            'started_at': now - 600, 'last_event_at': now - 2,
            'activity_seconds': 598.0, 'turns': 3,
            'tool_calls': 6, 'tool_successes': 5, 'tool_failures': 1,
            'api_errors': 0, 'repeat_calls': 0,
            'tool_busy_seconds': 120.0, 'tool_avg_seconds': 20.0,
            'tools': {'Bash': 4, 'Read': 2},
            'categories': {'terminal': 4, 'filesystem': 2},
            'input_tokens': 1200, 'output_tokens': 300, 'cached_tokens': 800,
            'last_input_tokens': 600, 'context_ratio': 0.3,
            'context_window': 100000,
            'model_tps': 40.0, 'model_last_tps': 42.0,
            'output_rate': 600.0, 'output_tps': 10.0,
            'usage_series': [], 'pending': [],
            'events': [], 'credits': 0.01, 'journal': True,
        }]
        source = {'key': 'workbuddy', 'label': 'WorkBuddy', 'running': True}
        view = AO.build_desktop_overview(source, sessions, 'all', now)
        self.assertEqual(view['tools']['total'], 6)
        self.assertAlmostEqual(view['tools']['success_rate'], 5 / 6 * 100.0)
        self.assertAlmostEqual(view['time']['tool_ratio'], 120 / 598 * 100.0)
        self.assertIsNone(view['cost']['usd_per_minute'])
        self.assertFalse(view['cost']['available'])
        self.assertIsNone(view['first_response']['median'])
        self.assertFalse(view['first_response']['available'])

    def test_session_row_groups_ended_and_abnormal_sessions_for_agent_monitor(self):
        now = 1_800_000_000.0
        running_s = {
            'id': 'antigravity:r1', 'agent': 'antigravity', 'agent_label': 'Antigravity',
            'session_id': 'r1', 'running': True, 'status': 'thinking', 'status_text': '模型生成中',
            'started_at': now - 60, 'last_event_at': now - 2, 'journal': True,
        }
        ended_s = {
            'id': 'antigravity:e1', 'agent': 'antigravity', 'agent_label': 'Antigravity',
            'session_id': 'e1', 'running': False, 'status': 'ended', 'status_text': '会话已结束',
            'started_at': now - 300, 'last_event_at': now - 120, 'journal': True,
        }
        offline_s = {
            'id': 'claude:o1', 'agent': 'claude', 'agent_label': 'Claude CLI',
            'session_id': 'o1', 'running': False, 'status': 'offline', 'status_text': '进程未运行',
            'started_at': now - 400, 'last_event_at': now - 200, 'journal': True,
        }
        error_s = {
            'id': 'antigravity:err1', 'agent': 'antigravity', 'agent_label': 'Antigravity',
            'session_id': 'err1', 'running': True, 'status': 'error', 'status_text': '最近一次调用失败',
            'started_at': now - 90, 'last_event_at': now - 5, 'api_errors': 1, 'journal': True,
        }
        stalled_s = {
            'id': 'codex:st1', 'agent': 'codex', 'agent_label': 'Codex',
            'session_id': 'st1', 'running': True, 'status': 'waiting', 'status_text': '等待输入',
            'started_at': now - 500, 'last_event_at': now - 300, 'pending': [], 'journal': True,
        }
        self.assertEqual(AO.session_row(running_s, now)['status_group'], 'running')
        self.assertEqual(AO.session_row(ended_s, now)['status_group'], 'completed')
        self.assertEqual(AO.session_row(offline_s, now)['status_group'], 'completed')
        err_row = AO.session_row(error_s, now)
        self.assertEqual(err_row['status_group'], 'failed')
        self.assertEqual(err_row['health_text'], '异常')
        stalled_row = AO.session_row(stalled_s, now)
        self.assertEqual(stalled_row['status_group'], 'failed')
        self.assertEqual(stalled_row['health_text'], '停滞')


if __name__ == '__main__':
    unittest.main()
