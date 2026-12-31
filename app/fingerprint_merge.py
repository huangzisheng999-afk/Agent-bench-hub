"""Deterministic in-place report merging from immutable batch records.

Underlying storage remains strictly batch-by-batch and append-only. This module
combines a root report with its supplement batches into one coherent view while
enforcing four invariants:
1. Retesting an anomaly updates current status without erasing historical anomalies.
2. A failed/incomplete supplement never overwrites previously valid evidence.
3. Model, channel, protocol, environment, or key-parameter drift isolates a batch
   as a contrast batch instead of mixing it into primary statistics.
4. Additional sampling never inflates independent evidence counts; every sample is
   deduplicated and gated by actual validity and independence.
"""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
from datetime import datetime
import math
import statistics

import audit_risk as AR
import audit_timeline as T
import fingerprint_analysis as A
import fingerprint_evidence as E
import fingerprint_plan as P
import fingerprint_report as R
import version_verifier as V

SUPPLEMENT_INTENTS = frozenset(('missing', 'anomalies', 'version', 'routing'))
INTENT_LABELS = {
    'new': '初始检测',
    'repeat': '整轮重测',
    'missing': '补采缺测项',
    'anomalies': '重测异常项',
    'version': '追加版本采样',
    'routing': '追加混用采样',
}


def is_supplement_intent(intent: str | None) -> bool:
    return intent in SUPPLEMENT_INTENTS


def is_supplement_doc(doc: dict) -> bool:
    plan = (doc.get('evidence') or {}).get('plan') or {}
    return bool(plan.get('parentId') and plan.get('intent') in SUPPLEMENT_INTENTS)


def is_supplement_summary(summary: dict) -> bool:
    return bool(summary.get('parentId') and summary.get('intent') in SUPPLEMENT_INTENTS)


def _format_hhmm(iso_ts: str | None) -> str:
    if not iso_ts:
        return '—'
    try:
        dt = datetime.fromisoformat(iso_ts)
        return dt.strftime('%H:%M')
    except ValueError:
        return str(iso_ts)[:16]


def check_batch_compatibility(root_doc: dict, batch_doc: dict) -> tuple[bool, list[str]]:
    """Verify whether a supplement batch can legally merge into root_doc's primary statistics."""
    rp = root_doc['evidence']['plan']
    bp = batch_doc['evidence']['plan']
    rb = rp['binding']
    bb = bp['binding']
    re_env = root_doc['evidence']['environment']
    be_env = batch_doc['evidence']['environment']

    reasons: list[str] = []
    if any(rb[k] != bb[k] for k in ('channelId', 'mode', 'source', 'client', 'provider',
                                     'endpointId', 'accountId', 'group')):
        reasons.append('渠道或来源变化')
    if rb['claimedModel'] != bb['claimedModel']:
        reasons.append('声明模型变化')
    if rb['protocol'] != bb['protocol']:
        reasons.append('接口协议变化')
    if rb['reasoning'] != bb['reasoning']:
        reasons.append('推理档位变化')
    if rb['deploymentId'] != bb['deploymentId']:
        reasons.append('环境备注标识变化')
    if rb['reference'] != bb['reference']:
        reasons.append('参考库版本变化')
    if rb['scorer'] != bb['scorer']:
        reasons.append('评分器版本变化')
    if ('c6_retention' in rp['design']['contextProbes'] and
            'c6_retention' in bp['design']['contextProbes'] and
            rp['design']['depth'] != bp['design']['depth']):
        reasons.append('长上下文深度变化')
    if (rp.get('knowledgeDigest') and bp.get('knowledgeDigest') and
            rp['knowledgeDigest'] != bp['knowledgeDigest']):
        reasons.append('知识参考版本变化')

    # Runtime environment drift checks
    if be_env.get('changed'):
        reasons.append('补测期间响应标识或部署变化')
    if be_env.get('responseConflict'):
        reasons.append('补测返回型号与声明不一致')
    if batch_doc['evidence'].get('referenceChanged'):
        reasons.append('补测期间参考库或评分器变化')

    r_models = {x for x in re_env.get('modelTag', ()) if x}
    b_models = {x for x in be_env.get('modelTag', ()) if x}
    if r_models and b_models and r_models != b_models:
        reasons.append('服务端返回型号标识变化')

    r_deploys = {x for x in re_env.get('deploymentTag', ()) if x}
    b_deploys = {x for x in be_env.get('deploymentTag', ()) if x}
    if r_deploys and b_deploys and r_deploys != b_deploys:
        reasons.append('服务端部署指纹变化')

    r_wires = {x for x in re_env.get('wireTag', ()) if x}
    b_wires = {x for x in be_env.get('wireTag', ()) if x}
    if r_wires and b_wires and r_wires != b_wires:
        reasons.append('数值传输协议形态变化')

    if bp.get('contrast') and not reasons:
        reasons.append('主动标记为独立对照批次')

    return len(reasons) == 0, reasons


def _compact_item_event(item: dict, doc: dict) -> dict:
    e = doc['evidence']
    rec = dict(
        batchId=e['id'],
        intent=e['plan']['intent'],
        at=e['at'],
        passed=item.get('passed'),
        status=item.get('status'),
    )
    if 'cacheStatus' in item:
        rec['cacheStatus'] = item['cacheStatus']
    return rec


def _merge_capabilities(root_doc: dict, compatible_docs: list[dict]):
    root_caps = root_doc['result']['capabilities']
    root_plan = root_doc['evidence']['plan']
    merged_caps = {}
    historical_anomalies = []

    for section in ('reasoning', 'tools', 'media', 'context'):
        base_cap = root_caps[section]
        slot_order = []
        slot_state = {}

        for item in base_cap['items']:
            key = (item['group'], item.get('item') or item.get('id'))
            slot_order.append(key)
            eff = deepcopy(item)
            ev0 = _compact_item_event(item, root_doc)
            is_anom = item.get('passed') is False
            slot_state[key] = dict(
                effective=eff,
                history=[ev0],
                historicalAnomaly=is_anom,
                originalAnomaly=deepcopy(ev0) if is_anom else None,
                retestResolved=False,
                resolvedAt=None,
                resolvedBatchId=None,
                updatedByBatch=None,
            )

        for b in compatible_docs[1:]:
            b_cap = b['result']['capabilities'][section]
            b_id = b['evidence']['id']
            b_at = b['evidence']['at']
            for item in b_cap['items']:
                key = (item['group'], item.get('item') or item.get('id'))
                if key not in slot_state:
                    continue
                st = slot_state[key]
                ev = _compact_item_event(item, b)
                st['history'].append(ev)
                cur = st['effective']

                # Preserve valid cache status on c2_drift across batches (Rule 2)
                prior_cache = cur.get('cacheStatus') if section == 'context' and item.get('id') == 'c2_drift' else None
                new_cache = item.get('cacheStatus') if section == 'context' and item.get('id') == 'c2_drift' else None

                if item.get('passed') is None:
                    # Rule 2: failed / unavailable / duplicate supplement NEVER overwrites valid evidence.
                    if cur.get('passed') is None:
                        updated = deepcopy(item)
                        if prior_cache in ('hit', 'miss') and new_cache not in ('hit', 'miss'):
                            updated['cacheStatus'] = prior_cache
                        st['effective'] = updated
                    elif prior_cache not in ('hit', 'miss') and new_cache in ('hit', 'miss'):
                        cur['cacheStatus'] = new_cache
                        st['updatedByBatch'] = b_id
                    continue

                if item.get('passed') is True:
                    updated = deepcopy(item)
                    if prior_cache in ('hit', 'miss') and new_cache not in ('hit', 'miss'):
                        updated['cacheStatus'] = prior_cache
                    if cur.get('passed') is False or st['historicalAnomaly']:
                        # Rule 1: update status to pass, permanently preserve original anomaly record.
                        st['effective'] = updated
                        st['retestResolved'] = True
                        st['resolvedAt'] = b_at
                        st['resolvedBatchId'] = b_id
                        st['updatedByBatch'] = b_id
                    elif cur.get('passed') is None:
                        st['effective'] = updated
                        st['updatedByBatch'] = b_id
                    elif prior_cache not in ('hit', 'miss') and new_cache in ('hit', 'miss'):
                        st['effective'] = updated
                        st['updatedByBatch'] = b_id
                    continue

                # item['passed'] is False (still anomalous or newly detected anomaly)
                updated = deepcopy(item)
                if prior_cache in ('hit', 'miss') and new_cache not in ('hit', 'miss'):
                    updated['cacheStatus'] = prior_cache
                st['effective'] = updated
                st['historicalAnomaly'] = True
                st['retestResolved'] = False
                st['resolvedAt'] = None
                st['resolvedBatchId'] = None
                if st['originalAnomaly'] is None:
                    st['originalAnomaly'] = deepcopy(ev)
                st['updatedByBatch'] = b_id

        merged_items = []
        for key in slot_order:
            st = slot_state[key]
            row = deepcopy(st['effective'])
            if st['historicalAnomaly']:
                row['historicalAnomaly'] = True
                row['retestResolved'] = st['retestResolved']
                row['originalAnomaly'] = st['originalAnomaly']
                historical_anomalies.append(dict(
                    section=section,
                    group=row['group'],
                    slot=row.get('item') or row.get('id'),
                    label=row.get('test') or P.NAMES.get(section, section),
                    originalStatus=st['originalAnomaly']['status'],
                    originalBatchId=st['originalAnomaly']['batchId'],
                    originalAt=st['originalAnomaly']['at'],
                    currentStatus=row.get('status'),
                    currentPassed=row.get('passed'),
                    resolved=st['retestResolved'],
                    resolvedBatchId=st['resolvedBatchId'],
                    resolvedAt=st['resolvedAt'],
                ))
            if len(st['history']) > 1:
                row['attemptHistory'] = st['history']
            if st['updatedByBatch']:
                row['updatedByBatch'] = st['updatedByBatch']
            merged_items.append(row)

        cap_out = dict(R.measure(merged_items, base_cap['planned']), items=merged_items)
        cap_out['historicalFailed'] = sum(1 for x in merged_items if x.get('historicalAnomaly'))
        cap_out['resolvedAnomalies'] = sum(1 for x in merged_items if x.get('retestResolved'))
        if section == 'context':
            cap_out['cacheMissing'] = bool(
                root_plan['options']['deepCacheCheck']
                and 'c2_drift' in root_plan['design']['contextProbes']
                and any(x.get('id') == 'c2_drift' and x.get('cacheStatus') not in ('hit', 'miss')
                        for x in merged_items)
            )
        if section == 'media':
            cap_out['notApplicable'] = base_cap['notApplicable']
            cap_out['profileMatched'] = base_cap['profileMatched']
            cap_out['hostAssisted'] = sum(x.get('status') == 'host_pass' for x in merged_items)
            cap_out['native'] = sum(x.get('status') == 'native_pass' and x.get('id') != 'primitives'
                                    for x in merged_items)
            cap_out['boundary'] = sum(x.get('status') == 'boundary_consistent' for x in merged_items)
        merged_caps[section] = cap_out

    ability = R.measure(
        [x for k, t in merged_caps.items() if k != 'context' for x in t['items']],
        sum(t['planned'] for k, t in merged_caps.items() if k != 'context'),
    )
    ability['historicalFailed'] = sum(merged_caps[k]['historicalFailed'] for k in ('reasoning', 'tools', 'media'))
    ability['resolvedAnomalies'] = sum(merged_caps[k]['resolvedAnomalies'] for k in ('reasoning', 'tools', 'media'))
    return merged_caps, ability, historical_anomalies


def _merge_auxiliary_modules(root_doc: dict, compatible_docs: list[dict]):
    """Merge tokenizer, distribution, and knowledge while respecting Rules 1 & 2."""
    historical = []

    # Tokenizer
    tok = deepcopy(root_doc['result']['tokenizer'])
    tok_hist_anom = bool(tok['enabled'] and tok['complete'] and (tok['conflict'] or not tok['stable']))
    tok_orig = dict(batchId=root_doc['evidence']['id'], at=root_doc['evidence']['at'],
                    claim=tok.get('claim'), stable=tok.get('stable')) if tok_hist_anom else None
    for b in compatible_docs[1:]:
        bt = b['result']['tokenizer']
        if not bt['enabled']:
            continue
        if bt['complete']:
            cur_anom = bool(bt['conflict'] or not bt['stable'])
            if cur_anom:
                tok_hist_anom = True
                if tok_orig is None:
                    tok_orig = dict(batchId=b['evidence']['id'], at=b['evidence']['at'],
                                    claim=bt.get('claim'), stable=bt.get('stable'))
            tok = deepcopy(bt)
            if tok_hist_anom:
                tok['historicalAnomaly'] = True
                tok['retestResolved'] = not cur_anom
                tok['originalAnomaly'] = tok_orig
        # Rule 2: incomplete tokenizer retest never overwrites a complete tokenizer result.
    if tok_hist_anom:
        historical.append(dict(
            section='tokenizer', group=1, slot='tokenizer', label=P.NAMES['tokenizer'],
            originalStatus='conflict' if (tok_orig and tok_orig.get('claim') in ('mismatch', 'conflict', 'inconsistent', 'different')) else 'unstable',
            originalBatchId=tok_orig['batchId'], originalAt=tok_orig['at'],
            currentStatus=tok.get('claim') or ('stable' if tok.get('stable') else 'unstable'),
            currentPassed=not (tok.get('conflict') or not tok.get('stable')) if tok.get('complete') else None,
            resolved=bool(tok.get('retestResolved')),
            resolvedBatchId=None, resolvedAt=None,
        ))

    # Distribution
    dist = deepcopy(root_doc['result']['distribution'])
    dist_hist_anom = bool(dist['enabled'] and dist['complete'] and
                          (dist['rejected'] or (dist.get('mixture') or {}).get('state') == 'review'))
    dist_orig = dict(batchId=root_doc['evidence']['id'], at=root_doc['evidence']['at'],
                     rejected=dist.get('rejected')) if dist_hist_anom else None
    for b in compatible_docs[1:]:
        bd = b['result']['distribution']
        if not bd['enabled']:
            continue
        if bd['complete'] or (not dist['complete'] and bd['valid'] > dist['valid']):
            cur_anom = bool(bd['complete'] and (bd['rejected'] or (bd.get('mixture') or {}).get('state') == 'review'))
            if cur_anom:
                dist_hist_anom = True
                if dist_orig is None:
                    dist_orig = dict(batchId=b['evidence']['id'], at=b['evidence']['at'],
                                     rejected=bd.get('rejected'))
            dist = deepcopy(bd)
            if dist_hist_anom:
                dist['historicalAnomaly'] = True
                dist['retestResolved'] = not cur_anom
                dist['originalAnomaly'] = dist_orig
    if dist_hist_anom:
        historical.append(dict(
            section='distribution', group=1, slot='distribution', label=P.NAMES['distribution'],
            originalStatus='rejected' if (dist_orig and dist_orig.get('rejected')) else 'review',
            originalBatchId=dist_orig['batchId'], originalAt=dist_orig['at'],
            currentStatus='rejected' if dist.get('rejected') else 'ok',
            currentPassed=not (dist.get('rejected') or (dist.get('mixture') or {}).get('state') == 'review') if dist.get('complete') else None,
            resolved=bool(dist.get('retestResolved')),
            resolvedBatchId=None, resolvedAt=None,
        ))

    # Knowledge
    know = deepcopy(root_doc['result']['identity']['review'].get('knowledge'))
    know_hist_opposes = bool(know and know.get('opposes'))
    know_orig = dict(batchId=root_doc['evidence']['id'], at=root_doc['evidence']['at'],
                     matches=know.get('matches')) if know_hist_opposes else None
    for b in compatible_docs[1:]:
        bk = b['result']['identity']['review'].get('knowledge')
        if not bk:
            continue
        if bk.get('matches'):
            if bk.get('opposes'):
                know_hist_opposes = True
                if know_orig is None:
                    know_orig = dict(batchId=b['evidence']['id'], at=b['evidence']['at'],
                                     matches=bk.get('matches'))
            know = deepcopy(bk)
            if know_hist_opposes:
                know['historicalOpposes'] = True
                know['opposes'] = True  # Rule 1: knowledge counterevidence is never erased by re-asking.
    if know_hist_opposes:
        historical.append(dict(
            section='knowledge', group=1, slot='knowledge', label=P.NAMES['knowledge'],
            originalStatus='opposes', originalBatchId=know_orig['batchId'], originalAt=know_orig['at'],
            currentStatus='opposes', currentPassed=False, resolved=False,
            resolvedBatchId=None, resolvedAt=None,
        ))

    return tok, dist, know, historical


def _merge_numeric_and_routing(root_doc: dict, compatible_docs: list[dict], tok: dict, dist: dict, know: dict | None):
    """Merge numeric evidence, identity/version judgment, and V2/V3 routing across compatible batches."""
    root_e = root_doc['evidence']
    root_r = root_doc['result']
    root_p = root_e['plan']
    root_ctx = root_r['context']
    prior_before = root_e['prior']

    numeric_batches = [b for b in compatible_docs if b['evidence']['numeric']['rows'] or b['evidence']['plan']['design']['numbers']]
    has_numeric_supplement = any(b is not root_doc for b in numeric_batches)
    routing_enabled = bool(root_p['flags']['routing'] or any(
        b['evidence']['plan']['flags']['routing'] or b['evidence']['plan']['intent'] == 'routing'
        for b in compatible_docs
    ))

    # Track historical numeric/routing anomalies across ALL compatible batches (Rule 1)
    numeric_historical = []
    for b in numeric_batches:
        br = b['result']
        be = b['evidence']
        bi = br['identity']
        brout = br['routing']
        if (brout['v2Alert'] or brout['v3Alarm'] or brout['v2'].get('hits')
                or bi['compatible'] is False or bi['batchCompatible'] is False
                or be['environment']['changed'] or be['environment']['responseConflict']):
            reason = ('v3_alarm' if brout['v3Alarm'] else
                      'v2_suspected' if brout['v2Alert'] else
                      'response_conflict' if be['environment']['responseConflict'] else
                      'environment_changed' if be['environment']['changed'] else
                      'incompatible' if (bi['compatible'] is False or bi['batchCompatible'] is False) else
                      'routing_hits')
            numeric_historical.append(dict(
                section='numbers', group=1, slot='numbers', label=P.NAMES['numbers'],
                originalStatus=reason, originalBatchId=be['id'], originalAt=be['at'],
                currentStatus=reason, currentPassed=False, resolved=False,
                resolvedBatchId=None, resolvedAt=None,
            ))

    # Fast path: no supplement touched numeric, tokenizer, distribution, or knowledge -> keep root numeric/routing verbatim.
    aux_changed = (
        root_p['design']['numbers'] > 0
        and (tok != root_r['tokenizer'] or dist != root_r['distribution']
             or know != root_r['identity']['review'].get('knowledge'))
    )
    if not has_numeric_supplement and not aux_changed:
        identity = deepcopy(root_r['identity'])
        if know is not None:
            identity['review']['knowledge'] = know
        samples = deepcopy(root_r['samples'])
        routing = deepcopy(root_r['routing'])
        history = deepcopy(root_r['history'])
        return dict(
            samples=samples,
            grades=deepcopy(root_r['grades']),
            numericPlanned=root_r['numericPlanned'],
            valid=root_r['valid'],
            rankable=root_r['rankable'],
            independent=root_r['independent'],
            identity=identity,
            routing=routing,
            history=history,
            checkpoint=deepcopy(root_r['checkpoint']),
            routingEnabled=routing_enabled,
            numericHistorical=numeric_historical,
        )

    # Full cross-batch deduplicated numeric merge (Rule 4)
    seen = set(prior_before.get('seen', ()))
    merged_samples = []
    all_pairs = []          # (row_dict, sample_dict, batch_doc)
    nondup_triples = []     # dicts per non-duplicate triple
    planned = root_p['design']['numbers']
    any_env_changed = bool(root_e['environment']['changed'])
    any_resp_conflict = bool(root_e['environment']['responseConflict'])
    any_ref_changed = bool(root_e.get('referenceChanged'))

    for b in numeric_batches:
        be = b['evidence']
        br = b['result']
        bp = be['plan']
        any_env_changed = any_env_changed or bool(be['environment']['changed'])
        any_resp_conflict = any_resp_conflict or bool(be['environment']['responseConflict'])
        any_ref_changed = any_ref_changed or bool(be.get('referenceChanged'))
        attempts = {a['attemptId']: a for a in be['ledger']['entries']}
        b_rows = be['numeric']['rows']
        b_samples = br['samples']
        b_pairs = []
        b_unique_valid = 0

        for d, s in zip(b_rows, b_samples):
            a = attempts.get(d.get('attemptId'), {})
            tags = A.duplicate_keys(d, a)
            is_dup = bool(s['duplicate'] or not seen.isdisjoint(tags))
            seen.update(tags)
            ms = deepcopy(s)
            ms['batchId'] = be['id']
            ms['batchIntent'] = bp['intent']
            ms['batchAt'] = be['at']
            if is_dup and not ms['duplicate']:
                ms.update({k: False for k in E.USES[1:]})
                ms.update(duplicate=True, independent=False, grade='C' if ms['canRank'] else 'D')
                if 'duplicate' not in ms['reasons']:
                    ms['reasons'].append('duplicate')
            if E.row_valid(d) and not ms['duplicate']:
                b_unique_valid += 1
            merged_samples.append(ms)
            b_pairs.append((d, ms, b))
            all_pairs.append((d, ms, b))

        # Rule 2: additive version/routing supplements only expand planned when they produced valid data
        bn = bp['design']['numbers']
        if b is not root_doc and bn > 0:
            if bp['intent'] in ('version', 'routing'):
                if b_unique_valid > 0:
                    planned += bn
            # missing/anomalies fill existing denominator; floor applied below

        # Collect triples
        num = be['numeric']
        rev = num['review']
        for m, rank in enumerate(num['ranks']):
            t_pairs = b_pairs[3 * m: 3 * m + 3]
            if len(t_pairs) != 3:
                continue
            if any(ms['duplicate'] for _, ms, _ in t_pairs):
                continue
            all_valid = all(E.row_valid(d) for d, _, _ in t_pairs)
            all_support = all_valid and all(ms['canSupportVersion'] for _, ms, _ in t_pairs)
            rev_batch = rev['batches'][m] if m < len(rev.get('batches') or []) else None
            nondup_triples.append(dict(
                batchId=be['id'],
                rank=rank,
                revBatch=rev_batch,
                revPair=list(rev.get('pair') or []),
                revRefs=deepcopy(rev.get('references') or []),
                tau=rev.get('tau'),
                allValid=all_valid,
                allSupport=all_support,
            ))

    valid = sum(E.row_valid(d) and not ms['duplicate'] for d, ms, _ in all_pairs)
    rankable = sum(ms['canRank'] and not ms['duplicate'] for _, ms, _ in all_pairs)
    independent = sum(ms['independent'] and not ms['duplicate'] for _, ms, _ in all_pairs)
    grades = dict(Counter(ms['grade'] for _, ms, _ in all_pairs))
    planned = max(planned, valid)

    scored_ranks = [t['rank'] for t in nondup_triples if t['rank'].get('decision') == 'scored']
    use_ranks = scored_ranks or [t['rank'] for t in nondup_triples if t['rank'].get('scores')]
    ranked = A.rankings(dict(ranks=use_ranks))
    first = ranked[0]['model'] if ranked else None
    gap = round(ranked[0]['score'] - ranked[1]['score'], 6) if len(ranked) > 1 else None
    single = Counter(d['winner'] for d, ms, _ in all_pairs if not ms['duplicate'] and d.get('winner'))

    clean_triples = [t for t in nondup_triples if t['allValid'] and t['revBatch'] is not None and len(t['revPair']) == 2]
    merged_pair = [x['model'] for x in ranked[:2]]

    # Build combined review from clean triples
    aligned_batches = []
    aligned_refs = None
    cross_primary_split = False
    if clean_triples and len(merged_pair) == 2:
        batch_primaries = {t['revPair'][0] for t in clean_triples if t['revPair']}
        cross_primary_split = len(batch_primaries) > 1
        for t in clean_triples:
            if t['revPair'] == merged_pair:
                aligned_batches.append(deepcopy(t['revBatch']))
                if aligned_refs is None:
                    aligned_refs = deepcopy(t['revRefs'])
            elif t['revPair'] == [merged_pair[1], merged_pair[0]]:
                rb = deepcopy(t['revBatch'])
                rb['distances'] = [rb['distances'][1], rb['distances'][0]]
                aligned_batches.append(rb)
                if aligned_refs is None:
                    aligned_refs = [deepcopy(t['revRefs'][1]), deepcopy(t['revRefs'][0])]

    if len(clean_triples) == len(aligned_batches) and aligned_batches and aligned_refs:
        review = dict(
            version=V.VERSION,
            pair=list(merged_pair),
            references=aligned_refs,
            batches=aligned_batches,
            method='shared-rerank-v2',
            tau=clean_triples[0]['tau'],
            calibratedOpenSet=False,
        )
        if know:
            matches = know.get('matches') or [0, 0]
            review['knowledge'] = dict(know, opposes=bool(know.get('opposes') or (know['count'] >= 2 and matches[1] >= matches[0] + 2)))
        if len(clean_triples) < 2:
            quality = '缺少两批完整且可评分的数值样本'
        elif not all(t['allSupport'] for t in clean_triples):
            quality = '来源、独立性或样本质量不满足正式条件'
        elif any_ref_changed:
            quality = '采样期间参考或评分器已变更'
        else:
            quality = ''
        review.update(V.summarize(review, quality, any_env_changed))
        batch_votes = dict(V._votes(review))
    else:
        # Fallback when clean triples have differing runner-up pairs or < 2 clean triples
        base_rev = deepcopy(root_e['numeric']['review'])
        if merged_pair:
            base_rev['pair'] = list(merged_pair)
        if know:
            matches = know.get('matches') or [0, 0]
            base_rev['knowledge'] = dict(know, opposes=bool(know.get('opposes') or (know['count'] >= 2 and matches[1] >= matches[0] + 2)))
        votes_counter = Counter()
        any_outside = False
        for t in clean_triples:
            sub_rev = dict(pair=t['revPair'], references=t['revRefs'], batches=[t['revBatch']])
            votes_counter.update(V._votes(sub_rev))
            if all(d > r['radius'] for d, r in zip(t['revBatch']['distances'], t['revRefs'])):
                any_outside = True
        quality = (
            '缺少两批完整且可评分的数值样本' if len(clean_triples) < 2 else
            '来源、独立性或样本质量不满足正式条件' if not all(t['allSupport'] for t in clean_triples) else
            '采样期间参考或评分器已变更' if any_ref_changed else ''
        )
        if cross_primary_split:
            v_status, v_reason = 'uncertain', '不同批次主要候选不一致，禁止合并确认版本'
            v2_route = dict(status='suspected', label='疑似混用', reason='不同批次支持不同主要候选，建议复核',
                            batchVotes=dict(votes_counter), pairedBatches=True, bilateral=False,
                            challenger=merged_pair[1] if len(merged_pair) > 1 else None, hits=len(clean_triples),
                            count=3 * len(clean_triples), alternatives={}, gain=0.0, penalty=0.0,
                            noiseBudget=V.NOISE_BUDGET)
        elif any_outside:
            v_status, v_reason = 'outside', '存在超出参考范围的数值批次'
            v2_route = dict(status='insufficient', label='混用证据不足', reason=v_reason)
        elif (not quality and first and len(clean_triples) >= 2 and not any_env_changed
              and not (base_rev.get('knowledge') or {}).get('opposes')
              and votes_counter[first] >= max(2, math.ceil(2 * len(clean_triples) / 3))):
            v_status, v_reason = 'supported', '多批重排和参考距离支持主要版本；是否混用另行判断'
            # Preserve any batch-level suspected routing alert (Rule 1)
            any_b_suspected = any(b['result']['routing']['v2Alert'] for b in numeric_batches)
            v2_route = dict(
                status='suspected' if any_b_suspected else 'no_alert',
                label='疑似混用' if any_b_suspected else '未检出混用',
                reason='历史批次存在混用初筛线索' if any_b_suspected else '未见一致的第二来源信号；不等于纯路由',
                batchVotes=dict(votes_counter), pairedBatches=False, bilateral=False,
                challenger=None, hits=0, count=3 * len(clean_triples), alternatives={},
                gain=0.0, penalty=0.0, noiseBudget=V.NOISE_BUDGET,
            )
        else:
            v_status = 'insufficient' if quality else 'uncertain'
            v_reason = quality or '跨批候选对不同，尚不足以确认具体版本'
            v2_route = dict(status='insufficient', label='混用证据不足', reason=v_reason)
        review = dict(
            base_rev,
            status=v_status,
            reason=v_reason,
            nameChanges=any_env_changed,
            identity=dict(status=v_status, model=first if v_status == 'supported' else None, reason=v_reason),
            routing=v2_route,
        )
        batch_votes = dict(votes_counter)

    # Open-set & version-support admission checks (mirrors fingerprint_analysis.identity)
    valid_count_for_maj = sum(1 for d, ms, _ in all_pairs if not ms['duplicate'] and d.get('winner'))
    reasons = []
    if review['status'] == 'outside':
        reasons.append('绝对距离超出参考范围')
    if first and valid == 3 and planned == 3 and not quality:
        if (not review.get('pair') or not all(review.get('batches') or [])
                or any(r['groups'] < V.MIN_GROUPS or r['looWins'] < V.MIN_LOO * r['groups']
                       or r['gapFloor'] <= 0 for r in review.get('references') or [])
                or not V._votes(review)[first]):
            reasons.append('本批与留组参考的绝对距离或分离度不足')
    if first and gap is not None and gap < V.MIN_MARGIN:
        reasons.append('前两名分差不足')
    if first and valid_count_for_maj and single[first] * 2 <= valid_count_for_maj:
        reasons.append('单题首选未形成多数')
    if review['status'] != 'supported' and (len(clean_triples) >= 2 or planned >= 6):
        reasons.append(review['reason'])
    if len(clean_triples) < 2 and planned >= 6:
        reasons.append('完整独立数值批次不足两批')
    if any_resp_conflict:
        reasons.append('响应标识与请求型号有差异')
    if tok.get('conflict'):
        reasons.append('稳定的词表计量与声明不符')
    disagreement = bool(dist.get('eligible') and first and dist.get('first')
                        and not E.same_model(dist['first'], first) and dist.get('clearGap'))
    if dist.get('rejected'):
        reasons.append('短回答分布超出可用参考范围')
    if disagreement:
        reasons.append('短回答与数值首选存在分歧')
    if any_env_changed:
        reasons.append('部署、模板或响应标识变化')
    if cross_primary_split:
        reasons.append('不同批次首选候选不一致')

    supported = bool(first and not reasons and root_p['flags']['identity']
                     and review['status'] == 'supported' and len(clean_triples) >= 2 and not quality)
    batch_ok = bool(first and root_p['flags']['identity'] and not reasons
                    and len(clean_triples) == 1 and planned == 3
                    and all(ms['canSupportIdentity'] for _, ms, _ in all_pairs if not ms['duplicate']))
    exact = root_ctx['alias'] == 'exact'
    compatible = (first == root_ctx['model']) if supported and exact else None
    batch_compatible = (first == root_ctx['model']) if batch_ok and exact else None

    identity = dict(
        candidates=ranked,
        nearest=first or dist.get('first'),
        gap=gap,
        family=A.SC.family(first or dist.get('first')),
        singleVotes=dict(single),
        batchVotes=batch_votes,
        review=review,
        primary=first if supported else None,
        versionSupported=supported and exact and bool(compatible),
        compatible=compatible,
        batchCompatible=batch_compatible,
        quality=quality if planned else None,
        openSet=dict(
            rejected=bool(reasons),
            reasons=reasons,
            calibrated=False,
            label=('当前参考库无法可靠解释该模型行为' if reasons and all_pairs else
                   '主要候选有支持' if supported else
                   '未检测' if not all_pairs and not dist['enabled'] else '仅供观察'),
        ),
    )

    # Combine eligible V3 audit_rows from compatible batches into ONE root-report audit_row
    # (so supplements expand sample size n without inflating historical round count!)
    eligible_rows = [b['result']['routing']['row'] for b in compatible_docs if b['result']['routing']['row'].get('eligible')]
    merged_row = deepcopy(root_r['routing']['row'])
    merged_row.update(
        id=root_e['id'],
        at=root_e['at'],
        objectId=root_ctx['objectId'],
        channelId=root_ctx['channelId'],
        valid=valid,
        planned=planned,
        duplicates=sum(ms['duplicate'] for ms in merged_samples),
        attempts=sum(b['result']['routing']['row']['attempts'] for b in numeric_batches),
    )

    if eligible_rows and not any_env_changed and not any_resp_conflict and not any_ref_changed:
        primaries = {r['primary'] for r in eligible_rows}
        if len(primaries) == 1:
            prim = next(iter(primaries))
            alts = {}
            signals = []
            for r in eligible_rows:
                signals.extend(deepcopy(r['signals']))
                for mid, a_data in r['alternatives'].items():
                    dst = alts.setdefault(mid, dict(strong=0, weak=0, extreme=0, support=0,
                                                    reference=deepcopy(a_data['reference'])))
                    dst['strong'] += a_data['strong']
                    dst['weak'] += a_data['weak']
                    dst['extreme'] += a_data['extreme']
                    dst['support'] += a_data['support']
            elig_indep = sum(r['independent'] for r in eligible_rows)
            elig_valid = sum(r['valid'] for r in eligible_rows)
            elig_planned = sum(r['planned'] for r in eligible_rows)
            elig_votes = sum(r['votes'] for r in eligible_rows)
            elig_outside = sum(r['outside'] for r in eligible_rows)
            can_accumulate = bool(
                routing_enabled and not tok.get('conflict') and not dist.get('rejected')
                and not disagreement and not cross_primary_split
                and elig_indep >= 6 and elig_votes > 0
            )
            merged_row.update(
                primary=prim,
                identity=prim if identity['primary'] == prim else None,
                batchStatus=review['routing']['status'],
                models=max(r['models'] for r in eligible_rows),
                state=review['status'],
                alternatives=alts,
                signals=signals,
                outside=elig_outside,
                votes=elig_votes,
                eligible=can_accumulate,
                reason='' if can_accumulate else '词表、行为分布或跨批分歧，暂不累计',
                valid=elig_valid,
                planned=elig_planned,
                independent=elig_indep,
                duplicates=sum(r['duplicates'] for r in eligible_rows),
                warnings=sorted({w for r in eligible_rows for w in r.get('warnings', [])}),
            )
        else:
            cross_primary_split = True
            merged_row.update(
                eligible=False,
                independent=0,
                identity=None,
                reason='补测批次主要候选切换，禁止混合累计',
                warnings=sorted(set(merged_row.get('warnings', [])) | {'补测批次主要候选切换'}),
            )
    else:
        merged_row.update(eligible=False, independent=independent, identity=None)

    segment = prior_before['rounds'] + [merged_row]
    audit = T.summarize(segment, root_p['target'], root_p['rate'], prior_before['offset'])
    risk = audit['risk']
    v2_alert = bool(routing_enabled and (review['routing']['status'] == 'suspected' or cross_primary_split))
    v3_alarm = bool(risk['alarm'])

    if v3_alarm:
        route_label = '达到 V3 正式报警门槛（实验性）'
    elif v2_alert:
        route_label = 'V2 疑似混用 · V3 未报警'
    elif not routing_enabled:
        route_label = '未检测'
    elif not merged_row['eligible']:
        route_label = '证据不足'
    elif review['routing'].get('hits'):
        route_label = '本轮有反向信号 · ' + risk['label']
    else:
        route_label = risk['label'] + ' · 不排除低比例混用'

    checkpoint = dict(
        id=root_e['id'],
        at=root_e['at'],
        identity=merged_row['identity'] if merged_row['eligible'] else None,
        objectId=root_ctx['objectId'],
        channelId=root_ctx['channelId'],
        risk=risk['level'],
        alarm=v3_alarm,
        independent=merged_row['independent'] if merged_row['eligible'] else 0,
    )
    history = R.describe_history(prior_before['timeline'], checkpoint, root_e['at'])

    routing = dict(
        v2=review['routing'],
        v2Alert=v2_alert,
        v3Alarm=v3_alarm,
        label=route_label,
        row=merged_row,
        **audit,
    )

    return dict(
        samples=merged_samples,
        grades=grades,
        numericPlanned=planned,
        valid=valid,
        rankable=rankable,
        independent=independent,
        identity=identity,
        routing=routing,
        history=history,
        checkpoint=checkpoint,
        routingEnabled=routing_enabled,
        numericHistorical=numeric_historical,
    )


def _batch_meta(doc: dict, role: str, isolation_reasons: list[str]) -> dict:
    e = doc['evidence']
    r = doc['result']
    p = e['plan']
    l = e['ledger']
    ctx = r['context']
    return dict(
        id=e['id'],
        intent=p['intent'],
        intentLabel=INTENT_LABELS.get(p['intent'], p['intent']),
        role=role,
        at=e['at'],
        finishedAt=e['finishedAt'],
        status=r['status'],
        title=r['title'],
        model=p['model'],
        channel=ctx['channel'],
        protocol=ctx['protocol'],
        reasoningMode=p['reasoningMode'],
        objectId=ctx['objectId'],
        requests=l['attempts'],
        simulated=l['simulated'],
        elapsedMs=e['elapsedMs'],
        inputTokens=l['inputTokens'],
        outputTokens=l['outputTokens'],
        estimatedCost=l['estimatedCost'],
        numericPlanned=r['numericPlanned'],
        validNumeric=r['valid'],
        independentNumeric=r['independent'],
        ability=r['ability'],
        environment=dict(tested=r['environment']['tested'], planned=r['environment']['planned'],
                         passed=r['environment']['passed'], failed=r['environment']['failed'],
                         missing=r['environment']['missing']),
        warning=r['warning'],
        anomalies=list(r['anomalies']),
        missing=list(r['missing']),
        stop=l['stop'],
        sha256=doc['sha256'],
        isolationReasons=list(isolation_reasons),
    )


def _sum_optional(values):
    nums = [v for v in values if v is not None]
    if not nums or len(nums) != len(values):
        return None
    return sum(nums)


def _readable_merged(root_doc: dict, result: dict, supplements: dict) -> str:
    root_e = root_doc['evidence']
    p = root_e['plan']
    c = result['context']
    syn_raw = deepcopy(root_e)
    syn_raw['finishedAt'] = supplements['lastUpdatedAt']
    syn_raw['elapsedMs'] = supplements['totalElapsedMs']
    base_text = R.readable(syn_raw, result)

    mode_req = (
        f"累计模拟 {supplements['totalSimulated']} 步" if p['source'] == 'simulation'
        else f"累计 CLI 启动尝试 {supplements['totalRequests']} 次" if p['source'] == 'cli'
        else f"累计请求 {supplements['totalRequests']} 次"
    )
    header = (
        f"> **本轮检测 · 已补测 {supplements['count']} 次 · {mode_req} · "
        f"最后更新 {_format_hhmm(supplements['lastUpdatedAt'])}**"
    )
    lines = [header, base_text, '## 补测批次记录（底层分批存储，证据完整保留）']
    for idx, b in enumerate(supplements['batches']):
        tag = '初始检测' if b['role'] == 'initial' else (
            '独立对照批次（不并入主统计：' + '、'.join(b['isolationReasons']) + '）'
            if b['role'] == 'contrast' else '并入当前报告'
        )
        req = f"模拟 {b['simulated']} 步" if p['source'] == 'simulation' else f"请求 {b['requests']} 次"
        lines.append(f"{idx + 1}. `{b['id']}` · {b['intentLabel']}（{_format_hhmm(b['at'])}）· {req} · {tag}")
    if supplements['historicalAnomalies']:
        lines.append('## 历史异常留存（异常复测不抹除历史异常）')
        for item in supplements['historicalAnomalies']:
            state = '复测已通过（原始异常已保留）' if item['resolved'] else '仍待核查'
            lines.append(
                f"- {P.NAMES.get(item['section'], item['section'])} · 第 {item['group']} 轮 "
                f"{item['label']}：原始 {item['originalStatus']}（{_format_hhmm(item['originalAt'])}）→ {state}"
            )
    return '\n\n'.join(lines)


def merge_report(root_doc: dict, supplement_docs: list[dict]) -> dict:
    """Deterministically build the merged report view from immutable root + supplement batches."""
    if not supplement_docs:
        return root_doc

    root_e = root_doc['evidence']
    root_r = root_doc['result']
    root_p = root_e['plan']
    root_ctx = root_r['context']

    compatible_docs = [root_doc]
    contrast_entries = []
    batches_meta = [_batch_meta(root_doc, 'initial', [])]

    for b in supplement_docs:
        ok, reasons = check_batch_compatibility(root_doc, b)
        if ok:
            compatible_docs.append(b)
            batches_meta.append(_batch_meta(b, 'merged', []))
        else:
            meta = _batch_meta(b, 'contrast', reasons)
            batches_meta.append(meta)
            contrast_entries.append(meta)

    caps, ability, cap_hist_anom = _merge_capabilities(root_doc, compatible_docs)
    tok, dist, know, aux_hist_anom = _merge_auxiliary_modules(root_doc, compatible_docs)
    num_out = _merge_numeric_and_routing(root_doc, compatible_docs, tok, dist, know)

    all_hist_anom = cap_hist_anom + aux_hist_anom + num_out['numericHistorical']
    has_hist_anom = bool(all_hist_anom)

    identity = num_out['identity']
    routing = num_out['routing']
    history = num_out['history']
    env = caps['context']
    nr = num_out['numericPlanned']
    valid = num_out['valid']
    rankable = num_out['rankable']
    independent = num_out['independent']
    v2 = routing['v2Alert']
    v3 = routing['v3Alarm']
    risk = routing['risk']

    # Recompute active missing & anomalies from merged state
    missing = [k for k, x in caps.items() if x['missing'] or x.get('cacheMissing')]
    anomalies = [k for k, x in caps.items() if x['failed']]
    if nr and valid < nr:
        missing.append('numbers')
    any_env_changed = any(b['evidence']['environment']['changed'] for b in compatible_docs)
    any_resp_conflict = any(b['evidence']['environment']['responseConflict'] for b in compatible_docs)
    any_ref_changed = any(b['evidence'].get('referenceChanged') for b in compatible_docs)
    if nr and (v2 or v3 or routing['v2'].get('hits') or identity['compatible'] is False
               or identity['batchCompatible'] is False or any_env_changed or any_resp_conflict):
        anomalies.append('numbers')
    if tok['enabled']:
        if not tok['complete']:
            missing.append('tokenizer')
        elif tok['conflict'] or not tok['stable']:
            anomalies.append('tokenizer')
    if dist['enabled']:
        if not dist['complete']:
            missing.append('distribution')
        elif dist['rejected'] or (dist.get('mixture') or {}).get('state') == 'review':
            anomalies.append('distribution')
    if know is not None:
        if not know.get('matches'):
            missing.append('knowledge')
        elif know.get('opposes'):
            anomalies.append('knowledge')
    if any_ref_changed and nr and 'numbers' not in missing:
        missing.append('numbers')

    # Recompute comparable tasks/tools for previous & baseline comparisons
    def _merged_comparable(section_key):
        return [dict(group=x['group'], item=x.get('item'), test=x.get('test'), passed=x.get('passed'))
                for x in caps[section_key]['items'] if x.get('status') != 'duplicate']

    # Compare against prior_before previous/baseline
    prior_before = root_e['prior']
    comp_raw = deepcopy(root_e)
    comp_raw['tasks'] = _merged_comparable('reasoning')
    comp_raw['tools'] = _merged_comparable('tools')
    previous = R.compare(comp_raw, root_ctx, identity, tok, prior_before.get('previous'))
    baseline = R.compare(comp_raw, root_ctx, identity, tok, prior_before.get('baseline'))

    all_docs = [root_doc, *supplement_docs]
    all_errors = [err for b in compatible_docs for err in b['evidence'].get('errors', [])]
    failed_cleanup = sum(b['evidence']['ledger'].get('failedCleanup', 0) for b in all_docs)
    cancelled = (all_docs[-1]['evidence']['ledger']['stop'] == 'cancelled' and bool(missing))
    incomplete = bool(missing or failed_cleanup)
    supported = identity['versionSupported']
    source = root_ctx['source']
    warning = bool(
        anomalies or risk['level'] in ('isolated', 'persistent', 'watch', 'alarm')
        or history['trend']['pattern'] in ('replacement', 'possible_shift', 'intermittent')
        or any_env_changed or any_resp_conflict
    )
    status = (
        'cancelled' if cancelled else
        'check' if warning else
        'partial' if incomplete else
        'supported' if supported else
        'observe' if identity['nearest'] or any(c['tested'] for c in caps.values())
        else 'insufficient'
    )

    # Rule 1: Historical anomalies or contrast batches permanently prevent trusted baseline promotion.
    dist['canEnroll'] = bool(
        dist['canEnroll'] and not warning and not has_hist_anom and not incomplete
        and not history['ever'] and not contrast_entries
        and all(not b['evidence'].get('followup') and not b['evidence']['ledger']['refills']
                for b in compatible_docs)
    )
    all_extra = [s for b in compatible_docs for s in b['result'].get('otherSamples', [])]
    trusted = bool(
        source == 'http' and supported and not warning and not has_hist_anom and not incomplete
        and not history['ever'] and not contrast_entries
        and routing['row']['eligible'] and nr >= 6
        and all(s['canSaveTrustedBaseline'] for s in num_out['samples'])
        and all(s['independent'] for s in all_extra)
        and not risk['strong'] and risk['level'] == 'clear'
        and routing['v2']['status'] == 'no_alert' and not routing['v2'].get('hits')
        and not any_env_changed and not any_resp_conflict
        and all(not b['evidence'].get('followup') and b['evidence']['ledger']['refills'] == 0
                and b['evidence']['ledger']['retries'] == 0 for b in compatible_docs)
        and not previous['changes'] and not baseline['changes']
        and routing['trend']['pattern'] in ('stable', 'insufficient')
    )

    if source == 'simulation':
        title = ('演示已取消 · 保留已完成项目' if cancelled else
                 '演示部分完成 · 不用于正式判定' if incomplete else
                 '演示完成 · 不用于正式判定')
    elif cancelled:
        title = '已取消 · 保留已完成项目'
    elif warning:
        title = '发现待复核线索'
    elif has_hist_anom:
        title = '复测通过 · 保留历史异常记录'
    elif incomplete:
        title = '部分项目缺测'
    elif supported:
        title = '主要版本与声明相容'
    elif identity['primary']:
        title = '主要候选有支持 · 声明待核'
    elif nr:
        title = '仅可观察候选 · 版本证据不足'
    else:
        title = '本次观察结果'

    advice = []
    if any_resp_conflict:
        advice.append('返回型号与声明不一致。先核对完整型号和部署映射，不把冲突样本当作独立版本证据。')
    if contrast_entries:
        advice.append(f'有 {len(contrast_entries)} 个补测批次因模型、渠道、协议或环境变化归入独立对照批次，未并入主统计。')
    if has_hist_anom and not warning:
        advice.append('部分异常项复测已通过，但原始异常记录已永久保留，不可升格为可信基线。')
    if warning:
        advice.append('存在待复核异常项，可点击「重测异常项」更新状态（原始异常将保留）。')
    if missing:
        advice.append('仍有缺测项目，可点击「补采缺测项」在当前报告原地补齐。')
    if caps['context']['cacheMissing']:
        advice.append('附加前缀缓存对照缺测，不影响已完成的同题漂移判断。')
    if nr and nr < 6:
        advice.append('如需判断具体版本，可点击「追加版本采样 (+6 次)」在当前报告累计有效样本。')
    if history['ever']:
        advice.append('曾达到报警门槛，保留原分段并复查变更时间线。')
    if failed_cleanup:
        advice.append('临时文件清理未确认，请核查服务端。')
    if not advice:
        advice.append('当前报告证据完整；如需独立新一轮对比，可点击「整轮重测」。')

    merged_result = dict(
        context=root_ctx,
        samples=num_out['samples'],
        otherSamples=all_extra,
        grades=num_out['grades'],
        numericPlanned=nr,
        valid=valid,
        rankable=rankable,
        independent=independent,
        identity=identity,
        distribution=dist,
        tokenizer=tok,
        capabilities=caps,
        ability=ability,
        environment=env,
        routing=routing,
        routingEnabled=num_out['routingEnabled'],
        history=history,
        checkpoint=num_out['checkpoint'],
        previous=previous,
        baseline=baseline,
        missing=missing,
        anomalies=anomalies,
        historicalAnomalies=all_hist_anom,
        hasHistoricalAnomaly=has_hist_anom,
        warning=warning,
        incomplete=incomplete,
        status=status,
        title=title,
        advice=advice,
        limits=R.LIMITS,
        canSaveTrustedBaseline=trusted,
        snapshotTier='demo' if source == 'simulation' else 'observation',
    )

    supplements = dict(
        rootId=root_e['id'],
        count=len(supplement_docs),
        mergedCount=len(compatible_docs) - 1,
        contrastCount=len(contrast_entries),
        totalRequests=sum(b['evidence']['ledger']['attempts'] for b in all_docs),
        totalSimulated=sum(b['evidence']['ledger']['simulated'] for b in all_docs),
        totalElapsedMs=round(sum(b['evidence']['elapsedMs'] for b in all_docs), 2),
        totalInputTokens=_sum_optional([b['evidence']['ledger']['inputTokens'] for b in all_docs]),
        totalOutputTokens=_sum_optional([b['evidence']['ledger']['outputTokens'] for b in all_docs]),
        lastUpdatedAt=all_docs[-1]['evidence']['finishedAt'],
        latestBatchId=all_docs[-1]['evidence']['id'],
        latestIntent=all_docs[-1]['evidence']['plan']['intent'],
        hasHistoricalAnomaly=has_hist_anom,
        historicalAnomalies=all_hist_anom,
        batches=batches_meta,
        contrastBatches=contrast_entries,
        errors=all_errors,
    )

    text = _readable_merged(root_doc, merged_result, supplements)
    body = dict(
        schema=P.SCHEMA,
        evidence=root_e,
        result=merged_result,
        text=text,
        supplements=supplements,
    )
    return dict(body, sha256=E.digest(body))


def index_merged(doc: dict, supplement_docs: list[dict] | None = None) -> dict:
    """Build the history index entry for a root report (with optional supplements)."""
    merged = merge_report(doc, supplement_docs) if supplement_docs else doc
    base = R.index(merged)
    sup = merged.get('supplements')
    if sup:
        all_entries = [
            x for b in (doc, *(supplement_docs or ()))
            for x in b['evidence']['ledger']['entries']
            if not x['simulated']
        ]
        base.update(
            requests=sup['totalRequests'],
            elapsedMs=sup['totalElapsedMs'],
            inputTokens=sup['totalInputTokens'],
            outputTokens=sup['totalOutputTokens'],
            supplementCount=sup['count'],
            mergedCount=sup['mergedCount'],
            contrastCount=sup['contrastCount'],
            lastUpdatedAt=sup['lastUpdatedAt'],
            hasHistoricalAnomaly=sup['hasHistoricalAnomaly'],
            medianMs=statistics.median(x['elapsedMs'] for x in all_entries) if all_entries else None,
        )
    else:
        base.update(
            supplementCount=0,
            mergedCount=0,
            contrastCount=0,
            lastUpdatedAt=doc['evidence']['finishedAt'],
            hasHistoricalAnomaly=False,
        )
    return base


def comparison_merged(merged_doc: dict) -> dict:
    """Build a comparison snapshot from a merged root report for subsequent independent rounds."""
    e, r = merged_doc['evidence'], merged_doc['result']
    ctx = r['context']
    tasks = [dict(group=x['group'], item=x.get('item'), test=x.get('test'), passed=x.get('passed'))
             for x in r['capabilities']['reasoning']['items'] if x.get('status') != 'duplicate']
    tools = [dict(group=x['group'], item=x.get('item'), test=x.get('test'), passed=x.get('passed'))
             for x in r['capabilities']['tools']['items'] if x.get('status') != 'duplicate']
    return dict(
        id=e['id'],
        channelId=ctx['channelId'],
        objectId=ctx['objectId'],
        model=ctx['claimedModel'],
        primary=r['identity']['primary'],
        tokenizer=r['tokenizer']['nearest'] if r['tokenizer']['stable'] else None,
        taskKey=R.task_key(e, ctx),
        tasks=tasks,
        tools=tools,
        taskComparable=not e['environment']['changed'] and not e['environment']['responseConflict'],
    )
