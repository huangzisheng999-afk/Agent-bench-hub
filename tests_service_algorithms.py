"""Admission and calibration tests. Passing here says nothing about production accuracy."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
from itertools import combinations
import json
import math
import random

import pytest

import audit_risk as Risk
import audit_timeline as T
import fingerprint_analysis as A
import fingerprint_evidence as E
import fingerprint_orchestrator as O
import fingerprint_plan as P
import fingerprint_registry as G
import fingerprint_verify as FV
import model_identifier as MI
import probe_runner as PB
import six_checks as SC
import version_verifier as V
from tests_service_foundations import MODEL,ALT,LOCAL,owner,examples
from tests_service_execution import run
from tests_service_history import synthetic
from tests_version_audit import row
from tools.fingerprint_references import admit
import evaluate_service_offline as experiment


def knowledge():
    # Synthetic *unit* domain only. Never written to the installed reference location.
    rows=[]
    for mid in ('unit-a','unit-b'):
        for split in G.SPLITS:
            for index in range(3):
                for question in ('unit one','unit two'):
                    rows.append(dict(model=mid,split=split,group=f'{split}-{index}',question=question,
                        origin='independent',sampleId=str(len(rows)+1),source=E.sha('unit-source'),
                        value=10 if mid=='unit-a' else 20,domain='math',date='2026-07-12',environment='unit',
                        protocol='openai',order='forward' if index!=1 else 'reverse'))
    return dict(records=rows,schema=G.KNOWLEDGE_FORMAT,attribution='generated tests',license='test only',
                environment='unit',protocol='openai')


def test_full_reference_coverage_report(owner):
    ds=G.inventory(owner)
    assert ds['numeric']==89 and ds['behavioral']==161
    assert ds['knowledge']['histogram']=={0:3914,1:2}
    assert ds['knowledge']['usable']==0 and ds['independentlyValidated']==0
    assert all(not x['validated'] and x['grade'] in ('B','C') for x in ds['records'])


def test_all_pairs_have_unique_coverage_rows(owner):
    ids=tuple(owner.dubias.model_ids)
    grid=G.coverage(ids,SC.ref_hash(SC.KBF))
    assert len({(x['left'],x['right']) for x in grid})==math.comb(len(ids),2)
    assert all(x['common']>=x['distinct'] for x in grid)
    special=next(x for x in grid if {x['left'],x['right']}=={MODEL,ALT})
    assert not special['leftReference'] and not special['rightReference'] and not special['eligible']


@pytest.mark.parametrize('bad',['license','attribution','schema','environment','protocol','self','origin','split',
                              'sample-id','date','group','wrong-order','same-order','nonfinite','bool','weak',
                              'one-question','blind-failure','wrong-env','wrong-protocol','no-enrollment','short','unknown-domain'])
def test_external_knowledge_gate_rejects_leakage_and_weak_controls(bad):
    doc=knowledge()
    a=doc['records'][0]
    if bad in ('license','attribution','schema','environment','protocol'):
        doc[bad]=''
    elif bad=='self':
        a['source']=E.sha('target')
    elif bad=='origin':
        a['origin']='tested-channel'
    elif bad=='split':
        a['split']='development'
    elif bad=='sample-id':
        a['sampleId']=doc['records'][1]['sampleId']
    elif bad=='date':
        a['date']='not-a-date'
    elif bad=='group':
        a['group']='blind-0'
    elif bad=='wrong-order':
        a['order']='unknown'
    elif bad=='same-order':
        for x in doc['records']:
            x['order']='forward'
    elif bad=='nonfinite':
        a['value']=float('nan')
    elif bad=='bool':
        a['value']=True
    elif bad=='weak':
        for x in doc['records']:
            x['value']=10
    elif bad=='one-question':
        doc['records']=[x for x in doc['records'] if x['question']=='unit one']
    elif bad=='blind-failure':
        next(x for x in doc['records'] if x['split']=='blind')['value']+=2
    elif bad=='wrong-env':
        a['environment']='mixed-template'
    elif bad=='wrong-protocol':
        a['protocol']='responses'
    elif bad=='no-enrollment':
        doc['records']=[x for x in doc['records'] if x['split']!='enrollment']
    elif bad=='short':
        doc['records'].pop()
    else:
        a['domain']='unsupported'
    with pytest.raises(ValueError):
        G.validate_knowledge(doc,target_id=E.sha('target'))


def test_reviewed_reference_is_bound_to_target_protocol_and_digest(owner,tmp_path):
    source=tmp_path/'unit-source.json'
    source.write_text(json.dumps(knowledge()),encoding='utf8')
    dest=tmp_path/'reviewed-knowledge.json'
    target=E.sha('target')
    assert admit(source,target,dest)['usable']==1
    refs,digest,_=G.knowledge(owner,target,'openai')
    assert len(V.contrast(['unit-a','unit-b'],refs.get))==2
    assert digest==E.digest(knowledge())
    assert not G.knowledge(owner,target,'responses')[0]
    assert not G.knowledge(owner,E.sha('another'),'openai')[0]
    with pytest.raises(FileExistsError):
        admit(source,target,dest)
    dest.write_text(dest.read_text(encoding='utf8').replace('unit one','different'),encoding='utf8')
    assert not G.knowledge(owner,target,'openai')[0]


def test_only_two_or_more_contrasts_can_oppose():
    refs=G.validate_knowledge(knowledge())
    pair=V.contrast(['unit-a','unit-b'],refs.get)
    assert V.check_knowledge(pair,lambda *a,**k:dict(text='[20,20]'))['opposes']
    assert not V.check_knowledge(pair,lambda *a,**k:dict(text='[10,20]'))['opposes']
    assert not V.check_knowledge(pair,lambda *a,**k:dict(text='[true,20]'))['opposes']
    assert not V.check_knowledge(pair,lambda *a,**k:dict(text='[20,20]',truncated=True))['opposes']


@pytest.mark.parametrize('n',[3,6,12,18,30,60])
def test_one_budget_not_three_identity_requests(owner,n):
    p=O.plan(owner,dict(model=MODEL,numericBudget=n,endpoint=LOCAL,preset='standard')).public
    assert p['parts']['numbers']==p['design']['numbers']==n
    assert p['parts']['knowledge']==0 and p['forecast']['maxTransmissions']==sum(p['parts'].values())


@pytest.mark.parametrize('key,value',[('numericBudget',7),('numericBudget',True),('rounds',5),('maxRequests',0),
             ('engine','fallback'),('selectedProbes',['x']),('selectedPollution',['c2_drift','c2_drift']),
             ('retentionDepth','auto'),('preset','custom'),('identity','false'),('allowFilesApi',1)])
def test_invalid_plan_does_not_dispatch(owner,key,value):
    with pytest.raises(ValueError):
        O.plan(owner,dict(model=MODEL,**{key:value}))


def test_unlisted_model_does_not_substitute_other_demo(owner):
    p=O.plan(owner,dict(model='unit-unknown')).public
    assert p['model']=='unit-unknown' and not p['matched']
    assert p['parts']['numbers']==0 and not p['parts']['knowledge']
    with pytest.raises(ValueError):
        O.plan(owner,dict(model='unit-unknown',preset='quick'))


@pytest.mark.parametrize('suffix',['?key=unit','#fragment'])
def test_parameters_not_accepted_as_endpoint(owner,suffix):
    with pytest.raises(ValueError):
        O.plan(owner,dict(model=MODEL,endpoint=LOCAL+suffix))


def test_fixed_gemini_model_path_cannot_override_claim(owner):
    with pytest.raises(ValueError,match='型号'):
        O.plan(owner,dict(model=MODEL,protocol='gemini',endpoint=LOCAL+'/models/other:generateContent'))


def test_no_alias_upgrade_on_supported_behavior(owner):
    d=synthetic(owner,label=MODEL,claim='deepseek-flash')
    assert d['result']['context']['alias']!='exact' and not d['result']['identity']['versionSupported']
    assert not d['result']['canSaveTrustedBaseline']


def test_candidate_list_is_blind_to_claim(owner,examples):
    a=A.numeric(owner.dubias,examples,MODEL)
    b=A.numeric(owner.dubias,examples,ALT)
    assert a['ranks']==b['ranks'] and a['review']==b['review']
    assert A.rankings(a)==A.rankings(b)


def test_manual_does_not_recycle_pamela_calibration(owner):
    m='anthropic/claude-opus-4'
    p=O.plan(owner,dict(mode='desktop',client='codex',engine='pamela',model=m,preset='quick')).public
    assert not p['upstreamDistribution'] and p['parts']['distribution']==20
    assert p['budget']['limit']==p['forecast']['maxTransmissions']==0


def test_alternate_protocol_has_no_official_js_threshold(owner,monkeypatch):
    mid='anthropic/claude-opus-4'
    monkeypatch.setattr(PB,'_http_call',lambda **kw:dict(text='CAT'))
    d=run(owner,model=mid,protocol='responses',endpoint=LOCAL,engine='pamela',preset='quick')
    assert d['result']['distribution']['valid']==20
    assert d['result']['distribution']['threshold'] is None
    assert d['result']['distribution']['ranked']


def test_distribution_missing_cells_not_extrapolated(owner):
    d=run(owner,model='anthropic/claude-opus-4',preset='quick',maxRequests=2)
    result=d['result']['distribution']
    assert result['valid']==2 and not result['eligible'] and not result['complete'] and 'distribution' in d['result']['missing']


def test_behavioral_private_enrollment_never_overrides_public(owner):
    mid='anthropic/claude-opus-4'
    cells=owner.pamela['models'][mid]
    owner.custom_models['user-test']=dict(cells=cells,channelId='abc')
    probes=list(MI.PAMELA_PROBES)
    comp=owner.compare_behavioral({k:x['counts'] for k,x in cells.items()},probes,public_only=True)
    assert 'user-test' not in {x['model'] for x in comp['matches']}
    assert 'user-test' not in owner._combined_behavioral_models(channel_id='other')


@pytest.mark.parametrize('positions,rate',[(3,.03),(30,.01),(60,.05),(100,.03),(150,.02),(300,.1),(600,.01)])
def test_sampler_coverage_is_not_detection(positions,rate):
    stats=Risk.coverage(positions,100,rate*100)
    assert stats['captures'][0]['chance']==pytest.approx(1-(1-rate)**positions,abs=1e-7)
    assert stats['conditionalDetection'] is None


def test_fixed_whole_replacement_is_not_partial_mixing():
    assert experiment.placements('fixed',30,100,random.Random(1))==[1]*30
    assert experiment.placements('recovery',30,20,random.Random(1))==[0]*12+[1]*6+[0]*12


@pytest.mark.parametrize('mode',experiment.MODES)
def test_panel_generator_rate_and_label_invariants(mode):
    rows=experiment.placements(mode,600,3,random.Random(22))
    assert len(rows)==600
    if mode!='iid':
        assert sum(x>0 for x in rows)==18
    assert len(set(rows))=={'three':3,'four':4}.get(mode,2)


def test_lagged_group_bound_requires_sufficient_independent_groups():
    assert experiment.upper(0,12)>.2
    assert not experiment.grouped(dict(m=[1,1,.01]),89,1)
    assert experiment.grouped(dict(m=[40,40,.1]),89,1)


def test_v2_signal_remains_visible_without_v3_alarm():
    x=row(0,hits=2)
    x.update(batchStatus='suspected')
    result=T.summarize([x],100,3)
    assert x['batchStatus']=='suspected' and not result['risk']['alarm']


def test_same_model_cannot_vote_twice_in_one_triple():
    bad=Risk.decide([row(0,hits=0)])
    assert not bad['alarm'] and bad['strong']==0


def test_every_prefix_matches_recorded_alarm_peak():
    sequence=[row(i,hits=6 if i==0 else 0) for i in range(4)]
    history=T.alarm_history(sequence)
    assert history['ever'] and history['peak']=='alarm' and history['firstPosition']==30
    assert not T.summarize(sequence,100,3)['risk']['alarm']
    assert history['firstAt']==history['lastAt']==sequence[0]['at']


def service_dist(owner,monkeypatch,*,seed=1,answer='CAT',bad='',**cfg):
    from tests_service_history import STUB
    from itertools import count
    ids=count()
    def fake(**kw):
        n=next(ids)
        return dict(text=answer,replyIdDigest='' if bad=='noId' else f'{seed}-{n if bad!="dupe" else 0}',
            responseModel='wrong-model' if bad=='name' else kw['model'],wireFormat='openai:text',
            systemFingerprint='A' if not n or bad!='deployment' else 'B',promptTokens=12,completionTokens=3)
    p=dict(preset='quick',model='anthropic/claude-opus-4',engine='pamela',endpoint=STUB,provider='tests')
    with monkeypatch.context() as m:
        m.setattr(PB,'_http_call',fake)
        return run(owner,live=True,options=dict(p,**cfg))


def local_id(doc,**updates):
    return dict(dict(id=doc['evidence']['id'],sha256=doc['sha256'],confirm=True),**updates)


def test_local_word_reference_separate_from_official_and_same_report(owner,monkeypatch):
    first=service_dist(owner,monkeypatch)
    assert first['result']['distribution']['canEnroll']
    official=E.digest(owner.pamela)
    with pytest.raises(ValueError):
        G.enroll_local(owner,local_id(first,confirm=False))
    with pytest.raises(ValueError):
        G.enroll_local(owner,local_id(first,sha256='x'))
    enrolled=G.enroll_local(owner,local_id(first))
    assert enrolled['grade']=='L' and enrolled['id'].startswith('local/')
    assert enrolled['id'] not in owner._combined_behavioral_models(channel_id=first['result']['context']['channelId'])
    assert 'CAT' not in owner.custom_bank_path.read_text(encoding='utf8')
    with pytest.raises(ValueError):
        G.enroll_local(owner,local_id(first))
    assert not G.compare_local(owner,local_id(first))['matches']
    same=service_dist(owner,monkeypatch,seed=2)
    shift=service_dist(owner,monkeypatch,seed=3,answer='BIRD')
    different=service_dist(owner,monkeypatch,seed=4,auditDeployment='different')
    assert G.compare_local(owner,local_id(same))['matches'][0]['meanJsd']==0
    assert G.compare_local(owner,local_id(shift))['matches'][0]['meanJsd']>0
    assert not G.compare_local(owner,local_id(different))['matches']
    assert E.digest(owner.pamela)==official
    assert owner.delete_custom_model(enrolled['id'])
    assert not G.compare_local(owner,local_id(same))['matches']


@pytest.mark.parametrize('bad',['noId','dupe','name','deployment','replay','short','demo','one','loopback'])
def test_local_word_reference_refuses_incompatible_source(owner,monkeypatch,bad):
    if bad=='demo':
        d=run(owner,model='anthropic/claude-opus-4',engine='pamela',preset='quick')
    else:
        if bad=='replay':service_dist(owner,monkeypatch)
        extra={'one':{'samplesPerCell':1},'short':{'maxRequests':3},'loopback':{'endpoint':LOCAL}}.get(bad,{})
        d=service_dist(owner,monkeypatch,bad=bad,**extra)
    assert not d['result']['distribution']['canEnroll']
    with pytest.raises(ValueError):
        G.enroll_local(owner,local_id(d))
    assert not owner.custom_models


def test_behavioral_duplicates_are_not_eligible_after_parallel_retries(owner,monkeypatch):
    d=service_dist(owner,monkeypatch,bad='dupe')
    assert d['result']['distribution']['valid']==1
    assert sum(x['duplicate'] for x in d['result']['otherSamples'])==19


@pytest.mark.parametrize('damage',['sameAttempt','cells','miscount','eligible','perCell','falseRank'])
def test_distribution_replay_refuses_rewritten_measurements(owner,monkeypatch,damage):
    import fingerprint_report as R
    d=service_dist(owner,monkeypatch)
    raw=d['evidence']
    dist=raw['distribution']
    if damage=='sameAttempt':
        dist['records'][4]['attemptId']=dist['records'][0]['attemptId']
    elif damage=='cells':
        dist['counts'].pop(dist['records'][0]['cell'])
    elif damage=='miscount':
        dist['records'][0]['scoredDigest']=None
    elif damage=='eligible':
        dist['uniqueRequests']=False
    elif damage=='perCell':
        dist['design']='8x10'
    elif damage=='falseRank':
        dist['ranked'][0]['meanJsd']=21.
    with pytest.raises(ValueError):
        FV.verify(R.build(raw))


def test_periodic_majority_pattern_requires_several_whole_blocks():
    def view(pattern):
        return T.events([dict(at=f'2026-11-02T{2+i:02d}:00:00+08:00',eligible=bool(x),identity=x,
            independent=6,warnings=[]) for i,x in enumerate(pattern)])
    assert view('ABABABAB')['periodicity']['period']==2
    assert view('AAABAAABAAAB')['periodicity']['period']==4
    for pattern in ('ABAB','AAAAAAAA','ABBAAB','AAABAAACAAAB',['A','B',None,'A','B','A','B','A','B']):
        assert view(pattern)['periodicity'] is None


def test_held_alarm_is_not_a_new_checkpoint():
    rows=[row(i,n=30,hits=18) for i in range(2)]
    rows[1]['eligible']=False
    h=T.alarm_history(rows)
    assert h['ever'] and h['lastAt']==rows[0]['at'] and len(h['checkpoints'])==1


def test_reference_inventory_runs_from_source_allowlist_alone(tmp_path):
    """The checkout previously masked a missing tools/banks.json in the source ZIP."""
    import csv
    import os
    from pathlib import Path
    import shutil
    import subprocess
    import sys

    from build_release import files

    root = Path(__file__).resolve().parent
    staged = tmp_path / 'Bench 查验'
    # No Git, checkout paths, evidence directories or native binaries available to this tool.
    source = set(files('source', include_host=False))
    runtime = set(files('runtime', include_host=False))
    assert {'tools/fingerprint_references.py', 'tools/banks.json', 'release-files.txt'} <= source
    assert 'tools/banks.json' not in runtime
    for name in sorted(source):
        path = staged / name
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / name, path)
    env = dict(os.environ, AGENT_BENCH_HOME=str(tmp_path / 'home'), PYTHONPATH='')
    output = tmp_path / 'matrix'
    result = subprocess.run(
        [sys.executable, '-B', '-X', 'utf8', 'tools/fingerprint_references.py', 'inventory',
         '--out', str(output)],
        cwd=staged, env=env, encoding='utf8', check=True, capture_output=True, timeout=60,
    )
    summary = json.loads(result.stdout)
    manifest = json.loads((staged / 'tools/banks.json').read_text('utf8'))
    assert summary['pinned'] == len(manifest) > 0
    with (output / 'manifest.csv').open(encoding='utf-8-sig', newline='') as fp:
        rows = list(csv.DictReader(fp))
    assert {row['path'] for row in rows} <= runtime
    assert {row['path']: row['sha256'] for row in rows if row['pinned'] == 'True'} == {
        'app/data/' + name: digest for name, digest in manifest.items()
    }
    assert all((output / name).stat().st_size > 0 for name in ('coverage.csv', 'inventory.json', 'catalog.csv'))
