"""B06 compatibility fixtures, scorer_hash invariance, L1/L2/L3/L4 gates, and wording boundary tests.

Covers v1.2.2 and v1.2.3 single-batch reports, merged reports (with batchDocs),
legacy reports (ab-audit-3, six, version), tampered fields, missing-batch corruption,
L3 rescore matching requirements, export/SQLite byte consistency, zero sensitive
sentinels, and unified verify_report.py CLI + service('verify') wording boundaries.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

import audit_sessions as AS
import backend_server as BS
import fingerprint_evidence as E
import fingerprint_history as H
import fingerprint_merge as M
import fingerprint_plan as P
import fingerprint_report as R
import fingerprint_verify as FV
import probe_runner as PB
import six_checks as SC
import specific_probes as SP
import verify_report
from tests_service_execution import run
from tests_service_foundations import LOCAL, MODEL, owner
from tests_service_history import CLEAN, synthetic

ROOT = Path(__file__).resolve().parent
VERIFY_CLI = ROOT / 'verify_report.py'
BASE = '/api/fingerprint/service/'
HEAD = {'X-Bench-Fingerprint': '1'}

V123_BASELINE_SCORER_HASH = 'd34b854dc4689bd82d9d76d059f4c85374c94a11dd085bdb37de9d9dcd07236e'

FORBIDDEN_ATTESTATION_PHRASES = (
    '官方认证',
    'L4 通过',
    'L4通过',
    '供应商身份证明',
    '官方已验证',
    '确认模型未掉包',
    '已证明服务商身份',
)


def _run_cli(report_path: Path, *, level: int = 2, local_path: Path | None = None) -> subprocess.CompletedProcess:
    cmd = [sys.executable, '-B', '-X', 'utf8', str(VERIFY_CLI), str(report_path), '--level', str(level)]
    if local_path is not None:
        cmd.extend(['--local-evidence', str(local_path)])
    return subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding='utf-8', timeout=30)


def _assert_wording_boundaries(payload: dict) -> None:
    text = json.dumps(payload, ensure_ascii=False)
    for bad in FORBIDDEN_ATTESTATION_PHRASES:
        assert bad not in text, f'Forbidden overclaiming wording found: {bad!r}'
    assert payload.get('L4') is None
    bounds = payload.get('levelBoundaries')
    assert isinstance(bounds, dict)
    assert set(bounds.keys()) == {'L1', 'L2', 'L3', 'L4'}
    assert 'L1' in bounds and '摘要' in bounds['L1']
    assert 'batchDocs' in bounds['L2'] or '复算' in bounds['L2']
    assert '重评分' in bounds['L3']
    assert '不可用' in bounds['L4'] and '不认证' in bounds['L4']


def _make_historical_cv3_doc(base_doc: dict, *, hist_scorer: str) -> dict:
    """Derive a pre-v1.2.2 controlVersion=3 historical-scorer document that still passes
    read-only L1/L2 verification cleanly."""
    raw = deepcopy(base_doc['evidence'])
    p = raw['plan']
    p['controlVersion'] = 3
    p['scorer'] = hist_scorer
    p['binding']['scorer'] = hist_scorer
    p['planId'] = E.digest({k: v for k, v in p.items() if k != 'planId'})
    for entry in raw['ledger']['entries']:
        entry.pop('endCause', None)
        entry.pop('wireState', None)
    return R.build(raw)


def _make_legacy_envelopes(owner) -> dict[str, dict]:
    """Construct genuine legacy envelopes for ab-audit-3, six, and version."""
    # 1) ab-audit-3
    row = dict(
        id='legacy-r1', at='2026-12-01T10:00:00+08:00', identity=MODEL,
        primary=MODEL, batchStatus='no_alert', models=2, state='supported',
        alternatives={}, signals=[], outside=0, votes=2, eligible=True, reason='',
        valid=6, planned=6, independent=6, duplicates=0, attempts=6, warnings=[],
        objectId='o-legacy', channelId='c-legacy',
    )
    audit_doc = AS.build(None, [row], 120, 10, 0, 'legacy-sess-1')
    audit_body = E.canonical(audit_doc)
    env_audit = {'record': audit_body, 'sha256': hashlib.sha256(audit_body.encode('utf-8')).hexdigest()}

    # 2) six (five-check / six-check legacy format)
    six_run = owner.run_identification(
        dict(model=MODEL, engine='dubias', sixChecks=True, includeTokenizer=False),
        record=False,
    )
    env_six = {'record': six_run['evidenceJSON'], 'sha256': six_run['evidenceDigest']}

    # 3) version (legacy version-verifier format)
    ver_run = owner.run_identification(
        dict(model=CLEAN, engine='dubias', versionCheck=True, versionBudget=6),
        record=False,
    )
    env_version = {'record': ver_run['evidenceJSON'], 'sha256': ver_run['evidenceDigest']}

    return {'ab-audit-3': env_audit, 'six': env_six, 'version': env_version}


def test_b06_v122_and_v123_single_and_merged_fixtures_l1_l2_and_corruption_rejected(owner, tmp_path):
    assert P.scorer_hash() == V123_BASELINE_SCORER_HASH

    # v1.2.3 single-batch root + supplement -> merged bundle with batchDocs
    root_v123 = run(owner, preset='standard', maxRequests=17)
    rid = root_v123['evidence']['id']
    sup_v123 = run(owner, parentId=rid, intent='missing')
    merged_v123 = H.merged_report(owner, rid)
    assert merged_v123['supplements']['count'] == 1
    bundle_v123 = dict(merged_v123, batchDocs=[root_v123, sup_v123])

    # v1.2.2 single-batch & merged fixtures (v1.2.2 shares controlVersion=4 & scorer_hash with v1.2.3;
    # plus test an earlier controlVersion=3 historical-scorer fixture for cross-version read-only L1/L2)
    root_v122_raw = deepcopy(root_v123['evidence'])
    root_v122_raw['id'] = 'audit-' + 'a' * 32
    root_v122_raw['at'] = '2026-12-28T10:00:00.000+08:00'
    root_v122_raw['finishedAt'] = '2026-12-28T10:01:00.000+08:00'
    single_v122 = R.build(root_v122_raw)
    sup_v122_raw = deepcopy(sup_v123['evidence'])
    sup_v122_raw['id'] = 'audit-' + 'b' * 32
    sup_v122_raw['at'] = '2026-12-28T10:05:00.000+08:00'
    sup_v122_raw['finishedAt'] = '2026-12-28T10:06:00.000+08:00'
    sup_v122_raw['plan']['parentId'] = single_v122['evidence']['id']
    sup_v122_raw['plan']['planId'] = E.digest({k: v for k, v in sup_v122_raw['plan'].items() if k != 'planId'})
    sup_v122_raw['prior']['timeline'] = [single_v122['result']['checkpoint']]
    sup_v122_raw['prior']['previous'] = H.comparison(single_v122)
    sup_v122 = R.build(sup_v122_raw)
    merged_v122 = M.merge_report(single_v122, [sup_v122])
    bundle_v122 = dict(merged_v122, batchDocs=[single_v122, sup_v122])

    hist_cv3_single = _make_historical_cv3_doc(root_v123, hist_scorer='3' * 64)

    for label, doc in (
        ('v122-single', single_v122),
        ('v123-single', root_v123),
        ('v122-merged', bundle_v122),
        ('v123-merged', bundle_v123),
        ('hist-cv3-single', hist_cv3_single),
    ):
        p_file = tmp_path / f'{label}.json'
        p_file.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding='utf-8')

        # L1 check via CLI
        r1 = _run_cli(p_file, level=1)
        assert r1.returncode == 0, f'{label} L1 failed: {r1.stderr}'
        j1 = json.loads(r1.stdout)
        assert j1['L1'] is True and j1['L2'] is False and j1['L3'] is None and j1['L4'] is None
        _assert_wording_boundaries(j1)

        # L2 check via CLI
        r2 = _run_cli(p_file, level=2)
        assert r2.returncode == 0, f'{label} L2 failed: {r2.stderr}'
        j2 = json.loads(r2.stdout)
        assert j2['L1'] is True and j2['L2'] is True and j2['L3'] is None and j2['L4'] is None
        if 'merged' in label:
            assert j2['batchesVerified'] == 2
        _assert_wording_boundaries(j2)

    # Corrupted merged fixtures: missing batchDocs or truncated batchDocs MUST fail L2
    for bad_name, mutated in (
        ('missing-batchDocs', {k: v for k, v in bundle_v123.items() if k != 'batchDocs'}),
        ('truncated-batchDocs', dict(bundle_v123, batchDocs=[root_v123])),
        ('v122-missing-batchDocs', {k: v for k, v in bundle_v122.items() if k != 'batchDocs'}),
    ):
        f_bad = tmp_path / f'{bad_name}.json'
        f_bad.write_text(json.dumps(mutated, ensure_ascii=False), encoding='utf-8')
        assert _run_cli(f_bad, level=1).returncode == 0  # L1 checks outer digest only
        res_l2 = _run_cli(f_bad, level=2)
        assert res_l2.returncode == 1
        assert '复核未通过' in res_l2.stderr

    # Tampered field (both raw and rehashed) MUST fail L2
    tampered_raw = deepcopy(root_v123)
    tampered_raw['result']['title'] = '已篡改标题'
    f_t1 = tmp_path / 'tampered-raw.json'
    f_t1.write_text(json.dumps(tampered_raw, ensure_ascii=False), encoding='utf-8')
    assert _run_cli(f_t1, level=1).returncode == 1
    assert _run_cli(f_t1, level=2).returncode == 1

    tampered_rehashed = deepcopy(tampered_raw)
    tampered_rehashed['sha256'] = E.digest({k: v for k, v in tampered_rehashed.items() if k != 'sha256'})
    f_t2 = tmp_path / 'tampered-rehashed.json'
    f_t2.write_text(json.dumps(tampered_rehashed, ensure_ascii=False), encoding='utf-8')
    assert _run_cli(f_t2, level=1).returncode == 0
    assert _run_cli(f_t2, level=2).returncode == 1


def test_b06_legacy_envelopes_verify_never_promote_trusted_and_reject_tamper_or_l3(owner, tmp_path):
    envelopes = _make_legacy_envelopes(owner)
    dummy_local = tmp_path / 'local.json'
    dummy_local.write_text(json.dumps({'id': 'x', 'reference': 'y', 'numeric': []}), encoding='utf-8')

    for name, env in envelopes.items():
        p_file = tmp_path / f'legacy-{name}.json'
        p_file.write_text(json.dumps(env, ensure_ascii=False), encoding='utf-8')

        res = _run_cli(p_file)
        assert res.returncode == 0, f'{name} failed: {res.stderr}'
        out = json.loads(res.stdout)
        assert out['historyTier'] == 'pending'
        assert out['trusted'] is False
        assert out['L3'] is None and out['L4'] is None
        assert '待核' in out['scope'] and '不提供 L3/L4' in out['scope']
        _assert_wording_boundaries(out)

        # L3 local rescore MUST be rejected for legacy reports
        res_l3 = _run_cli(p_file, local_path=dummy_local)
        assert res_l3.returncode == 1

        # Tampered legacy envelope MUST fail
        bad = dict(env, record=env['record'] + ' ')
        p_bad = tmp_path / f'legacy-{name}-tampered.json'
        p_bad.write_text(json.dumps(bad, ensure_ascii=False), encoding='utf-8')
        assert _run_cli(p_bad).returncode == 1


def test_b06_l3_rescore_requires_matching_samples_and_scorer_hash(owner, tmp_path):
    doc = run(owner, preset='standard')
    raw = doc['evidence']
    rep_file = tmp_path / 'v123-l3.json'
    rep_file.write_text(json.dumps(doc, ensure_ascii=False), encoding='utf-8')

    # Matching numeric + media local evidence -> L3 passes and names exact modules
    examples = SC.sample_set(owner, '', MODEL) + SC.sample_set(owner, '', MODEL, True)
    numeric_ans = [dict(c, attemptId=r['attemptId']) for c, r in zip(examples, raw['numeric']['rows'], strict=True)]
    media_rows = [r for r in raw['media'] if r['id'] != 'primitives']
    media_ans = [
        dict(attemptId=x['attemptId'], text=json.dumps(SP.service_oracle(x['id'], raw['seed'])['expected']))
        for x in media_rows
    ]
    local_ok = tmp_path / 'local-ok.json'
    local_ok.write_text(json.dumps({
        'id': raw['id'],
        'reference': raw['plan']['reference'],
        'numeric': numeric_ans,
        'media': media_ans,
    }, ensure_ascii=False), encoding='utf-8')
    r_ok = _run_cli(rep_file, local_path=local_ok)
    assert r_ok.returncode == 0, r_ok.stderr
    j_ok = json.loads(r_ok.stdout)
    assert j_ok['L1'] is True and j_ok['L2'] is True and j_ok['L4'] is None
    assert '数值' in j_ok['L3'] and '媒体' in j_ok['L3'] and '其余仅 L2' in j_ok['L3']
    _assert_wording_boundaries(j_ok)

    # Altered answer -> L3 fails closed
    bad_num = deepcopy(numeric_ans)
    bad_num[0]['text'] += ' 355'
    local_bad = tmp_path / 'local-bad.json'
    local_bad.write_text(json.dumps({
        'id': raw['id'],
        'reference': raw['plan']['reference'],
        'numeric': bad_num,
    }, ensure_ascii=False), encoding='utf-8')
    assert _run_cli(rep_file, local_path=local_bad).returncode == 1

    # Mismatched scorer_hash -> L3 MUST reject even with matching samples!
    other_raw = deepcopy(raw)
    other_raw['plan']['scorer'] = '0' * 64
    other_raw['plan']['binding']['scorer'] = '0' * 64
    other_raw['plan']['planId'] = E.digest({k: v for k, v in other_raw['plan'].items() if k != 'planId'})
    other_doc = R.build(other_raw)
    other_file = tmp_path / 'other-scorer.json'
    other_file.write_text(json.dumps(other_doc, ensure_ascii=False), encoding='utf-8')
    # L2 still passes for self-consistent historical scorer doc, while L3 rejects scorer mismatch!
    assert _run_cli(other_file, level=2).returncode == 0
    r_mismatch = _run_cli(other_file, local_path=local_ok)
    assert r_mismatch.returncode == 1
    assert '评分器版本不同' in r_mismatch.stderr


def test_b06_export_matches_db_zero_sentinels_and_service_verify_wording(monkeypatch, tmp_path):
    secret_key = 'sk-test-sentinel-9999'
    priv_deploy = 'priv-node-sentinel-42'
    priv_reply = 'reflected-token-sentinel-abc'

    def reply(**kw):
        return dict(
            text=priv_reply,
            responseModel=kw['model'],
            systemFingerprint='fp-secret-sentinel',
            wireFormat='openai:text',
            replyIdDigest='rid-secret-sentinel',
            promptTokens=12,
            completionTokens=4,
        )

    monkeypatch.setattr(PB, '_http_call', reply)
    state = BS.BenchBackendState(use_live_host=False, is_capture=True, auto_weather=False, allow_geo_sync=False)
    try:
        with TestClient(BS.create_app(state)) as client:
            params = dict(
                mode='http', endpoint=LOCAL, model=MODEL, preset='quick',
                identity=False, reasoning=True, apiKey=secret_key, auditDeployment=priv_deploy,
            )
            planned = client.post(BASE + 'plan', json=params, headers=HEAD).json()
            ran = client.post(BASE + 'run', json=dict(
                params, planId=planned['plan']['planId'], authorization=planned['authorization'], accept=True,
            ), headers=HEAD).json()
            doc = ran['report']
            rid = doc['evidence']['id']

            # Export matches stored report canonically
            exported_str = client.post(BASE + 'export', json={'id': rid, 'sha256': doc['sha256']}, headers=HEAD).json()['json']
            stored_doc = client.post(BASE + 'report', json={'id': rid}, headers=HEAD).json()['report']
            assert E.canonical(json.loads(exported_str)) == E.canonical(stored_doc)

            # Sensitive sentinels = 0 hits in export AND SQLite file
            db_bytes = E.store_path(state.model_identifier).read_bytes()
            for sentinel in (secret_key, priv_deploy, priv_reply, 'fp-secret-sentinel', LOCAL):
                assert sentinel not in exported_str
                assert sentinel.encode('utf-8') not in db_bytes

            # service('verify') matches CLI verify_report.py wording boundaries
            svc_ver = client.post(BASE + 'verify', json={'id': rid}, headers=HEAD).json()
            assert svc_ver['L1'] is True and svc_ver['L2'] is True and svc_ver['L3'] is None and svc_ver['L4'] is None
            _assert_wording_boundaries(svc_ver)

            exp_file = tmp_path / 'exported.json'
            exp_file.write_text(exported_str, encoding='utf-8')
            cli_res = _run_cli(exp_file)
            assert cli_res.returncode == 0, cli_res.stderr
            cli_ver = json.loads(cli_res.stdout)
            assert cli_ver['sha256'] == svc_ver['sha256']
            assert cli_ver['L1'] == svc_ver['L1'] and cli_ver['L2'] == svc_ver['L2']
            assert cli_ver['L3'] is None and cli_ver['L4'] is None
            _assert_wording_boundaries(cli_ver)
    finally:
        state.stop()
