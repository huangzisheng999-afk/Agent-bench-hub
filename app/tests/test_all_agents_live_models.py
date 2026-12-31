"""Tests for all 13 local Agent/CLI adapters and real-time vs default model parameter display."""
from __future__ import annotations

import json
import sqlite3
import time
import tkinter as tk
from pathlib import Path
from unittest.mock import patch

import pytest

import bench_core as BC
import live_agents as LA
import live_monitor as LM
import presentation as P
import ui_agent_cards as AC
from ui_live_scene import LiveScene
from ui_monitor import MonitorPage
import ui_theme as T

EXPECTED_AGENTS = (
    'codex', 'claude', 'antigravity', 'qoder', 'codebuddy',
    'workbuddy', 'workbuddy-ai', 'pi', 'opencode', 'dsh',
    'zcode', 'trae-cn', 'ollama',
)


def _tk_root():
    root = getattr(tk, '_default_root', None)
    if root is None:
        root = tk.Tk()
        root.withdraw()
    return root


def test_all_13_agents_registered_consistently_across_modules():
    assert tuple(BC.AGENTS.keys()) == EXPECTED_AGENTS
    assert set(BC.AGENT_KINDS.keys()) == set(EXPECTED_AGENTS)
    assert set(P.AGENT_NAMES.keys()) >= set(EXPECTED_AGENTS)
    assert set(T.AGENT_COLORS.keys()) >= set(EXPECTED_AGENTS)
    assert tuple(a.key for a in LA.ADAPTERS) == EXPECTED_AGENTS
    # Model display name preserves real unknown model IDs instead of masking them
    assert P.model_name('gpt-6.2-sol') == 'GPT-6.2 Sol'
    assert P.model_name('custom-model-x1') == 'custom-model-x1'


def test_codex_session_parser_extracts_live_model_and_params(tmp_path):
    adapter = LA.Adapter('codex', 'Codex', ('codex.exe',), '.codex',
                         root=tmp_path, sessions_subdir='sessions',
                         session_glob='*/*/*/rollout-*.jsonl')
    p = tmp_path / 'sessions' / '2026' / '11' / '28' / 'rollout-2026-11-28T17-00-00-01a22174-7b89-7201-976b-a001865ad941.jsonl'
    p.parent.mkdir(parents=True, exist_ok=True)
    now_s = time.time()
    events = [
        {'type': 'session_meta', 'timestamp': now_s - 20, 'payload': {
            'session_id': '01a22174-7b89-7201-976b-a001865ad941',
            'cwd': 'D:/agent-bench', 'model_provider': 'openai_http'}},
        {'type': 'turn_context', 'timestamp': now_s - 18, 'payload': {
            'model': 'gpt-6-luna', 'effort': 'max', 'approval_policy': 'never',
            'sandbox_policy': {'type': 'danger-full-access'},
            'collaboration_mode': {'mode': 'default', 'settings': {'reasoning_effort': 'max'}}}},
        {'type': 'event_msg', 'timestamp': now_s - 15, 'payload': {
            'type': 'task_started', 'model_context_window': 258400}},
        {'type': 'response_item', 'timestamp': now_s - 11, 'payload': {
            'type': 'custom_tool_call', 'call_id': 'c1', 'name': 'exec', 'input': 'pytest -q'}},
        {'type': 'token_usage_record', 'timestamp': now_s - 10, 'payload': {
            'response_id': 'resp-c1',
            'usage': {'input_tokens': 25840, 'cached_input_tokens': 12000, 'output_tokens': 250}}},
        {'type': 'response_item', 'timestamp': now_s - 9, 'payload': {
            'type': 'custom_tool_call_output', 'call_id': 'c1', 'output': 'ok'}},
        {'type': 'event_msg', 'ordinal': 8, 'timestamp': now_s - 8, 'payload': {
            'type': 'token_count', 'info': {
                'model_context_window': 258400,
                'last_token_usage': {'input_tokens': 25840, 'cached_input_tokens': 12000, 'output_tokens': 250}}}},
        {'type': 'event_msg', 'ordinal': 9, 'timestamp': now_s - 4, 'payload': {
            'type': 'token_count', 'info': {
                'model_context_window': 258400,
                'last_token_usage': {'input_tokens': 51680, 'cached_input_tokens': 24000, 'output_tokens': 250}}}},
    ]
    p.write_text('\n'.join(json.dumps(e) for e in events) + '\n', encoding='utf-8')
    rows = LA.scan_sessions(tmp_path, subdir='sessions', session_glob='*/*/*/rollout-*.jsonl')
    assert len(rows) == 1
    assert rows[0]['session_id'] == '01a22174-7b89-7201-976b-a001865ad941'
    st = LA.SessionState(adapter, rows[0]['path'], rows[0]['project'], rows[0]['session_id'])
    st.read_new()
    snap = st.snapshot(now_s, running=True, process_running=True)
    assert snap['model'] == 'gpt-6-luna'
    assert snap['effort'] == 'max'
    assert snap['context_window'] == 258400
    assert snap['context_ratio'] == pytest.approx(0.2, rel=1e-2)
    assert snap['output_tokens'] == 500
    assert snap['model_last_tps'] == pytest.approx(50.0, rel=1e-2)
    assert snap['live_params']['sandbox'] == 'danger-full-access'
    assert snap['live_params']['approval'] == 'never'
    assert snap['tool_calls'] == 1


def test_claude_antigravity_zcode_dsh_and_opencode_parsers(tmp_path):
    now_s = time.time()

    # Claude CLI
    claude_ad = LA.Adapter('claude', 'Claude CLI', ('claude.exe',), '.claude', root=tmp_path / 'cl')
    cl_file = tmp_path / 'cl' / 'projects' / 'p1' / 's1.jsonl'
    cl_file.parent.mkdir(parents=True, exist_ok=True)
    cl_file.write_text('\n'.join(json.dumps(e) for e in [
        {'type': 'api-request', 'timestamp': now_s - 10, 'params': {
            'model': 'gemini-4-argon', 'max_tokens': 64000, 'temperature': 0.3,
            'thinking': {'type': 'adaptive'}, 'output_config': {'effort': 'max'}}},
        {'type': 'assistant', 'timestamp': now_s - 5, 'message': {
            'id': 'm1', 'model': 'gemini-4-argon',
            'usage': {'input_tokens': 2000, 'output_tokens': 250, 'cache_read_input_tokens': 500, 'service_tier': 'standard'},
            'content': [{'type': 'text', 'text': 'ready'}]}},
    ]) + '\n', encoding='utf-8')
    cl_st = LA.SessionState(claude_ad, cl_file, 'p1', 's1')
    cl_st.read_new()
    cl_snap = cl_st.snapshot(now_s, running=True)
    assert cl_snap['model'] == 'gemini-4-argon'
    assert cl_snap['effort'] == 'max'
    assert cl_snap['live_params']['max_output_tokens'] == 64000
    assert cl_snap['live_params']['thinking_mode'] == 'adaptive'
    assert cl_snap['live_params']['temperature'] == 0.3
    assert cl_snap['live_params']['service_tier'] == 'standard'

    # Antigravity
    agy_ad = LA.Adapter('antigravity', 'Antigravity', ('Antigravity.exe',), '.gemini/antigravity',
                        root=tmp_path / 'agy', sessions_subdir='brain',
                        session_glob='*/.system_generated/logs/transcript.jsonl')
    agy_file = tmp_path / 'agy' / 'brain' / 'conv-1' / '.system_generated' / 'logs' / 'transcript.jsonl'
    agy_file.parent.mkdir(parents=True, exist_ok=True)
    agy_file.write_text('\n'.join(json.dumps(e) for e in [
        {'type': 'USER_INPUT', 'step_index': 0, 'created_at': now_s - 12, 'content': '测试接入'},
        {'type': 'GENERIC', 'step_index': 1, 'created_at': now_s - 8, 'content': 'running tool'},
        {'type': 'PLANNER_RESPONSE', 'step_index': 2, 'created_at': now_s - 4,
         'model': 'gemini-4-neon-high', 'input_tokens': 12000, 'output_tokens': 400,
         'cache_read_tokens': 4000, 'thinking': 'ok', 'tool_calls': [{'name': 'read_file'}]},
    ]) + '\n', encoding='utf-8')
    agy_rows = LA.scan_sessions(tmp_path / 'agy', subdir='brain',
                                session_glob='*/.system_generated/logs/transcript.jsonl')
    assert len(agy_rows) == 1 and agy_rows[0]['session_id'] == 'conv-1'
    agy_st = LA.SessionState(agy_ad, agy_file, 'conv-1', 'conv-1')
    agy_st.read_new()
    agy_snap = agy_st.snapshot(now_s, running=True)
    assert agy_snap['model'] == 'gemini-4-neon-high'
    assert agy_snap['effort'] == 'high'
    assert agy_snap['last_input_tokens'] == 16000
    assert agy_snap['context_window'] is None
    assert agy_snap['context_window_source'] == 'unknown'
    assert agy_snap['context_ratio'] is None
    assert agy_snap['model_last_tps'] == pytest.approx(100.0, rel=1e-2)
    assert agy_snap['live_params']['thinking_mode'] == 'adaptive'
    assert agy_snap['tool_calls'] == 1

    # When Antigravity has a real local config window, SessionState reads it instead of hardcoding
    (tmp_path / 'agy' / 'settings.json').write_text(json.dumps({'contextWindow': 750000}), encoding='utf-8')
    agy_snap_cfg = agy_st.snapshot(now_s, running=True)
    assert agy_snap_cfg['context_window'] == 750000
    assert agy_snap_cfg['context_window_source'] == 'config'
    assert agy_snap_cfg['context_ratio'] == pytest.approx(16000 / 750000, rel=1e-3)

    # ZCode
    zc_ad = LA.Adapter('zcode', 'ZCode', ('ZCode.exe',), '.zcode', root=tmp_path / 'zc')
    zc_file = tmp_path / 'zc' / 'cli' / 'rollout' / 'model-io-sess1.jsonl'
    zc_file.parent.mkdir(parents=True, exist_ok=True)
    zc_file.write_text(json.dumps({
        'type': 'model_io', 'completedAt': now_s - 3, 'durationMs': 4000,
        'model': {'modelId': 'GLM-5.3-Flash', 'providerId': 'account:zai-start-plan'},
        'request': {'body': {'temperature': 0.5, 'max_tokens': 16384}},
        'response': {'usage': {'inputTokens': 5000, 'outputTokens': 320, 'cacheReadTokens': 1000}},
    }) + '\n', encoding='utf-8')
    zc_st = LA.SessionState(zc_ad, zc_file, 'rollout', 'sess1')
    zc_st.read_new()
    zc_snap = zc_st.snapshot(now_s, running=True)
    assert zc_snap['model'] == 'GLM-5.3-Flash'
    assert zc_snap['live_params']['temperature'] == 0.5
    assert zc_snap['live_params']['max_output_tokens'] == 16384

    # DSH (.jsonl.zstd)
    from compression import zstd
    dsh_ad = LA.Adapter('dsh', 'DeepSeek Harness', ('DSH Tauri.exe',), '.dsh',
                        root=tmp_path / 'dsh', sessions_subdir='sessions',
                        session_glob='*/*/session.v4.jsonl.zstd', zstd_sessions=True)
    dsh_file = tmp_path / 'dsh' / 'sessions' / 'proj' / 'sid1' / 'session.v4.jsonl.zstd'
    dsh_file.parent.mkdir(parents=True, exist_ok=True)
    dsh_lines = '\n'.join(json.dumps(e) for e in [
        {'type': 'session', 'id': 'sid1', 'cwd': 'D:/work'},
        {'type': 'sandbox/mode', 'time': now_s - 10, 'data': {'mode': 'workspace-write'}},
        {'type': 'approval/policy', 'time': now_s - 10, 'data': {'policy': 'ask'}},
        {'type': 'request/header', 'time': now_s - 9, 'data': {'header': {'config': {
            'provider': 'deepseek-official', 'model': 'deepseek-v4-flash',
            'maxTokens': 65536, 'reasoningEffort': 'high', 'temperature': 0.2}}}},
        {'type': 'assistant/message', 'time': now_s - 4, 'seq': 5, 'data': {
            'usage': {'inputTokens': 2400, 'outputTokens': 420, 'cacheReadTokens': 600}}},
    ]) + '\n'
    dsh_file.write_bytes(zstd.compress(dsh_lines.encode('utf-8')))
    dsh_st = LA.SessionState(dsh_ad, dsh_file, 'proj', 'sid1')
    dsh_st.read_new()
    dsh_snap = dsh_st.snapshot(now_s, running=True)
    assert dsh_snap['model'] == 'deepseek-v4-flash'
    assert dsh_snap['effort'] == 'high'
    assert dsh_snap['live_params']['sandbox'] == 'workspace-write'
    assert dsh_snap['live_params']['temperature'] == 0.2

    # OpenCode (SQLite read-only)
    oc_root = tmp_path / 'oc'
    oc_root.mkdir(parents=True, exist_ok=True)
    db = oc_root / 'opencode.db'
    con = sqlite3.connect(db)
    con.execute(
        'CREATE TABLE session_v2 (id TEXT, directory TEXT, title TEXT, model TEXT, '
        'agent TEXT, tokens_input INT, tokens_output INT, tokens_cache_read INT, '
        'cost REAL, time_created INT, time_updated INT, time_busy INT, time_idle INT, idle_outcome TEXT)'
    )
    con.execute(
        'INSERT INTO session_v2 VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
        ('ses_1', 'D:/proj', '测试任务', '{"id":"deepseek-v4.1-flash","providerID":"opencode-go","variant":"max"}',
         'build', 12000, 1800, 4000, 0.0, int((now_s - 30) * 1000), int((now_s - 5) * 1000),
         int((now_s - 6) * 1000), None, None)
    )
    con.commit()
    con.close()
    oc_ad = LA.Adapter('opencode', 'OpenCode', ('OpenCode.exe',), '.local/share/opencode',
                       root=oc_root, sessions_subdir='', sqlite_db='opencode.db')
    svc = LA.LiveAgentService(adapters=(oc_ad,))
    with patch.object(LA, 'discover_processes', return_value={'opencode': {'running': True, 'main_pid': 777, 'pids': [777], 'session_ids': set()}}):
        svc.refresh_once()
        snap = svc.snapshot()
    assert len(snap['agents']) == 1
    assert snap['agents'][0]['model'] == 'deepseek-v4.1-flash'
    assert snap['agents'][0]['effort'] == 'max'
    assert snap['agents'][0]['running'] is True


def test_resolve_agent_model_state_switches_between_live_and_default():
    default_cfg = {
        'agent': 'codex', 'label': 'Codex', 'kind': 'Desktop + CLI', 'installed': True,
        'cli_version': 'codex-cli 0.163.0', 'config_source': '~/.codex/config.toml',
        'provider': 'openai_http', 'protocol': 'OpenAI Responses',
        'request_model': 'gpt-6.2-sol', 'default_model': 'gpt-6.2-sol',
        'context_window': 475000, 'max_output_tokens': 128000,
        'reasoning_effort': 'high', 'thinking_mode': 'adaptive',
        'runtime_params': {'service_tier': 'default'},
        'captured_at': '2026-11-28T17:00:00+08:00',
    }
    now_s = time.time()
    live_running = {
        'sources': [{'key': 'codex', 'running': True, 'main_pid': 8800, 'running_sessions': 1}],
        'agents': [{
            'agent': 'codex', 'running': True, 'status': 'thinking', 'status_text': '模型生成中',
            'model': 'gpt-6-luna', 'effort': 'max', 'context_window': 258400,
            'context_ratio': 0.35, 'last_input_tokens': 90440, 'model_last_tps': 96.4,
            'last_event_at': now_s - 2,
            'live_params': {'sandbox': 'danger-full-access', 'approval': 'never'},
        }],
    }
    # Running -> shows live running model & live parameters
    res_live = BC.resolve_agent_model_state(default_cfg, live_running)
    assert res_live['runtime_active'] is True
    assert res_live['model_source'] == 'live'
    assert res_live['active_model'] == 'gpt-6-luna'
    assert res_live['default_model'] == 'gpt-6.2-sol'
    assert res_live['context_window'] == 258400
    assert res_live['context_ratio'] == pytest.approx(0.35)
    assert res_live['reasoning_effort'] == 'max'
    assert res_live['runtime_params']['sandbox'] == 'danger-full-access'
    assert res_live['live_tps'] == pytest.approx(96.4)
    assert res_live['live_pid'] == 8800

    # Stopped -> strictly falls back to default model & default parameters (never stale live model)
    live_stopped = {
        'sources': [{'key': 'codex', 'running': False, 'main_pid': None, 'running_sessions': 0}],
        'agents': [{
            'agent': 'codex', 'running': False, 'status': 'offline',
            'model': 'gpt-6-luna', 'effort': 'max', 'context_window': 258400,
            'live_params': {'sandbox': 'danger-full-access'},
        }],
    }
    res_def = BC.resolve_agent_model_state(default_cfg, live_stopped)
    assert res_def['runtime_active'] is False
    assert res_def['model_source'] == 'default'
    assert res_def['active_model'] == 'gpt-6.2-sol'
    assert res_def['context_window'] == 475000
    assert res_def['reasoning_effort'] == 'high'
    assert 'sandbox' not in res_def['runtime_params']
    assert res_def['runtime_status_text'] == '未运行 · 默认模型'


def test_agent_config_card_renders_live_and_default_transitions():
    root = _tk_root()
    try:
        card = AC.AgentConfigCard(root, 'codex', scale=1.0)
        card._size = (310, 420)
        # Default (stopped) state
        card.update_snapshot({
            'agent': 'codex', 'kind': 'Desktop + CLI', 'installed': True,
            'cli_version': 'codex-cli 0.163.0', 'active_model': 'gpt-6.2-sol',
            'default_model': 'gpt-6.2-sol', 'provider': 'openai_http',
            'protocol': 'OpenAI Responses', 'context_window': 475000,
            'max_output_tokens': 128000, 'reasoning_effort': 'high',
            'runtime_active': False, 'runtime_state': 'stopped',
            'model_source': 'default', 'runtime_status_text': '未运行 · 默认模型',
        })
        card._render()
        assert card.runtime_text == '未运行'
        assert card.source_mode_text == '默认模型'
        assert card.values['model'] == 'GPT-6.2 Sol'
        texts_def = [card.itemcget(i, 'text') for i in card.find_all() if card.type(i) == 'text']
        assert '默认模型' in texts_def

        # Live (running) state with different model
        card.update_snapshot({
            'agent': 'codex', 'kind': 'Desktop + CLI', 'installed': True,
            'cli_version': 'codex-cli 0.163.0', 'active_model': 'gpt-6-luna',
            'default_model': 'gpt-6.2-sol', 'provider': 'openai_http',
            'protocol': 'OpenAI Responses', 'context_window': 258400,
            'context_ratio': 0.284, 'max_output_tokens': 128000,
            'reasoning_effort': 'max', 'thinking_mode': 'adaptive',
            'runtime_params': {'sandbox': 'danger-full-access', 'approval': 'never'},
            'runtime_active': True, 'runtime_state': 'running',
            'model_source': 'live', 'runtime_status_text': '运行中 · 模型生成中',
            'live_tps': 98.6, 'live_pid': 11840, 'live_sessions': 1,
        })
        card._render()
        assert card.runtime_text == '● 运行中'
        assert card.source_mode_text == '实时模型'
        assert 'GPT-6 Luna' in card.values['model']
        assert '默认 GPT-6.2 Sol' in card.values['model']
        assert '258,400 · 已用 28.4%' == card.values['context']
        assert '98.6 tok/s' in card.values['telemetry']
        texts_live = [card.itemcget(i, 'text') for i in card.find_all() if card.type(i) == 'text']
        assert '运行模型' in texts_live
        # Only the 2 footer RoundButtons are native child widgets
        assert len(card.winfo_children()) == 2
    finally:
        for child in list(root.winfo_children()):
            child.destroy()


def test_session_switcher_in_monitor_page_and_live_scene():
    root = _tk_root()
    try:
        now_s = time.time()
        snap = {
            'sources': [
                {'key': 'antigravity', 'label': 'Antigravity', 'running': True,
                 'session_count': 2, 'running_sessions': 2, 'last_event_at': now_s - 2},
                {'key': 'codex', 'label': 'Codex', 'running': True,
                 'session_count': 1, 'running_sessions': 1, 'last_event_at': now_s - 5},
            ],
            'agents': [
                {'id': 'antigravity:s1', 'agent': 'antigravity', 'agent_label': 'Antigravity',
                 'session_id': 's1', 'title': '会话一号', 'model': 'gemini-4-hydrogen-high',
                 'running': True, 'journal': True, 'status': 'thinking', 'status_text': '模型生成中',
                 'last_event_at': now_s - 2, 'started_at': now_s - 100,
                 'model_last_tps': 88.4, 'model_tps': 82.0,
                 'last_input_tokens': 372000, 'context_window': 1000000, 'context_ratio': 0.372},
                {'id': 'antigravity:s2', 'agent': 'antigravity', 'agent_label': 'Antigravity',
                 'session_id': 's2', 'title': '会话二号', 'model': 'gemini-4-neon-high',
                 'running': True, 'journal': True, 'status': 'waiting', 'status_text': '等待输入',
                 'last_event_at': now_s - 15, 'started_at': now_s - 200,
                 'model_last_tps': 114.6, 'model_tps': 108.4,
                 'last_input_tokens': 142000, 'context_window': 1000000, 'context_ratio': 0.142},
                {'id': 'codex:c1', 'agent': 'codex', 'agent_label': 'Codex',
                 'session_id': 'c1', 'title': 'Codex 会话', 'model': 'gpt-6-luna',
                 'running': True, 'journal': True, 'status': 'thinking', 'status_text': '模型生成中',
                 'last_event_at': now_s - 5, 'started_at': now_s - 150,
                 'model_last_tps': 98.6, 'model_tps': 94.2,
                 'last_input_tokens': 73400, 'context_window': 258400, 'context_ratio': 0.284},
            ],
            'events': [], 'totals': {},
        }

        sessions_auto = LM.sessions_for_view(snap, 'auto')
        assert [s['id'] for s in sessions_auto] == ['antigravity:s1', 'antigravity:s2']

        sessions_agy = LM.sessions_for_view(snap, 'antigravity')
        assert [s['id'] for s in sessions_agy] == ['antigravity:s1', 'antigravity:s2']

        class StubService:
            def snapshot(self):
                return snap

        class DummyApp:
            ui_scale = 1.0
            _closing = False
            live_service = StubService()
            class runner:
                active = False
            def active_run(self):
                return None
            def stop(self):
                pass
            def monitor_snapshot(self):
                return None
            class monitor_service:
                @staticmethod
                def empty_snapshot():
                    return {}

        page = MonitorPage(root, DummyApp())
        page.live_panel._width = 1120.0
        page.visible = True
        page.refresh(render=True)
        assert page.live_panel.view['agent_id'] == 'antigravity:s1'
        assert page.live_panel.view['speed']['tps'] == pytest.approx(88.4)
        assert page.live_panel.view['tokens']['context_ratio'] == pytest.approx(0.372)
        assert not page.live_panel.winfo_children()

        page._set_session('antigravity:s2')
        assert page.live_panel.view['agent_id'] == 'antigravity:s2'
        assert page.live_panel.view['speed']['tps'] == pytest.approx(114.6)
        assert page.live_panel.view['tokens']['context_ratio'] == pytest.approx(0.142)
        page.live_panel._render()
        texts = [page.live_panel.itemcget(i, 'text')
                 for i in page.live_panel.find_all()
                 if page.live_panel.type(i) == 'text']
        assert '模型输出速度' in texts
        assert any('切换' in t for t in texts)

        page._set_session('codex:c1')
        assert page.live_panel.view['agent_id'] == 'codex:c1'
        assert len(page.live_panel.view['sessions']) == 1
        assert page.live_panel.view['speed']['tps'] == pytest.approx(98.6)
        assert page.live_panel.view['tokens']['context_ratio'] == pytest.approx(0.284)
    finally:
        for child in list(root.winfo_children()):
            child.destroy()


def test_codex_delayed_token_count_not_double_counted(tmp_path):
    """Delayed token_count events (>3s after token_usage_record) must not double-count."""
    adapter = LA.Adapter('codex', 'Codex', ('codex.exe',), '.codex',
                         root=tmp_path, sessions_subdir='sessions',
                         session_glob='*/*/*/rollout-*.jsonl')
    p = tmp_path / 'sessions' / '2026' / '11' / '28' / 'rollout-2026-11-28T18-00-00-01a22193-1ad3-7182-9c58-7a12982e7220.jsonl'
    p.parent.mkdir(parents=True, exist_ok=True)
    now_s = time.time()
    events = [
        {'type': 'session_meta', 'timestamp': now_s - 40, 'payload': {
            'session_id': '01a22193-1ad3-7182-9c58-7a12982e7220', 'cwd': 'D:/agent-bench'}},
        {'type': 'turn_context', 'timestamp': now_s - 38, 'payload': {'model': 'gpt-6-luna'}},
        {'type': 'token_usage_record', 'timestamp': now_s - 30, 'payload': {
            'usage': {'input_tokens': 28000, 'cached_input_tokens': 10000, 'output_tokens': 200}}},
        # Delayed duplicate token_count 8s later with cumulative total_token_usage
        {'type': 'event_msg', 'ordinal': 4, 'timestamp': now_s - 22, 'payload': {
            'type': 'token_count', 'info': {
                'model_context_window': 258400,
                'last_token_usage': {'input_tokens': 28000, 'cached_input_tokens': 10000, 'output_tokens': 200},
                'total_token_usage': {'input_tokens': 28000, 'cached_input_tokens': 10000, 'output_tokens': 200}}}},
        # Second step only logged via token_count -> catches up exact delta
        {'type': 'event_msg', 'ordinal': 5, 'timestamp': now_s - 10, 'payload': {
            'type': 'token_count', 'info': {
                'model_context_window': 258400,
                'last_token_usage': {'input_tokens': 32000, 'cached_input_tokens': 12000, 'output_tokens': 300},
                'total_token_usage': {'input_tokens': 60000, 'cached_input_tokens': 22000, 'output_tokens': 500}}}},
    ]
    p.write_text('\n'.join(json.dumps(e) for e in events) + '\n', encoding='utf-8')
    st = LA.SessionState(adapter, p, '28', '01a22193-1ad3-7182-9c58-7a12982e7220')
    st.read_new()
    snap = st.snapshot(now_s, running=True, process_running=True)
    assert snap['input_tokens'] == 60000
    assert snap['output_tokens'] == 500
    assert snap['cached_tokens'] == 22000


def test_antigravity_errors_tool_duration_speed_and_subagent_filtering(tmp_path):
    """Verify Antigravity error counting, FIFO tool durations, real speed, and subagent exclusion."""
    agy_ad = LA.Adapter('antigravity', 'Antigravity', ('Antigravity.exe',), '.gemini/antigravity',
                        root=tmp_path, sessions_subdir='brain',
                        session_glob='*/.system_generated/logs/transcript.jsonl')
    main_file = tmp_path / 'brain' / 'main-conv' / '.system_generated' / 'logs' / 'transcript.jsonl'
    sub_file = tmp_path / 'brain' / 'sub-conv' / '.system_generated' / 'logs' / 'transcript.jsonl'
    main_file.parent.mkdir(parents=True, exist_ok=True)
    sub_file.parent.mkdir(parents=True, exist_ok=True)

    main_events = [
        {'step_index': 0, 'type': 'USER_INPUT', 'created_at': '2026-11-28T11:00:00Z', 'content': '测试监控'},
        {'step_index': 1, 'type': 'PLANNER_RESPONSE', 'created_at': '2026-11-28T11:00:00Z',
         'model': 'gemini-4-hydrogen-high', 'input_tokens': 10000, 'cache_read_tokens': 5000,
         'output_tokens': 600, 'tool_calls': [{'name': 'run_command'}, {'name': 'read_file'}]},
        {'step_index': 2, 'type': 'GENERIC', 'created_at': '2026-11-28T11:00:06Z', 'status': 'DONE',
         'content': 'Created At: 2026-11-28T19:00:06+08:00\nCompleted At: 2026-11-28T19:00:10+08:00\nok'},
        {'step_index': 3, 'type': 'GENERIC', 'created_at': '2026-11-28T11:00:10Z', 'status': 'ERROR',
         'error': 'file does not exist',
         'content': 'Created At: 2026-11-28T19:00:10+08:00\nCompleted At: 2026-11-28T19:00:12+08:00\nerr'},
        {'step_index': 4, 'type': 'ERROR_MESSAGE', 'created_at': '2026-11-28T11:00:13Z',
         'error': 'API error: EOF'},
        {'step_index': 5, 'type': 'PLANNER_RESPONSE', 'created_at': '2026-11-28T11:00:13Z',
         'model': 'gemini-4-hydrogen-high', 'input_tokens': 12000, 'cache_read_tokens': 6000,
         'output_tokens': 800, 'tool_calls': [{'name': 'run_command'}]},
    ]
    sub_events = [
        {'step_index': 0, 'type': 'SYSTEM_MESSAGE', 'created_at': '2026-11-28T11:00:01Z', 'content': 'subagent'},
        {'step_index': 1, 'type': 'PLANNER_RESPONSE', 'created_at': '2026-11-28T11:00:02Z',
         'model': 'gemini-4-hydrogen-high', 'input_tokens': 1000, 'output_tokens': 50,
         'tool_calls': [{'name': 'read_file'}]},
    ]
    main_file.write_text('\n'.join(json.dumps(e) for e in main_events) + '\n', encoding='utf-8')
    sub_file.write_text('\n'.join(json.dumps(e) for e in sub_events) + '\n', encoding='utf-8')

    svc = LA.LiveAgentService(adapters=(agy_ad,))
    with patch.object(LA, 'discover_processes', return_value={
        'antigravity': {'running': True, 'main_pid': 999, 'pids': [999], 'session_ids': set()},
    }):
        svc.refresh_once()
        snap = svc.snapshot()

    assert len(snap['agents']) == 1
    ag = snap['agents'][0]
    assert ag['session_id'] == 'main-conv'
    assert ag['tool_calls'] == 3
    assert ag['tool_successes'] == 1
    assert ag['tool_failures'] == 1
    assert ag['api_errors'] == 1
    assert ag['tool_errors'] == 2
    assert ag['status'] == 'tool'
    assert len(ag['pending']) == 1
    assert ag['tool_busy_seconds'] == pytest.approx(12.0, abs=0.1)
    # 600 output tokens generated between 11:00:00Z and 11:00:06Z => 100.0 tok/s
    assert ag['model_last_tps'] == pytest.approx(100.0, rel=1e-2)


def test_antigravity_running_generic_and_long_thinking_state(tmp_path):
    """Background GENERIC(RUNNING) keeps tool pending, and post-tool thinking survives >8s."""
    from datetime import datetime
    agy_ad = LA.Adapter('antigravity', 'Antigravity', ('Antigravity.exe',), '.gemini/antigravity',
                        root=tmp_path, sessions_subdir='brain',
                        session_glob='*/.system_generated/logs/transcript.jsonl')
    p = tmp_path / 'brain' / 'live-conv' / '.system_generated' / 'logs' / 'transcript.jsonl'
    p.parent.mkdir(parents=True, exist_ok=True)
    events = [
        {'step_index': 0, 'type': 'USER_INPUT', 'created_at': '2026-11-28T11:00:00Z', 'content': '测试实时'},
        {'step_index': 1, 'type': 'PLANNER_RESPONSE', 'created_at': '2026-11-28T11:00:00Z',
         'model': 'gemini-4-hydrogen-high', 'input_tokens': 1000, 'output_tokens': 200,
         'tool_calls': [{'name': 'run_command', 'args': {'CommandLine': 'echo hi'}}]},
        {'step_index': 2, 'type': 'GENERIC', 'created_at': '2026-11-28T11:00:05Z', 'status': 'RUNNING',
         'content': 'Created At: 2026-11-28T19:00:05+08:00\nTool is running as a background task'},
    ]
    p.write_text('\n'.join(json.dumps(e) for e in events) + '\n', encoding='utf-8')
    st = LA.SessionState(agy_ad, p, 'live-conv', 'live-conv')
    st.read_new()
    t0 = datetime.fromisoformat('2026-11-28T11:00:05+00:00').timestamp()
    snap_running = st.snapshot(t0 + 4.0, running=True, process_running=True)
    assert snap_running['status'] == 'tool'
    assert len(snap_running['pending']) == 1
    assert snap_running['generating'] is False

    # Tool completes -> enters model generation window; even at +16s (>8s) must remain thinking
    with p.open('a', encoding='utf-8') as f:
        f.write(json.dumps({
            'step_index': 3, 'type': 'GENERIC', 'created_at': '2026-11-28T11:00:10Z', 'status': 'DONE',
            'content': 'Created At: 2026-11-28T19:00:10+08:00\nCompleted At: 2026-11-28T19:00:12+08:00\nok',
        }) + '\n')
    st.read_new()
    t_done = datetime.fromisoformat('2026-11-28T11:00:12+00:00').timestamp()
    snap_think = st.snapshot(t_done + 16.0, running=True, process_running=True)
    assert snap_think['pending'] == []
    assert snap_think['generating'] is True
    assert snap_think['generating_seconds'] == pytest.approx(16.0, abs=0.1)
    assert snap_think['status'] == 'thinking'

    # Final PLANNER_RESPONSE without tool_calls clears generating -> after >8s becomes waiting
    with p.open('a', encoding='utf-8') as f:
        f.write(json.dumps({
            'step_index': 4, 'type': 'PLANNER_RESPONSE', 'created_at': '2026-11-28T11:00:30Z',
            'model': 'gemini-4-hydrogen-high', 'input_tokens': 1500, 'output_tokens': 120,
            'content': '已完成。',
        }) + '\n')
    st.read_new()
    t_end = datetime.fromisoformat('2026-11-28T11:00:30+00:00').timestamp()
    snap_wait = st.snapshot(t_end + 12.0, running=True, process_running=True)
    assert snap_wait['generating'] is False
    assert snap_wait['status'] == 'waiting'


def test_codex_model_snapshot_reads_context_window_from_config(tmp_path, monkeypatch):
    import bench_core as BC
    codex_home = tmp_path / '.codex'
    codex_home.mkdir(parents=True, exist_ok=True)
    (codex_home / 'config.toml').write_text(
        'model = "deepseek-v4.1-flash"\n'
        'model_provider = "opencode-go"\n'
        'model_reasoning_effort = "max"\n'
        'model_context_window = 1048576\n'
        'service_tier = "default"\n',
        encoding='utf-8',
    )
    monkeypatch.setattr(BC, 'paths', lambda agent: (tmp_path / 'codex.exe', codex_home))
    snap = BC.model_snapshot('codex', with_hash=False)
    assert snap['default_model'] == 'deepseek-v4.1-flash'
    assert snap['provider'] == 'opencode-go'
    assert snap['context_window'] == 1048576
    assert snap['reasoning_effort'] == 'max'
