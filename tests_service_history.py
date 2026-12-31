"""SQLite scope, replay, plan approvals and report integrity. Synthetic transport only."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from unittest.mock import patch

import pytest

import dubias_detector as DD
import fingerprint_analysis as A
import fingerprint_evidence as E
import fingerprint_history as H
import fingerprint_orchestrator as O
import fingerprint_plan as P
import fingerprint_report as R
import fingerprint_verify as FV
import model_identifier as MI
import probe_runner as PB
import six_checks as SC
import verify_report as verify
from tests_service_foundations import MODEL,ALT,LOCAL,owner
from tests_service_execution import run

# Documentation-only address, always monkeypatched. Emulates a collector for admission tests,
# not a genuine observation, not calibration, and never written to the live user's history.
STUB='https://192.0.2.1/v1'
CLEAN=P.DEMO_MODELS[2]


def synthetic(owner,label=CLEAN,claim=None,variant=1,deploy='deployment-a',ids=None,**options):
    seq=SC.sample_set(owner,'',label)+SC.sample_set(owner,'',label,True)
    items=iter(enumerate(seq))
    def challenge(count):
        return [dict(prompt=str(i),expected_count=x['expected_count']) for i,x in (next(items) for _ in range(count))]
    def invoke(**opts):
        i=int(opts['prompt'])
        nums=DD.parse_numbers(seq[i]['text'])
        nums[25]=(nums[25]+4+variant)%355+1
        return dict(text=' '.join(map(str,nums)),responseModel=opts['model'],
            systemFingerprint=deploy[i] if isinstance(deploy,list) else deploy,
            replyIdDigest=f'fixture-{variant if ids is None else ids}-{i}',
            wireFormat='openai:text',promptTokens=45,completionTokens=1252)
    p=dict(model=claim or label,endpoint=STUB,numericBudget=6,routing=True,provider='tests',
           reasoning=False,tools=False,tokenizer=False,knowledge=False,context=False,media=False)
    p.update(options)
    with patch.object(PB,'_http_call',invoke),patch.object(DD,'generate_dubias_challenges',challenge):
        return run(owner,live=True,options=p)


def pin(doc,**updates):
    c=doc['result']['context']
    p={k:c[k] for k in ('group','channelId','objectId')}
    p.update(id=doc['evidence']['id'],model=c['claimedModel'],tier=doc['result']['snapshotTier'],sha256=doc['sha256'])
    return dict(p,**updates)


@pytest.fixture(scope='module')
def recorded(tmp_path_factory):
    base=tmp_path_factory.mktemp('service')
    engine=MI.ModelIdentifier(custom_bank_path=base/'custom.json',runs_store_path=base/'runs.json')
    return engine,run(engine)


@pytest.fixture(scope='module')
def trust(tmp_path_factory):
    base=tmp_path_factory.mktemp('trust')
    engine=MI.ModelIdentifier(custom_bank_path=base/'custom.json',runs_store_path=base/'runs.json')
    return engine,synthetic(engine)


@pytest.mark.parametrize('bad',[dict(channel='http:other'),dict(provider='transplant'),dict(model=ALT),
    dict(claimedModel=ALT),dict(groupId='not-the-source'),dict(group='digest'),dict(groupModelId='id'),
    dict(mode='desktop'),dict(source='http'),dict(objectId='different-object'),dict(channelId='changed-line'),
    dict(deploymentId='switched'),dict(endpointId='new'),dict(accountId='other-user'),
    dict(endpoint='alternate'),dict(apiKey='unrelated'),dict(target='not-a-source'),
    dict(client='not-the-client'),dict(sha256='tampered'),dict(protocol='gemini'),
    dict(tier='trusted'),dict(tier='observation'),dict(tier='pending')])
def test_pin_cannot_move_evidence_even_with_explicit_fields(recorded,bad):
    engine,doc=recorded
    before=H.load(engine,doc['evidence']['id'])
    with pytest.raises(ValueError):
        H.pin(engine,pin(doc,**bad))
    assert H.load(engine,doc['evidence']['id'])==before


def test_idempotent_demo_link_changes_only_index(owner):
    doc=run(owner,preset='quick')
    before=E.canonical(H.load(owner,doc['evidence']['id']))
    for _ in range(2):
        assert H.pin(owner,pin(doc))['tier']=='demo'
    assert E.canonical(H.load(owner,doc['evidence']['id']))==before
    assert H.history(owner,dict(tier='demo'))['total']==1 and H.history(owner,dict(tier='trusted'))['total']==0


def test_clear_evidence_allows_explicit_trust_not_automatic(owner):
    doc=synthetic(owner)
    assert doc['result']['canSaveTrustedBaseline']
    assert H.history(owner)['items'][0]['tiers']==['record']
    H.pin(owner,pin(doc,tier='trusted'))
    after=synthetic(owner,variant=2)
    assert after['result']['baseline']['reference']==doc['evidence']['id']
    assert after['result']['baseline']['comparable'] and after['result']['routing']['risk']['n']==12
    with pytest.raises(ValueError):
        H.pin(owner,pin(doc,tier='trusted'))


def test_conflicting_model_is_observation_not_anchor(owner):
    doc=synthetic(owner,claim=ALT)
    assert doc['result']['identity']['compatible'] is False
    assert H.pin(owner,pin(doc))['tier']=='observation'
    with pytest.raises(ValueError):
        H.pin(owner,pin(doc,tier='trusted'))


def test_response_id_replayed_across_different_text(owner):
    synthetic(owner,variant=1,ids='same')
    r=synthetic(owner,variant=2,ids='same')['result']
    assert r['independent']==0 and all(s['duplicate'] for s in r['samples'])
    assert r['routing']['risk']['n']==6 and not r['canSaveTrustedBaseline']


def test_reopen_and_archive_do_not_erase_replay_guard(owner):
    first=synthetic(owner)
    H.archive(owner,pin(first))
    reopened=MI.ModelIdentifier(custom_bank_path=owner.custom_bank_path,runs_store_path=owner.runs_store_path)
    again=synthetic(reopened,ids='novel')
    assert again['result']['independent']==again['result']['routing']['risk']['n']==0
    assert again['evidence']['prior']['offset']==1 and H.history(owner)['total']==2


def test_migration_a_b_a_does_not_pool_segments(owner):
    for i,deploy in enumerate(('host-a','host-b','host-a'),1):
        d=synthetic(owner,variant=i,deploy=deploy)
        assert d['result']['routing']['risk']['n']==6
        assert d['result']['history']['count']==i
    assert len(d['result']['history']['transitions'])==2
    assert not d['result']['baseline']['comparable'] and d['evidence']['prior']['offset']==2


def test_split_mid_run_downgrades_all_rows(owner):
    d=synthetic(owner,deploy=['a']*3+['b']*3)
    assert d['evidence']['environment']['changed'] and not d['result']['routing']['row']['eligible']
    assert d['result']['independent']==0 and not d['result']['identity']['primary']


@pytest.mark.parametrize('change',[dict(provider='other'),dict(apiKey='unrelated-account'),dict(claim=MODEL),
                                   dict(endpoint='https://192.0.2.2/v1')])
def test_distinct_channel_or_claim_never_inherits_decisions(owner,change):
    synthetic(owner)
    second=synthetic(owner,variant=2,**change)
    assert not second['evidence']['prior']['rounds'] and not second['evidence']['prior']['timeline']
    assert not second['result']['previous']['comparable']


def test_compare_missing_tasks_is_not_equality(recorded):
    _,doc=recorded
    prev=H.comparison(doc)
    prev.update(tokenizer=None,tasks=[],tools=[])
    e,r=doc['evidence'],doc['result']
    result=R.compare(e,r['context'],r['identity'],r['tokenizer'],prev)
    assert not result['comparable'] and result['label']=='缺少可比较证据'


def test_paired_task_reversal_and_gain(owner):
    doc=run(owner)
    prev=H.comparison(deepcopy(doc))
    prev['tasks'][0]['passed']=False
    e=deepcopy(doc['evidence'])
    e['tasks'][1]['passed']=False
    e['tasks'][2]['passed']=None
    r=doc['result']
    diff=R.compare(e,r['context'],r['identity'],r['tokenizer'],prev)
    assert diff['paired']['tasks']==dict(pairs=3,lost=1,gained=1,unpaired=1,deltaPct=0)
    e['seed']+=1
    assert not R.compare(e,r['context'],r['identity'],r['tokenizer'],prev)['paired']


def test_failed_finalize_rolls_back_replay_tokens(owner,monkeypatch):
    original=R.build
    monkeypatch.setattr(R,'build',lambda raw:(_ for _ in ()).throw(RuntimeError('write failed')))
    with pytest.raises(RuntimeError):
        synthetic(owner)
    assert H.history(owner)['total']==0
    monkeypatch.setattr(R,'build',original)
    assert synthetic(owner)['result']['independent']==6


def test_modified_local_record_rejected_for_trust(owner):
    doc=synthetic(owner)
    with closing(sqlite3.connect(E.store_path(owner))) as db,db:
        before=doc['sha256']
        doc['evidence']['seed']+=1
        doc['sha256']=E.digest({k:v for k,v in doc.items() if k!='sha256'})
        db.execute('UPDATE reports SET body=?',(E.canonical(doc),))
    assert before!=doc['sha256']
    with pytest.raises(ValueError,match='摘要'):
        H.pin(owner,pin(doc,tier='trusted'))


def test_history_filters_include_pagination_and_zero_results(owner):
    run(owner,preset='quick',provider='alpha')
    d=run(owner,preset='standard',model=ALT,provider='beta')
    idx=R.index(d)
    f={k:idx[k] for k in ('status','preset','provider','source','model','client','demo','alarm','channel','mode','protocol')}
    f.update(quality='B',to=idx['at'][:10])
    assert H.history(owner,f)['items'][0]['id']==d['evidence']['id']
    assert H.history(owner,dict(f,alarm=True))['total']==0
    assert H.history(owner,dict(f,**{'from':'2099-12-30'}))['total']==0
    assert H.history(owner,dict(offset=1,limit=1))['items'][0]['model']==MODEL
    with pytest.raises(ValueError):
        H.history(owner,dict(unrecognized='do not silently ignore'))


def test_increment_budget_excludes_completed_projects(owner):
    d=run(owner,maxRequests=17)
    rid=d['evidence']['id']
    planned=O.plan(owner,dict(model=MODEL,parentId=rid,intent='missing')).public
    assert planned['parts']['numbers']==planned['parts']['tokenizer']==0
    assert planned['budget']['maximum']<d['evidence']['plan']['budget']['maximum']
    second=run(owner,parentId=rid,intent='missing')
    assert second['evidence']['seed']==d['evidence']['seed']
    assert second['result']['independent']==0
    assert H.history(owner,dict(parentId=rid))['total']==1


@pytest.mark.parametrize('change',[dict(model=ALT),dict(provider='new'),dict(protocol='gemini'),dict(apiKey='changed'),
                                     dict(auditDeployment='different-template'),dict(reasoningMode='high')])
def test_increment_cannot_drift_to_different_source(recorded,change):
    engine,d=recorded
    p=dict(model=MODEL,parentId=d['evidence']['id'],intent='repeat')
    with pytest.raises(ValueError):
        O.plan(engine,dict(p,**change))


def test_retest_no_matching_items_rejected(recorded):
    engine,d=recorded
    with pytest.raises(ValueError):
        O.plan(engine,dict(model=MODEL,parentId=d['evidence']['id'],intent='anomalies'))


def test_wrong_type_or_oversized_limit_rejected(owner):
    with pytest.raises(ValueError):
        H.history(owner,dict(limit=600))
    with pytest.raises(ValueError):
        H.history(owner,dict(offset=True))


def reseal(doc):
    doc['sha256']=E.digest({k:v for k,v in doc.items() if k!='sha256'})
    return doc


def test_json_roundtrip_canonical(recorded):
    engine,d=recorded
    reopened=H.load(engine,d['evidence']['id'])
    response=verify.verify(reopened)
    assert response['L1'] and response['L2'] and response['L3'] is None and response['L4'] is None
    assert response['transmissions']==0 and response['requests']==len(d['evidence']['ledger']['entries'])


@pytest.mark.parametrize('edit',[
    'result.title','result.canSaveTrustedBaseline','result.valid','result.independent','result.samples.0.grade',
    'result.samples.0.source','result.samples.0.canSupportVersion','result.samples.0.objectId','result.context.channel',
    'result.identity.versionSupported','result.identity.primary','result.identity.openSet.rejected',
    'result.routing.v3Alarm','result.routing.v2Alert','result.routing.risk.n','result.routing.alarmHistory.ever',
    'result.history.firstAt','result.capabilities.media.missing','result.capabilities.reasoning.passed',
    'result.tokenizer.shared','result.baseline.label','evidence.ledger.attempts','evidence.ledger.entries.0.attemptId',
    'evidence.numeric.rows.1.expected','evidence.numeric.rows.0.accepted','evidence.plan.model',
    'evidence.plan.budget.maximum','evidence.plan.binding.channelId','evidence.ledger.entries.0.simulated',
    'evidence.numeric.review.batches.0.margin','evidence.numeric.rows.1.answerDigest','text'])
def test_rehashed_alterations_fail_rule_replay(recorded,edit):
    doc=deepcopy(recorded[1])
    path=edit.split('.')
    target=doc
    for component in path[:-1]:
        target=target[int(component)] if isinstance(target,list) else target[component]
    old=target[path[-1]]
    target[path[-1]]=not old if type(old) is bool else old+1 if type(old) in (float,int) else 'changed'
    reseal(doc)
    assert FV.verify(doc,level=1)['L1']
    with pytest.raises(ValueError):
        FV.verify(doc)


@pytest.mark.parametrize('incorrect',['refill','identity','attempt','source','request-count','budget','multimodal'])
def test_rebuilding_summaries_alone_does_not_validate_bad_measurements(recorded,incorrect):
    doc=deepcopy(recorded[1])
    raw=doc['evidence']
    ledger=raw['ledger']
    if incorrect=='refill':
        ledger['entries'][1].update(kind='refill')
        ledger['refills']=1
    elif incorrect=='identity':
        raw['numeric']['review']['pair'].reverse()
    elif incorrect=='attempt':
        raw['numeric']['rows'][1]['attemptId']='a1'
    elif incorrect=='source':
        raw['plan']['source']='http'
    elif incorrect=='request-count':
        ledger['entries'].pop()
    elif incorrect=='budget':
        raw['plan']['budget']['maximum']=10000
    elif incorrect=='multimodal':
        attempt=raw['media'][0]['attemptId']
        next(x for x in ledger['entries'] if x['attemptId']==attempt)['status']='truncated'
    raw['plan']['planId']=E.digest({k:v for k,v in raw['plan'].items() if k!='planId'})
    with pytest.raises(ValueError):
        FV.verify(R.build(raw))


def test_optional_exact_numerical_rescore(recorded):
    engine,d=recorded
    raw=d['evidence']
    examples=SC.sample_set(engine,'',MODEL)+SC.sample_set(engine,'',MODEL,True)
    restored=dict(id=raw['id'],reference=raw['plan']['reference'],
        numeric=[dict(c,attemptId=r['attemptId']) for c,r in zip(examples,raw['numeric']['rows'],strict=True)])
    assert FV.verify(d,local=restored)['L3'] and FV.verify(d)['L4'] is None
    restored['numeric'][0]['text']+=' 355'
    with pytest.raises(ValueError,match='重评分'):
        FV.verify(d,local=restored)


def test_tampered_prior_alarm_even_after_resealing(owner):
    synthetic(owner)
    second=synthetic(owner,variant=2)
    e=deepcopy(second['evidence'])
    e['prior']['timeline'][0].update(risk='alarm',alarm=True)
    with pytest.raises(ValueError,match='历史报警'):
        FV.verify(R.build(e))


def test_history_fuzzy_query_keeps_exact_model_and_integrity_checks(owner):
    first=run(owner,preset='quick',model=MODEL,provider='alpha')
    second=run(owner,preset='standard',model=ALT,provider='beta')
    H.pin(owner,pin(second))
    # Case-insensitive multi-token query matches partial model ID and report ID
    hit=H.history(owner,dict(query='1017 beta'))
    assert hit['total']==1 and hit['items'][0]['id']==second['evidence']['id']
    assert hit['items'][0]['tiers']==['demo']
    assert H.history(owner,dict(query=first['evidence']['id'][:12]))['items'][0]['id']==first['evidence']['id']
    assert H.history(owner,dict(query='nonexistent-model'))['total']==0
    # Exact model filter remains strict
    assert H.history(owner,dict(model='1017'))['total']==0
    assert H.history(owner,dict(model=ALT))['total']==1
    # Invalid query type is rejected
    with pytest.raises(ValueError):
        H.history(owner,dict(query=123))
    # Integrity check still fires during single-pass history collection
    with closing(sqlite3.connect(E.store_path(owner))) as db,db:
        db.execute("UPDATE integrity SET mac='00' WHERE area='controls' AND key=?",(second['evidence']['id'],))
    with pytest.raises(ValueError,match='损坏'):
        H.history(owner,dict(query='1017'))
