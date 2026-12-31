"""Channel isolation, accounting and fault grading. Never touch the system vault or external hosts."""
from __future__ import annotations

import io
import json
from pathlib import Path
from socket import gaierror
from urllib.error import HTTPError, URLError

import pytest

import fingerprint_budget as B
import fingerprint_orchestrator as O
import fingerprint_verify as FV
import probe_runner as PB
import provider_presets as pp
from tests_service_execution import run, server
from tests_service_api import backend, HEAD, issue
from tests_service_foundations import owner, MODEL, LOCAL


@pytest.fixture
def saved(monkeypatch, tmp_path):
    vault = {}
    monkeypatch.setattr(pp, 'STORE_PATH', tmp_path / 'profiles.json')
    monkeypatch.setattr(pp, '_vault_write', lambda k, v: vault.__setitem__(k, v))
    monkeypatch.setattr(pp, '_vault_read', lambda k: vault.get(k, ''))
    monkeypatch.setattr(pp, '_vault_delete', lambda k: vault.pop(k, None))
    row = pp.custom_settings(dict(action='save', endpoint='https://one.invalid/v1', apiKey='fixture'), live=True)
    return row['activeId'], vault


@pytest.mark.parametrize('other', [
    'https://two.invalid/v1', 'https://one.invalid/vendor/v1', 'https://one.invalid:9443/v1',
    'http://one.invalid/v1', '8081',
])
def test_change_of_target_never_inherits_saved_credential(saved, other):
    pid, vault = saved
    with pytest.raises(ValueError, match='密钥'):
        pp.custom_settings(dict(id=pid, action='save', endpoint=other), live=True)
    assert pp.resolve(dict(providerId=pid), live=True)['endpoint'] == 'https://one.invalid/v1'
    assert vault == {pid: 'fixture'}


def test_rename_and_explicit_rotation(saved):
    pid, vault = saved
    pp.custom_settings(dict(id=pid, action='save', name='New', endpoint='https://one.invalid/v1/'), live=True)
    assert pp.resolve(dict(providerId=pid), live=True)['apiKey'] == 'fixture'
    r = pp.custom_settings(dict(id=pid, action='save', endpoint='https://two.invalid/v1', apiKey='new'), live=True)
    cfg = pp.resolve(dict(providerId=r['activeId']), live=True)
    assert cfg['apiKey'] == 'new' and cfg['endpoint'] == 'https://two.invalid/v1'
    assert 'new' not in Path(pp.STORE_PATH).read_text('utf8')


def test_mutation_failure_cannot_bind_new_key_to_old_site(saved, monkeypatch):
    pid, vault = saved
    def fail(*args, **kwargs):
        raise OSError('interrupted')
    monkeypatch.setattr(pp, '_save_store', fail)
    with pytest.raises(OSError):
        pp.custom_settings(dict(id=pid, action='save', endpoint='https://two.invalid/v1', apiKey='new'), live=True)
    assert pp.resolve(dict(providerId=pid), live=True)['apiKey'] == 'fixture'


def test_missing_vault_is_not_anonymous(saved):
    pid, vault = saved
    vault.clear()
    with pytest.raises(ValueError, match='密钥'):
        pp.resolve(dict(providerId=pid), live=True)


def test_corrupt_profile_does_not_get_overwritten(saved):
    f = Path(pp.STORE_PATH)
    f.write_text('{"profiles":', encoding='utf8')
    with pytest.raises(ValueError):
        pp.custom_settings(dict(action='save', endpoint='8080'), live=True)
    assert f.read_text('utf8') == '{"profiles":'


@pytest.mark.parametrize('proto,leaf', [('openai','chat/completions'),('responses','responses'),
                                        ('anthropic','messages'),('gemini','models/m:generateContent')])
def test_repeated_api_version_rejected_or_normalized(proto, leaf):
    root = 'https://sample.invalid/prefix/v1/v1'
    assert PB._validate_http_url(root, protocol=proto, model='m') == root[:-3]+'/'+leaf
    assert PB._resolve_models_url(root, protocol=proto) == root[:-3]+'/models'


@pytest.mark.parametrize('body', [{'error': {'code':'denied'}}, {'data':'error'}, {'data':[{'id':17}]},
                                 {'data':{'id':'false'}}, {'message':'expired'}])
def test_error_or_malformed_catalog_cannot_be_success(body, monkeypatch):
    monkeypatch.setattr(PB.TLS, 'urlopen_secure', lambda *a, **k: io.BytesIO(json.dumps(body).encode()))
    with pytest.raises(PB.ProbeProtocolError):
        PB.fetch_endpoint_models(endpoint=LOCAL, single_attempt=True)


@pytest.mark.parametrize('code,tag,detail', [
    (401,'invalid_api_key','authentication'), (403,'permission_denied','permission'),
    (404,'model_not_found','model_missing'), (404,'route not found','path_missing'),
    (402,'payment_required','balance'), (429,'insufficient_quota','quota'),
    (429,'rate_limit_exceeded','rate_limit'), (400,'context_length_exceeded','context_limit'),
    (422,'unsupported_parameter','parameter'), (503,'upstream unavailable','upstream'),
])
def test_typed_http_errors_and_no_raw_payload(server, code, tag, detail):
    endpoint, srv, requests = server
    srv.reply = code, dict(error=dict(code=tag, message='do-not-publish'))
    meter = B.Meter(B.options({}, 6), retries=2)
    before = len(requests)
    with pytest.raises(PB.ProbeHttpError):
        meter.call(PB._http_call, 'fault', protocol='openai', endpoint=endpoint, api_key='', model=MODEL)
    entry = meter.snapshot()['entries'][0]
    assert len(requests) == before+1 and entry.get('detailCode') == detail
    assert 'do-not-publish' not in str(entry)


@pytest.mark.parametrize('code,tag', [(404,'model_not_found'),(402,'payment_required'),(429,'insufficient_quota')])
def test_explicit_hard_rejections_stop_the_current_model_only(server, owner, code, tag):
    endpoint, srv, requests = server
    srv.reply = code, dict(error=dict(code=tag))
    before = len(requests)
    d = run(owner, endpoint=endpoint, preset='quick', reasoning=True, identity=False, concurrency=1)
    assert len(requests) == before+1
    assert d['result']['ability']['failed'] == 0 and d['result']['ability']['missing'] == 4
    assert any(str(code) in text for text in d['result']['advice'])


@pytest.mark.parametrize('err,status', [(PB.ProbeEmptyResponse,'empty'), (PB.ProbeInvalidResponseError,'invalid_response')])
def test_http_200_errors_are_not_generic_http_faults(err, status):
    assert B.exception_status(err('HTTP 200 but no answer')) == (status, 200)


def test_dns_error_is_not_a_model_failure(monkeypatch):
    def lost(*args, **kwargs):
        raise URLError(gaierror('lookup'))
    monkeypatch.setattr(PB.TLS, 'urlopen_secure', lost)
    m = B.Meter(B.options({}, 1))
    with pytest.raises(PB.ProbeTransportError):
        m.call(PB._http_call, 'dns', protocol='openai', endpoint=LOCAL, api_key='', model=MODEL)
    assert m.entries[0].get('detailCode') == 'dns'


@pytest.mark.parametrize('fetch', [True, False])
@pytest.mark.parametrize('wait', ['120', 'Wed, 31 Dec 2099 23:59:59 GMT'])
def test_retry_after_must_not_replay_early(monkeypatch, fetch, wait):
    inv = []
    def busy(*args, **kw):
        inv.append(None)
        raise HTTPError(LOCAL, 429, 'rate', {'Retry-After':wait}, io.BytesIO(b'{}'))
    monkeypatch.setattr(PB.TLS, 'urlopen_secure', busy)
    monkeypatch.setattr(PB.time, 'sleep', lambda t: None)
    with pytest.raises(PB.ProbeHttpError):
        if fetch:
            PB.fetch_endpoint_models(endpoint=LOCAL)
        else:
            PB._http_call(endpoint=LOCAL, protocol='openai', api_key='', model=MODEL)
    assert len(inv) == 1


def test_protocol_mismatch_is_not_a_wrong_model_answer(monkeypatch, owner):
    monkeypatch.setattr(PB, '_http_call', lambda **kw: dict(text='{}', protocolMismatch=True))
    d = run(owner, endpoint=LOCAL, preset='quick', identity=False, reasoning=True, maxRequests=1)
    assert d['result']['ability']['failed'] == 0
    assert d['evidence']['ledger']['entries'][0]['status'] == 'protocol'


def test_cache_and_partial_usage_are_preserved(monkeypatch, owner):
    data = iter([dict(promptTokens=17, cacheReadTokens=7, cacheWriteTokens=3),
                 dict(completionTokens=12, promptTokens=20, cacheReadTokens=0)])
    monkeypatch.setattr(PB, '_http_call', lambda **kw: dict(text='{}', **next(data)))
    d = run(owner, endpoint=LOCAL, preset='quick', identity=False, reasoning=True, maxRequests=2)
    l = d['evidence']['ledger']
    assert l['entries'][0]['cacheReadTokens'] == 7 and l['entries'][1]['cacheReadTokens'] == 0
    assert l['entries'][0]['cacheWriteTokens'] == 3 and l['estimatedCost'] is None
    assert l['inputTokens'] == 37 and l['outputTokens'] == 12 and not l['complete']


def test_save_revokes_unspent_grants_even_if_settings_return_to_original(backend, saved, monkeypatch):
    c, state = backend
    monkeypatch.setattr(state, 'use_live_host', True)
    monkeypatch.setattr(state, 'is_capture', False)
    pid, vault = saved
    grant = issue(c, dict(providerId=pid, model=MODEL, preset='quick'))
    for key in ('replacement', 'fixture'):
        response = c.post('/api/fingerprint/custom', headers=HEAD, json=dict(
            action='save', id=pid, endpoint='https://one.invalid/v1', apiKey=key))
        assert response.status_code == 200
    assert grant['authorization'] not in state._service_plans


def test_incomplete_screen_does_not_clear_open_set_guard(owner, monkeypatch):
    outputs = iter(owner._dubias_demo_samples[MODEL]['outputs'])
    monkeypatch.setattr(PB, '_http_call', lambda **kw: dict(text=next(outputs)['text'], responseModel=MODEL))
    r = run(owner, endpoint=LOCAL, preset='quick')['result']
    assert r['identity']['quality'] and not r['identity']['versionSupported']
    assert r['identity']['batchCompatible'] is None
    assert '本批来源、完整性或独立性不足，保留排名仅供观察' in r['identity']['openSet']['reasons']


@pytest.mark.parametrize('cap', [18, 400])
def test_slow_numbers_cannot_expand_approved_wall_clock(owner, monkeypatch, cap):
    seen = []
    def request(**opts):
        seen.append(opts['timeout'])
        return dict(text='unscorable')
    monkeypatch.setattr(PB, '_http_call', request)
    d = run(owner, endpoint=LOCAL, preset='quick', maxSeconds=cap)
    assert len(seen) == 3 and max(seen) <= min(105, cap)
    assert (min(seen)>55) is (cap>55)
    assert d['evidence']['plan']['forecast']['secondsEstimate'][-1] <= cap


def test_invalid_detail_or_cache_rejected(owner, monkeypatch):
    import fingerprint_report as report
    monkeypatch.setattr(PB, '_http_call', lambda **kw: dict(text='{}', promptTokens=14, cacheReadTokens=0))
    d = run(owner, endpoint=LOCAL, preset='quick', identity=False, reasoning=True, maxRequests=1)
    e = d['evidence']
    a = e['ledger']['entries'][0]
    for k, v in [('cacheReadTokens', -1), ('detailCode', 'permission')]:
        a[k] = v
        with pytest.raises(ValueError):
            FV.verify(report.build(e))
        a.pop(k)
