"""Controlled-event tests for the Runtime Monitor formulas.

Synthetic events are used only here.  The application never feeds synthetic
values into the live monitor.
"""
from __future__ import annotations

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import runtime_monitor as RM
from observations import ObservationCollector


def make_run(**extra):
    run = {
        'id': 'run-1', 'agent': 'pi', 'task_name': 'test task',
        'created_at': '2026-01-01T00:00:00+08:00',
        'started_at': '2026-01-01T00:00:01+08:00',
        'status': 'running', 'model': {'label': 'Pi', 'request_model': 'test-model'},
    }
    run.update(extra)
    return run


def record(ident, begin, end, usage=None, **extra):
    data = {'id': ident, 'begin_perf': begin, 'ended_at_perf': end,
            'duration_seconds': end - begin, 'usage': usage,
            'stream_char_total': 0, 'tool_call_ids': []}
    data.update(extra)
    return data


class UnionTests(unittest.TestCase):
    def test_overlapping_model_wait_is_counted_once(self):
        self.assertAlmostEqual(
            RM.union_seconds([(0, 10), (2, 6), (8, 12)], 0, 20), 12.0)
        self.assertAlmostEqual(
            RM.union_seconds([(0, 10), (20, 30)], 5, 25), 10.0)

    def test_ratios_are_not_forced_to_one_hundred(self):
        intervals = [(0, 4), (6, 8)]
        self.assertAlmostEqual(RM.union_seconds(intervals, 0, 20), 6.0)


class UnifiedMonitorObservationTests(unittest.TestCase):
    def test_wait_uses_first_token_and_keeps_legacy_occupancy(self):
        monitor = RM.RunMonitor(make_run(), begin_perf=1000.0)
        rows = [
            record('a', 1001., 1010., first_token_at=1004., started_at='2026-01-01T00:00:02+08:00'),
            record('b', 1003., 1008., first_token_at=1006., started_at='2026-01-01T00:00:04+08:00'),
        ]
        snapshot = monitor.sample(rows, 1012.)
        self.assertEqual(snapshot['time']['observed_model_wait_seconds'], 5.)
        self.assertEqual(snapshot['time']['model_wait_seconds'], 9.)
        monitor.sample(rows, 1013.)
        self.assertEqual(sum(event['type'] == 'model_wait' for event in monitor.timeline()), 2)
        rows[-1]['response_streamed'] = False
        self.assertIsNone(monitor.sample(rows, 1014.)['time']['observed_model_wait_seconds'])

    def test_reported_cost_excludes_allowance_and_unreported_stream_tokens(self):
        monitor = RM.RunMonitor(make_run(), begin_perf=1000.0)
        monitor.cost_model = RM.CostModel({'currency': 'USD', 'models': {
            'test-model': {'input_per_million': 1., 'output_per_million': 5.}
        }})
        reported = record('done', 1000., 1006.,
                          {'prompt_tokens': 800, 'completion_tokens': 200, 'cost': .012,
                           'opencode': {'allowance': .7}})
        active = {'id': 'open', 'begin_perf': 1007., 'stream_char_total': 800}
        snapshot = monitor.sample([reported, active], 1012.)
        cost = snapshot['cost']
        self.assertAlmostEqual(cost['monitor_total']['amount'], .012)
        self.assertFalse(cost['monitor_total']['estimated'])
        self.assertAlmostEqual(cost['monitor_rate']['usd_per_minute'], .06)

class FirstResponseTests(unittest.TestCase):
    def test_thinking_is_not_the_first_effective_response(self):
        run = make_run()
        monitor = RM.RunMonitor(run, begin_perf=1000.0,
                                config=copy.deepcopy(RM.DEFAULT_CONFIG))
        monitor.note_agent_event({'type': 'message_update',
                                  'message': {'content': [
                                      {'type': 'thinking', 'thinking': 'hmm'}]}},
                                 1003.0)
        monitor.note_agent_event({'type': 'message_update',
                                  'message': {'content': [
                                      {'type': 'text', 'text': 'answer'}]}},
                                 1005.0)
        records = [record('r1', 1001.0, 1006.0, {
            'prompt_tokens': 10, 'completion_tokens': 20,
            'total_tokens': 30}, first_token_at=1002.0,
            first_content_at=1003.0)]
        snapshot = monitor.sample(records, 1007.0)
        self.assertEqual(snapshot['first_response']['seconds'], 5.0)
        self.assertEqual(snapshot['first_response']['kind'], 'assistant_text')
        self.assertEqual(snapshot['first_model_token'], 2.0)
        self.assertAlmostEqual(snapshot['time']['model_wait_seconds'], 5.0)
        self.assertAlmostEqual(snapshot['time']['model_wait_ratio'], 5 / 7 * 100)
        self.assertAlmostEqual(snapshot['tokens']['output'], 20)


class ToolTests(unittest.TestCase):
    def _observer(self):
        return ObservationCollector('pi')

    def test_success_failure_repeat_no_effect_and_categories(self):
        run = make_run()
        monitor = RM.RunMonitor(run, begin_perf=1000.0,
                                config=copy.deepcopy(RM.DEFAULT_CONFIG))
        obs = self._observer()
        obs.consume({'type': 'tool_execution_start', 'toolCallId': '1',
                     'toolName': 'Bash', 'args': {'command': 'ls'}})
        monitor.sync_tools(obs, 1001.0)
        obs.consume({'type': 'tool_execution_end', 'toolCallId': '1',
                     'isError': False, 'result': 'ok'})
        monitor.sync_tools(obs, 1002.0)
        obs.consume({'type': 'tool_execution_start', 'toolCallId': '2',
                     'toolName': 'Bash', 'args': {'command': 'ls'}})
        monitor.sync_tools(obs, 1003.0)
        obs.consume({'type': 'tool_execution_end', 'toolCallId': '2',
                     'isError': False, 'result': 'ok'})
        monitor.sync_tools(obs, 1004.0)
        obs.consume({'type': 'tool_execution_start', 'toolCallId': '3',
                     'toolName': 'Read', 'args': {'path': 'x'}})
        monitor.sync_tools(obs, 1005.0)
        obs.consume({'type': 'tool_execution_end', 'toolCallId': '3',
                     'isError': True, 'result': 'denied'})
        monitor.sync_tools(obs, 1006.0)
        obs.consume({'type': 'tool_execution_start', 'toolCallId': '4',
                     'toolName': 'mcp__server__search', 'args': {'q': 'x'}})
        monitor.sync_tools(obs, 1007.0)
        snapshot = monitor.sample([], 1010.0)
        tools = snapshot['tools']
        self.assertEqual(tools['total'], 4)
        self.assertEqual(tools['success'], 2)
        self.assertEqual(tools['failed'], 1)
        self.assertEqual(tools['repeat_count'], 1)
        self.assertAlmostEqual(tools['repeat_rate'], 25.0)
        self.assertAlmostEqual(tools['success_rate'], 50.0)
        self.assertAlmostEqual(tools['failure_rate'], 25.0)
        self.assertEqual(tools['no_effect_count'], 2)  # duplicate result + failure
        self.assertEqual(tools['by_category'][0]['key'], 'terminal')
        self.assertEqual(tools['by_category'][0]['count'], 2)
        self.assertEqual(tools['by_category'][2]['key'], 'mcp')
        self.assertEqual(tools['by_category'][2]['count'], 1)
        self.assertGreaterEqual(snapshot['health']['no_progress_seconds'], 0)

    def test_timeout_is_measured_against_category_threshold(self):
        config = copy.deepcopy(RM.DEFAULT_CONFIG)
        config['timeout_seconds']['default'] = 1.0
        config['timeout_seconds']['terminal'] = 1.0
        monitor = RM.RunMonitor(make_run(), begin_perf=1000.0, config=config)
        obs = self._observer()
        obs.consume({'type': 'tool_execution_start', 'toolCallId': 't1',
                     'toolName': 'Bash', 'args': {'command': 'sleep'}})
        monitor.sync_tools(obs, 1000.5)
        snapshot = monitor.sample([], 1003.0)
        self.assertTrue(snapshot['tools']['calls'][0]['timeout'])
        self.assertAlmostEqual(snapshot['tools']['timeout_rate'], 100.0)

    def test_loop_state_is_rule_based_and_recovers(self):
        monitor = RM.RunMonitor(make_run(), begin_perf=1000.0,
                                config=copy.deepcopy(RM.DEFAULT_CONFIG))
        obs = self._observer()
        for index in range(6):
            ident = f'l{index}'
            obs.consume({'type': 'tool_execution_start', 'toolCallId': ident,
                         'toolName': 'Bash', 'args': {'command': 'same'}})
            monitor.sync_tools(obs, 1001.0 + index)
            obs.consume({'type': 'tool_execution_end', 'toolCallId': ident,
                         'isError': False, 'result': ''})
            monitor.sync_tools(obs, 1001.5 + index)
        snapshot = monitor.sample([], 1121.0)
        self.assertEqual(snapshot['health']['loop_state'], 'high')
        self.assertGreaterEqual(snapshot['health']['stalls'], 1)
        obs.consume({'type': 'tool_execution_start', 'toolCallId': 'ok',
                     'toolName': 'Read', 'args': {'path': 'changed'}})
        monitor.sync_tools(obs, 1122.0)
        obs.consume({'type': 'tool_execution_end', 'toolCallId': 'ok',
                     'isError': False, 'result': 'new state'})
        monitor.sync_tools(obs, 1123.0)
        snapshot = monitor.sample([], 1123.0)
        self.assertGreaterEqual(snapshot['health']['recoveries'], 1)
        self.assertEqual(snapshot['health']['loop_state'], 'normal')


class CostTests(unittest.TestCase):
    def test_local_pricing_is_labelled_estimate(self):
        pricing = {'currency': 'USD', 'models': {
            'test-model': {'input': 1.0, 'output': 4.0, 'reasoning': 4.0,
                           'cache_read': 0.1, 'cache_write': 1.0,
                           'reasoning_in_output': True}}}
        monitor = RM.RunMonitor(make_run(), begin_perf=1000.0,
                                pricing=pricing,
                                config=copy.deepcopy(RM.DEFAULT_CONFIG))
        records = [record('r1', 1001.0, 1011.0, {
            'prompt_tokens': 1_000_000, 'completion_tokens': 100_000,
            'total_tokens': 1_100_000,
            'prompt_tokens_details': {'cached_tokens': 200_000},
            'completion_tokens_details': {'reasoning_tokens': 20_000},
        })]
        snapshot = monitor.sample(records, 1011.0)
        primary = snapshot['cost']['primary']
        self.assertEqual(primary['kind'], 'configured')
        self.assertTrue(primary['estimated'])
        # 800k input * 1 + 200k cache read * 0.1 + 80k output * 4 + 20k reasoning * 4
        expected = (800_000 * 1.0 + 200_000 * 0.1 + 80_000 * 4.0
                    + 20_000 * 4.0) / 1_000_000
        self.assertAlmostEqual(primary['amount'], expected, places=5)
        self.assertGreater(snapshot['cost']['rate']['usd_per_minute'], 0)

    def test_upstream_actual_cost_wins(self):
        monitor = RM.RunMonitor(make_run(), begin_perf=1000.0)
        records = [record('r1', 1001.0, 1002.0, {
            'prompt_tokens': 10, 'completion_tokens': 5,
            'total_tokens': 15, 'cost': 0.02, 'currency': 'USD'})]
        snapshot = monitor.sample(records, 1002.0)
        self.assertEqual(snapshot['cost']['primary']['kind'], 'direct')
        self.assertFalse(snapshot['cost']['primary']['estimated'])
        self.assertAlmostEqual(snapshot['cost']['primary']['amount'], 0.02)

    def test_missing_cost_is_unavailable(self):
        monitor = RM.RunMonitor(make_run(), begin_perf=1000.0)
        records = [record('r1', 1001.0, 1002.0, {
            'prompt_tokens': 10, 'completion_tokens': 5, 'total_tokens': 15})]
        snapshot = monitor.sample(records, 1002.0)
        self.assertIsNone(snapshot['cost']['primary'])
        self.assertFalse(snapshot['availability']['cost'])

    def test_buffered_response_does_not_invent_a_speed_spike(self):
        # The provider only reports usage when the response closes; the first
        # token timestamp is at the very end.  Speed must be unavailable.
        monitor = RM.RunMonitor(make_run(), begin_perf=1000.0)
        records = [{'id': 'r1', 'begin_perf': 1000.2,
                    'ended_at_perf': 1010.0, 'duration_seconds': 9.8,
                    'first_token_at': 1010.0, 'first_content_at': 1009.9,
                    'stream_char_total': 277,
                    'usage': {'prompt_tokens': 100,
                              'completion_tokens': 100,
                              'total_tokens': 200}}]
        snapshot = monitor.sample(records, 1010.0)
        self.assertIsNone(snapshot['speed']['tokens_per_second'])
        self.assertIsNone(snapshot['speed']['peak'])
        self.assertFalse(snapshot['speed']['available'])
        self.assertIn('流式时长', snapshot['speed']['source'])
        self.assertAlmostEqual(snapshot['first_content'], 9.9)


    def test_cancelled_run_counts_interruption(self):
        monitor = RM.RunMonitor(make_run(), begin_perf=1000.0)
        monitor.note_agent_event({'type': 'message_update',
                                  'message': {'content': [
                                      {'type': 'text', 'text': 'started'}]}},
                                 1001.0)
        summary = monitor.finish(make_run(status='cancelled'), [],
                                 'cancelled', 1002.0)
        self.assertEqual(summary['status'], 'cancelled')
        self.assertFalse(summary['live'])
        self.assertEqual(summary['health']['interruptions'], 1)


class ModelSpeedTests(unittest.TestCase):
    def test_streaming_speed_starts_at_the_first_token(self):
        monitor = RM.RunMonitor(make_run(), begin_perf=1000.0)
        in_flight = {'id': 'r1', 'begin_perf': 1000.5,
                     'first_token_at': 1005.0, 'stream_char_total': 400,
                     'usage': None, 'tool_call_ids': []}
        snapshot = monitor.sample([in_flight], 1015.0)
        speed = snapshot['speed']
        # 400 stream chars / 4 chars-per-token = 100 tokens over the 10 s
        # that follow the first token, not over the whole 20 s window.
        self.assertAlmostEqual(speed['tokens_per_second'], 10.0, places=2)
        self.assertAlmostEqual(speed['throughput_tps'], 5.0, places=2)
        self.assertEqual(speed['status'], 'streaming')
        self.assertTrue(speed['estimated'])

    def test_needle_follows_chunk_rate_not_request_average(self):
        monitor = RM.RunMonitor(make_run(), begin_perf=1000.0)
        rec = {'id': 'r1', 'begin_perf': 1000.5, 'first_token_at': 1005.0,
               'stream_char_total': 0, 'usage': None, 'tool_call_ids': []}
        rates = []
        for index in range(6):
            rec['stream_char_total'] = 160 * (index + 1)
            snapshot = monitor.sample([rec], 1010.0 + 0.5 * index)
            rates.append(snapshot['speed']['tokens_per_second'])
        # 40 tokens per 0.5 s chunk = 80 tps, far above the 5.7 tps the
        # request average would report at the first sample.
        self.assertGreater(rates[-1], 60.0)
        self.assertLess(rates[0], 10.0)

    def test_completed_request_speed_uses_generation_window(self):
        monitor = RM.RunMonitor(make_run(), begin_perf=1000.0)
        done = record('r1', 1000.5, 1021.5, {
            'prompt_tokens': 10, 'completion_tokens': 200,
            'total_tokens': 210}, first_token_at=1004.5)
        snapshot = monitor.sample([done], 1022.0)
        speed = snapshot['speed']
        # 21 s request minus 4 s first-token wait leaves 17 s of generation.
        self.assertAlmostEqual(speed['measured'], 200 / 17.0, places=2)
        self.assertAlmostEqual(speed['tokens_per_second'], 200 / 17.0, places=2)
        self.assertEqual(speed['status'], 'measured')
        self.assertFalse(speed['estimated'])


class HistoricalTests(unittest.TestCase):
    def test_historical_summary_does_not_invent_first_response(self):
        run = make_run(
            status='completed', elapsed_seconds=20.0,
            ended_at='2026-01-01T00:00:21+08:00',
            metrics={'input_tokens': 100, 'output_tokens': 20,
                     'total_tokens': 120, 'reasoning_tokens': 5,
                     'cache_read_tokens': 40, 'usage_complete': True},
            requests=[{'id': 'r1', 'started_at': '2026-01-01T00:00:02+08:00',
                       'begin_perf': 1001.0, 'ended_at_perf': 1006.0,
                       'duration_seconds': 5.0,
                       'first_token_seconds_from_cli_start': 3.0,
                       'usage': {'prompt_tokens': 100, 'completion_tokens': 20,
                                 'total_tokens': 120, 'cost': 0.01,
                                 'currency': 'USD'}}],
            observations={'calls': [
                {'id': 'c1', 'name': 'Bash', 'args_hash': 'a',
                 'result': {'is_error': False}},
                {'id': 'c2', 'name': 'Read', 'args_hash': 'b',
                 'result': {'is_error': True}},
            ]})
        summary = RM.summarize_run(run)
        self.assertIsNone(summary['first_response'])
        self.assertEqual(summary['first_model_token'], 3.0)
        self.assertFalse(summary['availability']['tool_time'])
        self.assertEqual(summary['tokens']['input'], 100)
        self.assertEqual(summary['tokens']['output'], 20)
        self.assertEqual(summary['tokens']['reasoning'], 5)
        self.assertEqual(summary['tokens']['cache_read'], 40)
        self.assertEqual(summary['tools']['total'], 2)
        self.assertEqual(summary['tools']['failed'], 1)
        self.assertIsNone(summary['health']['stalls'])
        self.assertEqual(summary['health']['interruptions'], 0)
        self.assertEqual(summary['cost']['primary']['kind'], 'direct')


class JournalTests(unittest.TestCase):
    def test_events_are_written_and_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'events.jsonl'
            monitor = RM.RunMonitor(make_run(), begin_perf=1000.0,
                                    journal_path=path)
            monitor.note_agent_event({'type': 'message_update',
                                      'message': {'content': [
                                          {'type': 'text', 'text': 'x'}]}}, 1001.0)
            monitor.finish(make_run(status='completed'), [], 'completed', 1002.0)
            lines = [json.loads(line) for line in path.read_text(
                encoding='utf-8').splitlines()]
            self.assertTrue(any(line['type'] == 'first_response' for line in lines))
            self.assertTrue(any(line['type'] == 'run_end' for line in lines))


if __name__ == '__main__':
    unittest.main(verbosity=2)
