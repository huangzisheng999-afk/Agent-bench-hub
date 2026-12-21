"""Controlled-event tests for the live desktop agent adapters.

The fixtures mirror the real Qoder and WorkBuddy journal shapes but contain
synthetic values.  Nothing here touches the machine's real agent directories.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import live_agents as LA


def write_jsonl(path, events):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', encoding='utf-8') as handle:
        for event in events:
            handle.write(json.dumps(event, ensure_ascii=False) + '\n')


def append_jsonl(path, event):
    with path.open('a', encoding='utf-8') as handle:
        handle.write(json.dumps(event, ensure_ascii=False) + '\n')


def qoder_events():
    return [
        {'type': 'runtime-config', 'sessionId': 's-qoder',
         'model': 'deepseek-v4.1-flash', 'reasoningEffort': 'max',
         'contextWindow': 1000000, 'timestamp': 1794986746156},
        {'type': 'user', 'uuid': 'u1', 'timestamp': '2026-11-18T07:25:46.579Z',
         'message': {'role': 'user', 'content': [{'type': 'text', 'text': '排查模块兼容性'}]},
         'origin': {'kind': 'human'}, 'humanInput': {'text': '排查模块兼容性'},
         'cwd': 'D:\\PhoneAD', 'sessionId': 's-qoder'},
        {'type': 'assistant', 'uuid': 'a1', 'timestamp': '2026-11-18T07:25:53.770Z',
         'message': {'model': 'deepseek-v4.1-flash', 'stop_reason': 'tool_use',
                     'usage': {'input_tokens': 26316, 'output_tokens': 277,
                               'cache_read_input_tokens': 1000,
                               'context_usage_ratio': 0.026316,
                               'request_id': 'req-1'},
                     'content': [
                         {'type': 'text', 'text': '先看目录结构。'},
                         {'type': 'tool_use', 'id': 't1', 'name': 'Bash',
                          'input': {'command': 'ls -la', 'description': 'list'}}]},
         'cwd': 'D:\\PhoneAD', 'sessionId': 's-qoder'},
        {'type': 'user', 'uuid': 'u2', 'timestamp': '2026-11-18T07:25:54.100Z',
         'message': {'role': 'user', 'content': [
             {'type': 'tool_result', 'tool_use_id': 't1', 'content': 'total 0'}]},
         'cwd': 'D:\\PhoneAD', 'sessionId': 's-qoder'},
        {'type': 'assistant', 'uuid': 'a2', 'timestamp': '2026-11-18T07:25:56.000Z',
         'message': {'model': 'deepseek-v4.1-flash', 'stop_reason': 'end_turn',
                     'usage': {'input_tokens': 27000, 'output_tokens': 120,
                               'cache_read_input_tokens': 26000,
                               'context_usage_ratio': 0.027,
                               'request_id': 'req-2'},
                     'content': [{'type': 'text', 'text': '目录为空。'}]},
         'cwd': 'D:\\PhoneAD', 'sessionId': 's-qoder'},
    ]


def workbuddy_events():
    return [
        {'type': 'session-meta', 'sessionId': 's-wb', 'timestamp': 1794971503359,
         'meta': {'codebuddy.ai/hostKind': 'unopted'}},
        {'type': 'ai-title', 'sessionId': 's-wb', 'timestamp': 1794971506135,
         'aiTitle': '查询模型倍率'},
        {'type': 'message', 'role': 'user', 'sessionId': 's-wb',
         'timestamp': 1794971502495, 'cwd': 'd:\\workbudddy',
         'providerData': {'startsNewUserRequest': True},
         'content': [{'type': 'input_text',
                      'text': '<system-reminder>x</system-reminder>查询模型倍率'}]},
        {'type': 'reasoning', 'sessionId': 's-wb', 'timestamp': 1794971509433,
         'rawContent': [{'type': 'reasoning_text', 'text': '先找官方文档'}]},
        {'type': 'function_call', 'sessionId': 's-wb', 'timestamp': 1794971509608,
         'callId': 'c1', 'name': 'WebSearch', 'arguments': '{"query":"opencode 倍率"}',
         'providerData': {'model': 'deepseek-v4.1-flash-sg', 'messageId': 'm1',
                          'argumentsDisplayText': 'opencode 倍率',
                          'rawUsage': {'prompt_tokens': 1000, 'completion_tokens': 50,
                                       'prompt_tokens_details': {'cached_tokens': 200},
                                       'credit': 0.01}}},
        {'type': 'function_call_result', 'sessionId': 's-wb',
         'timestamp': 1794971510804, 'callId': 'c1', 'name': 'WebSearch',
         'status': 'completed', 'output': {'type': 'text', 'text': '搜索结果'}},
        {'type': 'message', 'role': 'assistant', 'sessionId': 's-wb',
         'timestamp': 1794971511000,
         'providerData': {'model': 'deepseek-v4.1-flash-sg', 'messageId': 'm2'},
         'content': [{'type': 'output_text', 'text': '倍率是 6x。'}]},
    ]


def pi_events():
    return [
        {'type': 'session', 'version': 3, 'id': 's-pi',
         'timestamp': '2026-11-18T14:14:16.111Z', 'cwd': 'D:\\agent-bench'},
        {'type': 'model_change', 'id': 'mc1',
         'timestamp': '2026-11-18T14:14:16.228Z',
         'provider': 'opencode-go', 'modelId': 'deepseek-v4.1-flash'},
        {'type': 'thinking_level_change', 'id': 'tl1',
         'timestamp': '2026-11-18T14:14:16.229Z', 'thinkingLevel': 'max'},
        {'type': 'session_info', 'id': 'si1',
         'timestamp': '2026-11-18T14:14:18.778Z', 'name': '删除实时事件流'},
        {'type': 'message', 'id': 'u1', 'timestamp': '2026-11-18T14:14:16.331Z',
         'message': {'role': 'user', 'timestamp': 1795011256330,
                     'content': [{'type': 'text', 'text': '删除实时事件流'}]}},
        {'type': 'message', 'id': 'a1', 'timestamp': '2026-11-18T14:14:20.989Z',
         'message': {
             'role': 'assistant', 'provider': 'opencode-go',
             'model': 'deepseek-v4.1-flash', 'thinkingLevel': 'max',
             'usage': {'input': 1000, 'output': 50, 'cacheRead': 200,
                       'cacheWrite': 10, 'reasoning': 5, 'totalTokens': 1260,
                       'cost': {'total': 0.001}},
             'stopReason': 'toolUse', 'responseId': 'resp-1',
             'timestamp': 1795011256344, 'durationMs': 4645,
             'content': [
                 {'type': 'thinking', 'thinking': '先看项目'},
                 {'type': 'toolCall', 'id': 'call_1', 'name': 'powershell',
                  'arguments': {'command': 'Get-ChildItem'}}]}},
        {'type': 'message', 'id': 'tr1', 'timestamp': '2026-11-18T14:14:22.016Z',
         'message': {
             'role': 'toolResult', 'toolCallId': 'call_1',
             'toolName': 'powershell', 'isError': False, 'durationMs': 911,
             'content': [{'type': 'text', 'text': 'ok'}]}},
        {'type': 'message', 'id': 'a2', 'timestamp': '2026-11-18T14:14:24.000Z',
         'message': {
             'role': 'assistant', 'provider': 'opencode-go',
             'model': 'deepseek-v4.1-flash', 'stopReason': 'stop',
             'responseId': 'resp-2', 'timestamp': 1795011264000,
             'usage': {'input': 1200, 'output': 80, 'cacheRead': 300,
                       'cacheWrite': 0},
             'content': [{'type': 'text', 'text': '完成。'}]}},
    ]


class SessionParserTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def _state(self, key, events, name='session.jsonl', subdir='projects'):
        layout = ({'sessions_subdir': os.path.join('agent', 'sessions'),
                   'session_id_sep': '_'} if key == 'pi' else {})
        adapter = LA.Adapter(key, key.title(), (key + '.exe',), '.x',
                             root=self.root, **layout)
        path = self.root / subdir / 'demo' / name
        write_jsonl(path, events)
        state = LA.SessionState(adapter, path, 'demo', adapter.session_id_for(name[:-6]))
        state.read_new()
        return state

    def test_qoder_normalizes_turns_tools_tokens_and_context(self):
        state = self._state('qoder', qoder_events())
        snap = state.snapshot(time.time(), running=True, process_running=True)
        self.assertEqual(snap['model'], 'deepseek-v4.1-flash')
        self.assertEqual(snap['effort'], 'max')
        self.assertEqual(snap['context_window'], 1000000)
        self.assertEqual(snap['turns'], 1)
        self.assertEqual(snap['tool_calls'], 1)
        self.assertEqual(snap['tool_errors'], 0)
        self.assertEqual(snap['output_tokens'], 397)
        self.assertEqual(snap['last_input_tokens'], 27000)
        self.assertAlmostEqual(snap['context_ratio'], 0.027, places=4)
        self.assertEqual(snap['title'], '排查模块兼容性')
        kinds = [event['kind'] for event in snap['events']]
        self.assertIn('prompt', kinds)
        self.assertIn('tool_start', kinds)
        self.assertIn('tool_end', kinds)
        self.assertIn(snap['status'], ('waiting', 'idle'))
        self.assertTrue(snap['journal'])

    def test_workbuddy_normalizes_usage_and_tool_result(self):
        state = self._state('workbuddy', workbuddy_events())
        snap = state.snapshot(time.time(), running=True, process_running=True)
        self.assertEqual(snap['title'], '查询模型倍率')
        self.assertEqual(snap['model'], 'deepseek-v4.1-flash-sg')
        self.assertEqual(snap['turns'], 1)
        self.assertEqual(snap['tool_calls'], 1)
        self.assertEqual(snap['input_tokens'], 1000)
        self.assertEqual(snap['output_tokens'], 50)
        self.assertEqual(snap['cached_tokens'], 200)
        self.assertAlmostEqual(snap['credits'], 0.01)
        self.assertEqual(snap['tools'], {'WebSearch': 1})
        self.assertIn(snap['status'], ('waiting', 'idle'))

    def test_workbuddy_generating_window_ticks_after_tool_result(self):
        state = self._state('workbuddy', workbuddy_events())
        snap = state.snapshot(1794971511000 / 1000.0, running=True)
        self.assertFalse(snap['generating'])
        append_jsonl(state.path, {
            'type': 'function_call_result', 'sessionId': 's-wb',
            'timestamp': 1794971513000, 'callId': 'c1', 'name': 'WebSearch',
            'status': 'completed', 'output': {'type': 'text', 'text': 'ok'}})
        state.read_new()
        snap = state.snapshot(1794971519000 / 1000.0, running=True)
        self.assertTrue(snap['generating'])
        self.assertAlmostEqual(snap['generating_seconds'], 6.0, places=2)
        append_jsonl(state.path, {
            'type': 'reasoning', 'sessionId': 's-wb',
            'timestamp': 1794971519500,
            'providerData': {'messageId': 'm9'},
            'rawContent': [{'type': 'reasoning_text', 'text': '整理结论'}]})
        state.read_new()
        snap = state.snapshot(1794971520000 / 1000.0, running=True)
        self.assertFalse(snap['generating'])

    def test_pi_normalizes_usage_tools_and_context_window(self):
        models = self.root / 'agent' / 'models-store.json'
        models.parent.mkdir(parents=True, exist_ok=True)
        models.write_text(json.dumps({
            'opencode-go': {'models': [
                {'id': 'deepseek-v4.1-flash', 'contextWindow': 1000000}]},
        }), encoding='utf-8')
        name = '2026-11-18T14-14-16-111Z_01a1ef02-1f2f-7271-aa8d-898f9ef68abf.jsonl'
        state = self._state('pi', pi_events(), name=name,
                            subdir=os.path.join('agent', 'sessions'))
        snap = state.snapshot(time.time(), running=True, process_running=True)
        self.assertEqual(snap['session_id'], '01a1ef02-1f2f-7271-aa8d-898f9ef68abf')
        self.assertEqual(snap['title'], '删除实时事件流')
        self.assertEqual(snap['project'], 'D:\\agent-bench')
        self.assertEqual(snap['model'], 'deepseek-v4.1-flash')
        self.assertEqual(snap['effort'], 'max')
        self.assertEqual(snap['context_window'], 1000000)
        self.assertEqual(snap['turns'], 1)
        self.assertEqual(snap['tool_calls'], 1)
        self.assertEqual(snap['tool_errors'], 0)
        self.assertEqual(snap['input_tokens'], 2710)   # 1000+200+10 then 1200+300
        self.assertEqual(snap['output_tokens'], 130)
        self.assertEqual(snap['cached_tokens'], 500)
        self.assertEqual(snap['last_input_tokens'], 1500)
        self.assertAlmostEqual(snap['context_ratio'], 0.0015, places=5)
        self.assertEqual(snap['tools'], {'powershell': 1})
        kinds = [event['kind'] for event in snap['events']]
        self.assertIn('prompt', kinds)
        self.assertIn('tool_start', kinds)
        self.assertIn('tool_end', kinds)
        self.assertIn(snap['status'], ('waiting', 'idle'))

    def test_pi_error_response_counts_api_error(self):
        events = pi_events()
        events.append({
            'type': 'message', 'id': 'a3', 'timestamp': '2026-11-18T14:14:30.000Z',
            'message': {'role': 'assistant', 'model': 'deepseek-v4.1-flash',
                        'stopReason': 'error', 'errorMessage': 'Request timed out.',
                        'content': []}})
        state = self._state('pi', events, subdir=os.path.join('agent', 'sessions'))
        snap = state.snapshot(time.time(), running=True, process_running=True)
        self.assertEqual(snap['api_errors'], 1)
        self.assertEqual(snap['tool_errors'], 1)
        self.assertIn('error', [event['kind'] for event in snap['events']])

    def test_incremental_tail_reads_only_new_lines(self):
        state = self._state('workbuddy', workbuddy_events())
        self.assertEqual(state.tool_counts['WebSearch'], 1)
        append_jsonl(state.path, {
            'type': 'function_call', 'sessionId': 's-wb', 'timestamp': 1794971520000,
            'callId': 'c2', 'name': 'Read', 'arguments': '{"path":"a.md"}',
            'providerData': {'messageId': 'm3', 'model': 'deepseek-v4.1-flash-sg'}})
        state.read_new()
        self.assertEqual(state.tool_counts['Read'], 1)
        self.assertEqual(state.tool_counts['WebSearch'], 1)
        self.assertEqual(sum(state.tool_counts.values()), 2)

    def test_duplicate_usage_is_not_double_counted(self):
        events = workbuddy_events()
        events.append(dict(events[4], timestamp=1794971530000))
        state = self._state('workbuddy', events)
        snap = state.snapshot(time.time(), running=True, process_running=True)
        self.assertEqual(snap['output_tokens'], 50)

    def test_failed_tool_counts_as_error_but_not_session_error(self):
        events = workbuddy_events()
        events[5] = dict(events[5], status='failed')
        state = self._state('workbuddy', events)
        snap = state.snapshot(time.time(), running=True, process_running=True)
        self.assertEqual(snap['tool_errors'], 1)
        self.assertIn(snap['status'], ('waiting', 'idle'))

    def test_ended_and_offline_states(self):
        state = self._state('workbuddy', workbuddy_events())
        ended = state.snapshot(time.time(), running=False, process_running=True)
        offline = state.snapshot(time.time(), running=False, process_running=False)
        self.assertEqual(ended['status'], 'ended')
        self.assertEqual(offline['status'], 'offline')

    def test_antigravity_prompt_title_strips_xml_wrappers(self):
        wrapped = (
            '<USER_REQUEST>\n'
            '帮我在平板上安装Google框架以及gemini\n'
            '</USER_REQUEST>\n'
            '<ADDITIONAL_METADATA>\n'
            'The current local time is: 2026-11-29T00:46:57+08:00.\n'
            '</ADDITIONAL_METADATA>'
        )
        events = [
            {'step_index': 0, 'type': 'USER_INPUT', 'status': 'DONE',
             'created_at': '2026-11-29T00:46:58Z', 'content': wrapped},
            {'step_index': 1, 'type': 'PLANNER_RESPONSE', 'status': 'DONE',
             'created_at': '2026-11-29T00:47:05Z', 'model': 'gemini-4-hydrogen-high',
             'input_tokens': 1000, 'cache_read_tokens': 2000, 'output_tokens': 150,
             'content': '已开始检查设备。'},
        ]
        state = self._state('antigravity', events, name='transcript.jsonl', subdir='brain')
        snap = state.snapshot(time.time(), running=True, process_running=True)
        self.assertEqual(snap['title'], '帮我在平板上安装Google框架以及gemini')
        self.assertEqual(snap['model'], 'gemini-4-hydrogen-high')
        self.assertEqual(snap['effort'], 'high')
        self.assertEqual(snap['last_input_tokens'], 3000)

    def test_antigravity_extracts_workspace_cwd_and_strips_at_path_from_title(self):
        events = [
            {'step_index': 0, 'type': 'USER_INPUT', 'status': 'DONE',
             'created_at': '2026-12-21T07:50:00Z',
             'content': r'@[D:\workspace\demo-project] 根据需求文档完成本次任务'},
            {'step_index': 1, 'type': 'PLANNER_RESPONSE', 'status': 'DONE',
             'created_at': '2026-12-21T07:50:05Z', 'model': 'gemini-4-neon-xhigh',
             'input_tokens': 1000, 'output_tokens': 120},
        ]
        state = self._state('antigravity', events, name='transcript.jsonl', subdir='brain')
        snap = state.snapshot(time.time(), running=True, process_running=True)
        self.assertEqual(snap['title'], '根据需求文档完成本次任务')
        self.assertEqual(snap['cwd'], r'D:\workspace\demo-project')

    def test_antigravity_falls_back_to_tool_call_cwd_when_prompt_has_no_at_path(self):
        events = [
            {'step_index': 0, 'type': 'USER_INPUT', 'status': 'DONE',
             'created_at': '2026-12-21T07:50:00Z',
             'content': '检查项目测试'},
            {'step_index': 1, 'type': 'PLANNER_RESPONSE', 'status': 'DONE',
             'created_at': '2026-12-21T07:50:05Z', 'model': 'gemini-4-neon-xhigh',
             'tool_calls': [
                 {'id': 'tc1', 'name': 'list_dir', 'args': {'DirectoryPath': r'D:\workspace\sample-repo'}},
             ]},
        ]
        state = self._state('antigravity', events, name='transcript.jsonl', subdir='brain')
        snap = state.snapshot(time.time(), running=True, process_running=True)
        self.assertEqual(snap['title'], '检查项目测试')
        self.assertEqual(snap['cwd'], r'D:\workspace\sample-repo')


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_scan_prefers_active_session_outside_window(self):
        old = self.root / 'projects' / 'p' / 'aaaa.jsonl'
        write_jsonl(old, [{'type': 'session-meta'}])
        past = time.time() - 7200
        os.utime(old, (past, past))
        recent = self.root / 'projects' / 'p' / 'bbbb.jsonl'
        write_jsonl(recent, [{'type': 'session-meta'}])
        rows = LA.scan_sessions(self.root, window_seconds=60, limit=1,
                                active_ids={'aaaa'})
        self.assertEqual([row['session_id'] for row in rows], ['aaaa'])
        self.assertTrue(rows[0]['active'])

    def test_scan_pi_layout_uses_uuid_from_file_name(self):
        ident = '01a1ef02-1f2f-7271-aa8d-898f9ef68abf'
        path = (self.root / 'agent' / 'sessions' / '--D--agent-bench--' /
                f'2026-11-18T14-14-16-111Z_{ident}.jsonl')
        write_jsonl(path, pi_events())
        rows = LA.scan_sessions(self.root, subdir=os.path.join('agent', 'sessions'),
                                id_sep='_')
        self.assertEqual([row['session_id'] for row in rows], [ident])
        self.assertEqual(rows[0]['project'], '--D--agent-bench--')

    def test_service_builds_pi_source_and_session(self):
        pi_root = self.root / 'pi'
        path = (pi_root / 'agent' / 'sessions' / '--D--agent-bench--' /
                '2026-11-18T14-14-16-111Z_01a1ef02-1f2f-7271-aa8d-898f9ef68abf.jsonl')
        write_jsonl(path, pi_events())
        adapter = LA.Adapter('pi', 'Pi Desktop', ('Pi Agent Desktop.exe',), '.pi',
                             root=pi_root,
                             sessions_subdir=os.path.join('agent', 'sessions'),
                             session_id_sep='_')
        processes = {
            'pi': {'running': True, 'pids': [30], 'main_pid': 30,
                   'exe': 'pi.exe', 'started_at': time.time() - 60,
                   'session_ids': set()},
        }
        with mock.patch.object(LA, 'discover_processes', return_value=processes):
            service = LA.LiveAgentService(adapters=(adapter,), interval=999)
            service.refresh_once()
            snap = service.snapshot()
        self.assertEqual(len(snap['sources']), 1)
        self.assertEqual(snap['sources'][0]['key'], 'pi')
        self.assertEqual(snap['sources'][0]['label'], 'Pi Desktop')
        self.assertEqual(len(snap['agents']), 1)
        self.assertEqual(snap['agents'][0]['agent'], 'pi')
        self.assertEqual(snap['agents'][0]['title'], '删除实时事件流')

    def test_service_builds_sources_agents_and_synthetic_session(self):
        qoder_root = self.root / 'qoder'
        wb_root = self.root / 'workbuddy'
        write_jsonl(qoder_root / 'projects' / 'p' / 's-qoder.jsonl', qoder_events())
        write_jsonl(wb_root / 'projects' / 'p' / 's-wb.jsonl', workbuddy_events())
        adapters = (
            LA.Adapter('qoder', 'Qoder', ('Qoder.exe',), '.qoder', root=qoder_root),
            LA.Adapter('workbuddy', 'WorkBuddy', ('WorkBuddy.exe',), '.workbuddy',
                       root=wb_root),
        )
        processes = {
            'qoder': {'running': True, 'pids': [10], 'main_pid': 10, 'exe': 'q.exe',
                      'started_at': time.time() - 60, 'session_ids': set()},
            'workbuddy': {'running': True, 'pids': [20, 21], 'main_pid': 20,
                          'exe': 'w.exe', 'started_at': time.time() - 60,
                          'session_ids': {'s-wb', 's-missing'}},
        }
        with mock.patch.object(LA, 'discover_processes', return_value=processes):
            service = LA.LiveAgentService(adapters=adapters, interval=999)
            service.refresh_once()
            snap = service.snapshot()
        self.assertEqual(len(snap['sources']), 2)
        self.assertEqual(snap['totals']['running'], 2)
        self.assertEqual(snap['totals']['agents'], 3)  # two journals + one synthetic
        synthetic = [item for item in snap['agents'] if not item['journal']]
        self.assertEqual(len(synthetic), 1)
        self.assertEqual(synthetic[0]['session_id'], 's-missing')
        self.assertTrue(synthetic[0]['running'])
        self.assertIn(snap['agents'][0]['status'], ('waiting', 'idle'))

    def test_codex_ntfs_mtime_lag_and_prompt_and_write_stdin(self):
        import live_monitor as LM
        codex_root = self.root / 'codex'
        sid = '01a269cb-3b1b-70e0-9fac-7c8ff3df6856'
        path = codex_root / 'sessions' / '2026' / '12' / '12' / f'rollout-2026-12-12T18-27-36-{sid}.jsonl'
        now = time.time()
        events = [
            {'type': 'session_meta', 'timestamp': now - 3600,
             'payload': {'id': sid, 'cwd': 'D:/demo', 'model_provider': 'opencode-go'}},
            {'type': 'event_msg', 'timestamp': now - 3599,
             'payload': {'type': 'task_started', 'model_context_window': 950000}},
            {'type': 'response_item', 'timestamp': now - 3598,
             'payload': {'type': 'message', 'role': 'user',
                         'content': [{'type': 'input_text', 'text': '# AGENTS.md instructions\n<INSTRUCTIONS>pref</INSTRUCTIONS>'}]}},
            {'type': 'response_item', 'timestamp': now - 3598,
             'payload': {'type': 'message', 'role': 'user',
                         'content': [{'type': 'input_text', 'text': '<environment_context><cwd>D:/demo</cwd></environment_context>'}]}},
            {'type': 'response_item', 'timestamp': now - 3597,
             'payload': {'type': 'message', 'role': 'user',
                         'content': [{'type': 'input_text', 'text': '# Files mentioned by the user:\n## a: b\n\n## My request:\n修复 Codex 实时监控'}]}},
            {'type': 'turn_context', 'timestamp': now - 3597,
             'payload': {'model': 'deepseek-v4.1-flash', 'effort': 'max'}},
            {'type': 'response_item', 'timestamp': now - 30,
             'payload': {'type': 'reasoning', 'summary': [{'type': 'summary_text', 'text': 'Checking state'}]}},
        ]
        for idx in range(10):
            events.append({
                'type': 'response_item', 'timestamp': now - 20 + idx,
                'payload': {'type': 'function_call', 'call_id': f'ws-{idx}',
                            'name': 'write_stdin', 'arguments': json.dumps({'session_id': 42, 'chars': ''})},
            })
            events.append({
                'type': 'response_item', 'timestamp': now - 19.5 + idx,
                'payload': {'type': 'function_call_output', 'call_id': f'ws-{idx}', 'output': 'ok'},
            })
        for idx in range(5):
            events.append({
                'type': 'response_item', 'timestamp': now - 10 + idx,
                'payload': {'type': 'custom_tool_call', 'call_id': f'ap-{idx}',
                            'name': 'apply_patch',
                            'input': f'*** Begin Patch\n*** Update File: report.py\n+line_{idx} = {idx}\n*** End Patch'},
            })
            events.append({
                'type': 'response_item', 'timestamp': now - 9.8 + idx,
                'payload': {'type': 'custom_tool_call_output', 'call_id': f'ap-{idx}', 'output': 'Success'},
            })
        for idx in range(3):
            events.append({
                'type': 'response_item', 'timestamp': now - 5 + idx,
                'payload': {'type': 'function_call', 'call_id': f'vr-{idx}',
                            'name': 'exec_command', 'arguments': json.dumps({'cmd': 'python verify.py'})},
            })
            events.append({
                'type': 'response_item', 'timestamp': now - 4.8 + idx,
                'payload': {'type': 'function_call_output', 'call_id': f'vr-{idx}', 'output': 'ok' * (idx + 1)},
            })
        write_jsonl(path, events)
        stale_mtime = now - 3600
        os.utime(path, (stale_mtime, stale_mtime))
        adapter = LA.Adapter('codex', 'Codex', ('codex.exe', 'ChatGPT.exe'), '.codex',
                             root=codex_root, sessions_subdir='sessions',
                             session_glob='*/*/*/rollout-*.jsonl')
        processes = {
            'codex': {'running': True, 'pids': [9040], 'main_pid': 9040,
                      'exe': 'ChatGPT.exe', 'started_at': now - 7200, 'session_ids': set()},
        }
        with mock.patch.object(LA, 'discover_processes', return_value=processes):
            service = LA.LiveAgentService(adapters=(adapter,), interval=999)
            service.refresh_once()
            snap = service.snapshot()
        self.assertEqual(len(snap['agents']), 1)
        ag = snap['agents'][0]
        self.assertTrue(ag['running'])
        self.assertNotEqual(ag['status'], 'ended')
        self.assertEqual(ag['title'], '修复 Codex 实时监控')
        self.assertEqual(ag['repeat_calls'], 0)
        self.assertEqual(ag['categories'].get('terminal', 0), 13)
        self.assertEqual(ag['categories'].get('filesystem', 0), 5)
        self.assertTrue(any(ev.get('text') == 'Checking state' for ev in ag['events'] if ev.get('kind') == 'reasoning'))
        selected = LM.select_agent(snap, 'codex', now=now)
        self.assertIsNotNone(selected)
        self.assertEqual(selected['session_id'], sid)

    def test_codex_turn_aborted_clears_generating_and_pending_tools(self):
        codex_root = self.root / 'codex-abort'
        sid = '01a269cb-3b1b-70e0-9fac-000000000001'
        path = codex_root / 'sessions' / '2026' / '12' / '12' / f'rollout-2026-12-12T18-00-00-{sid}.jsonl'
        now = time.time()
        events = [
            {'type': 'session_meta', 'timestamp': now - 20, 'payload': {'id': sid}},
            {'type': 'event_msg', 'timestamp': now - 19, 'payload': {'type': 'task_started'}},
            {'type': 'response_item', 'timestamp': now - 18,
             'payload': {'type': 'function_call', 'call_id': 'c1', 'name': 'exec_command', 'arguments': '{"cmd":"sleep 99"}'}},
            {'type': 'event_msg', 'timestamp': now - 5,
             'payload': {'type': 'turn_aborted', 'reason': 'interrupted'}},
        ]
        write_jsonl(path, events)
        adapter = LA.Adapter('codex', 'Codex', ('codex.exe',), '.codex',
                             root=codex_root, sessions_subdir='sessions',
                             session_glob='*/*/*/rollout-*.jsonl')
        st = LA.SessionState(adapter, path, '12', sid)
        st.read_new()
        snap = st.snapshot(now, running=True, process_running=True)
        self.assertFalse(snap['generating'])
        self.assertEqual(snap['pending'], [])
        self.assertEqual(snap['tool_failures'], 1)



if __name__ == '__main__':
    unittest.main(verbosity=2)
