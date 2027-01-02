"""Independent negative controls for recoverability, integrity, calibration and export."""
from __future__ import annotations

from contextlib import closing
from copy import deepcopy
import json
import sqlite3

import pytest

import audit_sessions as AS
import audit_timeline as T
import context_pollution as CP
import dubias_detector as DD
import fingerprint_analysis as A
import fingerprint_budget as B
import fingerprint_evidence as E
import fingerprint_history as H
import fingerprint_orchestrator as O
import fingerprint_plan as P
import fingerprint_report as R
import fingerprint_verify as FV
import probe_runner as PB
import six_checks as SC
import specific_probes as SP
from tests_service_execution import run
from tests_service_history import synthetic, pin
from tests_service_foundations import MODEL, ALT, LOCAL, owner, examples
from tests_version_audit import store_case

V123_BASELINE_SCORER_HASH = 'd34b854dc4689bd82d9d76d059f4c85374c94a11dd085bdb37de9d9dcd07236e'


def test_scorer_hash_matches_v123_baseline_ci_gate():
    """Decision 5A hard CI gate: Stage B MUST NOT modify any SCORERS module or dubias_kernel."""
    assert P.scorer_hash() == V123_BASELINE_SCORER_HASH


def alter(owner,sql,args=()):
    with closing(sqlite3.connect(E.store_path(owner))) as db,db:
        db.execute(sql,args)


@pytest.mark.parametrize('column',('epoch','summary','checkpoint','audit','compare','object','line','seal'))
def test_side_column_corruption_cannot_rewrite_timeline(owner,column):
    d=run(owner,preset='quick')
    alter(owner,f'UPDATE reports SET {column}=?',('altered',))
    with pytest.raises(ValueError,match='索引'):
        H.history(owner)
    with pytest.raises(ValueError):
        H.pin(owner,pin(d))


def test_unbacked_promotion_rejected_before_sampling(owner,monkeypatch):
    prior=run(owner,preset='quick')
    alter(owner,"INSERT INTO links VALUES(?,'trusted','2000-01-01')",(prior['evidence']['id'],))
    monkeypatch.setattr(PB,'_http_call',lambda **kw:pytest.fail('do not bill on a corrupted timeline'))
    with pytest.raises(ValueError,match='索引'):
        run(owner,preset='quick',endpoint=LOCAL)


def test_lost_dedup_table_cannot_clear_history(owner,monkeypatch):
    a=synthetic(owner)
    alter(owner,'DELETE FROM tokens')
    with pytest.raises(ValueError):
        H.preflight(owner,a['result']['context']['channelId'])


def test_archive_tampering_is_not_a_new_epoch(owner):
    d=run(owner,preset='quick')
    H.archive(owner,pin(d))
    alter(owner,'DELETE FROM boundaries')
    with pytest.raises(ValueError,match='索引'):
        H.history(owner)


@pytest.mark.parametrize('filters',[{'from':'2026-02-29'},{'to':'2026-00-01'},{'to':23},
                                    {'from':'2026-02-04','to':'2026-01-01'}])
def test_bad_dates_are_not_silent_empty_or_inverted(owner,filters):
    if 'from' in filters and 'to' in filters:
        r=H.history(owner,filters)
        assert r['total']==0 and r['items']==[] and r['warning']=='开始日期不能晚于结束日期'
    else:
        with pytest.raises(ValueError,match='日期'):
            H.history(owner,filters)


def test_clear_latest_keeps_spending_and_seen(tmp_path):
    path=tmp_path/'audit.sqlite3'
    x=store_case(path,0)
    AS.manage(path,'clear',x['session'])
    assert not AS.manage(path,'list')['sessions']
    x=store_case(path,1,answer=0)
    assert x['offset']==1 and x['total']==0
    AS.manage(path,'clear',x['session'])
    x=store_case(path,2)
    assert x['offset']==2 and x['risk']['epoch']==3


def test_repeated_fixture_prefix_quarantined(owner,examples):
    original=DD.parse_numbers(examples[0]['text'])
    assert len(original)>292
    modified=original[:292]+[(original[292]+1)%355+1]
    sub=deepcopy(examples)
    sub[0]=dict(expected_count=len(modified),text=' '.join(map(str,modified)))
    row=owner.dubias.analyze_outputs(sub)['diagnostics'][0]
    assert row['fixture'] and row['sequenceDigest'] not in E.fixture_hashes()
    assert not E.numeric_sample(row,'i',dict(source='http',objectId='o'),0,False,session='s')['canSaveTrustedBaseline']


def test_legacy_clearance_includes_common_prefix():
    rows=[dict(scoredDigest='a',sequenceDigest='a',prefixDigest='same'),
          dict(scoredDigest='b',sequenceDigest='b',prefixDigest='same')]
    groups=AS.tokens(dict(id='i',challengeEvidence=rows),{})
    assert groups[0]&groups[1]=={'a:same'}


def test_pamela_threshold_does_not_follow_openai_compatible_wire(owner):
    run=dict(mode='http',engine='pamela',id='old',protocol='openai',threshold=.5,samplesValid=20,
             samplesRequested=20,samplesPerCell=5,observedCells={str(i):{'x':5} for i in range(4)},
             verdict='MATCHED_CLAIMED')
    E.legacy_bind(owner,run,dict(endpoint='https://192.0.2.1/v1'))
    assert run['threshold'] is None and not run['calibration']['eligible']
    assert run['verdict']!='MATCHED_CLAIMED' and not run['canSnapshot']


@pytest.fixture(scope='module')
def document(tmp_path_factory):
    from model_identifier import ModelIdentifier
    folder=tmp_path_factory.mktemp('accounting')
    bench=ModelIdentifier(custom_bank_path=folder/'custom.json',runs_store_path=folder/'runs.json')
    return run(bench)


@pytest.mark.parametrize('field,value',[
    ('reservedInput',1),('reservedOutput',0),('reservedTotalInput',1),('reservedTotalOutput',120),
    ('startEvent',0),('finishEvent',1),('elapsedAtStartMs',-1),('elapsedMs',-20)])
def test_reservations_cannot_be_forged_and_resealed(document,field,value):
    raw=deepcopy(document['evidence'])
    raw['ledger']['entries'][0][field]=value
    with pytest.raises(ValueError):
        FV.verify(R.build(raw))


@pytest.mark.parametrize('field,value',[('textOutputEstimate',1),('textInputEstimate',4),
                                         ('maxTransmissions',777),('estimatedCost',999),('localOnly',False)])
def test_forecast_is_recomputed_not_just_sealed(document,field,value):
    raw=deepcopy(document['evidence'])
    p=raw['plan']
    p['forecast'][field]=value
    p['planId']=E.digest({k:v for k,v in p.items() if k!='planId'})
    with pytest.raises(ValueError):
        FV.verify(R.build(raw))


def test_wrong_media_or_context_round_rejected(document):
    raw=deepcopy(document['evidence'])
    raw['context'][0]['group']=42
    with pytest.raises(ValueError):
        FV.verify(R.build(raw))


def test_cache_miss_is_not_dynamic_drift_and_missing_cache_not_primary_failure(owner,monkeypatch):
    replies=iter([dict(text='OK',promptTokens=12,completionTokens=1) for _ in range(3)]+[dict(failure='timeout')])
    monkeypatch.setattr(PB,'_http_call',lambda **k:next(replies))
    doc=run(owner,endpoint=LOCAL,preset='quick',identity=False,context=True,
            selectedPollution=['c1_overhead','c2_drift'],deepCacheCheck=True)
    env=doc['result']['environment']
    assert env['items'][1]['status']=='clean' and env['items'][1]['cacheStatus']=='unavailable'
    assert doc['result']['incomplete'] and 'context' in doc['result']['missing']


def test_auxiliary_media_telemetry_does_not_complete_unexecuted_primitive(owner):
    doc=run(owner,preset='quick',model='gpt-6.3-astra',identity=False,media=True,
            selectedProbes=['audio','primitives'],maxRequests=1)
    items=doc['result']['capabilities']['media']['items']
    assert items[-1]['id']=='primitives' and items[-1]['passed'] is None


def test_six_and_specific_redact_old_free_text():
    label='https://127.0.0.1:8000/private/path'
    name='mcp__private-local-signature'
    data=dict(id='old',claimedModel=label,simScenario=label,summary='source: '+label,
              pollution=dict(items=[dict(id='c4_ghost_tools',matchedIdeSignatures=[name])]))
    for export in (SC.evidence(data),SP.build_public_evidence(data)):
        text=E.canonical(export)
        assert label not in text and name not in text


def test_telemetry_only_missing_identity_does_not_claim_failed_version(owner):
    d=run(owner,preset='quick',identity=False,reasoning=True)
    assert not d['result']['identity']['openSet']['rejected']
    assert not d['result']['identity']['versionSupported']


def test_same_six_questions_with_missing_request_ids_not_used_as_independent(owner,monkeypatch):
    from tests_service_history import STUB, CLEAN
    rows=SC.sample_set(owner,'',CLEAN)+SC.sample_set(owner,'',CLEAN,True)
    items=iter(enumerate(rows))
    def challenge(count):
        return [dict(prompt=str(i),expected_count=x['expected_count']) for i,x in (next(items) for _ in range(count))]
    def answer(**opts):
        v=DD.parse_numbers(rows[int(opts['prompt'])]['text'])
        v[8]=(v[8]+7)%355+1
        return dict(text=' '.join(map(str,v)),responseModel=opts['model'],wireFormat='openai:text')
    monkeypatch.setattr(PB,'_http_call',answer)
    monkeypatch.setattr(DD,'generate_dubias_challenges',challenge)
    d=run(owner,model=CLEAN,preset='quick',routing=True,numericBudget=6,live=True,endpoint=STUB)
    r=d['result']
    assert r['rankable']==6 and r['independent']==0 and not r['canSaveTrustedBaseline']
    assert not r['routing']['row']['eligible'] and not r['identity']['versionSupported']


# RC8: check supplied primitive measurements too, not just the digest of a rebuilt report.
@pytest.mark.parametrize('which', ['baselines','repeatCounts','repeatChanges','members','nearest','claim','unknown'])
def test_tokenizer_evidence_is_tied_to_attempts_and_bank(document,which):
    raw=deepcopy(document['evidence'])
    t=raw['tokenizer']
    if which=='baselines': t['baselines'][0]+=8
    elif which=='repeatCounts': t['repeatCounts'][1][2]+=3
    elif which=='repeatChanges': t['repeatChanges']+=1
    elif which=='members': t['members']+=1
    elif which=='nearest': t['topClasses'][0]['id']='different'
    elif which=='claim': t['verdict']['claim']['status']='unexplained'
    elif which=='unknown':t['unknown']=not t['unknown']
    with pytest.raises(ValueError):
        FV.verify(R.build(raw))


@pytest.mark.parametrize('name,field,value',[
    ('c1_overhead','measuredPromptTokens',77),('c1_overhead','expectedRange',[0,0]),
    ('c1_overhead','estimatedInjectedTokens',3),('c1_overhead','status','suspected_injection'),
    ('c2_drift','promptTokensPair',[7,7]),('c2_drift','status','unexpected'),
    ('c3_system','effectPassed',False),('c3_system','priorityPassed',False),
    ('c3_system','status','system_stripped'),('c5_canary','canaryLeaked',True),
    ('c5_canary','status','other'),('c6_retention','depth','128k'),
    ('c6_retention','hits',dict(head=False,mid=True,tail=True)),('c6_retention','meteringStagnated',True)])
def test_context_rules_replayed_against_measurements_not_only_summary(document,name,field,value):
    raw=deepcopy(document['evidence'])
    row=next(x for x in raw['context'] if x['id']==name)
    assert row[field]!=value
    row[field]=value
    with pytest.raises(ValueError):
        FV.verify(R.build(raw))


def test_cache_polarity_follows_actual_meter(owner):
    d=run(owner,deepCacheCheck=True,preset='quick',identity=False,context=True,selectedPollution=['c2_drift'])
    raw=d['evidence']
    x=next(x for x in raw['context'] if x['id']=='c2_drift')
    assert x['cacheStatus']=='hit'
    x['cacheStatus']='miss'
    with pytest.raises(ValueError):
        FV.verify(R.build(raw))


def test_retry_of_tokenizer_retains_eleven_distinct_measurements(owner,monkeypatch):
    n=[]
    def f(**opts):
        n.append(opts['prompt'])
        if len(n)==3:raise ConnectionError('mock')
        return dict(text='OK',promptTokens=12,completionTokens=4,replyIdDigest=str(len(n)))
    monkeypatch.setattr(PB,'_http_call',f)
    d=run(owner,preset='quick',endpoint=LOCAL,identity=False,tokenizer=True,retries=1)
    assert len(n)==12 and n[2]==n[3]
    assert d['result']['tokenizer']['complete'] and d['evidence']['ledger']['retries']==1


@pytest.mark.parametrize('section', ['reasoning','tools','tokenizer','context'])
def test_repeated_server_id_is_not_four_independent_answers(owner,monkeypatch,section):
    from tests_service_history import STUB
    def answer(**opts):
        return dict(text='{}',replyIdDigest='returned-on-every-call',responseModel=opts['model'],
                    wireFormat='text',promptTokens=12,completionTokens=1)
    monkeypatch.setattr(PB,'_http_call',answer)
    params=dict(preset='quick',identity=False,selectedPollution=['c1_overhead','c2_drift'])
    params[section]=True
    d=run(owner,endpoint=STUB,options=params,live=True)
    r=d['result']
    entries=r['otherSamples']
    assert len(entries)>=2 and sum(x['duplicate'] for x in entries)==len(entries)-1
    assert sum(x['independent'] for x in entries)<=1
    assert section in r['missing'] and not r['canSaveTrustedBaseline']
    if section!='tokenizer':
        assert r['capabilities'][section]['tested']==1


def test_replayed_reasoning_does_not_enter_paired_history(owner,monkeypatch):
    from tests_service_history import STUB
    def answer(**opts):
        return dict(text='{}',replyIdDigest=E.sha(opts['prompt']),responseModel=opts['model'],
                    wireFormat='text',promptTokens=12,completionTokens=1)
    monkeypatch.setattr(PB,'_http_call',answer)
    params=dict(preset='quick',identity=False,reasoning=True,endpoint=STUB)
    first=run(owner,options=params,live=True)
    assert first['result']['capabilities']['reasoning']['tested']==4
    second=run(owner,options=params,parentId=first['evidence']['id'],intent='repeat',live=True)
    assert all(x['duplicate'] for x in second['result']['otherSamples'])
    assert not second['result']['previous']['comparable']
    assert second['result']['capabilities']['reasoning']['tested']==0


def test_same_start_only_distinct_ends_not_usable_for_version():
    rows=[dict(scoredDigest=k,sequenceDigest=k,prefixDigest='overlap',accepted=True,shapeOk=True,winner='a')
          for k in ('a','b','c')]
    assert SC.number_quality(rows) and SC.version_quality(rows)


@pytest.mark.parametrize('name',['deepseek-v4-flash','deepseek/deepseek-v4-flash','deepseek-v4.1-flash'])
def test_unpinned_family_identifier_can_equal_a_bank_key_without_being_a_snapshot(owner,name):
    from tests_service_history import STUB
    p=O.plan(owner,dict(model=name,preset='quick',endpoint=STUB),live=True).public
    assert p['model']==name and p['alias']=='alias' and p['binding']['model']
    assert p['parts']['numbers']==3


def test_quick_abstains_outside_reference_even_when_first_has_all_votes(owner):
    d=synthetic(owner,numericBudget=3,routing=False)
    raw=d['evidence']
    review=raw['numeric']['review']
    review['batches'][0]['distances']=[ref['radius']+20 for ref in review['references']]
    result=R.derive(raw)['identity']
    assert result['nearest'] and result['batchCompatible'] is None and result['openSet']['rejected']


@pytest.mark.parametrize('field,value',[('independent',0),('identity','incorrect'),('objectId','other')])
def test_preceding_checkpoint_has_to_match_its_statistical_segment(owner,field,value):
    first=synthetic(owner)
    second=synthetic(owner,variant=2)
    raw=second['evidence']
    mark=raw['prior']['timeline'][0]
    assert mark['id']==first['evidence']['id'] and mark[field]!=value
    mark[field]=value
    with pytest.raises(ValueError):
        FV.verify(R.build(raw))


def test_comparison_history_must_be_present_on_its_channel(owner):
    synthetic(owner)
    d=synthetic(owner,variant=2)
    raw=d['evidence']
    raw['prior']['previous']['id']='audit-'+'f'*32
    with pytest.raises(ValueError):
        FV.verify(R.build(raw))


def test_video_tool_observation_counts_as_host_assisted_not_native(owner):
    d=run(owner,model='gpt-6.3-astra',preset='quick',identity=False,media=True,
          selectedProbes=['video_av_sync'],protocol='responses')
    x=d['result']['capabilities']['media']
    assert x['native']==0 and x['hostAssisted']==1
    assert x['items'][0]['status']=='host_pass' and x['items'][0]['hostMediated']


def test_media_retest_preserves_original_oracle_when_earlier_slots_excluded(owner):
    cfg=dict(model='gpt-6.3-astra',preset='quick',identity=False,media=True,
             selectedProbes=['image','audio','pdf'],maxRequests=1)
    first=run(owner,options=cfg)['evidence']
    second=run(owner,options=cfg,parentId=first['id'],intent='missing')['evidence']
    after=second['media']
    assert [x['id'] for x in after]==['audio','pdf']
    assert [x['oracleDigest'] for x in after]==[x['oracleDigest'] for x in first['media'][1:]]


@pytest.mark.parametrize('which',['digest','decision','size','boundary','negative','field','operator'])
def test_media_exact_rule_is_replayable_without_exporting_reply(document,which):
    raw=deepcopy(document['evidence'])
    media=raw['media'][0]
    assert media['status']=='native_pass'
    if which=='digest':media['oracleDigest']='1'*16
    elif which=='decision':media['status']='capability_fail'
    elif which=='size':media['sizeBytes']+=3
    elif which=='boundary':media['expectedCapability']='none'
    elif which=='negative':media['isNegativeBoundary']=True
    elif which=='field':media['fieldMatches']={'count_other':True,'target_pos':False}
    elif which=='operator':
        media['status']='host_pass'
        media['hostMediated']=True
    with pytest.raises(ValueError):
        FV.verify(R.build(raw))


@pytest.mark.parametrize('partial',['{"target_pos":[1,2],"count_other":null}',
    '{"target_pos":[null,2],"count_other":1}','{"target_pos":[1,2]}'])
def test_media_partial_value_not_scored_as_failed_capability(owner,monkeypatch,partial):
    monkeypatch.setattr(PB,'_http_call',lambda **k:dict(text=partial,promptTokens=12,completionTokens=3))
    d=run(owner,preset='quick',endpoint=LOCAL,identity=False,media=True,selectedProbes=['image'])
    x=d['result']['capabilities']['media']
    assert x['missing']==1 and x['failed']==0 and x['items'][0]['status']=='ungradable'


def test_repeated_canary_receives_no_previous_marker(owner,monkeypatch):
    codes=[]
    original=CP.run_c5_stateless_canary
    def capture(*a,**k):
        codes.append(k['seed'])
        return original(*a,**k)
    monkeypatch.setattr(CP,'run_c5_stateless_canary',capture)
    cfg=dict(preset='quick',identity=False,context=True,selectedPollution=['c5_canary'])
    one=run(owner,options=cfg)['evidence']
    two=run(owner,options=cfg,parentId=one['id'],intent='repeat')['evidence']
    assert one['seed']==two['seed'] and len(set(codes))==2


def test_repeated_model_tasks_are_still_bound_to_the_initial_profile(owner,monkeypatch):
    orig=P.MP.resolve_profile
    responses=[]
    def invoke(**kw):
        responses.append(kw['model'])
        monkeypatch.setattr(P.MP,'resolve_profile',lambda *a,**k:dict(orig(*a,**k),confidence='changed'))
        return dict(text='OK',promptTokens=12,completionTokens=2)
    monkeypatch.setattr(PB,'_http_call',invoke)
    d=run(owner,preset='quick',endpoint=LOCAL,identity=False,tokenizer=True,reasoning=True)
    assert d['evidence']['referenceChanged'] and d['evidence']['ledger']['stop']=='reference_changed'
    assert not d['result']['canSaveTrustedBaseline'] and not d['evidence']['tasks']


def test_complete_media_rescore_then_reject_changed_answer(document):
    raw=document['evidence']
    rows=[r for r in raw['media'] if r['id']!='primitives']
    answers=[dict(attemptId=x['attemptId'],text=json.dumps(SP.service_oracle(x['id'],raw['seed'])['expected'])) for x in rows]
    local=dict(id=raw['id'],reference=raw['plan']['reference'],media=answers)
    assert '媒体' in FV.verify(document,local=local)['L3']
    answers[0]['text']='{}'
    with pytest.raises(ValueError):
        FV.verify(document,local=local)


def test_partial_local_media_rescore_is_not_full_evidence(document):
    raw=document['evidence']
    with pytest.raises(ValueError):
        FV.verify(document,local=dict(id=raw['id'],reference=raw['plan']['reference'],media=[]))


def test_readable_report_has_seven_answers_and_explicit_missingness(owner):
    d=run(owner,preset='quick')
    report=d['text']
    for i,heading in enumerate(('最近候选','声明一致性','具体版本','路由','能力表现','上下文','证据'),1):
        assert f'{i}. {heading}：' in report
    assert '5. 能力表现：未检测' in report and '演示' in report
    assert '估计费用 未知' in report and '完整计量 0 次' in report
    assert '输入/输出 未知 / 未知' in report and '上次：' in report
    assert d['result']['context']['objectId'] in report
    assert '本机校验不认证' in report


def test_readable_partial_has_counts_and_charged_failure(owner,monkeypatch):
    def reply(**kw):
        return dict(text='{}',responseModel=kw['model'],truncated=True)
    monkeypatch.setattr(PB,'_http_call',reply)
    d=run(owner,endpoint=LOCAL,preset='quick',identity=False,reasoning=True,maxRequests=2)
    s=d['text']
    assert '能力表现：可判 0/4，通过 0，未通过或待核 0，缺测 4' in s
    assert '实际传输尝试 2 次' in s and '缺测：推理能力' in s
    assert '具体版本：未检测' in s and '最近候选：未检测' in s


@pytest.mark.parametrize('change',[dict(provider='different'),dict(providerId='other'),
        dict(channel='http:other'),dict(apiKey='local-placeholder-B'),dict(auditDeployment='region-b'),
        dict(groupId='wrong-group',groupModelId='wrong-subgroup'),dict(reasoning='high'),
        dict(endpoint='https://192.0.2.9/v1')])
def test_legacy_pair_wrong_origin_rejected_before_billing(owner,change,monkeypatch):
    # The simulation transport never accesses the supplied URL. Paired comparisons must
    # still not be transferable to another environment of the same product.
    p=dict(model=MODEL,engine='dubias',sixChecks=True,includeTokenizer=False)
    first=owner.run_identification(p)
    def no_sampling(*a,**kw):
        pytest.fail('must reject before scheduling the first challenge')
    monkeypatch.setattr(SC,'sample_set',no_sampling)
    with pytest.raises(ValueError,match='同题对照'):
        owner.run_identification(dict(p,pairRunId=first['id'],**change))


def test_legacy_skips_single_model_knowledge_and_counts_only_useful_work(owner,monkeypatch):
    model=P.DEMO_MODELS[2]
    calls=[]
    def respond(**kw):
        calls.append(kw['prompt'])
        return dict(text='{}',responseModel=model)
    monkeypatch.setattr(PB,'_http_call',respond)
    p=dict(endpoint=LOCAL,engine='dubias',model=model,sixChecks=True)
    r=owner.run_identification(p,record=False)
    assert r['audit']['knowledge'] is None
    assert r['audit']['limit']==len(calls)==r['transportBudget']['attempts']==31
    assert SC.combined_limit(p)==31
    assert not any('知识' in x['stage'] for x in r['audit']['observations'])
    assert '参考不足' in r['audit']['knowledgeNote']


@pytest.mark.parametrize('media,total,extra',[(P.MEDIA[:4],49,12),(P.MEDIA,50,13)])
def test_legacy_demo_retains_nonbillable_extra_examples(owner,media,total,extra):
    p=dict(engine='dubias',model=P.DEMO_MODELS[2],simScenario='gpt63_match',
           sixChecks=True,includeSpecific=True,includePollution=True,selectedProbes=list(media))
    r=owner.run_identification(p,record=False)
    assert r['audit']['limit']==r['audit']['requests']==total
    assert r['transportBudget']['attempts']==0
    assert r['audit']['mainRequests']==37 and r['audit']['extraLimit']==extra


def test_legacy_sessions_are_not_shared_across_numerical_challenges(owner,monkeypatch):
    sessions=[]
    def stub(**kw):
        sessions.append(kw['session_id'])
        return dict(text='{}',responseModel=kw['model'])
    monkeypatch.setattr(PB,'_http_call',stub)
    monkeypatch.setattr(PB,'_is_opencode_url',lambda u:True)
    owner.run_identification(dict(engine='dubias',sixChecks=True,model=MODEL,
                             includeTokenizer=False,endpoint=LOCAL),record=False)
    assert len(set(sessions))==len(sessions)==20 and all(sessions)


def legacy_collect(owner,monkeypatch,case):
    from tests_service_history import STUB
    from verify_report import verify
    label=P.DEMO_MODELS[2]
    seq=SC.sample_set(owner,'',label)+SC.sample_set(owner,'',label,True)
    iterator=iter(enumerate(seq))
    def challenge(count):
        return [dict(prompt=str(i),expected_count=x['expected_count']) for i,x in (next(iterator) for _ in range(count))]
    def invoke(**opts):
        i=int(opts['prompt'])
        nums=DD.parse_numbers(seq[i]['text'])
        if case!='fixture':
            nums[25]=(nums[25]+5)%355+1
        doc=dict(text=' '.join(map(str,nums)),responseModel=opts['model'],
            wireFormat='openai:text',replyIdDigest=E.sha('batch-'+str(i)),
            promptTokens=45,completionTokens=1252,systemFingerprint='unit-wire')
        if not i:
            if case in ('replyIdDigest','responseModel'):
                doc.pop(case)
            elif case=='duplicate-id':
                doc['replyIdDigest']=E.sha('batch-1')
            elif case=='unexpected-model':
                doc['responseModel']=ALT
            elif case=='changed-deployment':
                doc['systemFingerprint']='different'
            elif case in ('terminalUnreported','protocolMismatch'):
                doc[case]=True
        return doc
    monkeypatch.setattr(PB,'_http_call',invoke)
    monkeypatch.setattr(DD,'generate_dubias_challenges',challenge)
    r=owner.run_identification(dict(model=label,versionCheck=True,versionBudget=6,engine='dubias',
                      endpoint=STUB),allow_network=True)
    assert verify(dict(record=r['evidenceJSON'],sha256=r['evidenceDigest']))
    return r


@pytest.mark.parametrize('case',['fixture','replyIdDigest','responseModel','unexpected-model','duplicate-id',
                                  'changed-deployment','terminalUnreported','protocolMismatch'])
def test_legacy_routing_quarantines_unbound_http_before_history(owner,monkeypatch,case):
    r=legacy_collect(owner,monkeypatch,case)
    a=r['versionAudit']
    assert not a['rounds'][-1]['eligible'] and a['risk']['n']==0
    assert a['rounds'][-1]['independent']==0 and r['independentCount']==0
    assert not any(s['canAuditRouting'] for s in r['samples'])
    assert r['verdict']!='MATCHED_CLAIMED' and not r['canSnapshot']
    assert a['diagnosticOnly'] and not a['trend']['current']
    assert a['coverage']['diagnosticOnly'] and a['eligibleTotal']==0
    assert r['versionReview']['status']!='supported'
    assert AS.manage(AS.path_for(owner),'list')['sessions'][0]['n']==0
    assert 'unit-wire' not in r['evidenceJSON']


def test_legacy_bound_http_still_works_and_never_uses_quarantine(owner,monkeypatch):
    unbound=legacy_collect(owner,monkeypatch,'replyIdDigest')
    clean=legacy_collect(owner,monkeypatch,'clean')
    d=clean['versionAudit']
    assert d['session']!=unbound['versionAudit']['session']
    assert d['risk']['n']==6 and len(d['rounds'])==1 and d['total']==6
    assert clean['independentCount']==6 and d['risk']['level']=='clear'


def reviewed_bank(owner,params):
    from tests_service_algorithms import knowledge
    target=O.plan(owner,params,live=True).context.channelId
    bank=knowledge()
    for x in bank['records']:
        x['model']={'unit-a':MODEL,'unit-b':ALT}[x['model']]
    path=E.store_path(owner).with_name('reviewed-knowledge.json')
    path.write_text(json.dumps(dict(bank=bank,targetId=target,reviewedDigest=E.digest(bank))),encoding='utf8')
    return path,E.digest(bank)


def test_reviewed_bank_pinned_to_sampling_scope_and_run(owner):
    from tests_service_history import STUB
    p=dict(model=MODEL,endpoint=STUB,knowledge=True)
    before=O.plan(owner,p,live=True)
    path,digest=reviewed_bank(owner,p)
    after=O.plan(owner,p,live=True)
    assert after.public['knowledgeDigest']==digest and after.public['parts']['knowledge']==1
    assert after.context.channelId==before.context.channelId
    assert after.context.objectId!=before.context.objectId
    assert after.public['design']['knowledgeDigest']==digest
    runner=O.Run(owner,after,p)
    assert runner.unchanged()
    path.write_text('{}')
    assert not runner.unchanged() and runner.raw['referenceChanged']
    assert runner.meter.snapshot()['stop']=='reference_changed'


def test_unbound_knowledge_reference_never_authorizes_rehashed_plan(owner):
    p=O.plan(owner,dict(model=MODEL)).public
    p['knowledgeDigest']='0'*64
    p['planId']=E.digest({k:v for k,v in p.items() if k!='planId'})
    with pytest.raises(ValueError,match='知识'):
        FV._plan(p)


def test_changed_reviewed_bank_blocks_trusted_pin(owner):
    from tests_service_history import STUB,CLEAN
    p=dict(model=CLEAN,endpoint=STUB,provider='tests',knowledge=True)
    path,_=reviewed_bank(owner,p)
    doc=synthetic(owner,knowledge=True)
    assert doc['evidence']['plan']['knowledgeDigest'] and doc['result']['canSaveTrustedBaseline']
    path.write_text('{}')
    with pytest.raises(ValueError,match='可信基线'):
        H.pin(owner,pin(doc,tier='trusted'))


def contrast_run(owner,monkeypatch,case='oppose',repeat=False):
    """Fictitious values and an ephemeral reviewed file, never installed as a reference."""
    from tests_service_algorithms import knowledge
    from tests_service_history import STUB,CLEAN
    p=dict(model=CLEAN,endpoint=STUB,numericBudget=6,provider='tests',routing=True,knowledge=True,
           reasoning=False,tools=False,tokenizer=False,context=False,media=False)
    target=O.plan(owner,p,live=True).context.channelId
    bank=knowledge()
    for x in bank['records']:
        x['model']={'unit-a':CLEAN,'unit-b':'gpt-6.2-astra'}[x['model']]
    path=E.store_path(owner).with_name('reviewed-knowledge.json')
    path.write_text(json.dumps(dict(bank=bank,targetId=target,reviewedDigest=E.digest(bank))),encoding='utf8')
    data=SC.sample_set(owner,'',CLEAN)+SC.sample_set(owner,'',CLEAN,True)
    cursor=iter(enumerate(data))
    def challenge(count):
        return [dict(prompt=str(i),expected_count=x['expected_count']) for i,x in (next(cursor) for _ in range(count))]
    def invoke(**opts):
        numeric=opts['prompt'].isdigit()
        if numeric:
            i=int(opts['prompt'])
            nums=DD.parse_numbers(data[i]['text'])
            if case!='fixture':
                nums[25]=(nums[25]+5)%355+1
            reply=' '.join(map(str,nums))
        else:
            assert opts['temperature']==0 and opts['max_tokens']==256
            i=6 if case!='replay-id' else 0
            reply={'agree':'[10,10]','ambiguous':'[10,20]','bad':'[1,null]'}.get(case,'[20,20]')
        return dict(text=reply,responseModel=CLEAN,wireFormat='openai:text',replyIdDigest=E.sha('batch'+str(i)),
                    promptTokens=80,completionTokens=50,truncated=not numeric and case=='truncated',
                    terminalUnreported=not numeric and case=='no-terminal')
    monkeypatch.setattr(DD,'generate_dubias_challenges',challenge)
    monkeypatch.setattr(PB,'_http_call',invoke)
    d=run(owner,live=True,options=p)
    if repeat:
        cursor=iter(enumerate(data))
        return run(owner,live=True,options=p)
    return d


@pytest.mark.parametrize('case',['fixture','replay-positions'])
def test_no_extra_knowledge_dispatch_for_ineligible_source(owner,monkeypatch,case):
    doc=contrast_run(owner,monkeypatch,case,repeat=case=='replay-positions')
    assert doc['evidence']['plan']['parts']['knowledge']==1
    assert doc['evidence']['ledger']['attempts']==6
    assert doc['evidence']['knowledge'] is None
    assert not doc['result']['canSaveTrustedBaseline']


@pytest.mark.parametrize('case',['replay-id','bad','truncated','no-terminal'])
def test_inconclusive_knowledge_never_vetoes_or_approves(owner,monkeypatch,case):
    doc=contrast_run(owner,monkeypatch,case)
    proof=doc['result']['identity']['review']['knowledge']
    assert proof['status']=='缺测' and not proof['opposes']
    assert 'knowledge' in doc['result']['missing'] and 'knowledge' not in doc['result']['anomalies']
    assert not doc['result']['canSaveTrustedBaseline']
    assert doc['evidence']['ledger']['attempts']==7 and '有反向证据' not in doc['text']


@pytest.mark.parametrize('case,counts',[('oppose',[0,2]),('agree',[2,0]),('ambiguous',[1,1])])
def test_reviewed_pair_never_supplies_affirmative_identity(owner,monkeypatch,case,counts):
    doc=contrast_run(owner,monkeypatch,case)
    k=doc['evidence']['knowledge']
    assert k['matches']==counts and k['opposes']==(case=='oppose')
    assert doc['evidence']['ledger']['attempts']==7
    assert k['attemptId']==doc['evidence']['ledger']['entries'][-1]['attemptId']
    assert k['pair']==doc['evidence']['numeric']['review']['pair']
    assert k['questionDigest'] and len(k['outcomes'])==k['count']==2
    assert ('knowledge' in doc['result']['anomalies'])==(case=='oppose')
    assert 'unit one' not in E.canonical(doc)
    if case=='oppose':
        assert not doc['result']['identity']['versionSupported']
    else:
        raw=deepcopy(doc['evidence'])
        raw['numeric']['rows'][0]['issues'].append('short')
        assert not R.derive(raw)['identity']['versionSupported']


@pytest.mark.parametrize('change',['wrong-attempt','wrong-count','wrong-pair','wrong-total','bad-vector','missing'])
def test_knowledge_recompute_even_after_rebuild(owner,monkeypatch,change):
    doc=contrast_run(owner,monkeypatch)
    raw=deepcopy(doc['evidence'])
    k=raw['knowledge']
    if change=='wrong-attempt':
        k['attemptId']=raw['ledger']['entries'][0]['attemptId']
    elif change=='wrong-count':
        k.update(matches=[2,0],opposes=False)
    elif change=='wrong-pair':
        k['pair']=['else','other']
    elif change=='wrong-total':
        k['count']=3
    elif change=='bad-vector':
        k['outcomes']=['invalid','invalid']
    elif change=='missing':
        raw['knowledge']=None
    with pytest.raises(ValueError,match='知识'):
        FV.verify(R.build(raw))
