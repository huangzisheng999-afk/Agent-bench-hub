"""Guided desktop sessions, attachment delivery, owned pack safety and contextual controls."""
from __future__ import annotations

import json
from pathlib import Path
import re
import struct
import wave
import io

import pytest

import bench_fingerprint_mcp as MCP
import context_pollution as CP
import fingerprint_guide as G
import fingerprint_history as H
import fingerprint_orchestrator as O
import fingerprint_verify as FV
import media_oracles as MO
import model_profiles as MP
import probe_runner as PB
import specific_probes as SP
from tests_service_foundations import MODEL,ALT,LOCAL,owner,examples
from tests_service_execution import run

ASTRA='gpt-6.3-astra'


@pytest.fixture
def guide(owner,tmp_path):
    p=dict(mode='desktop',client='codex',model=ASTRA,selectedProbes=['image','video_av_sync','audio','pdf'])
    ready=O.plan(owner,p)
    return G.Guide(owner,ready,dict(p,planId=ready.public['planId']),tmp_path)


def request(guide,action,**kw):
    s=guide.state()
    req={k:s[k] for k in ('sessionCode','client','model','objectId','revision','packId')}
    return guide.action(dict(req,action=action,**kw))


@pytest.mark.parametrize('bad',[dict(sessionCode='another'),dict(model=MODEL),dict(client='dsh'),dict(packId='older'),
                                dict(revision=123),dict(objectId='different')])
def test_collection_is_bound_to_both_guide_and_pack(guide,bad):
    with pytest.raises(ValueError):
        request(guide,'submit',kind='image',text=json.dumps(guide.pack['answerKey']['image']),**bad)
    assert guide.revision==0 and not guide.grades


def test_partial_batch_keeps_missing_and_client_states_separate(guide):
    answers=guide.pack['answerKey']
    data={'image':answers['image'],'audio':{'not_attached':True},'pdf':{'unsupported':True}}
    request(guide,'submit',kind='media',text=json.dumps(data))
    d=request(guide,'report')['report']
    assert FV.verify(d)['L2']
    m=d['result']['capabilities']['media']
    assert (m['planned'],m['tested'],m['passed'],m['missing'],m['hostAssisted'])==(4,1,1,3,1)
    assert {x['id']:x['status'] for x in m['items']}==dict(image='host_pass',audio='not_attached',
        video_av_sync='not_tested',pdf='unsupported_by_client')
    assert Path(guide.pack['packDir']).is_dir() and not d['result']['canSaveTrustedBaseline']


def test_media_revision_preserves_old_report(guide):
    request(guide,'submit',kind='audio',text='{"not_attached":true}')
    old=request(guide,'report')['report']
    answer=json.dumps(guide.pack['answerKey']['audio'])
    with pytest.raises(ValueError,match='重新'):
        request(guide,'submit',kind='audio',text=answer)
    request(guide,'submit',kind='audio',text=answer,replace=True)
    latest=request(guide,'report')['report']
    assert latest['evidence']['manual']['version']==2
    assert latest['evidence']['manual']['previous']==[old['evidence']['id']]
    assert H.load(guide.owner,old['evidence']['id'])==old
    assert request(guide,'report')['report']['sha256']==latest['sha256']
    assert H.history(guide.owner)['total']==2


@pytest.mark.parametrize('text',[
    '{"image":{"not_attached":true,"unsupported":true}}','{"image":{"unsupported":1}}',
    '{"audio":{"unsupported":"true"}}','{"audio":null}','{"image":{"target_pos":[1,2]}}',
    '{"pdf":{"unsupported":true},"other":{}}','{"image":{},"image":{"unsupported":true}}',
    'Only a folder was provided.','./probe_image.png','{"video_av_sync":{"not_attached":false}}',
    '{"sessionCode":"wrong","answers":{}}'])
def test_invalid_or_mixed_media_never_silently_overwrites(guide,text):
    with pytest.raises(ValueError):
        request(guide,'submit',kind='media',text=text)
    assert not guide.log and SP.owned_pack(guide.pack)


def test_wrong_media_answer_remains_reviewable(guide):
    data=dict(guide.pack['answerKey']['image'],count_other=45)
    request(guide,'submit',kind='image',text=json.dumps(data))
    assert guide.grades['image']['status']=='capability_fail'
    assert guide.state()['retained']
    d=request(guide,'report')['report']
    assert 'media' in d['result']['anomalies'] and '降代' not in d['result']['title']


def test_marked_directory_not_owned_by_bench_is_left_alone(tmp_path):
    p=tmp_path/'another'
    p.mkdir()
    (p/SP.PACK_MARKER_NAME).write_text('{"sessionCode":"abc","owner":"agent-bench"}')
    assert SP.destroy_desktop_specific_pack(p,expected_code='abc') is False
    assert (p/SP.PACK_MARKER_NAME).exists()


def test_refuse_nonempty_creation(tmp_path):
    f=tmp_path/'PROMPTS.txt'
    f.write_text('user file')
    with pytest.raises(ValueError):
        SP.build_desktop_specific_pack(output_dir=tmp_path)
    assert f.read_text()=='user file'


def test_unknown_added_file_preserved(guide):
    path=Path(guide.pack['packDir'])
    own=path/'notes.txt'
    own.write_text('my work')
    with pytest.raises(ValueError,match='保留'):
        request(guide,'destroy',confirm=True)
    assert own.read_text()=='my work' and not guide.destroyed
    assert all((path/f['filename']).exists() for f in guide.pack['files'])


def test_modified_file_neither_deleted_nor_graded(guide):
    path=Path(guide.pack['files'][0]['path'])
    path.write_bytes(b'changed')
    with pytest.raises(ValueError):
        request(guide,'submit',kind='image',text=json.dumps(guide.pack['answerKey']['image']))
    assert not SP.destroy_desktop_specific_pack(path.parent)
    assert path.read_bytes()==b'changed'


def test_unconfirmed_cleanup_refused_then_explicit_owned_cleanup(guide):
    directory=Path(guide.pack['packDir'])
    with pytest.raises(ValueError):
        request(guide,'destroy')
    assert directory.exists()
    assert request(guide,'destroy',confirm=True)['destroyed']
    assert not directory.exists()
    with pytest.raises(ValueError):
        request(guide,'report')


def test_different_pack_id_cannot_delete(guide):
    assert not SP.destroy_desktop_specific_pack(guide.pack['packDir'],expected_code='wrong')
    assert SP.owned_pack(guide.pack)


def test_mcp_subset_matches_issued_ordinal(tmp_path,owner,monkeypatch):
    monkeypatch.setattr(SP,'resolve_user_desktop_dir',lambda:tmp_path)
    def rpc(tool,**args):
        return MCP.handle_rpc_request(dict(jsonrpc='2.0',id=7,method='tools/call',
            params=dict(name=tool,arguments=args)),identifier=owner)
    def obj(r):
        return json.loads(r['result']['content'][0]['text'])
    issued=obj(rpc('get_model_specific_probes',claimed_model=ASTRA,modalities=['pdf']))
    seed=issued['seed']
    assert 'answerKey' not in issued
    answer=MO.generate_oracle('pdf',seed+97)['expected']
    args=dict(seed=seed,kind='pdf',claimed_model=ASTRA,pack_id=issued['packId'],reply_text=json.dumps(answer))
    out=obj(rpc('grade_model_specific_reply',**args))
    assert out['status']=='native_pass' and out['revision']==1 and out['source']=='mcp'
    bad=rpc('grade_model_specific_reply',**dict(args,claimed_model=MODEL))
    assert 'error' in bad or bad['result'].get('isError')
    assert obj(rpc('grade_model_specific_reply',**dict(args,revision=1)))['revision']==2


@pytest.mark.parametrize('kind,advanced,field,wrong',[
    ('image','relation','same_row',8),('audio','rhythm','gap_after',10),
    ('video_av_sync','transition','silent_between',5),('pdf','multipage','same_side','center')])
def test_deterministic_second_round_challenges(kind,advanced,field,wrong):
    oracle=MO.generate_oracle(kind,1701,**{advanced:True})
    assert oracle['bytes']==MO.generate_oracle(kind,1701,**{advanced:True})['bytes']
    expected=oracle['expected']
    assert MO.grade_oracle(kind,json.dumps(expected),expected)['passed']
    assert not MO.grade_oracle(kind,json.dumps(dict(expected,**{field:wrong})),expected)['passed']
    assert field in oracle['prompt']


def test_cross_page_pdf_offsets_and_vector_only_layout():
    o=MO.generate_visual_pdf_oracle(32,multipage=True)
    raw=o['bytes']
    assert b'/Count 2' in raw and raw.count(b'/Type /Page ')==2
    pos=int(re.search(rb'startxref\s+(\d+)',raw).group(1))
    assert raw[pos:].startswith(b'xref')
    for i,offset in enumerate(re.findall(rb'(\d{10}) 00000 n ',raw),1):
        assert raw[int(offset):].startswith(str(i).encode()+b' 0 obj')
    assert all(x.encode() not in raw for x in ('blue','green','triangle','right','square','circle'))


def test_long_gap_is_physically_present():
    basic=MO.generate_audio_acoustic_oracle(17)
    rhythm=MO.generate_audio_acoustic_oracle(17,rhythm=True)
    def secs(x):
        with wave.open(io.BytesIO(x['bytes'])) as w:
            return w.getnframes()/w.getframerate()
    assert secs(rhythm)-secs(basic)==pytest.approx(.64,abs=.001)


@pytest.mark.parametrize('value',[True,1.3,'1',None])
def test_no_truncating_or_coercing_media_numbers(value):
    expected=dict(target_pos=[1,1],count_other=1)
    assert not MO.grade_image_spatial(json.dumps(dict(expected,count_other=value)),expected)['passed']
    assert not MO.grade_image_spatial(json.dumps(dict(expected,target_pos=[1,value])),expected)['passed']


@pytest.mark.parametrize('status',['truncated','refusal','not_attached','unavailable','unsupported_by_client',
                                   'unsupported_by_endpoint','ungradable'])
def test_failed_media_not_negative_model_evidence(owner,monkeypatch,status):
    resp=dict(text='{}')
    if status=='unsupported_by_endpoint':
        resp.update(httpStatus=415)
    elif status=='unavailable':
        resp.update(failure='timeout')
    elif status!='ungradable':
        resp[status]=True
    monkeypatch.setattr(PB,'_http_call',lambda **opts:resp)
    doc=run(owner,model=ASTRA,endpoint=LOCAL,preset='quick',identity=False,media=True,selectedProbes=['image'])
    m=doc['result']['capabilities']['media']
    assert m['items'][0]['status']==status and m['missing']==1 and not m['failed']
    assert not doc['result']['canSaveTrustedBaseline']


@pytest.mark.parametrize('value',[0,None,True,'12',-1])
def test_c1_missing_and_malformed_usage(value):
    r=CP.run_c1_overhead(lambda *a,**k:dict(promptTokens=value),family='x',protocol='openai')
    assert r['status']=='unavailable'


def test_c2_cache_miss_is_not_drift():
    r=CP.run_c2_dynamic_drift(lambda *a,**k:dict(promptTokens=15,cacheReadTokens=0),
        c1_result={'measuredPromptTokens':15},deep_cache_check=True,seed=10)
    assert r['status']=='clean' and r['cacheStatus']=='miss'


def test_c3_incomplete_response_not_a_system_override():
    r=CP.run_c3_system_fidelity(lambda *a,**k:dict(text='wrong',truncated=True),seed=47)
    assert r['status']=='unavailable'


def test_c4_text_self_report_is_not_a_protocol_call():
    f=lambda *a,**k:dict(text='{"has_tools":true,"tool_names":["lookup"]}')
    data=CP.run_c4_ghost_tools(f,c1_result={},c3_result={})
    assert not data['protocolProof'] and data['status']!='ghost_tools_detected'


def test_c4_unsolicited_tool_not_executed():
    f=lambda *a,**k:dict(text='',unrequestedToolCalls=[{'name':'synthetic_tool'}])
    r=CP.run_c4_ghost_tools(f,c1_result={},c3_result={})
    assert r['protocolProof'] and '实锤' not in r['detail']


def test_c5_foreign_looking_answer_is_uninterpretable():
    r=CP.run_c5_stateless_canary(lambda *a,**k:dict(text='XYZ00000'),seed=1)
    assert r['status']=='unavailable' and '跨用户' not in r['detail']


def test_c5_canary_is_only_in_first_prompt():
    log=[]
    def f(*a,**k):
        log.append(k)
        return dict(text='OK' if len(log)==1 else 'NONE')
    r=CP.run_c5_stateless_canary(f,seed=517)
    marker=log[0]['fixture_expected']['canary']
    assert marker in log[0]['prompt'] and marker not in log[1]['prompt']
    assert r['status']=='clean'


def test_c6_unparseable_answer_not_proof_of_truncation():
    r=CP.run_c6_retention(lambda *a,**k:dict(text='unable to answer',promptTokens=12),seed=78,depth='16k')
    assert r['status']=='unavailable'


def test_deep_media_carries_distinct_material_and_no_real_calls(owner,monkeypatch):
    monkeypatch.setattr(PB,'_http_call',lambda **kw:pytest.fail('network'))
    r=run(owner,model=ASTRA,preset='deep',selectedProbes=['image','pdf','video_av_sync','audio'])
    assert len({x['oracleDigest'] for x in r['evidence']['media']})==8
    assert not r['evidence']['ledger']['attempts']


def word_guide(owner,tmp_path):
    p=dict(mode='desktop',client='codex',engine='pamela',model='anthropic/claude-opus-4',preset='quick')
    ready=O.plan(owner,p)
    return G.Guide(owner,ready,dict(p,planId=ready.public['planId']),tmp_path)


def test_manual_word_regrade_and_record_version(owner,tmp_path):
    g=word_guide(owner,tmp_path)
    request(g,'submit',kind='word:1',text='CAT')
    request(g,'submit',kind='word:2',text='CAT')
    old=request(g,'report')['report']
    with pytest.raises(ValueError):
        request(g,'submit',kind='word:1',text='BIRD')
    request(g,'submit',kind='word:1',text='BIRD',replace=True)
    latest=request(g,'report')['report']
    assert old['sha256']!=latest['sha256'] and latest['evidence']['manual']['previous']==[old['evidence']['id']]
    assert FV.verify(latest)['L2'] and latest['result']['distribution']['valid']==2
    assert len(latest['result']['otherSamples'])==2
    assert len(latest['evidence']['manual']['log'])==3
    assert all(not x['independent'] and x['grade']=='B' for x in latest['result']['otherSamples'])
    assert 'BIRD' not in json.dumps(latest)


@pytest.mark.parametrize('bad',['word:0','word:-1','word:01','word: 1','word:21','word:3'])
def test_manual_replacement_never_creates_gap_or_alias(owner,tmp_path,bad):
    g=word_guide(owner,tmp_path)
    request(g,'submit',kind='word:1',text='CAT')
    with pytest.raises(ValueError):
        request(g,'submit',kind=bad,text='BLUE',replace=True)
    assert g.revision==1


def test_manual_per_question_conservation(guide):
    answers=guide.pack['answerKey']
    data={'image':answers['image'],'audio':{'not_attached':True},'pdf':{'unsupported':True}}
    request(guide,'submit',kind='media',text=json.dumps(data))
    request(guide,'submit',kind='c5_canary',text='NONE')
    d=request(guide,'report')['report']
    assert FV.verify(d)['L2']
    records=d['result']['otherSamples']
    assert {q['challengeId'] for q in records}==set(data)|{'c5_canary'}
    assert len({x['sampleId'] for x in records})==len(records)==4
    assert all(x['session']==guide.session and x['at'] and x['rawDigest'] and
               x['metering']=='unknown' and not x['canSaveTrustedBaseline'] for x in records)
    assert d['evidence']['ledger']['attempts']==0


@pytest.mark.parametrize('field',['revision','session','pack','orphan','answer','time','digest'])
def test_manual_log_replay_guards_even_rebuilt_summary(guide,field):
    import fingerprint_report as R
    request(guide,'submit',kind='image',text=json.dumps(guide.pack['answerKey']['image']))
    raw=request(guide,'report')['report']['evidence']
    m=raw['manual']
    if field=='revision':m['version']+=1
    if field=='session':raw['session']='0'*32
    if field=='pack':m['packId']='1'*64
    if field=='orphan':m['log'].clear()
    if field=='time':m['log'][0]['at']='invalid'
    if field=='answer':raw['media'][0]['status']='capability_fail'
    if field=='digest':m['log'][0]['digest']=''
    with pytest.raises(ValueError):
        FV.verify(R.build(raw))


def test_manual_three_bound_answers_get_actual_time(guide):
    import random
    rng=random.Random(67)
    texts=[' '.join(str(rng.randint(1,355)) for _ in range(c['expected_count'])) for c in guide.challenges]
    request(guide,'submit',kind='number:1',text='\n\n'.join(texts))
    d=request(guide,'report')['report']
    assert FV.verify(d)['L2']
    assert len(d['result']['samples'])==3
    assert all(x['at']==d['evidence']['manual']['log'][0]['at'] and x['grade']!='A' for x in d['result']['samples'])
    assert len(d['result']['otherSamples'])==0
