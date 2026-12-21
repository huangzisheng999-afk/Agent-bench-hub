"""L0 passive model fingerprint & rolling baseline engine for AgentBench.

Pure Python standard library, zero network calls.
Aggregates local read-only observations across all 13 Bench adapters,
tracks declared-vs-observed model identity, builds per-(agent, provider, model)
behavioral baselines inside isolated AGENT_BENCH_HOME storage, and pairs each
observed agent/session with L0 degradation evaluation.
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import re
import threading
import time
from typing import Any

import presentation as PR

from degradation_detector import (
    CusumDetector,
    PageHinkleyDetector,
    _median,
    _num,
    _std,
    evaluate_session_degradation,
)


def _norm_model(name: Any) -> str:
    raw = str(name or '').strip()
    if not raw or raw in ('—', '未配置', '未获取'):
        return ''
    return raw


def _profile_digest(fields: dict[str, Any]) -> str:
    payload = json.dumps(fields, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()[:10]


def _models_match(declared: str, observed: str) -> bool:
    if not declared or not observed:
        return True
    a, b = declared.lower().strip(), observed.lower().strip()
    if a == b:
        return True
    # Normalize common provider prefixes (e.g. "openai/gpt-6" vs "gpt-6")
    a_tail = a.split('/')[-1].split(':')[-1]
    b_tail = b.split('/')[-1].split(':')[-1]
    return a_tail == b_tail


class PassiveFingerprintEngine:
    """Thread-safe L0 passive fingerprint observer + isolated baseline store."""

    def __init__(self, store_path: Path | None = None, *, is_demo: bool = False):
        self._lock = threading.RLock()
        self.store_path = store_path
        self.is_demo = bool(is_demo)
        self._history: dict[str, dict[str, Any]] = {}
        self._l1_baselines: dict[str, dict[str, Any]] = {}
        self._l1_runs: list[dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        if not self.store_path or not self.store_path.is_file():
            return
        try:
            data = json.loads(self.store_path.read_text(encoding='utf-8'))
            if isinstance(data, dict):
                self._history = dict(data.get('passiveBaselines') or {})
                self._l1_baselines = dict(data.get('probeBaselines') or {})
                self._l1_runs = list(data.get('probeRuns') or [])[-40:]
        except (OSError, ValueError, TypeError):
            pass

    def _save(self) -> None:
        if not self.store_path:
            return
        try:
            self.store_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                'version': 1,
                'updatedAt': time.strftime('%Y-%m-%dT%H:%M:%S'),
                'passiveBaselines': self._history,
                'probeBaselines': self._l1_baselines,
                'probeRuns': self._l1_runs[-40:],
            }
            tmp = self.store_path.with_suffix('.tmp')
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            tmp.replace(self.store_path)
        except OSError:
            pass

    def record_probe_run(self, result: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._l1_runs.insert(0, result)
            del self._l1_runs[40:]
            self._save()
            return result

    def set_probe_baseline(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            target = next((r for r in self._l1_runs if r.get('id') == run_id), None)
            if (not target or target.get('transportFailures') or target.get('timeoutCount')
                    or target.get('budgetAudit', {}).get('over')
                    or not target.get('items') or None in target['items'].values()):
                return None
            key = str(target.get('targetKey') or 'default')
            snap = {
                'key': key,
                'runId': run_id,
                'savedAt': time.strftime('%Y-%m-%d %H:%M:%S'),
                'mode': target.get('mode'),
                'targetLabel': target.get('targetLabel'),
                'model': target.get('declaredModel'),
                'fingerprintId': target.get('fingerprintId'),
                'tokenizerVector': target.get('tokenizerVector') or [],
                'tokenDistribution': target.get('tokenDistribution') or {},
                'overallScore': target.get('overallScore'),
                'capabilityScore': target.get('capabilityScore'),
                'ttftMs': target.get('ttftMs'),
                'tps': target.get('tps'),
            }
            snap.update({field: target.get(field) for field in ('seed', 'version', 'suite', 'items', 'simulated', 'tokenCounts')})
            self._l1_baselines[key + ':' + target['suite']] = snap
            self._save()
            return snap

    def get_probe_baseline(self, target_key: str) -> dict[str, Any] | None:
        with self._lock:
            snap = self._l1_baselines.get(target_key)
            return dict(snap) if isinstance(snap, dict) else None

    def list_probe_runs(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._l1_runs]

    def list_probe_baselines(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(v) for v in self._l1_baselines.values()]

    def seed_demo_data(self, demo_runs: list[dict[str, Any]], demo_baseline_id: str | None = None) -> None:
        with self._lock:
            if not self._l1_runs:
                self._l1_runs = list(demo_runs)
            if demo_baseline_id and not self._l1_baselines:
                self.set_probe_baseline(demo_baseline_id)

    def _get_passive_baseline(self, key: str) -> dict[str, Any]:
        with self._lock:
            entry = self._history.get(key)
            return dict(entry) if isinstance(entry, dict) else {}

    def _update_passive_baseline(
        self,
        key: str,
        sessions: list[dict[str, Any]],
        models_seen: list[str],
        *,
        allow_quality_metrics: bool = True,
    ) -> dict[str, Any]:
        """Incrementally ingest deduplicated per-session observations and persist on change."""
        with self._lock:
            entry = self._history.get(key) or {
                'tpsSamples': [],
                'cacheSamples': [],
                'outSamples': [],
                'modelsSeen': [],
                'samples': 0,
                'ingestedSessions': {},
            }
            watermarks: dict[str, dict[str, Any]] = dict(entry.get('ingestedSessions') or {})
            new_tps: list[float] = []
            new_cache: list[float] = []
            new_out: list[float] = []
            changed = False

            for s in sessions:
                sid = str(s.get('session_id') or s.get('id') or '').strip()
                if not sid:
                    continue
                wm = dict(watermarks.get(sid) or {})
                wm_dirty = False

                # Deduplicate speed_series points by timestamp so repeated polls never re-append
                last_speed_ts = _num(wm.get('lastSpeedTs'))
                raw_series = s.get('speed_series') or []
                added_from_series = False
                for pt in raw_series:
                    if isinstance(pt, (list, tuple)) and len(pt) == 2:
                        pt_ts = _num(pt[0])
                        val = _num(pt[1])
                        if pt_ts is None or val is None or val <= 0:
                            continue
                        if last_speed_ts is None or pt_ts > last_speed_ts + 1e-6:
                            new_tps.append(val)
                            last_speed_ts = pt_ts
                            added_from_series = True
                if added_from_series and last_speed_ts is not None:
                    wm['lastSpeedTs'] = round(last_speed_ts, 3)
                    wm_dirty = True
                elif not raw_series:
                    ev_ts = _num(s.get('last_event_at'))
                    last_ev_ts = _num(wm.get('lastEventAt'))
                    sp = _num(s.get('model_last_tps')) or _num(s.get('model_tps')) or _num(s.get('output_tps'))
                    if sp is not None and sp > 0 and (ev_ts is not None and (last_ev_ts is None or ev_ts > last_ev_ts + 1e-6)):
                        new_tps.append(sp)
                        wm['lastEventAt'] = round(ev_ts, 3)
                        wm_dirty = True

                # Only ingest cache & output/turn when the session advances to a new turn
                # and is not currently flagged as degraded/mismatched.
                if allow_quality_metrics:
                    tr = int(s.get('turns') or 0)
                    prev_turns = int(wm.get('lastTurns') or 0)
                    if tr > prev_turns:
                        inp = int(s.get('input_tokens') or 0)
                        cac = int(s.get('cached_tokens') or 0)
                        if inp >= 1000 and s.get('cached_tokens') is not None and 0 <= cac <= inp:
                            new_cache.append(cac / inp)
                        out_t = int(s.get('output_tokens') or 0)
                        if out_t > 0:
                            new_out.append(out_t / tr)
                        wm['lastTurns'] = tr
                        wm_dirty = True

                if wm_dirty:
                    wm['updatedAt'] = round(time.time(), 1)
                    watermarks[sid] = wm
                    changed = True

            if len(watermarks) > 40:
                ordered_wm = sorted(watermarks.items(), key=lambda kv: float(kv[1].get('updatedAt') or 0.0), reverse=True)
                watermarks = dict(ordered_wm[:40])

            if new_tps:
                merged = (entry.get('tpsSamples') or []) + new_tps[-12:]
                entry['tpsSamples'] = [round(v, 2) for v in merged[-60:]]
                changed = True
            if new_cache:
                merged_c = (entry.get('cacheSamples') or []) + new_cache[-8:]
                entry['cacheSamples'] = [round(v, 4) for v in merged_c[-40:]]
                changed = True
            if new_out:
                merged_o = (entry.get('outSamples') or []) + new_out[-8:]
                entry['outSamples'] = [round(v, 1) for v in merged_o[-40:]]
                changed = True

            prev_seen = list(entry.get('modelsSeen') or [])
            seen_set = list(dict.fromkeys(prev_seen + [m for m in models_seen if m]))[-8:]
            if seen_set != prev_seen:
                entry['modelsSeen'] = seen_set
                changed = True

            entry['ingestedSessions'] = watermarks
            entry['samples'] = max(int(entry.get('samples') or 0), len(entry['tpsSamples']))

            tps_list = entry['tpsSamples']
            med_tps = _median(tps_list)
            mean_tps = (sum(tps_list) / len(tps_list)) if tps_list else None
            std_tps = _std(tps_list, mean_tps) if (tps_list and mean_tps is not None) else None
            med_cache = _median(entry['cacheSamples'])
            med_out = _median(entry['outSamples'])
            entry['tpsMedian'] = round(med_tps, 2) if med_tps is not None else None
            entry['tpsStd'] = round(std_tps, 2) if std_tps is not None else None
            entry['cacheHitRate'] = round(med_cache, 4) if med_cache is not None else None
            entry['outputPerTurn'] = round(med_out, 1) if med_out is not None else None
            self._history[key] = entry
            if changed:
                self._save()
            return dict(entry)

    def evaluate_session(
        self,
        session: dict[str, Any] | None,
        *,
        models_cards: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        if not isinstance(session, dict):
            return evaluate_session_degradation(None, is_demo=self.is_demo)
        agent = str(session.get('agent') or '')
        card = next((c for c in (models_cards or []) if c.get('agent') == agent), None)
        cfg_default = _norm_model((card or {}).get('defaultModel'))
        req_model = _norm_model(session.get('declared_model') or session.get('request_model'))
        provider = str((session.get('live_params') or {}).get('provider') or (card or {}).get('provider') or 'local')
        obs_model = _norm_model(session.get('model'))
        key = f'{agent}:{provider}:{obs_model or req_model or cfg_default or "unknown"}'
        with self._lock:
            baseline = dict(self._history.get(key) or {})
        result = evaluate_session_degradation(
            session,
            baseline=baseline if baseline else None,
            declared_model=req_model or None,
            config_default_model=cfg_default or None,
            is_demo=self.is_demo,
        )
        result['fingerprintKey'] = key
        result['declaredModel'] = req_model or obs_model or '未指定'
        result['observedModel'] = obs_model or '未上报'
        result['identityMatched'] = _models_match(req_model, obs_model) if req_model and obs_model else None
        return result

    def build_overview(
        self,
        live_snapshot: dict[str, Any],
        models_payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Build complete L0 + L1 view payload for the Model Fingerprint page."""
        agents_sessions = [a for a in (live_snapshot.get('agents') or []) if isinstance(a, dict)]
        cards = [c for c in (models_payload.get('cards') or []) if isinstance(c, dict)]

        by_agent: dict[str, list[dict[str, Any]]] = {}
        for sess in agents_sessions:
            key = str(sess.get('agent') or '')
            if key:
                by_agent.setdefault(key, []).append(sess)

        rows: list[dict[str, Any]] = []
        alert_count = 0
        watch_count = 0
        mismatch_count = 0
        observed_count = 0

        for card in cards:
            agent = str(card.get('agent') or '')
            has_explicit_channel = ('hasDesktop' in card) or ('hasCli' in card)
            is_installed = bool(card.get('installed')) if 'installed' in card else True
            if not is_installed:
                continue
            if has_explicit_channel:
                has_desktop = bool(card.get('hasDesktop'))
                has_cli = bool(card.get('hasCli'))
                if not (has_desktop or has_cli):
                    continue
                channels: list[str] = []
                if has_desktop:
                    channels.append('desktop')
                if has_cli:
                    channels.append('cli')
            else:
                kind_low = str(card.get('kind') or 'CLI').lower()
                has_desktop = ('desktop' in kind_low) or ('桌面' in kind_low)
                has_cli = ('cli' in kind_low) or not has_desktop
                channels = []
                if has_desktop:
                    channels.append('desktop')
                if has_cli:
                    channels.append('cli')

            sessions = by_agent.get(agent) or []
            sessions.sort(key=lambda s: (bool(s.get('running')), float(s.get('last_event_at') or 0)), reverse=True)
            primary = sessions[0] if sessions else None

            declared = _norm_model(card.get('defaultModel')) or _norm_model(card.get('activeModel'))
            session_req = _norm_model((primary or {}).get('declared_model') or (primary or {}).get('request_model'))
            observed_models = list(dict.fromkeys(_norm_model(s.get('model')) for s in sessions if _norm_model(s.get('model'))))
            observed = _norm_model((primary or {}).get('model'))
            provider = str(
                ((primary or {}).get('live_params') or {}).get('provider')
                or card.get('provider')
                or '未配置'
            )
            protocol = str(
                ((primary or {}).get('live_params') or {}).get('protocol')
                or card.get('protocol')
                or '未配置'
            )
            effort = str((primary or {}).get('effort') or card.get('reasoningEffort') or '未配置')
            ctx_window = (primary or {}).get('context_window') or card.get('contextWindow')

            same_model_sessions = [
                s for s in sessions
                if not observed or not _norm_model(s.get('model')) or _models_match(observed, _norm_model(s.get('model')))
            ]

            bkey = f'{agent}:{provider}:{observed or declared or "unknown"}'
            prev_baseline = self._get_passive_baseline(bkey)

            # Identity consistency determination
            if not declared and not observed:
                identity_state = 'unconfigured'
                identity_label = '未配置'
            elif not observed or not session_req:
                identity_state, identity_label = 'unknown', '未核对'
            elif session_req and observed and not _models_match(session_req, observed):
                identity_state = 'mismatch'
                identity_label = '标识不同'
                mismatch_count += 1
            elif len(observed_models) >= 2 and len({m.lower() for m in observed_models}) >= 2:
                identity_state = 'multi'
                identity_label = f'多模型 ({len(observed_models)})'
            elif declared and observed and not _models_match(declared, observed):
                identity_state = 'override'
                identity_label = '会话指定'
            else:
                identity_state = 'matched'
                identity_label = '标识相同'

            # Evaluate primary session against the PRIOR baseline BEFORE ingesting new samples
            # so a degraded session never washes out its own comparison.
            deg = evaluate_session_degradation(
                primary,
                baseline=prev_baseline if prev_baseline.get('samples') else None,
                declared_model=session_req or None,
                config_default_model=declared or None,
                is_demo=self.is_demo,
            ) if primary else {
                'riskLevel': 'insufficient',
                'riskScore': 0,
                'label': '未运行' if not card.get('runtimeActive') else '样本不足',
                'summary': '暂无活跃会话日志' if not card.get('runtimeActive') else '等待会话数据积累',
                'signals': [],
                'evidence': [],
                'confounders': [],
                'drift': {'method': 'Page-Hinkley', 'status': 'insufficient', 'samples': 0},
                'cusum': {'method': 'CUSUM', 'status': 'insufficient', 'samples': 0},
                'metrics': {},
            }

            if identity_state != 'mismatch':
                baseline = self._update_passive_baseline(
                    bkey,
                    same_model_sessions,
                    observed_models,
                    allow_quality_metrics=(deg['riskLevel'] != 'degraded'),
                )
            else:
                baseline = prev_baseline

            if primary:
                observed_count += 1
            if deg['riskLevel'] == 'degraded':
                alert_count += 1
            elif deg['riskLevel'] == 'watch':
                watch_count += 1

            # Cross-session longitudinal drift on baseline TPS buffer
            hist_tps = baseline.get('tpsSamples') or []
            ph_hist = PageHinkleyDetector(delta=0.06, threshold=0.45, min_samples=6, direction='down').evaluate(hist_tps)
            cusum_hist = CusumDetector(slack=0.5, threshold=3.5, min_samples=5).evaluate(hist_tps)

            fp_digest = _profile_digest({
                'agent': agent,
                'provider': provider,
                'protocol': protocol,
                'model': observed or declared,
                'window': ctx_window,
            }) if (observed or declared) else '—'

            base_row = {
                'agent': agent,
                'name': card.get('name') or agent,
                'installed': is_installed,
                'hasDesktop': has_desktop,
                'hasCli': has_cli,
                'runtimeActive': bool(card.get('runtimeActive')),
                'sessionCount': len(sessions),
                'primarySessionId': (primary or {}).get('session_id') or '',
                'primaryTitle': (primary or {}).get('title') or '',
                'declaredModel': session_req or (observed if primary else '') or '未指定',
                'observedModel': observed or '未上报',
                'observedModels': observed_models,
                'provider': provider,
                'protocol': protocol,
                'effort': effort,
                'contextWindow': ctx_window,
                'identityState': identity_state,
                'identityLabel': identity_label,
                'fingerprintDigest': fp_digest,
                'tps': deg['metrics'].get('tps') if deg.get('metrics') else card.get('liveTps'),
                'tpsMedian': baseline.get('tpsMedian'),
                'cacheHitRate': (
                    deg['metrics'].get('lastCacheHitRate')
                    if (deg.get('metrics') and deg['metrics'].get('lastCacheHitRate') is not None)
                    else (deg['metrics'].get('cacheHitRate') if deg.get('metrics') else baseline.get('cacheHitRate'))
                ),
                'lastCacheHitRate': deg['metrics'].get('lastCacheHitRate') if deg.get('metrics') else None,
                'avgCacheHitRate': deg['metrics'].get('avgCacheHitRate') if deg.get('metrics') else baseline.get('cacheHitRate'),
                'outputPerTurn': deg['metrics'].get('outputPerTurn') if deg.get('metrics') else baseline.get('outputPerTurn'),
                'riskLevel': deg['riskLevel'],
                'riskScore': deg['riskScore'],
                'riskLabel': deg['label'],
                'summary': deg['summary'],
                'signals': deg['signals'],
                'evidence': deg['evidence'],
                'confounders': deg['confounders'],
                'drift': ph_hist if ph_hist['samples'] >= deg['drift'].get('samples', 0) else deg['drift'],
                'cusum': cusum_hist if cusum_hist['samples'] >= deg['cusum'].get('samples', 0) else deg['cusum'],
            }
            for channel in channels:
                raw_card_name = str(card.get('name') or '').strip()
                if channel == 'desktop':
                    ch_name = (
                        card.get('desktopName')
                        or (re.sub(r'\s+cli$', '', raw_card_name, flags=re.IGNORECASE).strip() if raw_card_name else '')
                        or PR.agent_channel_name(agent, 'desktop')
                    )
                else:
                    ch_name = (
                        card.get('cliName')
                        or (PR.agent_channel_name(agent, 'cli') if agent in ('claude', 'gemini') else '')
                        or raw_card_name
                        or PR.agent_channel_name(agent, 'cli')
                    )
                if channel == 'desktop' and 'desktopRuntimeActive' in card:
                    ch_active = bool(card.get('desktopRuntimeActive'))
                elif channel == 'cli' and 'cliRuntimeActive' in card:
                    ch_active = bool(card.get('cliRuntimeActive'))
                else:
                    ch_active = bool(base_row['runtimeActive'])
                rows.append({
                    **base_row,
                    'name': ch_name,
                    'channel': channel,
                    'rowKey': f'{agent}:{channel}',
                    'kind': '桌面端' if channel == 'desktop' else 'CLI',
                    'hasDesktop': channel == 'desktop',
                    'hasCli': channel == 'cli',
                    'runtimeActive': ch_active,
                })

        # Sort: alerts & mismatches first, then active observed, then alphabetical, desktop before CLI
        order_rank = {'degraded': 0, 'watch': 1, 'normal': 2, 'insufficient': 3}
        channel_rank = {'desktop': 0, 'cli': 1}
        rows.sort(key=lambda r: (
            0 if r['identityState'] == 'mismatch' else 1,
            order_rank.get(r['riskLevel'], 4),
            0 if r['runtimeActive'] else 1,
            r['name'].lower(),
            channel_rank.get(r.get('channel'), 2),
        ))

        probe_runs = self.list_probe_runs()
        probe_baselines = self.list_probe_baselines()

        return {
            'summary': {
                'totalAgents': len(rows),
                'observedSessions': observed_count,
                'degradedCount': alert_count,
                'watchCount': watch_count,
                'mismatchCount': mismatch_count,
                'probeRuns': len(probe_runs),
                'probeBaselines': len(probe_baselines),
            },
            'rows': rows,
            'probeRuns': probe_runs,
            'probeBaselines': probe_baselines,
            'isDemo': self.is_demo,
        }
