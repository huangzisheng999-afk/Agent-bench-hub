"""Offline-only paired replay. No provider, transport or user storage access."""
from __future__ import annotations

import argparse
from collections import Counter
import csv
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta, timezone
import gzip
import hashlib
from itertools import product
import json
import math
import os
from pathlib import Path
import random
import sys

ROOT = Path(__file__).resolve().parent
os.environ['OPENBLAS_NUM_THREADS'] = '1'
sys.path.insert(0, str(ROOT / 'app'))
CHANNELS = ('d1-resumed', 'ordinary')
SIZES = (6, 12, 18, 30, 60, 100, 150, 300)
RATES = (0, .01, .02, .03, .05, .0667, .10, .15, .20, .30, .50)
MODES = ('fixed', 'iid', 'burst', 'intermittent', 'periodic', 'three')
SEED = 260312


def read(path):
    return json.loads(path.read_text(encoding='utf8'))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def panels(path, baseline):
    data = {}
    fixtures = [read(baseline / 'app/data' / f'dubias_{s}_samples.json') for s in ('demo', 'retest')]
    for name in CHANNELS:
        doc = read(path / f'paired-{name}.json')
        source = path / 'ordinary' if name == 'ordinary' else path
        assert doc['seed'] == read(source / ('design.json' if name == 'ordinary' else 'frozen.json'))['seed']
        if name == 'ordinary':
            assert read(source / 'catalog.json')['canonical_id'] == 'deepseek/' + doc['model']
        raw = []
        for f, digest in sorted(doc['inputHashes'].items()):
            assert sha(source / f) == digest
            raw.extend(read(source / f))
        slots = doc['originalPanel']['slots']
        assert len(raw) == doc['requested'] and len(slots) == 30
        assert len({r['promptDigest'] for r in raw}) == len(raw)
        third = sorted(set(fixtures[0]) - {doc['model'], doc['controls']})[0]
        controls = [o for mid in (doc['controls'], third) for fixture in fixtures for o in fixture[mid]['outputs']]
        answers = [dict(text=' '.join(map(str, r['numbers'])) if r['status'] == 'ok' else '',
                        expected_count=r['expected']) for r in raw] + controls
        base = tuple(i-1 for i in slots)
        lookup = {g['arm']: g['cases'] for g in doc['tests']}
        cases = []
        for arm, tests in lookup.items():
            for j, t in enumerate(tests):
                # The original order-1 panel refers to the same-index order-0.
                order = (lookup['order-0'][j]['order'] if arm == 'order-1' else t.get('order', slots))
                indices = [i-1 for i in order]
                for pos, ref in t.get('changes', []):
                    indices[pos-1] = len(raw)+ref-1
                assert len(set(indices)) == len(indices)
                cases.append((arm, indices, t['v2']))
        data[name] = (doc, raw, answers, base, cases)
    return data


def chunks(indices):
    return [tuple(indices[i:i+3]) for i in range(0, len(indices)-2, 3)]


def start_worker(base, samples):
    global verifier, bank
    sys.path.insert(0, str(base/'app'))
    import version_verifier as frozen
    assert Path(frozen.__file__).resolve().parent == base/'app'
    verifier = frozen.Verifier(frozen.DD.DubiasDetector())
    bank = samples


def score_job(job):
    name, ix = job
    # Keep only rank output; single diagnostics and features are deterministic
    # per answer and are independently recomputed when replaying the cache.
    b = verifier.score([bank[name][i] for i in ix])
    a = b.analysis
    return [name, ix, a['decision'], [[r['model'], r['score']] for r in a['results']]]


def prepare(path, data, workers, signature):
    jobs = set()
    for name, (_, raw, _, base, cases) in data.items():
        for _, seq, _ in cases:
            jobs.update((name, t) for t in chunks(seq))
        jobs.update((name, t) for t in chunks(range(len(raw)+12)))
        for start in range(0, 30, 3):
            for mask in product(range(3), repeat=3):
                for shift in range(6):
                    ids = tuple(base[i] if m == 0 else len(raw)+(m-1)*6+(i+shift)%6
                                for i, m in enumerate(mask, start))
                    jobs.add((name, ids))
    print('V2 exact unique triples:', len(jobs), flush=True)
    with ProcessPoolExecutor(max_workers=workers, initializer=start_worker,
                             initargs=(path/'v2', {k:d[2] for k,d in data.items()})) as pool:
        with gzip.open(path/'rank-cache.json.gz', 'xt', encoding='utf8') as file:
            print(signature, file=file)
            for i, row in enumerate(pool.map(score_job, sorted(jobs), chunksize=18)):
                print(json.dumps(row, separators=(',', ':')), file=file)
                if i % 1000 == 0:
                    print('scored', i, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('history', type=Path)
    parser.add_argument('freeze', type=Path)
    parser.add_argument('--prepare', type=int, help='build frozen ranking cache with N processes')
    parser.add_argument('--out', type=Path)
    parser.add_argument('--repeats', type=int, default=12)
    args = parser.parse_args()
    path = args.freeze.resolve()
    for f, digest in read(path/'baseline.json')['hashes'].items():
        assert sha(path/'v2'/f) == digest, f
    data = panels(args.history, path/'v2')
    signature = hashlib.sha256(json.dumps([sha(path/'baseline.json'),
        *[sha(args.history/f'paired-{name}.json') for name in CHANNELS]], sort_keys=True).encode()).hexdigest()
    if args.prepare:
        prepare(path, data, args.prepare, signature)
    else:
        evaluate(path, data, signature, args.out, args.repeats)


def mask_for(mode, n, p, rng):
    k = math.floor(n*p+.5)
    if mode == 'iid':
        pos = [i for i in range(n) if rng.random() < p]
    elif mode == 'burst':
        start = rng.randrange(n-k+1)
        pos = range(start, start+k)
    elif mode == 'periodic':
        shift = rng.randrange(n)
        pos = [(shift+i*n//k) % n for i in range(k)]
    elif mode == 'intermittent':
        pos = rng.sample([i for i in range(n) if i//3 % 2 == 0], k)
    else:
        pos = rng.sample(range(n), k)
    out = [0]*n
    for j, i in enumerate(pos):
        out[i] = 1 + (j % 2 if mode == 'three' else 0)
    return out


def aggregates(rows):
    import statistics
    out = {}
    for version in ('v2','v3'):
        d = [r[version] for r in rows]
        alarms = sum(x['alarm'] for x in d)
        hits = [x['first'] for x in d if x['first'] is not None]
        mixed = [(x,y) for x,y in zip(rows,d) if 0 < x['k'] < x['size']]
        pure = [(x,y) for x,y in zip(rows,d) if x['k'] == 0]
        def fraction(num, den):
            return round(num/den, 6) if den else None
        def rate(key):
            return fraction(sum(x[key] for x in d), len(d))
        outcomes = Counter(x['identity'] for x in d)
        tp = sum(y['alarm'] for x,y in mixed)
        out[version] = dict(trials=len(d), alarms=alarms, mixed=len(mixed), pure=len(pure),
            correct=fraction(outcomes['correct'], len(d)-outcomes['tie']),
            wrong=fraction(outcomes['wrong'], len(d)-outcomes['tie']),
            idAbstain=fraction(sum(not r['identity'] for r in rows), len(d)),
            ties=outcomes['tie'], routingAbstain=rate('abstain'),
            detection=fraction(tp, len(mixed)), miss=fraction(len(mixed)-tp, len(mixed)),
            apparentFP=fraction(sum(y['alarm'] for x,y in pure), len(pure)),
            anyAlarm=rate('alarm'), isolated=rate('isolated'), conditional=fraction(tp, len(mixed)),
            firstMedian=statistics.median(hits) if hits else None,
            firstCount=len(hits), cumulative=fraction(tp, len(mixed)), afterFirstRound=rate('later'))
    return out


def save(out, name, rows):
    with (out/(name+'.json')).open('x',encoding='utf8') as fp:
        json.dump(rows, fp, ensure_ascii=False, allow_nan=False, separators=(',',':'))
    if isinstance(rows, list) and rows:
        with (out/(name+'.csv')).open('x', encoding='utf-8-sig', newline='') as fp:
            writer = csv.DictWriter(fp, list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)


def evaluate(path, data, signature, out, repeats):
    from functools import lru_cache
    # Use frozen decision, ranking, quality gates and detector in the same process;
    # V3 only consumes their immutable facts.
    sys.path.insert(0, str(path/'v2/app'))
    import version_verifier as V
    import audit_risk as R
    import audit_timeline as T
    from dubias_kernel._rerank import _unpack
    assert Path(V.__file__).resolve().parent == path/'v2/app'
    assert repeats >= 1
    out.mkdir(parents=True, exist_ok=False)
    ranking = {}
    with gzip.open(path/'rank-cache.json.gz','rt',encoding='utf8') as f:
        assert f.readline().strip() == signature
        for line in f:
            name, ix, decision, scores = json.loads(line)
            ranking[name, tuple(ix)] = decision, [dict(model=m, score=s) for m,s in scores]
    v = V.Verifier(V.DD.DubiasDetector())
    refs = R.Reference(v)
    training = {tuple(x) for g in v.art['rerank'] for x in _unpack(g)}
    matrix, paired, real, transport, shifts, raw_matrix, raw_pair = [], [], [], [], [], [], []
    import ast
    def definitions(file):
        return {node.name:ast.dump(node) for node in ast.parse(file.read_text('utf-8-sig')).body
                if isinstance(node,(ast.ClassDef,ast.FunctionDef))}
    old, new = (definitions(p/'app/version_verifier.py') for p in (path/'v2',ROOT))
    for key in old.keys()-{'run','quality_of'}:
        assert old[key]==new[key], key
    for f in ['dubias_detector.py', *['dubias_kernel/'+p.name for p in (ROOT/'app/dubias_kernel').glob('*.py')]]:
        assert sha(path/'v2/app'/f)==sha(ROOT/'app'/f), f
    def group(dest, arm, n, p, cases):
        for version, metrics in aggregates(cases).items():
            dest.append(dict(channel=name, arm=arm, n=n, rate=p,
                actualMin=min(r['k'] for r in cases), actualMax=max(r['k'] for r in cases),
                actualMean=sum(r['k'] for r in cases)/len(cases),
                uniqueMin=min(r['unique'] for r in cases), uniqueMax=max(r['unique'] for r in cases),
                version=version, **metrics))
    start = datetime(2000,1,1,9,tzinfo=timezone.utc)
    for name in CHANNELS:
        doc, raw, answers, base, cases = data[name]
        num = len(raw)
        print(name, 'reconstructing exact panels', flush=True)
        replies, eligible, seen = [], [], set()
        for ix in chunks(range(len(answers))):
            batch = v.score([answers[i] for i in ix])
            assert ranking[name, ix][1] == [dict(model=r['model'],score=r['score']) for r in batch.analysis['results']]
            for i, d in zip(ix, batch.analysis['diagnostics']):
                if i < num and raw[i].get('outOfRange'):
                    d['raw_out_of_range_count'] = raw[i]['outOfRange']
                replies.append(d)
                if V.quality_of([d]):
                    continue
                seq = tuple(V.DD.requested_numbers(V.DD.parse_numbers(answers[i]['text']), answers[i]['expected_count']))
                assert seq not in training and seq not in seen
                seen.add(seq)
                if i < num:
                    eligible.append(i)
        assert tuple(eligible[:30]) == base and len(eligible) == doc['usable']
        elapsed = sum(d['elapsed'] for d in raw)
        returned = sum(d['status'] in ('ok','truncated') for d in raw)
        transport.append(dict(channel=name, attempts=num, returned=returned, valid=len(eligible),
            distinct=len(eligible), success=returned/num, effective=len(eligible)/num,
            timeouts=doc['allStatus'].get('TimeoutError',0), truncated=doc['allStatus'].get('truncated',0),
            input=doc['inputTokens'], output=doc['outputTokens'],
            meanRecordedTokens=(doc['inputTokens']+doc['outputTokens'])/num,
            meanSeconds=elapsed/num, meanCost=None))
        features = {}
        for i in eligible+list(range(num, num+12)):
            x = answers[i]
            features[i] = v._features([V.DD.requested_numbers(V.DD.parse_numbers(x['text']),x['expected_count'])])[0]
        import numpy as np

        @lru_cache(maxsize=8192)
        def triple(ix):
            state, scores = ranking[name, ix]
            features3 = np.stack([features[i] for i in ix]) if state=='scored' and all(i in features for i in ix) else None
            return V.Batch(dict(results=scores, decision=state, diagnostics=[replies[i] for i in ix]), features3)

        @lru_cache(maxsize=30000)
        def assess(indices, bootstrap):
            batches, ds = [], []
            for t in chunks(indices):
                b = triple(t)
                batches.append(b)
                ds.extend(b.analysis['diagnostics'])
                if b.features is None or (not bootstrap and V.quality_of(ds)):
                    break
            # This counterfactual *only* resamples already-qualified answers.
            # No hashes are changed or sent to the real deduplication store.
            quality = (next((V.quality_of([x]) for x in ds if V.quality_of([x])), '')
                       if bootstrap else V.quality_of(ds))
            review = v.compare(batches)
            review.update(V.summarize(review,quality,False,len(ds)<len(indices) and len(indices)>=30))
            facts = refs.extract(review,batches,quality)
            facts.update(independent=sum(not V.quality_of([d]) for d in ds), warnings=[])
            return facts, review['routing'].get('hits',0)

        def trial(indices, bootstrap=False, unscored=0):
            rows, first, isolated = [], [None,None], [False,False]
            labels = Counter(0 if i<num else 1+(i-num)//6 for i in indices)
            k = len(indices)-labels[0]
            target = labels.most_common()
            expected = (doc['model'], doc['controls'], third)[target[0][0]]
            tie = len(target)>1 and target[0][1] == target[1][1]
            valid = 0
            for j in range(0,len(indices),30):
                facts, hits = assess(tuple(indices[j:j+30]),bootstrap)
                rows.append(dict(facts, at=(start+timedelta(hours=j//30)).isoformat()))
                valid += facts['independent']
                active, epoch = T.segment(rows)
                risk = R.decide(active,epoch)
                isolated[0] |= hits == 1 and facts['batchStatus'] == 'no_alert'
                isolated[1] |= risk['level']=='isolated'
                for h, alarm in enumerate((facts['batchStatus']=='suspected',risk['alarm'])):
                    if alarm and first[h] is None:
                        first[h] = valid
            model = facts['identity']
            status = 'tie' if tie else 'abstain' if not model else 'correct' if model==expected else 'wrong'
            rec = dict(size=len(indices)+unscored, scored=len(indices), unique=len(set(indices)),
                       k=k, distinctInjected=len({i for i in indices if i>=num}),
                       identity=model, level=risk['level'], strong=risk['strong'], weak=risk['weak'])
            for h, key in enumerate(('v2','v3')):
                abstain = (facts['batchStatus']=='insufficient' if not h else risk['level'] in ('outside','insufficient'))
                rec[key] = dict(alarm=first[h] is not None, abstain=abstain and first[h] is None,
                    first=first[h], later=first[h] is not None and first[h]>30,
                    isolated=isolated[h] and first[h] is None, identity=status)
            return rec, rows

        fixtures = read(path/'v2/app/data/dubias_demo_samples.json')
        third = sorted(set(fixtures) - {doc['model'], doc['controls']})[0]
        for arm, seqs in [('original', [range(i,i+6) for i in range(0,30,6)]),
                          ('eligible', [base[i:i+6] for i in range(0,30,6)]),
                          ('raw30',[range(30)]), ('eligible30',[base])]:
            group(real,arm,len(seqs[0]),0,[trial(q)[0] for q in seqs])
        groups = {}
        for arm, indices, before in cases:
            result, _ = trial(indices)
            route = 'alarm' if result['v2']['alarm'] else 'abstain' if result['v2']['abstain'] else 'no_alert'
            assert (result['identity'],route) == (before['main'],before['route']), (arm,indices,result,before)
            groups.setdefault(arm,[]).append(result)
            raw_pair.append(dict(channel=name,arm=arm,indices=indices,**result))
        for arm, group_rows in groups.items():
            group(paired,arm,30,group_rows[0]['k']/30,group_rows)
        print('historical pairs passed', len(cases), flush=True)
        for n in SIZES:
            for p in RATES:
                for mode in MODES:
                    results = []
                    for j in range(repeats):
                        rng = random.Random(f'{SEED}:{name}:{n}:{p}:{mode}:{j}')
                        mask = mask_for(mode,n,p,rng)
                        shift = rng.randrange(6)
                        indices = [base[i%30] if m==0 else num+6*(m-1)+(i+shift)%6 for i,m in enumerate(mask)]
                        rem = n%3
                        rec, _ = trial(indices[:n-rem], True, rem)
                        rec['scoredK'] = rec['k']
                        rec['k'] = sum(m>0 for m in mask)
                        rec['unique'] = len(set(indices))
                        results.append(rec)
                        raw_matrix.append(dict(channel=name, mode=mode, n=n, p=p, rep=j, shift=shift,
                            injected=[i for i,m in enumerate(mask) if m], actual=sum(m>0 for m in mask),
                            actualRate=sum(m>0 for m in mask)/n, scoredRate=rec['scoredK']/rec['scored'], **rec))
                    group(matrix, mode, n, p, results)
            print('matrix', name,n,flush=True)
        for label, sequence in [('late','AAAABBBB'),('restore','AAABBAAA'),('intermittent','AABABABA'),
                                ('dayNight','ABABABAB'),('stable','AAAAAAAA'),('rising','01234566')]:
            rows = []
            for i, kind in enumerate(sequence):
                k = 6 if kind=='B' else 0 if kind=='A' else int(kind)
                seq = [num+j if j < k else base[j] for j in range(6)]
                facts, _ = assess(tuple(seq),True)
                rows.append(dict(facts, at=(start+timedelta(hours=12*i)).isoformat()))
                d = T.summarize(rows,60,3)
                shifts.append(dict(channel=name, case=label, round=i+1, inputs=kind, primary=facts['identity'],
                    v2Route=facts['batchStatus'], v3Risk=d['risk']['level'], v3Pattern=d['trend']['pattern'],
                    replacement=d['trend']['rebaseline'], dayNight=d['trend']['dayNight'], rising=d['trend']['rising']))
        # Ten hypothetical rounds with one substitution each; retain resampling
        # flags and unique counts. Never treat these as imported requests.
        serial = []
        for j in range(30):
            ids = [num+(j+i//30)%6 if i%30==j else base[i%30] for i in range(300)]
            # Ensure positions are among the precomputed shifted controls.
            for n in (30,60,90,150,300):
                result, rows = trial(ids[:n],True)
                serial.append(dict(channel=name, position=j, n=n, **result))
        save(out,'serial-'+name,serial)
    diagnostic_controls(path, out, v, refs, V, R, _unpack)
    for title, table in [('transport',transport),('observed',real),('paired',paired),('matrix',matrix),('time',shifts)]:
        save(out,title,table)
    save(out,'trials',dict(seed=SEED, historical=raw_pair, bootstrap=raw_matrix))
    save(out,'manifest',dict(seed=SEED, repeats=repeats, frozen=signature, rankCache=sha(path/'rank-cache.json.gz'),
        code={f:sha(ROOT/f) for f in ('evaluate_audit_offline.py','app/audit_risk.py','app/audit_timeline.py',
              'app/audit_sessions.py','app/version_verifier.py','app/six_checks.py','app/probe_runner.py',
              'app/model_identifier.py','app/degradation_detector.py','app/data/shared_detector.bin',
              'verify_report.py','backend_server.py','provider_presets.py','run_demo.py')},
        notice='Not independent. Each channel: 30 base answers; six per alternative. n=100 leaves one unranked.'))


def diagnostic_controls(path, out, v, refs, V, R, unpack):
    """Deliberately distinct from held-out identity and operating-rate estimates."""
    from copy import deepcopy
    results = []
    def score(label, truth, batches):
        review = v.compare(batches)
        quality = V.quality_of([d for b in batches for d in b.analysis['diagnostics']])
        review.update(V.summarize(review,quality,False))
        facts = refs.extract(review,batches,quality)
        facts.update(independent=6)
        r = R.decide([facts])
        results.append(dict(control=label, input=truth, top=facts['primary'], identity=facts['identity'],
            state=facts['state'], v2=facts['batchStatus'], v3=r['level'], strong=r['strong'], weak=r['weak']))
    fixtures = [read(path/'v2/app/data'/f'dubias_{s}_samples.json') for s in ('demo','retest')]
    bank = {m:[v.score(d[m]['outputs']) for d in fixtures] for m in sorted(fixtures[0])}
    for m, original in bank.items():
        score('fixture', m, original)
        masked = deepcopy(original)
        # A proxy for class exclusion, not a retrained model or a true unknown.
        for b in masked:
            b.analysis['results'] = [r for r in b.analysis['results'] if r['model'] != m]
            for d in b.analysis['diagnostics']:
                del d['scores'][m]
                a, z = sorted(d['scores'], key=d['scores'].get,reverse=True)[:2]
                d.update(winner=a,runnerUp=z,margin=round(d['scores'][a]-d['scores'][z],5))
        score('masked-after-ranking',m,masked)
        for other in bank:
            if other!=m:
                score('two-fixtures',m+' / '+other,[original[0],bank[other][1]])
    for m in ('glm-5.2','glm-5.3','claude-opus-5.5','claude-opus-5.6'):
        if m not in v.art['model_ids']:
            continue
        seq = unpack(v.art['rerank'][v.art['model_ids'].index(m)])[:6]
        replies = [dict(text=' '.join(map(str,x)),expected_count=len(x)) for x in seq]
        score('training-self-check-only',m,[v.score(replies[:3]),v.score(replies[3:])])
    save(out,'diagnostics',results)


if __name__ == '__main__':
    main()
