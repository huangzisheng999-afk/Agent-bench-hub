"""Contract tests for B05 read-only diff explanation view model (bench-diff-view-1)."""
from __future__ import annotations

from copy import deepcopy
import json
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

import backend_server as BS
import dubias_detector as DD
import fingerprint_evidence as E
import fingerprint_history as H
import fingerprint_plan as P
import fingerprint_report as R
import probe_runner as PB
import six_checks as SC
from tests_service_execution import run
from tests_service_foundations import ALT, LOCAL, MODEL, owner
from tests_service_history import CLEAN, STUB, pin, synthetic

BASE = '/api/fingerprint/service/'
HEAD = {'X-Bench-Fingerprint': '1'}

REQUIRED_DIFF_KEYS = {
    'schema',
    'mode',
    'comparability',
    'left',
    'right',
    'dimensions',
    'batchLineage',
    'recommendedActions',
    'limits',
}


@pytest.fixture
def env_backend():
    state = BS.BenchBackendState(use_live_host=False, is_capture=True, auto_weather=False, allow_geo_sync=False)
    try:
        with TestClient(BS.create_app(state)) as client:
            yield client, state
    finally:
        state.stop()


def _post(client, op, data=None, *, status=200):
    resp = client.post(BASE + op, json=data or {}, headers=HEAD)
    assert resp.status_code == status, resp.text[:300]
    if status == 200:
        assert resp.headers['cache-control'] == 'no-store'
    return resp.json()


def _store_direct_doc(owner, doc):
    """Store an already-derived/sealed document into SQLite with valid projection/controls MACs
    so tests can construct single-dimension mutations (e.g., scorer or reference version change)
    without altering any SCORERS code."""
    raw = doc['evidence']
    r = doc['result']
    ctx = r['context']
    with H.transaction(owner, write=True) as db:
        salt = H._salt(db)
        seal = E.private_id(salt, 'report', raw['id'], doc['sha256'])
        projection = (
            raw['id'],
            H._line(ctx),
            ctx['objectId'],
            raw['prior']['offset'],
            E.canonical(R.index(doc)),
            E.canonical(r['checkpoint']),
            E.canonical(r['routing']['row']),
            E.canonical(H.comparison(doc)),
            seal,
        )
        db.execute('INSERT INTO reports VALUES (?,?,?,?,?,?,?,?,?,?)', (*projection[:-1], E.canonical(doc), seal))
        H._mac(db, salt, 'projection', raw['id'], projection, write=True)
        H._controls(db, salt, raw['id'], write=True)
    return doc


def _clone_with_single_change(owner, base_doc, *, new_id, mutate_fn):
    """Clone base_doc's evidence, apply a targeted single-dimension change, re-derive, and store."""
    raw = deepcopy(base_doc['evidence'])
    raw['id'] = new_id
    raw['prior'] = {'seen': [], 'rounds': [], 'timeline': [], 'previous': None, 'baseline': None, 'offset': 0}
    mutate_fn(raw)
    p = raw['plan']
    p['planId'] = E.digest({k: v for k, v in p.items() if k != 'planId'})
    doc = R.build(raw)
    return _store_direct_doc(owner, doc)


def _live_reasoning_doc(owner, *, variant=1, model=CLEAN, protocol='openai', provider='tests',
                        endpoint=STUB, reasoning_mode='default', audit_deployment='',
                        context=False, depth='light', reasoning=True, tools=False,
                        parent_id='', intent='new', pass_all=True, response_model=None, deploy='dep-a'):
    import bench_tasks as BT
    expected_tasks = {}
    orig_gen = BT.generate
    call_n = {'n': 0}

    def capture_gen(seed):
        tasks = orig_gen(seed)
        expected_tasks.clear()
        expected_tasks.update(tasks)
        return tasks

    def invoke(**opts):
        call_n['n'] += 1
        cid = f'req-{variant}-{call_n["n"]}'
        prompt = str(opts.get('prompt') or '')
        rmod = response_model if response_model is not None else opts['model']
        for key, task in expected_tasks.items():
            if prompt == task['prompt']:
                ans = json.dumps(task['expected']) if (pass_all or key != 'plan') else '{"wrong":true}'
                return dict(
                    text=ans, responseModel=rmod, systemFingerprint=deploy,
                    replyIdDigest=cid, wireFormat=f'{protocol}:text',
                    promptTokens=40, completionTokens=20,
                )
        return dict(
            text='OK', responseModel=rmod, systemFingerprint=deploy,
            replyIdDigest=cid, wireFormat=f'{protocol}:text',
            promptTokens=20, completionTokens=5,
        )

    opts = dict(
        model=model, endpoint=endpoint, provider=provider, protocol=protocol,
        preset='quick', identity=False, routing=False, reasoning=reasoning, tools=tools,
        tokenizer=False, knowledge=False, media=False, context=context,
        reasoningMode=reasoning_mode, retentionDepth=depth,
    )
    if context:
        opts['selectedPollution'] = ['c6_retention']
    if audit_deployment:
        opts['auditDeployment'] = audit_deployment
    if parent_id:
        opts['parentId'] = parent_id
        opts['intent'] = intent

    with patch.object(BT, 'generate', capture_gen), patch.object(PB, '_http_call', invoke):
        return run(owner, live=True, options=opts)


def test_b05_comparable_same_condition_and_paired_deltas(env_backend):
    client, state = env_backend
    own = state.model_identifier

    left = synthetic(own, variant=1)
    H.pin(own, pin(left, tier='trusted'))
    right = synthetic(own, variant=2)

    # Read-only check: snapshot raw bytes / hashes before diff
    left_before = H.load(own, left['evidence']['id'])['sha256']
    right_before = H.load(own, right['evidence']['id'])['sha256']

    diff_pair = _post(client, 'diff', {
        'mode': 'pair',
        'leftId': left['evidence']['id'],
        'rightId': right['evidence']['id'],
    })
    assert set(diff_pair.keys()) == REQUIRED_DIFF_KEYS
    assert diff_pair['schema'] == 'bench-diff-view-1'
    assert diff_pair['mode'] == 'pair'
    comp = diff_pair['comparability']
    assert comp['level'] == 'comparable'
    assert comp['allowDeltaClaims'] is True
    assert comp['allowAccumulate'] is True
    assert comp['mismatchReasons'] == []
    assert comp['insufficiencyReasons'] == []
    assert diff_pair['left']['id'] == left['evidence']['id']
    assert 'trusted' in diff_pair['left']['tiers']
    assert diff_pair['right']['id'] == right['evidence']['id']
    dim_keys = [d['key'] for d in diff_pair['dimensions']]
    assert {'identity', 'version', 'routing', 'ability', 'environment', 'tokenizer', 'distribution', 'latency_cost'} <= set(dim_keys)
    assert any('不可比不算退化' in x for x in diff_pair['limits'])

    # mode='baseline' with compareTo='baseline' and 'auto' resolves pinned trusted baseline
    diff_base = _post(client, 'diff', {
        'mode': 'baseline',
        'reportId': right['evidence']['id'],
        'compareTo': 'baseline',
    })
    assert diff_base['mode'] == 'baseline'
    assert diff_base['comparability']['level'] == 'comparable'
    assert diff_base['left']['id'] == left['evidence']['id']

    # Read-only guarantee
    assert H.load(own, left['evidence']['id'])['sha256'] == left_before
    assert H.load(own, right['evidence']['id'])['sha256'] == right_before


@pytest.mark.parametrize('dimension,expected_code', [
    ('model', 'model_changed'),
    ('channel', 'channel_changed'),
    ('protocol', 'protocol_changed'),
    ('deployment', 'deployment_changed'),
    ('reference', 'reference_changed'),
    ('scorer', 'scorer_changed'),
    ('sampling_reasoning', 'sampling_changed'),
    ('sampling_depth', 'sampling_changed'),
    ('sampling_d2', 'd2_isolated'),
])
def test_b05_all_seven_dimensions_single_change_yields_reference_only(env_backend, dimension, expected_code):
    client, state = env_backend
    own = state.model_identifier

    if dimension == 'sampling_depth':
        left = _live_reasoning_doc(own, variant=1, context=True, depth='light', reasoning=True)
        right = _live_reasoning_doc(own, variant=2, context=True, depth='16k', reasoning=True)
    elif dimension == 'sampling_reasoning':
        left = _live_reasoning_doc(own, variant=1, reasoning_mode='default')
        right = _live_reasoning_doc(own, variant=2, reasoning_mode='high')
    elif dimension == 'model':
        left = _live_reasoning_doc(own, variant=1, model=CLEAN)
        right = _live_reasoning_doc(own, variant=2, model=ALT)
    elif dimension == 'channel':
        left = _live_reasoning_doc(own, variant=1, provider='prov-a')
        right = _live_reasoning_doc(own, variant=2, provider='prov-b')
    elif dimension == 'protocol':
        left = _live_reasoning_doc(own, variant=1, protocol='openai')
        right = _live_reasoning_doc(own, variant=2, protocol='responses')
    elif dimension == 'deployment':
        left = _live_reasoning_doc(own, variant=1, audit_deployment='node-a')
        right = _live_reasoning_doc(own, variant=2, audit_deployment='node-b')
    elif dimension == 'reference':
        left = _live_reasoning_doc(own, variant=1)
        def mut_ref(raw):
            raw['plan']['reference'] = '0' * 64
            raw['plan']['binding']['reference'] = '0' * 64
        right = _clone_with_single_change(own, left, new_id='audit-' + '1' * 32, mutate_fn=mut_ref)
    elif dimension == 'scorer':
        left = _live_reasoning_doc(own, variant=1)
        def mut_scorer(raw):
            raw['plan']['scorer'] = 'f' * 64
            raw['plan']['binding']['scorer'] = 'f' * 64
        right = _clone_with_single_change(own, left, new_id='audit-' + '2' * 32, mutate_fn=mut_scorer)
    elif dimension == 'sampling_d2':
        left = _live_reasoning_doc(own, variant=1)
        def mut_d2(raw):
            raw['plan']['engine'] = 'd2grid'
            raw['plan']['design']['engine'] = 'd2grid'
        right = _clone_with_single_change(own, left, new_id='audit-' + '3' * 32, mutate_fn=mut_d2)

    diff = _post(client, 'diff', {
        'mode': 'pair',
        'leftId': left['evidence']['id'],
        'rightId': right['evidence']['id'],
    })
    comp = diff['comparability']
    assert comp['level'] == 'reference_only'
    assert comp['allowDeltaClaims'] is False
    assert comp['allowAccumulate'] is False
    codes = [m['code'] for m in comp['mismatchReasons']]
    assert expected_code in codes, f'Expected {expected_code} in {codes}'
    # Non-comparable MUST NEVER emit quantitative deltaText claims
    assert all(d['deltaText'] is None for d in diff['dimensions'])


def test_b05_insufficient_evidence_all_five_fail_closed_cases(env_backend):
    client, state = env_backend
    own = state.model_identifier

    # 1) No baseline / no previous in mode='baseline'
    first_live = _live_reasoning_doc(own, variant=1)
    d_nobase = _post(client, 'diff', {
        'mode': 'baseline',
        'reportId': first_live['evidence']['id'],
        'compareTo': 'auto',
    })
    assert d_nobase['comparability']['level'] == 'insufficient_evidence'
    assert d_nobase['comparability']['allowDeltaClaims'] is False
    assert d_nobase['comparability']['allowAccumulate'] is False
    assert d_nobase['left'] is None
    assert d_nobase['comparability']['insufficiencyReasons']

    # 2) Demo / simulation sample on either side
    demo_doc = run(own, preset='quick')
    d_demo = _post(client, 'diff', {
        'mode': 'pair',
        'leftId': demo_doc['evidence']['id'],
        'rightId': first_live['evidence']['id'],
    })
    assert d_demo['comparability']['level'] == 'insufficient_evidence'
    assert d_demo['comparability']['allowDeltaClaims'] is False

    # 3) Environment changed mid-run
    env_changed = synthetic(own, variant=10, deploy=['a'] * 3 + ['b'] * 3)
    assert env_changed['evidence']['environment']['changed'] is True
    clean_num = synthetic(own, variant=11)
    d_env = _post(client, 'diff', {
        'mode': 'pair',
        'leftId': clean_num['evidence']['id'],
        'rightId': env_changed['evidence']['id'],
    })
    assert d_env['comparability']['level'] == 'insufficient_evidence'
    assert d_env['comparability']['allowDeltaClaims'] is False

    # 4) Response model conflict
    conflict = _live_reasoning_doc(own, variant=20, response_model='unexpected-other-model')
    assert conflict['evidence']['environment']['responseConflict'] is True
    d_conf = _post(client, 'diff', {
        'mode': 'pair',
        'leftId': first_live['evidence']['id'],
        'rightId': conflict['evidence']['id'],
    })
    assert d_conf['comparability']['level'] == 'insufficient_evidence'
    assert d_conf['comparability']['allowDeltaClaims'] is False

    # 5) Zero overlapping scorable dimensions (reasoning-only vs tools-only)
    only_reasoning = _live_reasoning_doc(own, variant=30, reasoning=True, tools=False)
    only_tools = _live_reasoning_doc(own, variant=31, reasoning=False, tools=True)
    d_zero = _post(client, 'diff', {
        'mode': 'pair',
        'leftId': only_reasoning['evidence']['id'],
        'rightId': only_tools['evidence']['id'],
    })
    assert d_zero['comparability']['level'] == 'insufficient_evidence'
    assert d_zero['comparability']['allowDeltaClaims'] is False
    assert all(d['deltaText'] is None for d in d_zero['dimensions'])


def test_b05_batch_tree_lineage_contrast_and_repeat_new_root_semantics(env_backend):
    client, state = env_backend
    own = state.model_identifier

    # Root with 1 failed reasoning item -> anomalies supplement (merged) + contrast supplement (protocol changed) + repeat (new root)
    root = _live_reasoning_doc(own, variant=1, pass_all=False)
    rid = root['evidence']['id']
    assert 'reasoning' in root['result']['anomalies']

    # Supplement 1: anomalies -> attaches to root and merges cleanly while preserving historical anomaly
    sup_anom = _live_reasoning_doc(own, variant=2, parent_id=rid, intent='anomalies', pass_all=True)
    assert sup_anom['evidence']['plan']['parentId'] == rid

    # Supplement 2: contrast (protocol changed -> isolated as contrast batch)
    import bench_tasks as BT
    orig_gen = BT.generate
    expected_tasks = {}
    def capture_gen(seed):
        tasks = orig_gen(seed)
        expected_tasks.clear()
        expected_tasks.update(tasks)
        return tasks
    def invoke_resp(**opts):
        return dict(text='{}', responseModel=CLEAN, systemFingerprint='dep-a',
                    replyIdDigest='contrast-1', wireFormat='responses:text',
                    promptTokens=20, completionTokens=5)
    with patch.object(BT, 'generate', capture_gen), patch.object(PB, '_http_call', invoke_resp):
        sup_contrast = run(own, live=True, options=dict(
            model=CLEAN, endpoint=STUB, provider='tests', protocol='responses',
            preset='quick', identity=False, routing=False, reasoning=True, tools=False,
            tokenizer=False, knowledge=False, media=False, context=False,
            parentId=rid, intent='version', allowContrast=True,
        ))
    assert sup_contrast['evidence']['plan']['contrast'] is True

    # Inspect batch_tree diff
    tree = _post(client, 'diff', {'mode': 'batch_tree', 'rootId': rid})
    assert tree['schema'] == 'bench-diff-view-1'
    assert tree['mode'] == 'batch_tree'
    lineage = tree['batchLineage']
    assert lineage['rootId'] == rid
    assert lineage['isRepeatRoot'] is False
    assert lineage['parentId'] == ''
    assert lineage['mergedBatchCount'] == 1
    assert lineage['contrastBatchCount'] == 1
    assert lineage['historicalAnomalyCount'] >= 1
    roles = [b['role'] for b in lineage['batches']]
    assert roles == ['initial', 'merged', 'contrast']
    assert lineage['batches'][2]['isolationReasons']

    # Verify recommendedActions treeBehavior distinction: attach_to_root vs new_root
    actions = {a['intent']: a for a in tree['recommendedActions']}
    for inc_intent in ('missing', 'anomalies', 'version', 'routing'):
        assert inc_intent in actions
        assert actions[inc_intent]['treeBehavior'] == 'attach_to_root'
    assert 'repeat' in actions
    assert actions['repeat']['treeBehavior'] == 'new_root'

    # Now perform a `repeat` run -> creates a NEW root with isRepeatRoot=True!
    rep = _live_reasoning_doc(own, variant=5, parent_id=rid, intent='repeat', pass_all=True)
    rep_id = rep['evidence']['id']
    assert rep_id != rid
    rep_tree = _post(client, 'diff', {'mode': 'batch_tree', 'rootId': rep_id})
    assert rep_tree['batchLineage']['rootId'] == rep_id
    assert rep_tree['batchLineage']['isRepeatRoot'] is True
    assert rep_tree['batchLineage']['parentId'] == rid

    # Pair diff between root and repeat new root is comparable with paired reasoning gain!
    pair_rep = _post(client, 'diff', {'mode': 'pair', 'leftId': rid, 'rightId': rep_id})
    assert pair_rep['comparability']['level'] == 'comparable'
    assert pair_rep['comparability']['allowDeltaClaims'] is True
    ab_dim = next(d for d in pair_rep['dimensions'] if d['key'] == 'ability')
    assert ab_dim['subLevel'] == 'comparable' and ab_dim['deltaText']


def test_b05_profile_changed_previous_compare_and_invalid_payloads(env_backend):
    client, state = env_backend
    own = state.model_identifier

    left = _live_reasoning_doc(own, variant=1)
    # Second live run on same channel (unpinned) -> compareTo='previous' finds first; compareTo='baseline' -> insufficient
    second = _live_reasoning_doc(own, variant=2)
    d_prev = _post(client, 'diff', {'mode': 'baseline', 'reportId': second['evidence']['id'], 'compareTo': 'previous'})
    assert d_prev['comparability']['level'] == 'comparable'
    assert d_prev['left']['id'] == left['evidence']['id']
    d_base_missing = _post(client, 'diff', {'mode': 'baseline', 'reportId': second['evidence']['id'], 'compareTo': 'baseline'})
    assert d_base_missing['comparability']['level'] == 'insufficient_evidence' and d_base_missing['left'] is None

    # Profile-only change -> reference_only with profile_changed
    def mut_prof(raw):
        raw['plan']['design']['profile'] = 'a' * 64
    right_prof = _clone_with_single_change(own, left, new_id='audit-' + '4' * 32, mutate_fn=mut_prof)
    d_prof = _post(client, 'diff', {'mode': 'pair', 'leftId': left['evidence']['id'], 'rightId': right_prof['evidence']['id']})
    assert d_prof['comparability']['level'] == 'reference_only'
    assert any(m['code'] == 'profile_changed' for m in d_prof['comparability']['mismatchReasons'])

    # Invalid requests fail closed with 422
    _post(client, 'diff', {'mode': 'invalid'}, status=422)
    _post(client, 'diff', {'mode': 'pair', 'leftId': left['evidence']['id']}, status=422)
    _post(client, 'diff', {'mode': 'baseline', 'reportId': left['evidence']['id'], 'compareTo': 'bogus'}, status=422)
    _post(client, 'diff', {'mode': 'batch_tree'}, status=422)

