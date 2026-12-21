"""View-model and service tests for the live-agent monitor integration.

Fixtures are controlled JSONL events, so nothing here reads the machine's real
agent directories or writes to an agent product.
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import live_agents as LA
import live_monitor as LM
from tests.test_live_agents import (qoder_events, workbuddy_events,
                                    write_jsonl)


def base_agent(**overrides):
    now = 1000.0
    agent = {
        'id': 'workbuddy:demo', 'agent': 'workbuddy',
        'agent_label': 'WorkBuddy', 'edition': '国内版', 'accent': 'moss',
        'session_id': 'demo', 'project': 'demo-project', 'cwd': 'D:/demo',
        'title': '监控接入验证', 'model': 'deepseek-v4.1-flash',
        'effort': 'max', 'context_window': 1000000, 'running': True,
        'status': 'tool', 'status_text': '工具执行中',
        'started_at': 100.0, 'last_event_at': 980.0, 'age_seconds': 20,
        'turns': 6, 'prompts': 6, 'tool_calls': 10,
        'tool_errors': 3, 'tool_successes': 7, 'tool_failures': 1,
        'api_errors': 2, 'tool_busy_seconds': 120.0,
        'tool_avg_seconds': 4.0, 'repeat_calls': 1,
        'last_error': 'Grep: permission denied', 'last_tool': 'Bash',
        'tools': {'Bash': 6, 'Read': 3, 'Grep': 1},
        'categories': {'terminal': 6, 'filesystem': 3, 'other': 1},
        'input_tokens': 1200000, 'output_tokens': 48000,
        'cached_tokens': 1000000, 'last_input_tokens': 184000,
        'context_ratio': 0.184, 'output_rate': 3000.0, 'output_tps': 50.0,
        'usage_series': [[850.0, 100], [870.0, 120], [890.0, 140]],
        'activity_seconds': 880.0, 'credits': 0.42,
        'pending': [{'name': 'Bash', 'detail': 'pytest -q', 'start': 980.0}],
        'recent_tools': [], 'events': [
            {'seq': 1, 'ts': 950.0, 'kind': 'prompt', 'text': '检查接入'},
            {'seq': 2, 'ts': 960.0, 'kind': 'tool_start', 'tool': 'Bash',
             'detail': 'pytest -q', 'status': 'running'},
            {'seq': 3, 'ts': 970.0, 'kind': 'tool_end', 'tool': 'Bash',
             'detail': 'pytest -q', 'status': 'success', 'duration': 2.4},
        ],
        'malformed_lines': 0, 'journal_bytes': 4096, 'journal': True,
    }
    agent.update(overrides)
    return agent


class ViewTests(unittest.TestCase):
    def test_view_preserves_real_metric_definitions(self):
        view = LM.build_view(base_agent(), now=1000.0)
        self.assertEqual(view['agent_name'], 'WorkBuddy')
        self.assertEqual(view['turns'], 6)
        self.assertEqual(view['elapsed_seconds'], 900.0)
        self.assertEqual(view['idle_seconds'], 20.0)
        self.assertEqual(view['tokens']['input'], 1200000)
        self.assertEqual(view['tools']['total'], 10)
        self.assertEqual(view['tools']['finished'], 8)
        self.assertAlmostEqual(view['tools']['success_rate'], 87.5)
        self.assertAlmostEqual(view['tools']['failure_rate'], 12.5)
        self.assertAlmostEqual(view['tools']['repeat_rate'], 10.0)
        self.assertEqual(view['tools']['pending'], 1)
        self.assertAlmostEqual(view['tools']['avg_seconds'], 4.0)
        self.assertAlmostEqual(view['tools']['busy_seconds'], 120.0)
        self.assertEqual(view['health']['errors'], 3)
        self.assertEqual(view['health']['tool_failures'], 1)
        self.assertEqual(view['health']['api_errors'], 2)
        self.assertFalse(view['health']['stalled'])
        self.assertEqual(view['health']['waiting'], 'tool')
        self.assertTrue(view['speed']['available'])
        self.assertAlmostEqual(view['speed']['tps'], 50.0)
        self.assertAlmostEqual(view['tokens']['context_ratio'], 0.184)
        self.assertEqual(view['credits'], 0.42)
        self.assertTrue(view['credits_available'])
        self.assertEqual(view['events'][0]['label'], '工具结束')
        self.assertEqual(view['events'][-1]['label'], '用户输入')

    def test_model_speed_is_preferred_over_session_throughput(self):
        agent = base_agent(model_tps=88.5, model_peak_tps=120.0,
                           model_requests=3, output_tps=12.0)
        view = LM.build_view(agent, now=1000.0)
        self.assertAlmostEqual(view['speed']['tps'], 88.5)
        self.assertEqual(view['speed']['basis'], 'model')
        self.assertAlmostEqual(view['speed']['throughput_tps'], 12.0)
        self.assertAlmostEqual(view['speed']['peak'], 120.0)
        self.assertIn('生成时长', view['speed']['source'])

    def test_latest_request_drives_the_needle(self):
        agent = base_agent(model_tps=70.0, model_last_tps=96.5,
                           model_peak_tps=120.0, model_requests=3,
                           generating=True, generating_seconds=12.0)
        view = LM.build_view(agent, now=1000.0)
        self.assertAlmostEqual(view['speed']['tps'], 96.5)
        self.assertAlmostEqual(view['speed']['average_tps'], 70.0)
        self.assertTrue(view['speed']['generating'])
        self.assertAlmostEqual(view['speed']['generating_seconds'], 12.0)

    def test_tool_success_rate_uses_finished_calls_only(self):
        agent = base_agent(tool_calls=5, tool_successes=2, tool_failures=1,
                           pending=[{'name': 'Bash'}, {'name': 'Read'}])
        view = LM.build_view(agent, now=1000.0)
        self.assertEqual(view['tools']['finished'], 3)
        self.assertAlmostEqual(view['tools']['success_rate'], 200 / 3)
        self.assertAlmostEqual(view['tools']['failure_rate'], 100 / 3)

    def test_missing_context_and_usage_stay_unavailable(self):
        agent = base_agent(context_ratio=None, context_window=None,
                           last_input_tokens=0, usage_series=[],
                           output_rate=0.0, output_tps=0.0, credits=None)
        view = LM.build_view(agent, now=1000.0)
        self.assertIsNone(view['tokens']['context_ratio'])
        self.assertFalse(view['speed']['available'])
        self.assertFalse(view['credits_available'])
        self.assertIsNone(view['credits'])

    def test_ended_session_is_not_marked_stalled(self):
        agent = base_agent(running=False, status='ended', pending=[],
                           last_event_at=500.0, tool_failures=0,
                           tool_successes=7)
        view = LM.build_view(agent, now=1000.0)
        self.assertFalse(view['health']['stalled'])
        self.assertIsNone(view['health']['waiting'])
        self.assertEqual(view['status_text'], '会话已结束')

    def test_running_without_events_or_tools_is_stalled(self):
        agent = base_agent(status='waiting', pending=[], last_event_at=500.0)
        view = LM.build_view(agent, now=1000.0)
        self.assertTrue(view['health']['stalled'])
        self.assertIsNone(view['health']['waiting'])

    def test_idle_finished_turn_is_not_marked_stalled_and_formats_labels(self):
        agent = base_agent(
            agent='antigravity', agent_label='Antigravity',
            session_id='8d044eeb-fbc6-4129-a4e7-108a874db37e',
            project='8d044eeb-fbc6-4129-a4e7-108a874db37e',
            cwd='', status='idle', pending=[], last_event_at=823.0,
        )
        view = LM.build_view(agent, now=1000.0)
        self.assertFalse(view['health']['stalled'])
        self.assertEqual(view['cwd_label'], '会话 8d044eeb')
        self.assertEqual(view['last_activity_text'], '02:57 前')

    def test_repeat_tools_raise_loop_suspicion(self):
        agent = base_agent(tool_calls=40, tool_successes=30,
                           tool_failures=1, repeat_calls=6)
        view = LM.build_view(agent, now=1000.0)
        self.assertEqual(view['health']['loop_state'], 'high')
        self.assertIn('重复', view['health']['loop_reason'])

    def test_category_ratios_sum_to_one_hundred(self):
        view = LM.build_view(base_agent(), now=1000.0)
        ratios = [row['ratio'] for row in view['tools']['by_category']]
        self.assertAlmostEqual(sum(ratios), 100.0, places=4)

    def test_select_agent_prefers_running_journal(self):
        snapshot = {'agents': [
            {'id': 'qoder:a', 'agent': 'qoder', 'running': False,
             'status': 'ended', 'journal': True, 'last_event_at': 900},
            {'id': 'workbuddy:b', 'agent': 'workbuddy', 'running': True,
             'status': 'waiting', 'journal': False, 'last_event_at': 950},
            {'id': 'workbuddy-ai:c', 'agent': 'workbuddy-ai', 'running': True,
             'status': 'thinking', 'journal': True, 'last_event_at': 940},
        ]}
        self.assertEqual(LM.select_agent(snapshot, 'auto')['id'],
                         'workbuddy-ai:c')
        self.assertIsNone(LM.select_agent(snapshot, 'qoder'))
        self.assertIsNone(LM.select_agent(snapshot, 'claude'))

    def test_live_monitor_excludes_ended_abnormal_and_other_agents(self):
        now = 2_000_000_000.0
        snapshot = {
            'generated_at': now,
            'agents': [
                {'id': 'antigravity:s1', 'agent': 'antigravity', 'agent_label': 'Antigravity',
                 'session_id': 's1', 'running': True, 'status': 'thinking', 'journal': True,
                 'last_event_at': now - 2},
                {'id': 'antigravity:s2', 'agent': 'antigravity', 'agent_label': 'Antigravity',
                 'session_id': 's2', 'running': True, 'status': 'waiting', 'journal': True,
                 'last_event_at': now - 15},
                {'id': 'antigravity:ended', 'agent': 'antigravity', 'agent_label': 'Antigravity',
                 'session_id': 'ended', 'running': False, 'status': 'ended', 'journal': True,
                 'last_event_at': now - 30},
                {'id': 'antigravity:err', 'agent': 'antigravity', 'agent_label': 'Antigravity',
                 'session_id': 'err', 'running': True, 'status': 'error', 'journal': True,
                 'last_event_at': now - 5},
                {'id': 'antigravity:stalled', 'agent': 'antigravity', 'agent_label': 'Antigravity',
                 'session_id': 'stalled', 'running': True, 'status': 'waiting', 'journal': True,
                 'pending': [], 'last_event_at': now - 300},
                {'id': 'codex:c1', 'agent': 'codex', 'agent_label': 'Codex',
                 'session_id': 'c1', 'running': True, 'status': 'thinking', 'journal': True,
                 'last_event_at': now - 4},
                {'id': 'claude:cl1', 'agent': 'claude', 'agent_label': 'Claude CLI',
                 'session_id': 'cl1', 'running': True, 'status': 'error', 'journal': True,
                 'last_event_at': now - 6},
            ],
        }
        # auto keeps all running non-ended sessions of the selected agent, including error/stalled
        auto_sessions = LM.sessions_for_view(snapshot, 'auto')
        self.assertEqual([s['id'] for s in auto_sessions],
                         ['antigravity:s1', 'antigravity:err', 'antigravity:s2', 'antigravity:stalled'])
        # explicit agent only gets its running non-ended sessions
        self.assertEqual([s['id'] for s in LM.sessions_for_view(snapshot, 'codex')], ['codex:c1'])
        # selecting a running session with an error keeps monitoring it instead of dropping it
        self.assertEqual(LM.select_agent(snapshot, 'antigravity', session_id='antigravity:err')['id'],
                         'antigravity:err')
        # selecting an ended session still does not expose it
        self.assertEqual(LM.select_agent(snapshot, 'antigravity', session_id='antigravity:ended')['id'],
                         'antigravity:s1')
        self.assertEqual(LM.select_agent(snapshot, 'claude')['id'], 'claude:cl1')
        self.assertEqual([s['id'] for s in LM.sessions_for_view(snapshot, 'claude')], ['claude:cl1'])
        self.assertEqual(LM.running_count(snapshot, 'antigravity'), 4)
        self.assertEqual(LM.filtered_session_counts(snapshot, 'antigravity'),
                         {'ended': 1, 'abnormal': 0})

    def test_ordered_agents_puts_running_first(self):
        snapshot = {'agents': [
            {'id': 'a', 'running': False, 'last_event_at': 999},
            {'id': 'b', 'running': True, 'last_event_at': 100},
        ]}
        self.assertEqual([item['id'] for item in LM.ordered_agents(snapshot)],
                         ['b', 'a'])


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.adapter = LA.Adapter('qoder', 'Qoder', ('Qoder.exe',), '.qoder',
                                  root=self.root / 'qoder')
        path = self.root / 'qoder' / 'projects' / 'demo' / 's-qoder.jsonl'
        write_jsonl(path, qoder_events())
        self.path = path

    def tearDown(self):
        self.temp.cleanup()

    def _service(self, key='qoder', path=None, running=True):
        path = path or self.path
        processes = {key: {'running': running, 'pids': [10], 'main_pid': 10,
                           'exe': 'q.exe', 'started_at': 1.0,
                           'session_ids': set()}}
        with mock.patch.object(LA, 'discover_processes', return_value=processes):
            service = LA.LiveAgentService(adapters=(self.adapter,), interval=999)
            service.refresh_once()
        return service

    def test_backend_exposes_success_failure_and_busy_time(self):
        service = self._service()
        snap = service.snapshot()
        agent = snap['agents'][0]
        self.assertEqual(agent['tool_successes'], 1)
        self.assertEqual(agent['tool_failures'], 0)
        self.assertGreater(agent['tool_busy_seconds'], 0.3)
        self.assertGreater(agent['tool_avg_seconds'], 0.3)
        self.assertEqual(agent['repeat_calls'], 0)
        self.assertEqual(len(agent['usage_series']), 2)
        self.assertIsNotNone(agent['output_tps'])

    def test_service_tool_calls_are_read_only_and_filterable(self):
        service = self._service()
        calls = service.tool_calls('qoder:s-qoder', 'terminal')
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]['name'], 'Bash')
        self.assertEqual(calls[0]['status'], 'completed')
        self.assertEqual(calls[0]['category_label'], 'Terminal / CLI')
        self.assertGreater(calls[0]['duration'], 0)
        self.assertEqual(service.tool_calls('qoder:s-qoder', 'browser'), [])
        self.assertEqual(service.tool_calls('missing', 'terminal'), [])

    def test_failed_tool_is_split_from_api_errors(self):
        events = workbuddy_events()
        events[5] = dict(events[5], status='failed')
        path = self.root / 'workbuddy' / 'projects' / 'demo' / 's-wb.jsonl'
        write_jsonl(path, events)
        adapter = LA.Adapter('workbuddy', 'WorkBuddy', ('WorkBuddy.exe',),
                             '.workbuddy', root=self.root / 'workbuddy')
        processes = {'workbuddy': {'running': True, 'pids': [20],
                                   'main_pid': 20, 'exe': 'w.exe',
                                   'started_at': 1.0, 'session_ids': set()}}
        with mock.patch.object(LA, 'discover_processes', return_value=processes):
            service = LA.LiveAgentService(adapters=(adapter,), interval=999)
            service.refresh_once()
            snap = service.snapshot()
        agent = snap['agents'][0]
        self.assertEqual(agent['tool_errors'], 1)
        self.assertEqual(agent['tool_failures'], 1)
        self.assertEqual(agent['tool_successes'], 0)
        self.assertEqual(agent['api_errors'], 0)
        view = LM.build_view(agent)
        self.assertEqual(view['health']['tool_failures'], 1)
        self.assertIn('WebSearch', view['health']['last_error'])

    def test_service_view_keeps_real_token_and_context_numbers(self):
        service = self._service()
        agent = service.snapshot()['agents'][0]
        now = (agent['last_event_at'] or 0) + 20.0
        view = LM.build_view(agent, now=now)
        self.assertEqual(view['tokens']['output'], 397)
        self.assertAlmostEqual(view['tokens']['context_ratio'], 0.027, places=4)
        self.assertEqual(view['tools']['success'], 1)
        self.assertEqual(view['tools']['failed'], 0)
        self.assertEqual(view['health']['no_progress_seconds'], 20.0)
        self.assertEqual(view['events'][0]['label'], '模型回复')


if __name__ == '__main__':
    unittest.main(verbosity=2)
