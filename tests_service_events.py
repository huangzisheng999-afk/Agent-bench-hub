"""Contract tests for B02 local monitor event association (MonitorEventRef / bench-event-ref-1)."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta
import json
import re
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

import backend_server as BS
import fingerprint_evidence as E
import provider_presets as providers

BASE = '/api/fingerprint/service/'
HEAD = {'X-Bench-Fingerprint': '1'}

REQUIRED_EVENT_KEYS = {
    'schema',
    'eventId',
    'agentKey',
    'channelHint',
    'sessionRef',
    'observedAt',
    'issuedAt',
    'expiresAt',
    'ttlSeconds',
    'observedModel',
    'declaredModel',
    'sourceType',
    'anomalyKinds',
    'clues',
}

ALLOWED_CLUE_KEYS = {
    'providerHint',
    'protocolHint',
    'effortHint',
    'riskLevel',
    'riskScore',
    'contextWindowSource',
    'activeInstanceCount',
}

ALLOWED_ANOMALY_KINDS = {
    'identity_mismatch',
    'degraded_risk',
    'watch_risk',
    'drift_down',
    'cusum_up',
    'context_high',
    'tool_errors',
    'model_errors',
    'stalled',
    'loop_suspected',
}


def _post(client, op, data=None, *, status=200):
    resp = client.post(BASE + op, json=data or {}, headers=HEAD)
    assert resp.status_code == status, resp.text[:300]
    if status == 200:
        assert resp.headers['cache-control'] == 'no-store'
    return resp.json()


class _MutableLiveService:
    def __init__(self, snapshot):
        self._snapshot = snapshot

    def snapshot(self):
        return deepcopy(self._snapshot)

    def start(self):
        pass

    def stop(self):
        pass

    def refresh_once(self):
        pass


def _make_state(tmp_path, monkeypatch, live_snap, models_map, icons_map):
    monkeypatch.setattr(providers, 'STORE_PATH', tmp_path / 'providers.json')
    monkeypatch.setenv('AGENT_BENCH_HOME', str(tmp_path / 'home'))
    state = BS.BenchBackendState(
        use_live_host=False,
        is_capture=True,
        auto_weather=False,
        allow_geo_sync=False,
    )
    state.live_service = _MutableLiveService(live_snap)
    state.models = deepcopy(models_map)
    state.icons.entries = {
        k: {'desktopLogo': None, 'cliLogo': None, **v}
        for k, v in deepcopy(icons_map).items()
    }
    return state


def _base_session(
    *,
    agent='codex',
    sid='sess-alpha-01',
    model='gemini-4-flash-fallback',
    declared='gemini-4-pro',
    channel=None,
    title='普通标题',
    cwd='.',
    last_error='',
    tool_errors=0,
    api_errors=0,
    repeat_calls=0,
    context_ratio=0.35,
    last_event_at=None,
):
    now = time.time() if last_event_at is None else last_event_at
    row = {
        'id': f'{agent}:{sid}',
        'agent': agent,
        'session_id': sid,
        'model': model,
        'declared_model': declared,
        'effort': 'high',
        'context_window': 200000,
        'context_window_source': 'log',
        'context_ratio': context_ratio,
        'last_input_tokens': int(200000 * context_ratio),
        'running': True,
        'status': 'running',
        'title': title,
        'cwd': cwd,
        'path': cwd + '/rollout.jsonl',
        'last_event_at': now - 5,
        'turns': 6,
        'tool_calls': 12,
        'tool_errors': tool_errors,
        'tool_failures': tool_errors,
        'api_errors': api_errors,
        'repeat_calls': repeat_calls,
        'last_error': last_error,
        'live_params': {
            'provider': 'relay-alpha',
            'protocol': 'openai',
        },
        'speed_series': [[now - 60 + i * 5, v] for i, v in enumerate([95, 92, 90, 72, 52, 41, 35, 30])],
    }
    if channel is not None:
        row['channel'] = channel
    return row


def test_event_issue_and_resolve_active_schema_and_http_never_autobound(tmp_path, monkeypatch):
    # Pre-populate saved HTTP providers with an activeId to verify HTTP never auto-picks.
    providers.reset_memory_store()
    p1 = providers.custom_settings(
        {'action': 'save', 'name': 'Relay A', 'endpoint': 'http://127.0.0.1:18081/v1', 'apiKey': 'sk-local-demo-111'},
        live=False,
    )['profile']
    p2 = providers.custom_settings(
        {'action': 'save', 'name': 'Relay B', 'endpoint': 'http://127.0.0.1:18082/v1', 'apiKey': 'sk-local-demo-222'},
        live=False,
    )['profile']
    providers.custom_settings({'action': 'select', 'id': p1['id']}, live=False)

    sess = _base_session(
        agent='codex',
        sid='codex-sess-001',
        declared='gemini-4-pro',
        model='gemini-4-flash-fallback',
        tool_errors=2,
        context_ratio=0.86,
    )
    live_snap = {
        'generated_at': time.time(),
        'sources': [{'key': 'codex', 'running': True, 'runtime_channel': 'cli', 'cli_running': True}],
        'agents': [sess],
        'events': [],
        'totals': {},
    }
    models_map = {'codex': {'agent': 'codex', 'default_model': 'gemini-4-pro', 'provider': 'relay-alpha', 'protocol': 'openai'}}
    icons_map = {'codex': {'desktop': False, 'cli': True}}

    state = _make_state(tmp_path, monkeypatch, live_snap, models_map, icons_map)
    try:
        with TestClient(BS.create_app(state)) as client:
            issued = _post(client, 'event', {
                'action': 'issue',
                'sourceType': 'monitor_health',
                'agentKey': 'codex',
                'channelHint': 'cli',
                'rawSessionKey': 'codex-sess-001',
            })
            ref = issued['eventRef']
            res = issued['resolution']

            assert set(ref.keys()) == REQUIRED_EVENT_KEYS
            assert ref['schema'] == 'bench-event-ref-1'
            assert re.fullmatch(r'evt-[a-f0-9]{24}', ref['eventId'])
            assert ref['agentKey'] == 'codex'
            assert ref['channelHint'] == 'cli'
            assert re.fullmatch(r'sref-[a-f0-9]{24}', ref['sessionRef'])
            assert 'codex-sess-001' not in json.dumps(issued, ensure_ascii=False)
            assert ref['ttlSeconds'] == 1800
            issued_dt = datetime.fromisoformat(ref['issuedAt'])
            expires_dt = datetime.fromisoformat(ref['expiresAt'])
            assert int(round((expires_dt - issued_dt).total_seconds())) == 1800
            assert datetime.fromisoformat(ref['observedAt']).tzinfo is not None
            assert ref['declaredModel'] == 'gemini-4-pro'
            assert ref['observedModel'] == 'gemini-4-flash-fallback'
            assert ref['sourceType'] == 'monitor_health'
            assert set(ref['anomalyKinds']) <= ALLOWED_ANOMALY_KINDS
            assert 'identity_mismatch' in ref['anomalyKinds']
            assert 'tool_errors' in ref['anomalyKinds']
            assert 'context_high' in ref['anomalyKinds']
            assert len(ref['anomalyKinds']) == len(set(ref['anomalyKinds']))
            assert set(ref['clues'].keys()) == ALLOWED_CLUE_KEYS
            assert ref['clues']['protocolHint'] == 'openai'
            assert ref['clues']['effortHint'] == 'high'
            assert ref['clues']['activeInstanceCount'] >= 1

            # Verify resolution matches active status & HTTP candidate contract
            resolved = _post(client, 'event', {'action': 'resolve', 'eventId': ref['eventId']})
            assert resolved['status'] == 'active'
            assert resolved['eventRef'] == ref
            assert set(resolved['summary'].keys()) == {'observed', 'baselineOrigin', 'missingEvidence'}
            assert isinstance(resolved['summary']['missingEvidence'], list) and resolved['summary']['missingEvidence']
            assert len(resolved['instances']) == 1
            assert resolved['instances'][0]['rowKey'] == 'codex:cli'
            assert resolved['instances'][0]['sessionRef'] == ref['sessionRef']

            http_cands = [c for c in resolved['channelCandidates'] if c['mode'] == 'http']
            assert len(http_cands) == 1
            hc = http_cands[0]
            assert hc['providerId'] is None
            assert hc['requiresExplicitPick'] is True
            assert hc['sameOriginProven'] is False
            assert hc['supported'] is True
            saved_ids = {sp['id'] for sp in hc['savedProviders']}
            assert {p1['id'], p2['id']} <= saved_ids
            # No raw URLs or API keys in savedProviders
            serialized = json.dumps(resolved, ensure_ascii=False)
            assert '18081' not in serialized and '18082' not in serialized
            assert 'sk-local-demo' not in serialized

            # EventRef must NEVER be persisted to service-audit.sqlite3
            db_path = E.store_path(state.model_identifier)
            if db_path.exists():
                assert ref['eventId'].encode() not in db_path.read_bytes()
    finally:
        providers.reset_memory_store()
        state.stop()


def test_event_redaction_redline_zero_sensitive_hits(tmp_path, monkeypatch):
    # Construct Windows user path & secrets dynamically so static repo checks stay clean
    win_secret_path = 'C:' + '\\' + 'Us' + 'ers\\secret\\private-repo'
    secret_key = 'sk-test'
    long_secret = 'sk-' + 'proj-' + 'alpha1234567890'
    private_title = '我的机密工资与源码分析提示词'
    raw_error = f'Traceback: Authorization: Bearer {long_secret} at {win_secret_path} for ops@corp.example'
    email = 'alice.secret@corp.example'

    sess = _base_session(
        agent='codex',
        sid=f'sess-{secret_key}-{email}',
        declared=f'{secret_key}-model',
        model=win_secret_path,
        title=private_title,
        cwd=win_secret_path,
        last_error=raw_error,
        tool_errors=3,
        api_errors=2,
    )
    sess['effort'] = f'Bearer {long_secret}'
    sess['live_params'] = {
        'provider': email,
        'protocol': 'https://secret.internal/v1?token=abc',
        'endpoint': 'https://user:pass@secret.internal/v1',
    }
    sess['context_window_source'] = win_secret_path

    live_snap = {
        'generated_at': time.time(),
        'sources': [{'key': 'codex', 'running': True, 'runtime_channel': 'cli'}],
        'agents': [sess],
        'events': [{'seq': 1, 'kind': 'error', 'text': raw_error}],
        'totals': {},
    }
    models_map = {'codex': {'agent': 'codex', 'default_model': email, 'provider': secret_key}}
    icons_map = {'codex': {'desktop': False, 'cli': True}}

    state = _make_state(tmp_path, monkeypatch, live_snap, models_map, icons_map)
    try:
        with TestClient(BS.create_app(state)) as client:
            issued = _post(client, 'event', {
                'action': 'issue',
                'sourceType': 'session_drawer',
                'agentKey': 'codex',
                'channelHint': 'cli',
                'rawSessionKey': sess['session_id'],
            })
            ref = issued['eventRef']
            resolved = _post(client, 'event', {'action': 'resolve', 'eventId': ref['eventId']})

            assert ref['observedModel'] is None
            assert ref['declaredModel'] is None
            assert ref['clues']['providerHint'] is None
            assert ref['clues']['protocolHint'] is None
            assert ref['clues']['effortHint'] is None
            assert ref['clues']['contextWindowSource'] is None

            blob = json.dumps({'issued': issued, 'resolved': resolved}, ensure_ascii=False)
            for forbidden in (
                secret_key,
                long_secret,
                win_secret_path,
                'secret\\private-repo',
                private_title,
                'Traceback',
                'Bearer',
                email,
                'ops@corp.example',
                'secret.internal',
                sess['session_id'],
            ):
                assert forbidden not in blob, f'Sensitive sentinel leaked into event payload: {forbidden!r}'
    finally:
        state.stop()


def test_event_resolve_ambiguous_dual_channel_and_multi_session(tmp_path, monkeypatch):
    s1 = _base_session(agent='claude', sid='s-one', declared='claude-sonnet-4.6', model='claude-haiku-4')
    s2 = _base_session(agent='claude', sid='s-two', declared='claude-sonnet-4.6', model='claude-sonnet-4.6')
    live_snap = {
        'generated_at': time.time(),
        'sources': [{'key': 'claude', 'running': True, 'runtime_channel': 'both', 'desktop_running': True, 'cli_running': True}],
        'agents': [s1, s2],
        'events': [],
        'totals': {},
    }
    models_map = {'claude': {'agent': 'claude', 'default_model': 'claude-sonnet-4.6'}}
    icons_map = {'claude': {'desktop': True, 'cli': True}}

    state = _make_state(tmp_path, monkeypatch, live_snap, models_map, icons_map)
    try:
        with TestClient(BS.create_app(state)) as client:
            # 1) No rawSessionKey + unknown channel on dual-channel multi-session agent -> ambiguous
            issued = _post(client, 'event', {
                'action': 'issue',
                'sourceType': 'legacy_call',
                'agentKey': 'claude',
            })
            assert issued['eventRef']['sessionRef'] is None
            assert issued['eventRef']['channelHint'] == 'unknown'
            assert issued['resolution']['status'] == 'ambiguous'
            assert len(issued['resolution']['instances']) >= 2

            # 2) Even with a rawSessionKey, dual-channel with unknown channelHint -> ambiguous
            issued2 = _post(client, 'event', {
                'action': 'issue',
                'sourceType': 'passive_matrix',
                'agentKey': 'claude',
                'channelHint': 'unknown',
                'rawSessionKey': 's-one',
            })
            assert issued2['eventRef']['sessionRef'] is not None
            assert issued2['resolution']['status'] == 'ambiguous'
            # HTTP candidate still never pre-selected
            hc = next(c for c in issued2['resolution']['channelCandidates'] if c['mode'] == 'http')
            assert hc['providerId'] is None and hc['requiresExplicitPick'] is True and hc['sameOriginProven'] is False
    finally:
        state.stop()


def test_event_resolve_target_missing_preserves_summary_and_expired_on_ttl_or_restart(tmp_path, monkeypatch):
    sess = _base_session(agent='codex', sid='ephemeral-01', declared='gpt-6.3-astra', model='gpt-6.2-astra')
    live_snap = {
        'generated_at': time.time(),
        'sources': [{'key': 'codex', 'running': True, 'runtime_channel': 'cli'}],
        'agents': [sess],
        'events': [],
        'totals': {},
    }
    models_map = {'codex': {'agent': 'codex', 'default_model': 'gpt-6.3-astra'}}
    icons_map = {'codex': {'desktop': False, 'cli': True}}

    state = _make_state(tmp_path, monkeypatch, live_snap, models_map, icons_map)
    try:
        with TestClient(BS.create_app(state)) as client:
            issued = _post(client, 'event', {
                'action': 'issue',
                'sourceType': 'monitor_health',
                'agentKey': 'codex',
                'channelHint': 'cli',
                'rawSessionKey': 'ephemeral-01',
            })
            eid = issued['eventRef']['eventId']
            assert issued['resolution']['status'] == 'active'

            # Session ends within 30 minutes -> target_missing, preserving non-sensitive observed summary
            state.live_service._snapshot['agents'] = []
            state.live_service._snapshot['sources'] = [{'key': 'codex', 'running': False}]
            missing = _post(client, 'event', {'action': 'resolve', 'eventId': eid})
            assert missing['status'] == 'target_missing'
            assert missing['eventRef']['observedModel'] == 'gpt-6.2-astra'
            assert missing['eventRef']['declaredModel'] == 'gpt-6.3-astra'
            assert 'identity_mismatch' in missing['eventRef']['anomalyKinds']
            assert 'gpt-6.2-astra' in missing['summary']['observed']
            assert missing['instances'] == []

            # Simulate TTL expiry (beyond 1800s) -> expired
            with state._lock:
                ref_obj, _ = state._event_refs[eid]
                past = (datetime.now().astimezone() - timedelta(seconds=10)).isoformat(timespec='seconds')
                ref_obj = dict(ref_obj, expiresAt=past)
                state._event_refs[eid] = (ref_obj, time.monotonic() - 10)
            expired = _post(client, 'event', {'action': 'resolve', 'eventId': eid})
            assert expired['status'] == 'expired'
            assert expired['instances'] == []
            assert expired['eventRef']['eventId'] == eid

            # Simulate process restart (empty memory store / fresh boot nonce) -> expired
            fresh_issued = _post(client, 'event', {
                'action': 'issue',
                'sourceType': 'monitor_health',
                'agentKey': 'codex',
                'channelHint': 'cli',
            })
            fresh_eid = fresh_issued['eventRef']['eventId']
            with state._lock:
                state._event_refs.clear()
                state._event_boot_nonce = b'\x11' * 32
            after_restart = _post(client, 'event', {'action': 'resolve', 'eventId': fresh_eid})
            assert after_restart['status'] == 'expired'
            assert after_restart['eventRef'] is None
            assert after_restart['instances'] == []

            # Even if caller passes a fallbackEventRef with sensitive text after restart,
            # backend sanitizes it and still returns expired.
            win_bad = 'C:' + '\\' + 'Us' + 'ers\\secret\\leak.txt'
            fb_res = _post(client, 'event', {
                'action': 'resolve',
                'eventId': fresh_eid,
                'fallbackEventRef': {
                    **fresh_issued['eventRef'],
                    'observedModel': 'sk-test',
                    'declaredModel': win_bad,
                    'clues': {
                        **fresh_issued['eventRef']['clues'],
                        'providerHint': 'leak@corp.example',
                    },
                },
            })
            assert fb_res['status'] == 'expired'
            assert fb_res['eventRef']['observedModel'] is None
            assert fb_res['eventRef']['declaredModel'] is None
            assert fb_res['eventRef']['clues']['providerHint'] is None
            fb_blob = json.dumps(fb_res, ensure_ascii=False)
            assert 'sk-test' not in fb_blob and win_bad not in fb_blob and 'leak@corp.example' not in fb_blob
    finally:
        state.stop()


def test_event_memory_lru_cap_64_and_validation_fail_closed(tmp_path, monkeypatch):
    sess = _base_session(agent='codex', sid='lru-sess', declared='gpt-6.3-astra', model='gpt-6.3-astra')
    live_snap = {
        'generated_at': time.time(),
        'sources': [{'key': 'codex', 'running': True, 'runtime_channel': 'cli'}],
        'agents': [sess],
        'events': [],
        'totals': {},
    }
    models_map = {'codex': {'agent': 'codex', 'default_model': 'gpt-6.3-astra'}}
    icons_map = {'codex': {'desktop': False, 'cli': True}}

    state = _make_state(tmp_path, monkeypatch, live_snap, models_map, icons_map)
    try:
        with TestClient(BS.create_app(state)) as client:
            ids = []
            for _ in range(70):
                out = _post(client, 'event', {
                    'action': 'issue',
                    'sourceType': 'monitor_health',
                    'agentKey': 'codex',
                    'channelHint': 'cli',
                    'rawSessionKey': 'lru-sess',
                })
                ids.append(out['eventRef']['eventId'])

            with state._lock:
                assert len(state._event_refs) == 64
            # Oldest 6 evicted -> expired; newest 64 still active
            assert _post(client, 'event', {'action': 'resolve', 'eventId': ids[0]})['status'] == 'expired'
            assert _post(client, 'event', {'action': 'resolve', 'eventId': ids[-1]})['status'] == 'active'

            # Invalid requests fail closed with 422
            _post(client, 'event', {'action': 'delete'}, status=422)
            _post(client, 'event', {'action': 'issue', 'agentKey': '../bad/path'}, status=422)
            _post(client, 'event', {'action': 'issue', 'agentKey': 'codex', 'channelHint': 'mobile'}, status=422)
            _post(client, 'event', {'action': 'issue', 'agentKey': 'codex', 'sourceType': 'external'}, status=422)
            _post(client, 'event', {'action': 'issue', 'agentKey': 'codex', 'ttlSeconds': 99999}, status=422)
    finally:
        state.stop()
