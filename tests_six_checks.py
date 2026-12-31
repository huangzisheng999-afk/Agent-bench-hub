"""Offline regression suite for the six checks. No provider credentials or services."""
from __future__ import annotations

from copy import deepcopy
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import sys
import threading

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent/'app'))
import bench_tasks as tasks
import model_identifier as MI
import six_checks as S
import probe_runner as PB
import verify_report


DS = 'deepseek-v4.1-flash-1214'
OLD = 'deepseek-v4.1-flash-1017'
FAKE = 'fixture-private-canary-1589'
LOCAL = 'http://127.0.0.1:59999/v1/chat/completions'


@pytest.fixture
def bench(tmp_path, monkeypatch):
    monkeypatch.setenv('AGENT_BENCH_HOME', str(tmp_path))
    return MI.ModelIdentifier(custom_bank_path=tmp_path/'custom.json', runs_store_path=tmp_path/'runs.json')


def payload(**changes):
    return dict(dict(engine='dubias', mode='http', sixChecks=True, model=DS,
                     simScenario='ds1214_match', apiKey=FAKE), **changes)


def verify_export(run):
    body = run['evidenceJSON']
    assert hashlib.sha256(body.encode('utf8')).hexdigest() == run['evidenceDigest']
    data = json.loads(body)
    assert data['schema'] == S.VERSION and data['verdict'] == run['verdict']
    assert data['checks'] == run['checks'] and len(data['referenceDigest']) == 64
    assert not any(s in body for s in (FAKE, 'http://', 'https://', '"apiKey"', '"prompt"', '"text"', '"errors"', '"target"'))
    assert [r['name'] for r in run['checks']] == list(S.NAMES)
    assert len(run['checks']) == 5
    inspected=verify_report.verify({'record':body,'sha256':run['evidenceDigest']})
    assert inspected['verdict']==run['verdict']
    return data


@pytest.mark.parametrize('scenario,verdict,top', [
    ('ds1214_match', 'MATCHED_CLAIMED', DS),
    ('ds1214_stale_1017', 'SUSPECTED_SWAP', OLD),
    ('ds1214_mixed', 'SUSPECTED_SWAP', OLD),
    ('ds1214_triple', 'WATCH_DRIFT', DS),
])
def test_quick_triplet(bench, scenario, verdict, top):
    r = bench.run_identification(payload(sixChecks=False, simScenario=scenario), record=False)
    verify_export(r)
    assert r['verdict'] == verdict
    assert r['topMatches'][0]['model'] == top
    assert all(c['level']=='未测' for c in r['checks'][3:])
    assert len(r['challengeEvidence']) == 3
    assert all('probability' not in x and x['distance']>0 for x in r['challengeEvidence'])
    assert not bench.ident_runs
    assert r['scoringMethod'] == 'shared-rerank-v2'
    if scenario == 'ds1214_mixed':
        assert .10 < r['claimedMatch']['probability'] < .25
    if scenario == 'ds1214_triple':
        assert .75 < r['claimedMatch']['probability'] < .90 and r['routingFlag']=='differentFamilies'


@pytest.mark.parametrize('scenario,verdict', [
    ('ds1214_match','MATCHED_CLAIMED'),
    ('ds1214_stale_1017','SUSPECTED_SWAP'),
    ('ds1214_mixed','WATCH_DRIFT'),
    ('ds1214_triple','SUSPECTED_ROUTING'),
])
def test_six_cases_and_budget(bench, scenario, verdict):
    steps = []
    r = bench.run_identification(payload(simScenario=scenario), on_progress=lambda *t:steps.append(t))
    a = verify_export(r)['audit']
    assert r['verdict']==verdict and r['simulated']
    assert len(r['challengeEvidence']) == r['samplesRequested'] == r['samplesValid'] == 6
    assert a['requests']==a['limit']==31 and len(a['observations'])==31
    assert [s[0] for s in steps] == list(range(1,32)) and all(t==31 for _,t,_ in steps)
    assert len(a['tasks'])==8 and len(a['tools'])==6 and 'cache' not in a
    assert all(t['passed'] for t in a['tools'])
    assert len(r['tokenizer']['baselines'])==3 and [len(x) for x in r['tokenizer']['repeatCounts']]==[3,3]
    assert a['knowledge'] is None and len(a['batchTops'])==2
    if scenario=='ds1214_triple':
        assert r['tokenizer']['repeatChanges']==2
        assert r['checks'][3]['value']=='6/8 通过'
        assert r['checks'][2]['tone']=='alert' and not r['crossCheck']['agreed']
    else:
        assert r['tokenizer']['repeatChanges']==0
        assert r['checks'][3]['value']=='8/8 通过'


def test_pamela_bimodal_and_custom_provenance(bench):
    sample = dict(engine='pamela',profile='standard',simScenario='mixed_claude_qwen')
    r = bench.run_identification(sample, record=False)
    d = verify_export(r)
    assert r['verdict']=='WATCH_DRIFT'
    assert d['mixScreen']['state']=='review' and d['mixScreen']['candidates']==160
    assert d['mixScreen']['gain']>0 and d['mixScreen']['samples']==40
    assert not d['mixScreen']['calibrated'] and 'fraction' not in d['mixScreen']
    key = r['claimedRef']
    bench.custom_models[key] = dict(cells={})
    assert bench._combined_behavioral_models()[key]['source']=='pamela-161'
    bench.custom_models['local-only'] = dict(cells={k:dict(counts=v) for k,v in r['observedCells'].items()})
    another = bench.run_identification(dict(sample,model='local-only'),record=False)
    assert another['verdict']=='WATCH_DRIFT' and another['referenceSource']=='本机参考'
    assert another['referenceDigest']!=r['referenceDigest']
    assert S.mixture(bench.pamela['models'],{},key)=={'state':'insufficient'}


def test_no_cross_profile_history_or_stale_scores(bench):
    r = bench.run_identification(payload(sixChecks=False))
    bench.save_ident_snapshot(r['id'])
    other = bench.run_identification(payload(includeTokenizer=False))
    assert other.get('driftCompare') is None
    assert other['audit']['requests']==20 and not other['tokenizer']['supported']
    repeat = bench.run_identification(payload(includeTokenizer=False,simScenario='ds1214_stale_1017'))
    assert repeat['driftCompare']['basis']=='previous' and repeat['driftCompare']['top1Changed']
    changed = deepcopy(r)
    changed['topMatches'][0]['score'] += .01
    S.seal(changed)
    assert changed['fingerprintId']==r['fingerprintId'] and changed['evidenceDigest']!=r['evidenceDigest']


def test_short_alias_not_a_snapshot_and_only_exact_kbf(bench):
    alias = bench.run_identification(payload(model='ds1214',includeTokenizer=False),record=False)
    assert alias['referenceMode']=='alias' and alias['checks'][1]['value']=='别名映射'
    assert alias['audit']['knowledge'] is None and alias['audit']['limit']==20
    assert not S.find_reference('gpt-6.2-astra-latest')
    assert not S.find_reference('incorrect-provider/gpt-6.2-astra')
    k = bench.run_identification(payload(model='gpt-6.2-astra'),record=False)
    kb = k['audit']['knowledge']
    assert kb['valid']==kb['match']==kb['total']>0 and len(kb['groups'])==6
    assert k['audit']['limit']==37 and k['audit']['requests']==37
    assert 'knowledgeDigest' in verify_export(k)['audit']


def test_bad_config_pre_cancel_and_auth_stops(bench,monkeypatch):
    for bad in [dict(engine='pamela'),dict(mode='cli')]:
        with pytest.raises(ValueError,match='HTTP'):
            bench.run_identification(payload(**bad))
    blocked = threading.Event()
    blocked.set()
    with pytest.raises(RuntimeError,match='取消'):
        bench.run_identification(payload(),cancel_event=blocked)
    called=[]
    def reject(**kwargs):
        called.append(1)
        assert kwargs['single_attempt'] is True
        raise RuntimeError('HTTP 401: '+FAKE)
    monkeypatch.setattr(PB,'_http_call',reject)
    with pytest.raises(ValueError,match='首批') as err:
        bench.run_identification(payload(endpoint=LOCAL))
    assert 0<len(called)<=3 and 'HTTP 401' in str(err.value) and FAKE not in str(err.value)
    assert not bench.ident_runs


@pytest.mark.parametrize('exc_factory,expected_parts', [
    (lambda: RuntimeError('HTTP 403: {"error":{"message":"Insufficient account balance ' + FAKE + '"}}'),
     ('HTTP 403', 'Insufficient account balance', '余额')),
    (lambda: RuntimeError('HTTP 429: rate limit exceeded'), ('HTTP 429', '限流')),
    (lambda: TimeoutError('探针请求超时'), ('超时',)),
    (lambda: PB.ProbeTransportError('网络连接中断'), ('网络连接中断',)),
])
def test_six_batch_zero_reports_exact_failure_and_redacts(bench, monkeypatch, exc_factory, expected_parts):
    calls = []
    def fail(**kwargs):
        calls.append(1)
        raise exc_factory()
    monkeypatch.setattr(PB, '_http_call', fail)
    with pytest.raises(ValueError) as err:
        bench.run_identification(payload(endpoint=LOCAL))
    msg = str(err.value)
    assert len(calls) <= 3 and FAKE not in msg
    for part in expected_parts:
        assert part in msg
    assert not bench.ident_runs


def test_bad_or_missing_measurements(bench):
    def miss(*args,**kwargs):
        return dict(promptTokens=0, failure='timeout',truncated=True)
    t=S.stability(bench,miss,DS,'')
    assert t['supported'] is False and 'repeatChanges' not in t
    assert all(r['passed'] is None for r in S.tools_test(miss,33))
    assert S.knowledge(miss,'gpt-6.2-astra')['valid']==0
    def wrong(*args,**kwargs):
        return dict(toolCalls=[dict(name='lookup_room',args={'code':'123'})])
    assert not any(r['passed'] for r in S.tools_test(wrong,33))


@pytest.mark.parametrize('protocol', ['openai','anthropic','responses'])
def test_native_tool_wire_protocol(protocol):
    requests=[]
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_POST(self):
            payload=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            requests.append(payload)
            msg=(payload.get('input') or payload.get('messages'))[-1]['content']
            match=re.search(r'B\d+',msg)
            answer='' if match else '请提供编号'
            args={'code':match[0]} if match else {}
            fn=dict(name='lookup_book',arguments=json.dumps(args))
            if protocol=='responses':
                wire=dict(output=[dict(type='function_call',**fn)] if match else [],output_text=answer)
            elif protocol=='anthropic':
                wire=dict(content=[dict(type='tool_use',name='lookup_book',input=args)] if match else [dict(type='text',text=answer)])
            else:
                wire=dict(choices=[dict(message=dict(content=answer,tool_calls=[dict(type='function',function=fn)] if match else []))])
            raw=json.dumps(wire).encode()
            self.send_response(200)
            self.send_header('Content-Length',str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
    with ThreadingHTTPServer(('127.0.0.1',0),Handler) as server:
        th=threading.Thread(target=server.serve_forever,daemon=True)
        th.start()
        try:
            suffix={'openai':'chat/completions','anthropic':'messages','responses':'responses'}[protocol]
            def native(tag,fixture,**opts):
                return PB._http_call(endpoint=f'http://127.0.0.1:{server.server_port}/v1/{suffix}',
                         protocol=protocol,model='fixture',api_key='',single_attempt=True,**opts)
            results=S.tools_test(native,39)
        finally:
            server.shutdown()
            th.join(timeout=3)
    assert len(requests)==6 and all(x['passed'] for x in results)
    tool=requests[0]['tools'][0]
    params=(tool.get('function') or tool).get('parameters') or tool.get('input_schema')
    assert params['required']==['code'] and not params['additionalProperties']
    if protocol=='responses':
        assert all(r['store'] is False and 'messages' not in r for r in requests)


def test_l0_needs_three_signals_and_comparable_prefixes():
    import local_proxy as lp
    assert lp._models_consistent('vendor/gpt-5:tag','gpt-5')
    assert not lp._models_consistent('gpt-5','gpt-5-mini')
    assert not lp._visible_text(dict(choices=[dict(delta=dict(role='assistant'))]))
    assert lp._visible_text(dict(choices=[dict(delta=dict(content='A'))]))
    assert lp._visible_text(dict(type='response.output_text.delta',delta='A'))
    assert not lp._visible_text(dict(type='response.reasoning.delta',delta='A'))
    assert lp._visible_text(dict(type='content_block_delta',delta=dict(type='text_delta',text='B')))
    assert lp._comparison_group({'input':'short'},b'x') is None
    request=dict(input='abc'*1600)
    group=lp._comparison_group(request,b'x')
    assert group and group!=lp._comparison_group(request,b'y')
    assert group!=lp._comparison_group(dict(request,temperature=1.0),b'x')
    assert group!=lp._comparison_group(dict(input='xxx'*1600),b'x')
    assert lp._comparison_group(dict(request,tools=[{}]),b'x') is None
    proxy=lp.LocalObservationProxy()
    for i in range(5):
        old=i<3
        t=dict(responseModel='gpt-5',systemFingerprint='a' if old else 'b',promptTokens=3000,
               completionTokens=200,cacheReadTokens=2400 if old else 0,reasoningTokens=0,
               _group=group,_lastTextMs=3000 if old else 7000)
        proxy._record_event(path='/v1/responses?key='+FAKE,protocol='responses',requested_model='gpt-5',
                        telemetry=t,status_code=200,streamed=True,ttft_ms=300,total_ms=7300,notable_headers={})
    result=proxy.status()
    assert result['jointReview'] and FAKE not in json.dumps(result)
    assert not any(k.startswith('_') for ev in result['events'] for k in ev)
    for change in [dict(systemFingerprint='a'),dict(cacheReadTokens=2400),dict(streamTps=74),
                   dict(_group=b'a'),dict(statusCode=429),dict(reasoningTokens=33),dict(cacheReadTokens=None),
                   dict(promptTokens=6000),dict(_time=proxy._events[0]['_time']+300)]:
        events=deepcopy(proxy._events)
        events[0].update(change)
        assert not lp._joint_change(events)
    proxy._record_event(path='/v1/responses',protocol='responses',requested_model='gpt-5',
                        telemetry={},status_code=200,streamed=False,ttft_ms=500,total_ms=500,notable_headers={})
    ev=proxy.status()['events'][0]
    assert not ev['modelComparable'] and ev['ttftMs'] is None and ev['streamTps'] is None


def test_pair_same_questions_only_and_unsupported_pairs_rejected(bench):
    original=bench.run_identification(payload())
    new=bench.run_identification(payload(pairRunId=original['id'],simScenario='ds1214_triple'))
    pc=verify_export(new)['pairedComparison']
    assert pc['referenceDigest']==original['evidenceDigest'] and not pc['independentVerified']
    assert pc['tasks']==dict(pairs=8,lost=2,gained=0,unpaired=0,deltaPct=-25.0)
    assert pc['tools']['lost']==0 and pc['tools']['pairs']==6
    for changed in (dict(protocol='anthropic'),dict(model='another'),dict(endpoint=LOCAL)):
        with pytest.raises(ValueError,match='同题对照'):
            bench.run_identification(payload(pairRunId=original['id'],**changed))
    with pytest.raises(ValueError,match='找不到'):
        bench.run_identification(payload(pairRunId='deleted'))
    original['audit']['tasks'][0]['passed']=False
    with pytest.raises(ValueError,match='摘要'):
        bench.run_identification(payload(pairRunId=original['id']))


def test_dubias_unique_value_and_out_of_range_bounds(bench):
    import dubias_detector as DD
    osc = [10 if i % 2 == 0 else 300 for i in range(240)]
    shape = DD._sequence_shape([osc])
    assert shape['unique_values'] == 2 and shape['model_like'] is False

    base_samples = S.sample_set(bench, 'ds1214_match', DS, again=False)
    stray = deepcopy(base_samples)
    stray[0] = dict(stray[0], text='2026 0 ' + stray[0]['text'])
    res_ok = bench.dubias.analyze_outputs(stray, allow_partial=True)
    assert res_ok['diagnostics'][0]['raw_out_of_range_count'] == 2
    assert res_ok['diagnostics'][0]['out_of_range_exceeded'] is False
    assert res_ok['diagnostics'][0]['accepted'] is True

    polluted = deepcopy(base_samples)
    polluted[0] = dict(polluted[0], text='0 999 888 777 ' + polluted[0]['text'])
    res_bad = bench.dubias.analyze_outputs(polluted, allow_partial=True)
    assert res_bad['diagnostics'][0]['out_of_range_exceeded'] is True
    assert res_bad['diagnostics'][0]['accepted'] is False


def test_six_checks_four_valid_threshold_and_anomaly_vs_untested(bench, monkeypatch):
    orig_sample_set = S.sample_set

    # 5/6 valid (batch 1 loses 1 sample) -> degraded valid, keeps attribution at level='有限'
    def five_of_six(owner, scenario, mid, again=False):
        out = deepcopy(orig_sample_set(owner, scenario, mid, again=again))
        if again:
            out[2]['text'] = '1 2 3'
        return out
    monkeypatch.setattr(S, 'sample_set', five_of_six)
    r5 = bench.run_identification(payload(includeTokenizer=False), record=False)
    verify_export(r5)
    assert r5['samplesValid'] == 5 and r5['canSnapshot'] is False and r5.get('degradedSamples') is True
    assert r5['verdictLabel'] == '部分样本异常'
    assert r5['checks'][0]['level'] == '有限' and r5['checks'][0]['value'] != '参考不足'
    assert r5['checks'][1]['level'] == '有限' and r5['checks'][1]['value'] != '无法确认'

    # 4/6 valid with batch 0 having 1/3 and batch 1 having 3/3 -> primary falls back to batch 1
    def four_of_six_batch1_primary(owner, scenario, mid, again=False):
        out = deepcopy(orig_sample_set(owner, scenario, mid, again=again))
        if not again:
            out[0]['text'] = '1 2 3'
            out[1]['text'] = '1 2 3'
        return out
    monkeypatch.setattr(S, 'sample_set', four_of_six_batch1_primary)
    r4 = bench.run_identification(payload(includeTokenizer=False), record=False)
    verify_export(r4)
    assert r4['samplesValid'] == 4 and r4['canSnapshot'] is False and r4.get('degradedSamples') is True
    assert r4['topMatches'] and r4['checks'][0]['level'] == '有限' and r4['checks'][1]['level'] == '有限'

    # 3/6 valid (< 4 threshold) -> invalid, family & version marked '异常' (not '未测')
    def three_of_six(owner, scenario, mid, again=False):
        out = deepcopy(orig_sample_set(owner, scenario, mid, again=again))
        if not again:
            out[0]['text'] = '1 2 3'
        else:
            out[0]['text'] = '1 2 3'
            out[1]['text'] = '1 2 3'
        return out
    monkeypatch.setattr(S, 'sample_set', three_of_six)
    r3 = bench.run_identification(payload(includeTokenizer=False), record=False)
    verify_export(r3)
    assert r3['samplesValid'] == 3 and r3['canSnapshot'] is False
    assert r3['verdictLabel'] == '无效题目'
    assert r3['checks'][0]['level'] == '异常' and r3['checks'][1]['level'] == '异常'

    # Tasks with >50% missing -> marked '异常' instead of '实测'/'模拟'
    monkeypatch.setattr(S, 'sample_set', orig_sample_set)
    r_half = bench.run_identification(payload(includeTokenizer=False), record=False)
    r_half['checks'] = []
    for t in r_half['audit']['tasks'][1:]:
        t['passed'] = None
    S.finish(bench, r_half)
    assert r_half['checks'][3]['level'] == '异常' and '缺测过多' in r_half['checks'][3]['value']



@pytest.mark.parametrize('case',['ok','partial','duplicate','bad_range','identity','limited'])
def test_http_six_complete_flow(monkeypatch,bench,case):
    data={}
    n=iter([0,1])
    def generate(*,count):
        i=next(n)
        bank=S.sample_set(bench,'ds1214_match',DS,bool(i))
        result=[]
        for j,cell in enumerate(bank):
            prompt='group %s challenge %s'%(i,j)
            data[prompt]=cell['text']
            if i==1 and j==2:
                if case=='duplicate':
                    data[prompt]=data['group 0 challenge 0']
                if case=='bad_range':
                    data[prompt]+=' 501'
            result.append(dict(prompt=prompt,expected_count=cell['expected_count']))
        return result
    monkeypatch.setattr(S.DD,'generate_dubias_challenges',generate)
    calls=[]
    def stub(**kw):
        calls.append(kw)
        i=len(calls)
        assert kw['api_key']==FAKE and kw['single_attempt']
        p=kw['prompt']
        if case=='limited' and i==7:
            raise RuntimeError('HTTP 429: canary '+FAKE)
        out=dict(responseModel=(DS if i>6 and case=='identity' else FAKE),elapsedMs=40,
                 text=data.get(p,'{}'),toolCalls=[],systemFingerprint=FAKE,attempts=1)
        if p=='group 1 challenge 2' and case=='partial':
            out.update(truncated=True)
        if kw.get('tools'):
            out.update(toolCalls=[],text='未调用')
        return out
    monkeypatch.setattr(PB,'_http_call',stub)
    result=bench.run_identification(payload(endpoint=LOCAL,includeTokenizer=False))
    assert not result['simulated']
    x=verify_export(result)
    assert FAKE not in json.dumps(result)
    assert len(x['challengeEvidence'])==6
    assert len(calls)==x['audit']['requests']==(7 if case=='limited' else 20)
    assert 'cache' not in x['audit']
    if case=='limited':
        assert x['audit']['stopped'] and x['audit']['observations'][-1]['httpStatus']==429
        assert all(i['passed'] is None for i in x['audit']['tasks']+x['audit']['tools'])
    else:
        assert x['checks'][4]['value']=='0/6 通过' and x['checks'][3]['value']=='0/8 通过'
    if case in ('partial','duplicate','bad_range','identity'):
        assert x['verdict']=='WATCH_DRIFT'
        if case!='identity':
            assert not result.get('canSnapshot',True)
    else:
        assert x['verdict']=='MATCHED_CLAIMED'


def test_abort_mid_run_leaves_no_snapshot(bench):
    event=threading.Event()
    def cancel_step(n,total,stage):
        if n>=8:
            event.set()
    with pytest.raises(RuntimeError,match='取消'):
        bench.run_identification(payload(),on_progress=cancel_step,cancel_event=event)
    assert not bench.ident_runs and not bench.ident_snapshots


def test_local_verifier_can_detect_inconsistent_and_modified_record(bench):
    r=bench.run_identification(payload(),record=False)
    env=dict(record=r['evidenceJSON'],sha256=r['evidenceDigest'])
    assert verify_report.verify(env)['requests']==31
    with pytest.raises(ValueError,match='摘要'):
        verify_report.verify(dict(env,record=env['record']+' '))
    r['audit']['tasks'][0]['passed']=False
    S.seal(r)
    with pytest.raises(ValueError,match='通过数'):
        verify_report.verify(dict(record=r['evidenceJSON'],sha256=r['evidenceDigest']))


def test_pamela_small_sample_does_not_reuse_threshold(bench):
    sample=bench.run_identification(dict(engine='pamela',profile='quick',simScenario='match_claude'),record=False)
    subset=dict(list(sample['observedCells'].items())[:3])
    r=bench.score_observed_cells(subset,claimed_model=sample['claimedModel'],record=False)
    assert r['threshold'] is None and r['eerPct'] is None
    assert r['verdict'] in ('WATCH_DRIFT','INCONCLUSIVE') and not r['canEnroll']


def test_pamela_grid_has_one_fit_for_each_candidate_and_weight(bench):
    sample=bench.run_identification(dict(engine='pamela',profile='standard',simScenario='mixed_claude_qwen'),record=False)
    mix=sample['mixScreen']
    assert mix['fits']==1440 and mix['gain']>=mix['pooledGain']>=2
    assert mix['support']>1


def test_quick_tokenizer_repeats_after_confident_first_four(bench,monkeypatch):
    bank=bench.tok_bank
    wrapper=bench.tokenizer_raw.get('wrapper') or {'prefix':'Reply with OK.\n<<<\n','suffix':'\n>>>'}
    ids={wrapper['prefix']+p['text']+wrapper['suffix']:p['id'] for p in bank.probes}
    cls={x['id']:x['counts'] for x in bank.classes}
    seen={}
    def reply(prompt,**kw):
        pid=ids.get(prompt)
        seen[pid]=seen.get(pid,0)+1
        chosen='o200k' if seen[pid]==1 else 'qwen3.5'
        return dict(promptTokens=13+(int(cls[chosen][bank.index[pid]]) if pid else 0))
    monkeypatch.setattr(PB,'_http_call',reply)
    r=bench._run_tokenizer_http(protocol='openai',endpoint=LOCAL,model='gpt-6.3-astra',
                                api_key='',claimed_model='gpt-6.3-astra')
    assert r['supported'] and not r['baselineDrift']
    assert r['answered']==len(seen)-1 and len(r['repeatCounts'])==2
    assert r['repeatChanges']>=1 and r['verdict']['top']['id']=='o200k'
    assert all(len(counts)==2 for counts in r['repeatCounts'])


def test_radar_tokenizer_treats_residual_unknown_probability_as_measured():
    import shutil
    import subprocess

    node = shutil.which('node')
    if not node:
        pytest.skip('node runtime not available')
    fp_path = Path(__file__).resolve().parent / 'web' / 'fingerprint.js'
    script = r"""
const fs = require('fs');
const vm = require('vm');
const src = fs.readFileSync(process.argv[1], 'utf8');
const start = src.indexOf('function _runTopPct(');
const end = src.indexOf('function _getFpVizMode(');
if (start < 0 || end <= start) throw new Error('radar helpers not found');
const ctx = {};
vm.runInNewContext(src.slice(start, end) + '\nthis._radarMetrics = _radarMetrics;', ctx);
const evalTok = (tok) => ctx._radarMetrics({
  engine: 'dubias',
  verdict: 'MATCHED_CLAIMED',
  topMatches: [{ model: 'gpt-6.3-astra', probabilityPct: 99 }],
  checks: [],
  tokenizer: tok,
}).find((d) => d.label === '词表');

const cases = {
  residualExact: evalTok({
    supported: true,
    baselines: [13, 13, 13],
    baselineDrift: false,
    baselineDriftDelta: 0,
    repeatChanges: 0,
    unknown: 0.030714,
    topClasses: [{ id: 'o200k', exact: 0.969282, related: 0.030708, total: 0.99999 }],
    verdict: { kind: 'exact', claim: { vendor: 'OpenAI', probability: 0.9693, status: 'consistent' } },
  }),
  verdictUnknown: evalTok({
    supported: true,
    baselines: [13, 13],
    baselineDrift: false,
    unknown: 0.99,
    verdict: { kind: 'unknown', claim: { vendor: 'Anthropic', probability: 0.99, status: 'consistent' } },
  }),
  baselineDrift: evalTok({
    supported: true,
    baselines: [13, 21],
    baselineDrift: true,
    baselineDriftDelta: 8,
    unknown: 0.01,
    verdict: { kind: 'exact', claim: { vendor: 'OpenAI', probability: 0.99, status: 'consistent' } },
  }),
  repeatChanges: evalTok({
    supported: true,
    baselines: [13, 13, 13],
    baselineDrift: false,
    repeatChanges: 2,
    unknown: 0.01,
    verdict: { kind: 'exact', claim: { vendor: 'OpenAI', probability: 0.99, status: 'consistent' } },
  }),
  repeatIncomplete: evalTok({
    supported: true,
    baselines: [13, 13],
    baselineDrift: false,
    repeatIncomplete: true,
    unknown: 0.01,
    verdict: { kind: 'exact', claim: { vendor: 'OpenAI', probability: 0.99, status: 'consistent' } },
  }),
  baselinesIncomplete: evalTok({
    supported: true,
    baselines: [13],
    baselineDrift: false,
    unknown: 0.01,
    verdict: { kind: 'exact', claim: { vendor: 'OpenAI', probability: 0.99, status: 'consistent' } },
  }),
  fallbackLowUnknown: evalTok({
    supported: true,
    baselines: [13, 13],
    baselineDrift: false,
    unknown: 0.03,
    topClasses: [{ id: 'o200k', total: 0.97 }],
  }),
  fallbackHighUnknown: evalTok({
    supported: true,
    baselines: [13, 13],
    baselineDrift: false,
    unknown: 0.95,
  }),
};
console.log(JSON.stringify(cases));
"""
    proc = subprocess.run([node, '-e', script, str(fp_path)], capture_output=True, text=True, encoding='utf-8', check=True)
    res = json.loads(proc.stdout)

    assert res['residualExact']['state'] == 'measured'
    assert res['residualExact']['measured'] is True
    assert round(res['residualExact']['v'] * 100) == 97

    assert res['verdictUnknown']['state'] == 'anomaly'
    assert res['verdictUnknown']['reason'] == '词表未识别'

    assert res['baselineDrift']['state'] == 'anomaly'
    assert '+8 tok' in res['baselineDrift']['reason']

    assert res['repeatChanges']['state'] == 'anomaly'
    assert '2 题' in res['repeatChanges']['reason']

    assert res['repeatIncomplete']['state'] == 'anomaly'
    assert res['repeatIncomplete']['reason'] == '复测不完整'

    assert res['baselinesIncomplete']['state'] == 'anomaly'
    assert res['baselinesIncomplete']['reason'] == '基线不完整'

    assert res['fallbackLowUnknown']['state'] == 'measured'
    assert res['fallbackHighUnknown']['state'] == 'anomaly'

