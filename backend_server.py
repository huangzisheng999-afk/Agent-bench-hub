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
import provider_presets
import instrument_design
import agent_icons
import installer_support

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

MAX_UPLOAD = 10 * 1024 * 1024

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
                 is_smoke: bool = False,
                 installed: bool = False, live_home: Path | None = None):
        import agent_overview as AO
        import agent_registry as AR
        import bench_core as BC
        import context_window_store as CWS
        import desktop_probe as DP
        import geo_weather as GW
        import live_agents as LA
        import live_monitor as LM
        import model_fingerprint as MF
        import model_identifier as MI
        import model_profiles as MP
        import presentation as PR
        import probe_runner as PB
        import runtime_monitor as RM
        import specific_probes as SP
        from ui_weather_palette import SEASON_META, SEASON_ORDER, WEATHER_META, WEATHER_ORDER

        self.installed = bool(installed) and not bool(is_capture)
        persistent = live_home if use_live_host and not is_capture else None
        fx = None
        if not self.installed and persistent is None:
            import ui_smoke as fx

        self.AO = AO
        self.AR = AR
        self.install_root = DEMO_DIR
        self.BC = BC
        self.CWS = CWS
        self.DP = DP
        self.GW = GW
        self.LA = LA
        self.LM = LM
        self.MF = MF
        self.MI = MI
        self.MP = MP
        self.PB = PB
        self.PR = PR
        self.RM = RM
        self.SP = SP
        self.fx = fx
        self.SEASON_META = SEASON_META
        self.SEASON_ORDER = SEASON_ORDER
        self.WEATHER_META = WEATHER_META
        self.WEATHER_ORDER = WEATHER_ORDER

        self.is_capture = bool(is_capture)
        self.is_smoke = bool(is_smoke)
        self.use_live_host = bool(use_live_host) and not self.is_capture and not self.is_smoke
        self.allow_update_check = bool(self.use_live_host and not self.is_capture and not self.is_smoke)
        self.allow_auto_update_check = self.allow_update_check
        self.season = GW.normalize_season(initial_season)
        self.weather = GW.normalize_weather(initial_weather)
        self.auto_weather = bool(auto_weather) and not self.is_capture and not self.is_smoke
        self.allow_geo_sync = bool(allow_geo_sync) and not self.is_capture and not self.is_smoke
        self.demo_state = 'normal'  # normal | zero | missing | warning
        self.monitor_source = 'auto'
        self.monitor_session_id = None
        self.agent_scope = 'desktop:all'
        self.agent_range = '24h'

        self._lock = threading.RLock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._clients: set[WebSocket] = set()
        self._theme_matrix = _build_theme_matrix()

        # The launcher binds Live and installed modes to the same real store.
        # Stand-alone fixture callers retain their isolated test directory.
        if self.installed or persistent is not None:
            home = Path(persistent or os.environ.get('AGENT_BENCH_HOME') or BC.APP_HOME).resolve()
            self.store = BC.Store(home=home, read_only=False)
        else:
            fx.build_fixture()
            self.store = BC.Store(home=fx.TEMP / 'app', read_only=False)
        self.ctx_store = CWS.ContextWindowStore(self.store.db)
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
            if hasattr(self.live_service, 'set_ctx_store'):
                self.live_service.set_ctx_store(self.ctx_store)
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
        self.icons = agent_icons.InstalledIcons({})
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
        self.snow_christmas = True
        self.geo_service = GW.GeoWeatherService(on_snapshot=self._on_geo_snapshot)
        if self.allow_geo_sync and self.auto_weather:
            self.geo_syncing = True
            self.geo_service.start(immediate=True)

        self._ctx_history_by_session: dict[str, list[tuple[float,float]]] = {}
        self._probe_inflight = False
        self._ident_inflight = False
        self._specific_inflight = False
        self._probe_cancel = threading.Event()
        self._ident_cancel = threading.Event()
        self._service_plans={}
        self._service_guides={}
        from collections import OrderedDict as _OrderedDict
        self._plan_summaries = _OrderedDict()
        self._invalidated_plans = _OrderedDict()
        self._attempt_dedup = {}
        self._catalog_counter = {'count': 0, 'lastFetchedAt': None}
        self._active_service_meter = None
        self._active_service_meta = None
        self._last_fp_completed = None
        self._specific_cancel = threading.Event()
        self._fp_progress: dict[str, Any] = {'active': False}
        from fingerprint_service import ModelCatalog
        self.model_catalog = ModelCatalog()
        self.fingerprint_engine = MF.PassiveFingerprintEngine(
            store_path=self.store.data / 'fingerprint-state.json',
            is_demo=not self.use_live_host and not self.installed,
        )
        # Capture sessions must not inherit answers or groups from another
        # window using the shared read-only smoke fixture.
        fp_dir = self.store.data
        if self.is_capture:
            import uuid
            fp_dir = fp_dir / ('capture-fp-' + uuid.uuid4().hex)
        self.model_identifier = MI.ModelIdentifier(
            custom_bank_path=fp_dir / 'custom-fingerprint-bank.json',
            runs_store_path=fp_dir / 'ident-runs.json',
            follow_live_audit_home=self.use_live_host,
        )
        if persistent is not None:
            self.model_identifier.version_audit_path = self.store.data / 'version-audit.sqlite3'
        self.desktop_harvest = DP.DesktopHarvestManager(
            self.model_identifier,
            on_pack_change=self._on_desktop_pack_change,
        )
        if not self.use_live_host and not self.installed:
            demo_runs, demo_base_id = PB.build_demo_probe_runs()
            self.fingerprint_engine.seed_demo_data(demo_runs, demo_base_id)
            self.model_identifier.seed_demo_runs()
        self._models_pending = self.use_live_host
        self._first_scan = self.use_live_host
        if self.use_live_host:
            self.live_service.start()

    def attach_loop(self, loop: asyncio.AbstractEventLoop):
        self._loop = loop

    def stop(self):
        self._probe_cancel.set()
        self._ident_cancel.set()
        self._specific_cancel.set()
        try:
            self.desktop_harvest.stop()
        except Exception:
            pass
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
            data = dict(season=self.season, weather=self.weather,
                        auto=self.auto_weather, cloudVariant=self.cloud_variant,
                        rainIntensity=self.rain_intensity)
            if not self.snow_christmas:
                data['snowChristmas'] = False
            self.preference.write_text(json.dumps(data), encoding='utf8')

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
    @property
    def user_data_dir(self) -> Path:
        """The parent of both durable audit ledgers, never a fixture for real launches."""
        return self.model_identifier.version_audit_path.parent if self.use_live_host else self.store.data

    def _profile_overrides_path(self) -> Path:
        runs_path = getattr(self.model_identifier, 'runs_store_path', None)
        if runs_path is not None:
            return Path(runs_path).expanduser().resolve().parent / 'model-profile-overrides.json'
        return self.store.data / 'model-profile-overrides.json'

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
                view['tokens'].update(context_ratio=None, context_window=None, context_window_source='unknown')

        if view and (self.use_live_host or self.demo_state != 'missing'):
            v_agent = str(view.get('agent') or '').strip()
            v_model = str(view.get('model') or '').strip()
            v_tok = view.get('tokens') or {}
            v_used = int(v_tok.get('last_input') or 0)
            if v_agent and v_model and v_model != '—':
                v_ep = str((self.models.get(v_agent) or {}).get('endpoint') or '').strip()
                s_win, s_src, s_meta = self.ctx_store.resolve_stored(
                    v_agent, v_model, endpoint_url=v_ep, current_input=v_used,
                )
                if s_meta.get('peakInputTokens'):
                    cur_pk = int(v_tok.get('observed_peak_input') or 0)
                    v_tok['observed_peak_input'] = max(cur_pk, int(s_meta['peakInputTokens']), v_used) or None
                cur_win = v_tok.get('context_window')
                cur_src = str(v_tok.get('context_window_source') or 'unknown').strip()
                if s_win and (not cur_win or self.CWS.source_rank(s_src) > self.CWS.source_rank(cur_src)):
                    v_tok['context_window'] = s_win
                    v_tok['context_window_source'] = s_src
                    v_tok['context_window_semantic'] = self.CWS.source_semantic(s_src)
                    if v_used > 0:
                        v_tok['context_ratio'] = v_used / float(s_win)
                if not v_tok.get('context_window'):
                    v_tok['context_ratio'] = None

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
            speed_peak = None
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
                    for v in (row[1],)
                    if isinstance(v, (int, float))
                ]
                if (not speed_pts and (view.get('speed') or {}).get('available')
                        and (view.get('speed') or {}).get('tps') is not None):
                    speed_pts = [round(float(view['speed']['tps']), 2)]

            if not self.use_live_host and self.demo_state == 'missing':
                ctx_pts = []
            elif not self.use_live_host and self.demo_state == 'zero':
                ctx_pts = [0.0]
            else:
                tok_view = view.get('tokens') or {}
                ratio = tok_view.get('context_ratio')
                raw_ctx = tok_view.get('context_series') or []
                log_ctx_pts = [
                    round(float(row[1]), 2)
                    for row in raw_ctx[-24:]
                    if isinstance(row, (list, tuple)) and len(row) == 2
                    and isinstance(row[1], (int, float))
                ] if (self.use_live_host or self.demo_state == 'normal') else []
                if log_ctx_pts:
                    if isinstance(ratio, (int, float)):
                        pct = round(min(100.0, max(0.0, float(ratio) * 100.0)), 2)
                        if abs(log_ctx_pts[-1] - pct) >= .05:
                            log_ctx_pts.append(pct)
                    ctx_pts = log_ctx_pts[-24:]
                elif isinstance(ratio, (int, float)):
                    sess_key = str(view.get('agent_id') or view.get('session_id') or 'default')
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
                          else (round(max(speed_pts)) if speed_pts else None))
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
            scope = scope or self.agent_scope or 'desktop:all'
            if not scope.startswith('desktop:'):
                scope = f"desktop:{scope.split(':', 1)[1]}" if scope.startswith('agent:') else 'desktop:all'
            range_key = range_key or self.agent_range
            self.agent_scope, self.agent_range = scope, range_key
        live = self._live_snapshot()
        now_t = time.time()

        scope_options = [{'key': 'desktop:all', 'label': '本机·全部'}]
        for src in live.get('sources') or []:
            if k := src.get('key'):
                scope_options.append({'key': f'desktop:{k}', 'label': f"本机·{src.get('label') or k}"})

        desktop = True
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

    def build_context_window_provenance(
        self,
        *,
        agent: str | None = None,
        model: str | None = None,
        session_id: str | None = None,
        allow_runtime: bool = False,
    ) -> dict[str, Any]:
        live = self._live_snapshot()
        now_t = self.LM._number(live.get('generated_at')) or time.time()
        with self._lock:
            cur_source, cur_sel = self.monitor_source, self.monitor_session_id
        sel_agent = None
        if session_id:
            sel_agent = next(
                (a for a in (live.get('agents') or [])
                 if isinstance(a, dict) and (a.get('id') == session_id or a.get('session_id') == session_id)),
                None,
            )
        if sel_agent is None and agent:
            sel_agent = self.LM.select_agent(live, agent, session_id=session_id, now=now_t)
        if sel_agent is None:
            sel_agent = self.LM.select_agent(live, cur_source, session_id=cur_sel, now=now_t)

        eff_agent = str(agent or (sel_agent or {}).get('agent') or '').strip().lower()
        eff_model = str(model or (sel_agent or {}).get('model') or (self.models.get(eff_agent) or {}).get('active_model') or '').strip()
        if eff_model == '—':
            eff_model = ''
        adapter = None
        if hasattr(self.live_service, 'adapters'):
            adapter = next((a for a in self.live_service.adapters if a.key == eff_agent), None)
        if adapter is None and eff_agent:
            adapter = next((a for a in self.LA.ADAPTERS if a.key == eff_agent), None)
        if adapter is None and eff_agent:
            adapter = self.LA.Adapter(eff_agent, eff_agent, (), '.' + eff_agent)

        base_cfg = self.models.get(eff_agent) or {}
        endpoint = str(base_cfg.get('endpoint') or '').strip()
        proc_map = getattr(self.live_service, '_processes', None) or {}
        cmdline_win = (proc_map.get(eff_agent) or {}).get('cmdline_window') if isinstance(proc_map, dict) else None
        prov = self.LA.inspect_context_window_provenance(
            adapter,
            eff_model,
            session_state=sel_agent,
            cwd=(sel_agent or {}).get('cwd'),
            cmdline_window=cmdline_win,
            ctx_store=self.ctx_store,
            endpoint=endpoint,
            allow_runtime=bool(allow_runtime and self.use_live_host),
            provider=str(((sel_agent or {}).get('live_params') or {}).get('provider') or base_cfg.get('provider') or ''),
        )
        prov['agentLabel'] = str((sel_agent or {}).get('agent_label') or (adapter.label if adapter else eff_agent) or eff_agent)
        prov['lastInputTokens'] = int((sel_agent or {}).get('last_input_tokens') or 0) or None
        prov['canScanHistory'] = bool(self.use_live_host and adapter is not None and not getattr(adapter, 'sqlite_db', ''))
        prov['canDetectRuntime'] = bool(self.use_live_host and (eff_agent == 'ollama' or (endpoint and self.CWS._is_loopback_url(endpoint))))
        prov['canFetchEndpoint'] = bool(self.use_live_host and endpoint and not self.is_capture)
        return prov

    def detect_context_window(
        self,
        *,
        agent: str | None = None,
        model: str | None = None,
        session_id: str | None = None,
        include_history_scan: bool = True,
        include_local_runtime: bool = True,
        include_endpoint_catalog: bool = False,
    ) -> dict[str, Any]:
        before = self.build_context_window_provenance(
            agent=agent, model=model, session_id=session_id, allow_runtime=False,
        )
        eff_agent = before['agent']
        eff_model = before['model']
        endpoint = before.get('endpoint') or ''
        scan_summary: dict[str, Any] = {
            'historyScanned': 0,
            'compactionsFound': 0,
            'errorLimitsFound': 0,
            'runtimeWindow': None,
            'endpointModelsSaved': 0,
        }
        if self.use_live_host and include_history_scan and eff_agent and hasattr(self.live_service, 'scan_history_for_context'):
            h_res = self.live_service.scan_history_for_context(eff_agent, eff_model, max_sessions=24)
            scan_summary['historyScanned'] = int(h_res.get('scanned') or 0)
            scan_summary['compactionsFound'] = int(h_res.get('compactionsFound') or 0)
            scan_summary['errorLimitsFound'] = int(h_res.get('errorLimitsFound') or 0)
        if self.use_live_host and include_local_runtime and eff_agent and eff_model:
            if eff_agent == 'ollama' or (endpoint and self.CWS._is_loopback_url(endpoint)):
                rt_win, _rt_detail = self.CWS.query_local_runtime_window(
                    eff_agent, eff_model, endpoint=endpoint, force=True,
                )
                scan_summary['runtimeWindow'] = rt_win
        if (self.use_live_host and not self.is_capture and include_endpoint_catalog
                and endpoint and not self.CWS._is_loopback_url(endpoint)):
            proto = 'anthropic' if eff_agent == 'claude' else ('gemini' if 'generativelanguage' in endpoint.lower() else 'openai')
            ctx_gen = self.ctx_store.begin_endpoint_refresh(endpoint, protocol=proto)
            try:
                res = self.PB.fetch_endpoint_models(
                    protocol=proto, endpoint=endpoint, api_key='',
                    allow_network=True, timeout=4.0, single_attempt=True,
                )
                raw_meta = res.get('modelMetadata') if isinstance(res.get('modelMetadata'), dict) else {}
                if not res.get('simulated'):
                    scan_summary['endpointModelsSaved'] = self.ctx_store.record_endpoint_models(
                        endpoint,
                        raw_meta,
                        protocol=proto,
                        generation=ctx_gen,
                        complete=not bool(res.get('truncated') or res.get('incomplete')),
                    )
            except Exception:
                try:
                    self.ctx_store.record_endpoint_failure(
                        endpoint, protocol=proto, generation=ctx_gen, reason='目录刷新失败，旧值待核',
                    )
                except Exception:
                    pass
        if self.use_live_host and hasattr(self.live_service, 'refresh_once'):
            try:
                self.live_service.refresh_once()
            except Exception:
                pass
        after = self.build_context_window_provenance(
            agent=eff_agent, model=eff_model, session_id=session_id, allow_runtime=include_local_runtime,
        )
        monitor = self.build_monitor_payload()
        models = self.build_models_payload()
        self.broadcast({
            'type': 'snapshot',
            'seq': getattr(self.live_service, '_scan_seq', 0),
            'monitor': monitor,
            'models': models,
            'refreshClock': self._last_refresh_clock,
        })
        return {'ok': True, 'scan': scan_summary, 'provenance': after, 'monitor': monitor, 'models': models}

    def set_context_window_override(
        self,
        *,
        agent: str,
        model: str,
        context_window: int | None,
        note: str = '',
        session_id: str | None = None,
    ) -> dict[str, Any]:
        self.ctx_store.set_user_override(agent, model, context_window, note=note)
        if self.use_live_host and hasattr(self.live_service, 'refresh_once'):
            try:
                self.live_service.refresh_once()
            except Exception:
                pass
        prov = self.build_context_window_provenance(
            agent=agent, model=model, session_id=session_id, allow_runtime=self.use_live_host,
        )
        monitor = self.build_monitor_payload()
        models = self.build_models_payload()
        self.broadcast({
            'type': 'snapshot',
            'seq': getattr(self.live_service, '_scan_seq', 0),
            'monitor': monitor,
            'models': models,
            'refreshClock': self._last_refresh_clock,
        })
        return {'ok': True, 'provenance': prov, 'monitor': monitor, 'models': models}

    def build_models_payload(self) -> dict[str, Any]:
        live = self._live_snapshot()
        cards = []
        icons = self.icons
        discovered = self.AR.get_discovered() if self.use_live_host else {}
        live_sources = {
            str(s.get('key') or ''): s
            for s in (live.get('sources') or [])
            if isinstance(s, dict) and s.get('key')
        }
        unified = self.AR.get_unified_result() if (self.use_live_host and hasattr(self.AR, 'get_unified_result')) else None
        unified_map = (unified.installations if unified is not None else {}) or {}
        for agent in self._active_agent_keys():
            base = self.models.get(agent) or {'agent': agent}
            merged = self.BC.resolve_agent_model_state(base, live, None, ctx_store=self.ctx_store)
            # Default fixture templates are not evidence of a configured model.
            if not self.use_live_host and merged.get('model_source') != 'live':
                merged = {**merged,'default_model':None,'active_model':None,'request_model':None,
                          'provider':None,'protocol':None,'reasoning_effort':None,'context_window':None}
            has_snap = bool(self.models.get(agent))
            is_loading = self._models_pending or agent in self._loading_agents
            spec = discovered.get(agent)
            inst = unified_map.get(agent)
            icon_entry = icons.entries.get(agent, {})
            if inst is not None:
                has_desktop = bool(inst.has_desktop)
                has_cli = bool(inst.has_cli)
                is_installed = bool(inst.installed)
            else:
                has_desktop = bool(icon_entry.get('desktop', spec.has_desktop if spec else False))
                has_cli = bool(icon_entry.get('cli', spec.has_cli if spec else False))
                is_installed = (agent in icons.entries) or bool(spec and spec.installed)
            rt_active = bool(merged.get('runtime_active'))
            rt_state = merged.get('runtime_state') or ('running' if rt_active else 'stopped')
            live_src = live_sources.get(agent) or {}
            rt_channel = str(live_src.get('runtime_channel') or '').lower()
            if not rt_active:
                desk_active, cli_active = False, False
            elif rt_channel == 'both':
                desk_active, cli_active = has_desktop, has_cli
            elif rt_channel == 'desktop':
                desk_active, cli_active = has_desktop, False
            elif rt_channel == 'cli':
                desk_active, cli_active = False, has_cli
            elif merged.get('runtime_status_text') == '运行中 · Bench 任务':
                desk_active, cli_active = False, has_cli
            elif has_desktop and not has_cli:
                desk_active, cli_active = True, False
            elif has_cli and not has_desktop:
                desk_active, cli_active = False, True
            else:
                src_desk = bool(live_src.get('desktop_running')) or bool(inst and inst.running_desktop)
                src_cli = bool(live_src.get('cli_running')) or bool(inst and inst.running_cli)
                if src_desk or src_cli:
                    desk_active = has_desktop and src_desk
                    cli_active = has_cli and src_cli
                else:
                    desk_active = has_desktop
                    cli_active = has_cli
            desk_state = rt_state if desk_active else 'stopped'
            cli_state = rt_state if cli_active else 'stopped'
            desk_ver = merged.get('desktop_version') or (inst.desktop_version if inst else None)
            if desk_ver is None and not self.use_live_host:
                desk_ver = merged.get('cli_version')
            cli_ver = merged.get('cli_version') or (inst.cli_version if inst else None)
            display_name = (inst.display_name if inst and inst.display_name else self.PR.agent_name(agent))
            inst_dict = inst.to_dict() if inst is not None else {}
            cards.append({
                'agent': agent,
                'name': display_name,
                'desktopName': display_name if (inst and inst.display_name != self.PR.agent_name(agent)) else self.PR.agent_channel_name(agent, 'desktop'),
                'cliName': self.PR.agent_channel_name(agent, 'cli'),
                'kind': merged.get('kind') or (inst.kind if inst else self.BC.agent_kind(agent)),
                'installed': is_installed,
                'hasDesktop': has_desktop,
                'hasCli': has_cli,
                'hasConfig': bool(merged.get('has_config')),
                'hasHistory': bool(merged.get('historical_model')) or bool(live_src.get('sessions')),
                'desktopExe': inst.desktop_exe if inst else '',
                'cliExe': (inst.cli_exe if inst else str(icon_entry.get('cli_exe') or (spec.cli_exe if spec and spec.cli_exe else '') or '')),
                'desktopSource': inst.desktop_source if inst else '',
                'desktopSourceLabel': inst_dict.get('desktopSourceLabel', ''),
                'cliSource': inst.cli_source if inst else str(icon_entry.get('cli_source') or ('known_path' if (spec and spec.cli_exe) else '')),
                'cliSourceLabel': inst_dict.get('cliSourceLabel', ''),
                'executableSource': (inst.cli_source if inst else str(icon_entry.get('cli_source') or ('known_path' if (spec and spec.cli_exe) else ''))),
                'discoverySource': inst.source_kind if inst else (spec.source if spec else 'builtin'),
                'installationRoot': inst.installation_root if inst else '',
                'packageIdentity': inst.package_identity if inst else '',
                'validationStatus': inst.validation_status if inst else ('verified' if is_installed else 'not_found'),
                'desktopStatus': inst.desktop_status if inst else ('verified' if has_desktop else 'not_found'),
                'cliStatus': inst.cli_status if inst else ('verified' if has_cli else 'not_found'),
                'channelStatusLabel': inst.channel_status_label if inst else ('双端已安装' if (has_desktop and has_cli) else '仅桌面端' if has_desktop else '仅 CLI' if has_cli else '未发现'),
                'confidence': inst.confidence if inst else 'high',
                'lastVerified': inst.last_verified if inst else 0.0,
                'manualOverride': inst_dict.get('manualOverride', {'desktop': False, 'cli': False}),
                'manualInvalid': inst_dict.get('manualInvalid', {'desktop': False, 'cli': False}),
                'portableInstallation': bool(inst.portable_installation) if inst else False,
                'cliRuntimeRequired': inst.cli_runtime_required if inst else '',
                'cliRuntimeAvailable': inst.cli_runtime_available if inst else True,
                'desktopCandidates': inst_dict.get('desktopCandidates', []),
                'cliCandidates': inst_dict.get('cliCandidates', []),
                'discoveryIssues': inst_dict.get('discoveryIssues', []),
                'desktopVersion': desk_ver or '未获取',
                'cliVersion': cli_ver or '未获取',
                'activeModel': self.PR.model_name(merged.get('active_model') or merged.get('request_model')) if (merged.get('active_model') or merged.get('request_model')) else '未配置',
                'defaultModel': self.PR.model_name(merged.get('default_model')) if merged.get('default_model') else '',
                'configuredModel': self.PR.model_name(merged.get('configured_model')) if merged.get('configured_model') else '',
                'observedModel': self.PR.model_name(merged.get('observed_model')) if merged.get('observed_model') else '',
                'historicalModel': self.PR.model_name(merged.get('historical_model')) if merged.get('historical_model') else '',
                'modelSource': merged.get('model_source') or ('default' if merged.get('default_model') else 'none'),
                'runtimeActive': rt_active,
                'runtimeState': rt_state,
                'desktopRuntimeActive': desk_active,
                'desktopRuntimeState': desk_state,
                'cliRuntimeActive': cli_active,
                'cliRuntimeState': cli_state,
                'runtimeChannel': rt_channel,
                'runtimeStatusText': merged.get('runtime_status_text') or ('未运行 · 默认模型' if merged.get('default_model') else '未运行 · 未配置'),
                'provider': merged.get('provider') or '未配置',
                'protocol': merged.get('protocol') or '未配置',
                'contextWindow': merged.get('context_window'),
                'contextWindowSource': (
                    merged.get('context_window_source')
                    or ('unknown' if not merged.get('context_window') else 'config')
                ),
                'contextRatio': merged.get('context_ratio') if merged.get('context_window') else None,
                'lastInputTokens': merged.get('last_input_tokens'),
                'observedPeakInput': merged.get('observed_peak_input'),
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
        desktop_cards = [c for c in cards if c['installed'] and c['hasDesktop']]
        cli_cards = [c for c in cards if c['installed'] and c['hasCli']]
        dual_cards = [c for c in cards if c['installed'] and c['hasDesktop'] and c['hasCli']]
        desktop_only_cards = [c for c in cards if c['installed'] and c['hasDesktop'] and not c['hasCli']]
        cli_only_cards = [c for c in cards if c['installed'] and c['hasCli'] and not c['hasDesktop']]
        installed_unique = len(dual_cards) + len(desktop_only_cards) + len(cli_only_cards)
        installed_entries_total = len(desktop_cards) + len(cli_cards)
        installed_running = (
            sum(1 for c in desktop_cards if c['desktopRuntimeActive'])
            + sum(1 for c in cli_cards if c['cliRuntimeActive'])
        )
        running_unique = sum(
            1 for c in cards
            if c['installed'] and (c['desktopRuntimeActive'] or c['cliRuntimeActive'])
        )
        known_keys = {
            str(item.get('key') or '')
            for item in self.AR._known_specs(self.AR.USER_HOME, self.AR.USER_HOME)
            if isinstance(item, dict) and item.get('key')
        }
        supported_total = len(set(self.BC.AGENTS) | known_keys | set(unified_map) | {c['agent'] for c in cards})
        invalid_manual_count = sum(
            1 for c in cards
            if (c.get('manualInvalid') or {}).get('desktop') or (c.get('manualInvalid') or {}).get('cli')
        )
        pending_cand_count = sum(
            1 for c in cards
            if not c['installed'] and any(
                cand.get('confidence') == 'low'
                for cand in (c.get('desktopCandidates') or []) + (c.get('cliCandidates') or [])
            )
        )
        return {
            'cards': cards,
            'agentIcons': icons.entries,
            'counts': {
                # Backward-compatible keys (all = installed channels)
                'all': installed_entries_total,
                'running': installed_running,
                'stopped': installed_entries_total - installed_running,
                'cli': len(cli_cards),
                'desktop': len(desktop_cards),
                'supported': supported_total,
                # Explicit mathematically consistent canonical counters (v1.1.5)
                'supported_agents': supported_total,
                'returned_agents': len(cards),
                'installed_agents': installed_unique,
                'installed_desktop': len(desktop_cards),
                'installed_cli': len(cli_cards),
                'dual_channel_agents': len(dual_cards),
                'desktop_only': len(desktop_only_cards),
                'cli_only': len(cli_only_cards),
                'installed_channels': installed_entries_total,
                'running_agents': running_unique,
                'running_channels': installed_running,
                'unavailable_agents': max(0, supported_total - installed_unique),
                'invalid_manual_paths': invalid_manual_count,
                'pending_candidates': pending_cand_count,
            },
            'pathDriftWarning': unified.path_drift_warning if unified is not None else '',
            'summary': f'已安装 {installed_unique} 个 Agent（{len(desktop_cards)} 桌面端 · {len(cli_cards)} CLI · {len(dual_cards)} 双端 · {installed_running} 运行中，后台支持 {supported_total} 个）',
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
                'hasConfig': bool(card.get('hasConfig')),
                'hasHistory': bool(card.get('hasHistory')),
                'runtimeActive': bool(card.get('cliRuntimeActive') or card.get('runtimeActive')),
                'cliExe': card.get('cliExe') or '',
                'executableSource': card.get('executableSource') or '',
                'activeModel': card.get('activeModel') if card.get('activeModel') not in (None, '未配置') else '',
                'configuredModel': card.get('configuredModel') or '',
                'observedModel': card.get('observedModel') or '',
                'historicalModel': card.get('historicalModel') or '',
            })
        overview['cliOptions'] = cli_options
        overview['useLiveHost'] = self.use_live_host
        overview['isCapture'] = self.is_capture
        overview['installed'] = self.installed
        overview['probeInflight'] = self._probe_inflight
        overview['identInflight'] = self._ident_inflight
        overview['specificInflight'] = self._specific_inflight
        overview['modelProfiles'] = self.MP.list_profiles(overrides_path=self._profile_overrides_path())
        overview['specificScenarios'] = list(self.SP.SIM_SCENARIOS)
        import fingerprint_service as _fs
        overview['progress'] = _fs.progress_snapshot(self)
        ident_payload = self.model_identifier.build_payload()
        overview['identification'] = ident_payload
        overview['desktopHarvest'] = self.desktop_harvest.snapshot()
        overview['customProviders'] = provider_presets.list_profiles(live=self.use_live_host and not self.is_capture)
        bank_info = ident_payload.get('bank') or {}
        ident_runs = ident_payload.get('runs') or []
        summary = overview.get('summary') or {}
        summary['bankBehavioral'] = bank_info.get('totalBehavioralModels', 200)
        summary['bankDubias'] = bank_info.get('dubiasModels', 89)
        summary['bankPamela'] = bank_info.get('pamelaModels', 161)
        summary['bankTokenizerCandidates'] = bank_info.get('tokenizerCandidates', 280)
        summary['customEnrolled'] = bank_info.get('customModels', 0)
        summary['identRuns'] = len(ident_runs)
        summary['identSwaps'] = sum(1 for r in ident_runs if r.get('verdict') == 'SUSPECTED_SWAP')
        summary['identRouting'] = sum(r.get('verdict')=='SUSPECTED_ROUTING' for r in ident_runs)
        overview['summary'] = summary
        overview['refreshClock'] = self._last_refresh_clock
        return overview

    def _invalidate_service_plans(self, reason_code: str, label: str) -> None:
        from datetime import datetime as _dt
        now_iso = _dt.now().astimezone().isoformat(timespec='seconds')
        with self._lock:
            if self._service_plans:
                for _, entry in list(self._service_plans.items()):
                    pid = entry[0]
                    self._invalidated_plans[pid] = {
                        'code': reason_code,
                        'label': label,
                        'at': now_iso,
                    }
                    self._invalidated_plans.move_to_end(pid)
                while len(self._invalidated_plans) > 64:
                    self._invalidated_plans.popitem(last=False)
                self._service_plans.clear()

    def _begin_fp_progress(self, kind: str, mode: str, eta_info: dict[str, Any], extra: dict[str, Any] | None = None) -> float:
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
        if extra:
            snap.update(extra)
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
            meter = self._active_service_meter
            meta = dict(self._active_service_meta) if isinstance(self._active_service_meta, dict) else None
            cat_count = int(self._catalog_counter.get('count') or 0)
            cancelling = bool(self._ident_cancel.is_set())
        accounting = None
        if meter is not None and meta is not None:
            import fingerprint_service as _fs
            accounting = _fs.derive_accounting(
                meter.snapshot(),
                plan=meta['_plan'],
                catalog_requests=cat_count,
                cost_status=meta['costStatus'],
            )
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
            if accounting is not None:
                snap['accounting'] = accounting
                snap['cancelling'] = cancelling
            self._fp_progress = snap
        self.broadcast({'type': 'fingerprint_progress', 'progress': dict(snap)})

    def _end_fp_progress(self, last_completed: dict[str, Any] | None = None) -> None:
        with self._lock:
            self._fp_progress = {'active': False}
            if last_completed is not None:
                self._last_fp_completed = (dict(last_completed), time.monotonic() + 900.0)
                payload = {'active': False, 'lastCompleted': dict(last_completed)}
            else:
                payload = {'active': False}
        self.broadcast({'type': 'fingerprint_progress', 'progress': payload})

    def cancel_active_fingerprint(self) -> dict[str, Any]:
        self._probe_cancel.set()
        self._ident_cancel.set()
        self._specific_cancel.set()
        snap_to_broadcast = None
        with self._lock:
            if self._fp_progress.get('active'):
                self._fp_progress['cancelling'] = True
                snap_to_broadcast = dict(self._fp_progress)
        if snap_to_broadcast is not None:
            self.broadcast({'type': 'fingerprint_progress', 'progress': snap_to_broadcast})
        return {
            'ok': True,
            'probeInflight': self._probe_inflight,
            'identInflight': self._ident_inflight,
            'specificInflight': self._specific_inflight,
        }

    def run_specific_verification(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self.installed and not self.use_live_host:
            raise ValueError('安装版离线模式不执行专项核验演示；请显式使用 --live 或 --demo')
        with self._lock:
            if self._probe_inflight or self._ident_inflight or self._specific_inflight:
                raise ValueError('当前已有探针或专项核验正在执行，请稍候')
            self._specific_inflight = True
            self._specific_cancel.clear()
        try:
            p = {**(payload or {}), '_overridesPath': self._profile_overrides_path(),
                 '_endpointMetadata': self.model_catalog.get(payload or {})}
            mode = str(p.get('mode') or 'http').strip().lower()
            eta_info = self.SP.estimate_specific_eta(p)
            started_mono = self._begin_fp_progress('specific', mode, eta_info)
            channel = self.model_identifier.resolve_payload_channel(p)
            group_id = str(p.get('groupId') or '').strip()
            group_model_id = str(p.get('groupModelId') or '').strip()
            grp, mdl = self.model_identifier.get_group_model(group_id, group_model_id, channel=channel) if (group_id and group_model_id) else (None, None)

            result = self.SP.run_specific_suite(
                p,
                allow_network=self.use_live_host,
                on_progress=lambda d, t, s: self._step_fp_progress(started_mono, eta_info['typicalSec'], d, t, s),
                cancel_event=self._specific_cancel,
            )
            result['channel'] = channel
            self.MI.FE.legacy_bind(self.model_identifier, result, p)
            if grp and mdl:
                result['groupId'] = grp['id']
                result['groupName'] = grp['name']
                result['groupChannel'] = grp.get('channel') or channel
                result['groupModelId'] = mdl['id']
                result['groupModelName'] = mdl['name']
                result['snapshotCompare'] = self.model_identifier.build_specific_snapshot_compare(grp['id'], mdl['id'], result)
            self.model_identifier.record_specific_run(result)
        finally:
            with self._lock:
                self._specific_inflight = False
            self._end_fp_progress()
        overview = self.build_fingerprint_payload()
        self.broadcast({'type': 'fingerprint', 'fingerprint': overview})
        return {'run': result, 'overview': overview}

    def save_specific_snapshot(
        self,
        run_id: str,
        *,
        group_id: str = '',
        group_model_id: str = '',
        channel: str = '',
    ) -> dict[str, Any]:
        snap = self.model_identifier.save_group_specific_snapshot(
            group_id,
            group_model_id,
            run_id,
            channel=channel,
        )
        overview = self.build_fingerprint_payload()
        self.broadcast({'type': 'fingerprint', 'fingerprint': overview})
        return {'snapshot': snap, 'overview': overview}

    def _on_desktop_pack_change(self, reason: str) -> None:
        overview = self.build_fingerprint_payload()
        toast = '已检测到桌面黑洞测试包被删除，会话已自动销毁' if reason == 'deleted_from_desktop' else ''
        msg: dict[str, Any] = {'type': 'fingerprint', 'fingerprint': overview}
        if toast:
            msg['toast'] = toast
        self.broadcast(msg)

    def _specific_pack_output_dir(self) -> Path | None:
        # In automated pytest or capture mode, stay isolated inside store.data;
        # in normal interactive app usage, return None -> exports directly to the user's Desktop!
        if self.is_capture or os.environ.get('PYTEST_CURRENT_TEST'):
            return self.store.data / 'desktop-media-packs'
        return None

    def export_desktop_specific_pack(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self.installed and not self.use_live_host:
            raise ValueError('安装版离线模式不生成桌面微媒体测试包；请显式使用 --live 或 --demo')
        p = payload or {}
        mods_raw = p.get('modalities')
        mods = tuple(str(x) for x in mods_raw) if isinstance(mods_raw, list) and mods_raw else ('image', 'audio', 'video_av_sync', 'pdf')
        pack = self.desktop_harvest.create_specific_pack(
            claimed_model=str(p.get('model') or ''),
            output_dir=self._specific_pack_output_dir(),
            include_modalities=mods,
        )
        overview = self.build_fingerprint_payload()
        self.broadcast({'type': 'fingerprint', 'fingerprint': overview})
        return {'pack': pack, 'overview': overview}

    def destroy_desktop_specific_pack(self) -> dict[str, Any]:
        res = self.desktop_harvest.destroy_specific_pack(reason='manual_destroy')
        overview = self.build_fingerprint_payload()
        self.broadcast({'type': 'fingerprint', 'fingerprint': overview})
        return {**res, 'overview': overview}

    def open_desktop_specific_pack(self) -> dict[str, Any]:
        snap = self.desktop_harvest.snapshot()
        pack = snap.get('specificPack') or {}
        pack_dir = str(pack.get('packDir') or '')
        if not pack_dir or pack.get('destroyed') or not Path(pack_dir).is_dir():
            raise ValueError('当前黑洞测试包不存在或已销毁')
        if os.name == 'nt':
            os.startfile(pack_dir)
        return {'ok': True, 'opened': pack_dir}

    def grade_desktop_specific_reply(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self.installed and not self.use_live_host:
            raise ValueError('安装版离线模式不执行桌面回采判卷；请显式使用 --live 或 --demo')
        p = payload or {}
        res = self.desktop_harvest.grade_specific_reply(
            kind=str(p.get('kind') or ''),
            text=str(p.get('text') or ''),
            claimed_model=str(p.get('model') or ''),
        )
        overview = self.build_fingerprint_payload()
        self.broadcast({'type': 'fingerprint', 'fingerprint': overview})
        return {**res, 'overview': overview}

    def run_active_probe(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self.installed and not self.use_live_host:
            raise ValueError('安装版离线模式不执行演示探针；请显式使用 --live 或 --demo')
        with self._lock:
            if self._probe_inflight or self._ident_inflight or self._specific_inflight:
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
                limits=payload,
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
            result['claimedModel'] = model
            result['protocol'] = protocol
            self.MI.FE.legacy_bind(self.model_identifier, result, payload)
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
        run_obj = next((r for r in self.fingerprint_engine.list_probe_runs() if r.get('id') == run_id), None)
        gid = str(group_id or (run_obj or {}).get('groupId') or '').strip()
        mid = str(group_model_id or (run_obj or {}).get('groupModelId') or '').strip()
        ch = str(channel or (run_obj or {}).get('groupChannel') or (run_obj or {}).get('channel') or '').strip()
        self.MI.FE.check_link(self.model_identifier, run_obj or {}, gid, mid, ch)
        snap = self.fingerprint_engine.set_probe_baseline(run_id)
        if snap is None:
            raise ValueError('未找到对应的探针记录')
        if gid and mid:
            grp, mdl = self.model_identifier.get_group_model(gid, mid, channel=ch or None)
            if grp and mdl:
                self.model_identifier.save_group_probe_baseline(gid, mid, snap)
        overview = self.build_fingerprint_payload()
        self.broadcast({'type': 'fingerprint', 'fingerprint': overview})
        return {'baseline': snap, 'overview': overview}

    def run_model_identification(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self.installed and not self.use_live_host:
            raise ValueError('安装版离线模式不执行演示盲测；请显式使用 --live 或 --demo')
        with self._lock:
            if self._ident_inflight or self._probe_inflight or self._specific_inflight:
                raise ValueError('当前已有模型盲测识别正在执行，请稍候')
            self._ident_inflight = True
            self._ident_cancel.clear()
        try:
            p = dict(payload or {})
            if p.get('sixChecks'):
                p.update(_overridesPath=self._profile_overrides_path(),
                         _endpointMetadata=self.model_catalog.get(p))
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
            if p.get('versionCheck') is True:
                import version_verifier as VV
                count = VV.budget(p)
                total = count + VV.refill_limit(p) + int(p.get('versionKnowledge') is True)
                eta_info.update(totalSteps=total, typicalSec=12*total,
                                rangeText='按预算连续审计' if count>=30 else '按预算分批，证据充分时提前结束')
            elif p.get('sixChecks') is True:
                eta_info.update(totalSteps=self.MI.SC.request_limit(str(p.get("model") or "").strip(),
                                                                         p.get("includeTokenizer",True)),
                                typicalSec=95,rangeText="按请求进度更新")
            eta_info['totalSteps']=self.MI.FB.options(p,self.MI.identification_limit(p))['limit']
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
        if self.installed and not self.use_live_host:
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
        if self.installed and not self.use_live_host:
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
        if self.installed and not self.use_live_host:
            raise ValueError('安装版离线模式不执行指纹桌面回采；请显式使用 --live 或 --demo')
        p = payload or {}
        res = self.desktop_harvest.ingest_paste(
            text=str(p.get('text') or ''),
            client=str(p.get('client') or ''),
            claimed_model=str(p.get('model') or ''),
            profile=str(p.get('profile') or ''),
            auto_score=bool(p.get('autoScore', True)),
            session_code=str(p.get('sessionCode') or ''),
        )
        overview = self.build_fingerprint_payload()
        self.broadcast({'type': 'fingerprint', 'fingerprint': overview})
        return {**res, 'overview': overview}

    def desktop_score(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self.installed and not self.use_live_host:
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
            'isSmoke': self.is_smoke,
            'allowUpdateCheck': self.allow_update_check,
            'allowAutoUpdateCheck': self.allow_auto_update_check,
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
            'snowChristmas': self.snow_christmas,
            'logoAgents': [a for a in self._active_agent_keys() if self.get_agent_logo_png(a) is not None],
            'agentIcons': self.icons.entries,
            'monitor': self.build_monitor_payload(),
            'agentMonitor': self.build_agent_monitor_payload(),
            'models': self.build_models_payload(),
            'fingerprint': self.build_fingerprint_payload(),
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

        threading.Thread(target=_work, daemon=True, name='webview-manual-refresh').start()
        return {'coalesced': False, 'gen': gen}

    def trigger_models_refresh(
        self,
        *,
        agent: str | None = None,
        initial: bool = False,
        refresh_discovery: bool = True,
    ) -> dict[str, Any]:
        if self.installed and not self.use_live_host:
            # Offline installed mode never fabricates model snapshots.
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
            if self.use_live_host and not initial and refresh_discovery:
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

    def refresh_agent_icons(self, *, use_cache: bool = True, agent_id: str | None = None, scan_result_out: list[Any] | None = None):
        with self._icon_lock:
            if self.use_live_host:
                unified = None
                refresh_overridden = getattr(self.AR.refresh_registry, '__module__', '') != getattr(self.AR, '__name__', '')
                if hasattr(self.AR, 'refresh_registry_with_result') and not refresh_overridden:
                    if use_cache and agent_id is None:
                        discovered, unified = self.AR.refresh_registry_with_result(scan_host=True)
                    else:
                        try:
                            discovered, unified = self.AR.refresh_registry_with_result(scan_host=True, use_cache=use_cache, agent_id=agent_id)
                        except TypeError:
                            discovered, unified = self.AR.refresh_registry_with_result(scan_host=True)
                else:
                    if use_cache and agent_id is None:
                        discovered = self.AR.refresh_registry(scan_host=True)
                    else:
                        try:
                            discovered = self.AR.refresh_registry(scan_host=True, use_cache=use_cache, agent_id=agent_id)
                        except TypeError:
                            discovered = self.AR.refresh_registry(scan_host=True)
                    if refresh_overridden and isinstance(discovered, dict) and hasattr(self.AR, 'set_discovered_for_test'):
                        self.AR.set_discovered_for_test(discovered)
                if scan_result_out is not None:
                    scan_result_out.append(unified)
                if unified is not None and not getattr(unified, 'committed', True):
                    # Uncommitted/superseded/failed scan must not overwrite live icons or business cards
                    return self.icons.entries
                if hasattr(self.live_service, 'sync_adapters'):
                    self.live_service.sync_adapters(self.LA.merged_adapters(discovered))
                detected = agent_icons.detect(self.BC)
                self.icons = agent_icons.InstalledIcons(detected, extra_specs=discovered)
            else:
                detected = agent_icons.synthetic(self.models)
                self.icons = agent_icons.InstalledIcons(detected)
            return self.icons.entries

    def build_discovery_payload(self, *, auto_scan: bool = False) -> dict[str, Any]:
        if not self.use_live_host:
            return {
                'liveHost': False,
                'scanning': False,
                'resultGeneration': 0,
                'configRevision': 0,
                'cacheEpoch': 0,
                'resultRevision': 0,
                'snapshotStale': False,
                'config': {'configRevision': 0, 'sources': {}, 'scanDirs': [], 'manualDesktopPaths': {}, 'manualCliPaths': {}, 'preferredInstances': {}},
                'stats': {},
                'pathDriftWarning': '',
                'scanDirResults': [],
                'agents': [],
            }
        from agent_discovery.models import ConfigReadError, DiscoveryConfig, load_scan_dir_stats_state, load_shared_state
        svc = self.AR.get_discovery_service()
        home = getattr(svc, 'home', None)
        config_error = ''
        config_error_message = ''
        try:
            cfg = svc.get_config(strict=True)
        except ConfigReadError as exc:
            cfg = DiscoveryConfig(sources={k: False for k in DiscoveryConfig().sources})
            config_error = exc.error_code or 'CONFIG_READ_ERROR'
            config_error_message = str(exc)
        shared = load_shared_state(home)
        stats_state = load_scan_dir_stats_state(home)
        has_enabled_dirs = any(d.enabled for d in cfg.scan_dirs)
        stats_available = not (has_enabled_dirs and stats_state.expected_rev > 0 and not stats_state.available)
        stats_error = '' if stats_available else (stats_state.reason or 'STATS_UNAVAILABLE')
        res = self.AR.get_unified_result(auto_scan=auto_scan)
        agents = [inst.to_dict() for _, inst in sorted(res.installations.items())] if res else []
        cur_rev = max(int(getattr(cfg, 'config_revision', 0)), int(shared.get('configRevision', 0)))
        cur_epoch = int(shared.get('cacheEpoch', 0))
        shared_res_rev = int(shared.get('resultRevision', 0))
        res_rev = int(getattr(res, 'result_revision', 0)) if res else shared_res_rev
        snapshot_stale = bool(
            config_error
            or (not stats_available)
            or (
                res is not None and (
                    getattr(res, 'stale', False)
                    or int(getattr(res, 'config_revision', cur_rev)) != cur_rev
                    or int(getattr(res, 'cache_epoch', cur_epoch)) != cur_epoch
                    or (shared_res_rev > 0 and int(getattr(res, 'result_revision', 0)) != shared_res_rev)
                )
            )
        )
        scan_dir_results = [] if config_error else [d.to_dict() for d in cfg.scan_dirs]
        return {
            'liveHost': True,
            'scanning': bool(getattr(svc, '_scanning', False)),
            'resultGeneration': int(getattr(res, 'generation', 0)) if res else 0,
            'configRevision': cur_rev,
            'cacheEpoch': cur_epoch,
            'resultRevision': res_rev,
            'statsResultRevision': int(stats_state.loaded_rev if stats_state.available else 0),
            'statsAvailable': stats_available,
            'statsError': stats_error,
            'snapshotStale': snapshot_stale,
            'configError': config_error,
            'configErrorMessage': config_error_message,
            'config': cfg.to_dict(),
            'stats': dict(res.stats) if res else {},
            'scannedAt': res.scanned_at if res else 0.0,
            'durationMs': round(res.duration_ms, 2) if res else 0.0,
            'cacheHits': res.cache_hits if res else 0,
            'pathDriftWarning': res.path_drift_warning if res else '',
            'scanDirResults': scan_dir_results,
            'agents': agents,
        }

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

    @api.get('/api/monitor/context-window')
    async def get_monitor_context_window(
        agent: str | None = None,
        model: str | None = None,
        session_id: str | None = None,
    ):
        prov = await asyncio.to_thread(
            state.build_context_window_provenance,
            agent=agent, model=model, session_id=session_id, allow_runtime=state.use_live_host,
        )
        return JSONResponse(prov, headers={'Cache-Control': 'no-store'})

    @api.post('/api/monitor/context-window/override')
    async def post_monitor_context_window_override(request: Request, payload: dict[str, Any]):
        guard_fingerprint(request)
        p = payload or {}
        agent = str(p.get('agent') or '').strip()
        model = str(p.get('model') or '').strip()
        raw_win = p.get('contextWindow')
        if raw_win is not None:
            if isinstance(raw_win, bool) or not isinstance(raw_win, int):
                raise HTTPException(status_code=422, detail='contextWindow 必须是整数或 null')
        note = str(p.get('note') or '').strip()
        session_id = str(p.get('sessionId') or '').strip() or None
        try:
            result = await asyncio.to_thread(
                state.set_context_window_override,
                agent=agent, model=model, context_window=raw_win, note=note, session_id=session_id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        return JSONResponse(result, headers={'Cache-Control': 'no-store'})

    @api.post('/api/monitor/context-window/detect')
    async def post_monitor_context_window_detect(request: Request, payload: dict[str, Any] | None = None):
        guard_fingerprint(request)
        p = payload or {}
        agent = str(p.get('agent') or '').strip() or None
        model = str(p.get('model') or '').strip() or None
        session_id = str(p.get('sessionId') or '').strip() or None
        result = await asyncio.to_thread(
            state.detect_context_window,
            agent=agent,
            model=model,
            session_id=session_id,
            include_history_scan=bool(p.get('includeHistoryScan', True)),
            include_local_runtime=bool(p.get('includeLocalRuntime', True)),
            include_endpoint_catalog=bool(p.get('includeEndpointCatalog', False)),
        )
        return JSONResponse(result, headers={'Cache-Control': 'no-store'})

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
            state.trigger_models_refresh(refresh_discovery=False)
        return JSONResponse({
            'agents': state.AR.export_summary() if state.use_live_host else [],
            'activeKeys': state._active_agent_keys(),
            'models': state.build_models_payload(),
            'cliOptions': state.build_fingerprint_payload().get('cliOptions') or [],
        })

    @api.post('/api/agents/redetect')
    async def post_redetect_agents():
        if state.use_live_host:
            state.refresh_agent_icons()
            state.trigger_models_refresh(refresh_discovery=False)
        return JSONResponse({
            'ok': True,
            'agents': state.AR.export_summary() if state.use_live_host else [],
            'activeKeys': state._active_agent_keys(),
            'models': state.build_models_payload(),
            'cliOptions': state.build_fingerprint_payload().get('cliOptions') or [],
        })

    @api.get('/api/agents/cli-path')
    async def get_cli_paths():
        return JSONResponse({
            'paths': state.AR.load_manual_cli_paths() if state.use_live_host else {},
        })

    @api.post('/api/agents/cli-path')
    async def post_cli_path(request: Request, payload: dict[str, Any]):
        if request.headers.get('x-bench-fingerprint') != '1':
            raise HTTPException(status_code=403, detail='Missing X-Bench-Fingerprint header')
        agent_key = str(payload.get('agent') or '').strip()
        exe_path = str(payload.get('path') or '').strip()
        confirm_raw = payload.get('confirm', False)
        if not isinstance(confirm_raw, bool):
            raise HTTPException(status_code=422, detail='confirm 必须是布尔值')
        confirm = confirm_raw
        conf_fp = str(payload.get('confirmationFingerprint') or payload.get('expectedFingerprint') or '').strip()
        if not agent_key:
            raise HTTPException(status_code=422, detail='agent 不能为空')
        from agent_discovery.models import ConfigReadError, ConfigStatePersistError
        legacy_warnings: list[str] = []
        try:
            saved = state.AR.save_manual_cli_path(
                agent_key,
                exe_path,
                confirm=confirm,
                confirmation_fingerprint=conf_fp,
                warning_out=legacy_warnings,
            )
        except ConfigReadError as exc:
            err_code = exc.error_code or 'CONFIG_READ_ERROR'
            err_msg = (
                str(exc)
                if err_code == 'CONFIG_ROLLBACK_CONFLICT'
                else f'主配置读取失败，已中止本次修改以保护现有配置：{exc}。请先修复或恢复 discovery_config.json 后重试。'
            )
            return JSONResponse({
                'ok': False,
                'configSaved': False,
                'scanStarted': False,
                'scanCompleted': False,
                'scanSucceeded': False,
                'errorCode': err_code,
                'errorMessage': err_msg,
                'detail': str(exc),
            }, status_code=409)
        except ValueError as exc:
            if hasattr(exc, 'to_payload'):
                return JSONResponse(exc.to_payload(), status_code=422)
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except ConfigStatePersistError as exc:
            models_payload, cli_options = _safe_models_and_cli()
            return JSONResponse({
                'ok': False,
                'configSaved': True,
                'scanStarted': False,
                'scanCompleted': False,
                'scanSucceeded': False,
                'errorCode': exc.error_code,
                'errorMessage': f'配置已保存，但共享状态更新失败：{exc}',
                'legacySyncWarning': str(getattr(exc.config, 'legacy_sync_warning', '') or ''),
                'paths': state.AR.load_manual_cli_paths() if state.use_live_host else {},
                'models': models_payload,
                'cliOptions': cli_options,
            })
        except TimeoutError as exc:
            return JSONResponse({'ok': False, 'configSaved': False, 'scanStarted': False, 'scanCompleted': False, 'scanSucceeded': False, 'errorCode': 'LOCK_TIMEOUT', 'errorMessage': f'等待配置锁超时：{exc}', 'detail': str(exc)}, status_code=500)
        except OSError as exc:
            return JSONResponse({'ok': False, 'configSaved': False, 'scanStarted': False, 'scanCompleted': False, 'scanSucceeded': False, 'errorCode': 'CONFIG_PERSIST_FAILED', 'errorMessage': f'保存配置失败：{exc}', 'detail': str(exc)}, status_code=500)
        scan_completed = False
        scan_succeeded = True
        error_code = ''
        error_message = ''
        if state.use_live_host:
            scan_completed, scan_succeeded, error_code, error_message = await _run_discovery_rescan(use_cache=True, agent_id=agent_key, config_saved=True)
        models_payload, cli_options = _safe_models_and_cli()
        return JSONResponse({
            'ok': scan_succeeded,
            'configSaved': True,
            'scanStarted': bool(state.use_live_host),
            'scanCompleted': scan_completed,
            'scanSucceeded': scan_succeeded,
            'errorCode': error_code,
            'errorMessage': error_message,
            'legacySyncWarning': legacy_warnings[0] if legacy_warnings else '',
            'paths': saved,
            'models': models_payload,
            'cliOptions': cli_options,
        })

    async def _ensure_unified_result():
        res = state.AR.get_unified_result(auto_scan=False)
        if res is None:
            res = await asyncio.to_thread(state.AR.get_unified_result, auto_scan=True)
        return res

    def _safe_models_and_cli() -> tuple[Any, list[Any]]:
        if not hasattr(state, '_lock') or not hasattr(state, 'models'):
            return [], []
        return state.build_models_payload(), (state.build_fingerprint_payload().get('cliOptions') or [])

    async def _run_discovery_rescan(*, use_cache: bool = True, agent_id: str | None = None, config_saved: bool = False) -> tuple[bool, bool, str, str]:
        """Run rescan off the event loop; returns (scan_completed, scan_succeeded, error_code, error_message).

        Strictly evaluates THIS request's own scan return object rather than shared svc._last_scan_result.
        """
        scan_result_out: list[Any] = []
        try:
            if hasattr(state, '_lock') and hasattr(state, 'BC'):
                await asyncio.to_thread(state.refresh_agent_icons, use_cache=use_cache, agent_id=agent_id, scan_result_out=scan_result_out)
            elif hasattr(state.AR, 'refresh_registry_with_result'):
                _, unified = await asyncio.to_thread(state.AR.refresh_registry_with_result, scan_host=True, use_cache=use_cache, agent_id=agent_id)
                scan_result_out.append(unified)
            else:
                await asyncio.to_thread(state.AR.refresh_registry, scan_host=True, use_cache=use_cache, agent_id=agent_id)
            own_res = scan_result_out[0] if scan_result_out else None
            if own_res is not None and not getattr(own_res, 'committed', True):
                err_code = str(getattr(own_res, 'error_code', '') or 'SCAN_SUPERSEDED')
                prefix = '设置已保存，但' if config_saved else ''
                if err_code == 'CONFIG_ROLLBACK_CONFLICT':
                    return True, False, 'CONFIG_ROLLBACK_CONFLICT', f'{prefix}主配置版本落后于持久提交记录，已中止扫描，请恢复最新有效的 discovery_config.json 副本后重试'
                if err_code == 'CONFIG_READ_ERROR':
                    return True, False, 'CONFIG_READ_ERROR', f'{prefix}主配置不可读或已损坏，已中止发现扫描，请修复 discovery_config.json 后重试'
                if err_code == 'SCAN_SUPERSEDED':
                    return True, False, 'SCAN_SUPERSEDED', f'{prefix}扫描期间配置、缓存或共享版本已变更，过期扫描结果未提交，请重新扫描'
                return True, False, err_code, f'{prefix}发现状态持久化失败（{err_code}），未发布新版本，请检查目录权限或锁状态后重试'
            if hasattr(state, '_lock') and hasattr(state, 'BC') and hasattr(state, 'trigger_models_refresh'):
                target = agent_id if (agent_id and hasattr(state, '_active_agent_keys') and agent_id in state._active_agent_keys()) else None
                state.trigger_models_refresh(agent=target, refresh_discovery=False)
            return True, True, '', ''
        except TimeoutError as exc:
            prefix = '设置已保存，但' if config_saved else ''
            return True, False, 'LOCK_TIMEOUT', f'{prefix}等待配置锁超时：{exc}'
        except Exception as exc:
            prefix = '设置已保存，但' if config_saved else ''
            return True, False, 'RESCAN_FAILED', f'{prefix}重新扫描失败：{exc}'

    @api.get('/api/discovery/state')
    async def get_discovery_state():
        if state.use_live_host:
            await _ensure_unified_result()
        return JSONResponse(state.build_discovery_payload(auto_scan=False))

    @api.post('/api/discovery/config')
    async def post_discovery_config(payload: dict[str, Any]):
        if not state.use_live_host:
            return JSONResponse({'ok': True, 'configSaved': False, 'scanStarted': False, 'scanCompleted': False, 'scanSucceeded': True, 'resultGeneration': 0, 'errorCode': '', 'errorMessage': '', 'discovery': state.build_discovery_payload(auto_scan=False)})
        if not isinstance(payload, dict):
            raise HTTPException(status_code=422, detail='请求体必须是 JSON 对象')
        if 'rescan' in payload and not isinstance(payload['rescan'], bool):
            raise HTTPException(status_code=422, detail='rescan 必须是布尔值')
        rescan = payload.get('rescan', True)
        if 'sources' in payload:
            if not isinstance(payload['sources'], dict):
                raise HTTPException(status_code=422, detail='sources 必须是对象')
            sources = payload['sources']
        else:
            sources = None
        if 'scanDirs' in payload:
            if not isinstance(payload['scanDirs'], list):
                raise HTTPException(status_code=422, detail='scanDirs 必须是列表')
            scan_dirs = payload['scanDirs']
        else:
            scan_dirs = None
        if 'excludedDirNames' in payload:
            if not isinstance(payload['excludedDirNames'], list):
                raise HTTPException(status_code=422, detail='excludedDirNames 必须是列表')
            excluded = payload['excludedDirNames']
        else:
            excluded = None
        from agent_discovery.models import ConfigReadError, ConfigStatePersistError
        svc = state.AR.get_discovery_service()
        try:
            saved_cfg = svc.update_config(sources=sources, scan_dirs=scan_dirs, excluded_dir_names=excluded)
        except ConfigReadError as exc:
            err_code = exc.error_code or 'CONFIG_READ_ERROR'
            err_msg = (
                str(exc)
                if err_code == 'CONFIG_ROLLBACK_CONFLICT'
                else f'主配置读取失败，已中止本次修改以保护现有配置：{exc}。请先修复或恢复 discovery_config.json 后重试。'
            )
            return JSONResponse({
                'ok': False,
                'configSaved': False,
                'scanStarted': False,
                'scanCompleted': False,
                'scanSucceeded': False,
                'errorCode': err_code,
                'errorMessage': err_msg,
                'detail': str(exc),
            }, status_code=409)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except ConfigStatePersistError as exc:
            disc = state.build_discovery_payload(auto_scan=False)
            models_payload, cli_options = _safe_models_and_cli()
            return JSONResponse({
                'ok': False,
                'configSaved': True,
                'scanStarted': False,
                'scanCompleted': False,
                'scanSucceeded': False,
                'resultGeneration': disc.get('resultGeneration', 0),
                'configRevision': disc.get('configRevision', 0),
                'errorCode': exc.error_code,
                'errorMessage': f'配置已保存，但共享状态更新失败：{exc}',
                'legacySyncWarning': str(getattr(exc.config, 'legacy_sync_warning', '') or ''),
                'discovery': disc,
                'models': models_payload,
                'cliOptions': cli_options,
            })
        except TimeoutError as exc:
            return JSONResponse({'ok': False, 'configSaved': False, 'scanStarted': False, 'scanCompleted': False, 'scanSucceeded': False, 'errorCode': 'LOCK_TIMEOUT', 'errorMessage': f'等待配置锁超时：{exc}', 'detail': str(exc)}, status_code=500)
        except OSError as exc:
            return JSONResponse({'ok': False, 'configSaved': False, 'scanStarted': False, 'scanCompleted': False, 'scanSucceeded': False, 'errorCode': 'CONFIG_PERSIST_FAILED', 'errorMessage': f'保存配置失败：{exc}', 'detail': str(exc)}, status_code=500)
        scan_started = rescan
        scan_completed = False
        scan_succeeded = True
        error_code = ''
        error_message = ''
        if rescan:
            scan_completed, scan_succeeded, error_code, error_message = await _run_discovery_rescan(use_cache=True, config_saved=True)
        else:
            await _ensure_unified_result()
        disc = state.build_discovery_payload(auto_scan=False)
        models_payload, cli_options = _safe_models_and_cli()
        return JSONResponse({
            'ok': scan_succeeded,
            'configSaved': True,
            'scanStarted': scan_started,
            'scanCompleted': scan_completed,
            'scanSucceeded': scan_succeeded,
            'resultGeneration': disc.get('resultGeneration', 0),
            'errorCode': error_code,
            'errorMessage': error_message,
            'legacySyncWarning': str(getattr(saved_cfg, 'legacy_sync_warning', '') or ''),
            'discovery': disc,
            'models': models_payload,
            'cliOptions': cli_options,
        })

    @api.post('/api/discovery/scan-dirs')
    async def post_discovery_scan_dirs(payload: dict[str, Any]):
        if not state.use_live_host:
            return JSONResponse({'ok': True, 'configSaved': False, 'scanStarted': False, 'scanCompleted': False, 'scanSucceeded': True, 'resultGeneration': 0, 'errorCode': '', 'errorMessage': '', 'discovery': state.build_discovery_payload(auto_scan=False)})
        if not isinstance(payload, dict):
            raise HTTPException(status_code=422, detail='请求体必须是 JSON 对象')
        svc = state.AR.get_discovery_service()
        action = str(payload.get('action') or 'add').strip().lower()
        if action not in ('add', 'remove'):
            raise HTTPException(status_code=422, detail='action 必须为 add 或 remove')
        path = str(payload.get('path') or '').strip()
        if not path:
            raise HTTPException(status_code=422, detail='扫描目录路径不能为空')
        if 'rescan' in payload and not isinstance(payload['rescan'], bool):
            raise HTTPException(status_code=422, detail='rescan 必须是布尔值')
        rescan = payload.get('rescan', True)
        if action == 'add':
            if 'enabled' in payload and not isinstance(payload['enabled'], bool):
                raise HTTPException(status_code=422, detail='enabled 必须是布尔值')
            enabled_arg = payload.get('enabled', True)
            has_depth = ('maxDepth' in payload) or ('max_depth' in payload)
            if has_depth:
                depth_raw = payload['maxDepth'] if 'maxDepth' in payload else payload['max_depth']
                if isinstance(depth_raw, bool) or not isinstance(depth_raw, int) or not (1 <= depth_raw <= 8):
                    raise HTTPException(status_code=422, detail='maxDepth 必须是 1 到 8 之间的整数')
                max_depth_arg = depth_raw
            else:
                max_depth_arg = 3
        else:
            enabled_arg = True
            max_depth_arg = 3
        duplicate = False
        from agent_discovery.models import ConfigReadError, ConfigStatePersistError
        try:
            if action == 'remove':
                saved_cfg = svc.remove_scan_dir(path)
            else:
                before_norm = {os.path.normcase(os.path.normpath(d.path)) for d in svc.get_config(strict=True).scan_dirs}
                duplicate = os.path.normcase(os.path.normpath(path)) in before_norm
                saved_cfg = svc.add_scan_dir(path, max_depth=max_depth_arg, enabled=enabled_arg)
        except ConfigReadError as exc:
            err_code = exc.error_code or 'CONFIG_READ_ERROR'
            err_msg = (
                str(exc)
                if err_code == 'CONFIG_ROLLBACK_CONFLICT'
                else f'主配置读取失败，已中止本次修改以保护现有配置：{exc}。请先修复或恢复 discovery_config.json 后重试。'
            )
            return JSONResponse({
                'ok': False,
                'configSaved': False,
                'duplicate': duplicate,
                'scanStarted': False,
                'scanCompleted': False,
                'scanSucceeded': False,
                'errorCode': err_code,
                'errorMessage': err_msg,
                'detail': str(exc),
            }, status_code=409)
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except ConfigStatePersistError as exc:
            disc = state.build_discovery_payload(auto_scan=False)
            models_payload, cli_options = _safe_models_and_cli()
            return JSONResponse({
                'ok': False,
                'configSaved': True,
                'duplicate': duplicate,
                'scanStarted': False,
                'scanCompleted': False,
                'scanSucceeded': False,
                'resultGeneration': disc.get('resultGeneration', 0),
                'configRevision': disc.get('configRevision', 0),
                'errorCode': exc.error_code,
                'errorMessage': f'配置已保存，但共享状态更新失败：{exc}',
                'legacySyncWarning': str(getattr(exc.config, 'legacy_sync_warning', '') or ''),
                'discovery': disc,
                'models': models_payload,
                'cliOptions': cli_options,
            })
        except TimeoutError as exc:
            return JSONResponse({'ok': False, 'configSaved': False, 'scanStarted': False, 'scanCompleted': False, 'scanSucceeded': False, 'errorCode': 'LOCK_TIMEOUT', 'errorMessage': f'等待配置锁超时：{exc}', 'detail': str(exc)}, status_code=500)
        except OSError as exc:
            return JSONResponse({'ok': False, 'configSaved': False, 'scanStarted': False, 'scanCompleted': False, 'scanSucceeded': False, 'errorCode': 'CONFIG_PERSIST_FAILED', 'errorMessage': f'保存配置失败：{exc}', 'detail': str(exc)}, status_code=500)
        scan_started = rescan
        scan_completed = False
        scan_succeeded = True
        error_code = ''
        error_message = ''
        if rescan:
            scan_completed, scan_succeeded, error_code, error_message = await _run_discovery_rescan(use_cache=True, config_saved=True)
        else:
            await _ensure_unified_result()
        disc = state.build_discovery_payload(auto_scan=False)
        models_payload, cli_options = _safe_models_and_cli()
        return JSONResponse({
            'ok': scan_succeeded,
            'configSaved': True,
            'duplicate': duplicate,
            'scanStarted': scan_started,
            'scanCompleted': scan_completed,
            'scanSucceeded': scan_succeeded,
            'resultGeneration': disc.get('resultGeneration', 0),
            'errorCode': error_code,
            'errorMessage': error_message,
            'legacySyncWarning': str(getattr(saved_cfg, 'legacy_sync_warning', '') or ''),
            'discovery': disc,
            'models': models_payload,
            'cliOptions': cli_options,
        })

    @api.post('/api/discovery/manual-path')
    async def post_discovery_manual_path(payload: dict[str, Any]):
        if not state.use_live_host:
            return JSONResponse({'ok': True, 'configSaved': False, 'scanStarted': False, 'scanCompleted': False, 'scanSucceeded': True, 'resultGeneration': 0, 'configRevision': 0, 'errorCode': '', 'errorMessage': '', 'discovery': state.build_discovery_payload(auto_scan=False)})
        if not isinstance(payload, dict):
            raise HTTPException(status_code=422, detail='请求体必须是 JSON 对象')
        agent_id = str(payload.get('agentId') or payload.get('agent') or '').strip().lower()
        channel = str(payload.get('channel') or '').strip().lower()
        exe_path = str(payload.get('path') or '').strip()
        confirm_raw = payload.get('confirm', False)
        if not isinstance(confirm_raw, bool):
            raise HTTPException(status_code=422, detail='confirm 必须是布尔值')
        confirm = confirm_raw
        conf_fp = str(payload.get('confirmationFingerprint') or payload.get('expectedFingerprint') or '').strip()
        if not agent_id or channel not in ('desktop', 'cli'):
            raise HTTPException(status_code=422, detail='agentId 与 channel (desktop/cli) 必填')
        from agent_discovery.models import ConfigReadError, ConfigStatePersistError
        svc = state.AR.get_discovery_service()
        try:
            saved_cfg = svc.set_manual_path(agent_id, channel, exe_path, confirm=confirm, confirmation_fingerprint=conf_fp)
        except ConfigReadError as exc:
            err_code = exc.error_code or 'CONFIG_READ_ERROR'
            err_msg = (
                str(exc)
                if err_code == 'CONFIG_ROLLBACK_CONFLICT'
                else f'主配置读取失败，已中止本次修改以保护现有配置：{exc}。请先修复或恢复 discovery_config.json 后重试。'
            )
            return JSONResponse({
                'ok': False,
                'configSaved': False,
                'scanStarted': False,
                'scanCompleted': False,
                'scanSucceeded': False,
                'errorCode': err_code,
                'errorMessage': err_msg,
                'detail': str(exc),
            }, status_code=409)
        except ValueError as exc:
            if hasattr(exc, 'to_payload'):
                return JSONResponse(exc.to_payload(), status_code=422)
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except ConfigStatePersistError as exc:
            disc = state.build_discovery_payload(auto_scan=False)
            models_payload, cli_options = _safe_models_and_cli()
            return JSONResponse({
                'ok': False,
                'configSaved': True,
                'scanStarted': False,
                'scanCompleted': False,
                'scanSucceeded': False,
                'resultGeneration': disc.get('resultGeneration', 0),
                'configRevision': disc.get('configRevision', 0),
                'errorCode': exc.error_code,
                'errorMessage': f'配置已保存，但共享状态更新失败：{exc}',
                'legacySyncWarning': str(getattr(exc.config, 'legacy_sync_warning', '') or ''),
                'discovery': disc,
                'models': models_payload,
                'cliOptions': cli_options,
            })
        except TimeoutError as exc:
            return JSONResponse({'ok': False, 'configSaved': False, 'scanStarted': False, 'scanCompleted': False, 'scanSucceeded': False, 'errorCode': 'LOCK_TIMEOUT', 'errorMessage': f'等待配置锁超时：{exc}', 'detail': str(exc)}, status_code=500)
        except OSError as exc:
            return JSONResponse({'ok': False, 'configSaved': False, 'scanStarted': False, 'scanCompleted': False, 'scanSucceeded': False, 'errorCode': 'CONFIG_PERSIST_FAILED', 'errorMessage': f'保存配置失败：{exc}', 'detail': str(exc)}, status_code=500)
        scan_completed, scan_succeeded, error_code, error_message = await _run_discovery_rescan(use_cache=True, agent_id=agent_id, config_saved=True)
        disc = state.build_discovery_payload(auto_scan=False)
        models_payload, cli_options = _safe_models_and_cli()
        return JSONResponse({
            'ok': scan_succeeded,
            'configSaved': True,
            'scanStarted': True,
            'scanCompleted': scan_completed,
            'scanSucceeded': scan_succeeded,
            'resultGeneration': disc.get('resultGeneration', 0),
            'configRevision': disc.get('configRevision', 0),
            'errorCode': error_code,
            'errorMessage': error_message,
            'legacySyncWarning': str(getattr(saved_cfg, 'legacy_sync_warning', '') or ''),
            'discovery': disc,
            'models': models_payload,
            'cliOptions': cli_options,
        })

    @api.post('/api/discovery/preferred-instance')
    async def post_discovery_preferred_instance(payload: dict[str, Any]):
        if not state.use_live_host:
            return JSONResponse({'ok': True, 'configSaved': False, 'scanStarted': False, 'scanCompleted': False, 'scanSucceeded': True, 'resultGeneration': 0, 'errorCode': '', 'errorMessage': '', 'discovery': state.build_discovery_payload(auto_scan=False)})
        agent_id = str(payload.get('agentId') or payload.get('agent') or '').strip().lower()
        channel = str(payload.get('channel') or '').strip().lower()
        exe_path = str(payload.get('path') or '').strip()
        if not agent_id or channel not in ('desktop', 'cli'):
            raise HTTPException(status_code=422, detail='agentId 与 channel (desktop/cli) 必填')
        from agent_discovery.models import ConfigReadError, ConfigStatePersistError
        svc = state.AR.get_discovery_service()
        try:
            saved_cfg = svc.set_preferred_instance(agent_id, channel, exe_path)
        except ConfigReadError as exc:
            err_code = exc.error_code or 'CONFIG_READ_ERROR'
            err_msg = (
                str(exc)
                if err_code == 'CONFIG_ROLLBACK_CONFLICT'
                else f'主配置读取失败，已中止本次修改以保护现有配置：{exc}。请先修复或恢复 discovery_config.json 后重试。'
            )
            return JSONResponse({
                'ok': False,
                'configSaved': False,
                'scanStarted': False,
                'scanCompleted': False,
                'scanSucceeded': False,
                'errorCode': err_code,
                'errorMessage': err_msg,
                'detail': str(exc),
            }, status_code=409)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except ConfigStatePersistError as exc:
            disc = state.build_discovery_payload(auto_scan=False)
            models_payload, cli_options = _safe_models_and_cli()
            return JSONResponse({
                'ok': False,
                'configSaved': True,
                'scanStarted': False,
                'scanCompleted': False,
                'scanSucceeded': False,
                'resultGeneration': disc.get('resultGeneration', 0),
                'configRevision': disc.get('configRevision', 0),
                'errorCode': exc.error_code,
                'errorMessage': f'配置已保存，但共享状态更新失败：{exc}',
                'legacySyncWarning': str(getattr(exc.config, 'legacy_sync_warning', '') or ''),
                'discovery': disc,
                'models': models_payload,
                'cliOptions': cli_options,
            })
        except TimeoutError as exc:
            return JSONResponse({'ok': False, 'configSaved': False, 'scanStarted': False, 'scanCompleted': False, 'scanSucceeded': False, 'errorCode': 'LOCK_TIMEOUT', 'errorMessage': f'等待配置锁超时：{exc}', 'detail': str(exc)}, status_code=500)
        except OSError as exc:
            return JSONResponse({'ok': False, 'configSaved': False, 'scanStarted': False, 'scanCompleted': False, 'scanSucceeded': False, 'errorCode': 'CONFIG_PERSIST_FAILED', 'errorMessage': f'保存配置失败：{exc}', 'detail': str(exc)}, status_code=500)
        scan_completed, scan_succeeded, error_code, error_message = await _run_discovery_rescan(use_cache=True, agent_id=agent_id, config_saved=True)
        disc = state.build_discovery_payload(auto_scan=False)
        models_payload, cli_options = _safe_models_and_cli()
        return JSONResponse({
            'ok': scan_succeeded,
            'configSaved': True,
            'scanStarted': True,
            'scanCompleted': scan_completed,
            'scanSucceeded': scan_succeeded,
            'resultGeneration': disc.get('resultGeneration', 0),
            'errorCode': error_code,
            'errorMessage': error_message,
            'legacySyncWarning': str(getattr(saved_cfg, 'legacy_sync_warning', '') or ''),
            'discovery': disc,
            'models': models_payload,
            'cliOptions': cli_options,
        })

    @api.post('/api/discovery/scan')
    async def post_discovery_scan(payload: dict[str, Any] | None = None):
        body = payload or {}
        mode = str(body.get('mode') or 'quick').strip().lower()
        if mode not in ('quick', 'full'):
            raise HTTPException(status_code=422, detail='mode 必须为 quick 或 full')
        agent_id = str(body.get('agentId') or body.get('agent') or '').strip().lower() or None
        use_cache = mode != 'full'
        scan_completed = False
        scan_succeeded = True
        error_code = ''
        error_message = ''
        if state.use_live_host:
            scan_completed, scan_succeeded, error_code, error_message = await _run_discovery_rescan(use_cache=use_cache, agent_id=agent_id)
        disc = state.build_discovery_payload(auto_scan=False)
        models_payload, cli_options = _safe_models_and_cli()
        return JSONResponse({
            'ok': scan_succeeded,
            'mode': mode,
            'configSaved': False,
            'scanStarted': bool(state.use_live_host),
            'scanCompleted': scan_completed,
            'scanSucceeded': scan_succeeded,
            'resultGeneration': disc.get('resultGeneration', 0),
            'errorCode': error_code,
            'errorMessage': error_message,
            'discovery': disc,
            'models': models_payload,
            'cliOptions': cli_options,
        })

    @api.post('/api/discovery/cancel')
    async def post_discovery_cancel():
        if state.use_live_host:
            state.AR.get_discovery_service().cancel_scan()
        return JSONResponse({'ok': True})

    @api.post('/api/discovery/cache/clear')
    async def post_discovery_cache_clear():
        cleared = False
        if state.use_live_host:
            if hasattr(state.AR, 'clear_unified_cache'):
                cleared = state.AR.clear_unified_cache()
            else:
                cleared = state.AR.get_discovery_service().clear_cache()
        return JSONResponse({'ok': True, 'cleared': cleared})

    @api.get('/api/discovery/diagnostics')
    async def get_discovery_diagnostics(raw: int = 0):
        from agent_discovery.diagnostics import build_diagnostics_report
        if not state.use_live_host:
            return JSONResponse({'ok': True, 'liveHost': False, 'report': {}})
        svc = state.AR.get_discovery_service()
        res = await _ensure_unified_result()
        report = build_diagnostics_report(res, svc.get_config(), include_raw_paths=bool(raw), home=svc.home)
        return JSONResponse({'ok': True, 'report': report})

    @api.post('/api/discovery/open-folder')
    async def post_discovery_open_folder(payload: dict[str, Any]):
        raw_path = str(payload.get('path') or '').strip()
        if not raw_path:
            raise HTTPException(status_code=422, detail='路径不能为空')
        target = Path(os.path.expandvars(raw_path)).expanduser()
        if target.is_file():
            folder = target.parent
        elif target.is_dir():
            folder = target
        else:
            raise HTTPException(status_code=404, detail='目标路径不存在')
        if os.name == 'nt':
            try:
                if target.is_file():
                    subprocess.Popen(['explorer.exe', f'/select,{target}'], creationflags=0x08000000)
                else:
                    os.startfile(str(folder))
            except OSError as exc:
                raise HTTPException(status_code=500, detail=f'无法打开目录：{exc}') from None
        return JSONResponse({'ok': True, 'opened': str(folder)})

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
        if 'snowChristmas' in payload:
            enabled = payload['snowChristmas']
            if not isinstance(enabled, bool) or len(payload) != 1:
                raise HTTPException(status_code=422, detail='Invalid snow Christmas setting')
            with state._lock:
                state.snow_christmas = enabled
                state.remember_theme()
            return JSONResponse({'snowChristmas': enabled, 'autoWeather': state.auto_weather})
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

    @api.post('/api/fingerprint/service/{operation}')
    async def fingerprint_service(operation: str, request: Request, payload: dict[str, Any]):
        guard_fingerprint(request)
        import fingerprint_service
        try:
            result=await asyncio.to_thread(fingerprint_service.request,state,operation,payload)
        except fingerprint_service.ServiceError as exc:
            return JSONResponse(status_code=exc.status_code,content=exc.body(),headers={'Cache-Control':'no-store'})
        except (ValueError,TypeError,KeyError,IndexError,AttributeError,ArithmeticError) as exc:
            detail=fingerprint_service.public_error(exc)
            raise HTTPException(status_code=422,detail=detail) from None
        except (OSError,RuntimeError) as exc:
            raise HTTPException(status_code=400,detail='无法完成检测或本地存储，已保留原始资料') from None
        return JSONResponse(result,headers={'Cache-Control':'no-store'})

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
            if str(payload.get('action','')).strip().lower() in ('save','delete'):
                # An edit followed by a rollback must not revive an old approval.
                state._invalidate_service_plans('provider_changed', '服务商配置已更新或删除，原授权已失效')
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        return JSONResponse(result, headers={'Cache-Control': 'no-store'})

    @api.post('/api/fingerprint/models')
    async def post_fingerprint_models(request: Request, payload: dict[str, Any]):
        guard_fingerprint(request)
        fetch = None
        ctx_scope_kwargs: dict[str, Any] | None = None
        ctx_gen: int | None = None
        try:
            p = provider_presets.resolve(payload, live=state.use_live_host and not state.is_capture)
            ep_url = str(p.get('endpoint') or '')
            proto = str(p.get('protocol') or 'openai')
            api_key = str(p.get('apiKey') or '')
            allow_net = state.use_live_host and not state.is_capture
            if allow_net or state.PB._is_loopback_url(ep_url):
                ctx_scope_kwargs = {
                    'protocol': proto,
                    'provider_id': str(p.get('providerId') or ''),
                    'provider_revision': str(p.get('providerRevision') or ''),
                    'api_key': api_key,
                }
                ctx_gen = state.ctx_store.begin_endpoint_refresh(ep_url, **ctx_scope_kwargs)
            fetch = state.model_catalog.begin(p)
            async with asyncio.timeout(10):
                res = await asyncio.to_thread(
                    state.PB.fetch_endpoint_models,
                    single_attempt=True,
                    protocol=proto,
                    endpoint=ep_url,
                    api_key=api_key,
                    allow_network=allow_net,
                )
            if p.get('providerId') and state.use_live_host and not state.is_capture:
                current = provider_presets.resolve(dict(providerId=p['providerId'],
                    providerRevision=p.get('providerRevision', '')), live=True)
                if current['endpoint'] != p['endpoint'] or current['apiKey'] != p['apiKey']:
                    raise ValueError('服务商已改变，已丢弃过期目录')
            import fingerprint_evidence as FE
            result={k:res[k] for k in ('simulated','attempts','inference') if k in res}
            result['models']=[m for m in res.get('models',[]) if FE.public_name(m,p.get('apiKey'))]
            raw_meta = res.get('modelMetadata') if isinstance(res.get('modelMetadata'), dict) else {}
            filtered_meta = {m: raw_meta[m] for m in result['models'] if isinstance(raw_meta.get(m), dict)}
            result['modelMetadata'] = filtered_meta
            accepted, catalog_changed = state.model_catalog.finish_checked(
                fetch,
                None if result.get('simulated') else filtered_meta,
                model_ids=result['models'],
            )
            if not accepted:
                raise ValueError('模型目录已被更新，请重新确认')
            if not result.get('simulated'):
                result['catalogId'] = fetch[1]
                from datetime import datetime as _dt
                with state._lock:
                    state._catalog_counter['count'] = int(state._catalog_counter.get('count') or 0) + max(
                        1, int(result.get('attempts') or 1)
                    )
                    state._catalog_counter['lastFetchedAt'] = _dt.now().astimezone().isoformat(timespec='seconds')
                if catalog_changed:
                    state._invalidate_service_plans('catalog_changed', '模型目录已刷新并发生变化，原授权已失效')
            fetch = None
        except TimeoutError:
            if ctx_scope_kwargs is not None:
                try:
                    state.ctx_store.record_endpoint_failure(
                        ep_url, generation=ctx_gen, reason='拉取目录超时，旧值待核', **ctx_scope_kwargs,
                    )
                except Exception:
                    pass
            raise HTTPException(status_code=504, detail='拉取列表超时，请检查地址后重试') from None
        except state.PB.ProbeHttpError as exc:
            if ctx_scope_kwargs is not None:
                try:
                    state.ctx_store.record_endpoint_failure(
                        ep_url, generation=ctx_gen, reason=f'HTTP {exc.status_code}，旧值待核', **ctx_scope_kwargs,
                    )
                except Exception:
                    pass
            hints={'authentication':'认证失败','permission':'权限不足','quota':'配额不足',
                   'balance':'余额不足或需要付费','rate_limit':'请求限流，请稍后再试','upstream':'上游服务异常',
                   'not_found':'模型目录路径不存在','path_missing':'模型目录路径不存在'}
            # Never relay a gateway response body into a toast, screenshot or report.
            hint=hints.get(exc.detail_code,'接口不支持目录或参数不兼容')
            raise HTTPException(status_code=400, detail=f'HTTP {exc.status_code} · {hint}') from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except RuntimeError as exc:
            if ctx_scope_kwargs is not None:
                try:
                    state.ctx_store.record_endpoint_failure(
                        ep_url, generation=ctx_gen, reason='目录刷新失败，旧值待核', **ctx_scope_kwargs,
                    )
                except Exception:
                    pass
            raise HTTPException(status_code=400, detail=str(exc)) from None
        finally:
            if fetch is not None:
                state.model_catalog.finish(fetch)
        if not result.get('simulated') and ctx_scope_kwargs is not None:
            try:
                state.ctx_store.record_endpoint_models(
                    ep_url,
                    filtered_meta,
                    generation=ctx_gen,
                    complete=not bool(res.get('truncated') or res.get('incomplete')),
                    **ctx_scope_kwargs,
                )
            except Exception:
                pass
        result.update(count=len(result['models']),attempts=result.get('attempts',0),inference=0)
        return JSONResponse(result, headers={'Cache-Control': 'no-store'})

    @api.post('/api/fingerprint/version-audit')
    async def post_version_audit(request: Request, payload: dict[str, Any]):
        guard_fingerprint(request)
        import audit_sessions as sessions
        try:
            result = await asyncio.to_thread(sessions.manage, sessions.path_for(state.model_identifier),
                                             payload.get('action'), payload.get('session', ''))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        return JSONResponse(result, headers={'Cache-Control': 'no-store'})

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
        state._invalidate_service_plans('reference_changed', '参考库已更新，原授权已失效')
        return JSONResponse({**res, 'overview': state.build_fingerprint_payload()}, headers={'Cache-Control': 'no-store'})

    @api.post('/api/fingerprint/bank/rollback')
    async def post_fingerprint_bank_rollback(request: Request):
        guard_fingerprint(request)
        try:
            res = state.model_identifier.rollback_dubias_bank()
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        state._invalidate_service_plans('reference_changed', '参考库已回退，原授权已失效')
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

    @api.get('/api/fingerprint/profiles')
    async def get_fingerprint_profiles(model: str = '', protocol: str = 'openai', mode: str = 'http',
                                       providerId: str = '', catalogId: str = ''):
        ov_path = state._profile_overrides_path()
        data = state.MP.list_profiles(overrides_path=ov_path)
        if model.strip():
            try:
                ep_meta = state.model_catalog.recommendation(
                    model.strip(), protocol or 'openai', mode or 'http',
                    live=state.use_live_host and not state.is_capture,
                    provider_id=providerId, catalog_id=catalogId)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from None
            data['recommendation'] = state.MP.recommend_suite(
                model.strip(),
                protocol=protocol or 'openai',
                mode=mode or 'http',
                include_multimodal=mode != 'cli',
                overrides_path=ov_path,
                endpoint_metadata=ep_meta,
            )
        return JSONResponse(data, headers={'Cache-Control': 'no-store'})

    @api.post('/api/fingerprint/profiles/override')
    async def post_fingerprint_profile_override(request: Request, payload: dict[str, Any]):
        guard_fingerprint(request)
        p = payload or {}
        pid = str(p.get('profileId') or '').strip()
        try:
            saved = state.MP.save_user_override(
                pid,
                p,
                overrides_path=state._profile_overrides_path(),
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        state._invalidate_service_plans('profile_changed', '模型能力画像覆盖已修改，原授权已失效')
        overview = state.build_fingerprint_payload()
        return JSONResponse({'override': saved, 'overview': overview}, headers={'Cache-Control': 'no-store'})

    @api.post('/api/fingerprint/specific')
    async def post_fingerprint_specific(request: Request, payload: dict[str, Any]):
        guard_fingerprint(request)
        try:
            resolved = provider_presets.resolve(payload, live=state.use_live_host and not state.is_capture)
            res = await asyncio.to_thread(state.run_specific_verification, resolved)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return JSONResponse(res, headers={'Cache-Control': 'no-store'})

    @api.post('/api/fingerprint/specific/snapshot')
    async def post_fingerprint_specific_snapshot(request: Request, payload: dict[str, Any]):
        guard_fingerprint(request)
        p = payload or {}
        run_id = str(p.get('runId') or '').strip()
        if not run_id:
            raise HTTPException(status_code=422, detail='runId required')
        try:
            res = state.save_specific_snapshot(
                run_id,
                group_id=str(p.get('groupId') or '').strip(),
                group_model_id=str(p.get('groupModelId') or '').strip(),
                channel=str(p.get('channel') or p.get('provider') or '').strip(),
            )
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        return JSONResponse(res, headers={'Cache-Control': 'no-store'})

    @api.post('/api/fingerprint/specific/pack')
    async def post_fingerprint_specific_pack(request: Request, payload: dict[str, Any] | None = None):
        guard_fingerprint(request)
        try:
            res = await asyncio.to_thread(state.export_desktop_specific_pack, payload or {})
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        return JSONResponse(res, headers={'Cache-Control': 'no-store'})

    @api.post('/api/fingerprint/specific/pack/grade')
    async def post_fingerprint_specific_pack_grade(request: Request, payload: dict[str, Any]):
        guard_fingerprint(request)
        try:
            res = state.grade_desktop_specific_reply(payload or {})
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        return JSONResponse(res, headers={'Cache-Control': 'no-store'})

    @api.post('/api/fingerprint/specific/pack/destroy')
    async def post_fingerprint_specific_pack_destroy(request: Request):
        guard_fingerprint(request)
        res = await asyncio.to_thread(state.destroy_desktop_specific_pack)
        return JSONResponse(res, headers={'Cache-Control': 'no-store'})

    @api.post('/api/fingerprint/specific/pack/open')
    async def post_fingerprint_specific_pack_open(request: Request):
        guard_fingerprint(request)
        try:
            res = state.open_desktop_specific_pack()
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f'无法打开目录：{exc}') from None
        return JSONResponse(res, headers={'Cache-Control': 'no-store'})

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

    @api.get('/api/installer/uninstall-info')
    async def get_installer_uninstall_info():
        result = await asyncio.to_thread(
            installer_support.uninstall_info, state.install_root, state.user_data_dir)
        if not (state.installed and state.use_live_host) and result['canUninstall']:
            result.update(canUninstall=False, reason='请从已安装的应用中执行卸载。')
        return JSONResponse(result, headers={'Cache-Control': 'no-store'})

    @api.post('/api/installer/uninstall')
    async def post_installer_uninstall(request: Request, payload: dict[str, Any]):
        if not (state.installed and state.use_live_host):
            raise HTTPException(403, '请从已安装的应用中执行卸载。')
        origin = request.headers.get('origin')
        if (request.headers.get('sec-fetch-site', 'same-origin') != 'same-origin'
                or (origin and origin != 'http://' + request.headers.get('host', ''))
                or request.headers.get('content-type', '').split(';')[0].strip() != 'application/json'):
            raise HTTPException(403, '只能从本机应用中确认卸载。')
        if set(payload) != {'removeData'} or type(payload['removeData']) is not bool:
            raise HTTPException(422, '请明确确认是否清除本地数据。')
        remove_data = payload['removeData']
        if state._probe_inflight or state._ident_inflight or state._specific_inflight:
            return JSONResponse({'ok': False, 'error': '请先结束正在运行的检测。'}, status_code=409)
        try:
            result = await asyncio.to_thread(
                installer_support.trigger_uninstall,
                state.install_root,
                state.user_data_dir,
                remove_data,
            )
        except ValueError as exc:
            return JSONResponse({'ok': False, 'error': str(exc)}, status_code=400)
        except RuntimeError as exc:
            return JSONResponse({'ok': False, 'error': str(exc)}, status_code=501)
        except OSError as exc:
            return JSONResponse({'ok': False, 'error': str(exc)}, status_code=500)
        threading.Timer(0.45, os._exit, args=(0,)).start()
        return JSONResponse(result)

    @api.get('/api/update/check')
    async def get_update_check(force: bool = False):
        if not state.allow_update_check:
            return JSONResponse(
                installer_support.offline_update_check_payload(),
                headers={'Cache-Control': 'no-store'},
            )
        result = await asyncio.to_thread(
            installer_support.check_for_updates,
            force=force,
            allow_network=True,
        )
        return JSONResponse(result, headers={'Cache-Control': 'no-store'})

    @api.post('/api/action/open-installer-release')
    async def post_open_installer_release(payload: dict[str, Any] | None = None):
        if not state.allow_update_check:
            return JSONResponse({
                'ok': False,
                'offline': True,
                'blocked': True,
                'reason': 'offline_mode',
                'error': '离线演示模式禁止自动打开外部发布页或下载地址；请切换到实时模式（--live）或安装版后再试。',
            }, status_code=403, headers={'Cache-Control': 'no-store'})
        requested_url = (payload or {}).get('url') if isinstance(payload, dict) else None
        if requested_url is not None:
            if not installer_support.is_allowed_release_url(str(requested_url)):
                return JSONResponse({
                    'ok': False,
                    'error': '仅允许打开当前项目 GitHub Releases 下载地址。',
                }, status_code=400)
            url = str(requested_url).strip()
        else:
            url = installer_support.release_page_url()
        try:
            await asyncio.to_thread(installer_support.open_release_page, url)
        except ValueError as exc:
            return JSONResponse({'ok': False, 'error': str(exc)}, status_code=400)
        except Exception as exc:
            return JSONResponse({
                'ok': False,
                'error': f'无法自动打开浏览器：{exc}',
                'url': url,
                'downloadUrl': url if requested_url else '/api/installer/download',
            }, status_code=502)
        return JSONResponse({'ok': True, 'url': url})

    @api.post('/api/action/open-data')
    async def post_open_data():
        try:
            directory = state.user_data_dir
            directory.mkdir(parents=True, exist_ok=True)
            os.startfile(str(directory))
            return JSONResponse({'ok': True, 'path': str(directory)})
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
