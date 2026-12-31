"""Version verification: blind shortlist, then a symmetric two-reference check.

Only the active detector's training triples are used to fit boundaries. The
query, claimed name, model metadata and demonstration labels never enter the fit.
The two numerical views share data; their agreement is NOT independent proof.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import json
import math
import time

import numpy as np

import dubias_detector as DD
import fingerprint_evidence as FE
from dubias_kernel._features import positional_features
from dubias_kernel._ranker import Ranker, _calibration_tau
from dubias_kernel._rerank import _unpack
from dubias_kernel._sequence import padded

LEGACY_VERSION = 'ab-version-1'
VERSION = 'ab-version-2'
BUDGETS = (6, 12, 18, 30, 60)
# Screening policy, not production error guarantees. No per-model thresholds.
MIN_GROUPS = 6
MIN_LOO = .75
MIN_MARGIN = .20


def budget(payload):
    n = payload.get('versionBudget', 6)
    if type(n) is not int or n not in BUDGETS:
        raise ValueError('版本精鉴数值预算仅支持 6、12、18、30、60 次')
    return n


def _dist(x, y):
    return ((x - y) ** 2).sum(axis=-1)


@dataclass
class Batch:
    analysis: dict
    features: np.ndarray | None


class Verifier:
    """One instance per run: caches reference data only, scoped to one bank."""

    def __init__(self, detector):
        self.detector = detector
        self.art = detector._ensure_loaded()
        ids = self.art['model_ids']
        if (len(set(ids)) != len(ids) or len(ids) < 2 or self.art.get('rerank_version') != 2
                or len(self.art.get('rerank') or []) != len(ids)):
            raise ValueError('当前库缺少可绑定的第二版重排参考，不能进行版本精鉴')
        tau = _calibration_tau(self.art)
        if tau is None:
            raise ValueError('当前库缺少匹配的重排温度校准，不能进行版本精鉴')
        kernel = detector._ensure_kernel() if hasattr(detector, '_ensure_kernel') else None
        if kernel is None or kernel.tau != tau or kernel.model_ids != ids:
            kernel = Ranker(self.art)
        self.kernel = kernel
        if self.kernel.tau is None:
            raise ValueError('当前库缺少匹配的重排温度校准，不能进行版本精鉴')
        self._id_index = {mid: i for i, mid in enumerate(ids)}
        if hasattr(detector, '_derived_caches'):
            self.cache = detector._derived_caches(self.art)[0]
            self._lock = detector._lock
        else:
            self.cache = {}
            self._lock = None

    def _features(self, seq):
        x, n = padded(seq)
        return self.kernel._project(positional_features(x, n), self.kernel.positional_params,
                                    self.kernel.positional_scales)

    def reference(self, mid):
        cached = self.cache.get(mid)
        if cached is not None:
            return cached
        i = self._id_index[mid]
        answers = _unpack(self.art['rerank'][i])
        arr = self._features(answers).reshape(len(answers) // 3, 3, -1).mean(1)
        arr.flags.writeable = False
        if self._lock is not None:
            with self._lock:
                self.cache.setdefault(mid, arr)
                return self.cache[mid]
        self.cache[mid] = arr
        return arr

    def score(self, outputs):
        if len(outputs) != 3:
            raise ValueError('精鉴每批必须恰好有三条记录（含缺测）')
        a = self.detector.analyze_outputs(outputs, allow_partial=True, kernel=self.kernel)
        x = None
        if a['decision'] == 'scored':
            seq = [DD.requested_numbers(DD.parse_numbers(o['text']), o['expected_count']) for o in outputs]
            x = self._features(seq)
        return Batch(a, x)

    def compare(self, batches):
        # Rank all identities before narrowing to two. No forced choice from the claim.
        scores = Counter()
        for b in batches:
            if b.features is not None:
                scores.update({r['model']: r['score'] for r in b.analysis['results']})
        pair = [m for m, _ in scores.most_common(2)]
        review = dict(version=VERSION, pair=pair, references=[], batches=[],
                      method='shared-rerank-v2', tau=float(self.kernel.tau), calibratedOpenSet=False)
        if not pair:
            review['batches'] = [None] * len(batches)
            return review
        refs = [self.reference(m) for m in pair]
        centers = [a.mean(0) for a in refs]
        for i, a in enumerate(refs):
            # Leave out all three answers of the same group, not just one answer.
            own = _dist(a, (a.sum(0) - a) / max(1, len(a) - 1))
            gaps = _dist(a, centers[1-i]) - own
            review['references'].append(dict(
                model=pair[i], groups=len(a), looWins=int((gaps > 0).sum()),
                radius=round(float(np.quantile(own, .95)), 7),
                gapFloor=round(max(0., float(np.median(gaps)) * .25), 7)))
        for b in batches:
            a = b.analysis
            if b.features is None:
                review['batches'].append(None)
                continue
            top, second = a['results'][:2]
            z = b.features.mean(0)
            distances = [round(float(_dist(z, c)), 7) for c in centers]
            delta = _dist(b.features, centers[1]) - _dist(b.features, centers[0])
            # Single-answer strong disagreement is a screening signal only.
            # Require a global winner, corroborated by either typical group
            # separation or both the minimum margin and distance gap.
            strong = []
            for d, row in zip(delta, a['diagnostics']):
                i = 0 if d > 0 else 1
                floor = review['references'][i]['gapFloor']
                if (row['winner'] == pair[i] and abs(d) > floor
                        and (abs(d) > 4 * floor or row['margin'] >= MIN_MARGIN)):
                    strong.append(pair[i])
            outsiders = [row['winner'] for row in a['diagnostics'] if row['winner'] not in pair]
            # Keep all credible challengers, including those outside the
            # aggregate shortlist. Only labels from the ranker are used.
            signals = []
            for z1, row in zip(b.features, a['diagnostics'], strict=True):
                winner = row['winner']
                excess = 0.
                if winner != pair[0]:
                    samples = self.reference(winner)
                    if len(samples) >= MIN_GROUPS:
                        center = samples.mean(0)
                        own = _dist(samples, (samples.sum(0)-samples)/(len(samples)-1))
                        gaps = _dist(samples, centers[0]) - own
                        if (gaps > 0).mean() >= MIN_LOO:
                            excess = float(_dist(z1, centers[0]) - _dist(z1, center)
                                           - max(0., np.median(gaps)*.25))
                signals.append(dict(winner=winner, margin=row['margin'], excess=round(excess, 7)))
            review['batches'].append(dict(top=top['model'], distances=distances, strong=strong,
                                          signals=signals,
                                          outsiders=outsiders,
                                          margin=round(top['score'] - second['score'], 6)))
        return review


def decide_legacy(review, quality, name_changes=False):
    """Replayable decision from public statistics. No trust in provider IDs."""
    pair, refs, batches = (review[k] for k in ('pair', 'references', 'batches'))
    if quality or len(batches) < 2 or not pair or not all(batches):
        return 'insufficient', quality or '缺少两批完整且可评分的数值样本'
    if any(r['groups'] < MIN_GROUPS or r['looWins'] < MIN_LOO * r['groups']
           or r['gapFloor'] <= 0 for r in refs):
        return 'uncertain', '候选参考组不足或组间留一验证未能稳定区分'
    votes = Counter()
    strong = Counter()
    for batch in batches:
        d = batch['distances']
        if all(d[i] > refs[i]['radius'] for i in range(2)):
            return 'outside', '存在超出两候选参考范围的批次，可能是库外模型或采样差异'
        strong.update(batch['strong'])
        if batch['top'] not in pair:
            return 'uncertain', '另有批次指向第三候选，不能强行二选一'
        i = pair.index(batch['top'])
        if (batch['margin'] >= MIN_MARGIN and d[i] <= refs[i]['radius']
                and d[1-i] - d[i] > refs[i]['gapFloor']):
            votes[pair[i]] += 1
    if len(votes) == 2 or all(strong[m] >= max(2, math.ceil(.6*len(batches))) for m in pair):
        return 'split', '两种版本均有反复或整批支持，可能存在混用或环境变化，不推断比例'
    if name_changes:
        return 'uncertain', '响应标识不稳定，需排除部署差异'
    if any(b['outsiders'] for b in batches):
        return 'uncertain', '有单题首选落在两候选之外，需要排除第三来源或采样波动'
    if strong[pair[1]]:
        return 'uncertain', '单题存在另一候选的强反向信号，不能排除混用'
    if any(b['top'] != pair[0] for b in batches):
        return 'uncertain', '各批首选不一致，不能确认单一版本'
    if votes[pair[0]] < max(2, math.ceil(len(batches) * 2 / 3)):
        return 'uncertain', '重排分差或成对距离证据不足'
    if review.get('knowledge', {}).get('opposes'):
        return 'uncertain', '知识差异题出现反向证据，需要复测'
    return 'supported', '多批重排与成对参考距离均支持首选；不排除低比例混用'


# Counts are a screening policy, not calibrated service error probabilities.
# Compare a limited per-alternative noise allowance with a fitted higher rate.
NOISE_BUDGET = .01


def refill_limit(payload):
    if type(payload.get('versionRefill', False)) is not bool:
        raise ValueError('versionRefill 必须是布尔值')
    return min(12, math.ceil(.4 * budget(payload))) if payload.get('versionRefill') else 0


def _eligible(review, quality):
    batches = review['batches']
    if quality or len(batches) < 2 or not review['pair'] or not all(batches):
        return 'insufficient', quality or '缺少两批完整且可评分的数值样本'
    refs = review['references']
    if any(r['groups'] < MIN_GROUPS or r['looWins'] < MIN_LOO * r['groups']
           or r['gapFloor'] <= 0 for r in refs):
        return 'uncertain', '候选参考不足或分组留一验证无法稳定区分'
    outside = sum(all(d > r['radius'] for d, r in zip(b['distances'], refs)) for b in batches)
    if outside * 3 >= len(batches):
        return 'outside', '多批超出两候选参考范围，需排除库外模型或采样差异'
    return None


def _votes(review):
    pair, refs = review['pair'], review['references']
    votes = Counter()
    for b in review['batches']:
        if b['top'] not in pair:
            continue
        i = pair.index(b['top'])
        d = b['distances']
        if (b['margin'] >= MIN_MARGIN and d[i] <= refs[i]['radius']
                and d[1-i] - d[i] > refs[i]['gapFloor']):
            votes[pair[i]] += 1
    return votes


def decide(review, quality, name_changes=False):
    """Identity only. Do not turn a routing concern into an identity veto."""
    if review['version'] == LEGACY_VERSION:
        return decide_legacy(review, quality, name_changes)
    poor = _eligible(review, quality)
    if poor:
        return poor
    primary = review['pair'][0]
    n = len(review['batches'])
    if name_changes:
        return 'uncertain', '响应标识不稳定，需排除部署差异'
    if _votes(review)[primary] < max(2, math.ceil(2*n/3)):
        return 'uncertain', '首选未得到至少三分之二批次的重排及距离支持'
    if review.get('knowledge', {}).get('opposes'):
        return 'uncertain', '知识差异题出现反向证据，需要复测'
    return 'supported', '重排和参考距离支持主要版本；是否混用另行判断'


def _gain(k, n):
    """Binomial log-likelihood gain from excess consistent challenger hits.

    The fitted hit rate is NOT the fraction of routed traffic. Top-1 votes
    must have positional corroboration; the two views are not independent.
    """
    q = k/n
    if q <= NOISE_BUDGET:
        return 0.
    tail = (n-k) * math.log((1-q)/(1-NOISE_BUDGET)) if k < n else 0.
    return round(k * math.log(q/NOISE_BUDGET) + tail, 6)


def route(review, quality):
    """Independent mixed-source screen; never uses the user-supplied name."""
    batches = review['batches']
    poor = _eligible(review, quality)
    if poor:
        return dict(status='insufficient', label='混用证据不足', reason=poor[1])
    primary, runner = review['pair']
    n = 3 * len(batches)
    votes = _votes(review)
    # A reply casts at most one vote. Multiple unrelated outsiders cannot
    # be pooled to fabricate support for a single alternative.
    hits = Counter(s['winner'] for b in batches for s in b['signals']
                   if s['winner'] != primary and s['margin'] >= MIN_MARGIN and s['excess'] > 0)
    alt, k = hits.most_common(1)[0] if hits else (None, 0)
    gain, penalty = _gain(k, n), round(.5*math.log(n), 6)
    two_batches = bool(votes[primary] and votes[runner])
    strong = Counter(m for b in batches for m in b['strong'])
    bilateral = all(strong[m] >= max(2, math.ceil(.6*len(batches))) for m in review['pair'])
    repeated = bool(votes[primary] and k >= 2 and gain > penalty)
    if two_batches:
        status, label, reason = 'suspected', '疑似混用', '不同批次分别支持两种候选，需排除采样差异'
    elif bilateral:
        status, label, reason = 'suspected', '疑似混用', '两种来源均有多次强信号，不要求先确认主要版本'
    elif repeated:
        status, label, reason = 'suspected', '疑似混用', '同一其他候选反复得到排名与距离支持，双来源筛查超过阈值'
    elif not votes[primary] or len(hits) > n/3:
        status, label, reason = 'insufficient', '混用证据不足', '缺少主要来源支持，或信号过于分散'
    else:
        status, label = 'no_alert', '未检出混用'
        reason = ('有孤立反向信号，未达到重复报警条件' if k else '未见一致的第二来源信号') + '；不等于纯路由'
    return dict(status=status, label=label, reason=reason, batchVotes=dict(votes),
                pairedBatches=two_batches, bilateral=bilateral, challenger=alt, hits=k, count=n,
                alternatives=dict(hits), gain=gain, penalty=penalty, noiseBudget=NOISE_BUDGET)


def summarize(review, quality, changed, incomplete=False):
    identity, reason = decide(review, quality, changed)
    routing = route(review, quality)
    if incomplete:
        identity, reason = 'insufficient', '路由审计未完成，禁止确认单一版本'
        routing = dict(status='insufficient', label='混用证据不足', reason='路由审计未完成')
    main = review['pair'][0] if identity=='supported' else None
    return dict(status=identity, reason=reason, nameChanges=changed,
                identity=dict(status=identity, model=main, reason=reason), routing=routing)


def result_for(review, claim, exact):
    state, pair = review['status'], review['pair']
    identity = verdict_for(state, pair, claim, exact)
    routing = review['routing']['status']
    if routing == 'suspected':
        return 'SUSPECTED_ROUTING', ('主要版本有支持 · 疑似混用' if state=='supported'
                                     else '版本待定 · 疑似混用'), 'warn'
    return identity


def allow_snapshot(review, exact):
    return (review['status']=='supported' and exact and review['routing']['status']=='no_alert'
            and not review['routing']['hits'])


def contrast(pair, lookup):
    """Only common, differently answered items with nonoverlapping tolerance."""
    def index(mid):
        groups = (lookup(mid) or {}).get('groups', {})
        return {(d, q): float(x) for d, g in groups.items() for q, x in g}
    left, right = map(index, pair)
    items = []
    for key in sorted(left.keys() & right.keys()):
        vals = [left[key], right[key]]
        tolerances = [max(abs(x), 1e-10) * .05 if key[0] in ('astronomy','chinese_geography')
                      else .5 for x in vals]
        if abs(vals[0] - vals[1]) > sum(tolerances):
            items.append((key[1], vals, tolerances, key[0]))
    return items[:8]


def check_knowledge(items, call):
    """One bounded request; advisory counterevidence only, never promotes a result."""
    from six_checks import knowledge_question
    prompt = 'Return a JSON array of numeric values, one per item in order. No explanation.\n'
    questions = [knowledge_question(domain, text) for text, _, _, domain in items]
    result = call('知识 · 版本差异', prompt=prompt + '\n'.join(questions),
                  max_tokens=256, temperature=0.)
    counts = [0, 0]
    outcomes = []
    attempt = result.get('attemptId')
    try:
        arr = json.loads(result.get('text') or 'null')
        if (result.get('failure') or result.get('truncated') or not isinstance(arr, list)
                or len(arr) != len(items) or not all(type(x) in (int, float) and abs(x)<1e16 for x in arr)):
            raise ValueError
    except (ValueError, TypeError):
        return dict(status='缺测', count=len(items), opposes=False,attemptId=attempt,outcomes=[])
    for x, (_, vals, tolerances, _) in zip(arr, items):
        # The two intervals are disjoint by contrast(). Record only which
        # interval was met, never the numerical answer or the question text.
        match=next((i for i in (0,1) if abs(x-vals[i])<=tolerances[i]),-1)
        outcomes.append(match)
        if match>=0:
            counts[match]+=1
    return dict(status='探索性对照', count=len(items), matches=counts, opposes=counts[1] >= counts[0]+2,
                attemptId=attempt,outcomes=outcomes)


def quality_of(rows):
    import six_checks as sc
    return sc.version_quality(rows)


def verdict_for(status, pair, claim, exact):
    if status == 'split':
        return 'SUSPECTED_ROUTING', '疑似混用 · 需复测', 'warn'
    if status == 'outside':
        return 'WATCH_DRIFT', '参考不适配 · 放弃归因', 'warn'
    if status != 'supported':
        return 'WATCH_DRIFT', '无法区分 · 待复核', 'warn'
    if not claim:
        return 'IDENTIFIED_BLIND', '声明未收录 · 仅候选', 'warn'
    if not exact:
        return 'IDENTIFIED_BLIND', '别名参考 · 仅候选', 'warn'
    if pair[0] != claim:
        return 'SUSPECTED_SWAP', '声明不相容 · 需复核', 'alert'
    return 'MATCHED_CLAIMED', '多批与声明版本相容', 'ok'


def run(owner, payload, *, model, endpoint, protocol, scenario, simulated,
        collect, call, check, observations, limit, started, timeout):
    import six_checks as sc

    numeric = budget(payload)
    audit = numeric >= 30
    verifier = Verifier(owner.dubias)
    batches, rows, metadata = [], [], []
    for no in range(numeric // 3):
        check()
        outputs = collect(no)
        metadata.extend(o.get('_auditMeta', {}) for o in outputs)
        batch = verifier.score(outputs)
        check()
        batches.append(batch)
        for item in sc.challenge_evidence(batch.analysis, None):
            item['index'] = len(rows)
            rows.append(item)
        review = verifier.compare(batches)
        # Keep the fixed transport horizon for an audit whose replies have
        # different scored suffixes. The full dependency gate is applied below
        # before knowledge, version support, routing or snapshot admission.
        quality = sc.version_quality(rows,include_prefix=not audit)
        changed = len({x['responseModel'] for x in observations if x.get('responseModel')}) > 1
        interim = summarize(review, quality, changed)
        status = interim['status']
        if quality or batch.features is None or (simulated and no == 1):
            break
        if not audit and len(batches) >= 2 and (status == 'outside' or
                (status == 'supported' and interim['routing']['status']=='no_alert'
                 and not interim['routing']['hits'])):
            break
    quality = quality_of(rows)
    provenance=FE.collection_quality(metadata,rows)
    if not simulated and not FE.is_loopback_url(endpoint):
        quality=quality or FE.collection_issue(provenance)
    pair = review['pair']
    numeric_requests = len(observations)
    kb = dict(status='未开启', count=0, opposes=False)
    if payload.get('versionKnowledge') is True:
        kb['status'] = '没有可比差异题'
        if pair and not quality and not simulated and status in ('supported','uncertain'):
            items = contrast(pair, sc.find_reference)
            if len(items) >= 2:
                kb = check_knowledge(items, call)
        elif simulated:
            kb['status'] = '离线不模拟知识证据'
    check()
    if verifier.detector is not owner.dubias:
        raise ValueError('检测期间参考库已变更，请重新执行')
    review['knowledge'] = kb
    names = sorted({x['responseModel'] for x in observations if x.get('responseModel')})
    changed = len(names) > 1
    review.update(summarize(review, quality, changed, audit and len(rows)<numeric and not simulated))
    status, reason = review['status'], review['reason']
    routing = review['routing']
    # Keep a real, explicitly numbered batch for the legacy top-five display.
    # Averaging closed-set percentages would invent a new, uncalibrated score.
    primary = next((i for i,b in enumerate(batches) if b.features is not None
                    and b.analysis['prediction'] == pair[0]), 0)
    review['displayBatch'] = primary+1
    result = owner._build_dubias_result(
        analysis=batches[primary].analysis, tok_report=dict(supported=False,
        reason='未启用。共享词表不能区分具体版本。'), claimed_model=model, mode='http',
        target=endpoint or 'https://relay-demo.invalid/v1/chat/completions',
        response_models=names, elapsed_ms=1000*(time.monotonic()-started),
        simulated=simulated, sim_scenario=scenario)
    claim = result['claimedRef']
    exact = FE.exact_claim(model, claim)
    verdict, label, tone = result_for(review, claim, exact)
    tops = [b.analysis.get('prediction', '') for b in batches]
    valid = sum(sc._row_valid(r) for r in rows)
    result.update(profile='version', profileLabel='路由审计' if audit and not simulated else '版本精鉴',
        verdict=verdict, verdictLabel=label, tone=tone, summary=reason+'。'+routing['reason'],
        protocol=protocol, challengeEvidence=rows, samplesRequested=len(rows),collectionQuality=provenance,
        samplesValid=valid, cellsRequested=len(rows), versionReview=review,
        canSnapshot=allow_snapshot(review, exact) and pair[0]==claim,
        openSetRejected=status == 'outside',
        routingFlag=('suspected' if routing['status']=='suspected'
                     else 'neighbors' if routing['status']=='insufficient' or routing.get('hits') else 'single'),
        sampling=dict(numericBudget=numeric, numericUsed=len(rows), numericRequests=numeric_requests, deadlineSec=timeout,
                      refillLimit=refill_limit(payload),
                      refillUsed=sum(o['stage'].startswith('数值 · 补') for o in observations),
                      knowledgeEnabled=payload.get('versionKnowledge') is True,
                      source='offline-replay' if simulated else 'http'),
        audit=dict(requests=len(observations), limit=limit,
                   observations=sc.public_observations(observations),
                   knowledgeDigest=sc.ref_hash(sc.KBF) if payload.get('versionKnowledge') is True else None,
                   batchTops=tops, batchConflict=len(set(filter(None,tops)))>1,
                   batches=[dict(decision=b.analysis['decision'],
                                 margin=item['margin'] if item else None)
                            for b,item in zip(batches, review['batches'], strict=True)]),
        cells=[dict(id='challenge-'+str(d['index']+1), language='num',valid=d['parsed_numbers'],
                    requested=d['minimum_numbers'],mode='通过' if sc._row_valid(d) else '异常',counts={})
               for d in rows])
    result.pop('rankMargin', None)
    if not simulated:
        result['environmentTags']=sorted({FE.digest([x.get('deployment'),x.get('model'),x.get('wire')])
                                          for x in metadata})
    if payload.get('_collectAudit'):
        result['_auditInput'] = (verifier, batches, quality, metadata)
    return result
