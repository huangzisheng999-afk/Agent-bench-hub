"""Exercise the local routing with dummy credentials only."""
import pytest
import provider_presets as pp
from fastapi.testclient import TestClient
from backend_server import BenchBackendState,create_app


@pytest.mark.parametrize('provider,base',[('go','https://opencode.ai/zen/go/v1'),('d1','https://d1api.xin/v1')])
@pytest.mark.parametrize('protocol',['openai','responses','anthropic'])
def test_routes(provider,base,protocol,monkeypatch):
    from probe_runner import _validate_http_url, _provider_request
    data={'provider':provider,'protocol':protocol,'apiKey':'test-'+provider}
    opts=pp.resolve(data,live=True)
    if provider=='go' and protocol=='anthropic':
        base='https://opencode.ai/inference/go/anthropic/v1'
    assert opts['endpoint']==base
    assert _validate_http_url(base,protocol=protocol)==base+{'openai':'/chat/completions','responses':'/responses','anthropic':'/messages'}[protocol]
    assert opts['apiKey']=='test-'+provider and 'endpoint' not in data
    req=_provider_request(base,{'Authorization':'test','x-api-key':'test','Accept':'application/json'})
    assert req.headers=={'Accept':'application/json'}
    assert len(req.unredirected_hdrs)==2


@pytest.mark.parametrize('extra',[{'provider':'other'},{'provider':[]},{'mode':'cli'},{'endpoint':'file:///local'},{'apiKey':123},{'protocol':'unknown'}])
def test_bad_options_never_read_vault(extra,monkeypatch):
    monkeypatch.setattr(pp,'custom_vault',lambda **kw:pytest.fail('Unexpected vault read'))
    with pytest.raises(ValueError):
        pp.resolve(dict({'provider':'go'},**extra),live=True)


def test_shared_selection(tmp_path,monkeypatch):
    monkeypatch.setenv('AGENT_BENCH_HOME',str(tmp_path))
    monkeypatch.setattr(pp,'custom_vault',lambda **kw:pytest.fail('Offline UI read the credential store'))
    state=BenchBackendState(use_live_host=False,auto_weather=False,allow_geo_sync=False,is_capture=True)
    seen=[]
    def fetch(**kw):
        seen.append((kw['endpoint'],kw['api_key']))
        return dict(models=['test'])
    def test_action(payload):
        seen.append((payload['endpoint'],payload['apiKey']))
        return dict(run=dict(id='test'))
    monkeypatch.setattr(state.PB,'fetch_endpoint_models',fetch)
    monkeypatch.setattr(state,'run_active_probe',test_action)
    monkeypatch.setattr(state,'run_model_identification',test_action)
    try:
        with TestClient(create_app(state)) as client:
            for provider in ['go','d1','go']:
                for route in ['models','probe','identify']:
                    reply=client.post('/api/fingerprint/'+route,headers={'X-Bench-Fingerprint':'1'},json=dict(provider=provider))
                    assert reply.status_code==200 and 'apiKey' not in reply.text
                    assert seen[-1]==(pp.PROVIDERS[provider][1],'')
        assert len(seen)==9
    finally:
        state.stop()



def test_custom_saved_key_bound_to_address(monkeypatch):
    import win32cred
    saved={}
    def write(item,flags):
        assert item['TargetName']==pp.CUSTOM_TARGET and flags==0
        saved['CredentialBlob']=item['CredentialBlob'].encode('utf-16-le')
    def read(target,kind):
        assert target==pp.CUSTOM_TARGET
        return saved
    monkeypatch.setattr(win32cred,'CredWrite',write)
    monkeypatch.setattr(win32cred,'CredRead',read)
    opts=dict(provider='custom',endpoint='https://sample.invalid/v1/')
    result=pp.custom_settings(dict(opts,action='save',apiKey='dummy-only'),live=True)
    assert result==dict(endpoint='https://sample.invalid/v1',hasKey=True,saved=True)
    assert pp.custom_settings(dict(action='load'),live=True)==result
    assert pp.resolve(dict(opts,useSavedKey=True),live=True)['apiKey']=='dummy-only'
    assert pp.resolve(dict(opts,apiKey='new-key'),live=True)['apiKey']=='new-key'
    assert pp.resolve(opts,live=True)['apiKey']==''
    for new_url in ['https://other.invalid/v1','https://sample.invalid/v2']:
        with pytest.raises(ValueError):
            pp.resolve(dict(opts,useSavedKey=True,endpoint=new_url),live=True)
    with pytest.raises(ValueError):
        pp.resolve(dict(opts,useSavedKey=True,apiKey='conflict'),live=True)


@pytest.mark.parametrize('bad_url',['', 'file:///local', 'https://u:pass@sample.invalid/v1',
        'https://sample.invalid/v1?q=token','https://sample.invalid/v1#token','http://sample.invalid/v1',
        'https://sample.invalid:65536/v1','https://some host/v1'])
def test_custom_bad_address(bad_url,monkeypatch):
    monkeypatch.setattr(pp,'custom_vault',lambda **kw:pytest.fail('Unexpected vault access'))
    with pytest.raises(ValueError):
        pp.resolve(dict(provider='custom',endpoint=bad_url,apiKey='dummy'),live=True)


@pytest.mark.parametrize('protocol',['openai','responses','anthropic'])
def test_custom_no_key_local_and_offline(protocol,monkeypatch):
    monkeypatch.setattr(pp,'custom_vault',lambda **kw:pytest.fail('Unexpected vault access'))
    opts=dict(provider='custom',endpoint='http://127.0.0.1:8080/v1',protocol=protocol)
    assert pp.resolve(opts,live=True)['apiKey']==''
    assert pp.resolve(dict(opts,apiKey='local'),live=True)['apiKey']=='local'
    demo=pp.resolve(dict(opts,apiKey='local'),live=False)
    assert '127.0.0.1' not in demo['endpoint'] and not demo['apiKey']
    assert not pp.custom_settings(dict(opts,action='save'),live=False)['saved']


def test_custom_local_api_offline(tmp_path,monkeypatch):
    monkeypatch.setenv('AGENT_BENCH_HOME',str(tmp_path))
    monkeypatch.setattr(pp,'custom_vault',lambda **kw:pytest.fail('Unexpected vault access'))
    state=BenchBackendState(use_live_host=False,auto_weather=False,allow_geo_sync=False,is_capture=True)
    try:
        with TestClient(create_app(state)) as client:
            url='/api/fingerprint/custom'
            data=dict(action='save',endpoint='https://sample.invalid/v1',apiKey='dummy-custom-key')
            assert client.post(url,json=data).status_code==403
            headers={'X-Bench-Fingerprint':'1'}
            res=client.post(url,headers=headers,json=data)
            assert res.status_code==200 and 'dummy-custom-key' not in res.text and not res.json()['saved']
            for route in ['models','probe','identify']:
                reply=client.post('/api/fingerprint/'+route,headers=headers,json=dict(
                    provider='custom',model='sample',endpoint=data['endpoint'],apiKey=data['apiKey']))
                assert reply.status_code==200 and 'dummy-custom-key' not in reply.text
                assert reply.json().get('run',reply.json())['simulated']
    finally:
        state.stop()
