"""Restart tests model the actual host's temporary monitor home and separate live audit root."""
from __future__ import annotations

import json
from pathlib import Path
import pytest

import fingerprint_evidence as E
import fingerprint_history as H
import fingerprint_orchestrator as O
import fingerprint_verify as FV
import model_identifier as MI
import probe_runner as PB
import specific_probes as SP
from tests_service_execution import run
from tests_service_foundations import MODEL,LOCAL,owner


def launch(folder, instance):
    temp=folder/instance
    engine=MI.ModelIdentifier(custom_bank_path=temp/'custom-fingerprint-bank.json',
                              runs_store_path=temp/'ident-runs.json',follow_live_audit_home=True)
    engine.version_audit_path=folder/'live'/'version-audit.sqlite3'
    return engine


def test_separate_monitor_homes_do_not_lose_group_or_audit_identity(tmp_path):
    a=launch(tmp_path,'first')
    group=a.create_group('日常复查',channel='http:demo')
    model,_=a.create_group_model(group['id'],MODEL)
    cfg=dict(mode='http',providerId='demo',demo=True,model=MODEL,groupId=group['id'],
             groupModelId=model['id'],preset='quick',maxRequests=3)
    d=run(a,options=cfg)
    b=launch(tmp_path,'second')
    assert H.history(b)['total']==1 and E.salt_for(a)==E.salt_for(b)
    rid=d['evidence']['id']
    recovered=H.recipe(b,rid)
    assert recovered['parameters']['groupId']==group['id'] and not recovered['needsDeployment']
    again=run(b,options=recovered['parameters'],parentId=rid,intent='repeat')
    assert again['result']['context']['objectId']==d['result']['context']['objectId']
    assert again['result']['history']['count']==2
    assert H.load(a,rid)==d


def test_legacy_read_only_then_copy_on_write(tmp_path):
    old=tmp_path/'live'
    old.mkdir()
    data={
        'fingerprint-groups.json':dict(groups=[dict(id='old',name='旧分组',models=[
            dict(name=MODEL,id='m',snapshot={'runId':'legacy'},snapshots=[{'runId':'older'}])])]),
        'ident-runs.json':dict(runs=[dict(id='old',claimedModel=MODEL,canSnapshot=True)]),
        'ident-snapshots.json':dict(snapshots={'http:go':dict(runId='old')}),
        'specific-runs.json':dict(runs=[dict(id='old2',canSaveTrustedBaseline=True)])}
    for path,body in data.items():
        (old/path).write_text(json.dumps(body),encoding='utf8')
    before={n:(old/n).read_bytes() for n in data}
    a=launch(tmp_path,'first')
    assert not (old/'fingerprint-local-v1').exists()
    assert a.ident_runs[0]['historyTier']=='pending' and not a.ident_runs[0]['canSnapshot']
    assert a.specific_runs[0]['historyTier']=='pending' and not a.specific_runs[0]['canSaveTrustedBaseline']
    assert a.ident_snapshots['http:go']['tier']=='pending'
    assert a.list_groups('http:go')[0]['models'][0]['snapshot']['tier']=='pending'
    assert H.history(a,{'tier':'trusted'})['total']==0
    a.create_group('另一个环境',channel='http:demo')
    assert all((old/n).read_bytes()==v for n,v in before.items())
    b=launch(tmp_path,'second')
    assert {g['name'] for g in b.list_groups()}=={'旧分组','另一个环境'}
    assert b.groups_store_path.parent.name=='fingerprint-local-v1'


@pytest.mark.parametrize('content',[
    b'{broken',b'{"groups":null}',b'{"groups":[0]}',b'{"groups":[],"schemaVersion":8}',
    b'{"groups":[],"groups":[]}',b'{"groups":[{"id":"a","models":42}]}',
    b'{"groups":[{"id":"a","models":[{"snapshot":"bad"}]}]}',b'\xff'])
def test_damage_does_not_replace_original_with_empty_group_file(tmp_path,content):
    root=tmp_path/'live'
    root.mkdir()
    path=root/'fingerprint-groups.json'
    path.write_bytes(content)
    a=launch(tmp_path,'window')
    assert a.build_payload()['historyWarnings']
    with pytest.raises(ValueError):
        a.create_group('保留旧文件')
    assert not a.groups and not a.groups_store_path.exists() and path.read_bytes()==content


def test_other_window_change_is_not_silently_lost(tmp_path):
    a=launch(tmp_path,'a')
    b=launch(tmp_path,'b')
    g=a.create_group('来源甲')
    with pytest.raises(ValueError,match='其他窗口'):
        b.create_group('来源乙')
    assert not b.groups
    assert launch(tmp_path,'c').groups==[g]


def test_atomic_replace_failure_cannot_resurrect_or_remove_in_memory(tmp_path,monkeypatch):
    a=launch(tmp_path,'a')
    g=a.create_group('本机独立复核')
    a.create_group_model(g['id'],MODEL)
    before=a.groups_store_path.read_bytes()
    groups=a.list_groups()
    def fail(*_args):
        raise PermissionError('synthetic read only')
    monkeypatch.setattr(Path,'replace',fail)
    for action in (lambda:a.delete_group(g['id']),lambda:a.create_group('second'),
                   lambda:a.create_group_model(g['id'],'candidate'),
                   lambda:a.delete_group_model(g['id'],groups[0]['models'][0]['id'])):
        with pytest.raises(ValueError):
            action()
        assert a.list_groups()==groups and a.groups_store_path.read_bytes()==before


def test_live_home_cannot_be_retargeted_mid_session(tmp_path):
    a=launch(tmp_path,'first')
    with pytest.raises(ValueError):
        a.version_audit_path=tmp_path/'another'/'version-audit.sqlite3'
    assert E.store_path(a)==tmp_path/'live'/'service-audit.sqlite3'


def test_recipe_never_returns_account_material_or_private_deployment(tmp_path):
    a=launch(tmp_path,'first')
    d=run(a,model=MODEL,demo=True,providerId='demo',auditDeployment='private template label',
          maxRequests=4,inputPrice=1.5,outputPrice=4.5,maxSeconds=600)
    x=H.recipe(a,d['evidence']['id'])
    assert x['needsDeployment']
    assert not any(v in E.canonical(x) for v in ('endpoint','apiKey','private template label','accountId'))
    p=x['parameters']
    assert p['maxRequests']==4 and p['maxSeconds']==600 and p['inputPrice']==1.5
    with pytest.raises(ValueError):
        O.plan(a,dict(p,parentId=d['evidence']['id'],intent='repeat'))


def test_stale_group_is_not_assumed_to_be_an_automatic_group(tmp_path):
    a=launch(tmp_path,'window')
    g=a.create_group('临时标记',channel='http:demo')
    m,_=a.create_group_model(g['id'],MODEL)
    d=run(a,providerId='demo',demo=True,groupId=g['id'],groupModelId=m['id'],preset='quick')
    a.delete_group(g['id'])
    with pytest.raises(ValueError,match='分组'):
        H.recipe(a,d['evidence']['id'])
    assert H.load(a,d['evidence']['id'])==d


def test_only_failed_tool_slot_reuses_original_seed_and_order(owner,monkeypatch):
    calls=[]
    def invoke(**opts):
        calls.append(opts['prompt'])
        return dict(text='请提供编号' if len(calls)!=4 else 'not an answer')
    monkeypatch.setattr(PB,'_http_call',invoke)
    params=dict(endpoint=LOCAL,preset='quick',identity=False,tools=True)
    initial=run(owner,**params)
    r=initial['result']
    assert r['capabilities']['tools']['failed']==4
    second=run(owner,parentId=initial['evidence']['id'],intent='anomalies',**params)
    assert second['evidence']['plan']['parts']['tools']==4
    assert calls[6:]==[calls[i] for i in [0,1,3,4]]
    assert second['result']['previous']['paired']['tools']['pairs']==4


def test_missing_context_retest_selects_only_affected_round(owner,monkeypatch):
    replies=iter([dict(text='OK',promptTokens=12),dict(failure='timeout'),dict(text='OK',promptTokens=12)])
    monkeypatch.setattr(PB,'_http_call',lambda **k:next(replies))
    args=dict(endpoint=LOCAL,identity=False,context=True,selectedPollution=['c1_overhead'],
              preset='quick',rounds=2)
    first=run(owner,**args)
    assert first['result']['environment']['missing']==1
    second=run(owner,**args,parentId=first['evidence']['id'],intent='missing')
    assert second['evidence']['plan']['parts']['context']==1
    assert second['evidence']['context'][0]['group']==2
    assert second['result']['environment']['tested']==1


def test_unrecognized_private_target_fields_do_not_bypass_standard_plan(owner):
    plan=O.plan(owner,dict(model=MODEL,_targets={'tools':[],'reasoning':[],'media':[],'context':[]})).public
    assert plan['parts']['tools']==6 and plan['parts']['reasoning']==4
    assert len(plan['design']['slots']['context'])==6


def test_old_provider_syntax_is_an_exact_group_alias_not_a_fallback(owner):
    group=owner.create_group('旧界面',channel='http:custom:cp_13bc02af')
    member,_=owner.create_group_model(group['id'],MODEL)
    cfg=dict(mode='http',providerId='cp_13bc02af',model=MODEL,groupId=group['id'],groupModelId=member['id'])
    assert O.plan(owner,cfg).public['binding']['channel']=='http:cp_13bc02af'
    for other in ('cp_13bc02aa','custom','go','cp_13bc02af_extra'):
        with pytest.raises(ValueError):
            O.plan(owner,dict(cfg,providerId=other))
    assert owner.normalize_channel('http:custom:some-user')!='http:some-user'


@pytest.mark.parametrize('bad',['persist','activate','etag'])
def test_bad_update_cannot_switch_current_bank(owner,monkeypatch,bad):
    original={'active':{'commit':'fixture1'},'previous':None,'commitEtag':'original'}
    owner.bank_update_state=original.copy()
    detector=owner.dubias
    tok=owner.tok_bank
    def fail(*a):
        raise ValueError('write interrupted')
    if bad!='activate':
        monkeypatch.setattr(owner,'_save_bank_update_state',fail)
    else:
        def halfway(*a):
            owner.dubias=None
            raise ValueError('incomplete')
        monkeypatch.setattr(owner,'_apply_bank_entry',halfway)
    with pytest.raises(ValueError):
        if bad=='etag':
            owner._commit_bank_state(dict(original,commitEtag='other'))
        else:
            owner.rollback_dubias_bank()
    assert owner.bank_update_state==original
    assert owner.dubias is detector and owner.tok_bank is tok


def test_history_recheck_alarm_and_increment_filters(owner):
    d=run(owner,preset='quick')
    retry=run(owner,preset='quick',parentId=d['evidence']['id'],intent='repeat')
    assert H.history(owner,{'review':True,'historicalAlarm':False})['items'][0]['id']==retry['evidence']['id']
    assert H.history(owner,{'review':False,'v2Alert':False})['total']==1
    assert not H.history(owner,{'historicalAlarm':True})['items']
    for k in ('review','alarm','v2Alert','historicalAlarm','demo'):
        with pytest.raises(ValueError):
            H.history(owner,{k:'false'})


def test_same_size_and_mtime_replaced_reference_is_rechecked(tmp_path):
    import os
    import six_checks as SC
    p=tmp_path/'bank'
    p.write_bytes(b'baseline')
    state=p.stat()
    first=SC.ref_hash(p)
    new=tmp_path/'staged-bank'
    new.write_bytes(b'revision')
    os.utime(new,ns=(state.st_atime_ns,state.st_mtime_ns))
    new.replace(p)
    assert p.stat().st_mtime_ns==state.st_mtime_ns
    assert SC.ref_hash(p)!=first


@pytest.mark.parametrize('which',['links','boundaries','controls'])
def test_orphan_history_index_cannot_be_ignored(owner,which):
    d=run(owner,preset='quick')
    with H.transaction(owner,write=True) as db:
        if which=='controls':
            db.execute("INSERT INTO integrity VALUES ('controls','other','unbacked')")
        else:
            db.execute('INSERT INTO '+which+' VALUES (?,?,?)',('other','archive',d['evidence']['at']))
    with pytest.raises(ValueError):
        H.history(owner)


def test_too_many_queries_are_not_issued_per_record(owner):
    import copy, uuid
    d=run(owner,preset='quick')
    for _ in range(10):
        H.store(owner,dict(copy.deepcopy(d['evidence']),id='audit-'+uuid.uuid4().hex))
    salt=E.salt_for(owner)
    with H.transaction(owner) as db:
        trace=[]
        db.set_trace_callback(trace.append)
        H._check(db,salt)
        db.set_trace_callback(None)
    assert len(trace)<=10
