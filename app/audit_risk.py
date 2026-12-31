"""V3 numeric-only audit. No transport, model names, claims or fitted query data."""
from __future__ import annotations

from collections import Counter
from functools import lru_cache
import math

import numpy as np

from dubias_kernel._rerank import _unpack
import version_verifier as V

VERSION = 'ab-audit-3'
ALPHA = .01
# Alternatives for the corroborated-event rate, not traffic mixture fractions.
BETS = (.02, .035, .05, .10, .20, .35, .50, .75)
LABELS = {'clear': '未发现异常', 'weak': '仅弱分歧', 'isolated': '孤立异常', 'persistent': '持续异常',
          'watch': '疑似低比例混用 · 未报警', 'alarm': '强混用证据',
          'replacement': '疑似主要模型替换', 'outside': '参考库不适配',
          'insufficient': '证据不足'}


def options(payload):
    goal = payload.get('auditTarget', 100)
    rate = payload.get('auditRate', 3)
    deployment = payload.get('auditDeployment', '')
    if type(goal) is not int or not 1 <= goal <= 100000:
        raise ValueError('累计目标必须是 1–100000 的整数')
    if type(rate) not in (int, float) or not .1 <= rate <= 50:
        raise ValueError('目标比例必须在 0.1%–50% 之间')
    if not isinstance(deployment, str) or len(deployment) > 96:
        raise ValueError('部署和模板标识最多 96 个字符')
    return goal, rate


def capture(n, p, k):
    """P(Binomial(n, p) >= k), only small k are needed."""
    if n < k:
        return 0.
    return max(0., 1 - sum(math.comb(n, j)*p**j*(1-p)**(n-j) for j in range(k)))


@lru_cache(maxsize=256)
def required(p, k):
    lo, hi = 0, k
    while capture(hi, p, k) < .95:
        hi *= 2
    while hi-lo > 1:
        mid = (lo+hi)//2
        if capture(mid, p, k) >= .95:
            hi = mid
        else:
            lo = mid
    return hi


def coverage(n, goal, rate):
    p = rate/100
    return dict(n=n, target=goal, reached=n >= goal, remaining=max(0, goal-n),
                rate=rate, conditionalDetection=None,
                captures=[dict(k=k, chance=round(capture(n, p, k), 7), need95=required(p, k),
                               more=max(0, required(p, k)-n)) for k in (1, 2, 3)],
                # Design sensitivity only; NOT a confidence bound after observing a test.
                miss5pctBelow=round(-100*math.expm1(math.log(.05)/n), 3) if n else 100.)


class Reference:
    """Lazy leave-whole-triple-out geometry; cache is scoped to one detector artifact."""
    def __init__(self, verifier):
        self.v = verifier
        self.ids = verifier.art['model_ids']
        self._id_index = getattr(verifier, '_id_index', None) or {mid: i for i, mid in enumerate(self.ids)}
        det = getattr(verifier, 'detector', None)
        if det is not None and hasattr(det, '_derived_caches'):
            _, self.models, self.pairs = det._derived_caches(verifier.art)
            self._lock = det._lock
        else:
            self.models = {}
            self.pairs = {}
            self._lock = None

    def model(self, mid):
        cached = self.models.get(mid)
        if cached is not None:
            return cached
        x = self.v._features(_unpack(self.v.art['rerank'][self._id_index[mid]]))
        groups = x.reshape(-1, 3, x.shape[-1]).mean(axis=1)
        center = groups.mean(0)
        loo = (groups.sum(0)-groups)/max(1, len(groups)-1)
        own = V._dist(x, np.repeat(loo, 3, axis=0))
        radius = float(np.quantile(own, .975))
        for arr in (x, groups, center, own):
            arr.flags.writeable = False
        entry = (x, groups, center, own, radius)
        if self._lock is not None:
            with self._lock:
                self.models.setdefault(mid, entry)
                return self.models[mid]
        self.models[mid] = entry
        return entry

    def pair(self, main, alt):
        cached = self.pairs.get((main, alt))
        if cached is not None:
            return dict(cached, groups=list(cached['groups']), wins=list(cached['wins']))
        x, a, ca, own, _ = self.model(main)
        _, b, cb, _, _ = self.model(alt)
        def separation(g, other):
            d = V._dist(g, (g.sum(0)-g)/max(1, len(g)-1))
            gap = V._dist(g, other)-d
            return float((gap > 0).mean()), max(0., float(np.median(gap))*.25)
        left, fa = separation(a, cb)
        right, fb = separation(b, ca)
        # Superset of strong reversals under a geometric LOO proxy. Count
        # whole-group clustering as well as single-reply confusion.
        delta = own - V._dist(x, cb)
        rev = (delta > fb).reshape(-1, 3)
        # Second, strictly nested event: not just a quarter of the typical
        # separating gap but the full median separation of challenger groups.
        extreme = (delta > 4*fb).reshape(-1, 3)
        cluster = int((rev.sum(1) >= 2).sum())
        q = max(V.NOISE_BUDGET, float(rev.mean()), cluster/len(a))
        tail = max(V.NOISE_BUDGET, float(extreme.mean()), float((extreme.sum(1) >= 2).mean()))
        reliable = (min(len(a), len(b)) >= V.MIN_GROUPS and min(left, right) >= V.MIN_LOO
                    and min(fa, fb) > 0 and q < max(BETS))
        res = dict(groups=[len(a), len(b)], wins=[left, right],
            floor=round(fb, 7), reversals=int(rev.sum()), clusters=cluster,
            noise=round(q, 9), tailNoise=round(tail, 9), tailReversals=int(extreme.sum()), usable=reliable)
        if self._lock is not None:
            with self._lock:
                self.pairs.setdefault((main, alt), res)
                stored = self.pairs[(main, alt)]
                return dict(stored, groups=list(stored['groups']), wins=list(stored['wins']))
        self.pairs[main, alt] = res
        return dict(res, groups=list(res['groups']), wins=list(res['wins']))

    def extract(self, review, batches, quality=''):
        pair = review['pair']
        base = dict(primary=pair[0] if pair else None, identity=review['identity']['model'],
                    batchStatus=review['routing']['status'], models=len(self.ids),
                    state=review['status'], alternatives={}, signals=[], outside=0,
                    votes=0, eligible=False, reason=quality or '')
        if not pair or quality or review['status'] in ('outside', 'insufficient') or not all(review['batches']):
            return base
        main = pair[0]
        votes = V._votes(review)
        base['votes'] = votes[main]
        good = self.pair(main, pair[1])['usable']
        center = self.model(main)[2]
        for batch in batches:
            for z, row in zip(batch.features, batch.analysis['diagnostics'], strict=True):
                winner = row['winner']
                scores = row['scores']
                _, _, other, _, radius = self.model(winner)
                distance = float(V._dist(z, other))
                own = float(V._dist(z, center))
                outside = distance > radius
                base['outside'] += int(outside)
                if winner == main:
                    continue
                calibration = self.pair(main, winner)
                alt = base['alternatives'].setdefault(winner, dict(
                    strong=0, extreme=0, weak=0, support=votes[winner], reference=calibration))
                gap = scores[winner] - scores[main]
                rank = 1+sum(s > scores[main] for s in scores.values())
                excess = own-distance-calibration['floor']
                strong = (calibration['usable'] and not outside and excess > 0
                          and row['margin'] >= V.MIN_MARGIN and gap >= V.MIN_MARGIN)
                alt['strong' if strong else 'weak'] += 1
                extreme = strong and own-distance > 4*calibration['floor']
                alt['extreme'] += int(extreme)
                base['signals'].append(dict(winner=winner, runner=row['runnerUp'], rank=rank,
                    margin=row['margin'], rankGap=round(gap, 6), distance=round(distance, 7),
                    primaryDistance=round(own, 7), radius=round(radius, 7),
                    excess=round(excess, 7), strong=strong, extreme=extreme))
        if base['outside']*3 >= 3*len(batches):
            base.update(state='outside', reason='多条回答超出首选单题留组参考范围')
        elif not good or any(not x['reference']['usable'] for x in base['alternatives'].values()):
            base['reason'] = '候选参考不足或相互混淆，暂停累计判决'
        elif not votes[main] or review['nameChanges'] or review['routing']['status'] == 'insufficient':
            base['reason'] = '主要批次支持不足、响应标识变化或分歧过散'
        else:
            base['eligible'] = True
        return base


def log_e(k, n, q):
    """Log mixture of fixed Bernoulli likelihood ratios, never a fitted GLR."""
    bets = [p for p in BETS if p > q]
    if not bets:
        return 0.
    logs = [k*math.log(p/q)+(n-k)*math.log((1-p)/(1-q)) for p in bets]
    peak = max(logs)
    return peak + math.log(sum(math.exp(x-peak) for x in logs)/len(logs))


def decide(rounds, epoch=1):
    """One comparable, constant-primary segment. No mixing alternative identities."""
    current = rounds[-1]
    counts, weak, appearances, supports = (Counter() for _ in range(4))
    extremes = Counter()
    refs = {}
    n = 0
    for row in rounds:
        if not row['eligible']:
            continue
        n += row['independent']
        for mid, a in row['alternatives'].items():
            counts[mid] += a['strong']
            extremes[mid] += a['extreme']
            weak[mid] += a['weak']
            appearances[mid] += int(a['strong'] > 0)
            supports[mid] += a['support']
            refs[mid] = a['reference']
    # Summable spending across successive primary segments. All arms charged
    # from the start, not just those selected after a signal was seen.
    boundary = math.log((current['models']-1)*epoch*(epoch+1)/ALPHA)
    evidence = []
    for mid, k in counts.items():
        ref = refs[mid]
        broad = log_e(k, n, ref['noise'])
        narrow = log_e(extremes[mid], n, ref['tailNoise'])
        # Convex combination, not a product of dependent sources or a post-hoc maximum.
        score = max(broad, narrow) + math.log((1+math.exp(-abs(broad-narrow)))/2)
        alarm = ref['usable'] and k >= 2 and score >= boundary
        evidence.append(dict(model=mid, strong=k, extreme=extremes[mid], weak=weak[mid], rounds=appearances[mid],
            batchSupport=supports[mid], logE=round(score, 6), threshold=round(boundary, 6),
            reference=ref, crossed=alarm))
    # Canonical JSON sorts object keys. Break exact ties deterministically so
    # round-tripping multiple sources cannot change the ordered proof.
    evidence.sort(key=lambda a: (a['crossed'], a['strong'], a['logE'], a['weak'], a['model']), reverse=True)
    best = evidence[0] if evidence else {}
    k = best.get('strong', 0)
    if current['state'] == 'outside':
        level = 'outside'
    elif not current['eligible']:
        level = 'insufficient'
    elif best.get('crossed'):
        level = 'alarm'
    elif k >= 3 and (best['rounds'] >= 2 or best['batchSupport']):
        level = 'watch'
    elif k >= 2:
        level = 'persistent'
    elif k:
        level = 'isolated'
    elif evidence:
        level = 'weak'
    else:
        level = 'clear'
    return dict(level=level, label=LABELS[level], alarm=level == 'alarm',
                alternatives=evidence, multiple=sum(x >= 2 for x in counts.values()) >= 2,
                strong=sum(counts.values()), weak=sum(weak.values()), n=n, epoch=epoch,
                calibrated=False, threshold=round(boundary, 6))
