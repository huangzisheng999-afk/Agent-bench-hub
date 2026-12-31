"""Admission and privacy counterexamples independent of the UI or any inference service."""
from __future__ import annotations

from copy import deepcopy
import json
import math
from pathlib import Path
import random

import pytest

import desktop_probe as DP
import dubias_detector as DD
import fingerprint_analysis as A
import fingerprint_desktop as D
import fingerprint_evidence as E
import fingerprint_plan as P
import model_identifier as MI
import six_checks as SC

MODEL=P.DEMO_MODELS[0]
ALT=P.DEMO_MODELS[1]
LOCAL='http://127.0.0.1:57890/test/v1'


@pytest.fixture
def owner(tmp_path):
    return MI.ModelIdentifier(custom_bank_path=tmp_path/'local.json',runs_store_path=tmp_path/'runs.json')


@pytest.fixture(scope='module')
def examples():
    return json.loads(DD.DEMO_SAMPLES_PATH.read_text('utf-8'))[MODEL]['outputs']


def binding(owner,**opts):
    p=dict(provider='my-port',endpoint=LOCAL,apiKey='test-only-label',mode='http')
    p.update(opts)
    return E.context(owner,p,source=p.get('source','http'),claim=p.get('model',MODEL),
        ref=p.get('ref',MODEL),protocol=p.get('protocol','openai'),reference=p.get('bank','bank-a'),
        scorer=p.get('scorer','rules-a'),design=p.get('design',{'length':300}),deployment=p.get('deployment',()))


@pytest.mark.parametrize('change,same_line',[
    ({'provider':'alternative'},False),({'endpoint':LOCAL.replace('/test','/other')},False),
    ({'apiKey':'different-account'},False),({'source':'simulation'},False),
    ({'mode':'desktop','source':'manual','client':'local-client'},False),
    ({'mode':'cli','source':'cli','cliAgent':'dev'},False),
    ({'protocol':'responses'},True),({'model':ALT,'ref':ALT},True),({'auditDeployment':'batch-2'},True),
    ({'reasoning':'high'},True),({'bank':'new-bank'},True),({'scorer':'new-scorer'},True),
    ({'groupId':'new'},True),({'design':{'length':310}},True),({'deployment':('a',)},True)])
def test_scope_and_channel_are_distinct(owner,change,same_line):
    left=binding(owner)
    right=binding(owner,**change)
    assert (left.channelId==right.channelId)==same_line
    assert left.objectId!=right.objectId
    assert not E.compatible(dict(context=left.export()),dict(context=right.export()),strict=True)


def test_same_endpoint_base_and_resource_do_not_split(owner):
    assert binding(owner)==binding(owner,endpoint=LOCAL+'/chat/completions')


def test_export_never_contains_access_material(owner):
    ctx=binding(owner,auditDeployment='unpublished-template')
    body=E.canonical(ctx.export())
    assert all(x not in body for x in ('test-only-label','127.0.0.1','unpublished-template','/test','runs.json'))
    assert len(ctx.accountId)==64 and ctx.endpointId!=ctx.accountId


def test_installation_specific_salt_survives_reopen(owner,tmp_path):
    original=binding(owner)
    second=MI.ModelIdentifier(custom_bank_path=tmp_path/'another.json',runs_store_path=owner.runs_store_path)
    assert binding(second)==original
    second.version_audit_path=tmp_path/'isolated'/'v3.db'
    assert binding(second).accountId!=original.accountId


def test_binding_frozen_after_collection(owner):
    ctx=binding(owner)
    with pytest.raises(AttributeError):
        ctx.protocol='gemini'
    data=ctx.export()
    data['provider']='other'
    assert ctx.provider!='other'


@pytest.mark.parametrize('s',['sk-test-redacted','Bearer something','/home/user/app','https://invalid.test/path',
                             'context?key=value','x\ny','data@private','private\\name','x'*190])
def test_untrusted_labels_not_in_exports(s):
    assert not E.public_name(s)


@pytest.mark.parametrize('left,right,expected',[
    ('abc:latest','def:latest',False),('a:7b','b:7b',False),('deepseek/'+MODEL,MODEL,True),
    ('provider-a/'+MODEL,'provider-b/'+MODEL,False),('',MODEL,False),('qwen4','QWEN4',True)])
def test_identifier_namespace_not_just_size_tag(left,right,expected):
    assert E.same_model(left,right) is expected


def test_undocumented_namespace_and_alias_not_exact(owner):
    assert binding(owner,model='proxy/'+MODEL).alias=='alias'
    assert binding(owner,model='deepseek-v4.1-flash:latest').alias=='alias'
    assert binding(owner,ref=None).alias=='unlisted'


@pytest.mark.parametrize('source,grade',[('http','A'),('cli','B'),('journal','B'),('mcp','B'),('loopback','B'),
                                         ('manual','B'),('simulation','B'),('replay','B')])
def test_admission_not_latest_client_status(source,grade):
    row=dict(expected=302,accepted=True,shapeOk=True,winner=MODEL,issues=[],requestStatus='ok')
    s=E.numeric_sample(row,'r',dict(source=source,objectId='o'),0,False,session='s')
    assert s['grade']==grade and s['canRank']
    assert all(s[k]==(source=='http') for k in E.USES[1:])


def test_fixture_disguised_as_http_is_never_an_anchor(owner,examples):
    case=owner.dubias.analyze_outputs(examples)['diagnostics'][0]
    assert case['fixture']
    s=E.numeric_sample(case,'r',binding(owner).export(),0,False,session='s')
    assert s['grade']=='B' and not s['canAuditRouting']


@pytest.mark.parametrize('kind',['lines','blanks','numbered','english','dictionary','list','objects',
                                 'arrays','wrapped','marker','crlf','fenced'])
def test_whole_packet_preserves_three_answer_boundaries(kind,examples):
    values=[x['text'] for x in examples]
    raw={
        'lines':'\n'.join(values),'blanks':'\n\n'.join(values),
        'numbered':'\n'.join(f'第{i}轮：{v}' for i,v in enumerate(values,1)),
        'english':'\n'.join(f'Round {i}:\n{v}' for i,v in enumerate(values,1)),
        'dictionary':json.dumps({f'dubias-c{i}':v for i,v in enumerate(values,1)}),
        'list':json.dumps(values),'objects':json.dumps(examples),
        'arrays':json.dumps([DD.parse_numbers(v) for v in values]),
        'wrapped':json.dumps(dict(sessionCode='ours',answers=examples)),
        'marker':'[BENCH-FP:ours]\n'+'\n\n'.join(values),'crlf':'\r\n\r\n'.join(values),
        'fenced':'~~~json\n'+json.dumps(values)+'\n~~~'}[kind].replace('~~~',chr(96)*3)
    result=D.parse_packet(raw,challenges=examples,session='ours')
    assert [DD.parse_numbers(x['text']) for x in result]==list(map(DD.parse_numbers,values))
    assert [x['expected_count'] for x in result]==[x['expected_count'] for x in examples]


@pytest.mark.parametrize('issue',['duplicate','late','wrong-session','wrong-size','cross-source','cross-context',
                                   'embedded-run','fourth','too-long','ambiguous','bad-count','float','no-answer',
                                   'out-of-order','forged-demo','wrong-marker','malformed','truncated-type'])
def test_malformed_desktop_packets_are_rejected_without_writes(issue,examples):
    x=examples[0]
    text=x['text']
    raw={
        'duplicate':'{"1":'+json.dumps(text)+',"1":'+json.dumps(text)+'}',
        'late':json.dumps([dict(id=3,text=text)]),
        'wrong-session':json.dumps(dict(sessionCode='other',outputs=examples)),
        'wrong-size':json.dumps([dict(x,expected_count=310)]),
        'cross-source':json.dumps([dict(x,source='http')]),
        'cross-context':json.dumps([dict(x,objectId='foreign')]),
        'embedded-run':json.dumps([dict(x,runId='archive')]),
        'fourth':json.dumps([*examples,x]),'too-long':'x'*(D.MAX_PASTE+1),
        'ambiguous':' '.join(e['text'] for e in examples),
        'bad-count':json.dumps([dict(x,expected_count=True)]),
        'float':json.dumps([DD.parse_numbers(text)+[.1]]),
        'no-answer':json.dumps([dict(text='没有收到题目')]),
        'out-of-order':json.dumps([dict(x),dict(id=3,text=text)]),
        'forged-demo':json.dumps([dict(x,simulated=False)]),
        'wrong-marker':'[BENCH-FP:foreign] '+text,
        'malformed':json.dumps(dict(outputs='xxx')),
        'truncated-type':json.dumps([dict(x,truncated='false')])}[issue]
    with pytest.raises(ValueError):
        D.parse_packet(raw,challenges=examples,session='ours')


def test_wrapped_single_line_not_split(examples):
    words=list(map(str,DD.parse_numbers(examples[0]['text'])))
    raw='\n'.join(' '.join(words[i:i+15]) for i in range(0,len(words),15))
    assert len(D.parse_packet(raw))==1


def test_identical_scoring_prefix_not_new_sample(examples):
    x=examples[0]
    longer=dict(text=x['text']+' 123',expected_count=x['expected_count']+1)
    with pytest.raises(ValueError,match='重复'):
        D.admit([x],[longer])


def test_session_completion_has_no_sliding_window(owner,examples):
    state=DP.DesktopHarvestManager(owner)
    state.ingest_paste(text='\n\n'.join(x['text'] for x in examples),claimed_model=MODEL)
    before=state.snapshot()
    with pytest.raises(ValueError):
        state.ingest_paste(text=examples[0]['text'],claimed_model=MODEL)
    assert state.snapshot()['dubiasCollected']==before['dubiasCollected']==3


@pytest.mark.parametrize('change',[{'client':'dsh'},{'claimed_model':ALT},{'profile':'standard'}])
def test_manual_switch_does_not_inherit(owner,examples,change):
    s=DP.DesktopHarvestManager(owner)
    opts=dict(client='codex',claimed_model=MODEL,profile='quick',auto_score=False)
    s.ingest_paste(text=examples[0]['text'],**opts)
    before=s.snapshot()
    s.ingest_paste(text=examples[1]['text'],**dict(opts,**change))
    after=s.snapshot()
    assert before['sessionCode']!=after['sessionCode'] and after['dubiasCollected']==1


@pytest.mark.parametrize('variant,issue',[
    ('below-min','unscorable'),('just-min','short'),('one-short','short'),('one-long','long'),
    ('zero','range'),('over','range'),('negative','negative'),('unicode-minus','negative'),
    ('leading-dot','decimal'),('decimal','decimal'),('wide-decimal','decimal'),('slash','format'),
    ('brackets','format'),('letters','format'),('period','periodic'),('constant','periodic'),
    ('timeout','request'),('truncated','truncated'),('wrong-slot','misaligned'),('environment','environment')])
def test_numerical_restrictions_preserve_reasons(owner,examples,variant,issue):
    case=examples[0]
    seq=list(map(str,DD.parse_numbers(case['text'])))
    floor=math.ceil(len(seq)*.55)
    text=' '.join(seq)
    variants={'below-min':' '.join(seq[:floor-1]),'just-min':' '.join(seq[:floor]),
        'one-short':' '.join(seq[:-1]),'one-long':text+' 2','zero':text+' 0','over':text+' 356',
        'negative':text+' -2','unicode-minus':text+' −3','leading-dot':text+' .1','decimal':text+' 4.1',
        'wide-decimal':text+' 4．1','slash':text.replace(' ','/'),'brackets':'['+text+']',
        'letters':'answer '+text,'period':' '.join(['2','4','7']*98),'constant':' '.join(['4']*294)}
    o=dict(case,text=variants.get(variant,text),failure='timeout' if variant=='timeout' else None,
           truncated=variant=='truncated',misaligned=variant=='wrong-slot',contextChanged=variant=='environment')
    d=owner.dubias.analyze_outputs([o],allow_partial=True)['diagnostics'][0]
    assert issue in d['issues'] and not E.row_valid(d)
    sample=E.numeric_sample(d,'r',binding(owner).export(),0,False,session='s')
    assert not any(sample[k] for k in E.USES[1:])
    if variant in ('one-short','just-min'):
        assert sample['canRank'] and sample['grade']=='C'
    if variant in ('below-min','truncated','timeout','period','constant'):
        assert sample['grade']=='D'


@pytest.mark.parametrize('separator',[',','，','、',';','；','|','\n','\t'])
def test_alternative_separators_bind_same_sequence(owner,examples,separator):
    seq=DD.parse_numbers(examples[0]['text'])
    o=dict(examples[0],text=separator.join(map(str,seq)))
    d=owner.dubias.analyze_outputs([o],allow_partial=True)['diagnostics'][0]
    assert d['scoredDigest']==E.sequence_hash(seq) and E.row_valid(d)


def test_effective_prefix_not_uncontrolled_trailing_noise(owner,examples):
    x=examples[0]
    d=owner.dubias.analyze_outputs([x,dict(x,text=x['text']+' 19')],allow_partial=True)['diagnostics']
    assert E.repeats(d) and d[0]['sequenceDigest']!=d[1]['sequenceDigest']


def test_programmatic_invalid_origin_fails_closed(owner):
    with pytest.raises(ValueError):
        binding(owner,source='network-by-claim')
