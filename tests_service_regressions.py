"""Black-box RC0 counterexamples. Run unmodified before and after the service audit."""
from collections import Counter
from copy import deepcopy
from itertools import combinations
import json
import math
from unittest.mock import patch

import pytest

import audit_timeline as timeline
import desktop_probe as DP
import dubias_detector as DD
import model_fingerprint as MF
import model_identifier as MI
import probe_runner as PB
import six_checks as SC
import specific_probes as SP
import version_verifier as VV
import verify_report
from tests_version_audit import row

A = 'deepseek-v4.1-flash-1214'
B = 'deepseek-v4.1-flash-1017'
LOCAL = 'http://127.0.0.1:59999/v1/chat/completions'


@pytest.fixture
def owner(tmp_path):
    return MI.ModelIdentifier(custom_bank_path=tmp_path/'local.json', runs_store_path=tmp_path/'runs.json')


def group(owner, channel, name):
    g = owner.create_group('batch', channel=channel)
    m, _ = owner.create_group_model(g['id'], name)
    assert owner.get_group_model(g['id'], m['id'], channel=channel)[1]['name']==name
    return dict(groupId=g['id'], groupModelId=m['id'], channel=channel)


def pin(owner, run, info):
    return owner.save_ident_snapshot(run['id'], group_id=info['groupId'],
        group_model_id=info['groupModelId'], channel=info['channel'])


def test_demo_then_manual_is_a_new_context(owner):
    mgr = DP.DesktopHarvestManager(owner)
    mgr.reset(client='dsh', claimed_model=A)
    demo = mgr.harvest_logs(live_snapshot={}, client='dsh', claimed_model=A)
    fresh = SC.sample_set(owner, '', A, True)[0]['text']
    pasted = mgr.ingest_paste(text=fresh, client='dsh', claimed_model=A)
    assert demo['run']['simulated'] and not pasted['run']['simulated']
    assert (pasted['desktop']['dubiasCollected'], pasted['run'].get('canSnapshot'),
            pasted['run']['verdict']) == (1, False, 'IDENTIFIED_BLIND')
    assert demo['desktop']['sessionCode'] != pasted['desktop']['sessionCode']


def test_client_and_model_switch_never_inherit(owner):
    mgr = DP.DesktopHarvestManager(owner)
    for x in SC.sample_set(owner, '', A)[:2]:
        mgr.ingest_paste(text=x['text'], client='codex', claimed_model=A)
    new = mgr.ingest_paste(text=SC.sample_set(owner, '', B)[2]['text'], client='dsh', claimed_model=B)
    assert new['desktop']['dubiasCollected'] == 1
    assert len(new['run']['challengeEvidence']) == 1


def test_cross_group_cannot_relabel_source(owner):
    src, dst = group(owner, 'http:d1', A), group(owner, 'http:go', B)
    r = owner.run_identification(dict(engine='dubias', provider='d1', model=A,
                                         simScenario='ds1214_match', **src))
    original = deepcopy(r)
    assert original['groupId']==src['groupId'] and original['channel'] != dst['channel']
    with pytest.raises(ValueError):
        pin(owner, r, dst)
    assert original == r == owner.ident_runs[0]


def test_snapshot_is_a_link_not_a_write_to_source(owner):
    src = group(owner, 'http:d1', A)
    old = owner.run_identification(dict(engine='dubias', provider='d1', model=A,
                                         simScenario='ds1214_match', **src))
    new = owner.run_identification(dict(engine='dubias', provider='d1', model=A,
                                         simScenario='ds1214_match', **src))
    before = deepcopy(owner.ident_runs)
    pin(owner, new, src)
    assert owner.ident_runs == before and old['id'] != new['id']


def test_empty_comparison_is_not_success(owner):
    src = group(owner, 'http:go', A)
    r = owner.run_identification(dict(engine='dubias', model=A, simScenario='ds1214_match', **src))
    pin(owner, r, src)
    cmp = owner.build_probe_snapshot_compare(src['groupId'], src['groupModelId'],
        dict(simulated=True, responseModels=[], items={}, capabilityScore=None))
    assert cmp['statusLabel'] == '缺少可比较证据'
    assert cmp['status'] != 'ok'


def test_total_includes_all_specific_requests(owner, monkeypatch):
    cases = SC.sample_set(owner, '', A) + SC.sample_set(owner, '', A, True)
    calls, progress = [], []
    def reply(**kw):
        calls.append(kw['model'])
        return dict(text=cases[int(kw['prompt'])]['text'] if str(kw.get('prompt')).isdigit() else '{}',
                    responseModel=kw['model'], promptTokens=8, completionTokens=8, toolCalls=[])
    def challenges(*, count):
        return [dict(prompt=str(i),expected_count=cases[i]['expected_count'])
                for i in range(len(calls),len(calls)+count)]
    monkeypatch.setattr(DD,'generate_dubias_challenges',challenges)
    monkeypatch.setattr(PB,'_http_call',reply)
    r = owner.run_identification(dict(mode='http', model='gpt-6.3-astra', engine='dubias',
        endpoint=LOCAL, sixChecks=True, includeSpecific=True, includePollution=True),
        on_progress=lambda *p: progress.append(p), record=False)
    assert len(calls) > 37
    proof = verify_report.verify(dict(record=r['evidenceJSON'], sha256=r['evidenceDigest']))
    assert r['audit']['requests'] == len(calls) == progress[-1][0] == proof['requests']
    assert len(calls) <= progress[-1][1] == r['audit']['limit']


def test_insufficient_contrast_skips_charged_call(owner):
    grid = Counter(len(VV.contrast(pair, SC.find_reference)) for pair in combinations(owner.dubias.model_ids, 2))
    print('KBF raw pair histogram:', dict(grid))
    assert sum(grid.values()) == math.comb(len(owner.dubias.model_ids), 2)
    assert not VV.contrast([A, B], SC.find_reference)
    with patch.object(VV,'contrast',return_value=[('one',[1,4],[.5,.5],'math')]), \
         patch.object(VV,'check_knowledge',return_value=dict(count=1,opposes=False)) as check:
        r = replay_version(owner, A)
    assert r['versionReview']['status']=='supported'
    check.assert_not_called()


def replay_version(owner, model, short=False):
    data = SC.sample_set(owner, '', model) + SC.sample_set(owner, '', model, True)
    items = iter(enumerate(data))
    def challenges(*, count):
        return [dict(prompt=str(j),expected_count=c['expected_count']) for j,c in (next(items) for _ in range(count))]
    def reply(**kw):
        case = data[int(kw['prompt'])]
        text = case['text']
        if short:
            text = ' '.join(map(str, DD.parse_numbers(text)[:math.ceil(.55*case['expected_count'])]))
        return dict(text=text, responseModel=model)
    with patch.object(DD, 'generate_dubias_challenges', challenges), patch.object(PB,'_http_call', reply):
        return owner.run_identification(dict(mode='http',engine='dubias',model=model,endpoint=LOCAL,
            versionCheck=True,versionKnowledge=True), record=False)


def test_trailing_364_cannot_support_quick_claim(owner):
    data = deepcopy(SC.sample_set(owner,'',A))
    data[-1]['text'] += ', 364'
    r = owner.score_dubias_outputs(data, claimed_model=A)
    assert r['topMatches'] and r['verdict'] != 'MATCHED_CLAIMED' and r.get('canSnapshot') is False


def test_six_short_replies_retained_for_ranking_only(owner):
    r = replay_version(owner, B, True)
    assert r['topMatches']
    assert (r['samplesValid'],r['versionReview']['status'],r.get('canSnapshot')) == (0,'insufficient',False)


def test_whole_pasted_bundle(owner):
    text = '\n\n'.join(c['text'] for c in SC.sample_set(owner,'',A))
    assert len(DD.parse_numbers(text)) == 916
    r = DP.DesktopHarvestManager(owner).ingest_paste(text=text, claimed_model=A)
    assert r['desktop']['dubiasCollected'] == 3 and r['parsedCells']==3


def test_truncated_media_missing_not_downgrade(monkeypatch):
    monkeypatch.setattr(PB, '_http_call', lambda **kw:dict(text='{"target_pos":', truncated=True))
    r = SP.run_specific_suite(dict(model='gpt-6.3-astra', endpoint=LOCAL,
        includePollution=False, selectedProbes=['image']))
    assert r['verdict'] not in ('SUSPECTED_DOWNGRADE','MATCHED_PROFILE')
    assert r['modalities'][0]['status']=='truncated' and r['modalities'][0]['matchedExpectation'] is None


def test_unlisted_model_not_verified_by_one_generic_image():
    r = SP.run_specific_suite(dict(model='unknown-local-sample', includePollution=False,
                                   selectedProbes=['image']))
    assert r['verdict'] != 'MATCHED_PROFILE'


def test_high_water_survives_risk_decline():
    rows = [row(i,hits=6 if i==0 else 0) for i in range(4)]
    history = [timeline.summarize(rows[:i],120,3) for i in range(1,5)]
    assert [r['risk']['alarm'] for r in history] == [True,False,False,False]
    assert history[-1].get('alarmHistory',{}).get('firstPosition') == 30
    assert history[-1]['alarmHistory']['peak']=='alarm'


@pytest.mark.parametrize('suffix',['latest','7b'])
def test_equal_suffix_different_model(suffix):
    assert not MF._models_match('alpha:'+suffix,'beta:'+suffix)


def test_suspected_swap_no_trusted_baseline(owner):
    r=owner.run_identification(dict(mode='http',engine='dubias',versionCheck=True,
                                  model=A, simScenario='ds1214_stale_1017'))
    assert r['verdict']=='SUSPECTED_SWAP' and not r['canSnapshot']
