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

    def test_opencode_v2_db_cache_rate_pending_tool_and_idle_error(self):
        import sqlite3
        import live_monitor as LM
        oc_root = self.root / 'opencode-v2'
        oc_root.mkdir(parents=True, exist_ok=True)
        db = oc_root / 'opencode.db'
        now = time.time()
        now_ms = int(now * 1000)
        con = sqlite3.connect(db)
        con.execute('''CREATE TABLE session_v2 (
            id TEXT, directory TEXT, title TEXT, model TEXT, agent TEXT,
            tokens_input INTEGER, tokens_output INTEGER, tokens_reasoning INTEGER,
            tokens_cache_read INTEGER, tokens_cache_write INTEGER, cost REAL,
            time_created INTEGER, time_updated INTEGER, time_busy INTEGER,
            time_idle INTEGER, idle_outcome TEXT)''')
        con.execute('''CREATE TABLE session_message (
            id TEXT, session_id TEXT, type TEXT, seq INTEGER,
            time_created INTEGER, time_updated INTEGER, data TEXT)''')
        con.execute(
            'INSERT INTO session_v2 VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            ('ses_ok', 'D:/ws', 'Ok Session', '{"id":"beam-contributor","providerID":"opencode-go"}',
             'build', 15000, 300, 1200, 65000, 0, 0.0, now_ms - 10000, now_ms - 1000,
             now_ms - 3000, now_ms - 1000, 'succeeded'),
        )
        con.execute(
            'INSERT INTO session_message VALUES (?,?,?,?,?,?,?)',
            ('m1', 'ses_ok', 'assistant', 1, now_ms - 3000, now_ms - 1000, json.dumps({
                'time': {'created': now_ms - 3000, 'completed': now_ms - 1000},
                'tokens': {'input': 100, 'output': 40, 'reasoning': 60, 'cache': {'read': 9900, 'write': 0}},
                'content': [
                    {'type': 'tool', 'name': 'shell', 'state': {'status': 'running', 'input': {'command': 'echo hi'}}},
                    {'type': 'tool', 'name': 'shell', 'state': {'status': 'error', 'error': 'wc not found', 'input': {'command': 'wc'}}},
                ],
            })),
        )
        con.execute(
            'INSERT INTO session_v2 VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            ('ses_err', 'D:/ws', None, '{"id":"bad-model","providerID":"opencode-go"}',
             'build', 0, 0, 0, 0, 0, 0.0, now_ms - 5000, now_ms - 2000,
             now_ms - 3000, now_ms - 2000, 'failed'),
        )
        con.execute(
            'INSERT INTO session_message VALUES (?,?,?,?,?,?,?)',
            ('m2', 'ses_err', 'idle', 2, now_ms - 2000, now_ms - 2000, json.dumps({
                'outcome': 'failed',
                'error': {'type': 'provider.no-route', 'message': 'Model unavailable: opencode-go/bad-model'},
            })),
        )
        con.commit()
        con.close()

        adapter = LA.Adapter('opencode', 'OpenCode', ('opencode-cli.exe',), '.local/share/opencode',
                             root=oc_root, sessions_subdir='', sqlite_db='opencode.db', kind='Desktop + CLI')
        svc = LA.LiveAgentService(adapters=(adapter,), interval=999)
        items = svc._scan_opencode_db(adapter, now, True, {'main_pid': 100, 'exe': 'opencode-cli.exe'})
        by_sid = {x['session_id']: x for x in items}
        ok = by_sid['ses_ok']
        self.assertEqual(ok['input_tokens'], 80000)
        self.assertEqual(ok['output_tokens'], 1500)
        self.assertAlmostEqual(ok['avg_cache_rate'], 65000 / 80000, places=4)
        self.assertAlmostEqual(ok['last_cache_rate'], 9900 / 10000, places=4)
        self.assertEqual(len(ok['pending']), 1)
        self.assertEqual(ok['pending'][0]['category_label'], LA.CATEGORY_LABELS['terminal'])
        self.assertEqual(ok['status'], 'tool')
        self.assertEqual(LM.derive_session_state(ok, now=now)['task_error'], '')

        err = by_sid['ses_err']
        self.assertEqual(err['status'], 'failed')
        self.assertEqual(err['task_status'], 'failed')
        self.assertEqual(err['api_errors'], 1)
        self.assertIn('Model unavailable', err['task_error'])
        self.assertTrue(LM.is_abnormal_session(err, now=now))

    def test_script_host_matching_and_generic_cache_and_pi_error(self):
        adapters = (
            LA.Adapter('pi', 'Pi Desktop', ('Pi Agent Desktop.exe', 'pi.exe'), '.pi'),
            LA.Adapter('dsh-tui', 'DSH TUI', ('dsh-tui.exe',), '.dsh', kind='CLI'),
        )
        m_pi = LA._match_script_host_adapters(
            adapters, ['node.exe', r'C:\AgentCLI\cli\ai-cli-npm\node_modules\@mariozechner\pi-coding-agent\dist\cli.js', '-p', 'hi']
        )
        self.assertEqual([a.key for a, _ in m_pi], ['pi'])
        # Ordinary node scripts and AgentBench helpers must NEVER trigger false positives
        self.assertEqual(LA._match_script_host_adapters(adapters, ['node.exe', r'D:\app\server.js']), [])
        self.assertEqual(LA._match_script_host_adapters(adapters, ['node.exe', r'D:\bench\app\cli_metadata.cjs']), [])

        # Pi error sets failed turn_status, then subsequent user prompt + normal stop recovers to completed
        pi_root = self.root / 'pi-err-recover'
        now = time.time()
        ev = [
            {'type': 'message', 'timestamp': now - 20, 'message': {'role': 'user', 'content': [{'type': 'text', 'text': 'hi'}]}},
            {'type': 'message', 'timestamp': now - 15, 'message': {'role': 'assistant', 'stopReason': 'error', 'errorMessage': '400 bad model', 'content': []}},
        ]
        pi_path = pi_root / 'agent' / 'sessions' / 's-pi.jsonl'
        write_jsonl(pi_path, ev)
        pi_ad = LA.Adapter('pi', 'Pi Desktop', ('Pi Agent Desktop.exe', 'pi.exe'), '.pi', root=pi_root)
        st = LA.SessionState(pi_ad, pi_path, 'demo', 's-pi')
        st.read_new()
        snap_err = st.snapshot(now, running=False, process_running=False)
        self.assertEqual(snap_err['status'], 'failed')
        self.assertEqual(snap_err['task_status'], 'failed')
        self.assertEqual(snap_err['api_errors'], 1)
        st.consume({'type': 'message', 'timestamp': now - 5, 'message': {'role': 'user', 'content': [{'type': 'text', 'text': 'retry'}]}}, now)
        st.consume({'type': 'message', 'timestamp': now - 2, 'message': {'role': 'assistant', 'stopReason': 'stop', 'content': [{'type': 'text', 'text': 'ok'}]}}, now)
        snap_ok = st.snapshot(now, running=False, process_running=False)
        self.assertEqual(snap_ok['status'], 'completed')
        self.assertEqual(snap_ok['task_error'], '')

        # Generic adapter observes prompt_tokens_details.cached_tokens
        gen_adapter = LA.Adapter('cline', 'Cline CLI', ('cline.exe',), '.cline', root=self.root / 'cline')
        g_path = self.root / 'cline' / 'sessions' / 's1.jsonl'
        write_jsonl(g_path, [
            {'type': 'user', 'timestamp': now - 10, 'content': 'hello'},
            {'type': 'assistant', 'timestamp': now - 5, 'content': 'world',
             'usage': {'prompt_tokens': 1000, 'completion_tokens': 50, 'prompt_tokens_details': {'cached_tokens': 800}}},
        ])
        gs = LA.SessionState(gen_adapter, g_path, 'demo', 's1')
        gs.read_new()
        gsnap = gs.snapshot(now, running=True, process_running=True)
        self.assertAlmostEqual(gsnap['last_cache_rate'], 0.8, places=4)
        self.assertAlmostEqual(gsnap['avg_cache_rate'], 0.8, places=4)

    def test_doubao_work_trajectory_sidecars_profiles_and_user_data_dir(self):
        from datetime import datetime, timezone
        from unittest import mock
        import live_monitor as LM

        # 1. Process cmdline --user-data-dir extraction (both = and space forms)
        self.assertEqual(
            LA._extract_user_data_dir(['Doubao.exe', '--type=crashpad-handler', '--user-data-dir=E:\\Custom Doubao\\User Data']),
            r'E:\Custom Doubao\User Data',
        )
        self.assertEqual(
            LA._extract_user_data_dir(['Doubao.exe', '--user-data-dir', r'D:\Portable\Doubao Data']),
            r'D:\Portable\Doubao Data',
        )

        # 2. RFC3339Nano timestamp parsing
        nano_ts = LA.to_epoch('2026-12-25T15:33:45.02018685Z')
        self.assertIsNotNone(nano_ts)
        self.assertAlmostEqual(nano_ts, datetime(2026, 12, 25, 15, 33, 45, 20186, tzinfo=timezone.utc).timestamp(), places=4)

        # 3. Full Doubao Work layout under non-default --user-data-dir & non-Default profile (Profile 2)
        default_empty = self.root / 'doubao-default-empty'
        default_empty.mkdir(parents=True, exist_ok=True)
        custom_udd = self.root / 'Custom Doubao Data'
        conv_id = '38461955058608130'
        main_sys = custom_udd / 'Profile 2' / '.doubao' / 'agent_mode' / 'workspace' / '.sessions' / conv_id / 'agents' / 'm_0cwrsiLmeWt' / 'system'
        sub_sys = custom_udd / 'Profile 2' / '.doubao' / 'agent_mode' / 'workspace' / '.sessions' / conv_id / 'agents' / 'w_sub1' / 'system'
        main_sys.mkdir(parents=True, exist_ok=True)
        sub_sys.mkdir(parents=True, exist_ok=True)

        now = time.time()
        created_dt = datetime.fromtimestamp(now - 90, tz=timezone.utc)
        turn_dt = datetime.fromtimestamp(now - 60, tz=timezone.utc)
        t1_start = datetime.fromtimestamp(now - 55).astimezone()
        t1_end = datetime.fromtimestamp(now - 52.5).astimezone()
        t2_start = datetime.fromtimestamp(now - 50).astimezone()
        t2_end = datetime.fromtimestamp(now - 46.0).astimezone()
        end_dt = datetime.fromtimestamp(now - 40)

        (main_sys / 'assignment.md').write_text(
            f'# Assignment\n- Agent ID: m_0cwrsiLmeWt\n- Role: main\n- Assigned by: user\n'
            f'- Created: {created_dt.strftime("%Y-%m-%dT%H:%M:%S.%f")}123Z\n\n'
            f'## [{created_dt.strftime("%Y-%m-%dT%H:%M:%S.%f")}123Z] 需求\n你好\n'
            f'## [{turn_dt.strftime("%Y-%m-%dT%H:%M:%S.%f")}456Z] 需求\n帮我检索一下本机文件\n',
            encoding='utf-8',
        )
        (sub_sys / 'assignment.md').write_text(
            '# Assignment\n- Agent ID: w_sub1\n- Role: worker\n- Assigned by: m_0cwrsiLmeWt\n',
            encoding='utf-8',
        )

        traj_lines = [
            {'role': 'assistant', 'content': '你好！有什么可以帮你的吗？'},
            {'role': 'user', 'content': '帮我检索一下本机文件'},
            {
                'role': 'assistant',
                'content': '我先快速扫一下本机常用目录',
                'tool_calls': [
                    {'id': 'tc-ok-1', 'type': 'function', 'function': {'name': 'PowerShell', 'arguments': {'command': 'Get-ChildItem', 'description': '统计常用目录文件数量'}}},
                    {'id': 'tc-fail-2', 'type': 'function', 'function': {'name': 'PowerShell', 'arguments': {'command': 'Get-Item Z:\\nope', 'description': '检查不存在路径'}}},
                ],
            },
            {'role': 'tool', 'tool_call_id': 'tc-ok-1', 'content': "Command 'Get-ChildItem' exited with code 0. stdout: Desktop 22 files"},
            {'role': 'tool', 'tool_call_id': 'tc-fail-2', 'content': "Command 'Get-Item Z:\\nope' exited with code 1. stderr: not found"},
        ]
        write_jsonl(main_sys / 'trajectory.jsonl', traj_lines)
        write_jsonl(sub_sys / 'trajectory.jsonl', [{'role': 'user', 'content': 'subtask'}])

        infra_dir = custom_udd / 'sdk_storage' / 'log' / 'agent_infra'
        infra_dir.mkdir(parents=True, exist_ok=True)
        (infra_dir / 'agent_infra_20261225_100.log').write_text('\n'.join([
            f'[{t1_start.isoformat(timespec="milliseconds")}](100|1)[I][agent_infra_object.cpp:63] agent_infra invoke, method=local_runtime:shell:run_task, sdk_call_id={{"conversation_id":"{conv_id}","tcid":"tc-ok-1"}}, task_id=55',
            f'[{t1_end.isoformat(timespec="milliseconds")}](100|1)[I][agent_infra.cpp:110] agent_infra invoke result, task_id=55, result_bytes=200, ok=true, category=0, code=0, sub_code=0',
            f'[{t2_start.isoformat(timespec="milliseconds")}](100|1)[I][agent_infra_object.cpp:63] agent_infra invoke, method=local_runtime:shell:run_task, sdk_call_id={{"conversation_id":"{conv_id}","tcid":"tc-fail-2"}}, task_id=56',
            f'[{t2_end.isoformat(timespec="milliseconds")}](100|1)[I][agent_infra.cpp:110] agent_infra invoke result, task_id=56, result_bytes=50, ok=false, category=1, code=1, sub_code=0',
        ]) + '\n', encoding='utf-8')

        fe_log = custom_udd / 'sdk_storage' / 'log' / f'saman_frontend_{end_dt.year}.{end_dt.strftime("%m%d")}.0.log'
        send_dt = datetime.fromtimestamp(now - 60)
        fe_log.write_text('\n'.join([
            f'[9708:1:{send_dt.strftime("%m%d/%H%M%S")}.100:INFO:FRONTEND(0)] "[webview][flow-web][logifier-report]: {json.dumps({"eventName": "on_message_sending_start", "meta": {"conversation_id": conv_id}})}"',
            f'[9708:1:{end_dt.strftime("%m%d/%H%M%S")}.200:INFO:FRONTEND(0)] "[webview][flow-web][logifier-report]: {json.dumps({"eventName": "on_message_session_end", "meta": {"conversation_id": conv_id, "receive_message_id": "m1", "agent_error": "0", "receive_err": "", "cancel_source": ""}})}"',
        ]) + '\n', encoding='utf-8')

        adapter = LA.Adapter(
            'doubao', '豆包', ('Doubao.exe',), 'Doubao',
            root=default_empty, sessions_subdir='',
            session_glob='*/.doubao/agent_mode/workspace/.sessions/*/agents/*/system/trajectory.jsonl',
            kind='Desktop',
        )
        proc_map = {
            'doubao': {
                'running': True, 'pids': [9708], 'main_pid': 9708,
                'exe': r'D:\Apps\Doubao\Application\app\Doubao.exe',
                'exes': [r'D:\Apps\Doubao\Application\app\Doubao.exe'],
                'started_at': now - 300, 'session_ids': set(),
                'user_data_dirs': [str(custom_udd)],
            }
        }
        svc = LA.LiveAgentService(adapters=(adapter,), interval=999)
        with mock.patch.object(LA, 'discover_processes', return_value=proc_map):
            svc.refresh_once()
        snap = svc.snapshot()
        by_sid = {a['session_id']: a for a in snap['agents']}
        self.assertIn(conv_id, by_sid)
        self.assertIn(f'{conv_id}:w_sub1', by_sid)

        main = by_sid[conv_id]
        self.assertTrue(main['running'])
        self.assertEqual(main['title'], '帮我检索一下本机文件')
        self.assertEqual(main['project'], 'Profile 2')
        self.assertEqual(main['turns'], 1)
        self.assertEqual(main['tool_calls'], 2)
        self.assertEqual(main['tool_successes'], 1)
        self.assertEqual(main['tool_failures'], 1)
        self.assertEqual(main['pending'], [])
        self.assertEqual(main['categories'].get('terminal'), 2)
        self.assertAlmostEqual(main['tool_busy_seconds'], 6.5, delta=0.15)
        self.assertAlmostEqual(main['tool_avg_seconds'], 3.25, delta=0.1)
        self.assertFalse(main['generating'])
        self.assertEqual(main['api_errors'], 0)
        self.assertEqual(main['task_error'], '')
        self.assertIsNone(main['model_tps'])
        self.assertIsNone(main['last_cache_rate'])
        self.assertIsNone(main['context_ratio'])
        # Visible in Live Monitor while Doubao is running
        selected = LM.select_agent(snap, 'auto', now=now)
        self.assertIsNotNone(selected)
        self.assertEqual(selected['agent'], 'doubao')
        # Display root reflects dynamic --user-data-dir
        self.assertEqual(Path(snap['sources'][0]['root']), custom_udd)

        # Now append a failed turn in saman_frontend with a duplicate launcher echo 0.7s later -> must count api_errors once
        err_start = datetime.fromtimestamp(now - 20)
        err_end1 = datetime.fromtimestamp(now - 10)
        err_end2 = datetime.fromtimestamp(now - 9)
        with fe_log.open('a', encoding='utf-8') as fh:
            fh.write(f'[9708:1:{err_start.strftime("%m%d/%H%M%S")}.000:INFO:FRONTEND(0)] "[webview][flow-web][logifier-report]: {json.dumps({"eventName": "on_message_sending_start", "meta": {"conversation_id": conv_id}})}"\n')
            fh.write(f'[9708:1:{err_end1.strftime("%m%d/%H%M%S")}.100:INFO:FRONTEND(0)] "[webview][flow-web][logifier-report]: {json.dumps({"eventName": "on_message_session_end", "meta": {"conversation_id": conv_id, "receive_message_id": "m2", "agent_error": "5001", "receive_err": "upstream timeout", "cancel_source": ""}})}"\n')
            fh.write(f'[9708:1:{err_end2.strftime("%m%d/%H%M%S")}.800:INFO:FRONTEND(0)] "[webview][flow-web][logifier-report]: {json.dumps({"eventName": "on_message_session_end", "meta": {"conversation_id": conv_id, "receive_message_id": "m2", "agent_error": "0", "receive_err": "", "cancel_source": ""}})}"\n')
        with mock.patch.object(LA, 'discover_processes', return_value=proc_map):
            svc.refresh_once()
            svc.refresh_once()
        err_snap = {a['session_id']: a for a in svc.snapshot()['agents']}[conv_id]
        self.assertEqual(err_snap['status'], 'timeout')
        self.assertEqual(err_snap['api_errors'], 1)
        self.assertIn('upstream timeout', err_snap['task_error'])

    def test_standard_env_data_roots_and_generic_tool_role(self):
        from unittest import mock
        import agent_registry as AR

        codex_env = self.root / 'env-codex'
        claude_env = self.root / 'env-claude'
        pi_env = self.root / 'env-pi-agent'
        xdg_data = self.root / 'env-xdg-data'
        doubao_env = self.root / 'env-doubao'
        for d in (codex_env / 'sessions' / '2026' / '12' / '25', claude_env / 'projects', pi_env / 'sessions' / 'proj', xdg_data / 'opencode', doubao_env):
            d.mkdir(parents=True, exist_ok=True)
        (pi_env / 'models.json').write_text(json.dumps({
            'providers': {'custom': {'models': [{'id': 'beam-custom', 'contextWindow': 524288}]}}
        }), encoding='utf-8')
        write_jsonl(pi_env / 'sessions' / 'proj' / '2026-12-25_pi-env-sess.jsonl', [
            {'type': 'model_change', 'timestamp': time.time() - 10, 'modelId': 'beam-custom'},
            {'type': 'message', 'timestamp': time.time() - 5, 'message': {'role': 'user', 'content': [{'type': 'text', 'text': 'hello env pi'}]}},
        ])

        env_patch = {
            'CODEX_HOME': str(codex_env),
            'CLAUDE_CONFIG_DIR': str(claude_env),
            'PI_CODING_AGENT_DIR': str(pi_env),
            'XDG_DATA_HOME': str(xdg_data),
            'DOUBAO_USER_DATA_DIR': str(doubao_env),
        }
        with mock.patch.dict(os.environ, env_patch, clear=False):
            by_key = {a.key: a for a in LA.ADAPTERS}
            self.assertEqual(by_key['codex'].data_root, codex_env)
            self.assertEqual(by_key['claude'].data_root, claude_env)
            self.assertEqual(by_key['pi'].data_root, pi_env)
            self.assertEqual(by_key['pi'].sessions_root, pi_env / 'sessions')
            self.assertEqual(by_key['opencode'].data_root, xdg_data / 'opencode')
            self.assertEqual(LA.pi_model_window(pi_env, 'beam-custom'), 524288)
            self.assertEqual(AR._env_data_root('doubao'), doubao_env)

            # LiveAgentService scans PI_CODING_AGENT_DIR/sessions automatically
            svc = LA.LiveAgentService(adapters=(by_key['pi'],), interval=999)
            with mock.patch.object(LA, 'discover_processes', return_value={'pi': {'running': True, 'pids': [1], 'main_pid': 1, 'exe': 'pi.exe', 'exes': ['pi.exe'], 'session_ids': set(), 'user_data_dirs': []}}):
                svc.refresh_once()
            pi_agents = svc.snapshot()['agents']
            self.assertEqual(len(pi_agents), 1)
            self.assertEqual(pi_agents[0]['title'], 'hello env pi')
            self.assertEqual(pi_agents[0]['context_window'], 524288)

        # Generic adapter handles OpenAI Chat role='tool' + tool_call_id cleanly
        now = time.time()
        gen_adapter = LA.Adapter('custom-chat', 'Custom Chat', ('custom.exe',), '.custom', root=self.root / 'custom-chat')
        g_path = self.root / 'custom-chat' / 'sessions' / 'c1.jsonl'
        write_jsonl(g_path, [
            {'role': 'user', 'timestamp': now - 10, 'content': 'run check'},
            {'role': 'assistant', 'timestamp': now - 8, 'tool_calls': [
                {'id': 'c-1', 'type': 'function', 'function': {'name': 'bash', 'arguments': {'cmd': 'ls'}}},
                {'id': 'c-2', 'type': 'function', 'function': {'name': 'bash', 'arguments': {'cmd': 'bad'}}},
            ]},
            {'role': 'tool', 'timestamp': now - 6, 'tool_call_id': 'c-1', 'content': "Command 'ls' exited with code 0. stdout: ok"},
            {'role': 'tool', 'timestamp': now - 4, 'tool_call_id': 'c-2', 'content': "Command 'bad' exited with code 2. stderr: boom"},
        ])
        st = LA.SessionState(gen_adapter, g_path, 'demo', 'c1')
        st.read_new()
        snap = st.snapshot(now, running=True, process_running=True)
        self.assertEqual(snap['tool_calls'], 2)
        self.assertEqual(snap['tool_successes'], 1)
        self.assertEqual(snap['tool_failures'], 1)
        self.assertEqual(snap['pending'], [])

    def test_workbuddy_v5_app_process_and_model_calls_duration(self):
        by_key = {a.key: a for a in LA.ADAPTERS}
        self.assertIn('WorkBuddy-app.exe', by_key['workbuddy'].process_names)
        self.assertIn('WorkBuddyAI-app.exe', by_key['workbuddy-ai'].process_names)
        ch_wb, _, _ = LA._classify_runtime_channel(
            by_key['workbuddy'], [r'D:\app\WorkBuddy\versions\5.13.2\WorkBuddy-app.exe']
        )
        self.assertEqual(ch_wb, 'desktop')
        ch_wbai, _, _ = LA._classify_runtime_channel(
            by_key['workbuddy-ai'], [r'D:\app\WorkBuddyAI\versions\5.12.5\WorkBuddyAI-app.exe']
        )
        self.assertEqual(ch_wbai, 'desktop')

        # WorkBuddy 5.13.2 rawUsage.model_calls[].duration_ms produces exact model_last_tps
        wb_root = self.root / 'wb-v5'
        wb_path = wb_root / 'projects' / 'demo' / 'wb-sess.jsonl'
        now = time.time()
        write_jsonl(wb_path, [
            {'type': 'message', 'role': 'user', 'timestamp': now - 10,
             'providerData': {'startsNewUserRequest': True},
             'content': [{'type': 'input_text', 'text': 'check files'}]},
            {'type': 'function_call', 'timestamp': now - 5, 'callId': 'c1', 'name': 'Bash',
             'arguments': {'cmd': 'dir'},
             'providerData': {
                 'model': 'deepseek-v4.1-flash', 'messageId': 'm1',
                 'rawUsage': {
                     'prompt_tokens': 35000, 'completion_tokens': 350,
                     'prompt_tokens_details': {'cached_tokens': 28000},
                     'model_calls': [{'attempt_no': 1, 'duration_ms': 3500, 'result': 'success', 'output_tokens': 350}],
                 },
             }},
            {'type': 'function_call_result', 'timestamp': now - 3, 'callId': 'c1', 'status': 'success', 'output': 'ok'},
        ])
        wb_ad = LA.Adapter('workbuddy', 'WorkBuddy', ('WorkBuddy.exe', 'WorkBuddy-app.exe'), '.workbuddy', root=wb_root)
        st = LA.SessionState(wb_ad, wb_path, 'demo', 'wb-sess')
        st.read_new()
        snap = st.snapshot(now, running=True, process_running=True)
        self.assertAlmostEqual(snap['model_last_tps'], 100.0, places=2)
        self.assertAlmostEqual(snap['last_cache_rate'], 0.8, places=4)


if __name__ == '__main__':
    unittest.main(verbosity=2)
