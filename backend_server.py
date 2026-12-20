"""Local FastAPI + WebSocket bridge connecting real Bench Python backend to native WebView2 UI."""
from __future__ import annotations

from contextlib import asynccontextmanager

import asyncio
import io
import json
import os
from pathlib import Path
import re
import sys
import threading
import time
from typing import Any
from zipfile import BadZipFile
from collab_design import MAX_UPLOAD, read_styles
import provider_presets
import instrument_design
import agent_icons
import installer_support

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from superagent_bridge import DEFAULT_CONFIG, SuperagentBridge, demo_snapshot
from agenthub_bridge import AgentHubBridge, BENCH_TO_HUB_AGENT, PROVIDER

DEMO_DIR = Path(__file__).resolve().parent
APP_DIR = DEMO_DIR / 'app'
WEB_DIR = DEMO_DIR / 'web'
if str(APP_DIR / 'tests') not in sys.path:
    sys.path.insert(0, str(APP_DIR / 'tests'))
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))


def _build_theme_matrix() -> dict[str, dict[str, dict[str, Any]]]:
    from palette import palette, HUES, SKY
    return {s:{w:palette(s,w) for w in SKY} for s in HUES}


class _EmptyLiveService:
    """Clean offline snapshot for installed mode; no fixtures or host scanning."""

    def __init__(self):
        self._snapshot = {
            'generated_at': time.time(),
            'scan_seconds': 0.0,
            'sources': [],
            'agents': [],
            'events': [],
            'totals': {'sources': 0, 'running': 0, 'agents': 0, 'live_agents': 0,
                       'tool_calls': 0, 'output_tokens': 0},
            'error': '',
        }
        self._scan_seq = 0

    def snapshot(self):
        return {**self._snapshot, 'scan_seq': self._scan_seq,
                'generated_at': self._snapshot.get('generated_at') or time.time()}

    def refresh_once(self):
        self._scan_seq += 1

    def start(self):
        return None

    def stop(self):
        return None


class BenchBackendState:
    """Thread-safe coordinator wrapping the real Bench Python services for WebView2."""

    def __init__(self, *, use_live_host: bool = False, initial_season: str = 'spring',
                 initial_weather: str = 'clear-day', auto_weather: bool = True,
                 allow_geo_sync: bool = True, is_capture: bool = False,
                 superagent_config: Path | None = None, installed: bool = False):
        import agent_overview as AO
        import agent_registry as AR
        import bench_core as BC
        import desktop_probe as DP
        import geo_weather as GW
        import live_agents as LA
        import live_monitor as LM
        import model_fingerprint as MF
        import model_identifier as MI
        import presentation as PR
        import probe_runner as PB
        import runtime_monitor as RM
        from ui_weather_palette import SEASON_META, SEASON_ORDER, WEATHER_META, WEATHER_ORDER

        self.installed = bool(installed) and not bool(is_capture)
        fx = None
        if not self.installed:
            import ui_smoke as fx

        self.AO = AO
        self.AR = AR
        self.install_root = DEMO_DIR
        self.BC = BC
        self.DP = DP
        self.GW = GW
        self.LA = LA
        self.LM = LM
        self.MF = MF
        self.MI = MI
        self.PB = PB
        self.PR = PR
        self.RM = RM
        self.fx = fx
        self.SEASON_META = SEASON_META
        self.SEASON_ORDER = SEASON_ORDER
        self.WEATHER_META = WEATHER_META
        self.WEATHER_ORDER = WEATHER_ORDER

        self.use_live_host = bool(use_live_host) and not is_capture and not self.installed
        self.is_capture = bool(is_capture)
        self.superagent = SuperagentBridge(superagent_config or DEFAULT_CONFIG) if self.use_live_host else None
        self.season = GW.normalize_season(initial_season)
        self.weather = GW.normalize_weather(initial_weather)
        self.auto_weather = bool(auto_weather) and not is_capture and not self.installed
        self.allow_geo_sync = bool(allow_geo_sync) and not is_capture and not self.installed
        self.demo_state = 'normal'  # normal | zero | missing | warning
        self.monitor_source = 'auto'
        self.monitor_session_id = None
        self.agent_scope = 'desktop:all' if self.use_live_host else 'all'
        self.agent_range = '24h'

        self._lock = threading.RLock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._clients: set[WebSocket] = set()
        self._theme_matrix = _build_theme_matrix()

        # Installed mode uses the application's own clean data directory; demo
        # and capture modes keep the isolated smoke fixture directory.
        if self.installed:
            home = Path(os.environ.get('AGENT_BENCH_HOME') or BC.APP_HOME).resolve()
            self.store = BC.Store(home=home, read_only=False)
        else:
            fx.build_fixture()
            self.store = BC.Store(home=fx.TEMP / 'app', read_only=False)
        self.runs = self.store.list_snapshot()
        self.run_map = {r['id']: r for r in self.runs}
        self._summaries = {
            row.get('run_id'): row
            for row in self.store.monitor_summaries()
            if isinstance(row, dict) and row.get('run_id')
        }
        self._runs_revision = 1

        # Live service (real host read-only vs isolated fixture)
        if self.use_live_host:
            discovered = self.AR.refresh_registry(scan_host=True)
            self.live_service = LA.LiveAgentService(
                adapters=LA.merged_adapters(discovered),
                on_refresh=self._on_live_refresh,
            )
            # start() already schedules a scan. Initialize all callback state first.
            self.models = {}
        else:
            if self.installed:
                self._fake_live = _EmptyLiveService()
                self.live_service = self._fake_live
                self.models = {}
            else:
                self._fake_live = fx.FakeLiveService(fx.live_fixture())
                self._fake_live._scan_seq = 1
                self.live_service = self._fake_live
                self.models = fx.models_fixture()

        self._icon_lock = threading.Lock()
        self.refresh_agent_icons()

        # Refresh coordination state (Qoder single-flight + 500ms spin beat)
        self._manual_refresh_inflight = False
        self._manual_refresh_gen = 0
        self._models_refresh_gen = 0
        self._models_refresh_inflight = False
        self._loading_agents: set[str] = set()
        self._last_refresh_clock = time.strftime('%H:%M:%S')

        # Startup geolocation + weather service
        self.geo_snapshot: dict[str, Any] | None = None
        self.geo_syncing = False
        self.preference = None
        self.cloud_variant = 'c'
        self.rain_intensity = 'moderate'
        self.geo_service = GW.GeoWeatherService(on_snapshot=self._on_geo_snapshot)
        if self.allow_geo_sync and self.auto_weather:
            self.geo_syncing = True
            self.geo_service.start(immediate=True)

        self._ctx_history_by_session: dict[str, list[tuple[float,float]]] = {}
        self._probe_inflight = False
        self._ident_inflight = False
        self._probe_cancel = threading.Event()
        self._ident_cancel = threading.Event()
        self._fp_progress: dict[str, Any] = {'active': False}
        self.fingerprint_engine = MF.PassiveFingerprintEngine(
            store_path=self.store.data / 'fingerprint-state.json',
            is_demo=not self.use_live_host and not self.installed,
        )
        self.model_identifier = MI.ModelIdentifier(
            custom_bank_path=self.store.data / 'custom-fingerprint-bank.json',
            runs_store_path=self.store.data / 'ident-runs.json',
        )
        self.desktop_harvest = DP.DesktopHarvestManager(self.model_identifier)
        if not self.use_live_host and not self.installed:
            demo_runs, demo_base_id = PB.build_demo_probe_runs()
            self.fingerprint_engine.seed_demo_data(demo_runs, demo_base_id)
            self.model_identifier.seed_demo_runs()
        self.hub_bridge = AgentHubBridge(use_live_host=self.use_live_host,
                                        installed=self.installed)
        self._models_pending = self.use_live_host
        self._first_scan = self.use_live_host
        if not self.use_live_host and not self.installed:
            self.hub_bridge.get_catalog()
        if self.use_live_host:
            self.live_service.start()
            threading.Thread(
                target=self._preload_hub_live, daemon=True, name='agenthub-preload',
            ).start()

    def attach_loop(self, loop: asyncio.AbstractEventLoop):
        self._loop = loop

    def stop(self):
        self._probe_cancel.set()
        self._ident_cancel.set()
        try:
            self.geo_service.stop()
        except Exception:
            pass
        if self.use_live_host:
            try:
                self.live_service.stop()
            except Exception:
                pass

    # ------------------------------------------------------------ WebSocket push
    def broadcast(self, message: dict[str, Any]):
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        payload = json.dumps(message, ensure_ascii=False, default=str)

        async def _send_all():
            dead = []
            for ws in list(self._clients):
                try:
                    await ws.send_text(payload)
                except Exception:
                    dead.append(ws)
            for ws in dead:
                self._clients.discard(ws)

        try:
            asyncio.run_coroutine_threadsafe(_send_all(), loop)
        except Exception:
            pass

    def _on_live_refresh(self, seq):
        self._first_scan = False
        self._last_refresh_clock = time.strftime('%H:%M:%S')
        self.broadcast({
            'type': 'snapshot',
            'seq': seq,
            'monitor': self.build_monitor_payload(),
            'agentMonitor': self.build_agent_monitor_payload(),
            'models': self.build_models_payload(),
            'fingerprint': self.build_fingerprint_payload(),
            'refreshClock': self._last_refresh_clock,
        })

    def remember_theme(self):
        if self.preference:
            self.preference.write_text(json.dumps(dict(season=self.season,weather=self.weather,
                                                        auto=self.auto_weather,cloudVariant=self.cloud_variant,
                                                        rainIntensity=self.rain_intensity)),encoding='utf8')

    def _on_geo_snapshot(self, snap: dict[str, Any]):
        with self._lock:
            self.geo_syncing = False
            self.geo_snapshot = dict(snap) if isinstance(snap, dict) else None
            if self.geo_snapshot and self.geo_snapshot.get('weather') not in self.GW.VALID_WEATHERS:
                self.geo_snapshot['weather'] = None
                self.geo_snapshot['weather_label'] = ''
            changed = False
            if self.auto_weather and isinstance(snap, dict):
                target_s = self.GW.normalize_season(snap.get('season') or self.GW.resolve_season())
                raw_w = snap.get('weather')
                target_w = raw_w if raw_w in self.GW.VALID_WEATHERS else None
                if target_s != self.season:
                    self.season = target_s
                    changed = True
                if target_w and target_w != self.weather:
                    self.weather = target_w
                    changed = True
        self.broadcast({
            'type': 'geo_weather',
            'snapshot': self.geo_snapshot,
            'syncing': False,
            'season': self.season,
            'weather': self.weather,
            'autoWeather': self.auto_weather,
            'changed': changed,
            'summary': self.GW.format_geo_summary(
                self.geo_snapshot, auto_enabled=self.auto_weather, syncing=False,
            ),
        })

    # ------------------------------------------------------------ Data builders
    def _live_snapshot(self) -> dict[str, Any]:
        snap = self.live_service.snapshot()
        return snap if isinstance(snap, dict) else {'sources': [], 'agents': [], 'events': [], 'totals': {}}

    def _summary_for(self, run: dict[str, Any]) -> dict[str, Any]:
        rid = run.get('id')
        cached = self._summaries.get(rid)
        if cached:
            out = dict(cached)
            out['live'] = False
            out['runner_active'] = False
            return out
        summary = self.RM.summarize_run(run, self.store.data, {}, {}) or {}
        summary['_measured'] = self.AO.request_speed(run.get('requests'))
        self._summaries[rid] = summary
        return summary

    def build_monitor_payload(self) -> dict[str, Any]:
        with self._lock:
            source, selected = self.monitor_source, self.monitor_session_id
        live = self._live_snapshot()
        raw_sources = live.get('sources') or []
        now_t = self.LM._number(live.get('generated_at')) or time.time()
        agent = self.LM.select_agent(live, source, session_id=selected, now=now_t)
        sessions = self.LM.sessions_for_view(live, source, agent, now=now_t) if agent else []
        view = self.LM.build_view(agent, now=now_t) if agent else None

        if view and not self.use_live_host:
            if self.demo_state == 'warning':
                view['tokens'].update(context_ratio=.88,last_input=880_000,context_window=1_000_000)
            elif self.demo_state == 'zero':
                view['speed'].update(tps=0.0, peak=None, available=True, generating=False)
                view['tokens'].update(context_ratio=0.0, last_input=0)
            elif self.demo_state == 'missing':
                view['speed'].update(tps=None, peak=None, available=False, generating=False)
                view['tokens'].update(context_ratio=None, context_window=None)

        if view:
            eff_agent = dict(agent) if isinstance(agent, dict) else {}
            if not self.use_live_host and self.demo_state == 'warning':
                eff_agent['context_ratio'] = 0.88
            elif not self.use_live_host and self.demo_state == 'degraded':
                eff_agent['declared_model'] = eff_agent.get('model') or 'gemini-4-hydrogen-high'
                eff_agent['model'] = 'gemini-4-flash-fallback'
                eff_agent['repeat_calls'] = 7
                eff_agent['tool_calls'] = 24
                eff_agent['tool_failures'] = 8
                eff_agent['tool_successes'] = 16
                eff_agent['turns'] = 6
                eff_agent['effort'] = 'high'
                eff_agent['events'] = [
                    {'seq': 1, 'ts': now_t - 60, 'kind': 'tool_end', 'tool': 'Edit', 'status': 'error', 'text': 'invalid JSON argument'},
                    {'seq': 2, 'ts': now_t - 45, 'kind': 'tool_end', 'tool': 'Edit', 'status': 'error', 'text': 'patch failed schema mismatch'},
                    {'seq': 3, 'ts': now_t - 30, 'kind': 'tool_end', 'tool': 'Edit', 'status': 'error', 'text': 'invalid JSON argument'},
                ]
                eff_agent['speed_series'] = [
                    [now_t - 60 + i * 6, v]
                    for i, v in enumerate([92.0, 88.0, 86.0, 74.0, 56.0, 44.0, 39.0, 34.0])
                ]
            quick_cards = [
                {
                    'agent': k,
                    'defaultModel': (v or {}).get('default_model'),
                    'activeModel': (v or {}).get('active_model') or (v or {}).get('request_model'),
                    'provider': (v or {}).get('provider'),
                }
                for k, v in (self.models or {}).items()
            ]
            view['degradation'] = self.fingerprint_engine.evaluate_session(
                eff_agent,
                models_cards=quick_cards,
            )

        sources_out = [{'key': 'auto', 'label': '自动', 'count': None, 'dot': ''}]
        source_labels = {'auto': '自动'}
        for src in raw_sources:
            key = src.get('key')
            if not key:
                continue
            label = str(src.get('label') or key)
            source_labels[key] = label
            eligible_cnt = self.LM.running_count(live, key, now=now_t)
            tone = ('success' if eligible_cnt
                    else 'warning' if src.get('running') else 'inactive')
            sources_out.append({
                'key': key,
                'label': label,
                'count': eligible_cnt,
                'running': bool(src.get('running')),
                'runningSessions': eligible_cnt,
                'dot': tone,
            })

        if not view:
            speed_pts = []
            ctx_pts = []
            speed_peak = 0
            last_event_clock = ''
        else:
            if not self.use_live_host and self.demo_state == 'zero':
                speed_pts = [0.0]
            elif not self.use_live_host and self.demo_state == 'missing':
                speed_pts = []
            else:
                raw_series = (view.get('speed') or {}).get('series') or []
                speed_pts = [
                    round(float(v), 2)
                    for row in raw_series[-18:]
                    if isinstance(row, (list, tuple)) and len(row) == 2
                    and isinstance(row[0],(int,float)) and row[0]>=now_t-60
                    for v in (row[1],)
                    if isinstance(v, (int, float))
                ]
                if (not speed_pts and (view.get('speed') or {}).get('available')
                        and (view.get('speed') or {}).get('tps') is not None):
                    speed_pts = [round(float(view['speed']['tps']), 2)]

            if not self.use_live_host and self.demo_state == 'missing':
                ctx_pts = []
            else:
                sess_key = str(view.get('agent_id') or view.get('session_id') or 'default')
                ratio = (view.get('tokens') or {}).get('context_ratio')
                if isinstance(ratio, (int, float)):
                    pct = round(float(ratio) * 100.0, 2)
                    with self._lock:
                        histories = self._ctx_history_by_session
                        hist = histories.pop(sess_key, [])
                        histories[sess_key] = hist
                        if len(histories) > 256:
                            del histories[next(iter(histories))]
                        now = time.monotonic()
                        hist[:] = [(t,v) for t,v in hist if now-t <= 60]
                        if not hist or abs(hist[-1][1]-pct) >= .01:
                            hist.append((now,pct))
                            del hist[:-18]
                        ctx_pts = [v for _,v in hist]
                else:
                    ctx_pts = []

            raw_peak = (view.get('speed') or {}).get('peak')
            speed_peak = (round(raw_peak) if isinstance(raw_peak, (int, float))
                          else (round(max(speed_pts)) if speed_pts else 0))
            last_ev_ts = view.get('last_event_at')
            last_event_clock = (
                time.strftime('%H:%M:%S', time.localtime(float(last_ev_ts)))
                if isinstance(last_ev_ts, (int, float)) else ''
            )

        excluded_counts = self.LM.filtered_session_counts(live, source, now=now_t)
        return {
            'source': source,
            'scanning': self._first_scan and not view,
            'sourceLabel': source_labels.get(source, source),
            'sources': sources_out,
            'selectedSessionId': selected,
            'sessions': sessions,
            'excludedCounts': excluded_counts,
            'view': view,
            'demoState': self.demo_state,
            'useLiveHost': self.use_live_host,
            'speedSeries': speed_pts,
            'ctxSeries': ctx_pts,
            'speedPeak': speed_peak,
            'refreshClock': self._last_refresh_clock,
            'lastEventClock': last_event_clock,
            'modelDisplay': (view or {}).get('model') or '',
        }

    def build_agent_monitor_payload(self, scope: str | None = None,
                                    range_key: str | None = None) -> dict[str, Any]:
        with self._lock:
            scope = scope or self.agent_scope
            range_key = range_key or self.agent_range
            self.agent_scope, self.agent_range = scope, range_key
        live = self._live_snapshot()
        now_t = time.time()

        scope_options = [{'key': 'all', 'label': '全部 Agent'}]
        for a in self._active_agent_keys():
            scope_options.append({'key': f'agent:{a}', 'label': self.PR.agent_name(a)})
        scope_options.append({'key': 'desktop:all', 'label': '本机·全部'})
        for src in live.get('sources') or []:
            if k := src.get('key'):
                scope_options.append({'key': f'desktop:{k}', 'label': f"本机·{src.get('label') or k}"})

        desktop = scope.startswith('desktop:')
        if desktop:
            key = scope.split(':', 1)[1]
            source = next((s for s in (live.get('sources') or []) if s.get('key') == key), None)
            session_list = [
                item for item in (live.get('agents') or [])
                if (key == 'all' or item.get('agent') == key)
                and item.get('journal') and item.get('session_id')
                and self.AO.session_in_window(item, range_key, now_t)
            ]
            overview = self.AO.build_desktop_overview(source, session_list, range_key, now_t)
            overview['scope_label'] = ('本机 · 全部 Agent' if key == 'all'
                                       else f"本机 · {(source or {}).get('label') or key}")
            rows = [self.AO.session_row(s, now_t) for s in session_list]
            conn_state = ('本机日志实时', 'success', True) if any(
                src.get('running_sessions') for src in (live.get('sources') or [])
                if key in ('all', src.get('key'))
            ) else ('本机日志空闲', 'muted', False)
        else:
            agent = None if scope == 'all' else scope.split(':', 1)[1]
            scoped = [
                r for r in self.runs
                if (agent is None or r.get('agent') == agent)
                and self.AO.in_window(r, range_key, now_t)
            ]
            overview = self.AO.build_overview(scoped, self._summary_for, range_key, now_t)
            overview['scope_label'] = ('全部 Agent · 运行场次' if agent is None
                                       else self.PR.AGENT_NAMES.get(agent, agent))
            rows = [self.AO.run_row(r, self._summary_for(r), now_t) for r in scoped]
            conn_state = ('正在观测', 'success', True) if overview.get('live') else ('监控就绪', 'muted', False)

        # Strip non-JSON-friendly internal raw refs if any
        clean_rows = []
        for row in rows:
            clean_rows.append({k: v for k, v in row.items() if k != 'raw'})

        status_counts: dict[str, int] = {'all': len(clean_rows)}
        for row in clean_rows:
            g = row.get('status_group') or 'other'
            status_counts[g] = status_counts.get(g, 0) + 1
        status_options = [{'key': 'all', 'label': '全部', 'count': status_counts['all']}]
        desktop_labels = {
            'running': '运行中',
            'completed': '已结束',
            'failed': '异常',
            'interrupted': '中断',
        }
        for k, lbl, _ in self.AO.STATUS_GROUPS:
            if desktop:
                if k in desktop_labels:
                    status_options.append({
                        'key': k,
                        'label': desktop_labels[k],
                        'count': status_counts.get(k, 0),
                    })
            else:
                status_options.append({'key': k, 'label': lbl, 'count': status_counts.get(k, 0)})

        return {
            'scope': scope,
            'range': range_key,
            'scopeOptions': scope_options,
            'rangeOptions': [{'key': k, 'label': lbl} for k, lbl, _ in self.AO.WINDOWS],
            'statusOptions': status_options,
            'overview': overview,
            'rows': clean_rows,
            'connection': {'text': conn_state[0], 'tone': conn_state[1], 'live': conn_state[2]},
            'refreshClock': self._last_refresh_clock,
        }

    def build_task_detail(self, task_key: str) -> dict[str, Any] | None:
        now_t = time.time()
        live = self._live_snapshot()
        if task_key.startswith('run:'):
            rid = task_key.split(':', 1)[1]
            run = self.run_map.get(rid)
            if not run:
                return None
            summary = self._summary_for(run)
            detail = self.AO.build_run_detail(run, summary, self.store.data, now_t)
            return detail
        if task_key.startswith('session:'):
            sid = task_key.split(':', 1)[1]
            sess = next((a for a in (live.get('agents') or []) if a.get('session_id') == sid or a.get('id') == sid), None)
            if not sess:
                return None
            src = next((s for s in (live.get('sources') or []) if s.get('key') == sess.get('agent')), None)
            view = self.LM.build_view(sess, now_t)
            return self.AO.build_session_detail(sess, src, view, self.live_service, now_t)
        return None

    def _active_agent_keys(self) -> list[str]:
        if self.use_live_host:
            return list(self.BC.all_agents())
        return list(self.BC.AGENTS)

    def build_models_payload(self) -> dict[str, Any]:
        live = self._live_snapshot()
        cards = []
        icons = self.icons
        discovered = self.AR.get_discovered() if self.use_live_host else {}
        for agent in self._active_agent_keys():
            base = self.models.get(agent) or {'agent': agent}
            merged = self.BC.resolve_agent_model_state(base, live, None)
            # Default fixture templates are not evidence of a configured model.
            if not self.use_live_host and merged.get('model_source') != 'live':
                merged = {**merged,'default_model':None,'active_model':None,'request_model':None,
                          'provider':None,'protocol':None,'reasoning_effort':None,'context_window':None}
            has_snap = bool(self.models.get(agent))
            is_loading = self._models_pending or agent in self._loading_agents
            spec = discovered.get(agent)
            icon_entry = icons.entries.get(agent, {})
            has_desktop = bool(icon_entry.get('desktop', spec.has_desktop if spec else False))
            has_cli = bool(icon_entry.get('cli', spec.has_cli if spec else False))
            is_installed = (agent in icons.entries) or bool(spec and spec.installed)
            cards.append({
                'agent': agent,
                'name': self.PR.agent_name(agent),
                'kind': merged.get('kind') or self.BC.agent_kind(agent),
                'installed': is_installed,
                'hasDesktop': has_desktop,
                'hasCli': has_cli,
                'discoverySource': spec.source if spec else 'builtin',
                'cliVersion': merged.get('cli_version') or '未获取',
                'activeModel': self.PR.model_name(merged.get('active_model') or merged.get('request_model')) if (merged.get('active_model') or merged.get('request_model')) else '未配置',
                'defaultModel': self.PR.model_name(merged.get('default_model')) if merged.get('default_model') else '',
                'modelSource': merged.get('model_source') or 'default',
                'runtimeActive': bool(merged.get('runtime_active')),
                'runtimeState': merged.get('runtime_state') or ('running' if merged.get('runtime_active') else 'stopped'),
                'runtimeStatusText': merged.get('runtime_status_text') or '未运行 · 默认模型',
                'provider': merged.get('provider') or '未配置',
                'protocol': merged.get('protocol') or '未配置',
                'contextWindow': merged.get('context_window'),
                'contextRatio': merged.get('context_ratio'),
                'maxOutputTokens': merged.get('max_output_tokens'),
                'reasoningEffort': self.PR.reasoning_name(merged.get('reasoning_effort')) if merged.get('reasoning_effort') else '未配置',
                'thinkingMode': merged.get('thinking_mode') or '',
                'runtimeParams': merged.get('runtime_params') or {},
                'liveTps': merged.get('live_tps'),
                'liveSessions': merged.get('live_sessions') or 0,
                'livePid': merged.get('live_pid'),
                'configSource': merged.get('config_source') or '未配置',
                'capturedAt': merged.get('captured_at') or '未获取',
                'hasSnapshot': has_snap,
                'hasLogo': icons.read(agent) is not None,
                'loading': is_loading,
                'phase': ('refreshing' if (is_loading and has_snap) else 'loading' if is_loading else 'ready'),
            })
        installed_cnt = sum(1 for c in cards if c['installed'])
        running_cnt = sum(1 for c in cards if c['runtimeActive'])
        live_model_cnt = sum(1 for c in cards if c['modelSource'] == 'live')
        return {
            'cards': cards,
            'agentIcons': icons.entries,
            'counts': {
                'all': len(cards),
                'running': running_cnt,
                'stopped': len(cards) - running_cnt,
                'cli': sum(c['hasCli'] for c in cards),
                'desktop': sum(c['hasDesktop'] for c in cards),
            },
            'summary': f'{len(cards)} 个 Agent · {installed_cnt} 已安装 · {running_cnt} 运行中',
            'inflight': self._models_pending or self._models_refresh_inflight,
        }

    def build_fingerprint_payload(self) -> dict[str, Any]:
        live = self._live_snapshot()
        models = self.build_models_payload()
        overview = self.fingerprint_engine.build_overview(live, models)
        cli_options = []
        card_map = {c['agent']: c for c in (models.get('cards') or [])}
        cli_keys = self.PB.allowed_cli_agents() if self.use_live_host else self.PB.ALLOWED_CLI_AGENTS
        for key in cli_keys:
            card = card_map.get(key) or {}
            cli_options.append({
                'key': key,
                'label': card.get('name') or self.PR.agent_name(key),
                'installed': bool(card.get('hasCli')),
                'activeModel': card.get('activeModel') if card.get('activeModel') not in (None, '未配置') else '',
            })
        overview['cliOptions'] = cli_options
        overview['useLiveHost'] = self.use_live_host
        overview['isCapture'] = self.is_capture
        overview['installed'] = self.installed
        overview['probeInflight'] = self._probe_inflight
        overview['identInflight'] = self._ident_inflight
        with self._lock:
            overview['progress'] = dict(self._fp_progress)
        ident_payload = self.model_identifier.build_payload()
        overview['identification'] = ident_payload
        overview['desktopHarvest'] = self.desktop_harvest.snapshot()
        overview['customProviders'] = provider_presets.list_profiles(live=self.use_live_host and not self.is_capture)
        bank_info = ident_payload.get('bank') or {}
        ident_runs = ident_payload.get('runs') or []
        summary = overview.get('summary') or {}
        summary['bankBehavioral'] = bank_info.get('totalBehavioralModels', 200)
        summary['bankDubias'] = bank_info.get('dubiasModels', 83)
        summary['bankPamela'] = bank_info.get('pamelaModels', 161)
        summary['bankTokenizerCandidates'] = bank_info.get('tokenizerCandidates', 280)
        summary['customEnrolled'] = bank_info.get('customModels', 0)
        summary['identRuns'] = len(ident_runs)
        summary['identSwaps'] = sum(1 for r in ident_runs if r.get('verdict') == 'SUSPECTED_SWAP')
        summary['identRouting'] = sum(r.get('verdict')=='SUSPECTED_ROUTING' for r in ident_runs)
        overview['summary'] = summary
        overview['refreshClock'] = self._last_refresh_clock
        return overview

    def _begin_fp_progress(self, kind: str, mode: str, eta_info: dict[str, Any]) -> float:
        started_mono = time.monotonic()
        now_ts = time.time()
        est_sec = int(eta_info.get('typicalSec') or 15)
        snap = {
            'active': True,
            'kind': kind,
            'mode': mode,
            'completed': 0,
            'total': int(eta_info.get('totalSteps') or 1),
            'pct': 0,
            'stage': '初始化探针任务',
            'startedClock': time.strftime('%H:%M:%S', time.localtime(now_ts)),
            'elapsedSec': 0,
            'etaSec': est_sec,
            'etaRangeText': eta_info.get('rangeText') or '',
            'estimatedFinishClock': time.strftime('%H:%M:%S', time.localtime(now_ts + est_sec)),
        }
        with self._lock:
            self._fp_progress = snap
        self.broadcast({'type': 'fingerprint_progress', 'progress': dict(snap)})
        return started_mono

    def _step_fp_progress(self, started_mono: float, initial_est_sec: int, done: int, total: int, stage: str) -> None:
        elapsed = max(0.0, time.monotonic() - started_mono)
        tot = max(1, int(total))
        comp = max(0, min(tot, int(done)))
        if comp >= tot:
            eta_sec = 0
        elif comp >= 1 and elapsed >= 0.4:
            rate = elapsed / comp
            eta_sec = max(1, int(round((tot - comp) * rate)))
        else:
            eta_sec = max(1, int(round(max(0.0, initial_est_sec - elapsed))))
        now_ts = time.time()
        with self._lock:
            snap = dict(self._fp_progress)
            snap.update({
                'active': True,
                'completed': comp,
                'total': tot,
                'pct': min(100, int(round((comp / tot) * 100))),
                'stage': stage,
                'elapsedSec': int(round(elapsed)),
                'etaSec': eta_sec,
                'estimatedFinishClock': time.strftime('%H:%M:%S', time.localtime(now_ts + eta_sec)),
            })
            self._fp_progress = snap
        self.broadcast({'type': 'fingerprint_progress', 'progress': dict(snap)})

    def _end_fp_progress(self) -> None:
        with self._lock:
            self._fp_progress = {'active': False}
        self.broadcast({'type': 'fingerprint_progress', 'progress': {'active': False}})

    def cancel_active_fingerprint(self) -> dict[str, Any]:
        self._probe_cancel.set()
        self._ident_cancel.set()
        return {'ok': True, 'probeInflight': self._probe_inflight, 'identInflight': self._ident_inflight}

    def run_active_probe(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self.installed:
            raise ValueError('安装版离线模式不执行演示探针；请显式使用 --live 或 --demo')
        with self._lock:
            if self._probe_inflight or self._ident_inflight:
                raise ValueError('当前已有探针正在执行，请稍候')
            self._probe_inflight = True
            self._probe_cancel.clear()
        try:
            mode = str(payload.get('mode') or 'http').lower()
            suite = str(payload.get('suite') or 'quick').lower()
            protocol = str(payload.get('protocol') or 'openai').lower()
            endpoint = str(payload.get('endpoint') or '').strip()
            api_key = str(payload.get('apiKey') or '').strip()
            cli_agent = str(payload.get('cliAgent') or 'codex').strip().lower()
            model = str(payload.get('model') or '').strip()
            runs = int(payload.get('runs') or 1)
            sim_scene = payload.get('simulateScenario') if not self.use_live_host else None
            if not self.use_live_host and sim_scene not in ('verified', 'degraded', 'relay_swap', 'budget_over'):
                sim_scene = 'verified'

            eta_info = self.PB.estimate_probe_eta(mode=mode, suite=suite, runs=runs, cli_agent=cli_agent)
            started_mono = self._begin_fp_progress('probe', mode, eta_info)

            group_label = self.PB.group_name(payload.get('groupLabel'), api_key) if mode == 'http' else ''
            channel = self.model_identifier.resolve_payload_channel(payload)
            group_id = str(payload.get('groupId') or '').strip()
            group_model_id = str(payload.get('groupModelId') or '').strip()
            grp, mdl = self.model_identifier.get_group_model(group_id, group_model_id, channel=channel) if (group_id and group_model_id) else (None, None)
            _, target_key = self.PB.probe_target(mode, protocol, cli_agent, model, endpoint, group_label)
            baseline = self.fingerprint_engine.get_probe_baseline(target_key + ':' + suite)
            seed_override = None
            if mdl:
                grp_base = (mdl.get('probeBaselines') or {}).get(suite)
                if isinstance(grp_base, dict) and grp_base.get('key') == target_key:
                    baseline = grp_base
                snap = mdl.get('snapshot')
                if not baseline and isinstance(snap, dict) and isinstance(snap.get('taskSeed'), int) and snap.get('taskVersion') == self.MI.SC.task_version():
                    seed_override = snap['taskSeed']
            result = self.PB.run_probe_suite(
                group_label=group_label,
                mode=mode,
                suite=suite,
                protocol=protocol,
                endpoint=endpoint,
                api_key=api_key,
                cli_agent=cli_agent,
                model=model,
                runs=runs,
                seed=seed_override,
                baseline=baseline,
                allow_network=self.use_live_host,
                simulate_scenario=sim_scene,
                on_progress=lambda d, t, s: self._step_fp_progress(started_mono, eta_info['typicalSec'], d, t, s),
                cancel_event=self._probe_cancel,
            )
            result['channel'] = channel
            if grp and mdl:
                result['groupId'] = grp['id']
                result['groupName'] = grp['name']
                result['groupChannel'] = grp.get('channel') or channel
                result['groupModelId'] = mdl['id']
                result['groupModelName'] = mdl['name']
                result['snapshotCompare'] = self.model_identifier.build_probe_snapshot_compare(grp['id'], mdl['id'], result)
            self.fingerprint_engine.record_probe_run(result)
        finally:
            with self._lock:
                self._probe_inflight = False
            self._end_fp_progress()

        overview = self.build_fingerprint_payload()
        self.broadcast({'type': 'fingerprint', 'fingerprint': overview})
        return {'run': result, 'overview': overview}

    def save_probe_baseline(
        self,
        run_id: str,
        *,
        group_id: str = '',
        group_model_id: str = '',
        channel: str = '',
    ) -> dict[str, Any]:
        snap = self.fingerprint_engine.set_probe_baseline(run_id)
        if snap is None:
            raise ValueError('未找到对应的探针记录')
        run_obj = next((r for r in self.fingerprint_engine.list_probe_runs() if r.get('id') == run_id), None)
        gid = str(group_id or (run_obj or {}).get('groupId') or '').strip()
        mid = str(group_model_id or (run_obj or {}).get('groupModelId') or '').strip()
        ch = str(channel or (run_obj or {}).get('groupChannel') or (run_obj or {}).get('channel') or '').strip()
        if gid and mid:
            grp, mdl = self.model_identifier.get_group_model(gid, mid, channel=ch or None)
            if grp and mdl:
                self.model_identifier.save_group_probe_baseline(gid, mid, snap)
        overview = self.build_fingerprint_payload()
        self.broadcast({'type': 'fingerprint', 'fingerprint': overview})
        return {'baseline': snap, 'overview': overview}

    def run_model_identification(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self.installed:
            raise ValueError('安装版离线模式不执行演示盲测；请显式使用 --live 或 --demo')
        with self._lock:
            if self._ident_inflight or self._probe_inflight:
                raise ValueError('当前已有模型盲测识别正在执行，请稍候')
            self._ident_inflight = True
            self._ident_cancel.clear()
        try:
            p = payload or {}
            mode = str(p.get('mode') or 'http').lower()
            eng = str(p.get('engine') or '').strip().lower() or (
                'dubias' if str(p.get('simScenario') or '').startswith(('ds1214', 'gpt63', 'gemini4')) else 'pamela'
            )
            eta_info = self.MI.estimate_ident_eta(
                mode=mode,
                profile=str(p.get('profile') or 'standard'),
                engine=eng,
                include_tokenizer=bool(p.get('includeTokenizer', True)),
                cli_agent=str(p.get('cliAgent') or 'codex'),
            )
            if p.get('sixChecks') is True:
                eta_info.update(totalSteps=self.MI.SC.request_limit(str(p.get("model") or "").strip(),
                                                                         p.get("includeTokenizer",True)),
                                typicalSec=95,rangeText="按请求进度更新")
            started_mono = self._begin_fp_progress('identify', mode, eta_info)
            result = self.model_identifier.run_identification(
                p,
                allow_network=self.use_live_host,
                on_progress=lambda d, t, s: self._step_fp_progress(started_mono, eta_info['typicalSec'], d, t, s),
                cancel_event=self._ident_cancel,
            )
        finally:
            with self._lock:
                self._ident_inflight = False
            self._end_fp_progress()
        overview = self.build_fingerprint_payload()
        self.broadcast({'type': 'fingerprint', 'fingerprint': overview})
        return {'run': result, 'overview': overview}

    def desktop_reset(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self.installed:
            raise ValueError('安装版离线模式不执行指纹桌面回采；请显式使用 --live 或 --demo')
        p = payload or {}
        snap = self.desktop_harvest.reset(
            client=str(p.get('client') or 'antigravity'),
            profile=str(p.get('profile') or 'quick'),
            claimed_model=str(p.get('model') or ''),
        )
        overview = self.build_fingerprint_payload()
        self.broadcast({'type': 'fingerprint', 'fingerprint': overview})
        return {'desktop': snap, 'overview': overview}

    def desktop_harvest_logs(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self.installed:
            raise ValueError('安装版离线模式不执行指纹桌面回采；请显式使用 --live 或 --demo')
        p = payload or {}
        res = self.desktop_harvest.harvest_logs(
            live_snapshot=self._live_snapshot(),
            client=str(p.get('client') or ''),
            claimed_model=str(p.get('model') or ''),
            allow_live_host=self.use_live_host,
            sim_model=str(p.get('simModel') or ''),
        )
        overview = self.build_fingerprint_payload()
        self.broadcast({'type': 'fingerprint', 'fingerprint': overview})
        return {**res, 'overview': overview}

    def desktop_ingest_paste(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self.installed:
            raise ValueError('安装版离线模式不执行指纹桌面回采；请显式使用 --live 或 --demo')
        p = payload or {}
        res = self.desktop_harvest.ingest_paste(
            text=str(p.get('text') or ''),
            client=str(p.get('client') or ''),
            claimed_model=str(p.get('model') or ''),
            profile=str(p.get('profile') or ''),
            auto_score=bool(p.get('autoScore', True)),
        )
        overview = self.build_fingerprint_payload()
        self.broadcast({'type': 'fingerprint', 'fingerprint': overview})
        return {**res, 'overview': overview}

    def desktop_score(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self.installed:
            raise ValueError('安装版离线模式不执行指纹桌面回采；请显式使用 --live 或 --demo')
        p = payload or {}
        res = self.desktop_harvest.score_session(claimed_model=str(p.get('model') or ''))
        overview = self.build_fingerprint_payload()
        self.broadcast({'type': 'fingerprint', 'fingerprint': overview})
        return {**res, 'overview': overview}

    def enroll_custom_model(
        self,
        run_id: str,
        *,
        model_id: str = '',
        vendor: str = '',
        note: str = '',
    ) -> dict[str, Any]:
        entry = self.model_identifier.enroll_from_run(
            run_id,
            model_id=model_id,
            vendor=vendor,
            note=note,
        )
        overview = self.build_fingerprint_payload()
        self.broadcast({'type': 'fingerprint', 'fingerprint': overview})
        return {'enrolled': entry, 'overview': overview}

    def delete_custom_model(self, model_id: str) -> dict[str, Any]:
        removed = self.model_identifier.delete_custom_model(model_id)
        if not removed:
            raise ValueError('仅可删除本机自收录模型（内置参考库为只读）')
        overview = self.build_fingerprint_payload()
        self.broadcast({'type': 'fingerprint', 'fingerprint': overview})
        return {'removed': model_id, 'overview': overview}

    def _preload_hub_live(self):
        res = self.hub_bridge.get_catalog(force=True)
        self.broadcast({
            'type': 'hub_catalog',
            'hub': {**res, 'clients': self.build_hub_clients_payload(res.get('data'))},
        })

    def build_hub_clients_payload(self, catalog_data: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        snap = self._live_snapshot()
        sources = snap.get('sources') or []
        agents_map = (catalog_data or {}).get('agents') or {}
        rows = []
        for src in sources:
            key = str(src.get('key') or '')
            label = str(src.get('label') or self.PR.agent_name(key))
            hub_agent = BENCH_TO_HUB_AGENT.get(key, label)
            stats = agents_map.get(hub_agent)
            if stats is None and label in agents_map:
                hub_agent = label
                stats = agents_map.get(label)
            n, b, o = stats if isinstance(stats, (list, tuple)) and len(stats) == 3 else (None, None, None)
            pids = src.get('pids') or []
            rows.append({
                'key': key,
                'label': label,
                'running': bool(src.get('running')),
                'status': str(src.get('status') or ('idle' if src.get('running') else 'offline')),
                'runningSessions': int(src.get('running_sessions') or 0),
                'pidCount': len(pids) if pids else (1 if src.get('running') else 0),
                'hubAgent': hub_agent if stats is not None else '',
                'files': n,
                'bytes': b,
                'outputs': o,
                'hasLogo': self.get_agent_logo_png(key) is not None,
            })
        return rows

    def build_hub_bootstrap_payload(self) -> dict[str, Any]:
        if not self.use_live_host:
            res = self.hub_bridge.get_catalog()
            return {**res, 'clients': self.build_hub_clients_payload(res.get('data'))}
        summary = self.hub_bridge.status_summary()
        with self.hub_bridge._lock:
            cached = self.hub_bridge._catalog_cache
        data = cached.get('data') if cached else None
        return {
            'ok': bool(cached.get('ok')) if cached else summary['connected'],
            'mode': summary['mode'],
            'error': summary['error'],
            'providerPath': str(self.hub_bridge.use_live_host and PROVIDER or ''),
            'loading': cached is None and not summary['error'],
            'data': data,
            'clients': self.build_hub_clients_payload(data),
        }

    def build_bootstrap(self) -> dict[str, Any]:
        with self._lock:
            self.weather = self.GW.normalize_weather(self.weather)
            weather = self.weather
        return {
            'season': self.season,
            'weather': weather,
            'installed': self.installed,
            'autoWeather': self.auto_weather,
            'allowGeoSync': self.allow_geo_sync,
            'geoSyncing': self.geo_syncing,
            'geoSnapshot': self.geo_snapshot,
            'geoSummary': self.GW.format_geo_summary(
                self.geo_snapshot, auto_enabled=self.auto_weather, syncing=self.geo_syncing,
            ),
            'isCapture': self.is_capture,
            'refreshing': self._manual_refresh_inflight,
            'useLiveHost': self.use_live_host,
            'seasons': [
                {
                    'key': k,
                    'name': self.SEASON_META[k]['name'],
                    'short': self.SEASON_META[k]['short'],
                    'swatches': [self._theme_matrix[k][weather][role] for role in ('surface','sidebar','primary','accent','accentText')],
                    'accent': self.SEASON_META[k]['monitor']['accent'],
                }
                for k in self.SEASON_ORDER
            ],
            'weathers': [
                {
                    'key': k,
                    'title': self.WEATHER_META[k]['title'],
                    'summary': self.WEATHER_META[k]['summary'],
                    'icon': self.WEATHER_META[k]['icon'],
                    'accent': self.WEATHER_META[k]['accent'],
                }
                for k in self.WEATHER_ORDER
            ],
            'themes': self._theme_matrix,
            'instruments': instrument_design.bootstrap(),
            'cloudVariant': self.cloud_variant,
            'rainIntensity': self.rain_intensity,
            'logoAgents': [a for a in self._active_agent_keys() if self.get_agent_logo_png(a) is not None],
            'agentIcons': self.icons.entries,
            'monitor': self.build_monitor_payload(),
            'agentMonitor': self.build_agent_monitor_payload(),
            'models': self.build_models_payload(),
            'fingerprint': self.build_fingerprint_payload(),
            'hub': self.build_hub_bootstrap_payload(),
        }

    # ------------------------------------------------------------ Actions
    def trigger_manual_refresh(self) -> dict[str, Any]:
        with self._lock:
            if self._manual_refresh_inflight:
                return {'coalesced': True, 'gen': self._manual_refresh_gen}
            self._manual_refresh_gen += 1
            gen = self._manual_refresh_gen
            self._manual_refresh_inflight = True
        self.broadcast({'type': 'refresh_state', 'refreshing': True, 'gen': gen})

        def _work():
            started = time.monotonic()
            failed = False
            try:
                if self.use_live_host:
                    self.refresh_agent_icons()
                    self.live_service.refresh_once()
                else:
                    self._fake_live._scan_seq += 1
            except Exception:
                failed = True
            # Qoder exact 500ms 1-turn refresh spin beat
            remain = max(0.0, 0.50 - (time.monotonic() - started))
            if remain > 0:
                time.sleep(remain)
            with self._lock:
                self._manual_refresh_inflight = False
                if failed:
                    self.broadcast({'type':'refresh_state', 'refreshing':False, 'gen':gen,
                                    'toast':'刷新失败，保留上次快照'})
                    return
                self._last_refresh_clock = time.strftime('%H:%M:%S')
            self.broadcast({
                'type': 'refresh_state',
                'refreshing': False,
                'gen': gen,
                'refreshClock': self._last_refresh_clock,
                'monitor': self.build_monitor_payload(),
                'agentMonitor': self.build_agent_monitor_payload(),
                'models': self.build_models_payload(),
                'fingerprint': self.build_fingerprint_payload(),
            })
            if self.use_live_host:
                threading.Thread(
                    target=self._preload_hub_live, daemon=True, name='agenthub-refresh',
                ).start()

        threading.Thread(target=_work, daemon=True, name='webview-manual-refresh').start()
        return {'coalesced': False, 'gen': gen}

    def trigger_models_refresh(self, *, agent: str | None = None, initial: bool = False) -> dict[str, Any]:
        if self.installed:
            # Installed mode never fabricates model snapshots; real refresh
            # belongs to the explicit live-host mode.
            return {'coalesced': True, 'installed': True}
        with self._lock:
            self._models_pending = False
            targets = [agent] if agent else self._active_agent_keys()
            # Single-flight per adapter: a full reload never races a card reload.
            targets = [a for a in targets if a not in self._loading_agents]
            if not targets or (not agent and self._models_refresh_inflight):
                return {'coalesced': True}
            if not agent:
                self._models_refresh_gen += 1
                self._models_refresh_inflight = True
            gen = self._models_refresh_gen
            self._loading_agents.update(targets)
        self.broadcast({'type': 'models', 'models': self.build_models_payload()})

        def _work():
            failures = []
            if self.use_live_host and not initial:
                self.refresh_agent_icons()
            for idx, a in enumerate(targets, 1):
                try:
                    if self.use_live_host:
                        snap = self.BC.model_snapshot(a, with_hash=False)
                    else:
                        time.sleep(0.06)
                        snap = dict(self.models.get(a) or {'agent': a})
                        snap['captured_at'] = time.strftime('%Y-%m-%dT%H:%M:%S')
                    with self._lock:
                        self.models[a] = snap
                except Exception:
                    failures.append(self.PR.agent_name(a))
                finally:
                    with self._lock:
                        self._loading_agents.discard(a)
                if idx % 3 == 0 and idx < len(targets):
                    self.broadcast({'type': 'models', 'models': self.build_models_payload()})
            with self._lock:
                if not agent:
                    self._models_refresh_inflight = False
            note = ('读取失败，保留上次配置：' + '、'.join(failures)) if failures else ('' if initial else '模型信息已刷新')
            self.broadcast({'type': 'models', 'models': self.build_models_payload(), 'toast':note})

        threading.Thread(target=_work, daemon=True, name='webview-models-refresh').start()
        return {'coalesced': False, 'gen': gen}

    def toggle_demo_codex(self) -> dict[str, Any]:
        if self.use_live_host or self.installed:
            return {'ok': False}
        snap = self._fake_live._snapshot
        now_run = False
        for src in snap.get('sources') or []:
            if src.get('key') == 'codex':
                now_run = not bool(src.get('running'))
                src['running'] = now_run
                src['running_sessions'] = 1 if now_run else 0
                src['status'] = 'thinking' if now_run else 'offline'
                for ag in snap.get('agents') or []:
                    if ag.get('agent') == 'codex':
                        ag['running'] = now_run
                        ag['status'] = 'thinking' if now_run else 'offline'
                        ag['status_text'] = '模型生成中' if now_run else '进程未运行'
                break
        self.broadcast({
            'type': 'snapshot',
            'monitor': self.build_monitor_payload(),
            'agentMonitor': self.build_agent_monitor_payload(),
            'models': self.build_models_payload(),
            'refreshClock': self._last_refresh_clock,
            'toast': f"Demo 切换：Codex 已切换为 {'运行中（实时模型）' if now_run else '未运行（默认模型）'}",
        })
        return {'ok': True, 'running': now_run}

    def refresh_agent_icons(self):
        with self._icon_lock:
            if self.use_live_host:
                discovered = self.AR.refresh_registry(scan_host=True)
                if hasattr(self.live_service, 'sync_adapters'):
                    self.live_service.sync_adapters(self.LA.merged_adapters(discovered))
                detected = agent_icons.detect(self.BC)
                self.icons = agent_icons.InstalledIcons(detected, extra_specs=discovered)
            else:
                detected = agent_icons.synthetic(self.models)
                self.icons = agent_icons.InstalledIcons(detected)
            return self.icons.entries

    def get_agent_logo_png(self, agent: str, channel: str = 'auto') -> bytes | None:
        return self.icons.read(agent, channel)


def create_app(state: BenchBackendState) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_api):
        state.attach_loop(asyncio.get_running_loop())
        try:
            yield
        finally:
            state._loop = None

    api = FastAPI(title='Agent Bench WebView2 Backend', lifespan=lifespan)

    @api.get('/')
    async def index():
        theme = state._theme_matrix[state.season][state.weather]
        initial = ';'.join('--'+k+':'+theme[k] for k in ('bg','ink','surface','muted','border'))
        html = (WEB_DIR/'index.html').read_text(encoding='utf8')
        return Response(html.replace('<html ', '<html style="'+initial+'" ',1),media_type='text/html')

    @api.get('/favicon.ico', include_in_schema=False)
    async def favicon():
        return FileResponse(APP_DIR / 'agent-bench.ico', media_type='image/x-icon')

    @api.get('/api/ready')
    async def ready():
        return {'ready': True}

    @api.get('/api/bootstrap')
    async def get_bootstrap():
        return JSONResponse(state.build_bootstrap())

    def guard_collaboration(request: Request):
        host = request.headers.get('host', '')
        if (not re.fullmatch(r'127\.0\.0\.1:\d{1,5}', host)
                or request.headers.get('x-bench-collaboration') != '1'
                or request.headers.get('sec-fetch-site', 'same-origin') != 'same-origin'
                or request.headers.get('origin', f'http://{host}') != f'http://{host}'):
            raise HTTPException(status_code=403, detail='Local Bench UI only')

    @api.get('/api/collaboration')
    def get_collaboration(request: Request, sample: str = 'normal'):
        guard_collaboration(request)
        if state.superagent:
            result = state.superagent.snapshot()
        elif state.installed:
            result = {'mode': 'installed', 'connection': 'offline', 'data': None,
                      'generated_at': None}
        else:
            result = demo_snapshot(sample if state.is_capture else 'normal')
        return JSONResponse(result, headers={'Cache-Control': 'no-store',
            'Cross-Origin-Resource-Policy': 'same-origin', 'X-Content-Type-Options': 'nosniff'})

    @api.post('/api/collaboration/design')
    async def post_collaboration_design(request: Request):
        guard_collaboration(request)
        content = bytearray()
        async for chunk in request.stream():
            if len(content) + len(chunk) > MAX_UPLOAD:
                raise HTTPException(status_code=413, detail='Design file too large')
            content.extend(chunk)
        try:
            styles = await asyncio.to_thread(read_styles, content)
        except (ValueError, KeyError, TypeError, OSError, BadZipFile, RuntimeError, RecursionError):
            raise HTTPException(status_code=422, detail='Invalid collaboration design file') from None
        return JSONResponse(styles, headers={'Cache-Control': 'no-store'})

    @api.post('/api/focus/design')
    async def preview_design(request: Request):
        from focus_design import read_focus
        host = request.headers.get('host','')
        if (not re.fullmatch(r'127\.0\.0\.1:\d{1,5}', host)
                or request.headers.get('x-bench-design') != '1'
                or request.headers.get('sec-fetch-site', 'same-origin') != 'same-origin'
                or request.headers.get('origin', f'http://{host}') != f'http://{host}'):
            raise HTTPException(status_code=403, detail='Local preview only')
        content = bytearray()
        async for chunk in request.stream():
            if len(content) + len(chunk) > MAX_UPLOAD:
                raise HTTPException(status_code=413, detail='Design file too large')
            content.extend(chunk)
        try:
            styles = await asyncio.to_thread(read_focus, content)
        except (ValueError, KeyError, TypeError, OSError, BadZipFile, RuntimeError, RecursionError):
            raise HTTPException(status_code=422, detail='Invalid design file') from None
        return JSONResponse(styles, headers={'Cache-Control':'no-store'})

    @api.get('/api/monitor')
    async def get_monitor(source: str | None = None, session_id: str | None = None):
        with state._lock:
            if source is not None:
                state.monitor_source = source
                state.monitor_session_id = session_id
            elif session_id is not None:
                state.monitor_session_id = session_id
        return JSONResponse(state.build_monitor_payload())

    @api.get('/api/agent-monitor')
    async def get_agent_monitor(scope: str | None = None, range: str | None = None):
        return JSONResponse(state.build_agent_monitor_payload(scope=scope, range_key=range))

    @api.get('/api/task-detail/{task_key:path}')
    async def get_task_detail(task_key: str):
        detail = state.build_task_detail(task_key)
        if detail is None:
            return JSONResponse({'error': 'not_found'}, status_code=404)
        return JSONResponse(detail)

    @api.post('/api/refresh')
    async def post_refresh():
        return JSONResponse(state.trigger_manual_refresh())

    @api.post('/api/models/refresh')
    async def post_models_refresh(payload: dict[str, Any] | None = None):
        agent = (payload or {}).get('agent')
        if agent is not None and (not isinstance(agent, str) or agent not in state._active_agent_keys()):
            raise HTTPException(status_code=422, detail='Unknown agent')
        return JSONResponse(state.trigger_models_refresh(agent=agent))

    @api.get('/api/agents/discover')
    async def get_discovered_agents():
        return JSONResponse({
            'agents': state.AR.export_summary() if state.use_live_host else [],
            'activeKeys': state._active_agent_keys(),
        })

    @api.post('/api/agents/discover')
    async def post_discovered_agents():
        if state.use_live_host:
            state.refresh_agent_icons()
            state.trigger_models_refresh()
        return JSONResponse({
            'agents': state.AR.export_summary() if state.use_live_host else [],
            'activeKeys': state._active_agent_keys(),
        })

    @api.post('/api/theme')
    async def post_theme(payload: dict[str, Any]):
        if 'weather' in payload and payload['weather'] not in state.GW.VALID_WEATHERS:
            raise HTTPException(status_code=422, detail='Unknown weather')
        if 'rainIntensity' in payload:
            level = payload['rainIntensity']
            if level not in state.GW.RAIN_LEVELS or len(payload) != 1:
                raise HTTPException(status_code=422, detail='Unknown rain intensity or mixed settings')
            with state._lock:
                state.rain_intensity = level
                state.remember_theme()
            return JSONResponse({'rainIntensity': level, 'autoWeather': state.auto_weather})
        # Choosing an arrangement is not a request to disable automatic weather.
        if 'cloudVariant' in payload:
            variant = payload['cloudVariant']
            if not isinstance(variant, str) or variant not in ('a', 'b', 'c') or len(payload) != 1:
                raise HTTPException(status_code=422, detail='Unknown cloud layout')
            with state._lock:
                state.cloud_variant = variant
                state.remember_theme()
            return JSONResponse({'cloudVariant': variant})
        season = payload.get('season')
        weather = payload.get('weather')
        auto_sync = bool(payload.get('autoSync', False))
        with state._lock:
            if not auto_sync:
                state.auto_weather = False
                state.geo_syncing = False
                state.geo_service.set_enabled(False)
            if season:
                state.season = state.GW.normalize_season(season)
            if weather in state.GW.VALID_WEATHERS:
                state.weather = weather
            state.remember_theme()
        return JSONResponse({
            'season': state.season,
            'weather': state.weather,
            'autoWeather': state.auto_weather,
            'geoSummary': state.GW.format_geo_summary(
                state.geo_snapshot, auto_enabled=state.auto_weather, syncing=state.geo_syncing,
            ),
        })

    @api.post('/api/geo/toggle')
    async def post_geo_toggle(payload: dict[str, Any]):
        if not state.allow_geo_sync: raise HTTPException(403)
        enabled = bool(payload.get('enabled', True))
        with state._lock:
            state.auto_weather = enabled
            if not enabled: state.geo_syncing = False
            state.geo_service.set_enabled(enabled)
            if enabled and state.allow_geo_sync:
                state.geo_syncing = True
                state.geo_service.refresh_now()
            state.remember_theme()
        return JSONResponse({
            'autoWeather': state.auto_weather,
            'syncing': state.geo_syncing,
            'geoSummary': state.GW.format_geo_summary(
                state.geo_snapshot, auto_enabled=state.auto_weather, syncing=state.geo_syncing,
            ),
        })

    @api.post('/api/geo/sync')
    async def post_geo_sync():
        if not state.allow_geo_sync: raise HTTPException(403)
        with state._lock:
            state.auto_weather = True
            state.geo_service.set_enabled(True)
            if state.allow_geo_sync:
                state.geo_syncing = True
                state.geo_service.refresh_now()
            state.remember_theme()
        return JSONResponse({
            'autoWeather': state.auto_weather,
            'syncing': state.geo_syncing,
            'geoSummary': state.GW.format_geo_summary(
                state.geo_snapshot, auto_enabled=state.auto_weather, syncing=state.geo_syncing,
            ),
        })

    @api.post('/api/demo/state')
    async def post_demo_state(payload: dict[str, Any]):
        if state.installed:
            # Demo/state switches are inert unless --demo/--capture selected
            # the isolated fixture runtime.
            return JSONResponse(state.build_monitor_payload())
        val = str(payload.get('state') or 'normal')
        if val == 'toggle_codex':
            return JSONResponse(state.toggle_demo_codex())
        if val in ('normal', 'zero', 'missing', 'warning', 'degraded'):
            state.demo_state = val
        return JSONResponse(state.build_monitor_payload())

    def guard_fingerprint(request: Request):
        host = request.headers.get('host', '')
        if (not re.fullmatch(r'(127\.0\.0\.1:\d{1,5}|testserver)', host)
                or request.headers.get('x-bench-fingerprint') != '1'
                or request.headers.get('sec-fetch-site', 'same-origin') != 'same-origin'
                or request.headers.get('origin', f'http://{host}') != f'http://{host}'):
            raise HTTPException(status_code=403, detail='Local Bench UI only')

    @api.get('/api/fingerprint')
    async def get_fingerprint():
        return JSONResponse(state.build_fingerprint_payload(), headers={'Cache-Control': 'no-store'})

    @api.post('/api/fingerprint/probe')
    async def post_fingerprint_probe(request: Request, payload: dict[str, Any]):
        guard_fingerprint(request)
        try:
            resolved = provider_presets.resolve(payload, live=state.use_live_host and not state.is_capture)
            res = await asyncio.to_thread(state.run_active_probe, resolved)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return JSONResponse(res, headers={'Cache-Control': 'no-store'})

    @api.post('/api/fingerprint/baseline')
    async def post_fingerprint_baseline(request: Request, payload: dict[str, Any]):
        guard_fingerprint(request)
        p = payload or {}
        run_id = str(p.get('runId') or '').strip()
        if not run_id:
            raise HTTPException(status_code=422, detail='runId required')
        try:
            res = state.save_probe_baseline(
                run_id,
                group_id=str(p.get('groupId') or '').strip(),
                group_model_id=str(p.get('groupModelId') or '').strip(),
                channel=str(p.get('channel') or p.get('provider') or '').strip(),
            )
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        return JSONResponse(res, headers={'Cache-Control': 'no-store'})

    @api.get('/api/fingerprint/bank')
    async def get_fingerprint_bank(q: str = '', limit: int = 80):
        return JSONResponse(
            state.model_identifier.list_bank(query=q, limit=limit),
            headers={'Cache-Control': 'no-store'},
        )

    @api.post('/api/fingerprint/custom')
    async def post_custom_settings(request: Request, payload: dict[str, Any]):
        guard_fingerprint(request)
        try:
            result = provider_presets.custom_settings(payload, live=state.use_live_host and not state.is_capture)
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        return JSONResponse(result, headers={'Cache-Control': 'no-store'})

    @api.post('/api/fingerprint/models')
    async def post_fingerprint_models(request: Request, payload: dict[str, Any]):
        guard_fingerprint(request)
        try:
            p = provider_presets.resolve(payload, live=state.use_live_host and not state.is_capture)
            async with asyncio.timeout(10):
                res = await asyncio.to_thread(
                    state.PB.fetch_endpoint_models,
                    protocol=str(p.get('protocol') or 'openai'),
                    endpoint=str(p.get('endpoint') or ''),
                    api_key=str(p.get('apiKey') or ''),
                    allow_network=state.use_live_host and not state.is_capture,
                )
        except TimeoutError:
            raise HTTPException(status_code=504, detail='拉取列表超时，请检查地址后重试') from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return JSONResponse(res, headers={'Cache-Control': 'no-store'})

    @api.post('/api/fingerprint/identify')
    async def post_fingerprint_identify(request: Request, payload: dict[str, Any]):
        guard_fingerprint(request)
        try:
            resolved = provider_presets.resolve(payload, live=state.use_live_host and not state.is_capture)
            res = await asyncio.to_thread(state.run_model_identification, resolved)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return JSONResponse(res, headers={'Cache-Control': 'no-store'})

    @api.post('/api/fingerprint/bank/enroll')
    async def post_fingerprint_enroll(request: Request, payload: dict[str, Any]):
        guard_fingerprint(request)
        p = payload or {}
        run_id = str(p.get('runId') or '').strip()
        if not run_id:
            raise HTTPException(status_code=422, detail='runId required')
        try:
            res = state.enroll_custom_model(
                run_id,
                model_id=str(p.get('modelId') or '').strip(),
                vendor=str(p.get('vendor') or '').strip(),
                note=str(p.get('note') or '').strip(),
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        return JSONResponse(res, headers={'Cache-Control': 'no-store'})

    @api.delete('/api/fingerprint/bank/{model_id:path}')
    async def delete_fingerprint_bank_model(request: Request, model_id: str):
        guard_fingerprint(request)
        try:
            res = state.delete_custom_model(model_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        return JSONResponse(res, headers={'Cache-Control': 'no-store'})

    @api.post('/api/fingerprint/bank/update')
    async def post_fingerprint_bank_update(request: Request, payload: dict[str, Any] | None = None):
        guard_fingerprint(request)
        p = payload or {}
        kwargs: dict[str, Any] = {'allow_network': state.use_live_host and not state.is_capture}
        if p.get('apiBase') and state.PB._is_loopback_url(str(p.get('apiBase'))):
            kwargs['api_base'] = str(p['apiBase'])
        if p.get('rawBase') and state.PB._is_loopback_url(str(p.get('rawBase'))):
            kwargs['raw_base'] = str(p['rawBase'])
        try:
            res = await asyncio.to_thread(state.model_identifier.update_dubias_bank, **kwargs)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return JSONResponse({**res, 'overview': state.build_fingerprint_payload()}, headers={'Cache-Control': 'no-store'})

    @api.post('/api/fingerprint/bank/rollback')
    async def post_fingerprint_bank_rollback(request: Request):
        guard_fingerprint(request)
        try:
            res = state.model_identifier.rollback_dubias_bank()
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        return JSONResponse({**res, 'overview': state.build_fingerprint_payload()}, headers={'Cache-Control': 'no-store'})

    @api.get('/api/fingerprint/groups')
    async def get_fingerprint_groups(channel: str = ''):
        return JSONResponse(
            {'groups': state.model_identifier.list_groups(channel=channel or None)},
            headers={'Cache-Control': 'no-store'},
        )

    @api.post('/api/fingerprint/groups')
    async def post_fingerprint_group(request: Request, payload: dict[str, Any]):
        guard_fingerprint(request)
        p = payload or {}
        try:
            channel = str(p.get('channel') or p.get('provider') or '').strip()
            grp = state.model_identifier.create_group(str(p.get('name') or ''), channel=channel)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        overview = state.build_fingerprint_payload()
        state.broadcast({'type': 'fingerprint', 'fingerprint': overview})
        return JSONResponse({'group': grp, 'overview': overview}, headers={'Cache-Control': 'no-store'})

    @api.delete('/api/fingerprint/groups/{group_id}')
    async def delete_fingerprint_group(request: Request, group_id: str):
        guard_fingerprint(request)
        if not state.model_identifier.delete_group(group_id):
            raise HTTPException(status_code=404, detail='未找到指定分组')
        overview = state.build_fingerprint_payload()
        state.broadcast({'type': 'fingerprint', 'fingerprint': overview})
        return JSONResponse({'removed': group_id, 'overview': overview}, headers={'Cache-Control': 'no-store'})

    @api.post('/api/fingerprint/groups/{group_id}/models')
    async def post_fingerprint_group_model(request: Request, group_id: str, payload: dict[str, Any]):
        guard_fingerprint(request)
        p = payload or {}
        try:
            mdl, grp = state.model_identifier.create_group_model(group_id, str(p.get('name') or ''))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        overview = state.build_fingerprint_payload()
        state.broadcast({'type': 'fingerprint', 'fingerprint': overview})
        return JSONResponse({'model': mdl, 'group': grp, 'overview': overview}, headers={'Cache-Control': 'no-store'})

    @api.delete('/api/fingerprint/groups/{group_id}/models/{model_id}')
    async def delete_fingerprint_group_model(request: Request, group_id: str, model_id: str):
        guard_fingerprint(request)
        if not state.model_identifier.delete_group_model(group_id, model_id):
            raise HTTPException(status_code=404, detail='未找到指定模型')
        overview = state.build_fingerprint_payload()
        state.broadcast({'type': 'fingerprint', 'fingerprint': overview})
        return JSONResponse({'removed': model_id, 'overview': overview}, headers={'Cache-Control': 'no-store'})

    @api.post('/api/fingerprint/ident-snapshot')
    async def post_fingerprint_ident_snapshot(request: Request, payload: dict[str, Any]):
        guard_fingerprint(request)
        p = payload or {}
        run_id = str(p.get('runId') or '').strip()
        if not run_id:
            raise HTTPException(status_code=422, detail='runId required')
        try:
            snap = state.model_identifier.save_ident_snapshot(
                run_id,
                group_id=str(p.get('groupId') or '').strip(),
                group_model_id=str(p.get('groupModelId') or '').strip(),
                channel=str(p.get('channel') or p.get('provider') or '').strip(),
            )
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        overview = state.build_fingerprint_payload()
        state.broadcast({'type': 'fingerprint', 'fingerprint': overview})
        return JSONResponse({'snapshot': snap, 'overview': overview}, headers={'Cache-Control': 'no-store'})

    @api.post('/api/fingerprint/cancel')
    async def post_fingerprint_cancel(request: Request):
        guard_fingerprint(request)
        return JSONResponse(state.cancel_active_fingerprint(), headers={'Cache-Control': 'no-store'})

    @api.post('/api/fingerprint/desktop/reset')
    async def post_fingerprint_desktop_reset(request: Request, payload: dict[str, Any] | None = None):
        guard_fingerprint(request)
        try:
            res = state.desktop_reset(payload or {})
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        return JSONResponse(res, headers={'Cache-Control': 'no-store'})

    @api.post('/api/fingerprint/desktop/harvest')
    async def post_fingerprint_desktop_harvest(request: Request, payload: dict[str, Any] | None = None):
        guard_fingerprint(request)
        try:
            res = await asyncio.to_thread(state.desktop_harvest_logs, payload or {})
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        return JSONResponse(res, headers={'Cache-Control': 'no-store'})

    @api.post('/api/fingerprint/desktop/paste')
    async def post_fingerprint_desktop_paste(request: Request, payload: dict[str, Any]):
        guard_fingerprint(request)
        try:
            res = state.desktop_ingest_paste(payload or {})
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        return JSONResponse(res, headers={'Cache-Control': 'no-store'})

    @api.post('/api/fingerprint/desktop/score')
    async def post_fingerprint_desktop_score(request: Request, payload: dict[str, Any] | None = None):
        guard_fingerprint(request)
        try:
            res = state.desktop_score(payload or {})
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        return JSONResponse(res, headers={'Cache-Control': 'no-store'})

    def guard_hub(request: Request):
        host = request.headers.get('host', '')
        if (not re.fullmatch(r'(127\.0\.0\.1:\d{1,5}|testserver)', host)
                or request.headers.get('x-bench-hub') != '1'
                or request.headers.get('sec-fetch-site', 'same-origin') != 'same-origin'
                or request.headers.get('origin', f'http://{host}') != f'http://{host}'):
            raise HTTPException(status_code=403, detail='Local Bench UI only')

    @api.get('/api/hub/catalog')
    async def get_hub_catalog(force: int = 0):
        res = await asyncio.to_thread(state.hub_bridge.get_catalog, force=bool(force))
        return JSONResponse(
            {**res, 'clients': state.build_hub_clients_payload(res.get('data'))},
            headers={'Cache-Control': 'no-store'},
        )

    @api.post('/api/hub/refresh')
    async def post_hub_refresh(request: Request):
        guard_hub(request)
        state.hub_bridge.invalidate()
        res = await asyncio.to_thread(state.hub_bridge.get_catalog, force=True)
        payload = {**res, 'clients': state.build_hub_clients_payload(res.get('data'))}
        state.broadcast({'type': 'hub_catalog', 'hub': payload})
        return JSONResponse(payload, headers={'Cache-Control': 'no-store'})

    @api.get('/api/hub/clients')
    async def get_hub_clients():
        res = state.hub_bridge.get_catalog()
        return JSONResponse(
            {'clients': state.build_hub_clients_payload(res.get('data')), 'ok': res.get('ok', False)},
            headers={'Cache-Control': 'no-store'},
        )

    @api.get('/api/hub/files')
    async def get_hub_files(
        q: str = '', source: str = '当前', pid: str = '', agent: str = '',
        category: str = '', unit: str = '', sort: str = '最新', page: int = 0, limit: int = 60,
    ):
        params = {
            'q': q, 'source': source, 'pid': pid, 'agent': agent,
            'category': category, 'unit': unit, 'sort': sort,
            'page': max(0, page), 'limit': min(100, max(1, limit)),
        }
        try:
            res = await asyncio.to_thread(state.hub_bridge.query_files, params)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from None
        return JSONResponse(res, headers={'Cache-Control': 'no-store'})

    @api.get('/api/hub/storage')
    async def get_hub_storage(force: int = 0):
        try:
            res = await asyncio.to_thread(state.hub_bridge.get_storage, force=bool(force))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from None
        return JSONResponse(res, headers={'Cache-Control': 'no-store'})

    @api.post('/api/hub/check')
    async def post_hub_check(request: Request, payload: dict[str, Any]):
        guard_hub(request)
        path = str((payload or {}).get('path') or '').strip()
        if not path:
            raise HTTPException(status_code=422, detail='path required')
        try:
            res = await asyncio.to_thread(state.hub_bridge.check_path, path)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from None
        return JSONResponse(res, headers={'Cache-Control': 'no-store'})

    @api.post('/api/hub/folder')
    async def post_hub_folder(request: Request, payload: dict[str, Any]):
        guard_hub(request)
        p = payload or {}
        try:
            res = await asyncio.to_thread(
                state.hub_bridge.open_folder,
                str(p.get('path') or ''),
                int(p.get('size') or 0),
                str(p.get('mtime') or ''),
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from None
        return JSONResponse(res, headers={'Cache-Control': 'no-store'})

    @api.post('/api/hub/tasks')
    async def post_hub_create_task(request: Request, payload: dict[str, Any]):
        guard_hub(request)
        p = payload or {}
        create_args = {
            'name': str(p.get('name') or '').strip(),
            'pid': str(p.get('pid') or 'NEW'),
            'scope': str(p.get('scope') or ''),
        }
        try:
            created = await asyncio.to_thread(state.hub_bridge.mutate_task, 'create', create_args)
            bind_file = p.get('bindFile')
            if isinstance(bind_file, dict) and bind_file.get('path'):
                await asyncio.to_thread(state.hub_bridge.mutate_task, 'bind', {
                    'id': created['id'],
                    'path': str(bind_file['path']),
                    'size': int(bind_file['size']),
                    'mtime': str(bind_file['mtime']),
                })
            cat = await asyncio.to_thread(state.hub_bridge.get_catalog, force=True)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from None
        hub_payload = {**cat, 'clients': state.build_hub_clients_payload(cat.get('data'))}
        state.broadcast({'type': 'hub_catalog', 'hub': hub_payload})
        return JSONResponse({'created': created, 'hub': hub_payload}, headers={'Cache-Control': 'no-store'})

    @api.post('/api/hub/tasks/status')
    async def post_hub_task_status(request: Request, payload: dict[str, Any]):
        guard_hub(request)
        p = payload or {}
        try:
            res = await asyncio.to_thread(state.hub_bridge.mutate_task, 'set', {
                'id': str(p.get('id') or ''), 'status': str(p.get('status') or ''),
            })
            cat = await asyncio.to_thread(state.hub_bridge.get_catalog, force=True)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from None
        hub_payload = {**cat, 'clients': state.build_hub_clients_payload(cat.get('data'))}
        state.broadcast({'type': 'hub_catalog', 'hub': hub_payload})
        return JSONResponse({'result': res, 'hub': hub_payload}, headers={'Cache-Control': 'no-store'})

    @api.post('/api/hub/tasks/tracking')
    async def post_hub_task_tracking(request: Request, payload: dict[str, Any]):
        guard_hub(request)
        p = payload or {}
        try:
            res = await asyncio.to_thread(state.hub_bridge.mutate_task, 'tracking', {
                'id': str(p.get('id') or ''), 'tracking': bool(p.get('tracking')),
            })
            cat = await asyncio.to_thread(state.hub_bridge.get_catalog, force=True)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from None
        hub_payload = {**cat, 'clients': state.build_hub_clients_payload(cat.get('data'))}
        state.broadcast({'type': 'hub_catalog', 'hub': hub_payload})
        return JSONResponse({'result': res, 'hub': hub_payload}, headers={'Cache-Control': 'no-store'})

    @api.post('/api/hub/tasks/bind')
    async def post_hub_task_bind(request: Request, payload: dict[str, Any]):
        guard_hub(request)
        p = payload or {}
        try:
            res = await asyncio.to_thread(state.hub_bridge.mutate_task, 'bind', {
                'id': str(p.get('id') or ''),
                'path': str(p.get('path') or ''),
                'size': int(p.get('size') or 0),
                'mtime': str(p.get('mtime') or ''),
            })
            cat = await asyncio.to_thread(state.hub_bridge.get_catalog, force=True)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from None
        hub_payload = {**cat, 'clients': state.build_hub_clients_payload(cat.get('data'))}
        state.broadcast({'type': 'hub_catalog', 'hub': hub_payload})
        return JSONResponse({'result': res, 'hub': hub_payload}, headers={'Cache-Control': 'no-store'})

    @api.post('/api/hub/tasks/unbind')
    async def post_hub_task_unbind(request: Request, payload: dict[str, Any]):
        guard_hub(request)
        p = payload or {}
        try:
            res = await asyncio.to_thread(state.hub_bridge.mutate_task, 'unbind', {
                'id': str(p.get('id') or ''), 'path': str(p.get('path') or ''),
            })
            cat = await asyncio.to_thread(state.hub_bridge.get_catalog, force=True)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from None
        hub_payload = {**cat, 'clients': state.build_hub_clients_payload(cat.get('data'))}
        state.broadcast({'type': 'hub_catalog', 'hub': hub_payload})
        return JSONResponse({'result': res, 'hub': hub_payload}, headers={'Cache-Control': 'no-store'})

    @api.get('/api/installer')
    async def get_installer():
        return JSONResponse(installer_support.installer_info(state.install_root))

    @api.get('/api/installer/download')
    async def download_installer():
        artifact = installer_support.find_local_installer(state.install_root)
        if artifact is None:
            return RedirectResponse(installer_support.release_page_url(), status_code=302)
        return FileResponse(artifact, media_type='application/octet-stream', filename=artifact.name)

    @api.post('/api/installer/shortcut')
    async def post_installer_shortcut():
        try:
            result = await asyncio.to_thread(
                installer_support.create_desktop_shortcut, state.install_root)
        except RuntimeError as exc:
            return JSONResponse({'ok': False, 'error': str(exc)}, status_code=501)
        except OSError as exc:
            return JSONResponse({'ok': False, 'error': str(exc)}, status_code=500)
        return JSONResponse(result)

    @api.post('/api/action/open-installer-release')
    async def post_open_installer_release():
        url = installer_support.release_page_url()
        try:
            await asyncio.to_thread(installer_support.open_release_page, url)
        except Exception as exc:
            return JSONResponse({
                'ok': False,
                'error': f'无法自动打开浏览器：{exc}',
                'url': url,
                'downloadUrl': '/api/installer/download',
            }, status_code=502)
        return JSONResponse({'ok': True, 'url': url})

    @api.post('/api/action/open-data')
    async def post_open_data():
        try:
            os.startfile(str(state.store.data))
            return JSONResponse({'ok': True, 'path': str(state.store.data)})
        except OSError as exc:
            return JSONResponse({'ok': False, 'error': str(exc)}, status_code=500)

    @api.post('/api/action/open-config/{agent}')
    async def post_open_config(agent: str):
        if not state.use_live_host:
            raise HTTPException(403, 'Fixture only')
        _, home = state.BC.paths(agent)
        if not home.is_dir():
            return JSONResponse({'ok': False, 'error': f'{agent} 配置目录尚未创建：{home}'})
        try:
            os.startfile(str(home))
            return JSONResponse({'ok': True, 'path': str(home)})
        except OSError as exc:
            return JSONResponse({'ok': False, 'error': str(exc)}, status_code=500)

    @api.get('/api/agent-logo/{agent}.png')
    async def get_agent_logo(agent: str, channel: str = 'auto'):
        raw = state.get_agent_logo_png(agent, channel)
        if raw is None:
            return Response(status_code=404, headers={'Cache-Control':'no-store'})
        return Response(content=raw, media_type='image/png',
                        headers={'Cache-Control':'private, no-store'})

    @api.get('/api/agent-icons')
    def rescan_icons():
        return JSONResponse(state.refresh_agent_icons(),headers={'Cache-Control':'no-store'})

    @api.websocket('/ws')
    async def ws_endpoint(websocket: WebSocket):
        await websocket.accept()
        state._clients.add(websocket)
        try:
            if state._models_pending:
                # Start the catalog after first paint; it cannot block window creation.
                state.trigger_models_refresh(initial=True)
                await websocket.send_text(json.dumps({
                    'type':'snapshot', 'monitor':state.build_monitor_payload(),
                    'agentMonitor':state.build_agent_monitor_payload(),
                }, ensure_ascii=False, default=str))
            # Push immediately if geo snapshot already resolved before socket opened
            if state.geo_snapshot is not None:
                await websocket.send_text(json.dumps({
                    'type': 'geo_weather',
                    'snapshot': state.geo_snapshot,
                    'syncing': state.geo_syncing,
                    'season': state.season,
                    'weather': state.weather,
                    'autoWeather': state.auto_weather,
                    'changed': False,
                    'summary': state.GW.format_geo_summary(
                        state.geo_snapshot, auto_enabled=state.auto_weather, syncing=state.geo_syncing,
                    ),
                }, ensure_ascii=False, default=str))
            while True:
                raw = await websocket.receive_text()
                if raw in ('paused','visible') and state.allow_geo_sync and state.auto_weather:
                    state.geo_service.set_enabled(raw=='visible')
                if raw == 'ping':
                    await websocket.send_text('{"type":"pong"}')
        except WebSocketDisconnect:
            state._clients.discard(websocket)
        except Exception:
            state._clients.discard(websocket)

    api.mount('/static', StaticFiles(directory=str(WEB_DIR)), name='static')
    if (APP_DIR / 'assets').is_dir():
        api.mount('/assets', StaticFiles(directory=str(APP_DIR / 'assets')), name='assets')
    return api
