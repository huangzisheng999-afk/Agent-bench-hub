"""Tests for in-place report merging, batch-level storage, and the four evidence invariants."""
from __future__ import annotations

from copy import deepcopy
import json
from unittest.mock import patch

import pytest

import dubias_detector as DD
import fingerprint_evidence as E
import fingerprint_history as H
import fingerprint_merge as M
import fingerprint_orchestrator as O
import fingerprint_plan as P
import fingerprint_verify as FV
import probe_runner as PB
import six_checks as SC
import verify_report
from tests_service_api import backend, issue, post
from tests_service_execution import run
from tests_service_foundations import ALT, LOCAL, MODEL, owner
from tests_service_history import CLEAN, STUB, pin


def _live_numeric_env(owner, *, label=CLEAN, variant_offset=0, deploy='deploy-a',
                      response_model=None, wire='openai:text', id_prefix='run',
                      fail_indices=(), duplicate_ids=None):
    """Build deterministic HTTP + challenge mocks for live numeric sampling."""
    seq = SC.sample_set(owner, '', label) + SC.sample_set(owner, '', label, True)
    counter = {'n': 0}

    def challenge(count):
        out = []
        for _ in range(count):
            idx = counter['n']
            counter['n'] += 1
            base = seq[idx % len(seq)]
            out.append(dict(prompt=f'num:{idx}', expected_count=base['expected_count']))
        return out

    def invoke(**opts):
        prompt = str(opts.get('prompt') or '')
        assert prompt.startswith('num:'), f'unexpected prompt: {prompt[:40]}'
        idx = int(prompt.split(':', 1)[1])
        if idx in fail_indices:
            raise TimeoutError('simulated timeout')
        base = seq[idx % len(seq)]
        nums = DD.parse_numbers(base['text'])
        shift = variant_offset + (idx // len(seq)) * 17 + 1
        nums[25] = (nums[25] + 4 + shift) % 355 + 1
        if idx >= len(seq):
            nums[40] = (nums[40] + 9 + shift) % 355 + 1
        rid = duplicate_ids if duplicate_ids is not None else f'{id_prefix}-{variant_offset}-{idx}'
        dep = deploy[idx] if isinstance(deploy, list) else deploy
        rmod = response_model if response_model is not None else opts['model']
        return dict(
            text=' '.join(map(str, nums)),
            responseModel=rmod,
            systemFingerprint=dep,
            replyIdDigest=rid,
            wireFormat=wire,
            promptTokens=45,
            completionTokens=1252,
        )

    return challenge, invoke


def test_five_button_routing_and_full_lifecycle(owner, monkeypatch):
    """Initial + missing + anomalies + version + routing merge into 1 report; repeat creates report #2."""
    # Step 1: Initial run has 6 numeric (clean), 4 reasoning (2 missing via failure), 2 context (c1 clean, c3 fails)
    num_seq = SC.sample_set(owner, '', CLEAN) + SC.sample_set(owner, '', CLEAN, True)
    state = {'num_idx': 0, 'phase': 'initial', 'call_n': 0, 'c3_fail': True}

    def challenge(count):
        out = []
        for _ in range(count):
            i = state['num_idx']
            state['num_idx'] += 1
            out.append(dict(prompt=f'num:{i}', expected_count=num_seq[i % len(num_seq)]['expected_count']))
        return out

    import bench_tasks as BT
    expected_tasks = {}

    def invoke(**opts):
        state['call_n'] += 1
        cid = f"req-{state['call_n']}"
        prompt = str(opts.get('prompt') or '')
        if prompt.startswith('num:'):
            i = int(prompt.split(':', 1)[1])
            nums = DD.parse_numbers(num_seq[i % len(num_seq)]['text'])
            nums[25] = (nums[25] + 5 + (i // 6) * 11) % 355 + 1
            nums[45] = (nums[45] + 3 + i) % 355 + 1
            return dict(
                text=' '.join(map(str, nums)),
                responseModel=CLEAN,
                systemFingerprint='deploy-v1',
                replyIdDigest=cid,
                wireFormat='openai:text',
                promptTokens=45,
                completionTokens=1200,
            )
        # Reasoning tasks
        for key, task in expected_tasks.items():
            if prompt == task['prompt']:
                if state['phase'] == 'initial' and key in ('plan', 'json'):
                    raise TimeoutError('missing reasoning slot')
                return dict(
                    text=json.dumps(task['expected']),
                    responseModel=CLEAN,
                    systemFingerprint='deploy-v1',
                    replyIdDigest=cid,
                    wireFormat='openai:text',
                    promptTokens=40,
                    completionTokens=30,
                )
        # Context c1_overhead / c3_system
        sys_txt = str(opts.get('system') or '')
        if sys_txt:
            if state['c3_fail']:
                return dict(text='apple', responseModel=CLEAN,
                            systemFingerprint='deploy-v1', replyIdDigest=cid,
                            wireFormat='openai:text', promptTokens=20, completionTokens=5)
            import re
            m_eff = re.search(r'append -([A-Z0-9]+)', sys_txt)
            if m_eff:
                return dict(text=f'apple-{m_eff.group(1)}', responseModel=CLEAN,
                            systemFingerprint='deploy-v1', replyIdDigest=cid,
                            wireFormat='openai:text', promptTokens=20, completionTokens=5)
            m_pri = re.search(r'exact code (SYS[A-Z0-9]+)', sys_txt)
            if m_pri:
                return dict(text=m_pri.group(1), responseModel=CLEAN,
                            systemFingerprint='deploy-v1', replyIdDigest=cid,
                            wireFormat='openai:text', promptTokens=20, completionTokens=5)
        return dict(text='OK', responseModel=CLEAN, systemFingerprint='deploy-v1',
                    replyIdDigest=cid, wireFormat='openai:text', promptTokens=18, completionTokens=2)

    monkeypatch.setattr(DD, 'generate_dubias_challenges', challenge)
    monkeypatch.setattr(PB, '_http_call', invoke)

    base_cfg = dict(
        model=CLEAN, endpoint=STUB, provider='tests', preset='standard',
        numericBudget=6, routing=True, reasoning=True, tools=False,
        tokenizer=False, knowledge=False, media=False, context=True,
        selectedPollution=['c1_overhead', 'c3_system'],
    )
    # Pre-populate expected reasoning answers using deterministic seed capture
    orig_gen = BT.generate
    def capture_gen(seed):
        tasks = orig_gen(seed)
        expected_tasks.clear()
        expected_tasks.update(tasks)
        return tasks
    monkeypatch.setattr(BT, 'generate', capture_gen)

    r0 = run(owner, live=True, options=base_cfg)
    rid = r0['evidence']['id']
    assert r0['result']['capabilities']['reasoning']['missing'] == 2
    assert r0['result']['capabilities']['reasoning']['tested'] == 2
    assert r0['result']['environment']['failed'] == 1
    assert r0['result']['history']['count'] == 1
    assert H.history(owner)['total'] == 1

    # Step 2: 补采缺测项 (missing) -> fills the 2 missing reasoning items
    state['phase'] = 'missing'
    b1 = run(owner, live=True, options=dict(base_cfg, parentId=rid, intent='missing'))
    assert b1['evidence']['plan']['parts']['reasoning'] == 2
    assert b1['evidence']['plan']['parts']['numbers'] == 0
    m1 = H.merged_report(owner, rid)
    assert m1['supplements']['count'] == 1
    assert m1['result']['capabilities']['reasoning']['tested'] == 4
    assert m1['result']['capabilities']['reasoning']['missing'] == 0
    assert m1['result']['ability']['passed'] == 4 and m1['result']['ability']['missing'] == 0
    assert m1['result']['history']['count'] == 1
    assert H.history(owner)['total'] == 1  # Still 1 report in history!

    # Step 3: 重测异常项 (anomalies) -> c3_system now passes, but Rule 1 preserves historical anomaly!
    state['phase'] = 'anomalies'
    state['c3_fail'] = False
    b2 = run(owner, live=True, options=dict(base_cfg, parentId=rid, intent='anomalies'))
    assert b2['evidence']['plan']['parts']['context'] > 0
    m2 = H.merged_report(owner, rid)
    assert m2['supplements']['count'] == 2
    c3 = next(x for x in m2['result']['environment']['items'] if x['id'] == 'c3_system')
    assert c3['passed'] is True
    assert c3['historicalAnomaly'] is True and c3['retestResolved'] is True
    assert c3['originalAnomaly']['passed'] is False
    assert m2['result']['environment']['failed'] == 0
    assert m2['result']['environment']['historicalFailed'] == 1
    assert m2['result']['environment']['resolvedAnomalies'] == 1
    assert m2['result']['hasHistoricalAnomaly'] is True
    assert not m2['result']['canSaveTrustedBaseline']  # Rule 1: cannot promote after anomaly!
    assert H.history(owner)['total'] == 1

    # Step 4: 追加版本采样 (+6 次) -> accumulates 6 + 6 = 12 valid independent numeric samples
    state['phase'] = 'version'
    b3 = run(owner, live=True, options=dict(base_cfg, parentId=rid, intent='version'))
    assert b3['evidence']['plan']['design']['numbers'] == 6
    m3 = H.merged_report(owner, rid)
    assert m3['supplements']['count'] == 3
    assert m3['result']['valid'] == 12 and m3['result']['numericPlanned'] == 12
    assert m3['result']['independent'] == 12
    assert m3['result']['routing']['risk']['n'] == 12
    assert m3['result']['history']['count'] == 1  # Still 1 historical round!

    # Step 5: 追加混用采样 (routing) -> expands routing samples to 18 without adding history round
    state['phase'] = 'routing'
    b4 = run(owner, live=True, options=dict(base_cfg, parentId=rid, intent='routing'))
    m4 = H.merged_report(owner, rid)
    assert m4['supplements']['count'] == 4
    assert len(m4['supplements']['batches']) == 5
    assert m4['result']['valid'] == 18 and m4['result']['independent'] == 18
    assert m4['result']['routing']['risk']['n'] == 18
    assert m4['result']['history']['count'] == 1
    expected_total_req = sum(x['evidence']['ledger']['attempts'] for x in (r0, b1, b2, b3, b4))
    assert m4['supplements']['totalRequests'] == expected_total_req
    hist = H.history(owner)
    assert hist['total'] == 1
    assert hist['items'][0]['id'] == rid
    assert hist['items'][0]['supplementCount'] == 4
    assert hist['items'][0]['requests'] == expected_total_req
    assert hist['items'][0]['hasHistoricalAnomaly'] is True

    # Offline L1/L2 verification of full merged bundle!
    root_doc, sup_docs, merged_doc = H.load_bundle(owner, rid)
    assert root_doc == r0  # Root batch on disk was NEVER mutated!
    assert len(sup_docs) == 4
    bundle = dict(merged_doc, batchDocs=[root_doc, *sup_docs])
    v = verify_report.verify(bundle)
    assert v['L1'] and v['L2'] and v['batchesVerified'] == 5
    assert v['requests'] == expected_total_req

    # Tampering merged result fails offline verification!
    tampered = deepcopy(bundle)
    tampered['result']['valid'] = 999
    tampered['sha256'] = E.digest({k: val for k, val in tampered.items() if k not in ('sha256', 'batchDocs')})
    with pytest.raises(ValueError, match='复算'):
        FV.verify(tampered)

    # Step 6: 整轮重测 (repeat) -> creates a BRAND-NEW report #2 and compares against merged R0!
    state['phase'] = 'repeat'
    r1 = run(owner, live=True, options=dict(base_cfg, parentId=rid, intent='repeat'))
    assert r1['evidence']['id'] != rid
    assert r1['evidence']['plan']['parentId'] == rid
    assert r1['evidence']['plan']['intent'] == 'repeat'
    assert r1['result']['history']['count'] == 2  # Exactly 2 independent rounds (R0 + R1), NOT 6!
    assert r1['result']['routing']['risk']['n'] == 24  # 18 from R0 + 6 from R1
    assert r1['result']['previous']['reference'] == rid
    assert r1['result']['previous']['paired']['tasks']['pairs'] == 4  # Compared against merged R0's 4 tasks!
    assert FV.verify(r1)['L2']
    hist2 = H.history(owner)
    assert hist2['total'] == 2
    assert [x['id'] for x in hist2['items']] == [r1['evidence']['id'], rid]


def test_rule2_failed_supplement_never_overwrites_valid_evidence(owner, monkeypatch):
    """Rule 2: Failed or timed-out supplements never erase or degrade existing valid evidence."""
    challenge, invoke = _live_numeric_env(owner, variant_offset=1, id_prefix='base')
    monkeypatch.setattr(DD, 'generate_dubias_challenges', challenge)
    monkeypatch.setattr(PB, '_http_call', invoke)
    cfg = dict(
        model=CLEAN, endpoint=STUB, provider='tests', preset='standard',
        numericBudget=6, routing=True, reasoning=False, tools=False,
        tokenizer=False, knowledge=False, media=False, context=False,
    )
    r0 = run(owner, live=True, options=cfg)
    rid = r0['evidence']['id']
    assert r0['result']['valid'] == 6 and r0['result']['independent'] == 6
    assert r0['result']['identity']['versionSupported'] is True

    # Now run 'version' (+6) where EVERY call times out!
    monkeypatch.setattr(PB, '_http_call', lambda **kw: (_ for _ in ()).throw(TimeoutError('network down')))
    b1 = run(owner, live=True, options=dict(cfg, parentId=rid, intent='version'))
    assert b1['result']['valid'] == 0

    merged = H.merged_report(owner, rid)
    assert merged['supplements']['count'] == 1
    # Existing valid evidence, denominator, and version support MUST remain completely intact!
    assert merged['result']['valid'] == 6
    assert merged['result']['numericPlanned'] == 6
    assert merged['result']['independent'] == 6
    assert merged['result']['identity']['versionSupported'] is True
    assert 'numbers' not in merged['result']['missing']


def test_rule3_runtime_drift_isolates_as_contrast_batch(owner, monkeypatch):
    """Rule 3A: Runtime deployment/model drift automatically isolates batch as contrast (never mixed)."""
    ch1, inv1 = _live_numeric_env(owner, variant_offset=1, deploy='deploy-a', id_prefix='d1')
    monkeypatch.setattr(DD, 'generate_dubias_challenges', ch1)
    monkeypatch.setattr(PB, '_http_call', inv1)
    cfg = dict(
        model=CLEAN, endpoint=STUB, provider='tests', preset='standard',
        numericBudget=6, routing=True, reasoning=False, tools=False,
        tokenizer=False, knowledge=False, media=False, context=False,
    )
    r0 = run(owner, live=True, options=cfg)
    rid = r0['evidence']['id']
    assert r0['result']['independent'] == 6 and r0['result']['routing']['risk']['n'] == 6

    # Supplement arrives from a DIFFERENT server deployment ('deploy-b')!
    ch2, inv2 = _live_numeric_env(owner, variant_offset=2, deploy='deploy-b', id_prefix='d2')
    monkeypatch.setattr(DD, 'generate_dubias_challenges', ch2)
    monkeypatch.setattr(PB, '_http_call', inv2)
    b1 = run(owner, live=True, options=dict(cfg, parentId=rid, intent='routing'))

    merged = H.merged_report(owner, rid)
    assert merged['supplements']['count'] == 1
    assert merged['supplements']['mergedCount'] == 0
    assert merged['supplements']['contrastCount'] == 1
    assert merged['supplements']['batches'][1]['role'] == 'contrast'
    assert '服务端部署指纹变化' in merged['supplements']['batches'][1]['isolationReasons']
    # Primary statistics MUST NOT mix deploy-b samples!
    assert merged['result']['valid'] == 6
    assert merged['result']['independent'] == 6
    assert merged['result']['routing']['risk']['n'] == 6
    assert not merged['result']['canSaveTrustedBaseline']


def test_rule3_explicit_parameter_contrast_batch(owner, monkeypatch):
    """Rule 3B: Explicit protocol/model/parameter change with allowContrast=True creates isolated contrast batch."""
    ch1, inv1 = _live_numeric_env(owner, variant_offset=1, id_prefix='p1')
    monkeypatch.setattr(DD, 'generate_dubias_challenges', ch1)
    monkeypatch.setattr(PB, '_http_call', inv1)
    cfg = dict(
        model=CLEAN, endpoint=STUB, provider='tests', protocol='openai', preset='standard',
        numericBudget=6, routing=True, reasoning=False, tools=False,
        tokenizer=False, knowledge=False, media=False, context=False,
    )
    r0 = run(owner, live=True, options=cfg)
    rid = r0['evidence']['id']

    # Without allowContrast=True, changing protocol MUST still be rejected!
    with pytest.raises(ValueError):
        O.plan(owner, dict(cfg, protocol='responses', parentId=rid, intent='version'), live=True)

    # With allowContrast=True, it plans and stores as an isolated contrast batch under R0!
    ch2, inv2 = _live_numeric_env(owner, variant_offset=2, wire='responses:text', id_prefix='p2')
    monkeypatch.setattr(DD, 'generate_dubias_challenges', ch2)
    monkeypatch.setattr(PB, '_http_call', inv2)
    b1 = run(owner, live=True, options=dict(cfg, protocol='responses', parentId=rid,
                                            intent='version', allowContrast=True))
    assert b1['evidence']['plan']['contrast'] is True
    assert FV.verify(b1)['L2']

    merged = H.merged_report(owner, rid)
    assert merged['supplements']['contrastCount'] == 1
    assert merged['supplements']['mergedCount'] == 0
    assert '接口协议变化' in merged['supplements']['contrastBatches'][0]['isolationReasons']
    assert merged['result']['valid'] == 6 and merged['result']['independent'] == 6
    root_doc, sup_docs, m = H.load_bundle(owner, rid)
    assert FV.verify(dict(m, batchDocs=[root_doc, *sup_docs]))['L2']


def test_rule4_duplicate_supplement_never_inflates_independent_count(owner, monkeypatch):
    """Rule 4: Replayed replies or duplicate answers in supplements NEVER increase independent count."""
    ch1, inv1 = _live_numeric_env(owner, variant_offset=1, id_prefix='dup-test')
    monkeypatch.setattr(DD, 'generate_dubias_challenges', ch1)
    monkeypatch.setattr(PB, '_http_call', inv1)
    cfg = dict(
        model=CLEAN, endpoint=STUB, provider='tests', preset='standard',
        numericBudget=6, routing=True, reasoning=False, tools=False,
        tokenizer=False, knowledge=False, media=False, context=False,
    )
    r0 = run(owner, live=True, options=cfg)
    rid = r0['evidence']['id']
    assert r0['result']['independent'] == 6 and r0['result']['routing']['risk']['n'] == 6

    # Supplement replays exact same replyIdDigest + answers from r0!
    ch2, inv2 = _live_numeric_env(owner, variant_offset=1, id_prefix='dup-test')
    monkeypatch.setattr(DD, 'generate_dubias_challenges', ch2)
    monkeypatch.setattr(PB, '_http_call', inv2)
    b1 = run(owner, live=True, options=dict(cfg, parentId=rid, intent='version'))
    assert b1['result']['independent'] == 0
    assert all(s['duplicate'] for s in b1['result']['samples'])

    merged = H.merged_report(owner, rid)
    assert merged['supplements']['count'] == 1
    assert merged['result']['valid'] == 6
    assert merged['result']['independent'] == 6
    assert merged['result']['routing']['risk']['n'] == 6


def test_missing_numeric_11_of_18_to_17_of_18_and_version_rejudgment(owner, monkeypatch):
    """Mirrors Section II example: 11/18 numeric -> +6 missing supplement -> 17/18 and version re-evaluated."""
    # Fail 7 out of 18 numeric challenges (e.g. indices 11..17 -> 3 complete triples + 1 partial 2/3 + 2 failed = 11/18!)
    ch1, inv1 = _live_numeric_env(owner, variant_offset=1, id_prefix='n18-a', fail_indices={11, 12, 13, 14, 15, 16, 17})
    monkeypatch.setattr(DD, 'generate_dubias_challenges', ch1)
    monkeypatch.setattr(PB, '_http_call', inv1)
    cfg = dict(
        model=CLEAN, endpoint=STUB, provider='tests', preset='deep',
        numericBudget=18, routing=True, reasoning=False, tools=False,
        tokenizer=False, knowledge=False, media=False, context=False, distribution=False,
    )
    r0 = run(owner, live=True, options=cfg)
    rid = r0['evidence']['id']
    assert r0['result']['valid'] == 11 and r0['result']['numericPlanned'] == 18
    assert r0['result']['identity']['versionSupported'] is False
    assert 'numbers' in r0['result']['missing']

    # Supplement 'missing' collects 6 clean unique valid numeric samples!
    ch2, inv2 = _live_numeric_env(owner, variant_offset=9, id_prefix='n18-b')
    monkeypatch.setattr(DD, 'generate_dubias_challenges', ch2)
    monkeypatch.setattr(PB, '_http_call', inv2)
    b1 = run(owner, live=True, options=dict(cfg, parentId=rid, intent='missing'))
    assert b1['result']['valid'] == 6 and b1['result']['independent'] == 6

    merged = H.merged_report(owner, rid)
    assert merged['result']['valid'] == 17 and merged['result']['numericPlanned'] == 18
    assert merged['result']['independent'] == 17
    # With 5 complete clean independent triples (3 from R0 + 2 from B1 = 15 >= 6), version is now supported!
    assert merged['result']['identity']['versionSupported'] is True
    assert merged['result']['identity']['primary'] == CLEAN


def test_api_in_place_supplement_export_and_verify(backend):
    """End-to-end API contract for supplement, merged report, raw batch lookup, export, verify, and history."""
    client, _ = backend
    base = dict(mode='http', preset='standard', model=MODEL, demo=True, maxRequests=17)
    first = post(client, 'run', issue(client, base))['report']
    rid = first['evidence']['id']
    assert first['result']['capabilities']['reasoning']['missing'] == 4

    # Supplement missing items via API
    recipe = post(client, 'recipe', dict(id=rid))['parameters']
    sup_req = dict(recipe, parentId=rid, intent='missing', maxRequests=40)
    resp = post(client, 'run', issue(client, sup_req))
    merged = resp['report']
    batch = resp['batch']
    assert resp['mergedInto'] == rid
    assert merged['evidence']['id'] == rid
    assert merged['supplements']['count'] == 1
    assert merged['result']['capabilities']['reasoning']['missing'] == 0
    assert merged['result']['capabilities']['reasoning']['passed'] == 4

    # Report endpoint returns merged view by default, raw immutable batch when raw=True
    assert post(client, 'report', dict(id=rid))['report'] == merged
    assert post(client, 'report', dict(id=rid, raw=True))['report'] == first
    assert post(client, 'report', dict(id=batch['evidence']['id'], raw=True))['report'] == batch

    # Verify endpoint verifies BOTH batches + merge deterministically
    ver = post(client, 'verify', dict(id=rid))
    assert ver['L1'] and ver['L2'] and ver['batchesVerified'] == 2

    # Export endpoint exports verifiable bundle with batchDocs
    exported = json.loads(post(client, 'export', dict(id=rid, sha256=merged['sha256']))['json'])
    assert len(exported['batchDocs']) == 2
    assert FV.verify(exported)['L2'] and FV.verify(exported)['batchesVerified'] == 2

    # History stays at 1 entry for this report (not polluted by supplement)
    hist = post(client, 'history', dict(channelId=first['result']['context']['channelId'],
                                        model=MODEL))
    matching = [x for x in hist['items'] if x['id'] == rid]
    assert len(matching) == 1 and matching[0]['supplementCount'] == 1
    assert not any(x['id'] == batch['evidence']['id'] for x in hist['items'])


def test_frontend_views_render_merged_bar_batch_tree_and_highlights(backend):
    """Verify JS views render top supplement line, batch tree, in-progress badges, and update highlights."""
    import shutil
    import subprocess
    from pathlib import Path
    node = shutil.which('node')
    if not node:
        pytest.skip('node not available')
    client, _ = backend
    base = dict(mode='http', preset='standard', model=MODEL, demo=True, maxRequests=17)
    first = post(client, 'run', issue(client, base))['report']
    rid = first['evidence']['id']
    recipe = post(client, 'recipe', dict(id=rid))['parameters']
    merged = post(client, 'run', issue(client, dict(recipe, parentId=rid, intent='missing', maxRequests=40)))['report']
    hist = post(client, 'history', dict(channelId=first['result']['context']['channelId'], model=MODEL))

    views_path = Path(__file__).resolve().parent / 'web' / 'fingerprint-views.js'
    script = """
    const fs = require('fs');
    const vm = require('vm');
    const input = JSON.parse(fs.readFileSync(0, 'utf8'));
    const sandbox = { window: {}, console };
    vm.runInNewContext(fs.readFileSync(input.viewsPath, 'utf8'), sandbox);
    const V = sandbox.window.BenchServiceViews;
    const htmlMerged = V.report(input.merged, 'radar', true, {
      updatedKeys: new Set(['ability', 'radar', 'supplements']),
    });
    const htmlRunning = V.report(input.merged, 'radar', true, {
      supplementing: { intent: 'missing' },
      pendingKeys: new Set(['ability', 'radar']),
    });
    const htmlTree = V.batchTree(input.merged);
    const htmlHist = V.history(input.hist, []);
    console.log(JSON.stringify({ htmlMerged, htmlRunning, htmlTree, htmlHist }));
    """
    proc = subprocess.run(
        [node, '-e', script],
        input=json.dumps(dict(viewsPath=str(views_path), merged=merged, hist=hist)),
        text=True, capture_output=True, encoding='utf8', timeout=15,
    )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert '本轮检测 · 已补测 1 次' in out['htmlMerged']
    assert '查看补测记录' in out['htmlMerged']
    assert 'data-metric-key="ability"' in out['htmlMerged']
    assert 'data-updated="true"' in out['htmlMerged']
    assert 'data-pending="true"' in out['htmlRunning']
    assert '检测中…' in out['htmlRunning']
    assert '初始检测' in out['htmlTree'] and '补采缺测项' in out['htmlTree']
    assert '查看原批' in out['htmlTree']
    assert '已补测 1 次' in out['htmlHist']

