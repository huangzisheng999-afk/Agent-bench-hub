"""End-to-end backend-to-UI coordination and lifecycle regression tests."""
from __future__ import annotations

import ast
import json
from pathlib import Path
import time
import tkinter as tk
from unittest.mock import patch

import pytest

import agent_overview as AO
import bench_core as BC
import live_agents as LA
import live_monitor as LM
from observations import ObservationCollector
import presentation as P
import runtime_monitor as RM
import ui_theme as T
from ui_live_scene import LiveScene
from ui_run_scene import RunScene

APP_DIR = Path(__file__).resolve().parents[1]


def _tk_root():
    root = getattr(tk, '_default_root', None)
    if root is None:
        root = tk.Tk()
        root.withdraw()
    return root


def test_zero_circular_imports_across_app_modules():
    mods = {p.stem: p for p in sorted(APP_DIR.glob('*.py'))}
    graph = {}
    for name, path in mods.items():
        tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
        imports = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split('.')[0]
                    if root in mods:
                        imports.add(root)
            elif isinstance(node, ast.ImportFrom) and node.module:
                root = node.module.split('.')[0]
                if root in mods:
                    imports.add(root)
        graph[name] = sorted(imports)

    cycles = []
    for start in graph:
        stack = [(start, [start])]
        while stack:
            node, path = stack.pop()
            for nxt in graph.get(node, []):
                if nxt == start:
                    cycles.append(path + [nxt])
                elif nxt not in path:
                    stack.append((nxt, path + [nxt]))
    assert cycles == [], f'Circular imports detected: {cycles}'


def test_runtime_monitor_to_run_scene_schema_contract():
    """Verify RunScene reads exact keys produced by runtime_monitor (model wait, failed tools, loop_evidence)."""
    run = {'id': 'run-contract-1', 'agent': 'qoder', 'task_name': '契约测试任务',
           'status': 'running', 'created_at': '2026-11-28T10:00:00+08:00',
           'model': {'label': 'Qoder', 'request_model': 'deepseek-v4.1-flash'}}
    mon = RM.RunMonitor(run, begin_perf=1000.0)
    obs = ObservationCollector('qoder')
    for i in range(4):
        obs.consume({'type': 'tool_use', 'id': f'c{i}', 'name': 'bash', 'input': {'command': 'ls'}})
        mon.sync_tools(obs, 1001.0 + i * 2.0)
        obs.consume({'type': 'user', 'message': {'content': [{
            'type': 'tool_result', 'tool_use_id': f'c{i}',
            'is_error': (i == 0), 'content': '' if i < 3 else 'ok',
        }]}})
        mon.sync_tools(obs, 1002.0 + i * 2.0)

    records = [{
        'id': 'req-1', 'begin_perf': 1000.5, 'first_token_at': 1002.5,
        'ended_at_perf': 1006.5, 'duration_seconds': 6.0, 'response_streamed': True,
        'started_at': '2026-11-28T10:00:01+08:00',
        'usage': {'prompt_tokens': 1000, 'completion_tokens': 300},
    }]
    summary = mon.sample(records, now_perf=1040.0, status='running', runner_active=True)

    root = _tk_root()
    try:
        class DummyApp:
            ui_scale = 1.0
            class runner:
                active = True

        scene = RunScene(root, DummyApp())
        scene._width = 1120.0
        scene.view = summary
        scene._render()

        model_ring = scene._dials['run.time.model']
        assert model_ring.available is True
        assert scene.itemcget(model_ring._texts['value'], 'text') != '不可用'

        texts = [scene.itemcget(item, 'text') for item in scene.find_all()
                 if scene.type(item) == 'text']
        assert '1 / 4 次' in texts  # failed tool count rendered from tools['failed']
        assert not any(t == '未发现重复模式' for t in texts)  # real loop_evidence/loop_reason rendered
    finally:
        for child in list(root.winfo_children()):
            child.destroy()


def test_post_pop_first_token_preserves_speed_and_overlap_in_overview():
    """Verify popped first_token_at still yields generation_seconds, first_model_token, and overlap_seconds."""
    run = {'id': 'run-overlap', 'agent': 'qoder', 'task_name': '重叠测试',
           'status': 'completed', 'created_at': '2026-11-28T10:00:00+08:00'}
    mon = RM.RunMonitor(run, begin_perf=2000.0)
    obs = ObservationCollector('qoder')
    obs.consume({'type': 'tool_use', 'id': 't1', 'name': 'bash', 'input': {'command': 'echo 1'}})
    mon.sync_tools(obs, 2001.0)
    obs.consume({'type': 'user', 'message': {'content': [{
        'type': 'tool_result', 'tool_use_id': 't1', 'is_error': False, 'content': '1',
    }]}})
    mon.sync_tools(obs, 2004.0)

    # Simulate persisted record where bench_core popped first_token_at
    post_pop_record = {
        'id': 'req-pop', 'begin_perf': 2000.5, 'ended_at_perf': 2008.5,
        'duration_seconds': 8.0, 'response_streamed': True,
        'first_token_seconds_from_request_start': 2.5,
        'first_token_seconds_from_cli_start': 3.0,
        'started_at': '2026-11-28T10:00:01+08:00',
        'usage': {'prompt_tokens': 500, 'completion_tokens': 275},
    }
    assert RM.generation_seconds(post_pop_record) == pytest.approx(5.5)
    summary = mon.finish(run, [post_pop_record], 'completed', now_perf=2010.0)
    assert summary['first_model_token'] == pytest.approx(3.0)
    assert summary['speed']['measured'] == pytest.approx(275.0 / 5.5)
    # Wait interval [0.5, 3.0] overlaps tool interval [1.0, 4.0] by 2.0s
    assert summary['time']['observed_wait_tool_overlap_seconds'] == pytest.approx(2.0)

    overview = AO.build_overview([run], lambda _r: summary, 'all', time.time())
    assert overview['time']['overlap_seconds'] == pytest.approx(2.0)


def test_live_agents_speed_series_is_tps_not_raw_tokens_and_pending_tools_map_cleanly(tmp_path):
    adapter = LA.Adapter('workbuddy', 'WorkBuddy', ('WorkBuddy.exe',), '.workbuddy', root=tmp_path)
    journal = tmp_path / 'projects' / 'proj' / 'sess-1.jsonl'
    journal.parent.mkdir(parents=True, exist_ok=True)
    base_ts = time.time() - 20.0
    events = [
        {'type': 'message', 'role': 'user', 'timestamp': base_ts,
         'providerData': {'startsNewUserRequest': True},
         'content': [{'type': 'input_text', 'text': 'hello'}]},
        {'type': 'message', 'role': 'assistant', 'timestamp': base_ts + 5.0,
         'providerData': {'messageId': 'm1', 'model': 'deepseek-v4.1-flash'},
         'content': [{'type': 'output_text', 'text': 'done'}],
         'usage': {'prompt_tokens': 1200, 'completion_tokens': 400}},
        {'type': 'function_call', 'timestamp': base_ts + 6.0,
         'callId': 'call-1', 'name': 'bash', 'arguments': {'command': 'pytest'}},
    ]
    journal.write_text('\n'.join(json.dumps(e) for e in events) + '\n', encoding='utf-8')

    state = LA.SessionState(adapter, journal, 'proj', 'sess-1')
    state.read_new()
    snap = state.snapshot(now=base_ts + 10.0, running=True, process_running=True)

    # Raw usage_series retains token count (400), while speed_series reports real TPS (400 / 5 = 80.0)
    assert snap['usage_series'] == [[round(base_ts + 5.0, 3), 400]]
    assert snap['speed_series'] == [[round(base_ts + 5.0, 3), 80.0]]
    assert len(snap['pending']) == 1
    assert snap['pending'][0]['category'] == 'terminal'
    assert snap['pending'][0]['elapsed_seconds'] == pytest.approx(4.0)

    view = LM.build_view(snap, now=base_ts + 10.0)
    # speed['series'] must carry TPS (80.0), never raw output token count (400)
    assert view['speed']['series'] == [[round(base_ts + 5.0, 3), 80.0]]
    assert view['speed']['usage_series'] == [[round(base_ts + 5.0, 3), 400]]

    # LiveScene._open_failed_tools uses a single category=None call
    root = _tk_root()
    try:
        calls_log = []
        class StubService:
            def tool_calls(self, agent_id, category=None):
                calls_log.append((agent_id, category))
                return [{'started': 1.0, 'name': 'bash', 'category': 'terminal',
                         'category_label': 'Terminal / CLI', 'status': 'failed',
                         'duration': 0.5, 'repeat': False, 'no_effect': None, 'timeout': False}]

        class DummyApp:
            ui_scale = 1.0
            live_service = StubService()

        scene = LiveScene(root, DummyApp())
        scene.view = view
        scene._record_trend_samples(view)
        buf = scene._speed_history[view['agent_id']]
        assert all(val < 200.0 for _t, val in buf)  # no raw 400-token count mixed into TPS

        with patch('ui_live_scene.ToolCallDialog') as dlg_mock:
            scene._open_failed_tools()
            assert calls_log == [(view['agent_id'], None)]
            scene._open_pending_tools()
            pending_rows = dlg_mock.call_args_list[-1].args[2]
            assert len(pending_rows) == 1
            assert pending_rows[0]['category'] == 'terminal'
            assert pending_rows[0]['duration'] == pytest.approx(4.0)
    finally:
        for child in list(root.winfo_children()):
            child.destroy()


def test_live_service_snapshot_caches_between_scans_and_supports_pause(tmp_path):
    adapter = LA.Adapter('workbuddy', 'WorkBuddy', ('WorkBuddy.exe',), '.workbuddy', root=tmp_path)
    service = LA.LiveAgentService(adapters=(adapter,), interval=0.05)
    with patch.object(LA, 'discover_processes', return_value={'workbuddy': {'running': False}}):
        service.refresh_once()
        snap1 = service.snapshot()
        snap2 = service.snapshot()
        assert snap1 is snap2  # cached when no new scan occurred

        service.refresh_once()
        snap3 = service.snapshot()
        assert snap3 is not snap1  # invalidated on new scan

    service.set_paused(True)
    assert service._paused is True
    service.set_paused(False)
    assert service._paused is False


def test_store_recover_and_restore_interrupted_sync_monitor_subdoc(tmp_path):
    store = BC.Store(home=tmp_path, read_only=False)
    run = {
        'id': 'interrupted-1', 'agent': 'qoder', 'created_at': '2026-11-28T10:00:00+08:00',
        'status': 'running', 'monitor': {'status': 'running', 'live': True},
    }
    store.save(run)
    store.recover()
    recovered = store.list()[0]
    assert recovered['status'] == 'interrupted'
    assert recovered['monitor']['status'] == 'interrupted'
    assert recovered['monitor']['live'] is False


def test_agent_registry_covers_desktop_adapters_and_normalize_usage_delegates():
    assert P.agent_name('workbuddy') == 'WorkBuddy'
    assert P.agent_name('workbuddy-ai') == 'WorkBuddy AI'
    assert 'workbuddy' in T.AGENT_COLORS and 'workbuddy-ai' in T.AGENT_COLORS
    normalized = BC.normalize_usage({'prompt_tokens': 100, 'completion_tokens': 50, 'cost': 0.01})
    assert normalized['input_tokens'] == 100 and normalized['output_tokens'] == 50
    assert 'cost' not in normalized


def test_app_personalize_in_production_mode_preserves_state_and_cancel_close_keeps_services(tmp_path):
    """Non-preview BenchApp supports personalization remount + persistence and safe close-cancel."""
    import subprocess
    import sys

    script = f"""
import json, sys, time
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, {str(APP_DIR)!r})
import app as app_mod
import bench_core as BC
import ui_theme as T

home = Path({str(tmp_path)!r})
store = BC.Store(home=home, read_only=False)
store.save({{
    'id': 'run-1', 'agent': 'qoder', 'task_name': '测试任务',
    'created_at': '2026-11-28T12:00:00+08:00', 'status': 'completed',
    'elapsed_seconds': 5.0, 'metrics': {{'total_tokens': 100}},
}})

class FakeLive:
    def __init__(self):
        self.started = False
        self.stopped = False
        self.paused = False
        self.refresh_count = 0
    def start(self): self.started = True
    def stop(self): self.stopped = True
    def set_paused(self, paused): self.paused = bool(paused)
    def refresh_once(self): self.refresh_count += 1
    def snapshot(self):
        return {{'generated_at': time.time(), 'sources': [], 'agents': [], 'events': [], 'totals': {{}}}}

class FakeGeo:
    def __init__(self, on_snapshot=None): pass
    def start(self, immediate=False): pass
    def stop(self): pass
    def set_enabled(self, enabled): pass
    def refresh_now(self): pass

fake_live = FakeLive()
with patch.object(app_mod, 'Store', return_value=store), \\
     patch.object(app_mod, 'LiveAgentService', return_value=fake_live), \\
     patch.object(app_mod, 'GeoWeatherService', FakeGeo), \\
     patch.object(app_mod, 'model_snapshot', return_value={{'installed': True, 'request_model': 'deepseek-v4.1-flash', 'context_window': 1000000}}):
    app = app_mod.BenchApp(preview=False, smoke=False)
    app.withdraw()
    app.models = {{'qoder': {{'installed': True, 'request_model': 'deepseek-v4.1-flash', 'context_window': 1000000}}}}
    app.render_models(app.models)

    app.select_page('agent')
    app.agent_page._set_range('7d')
    app.agent_page._set_status('completed')
    app.apply_personalization(season='winter', weather='snowy')

    assert app._theme_season == 'winter'
    assert app._weather_mode == 'snowy'
    assert app.agent_page._range == '7d'
    assert app.agent_page._status == 'completed'
    assert app._model_cards['qoder']._snapshot.get('installed') is True
    prefs = json.loads((store.data / app_mod.PREFS_FILENAME).read_text(encoding='utf-8'))
    assert prefs['season'] == 'winter' and prefs['weather'] == 'snowy'

    app._window_mapped = True
    app.select_page('personalize')
    assert fake_live.paused is True
    app.select_page('monitor')
    assert fake_live.paused is False
    app._window_mapped = False
    app._sync_live_service_pause('monitor')
    assert fake_live.paused is True

    before = fake_live.refresh_count
    app._manual_refresh_inflight = False
    app.manual_refresh()
    if app._refresh_thread is not None:
        app._refresh_thread.join(timeout=10.0)
    assert fake_live.refresh_count == before + 1, (
        app._manual_refresh_inflight, app._refresh_thread, before, fake_live.refresh_count)

    with patch.object(type(app.runner), 'active', new=property(lambda _s: True)), \\
         patch.object(app_mod.messagebox, 'askyesno', return_value=False):
        app.close()
        assert app._closing is False
        assert fake_live.stopped is False
        assert app.agent_page._closing is False

    app._closing = True
    app._cancel_afters()
    app.destroy()
print('OK')
"""
    res = subprocess.run(
        [sys.executable, '-X', 'utf8', '-c', script],
        capture_output=True, text=True, encoding='utf-8', timeout=60,
    )
    assert res.returncode == 0, f'Subprocess failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}'
    assert 'OK' in res.stdout
