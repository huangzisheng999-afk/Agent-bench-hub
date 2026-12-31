"""Offline two-label stress test. Reused permutations are NOT independent trials."""
import argparse
from collections import Counter
from itertools import product
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent / 'app'))
import dubias_detector as DD
import version_verifier as V
from dubias_kernel._rerank import _unpack


def evaluate(verifier, files, left, right):
    """Use the names only to select and grade fixtures, never to select candidates."""
    if left == right:
        raise ValueError('Choose two distinct fixture IDs.')
    labels = (left, right)
    banks = [json.loads(path.read_text(encoding='utf-8')) for path in files]
    for bank in banks:
        for mid in labels:
            if mid not in bank or len(bank[mid]['outputs']) != 3:
                raise ValueError(f'Expected one batch of three replies for {mid} in each file.')
    seen = set()
    for bank in banks:
        for mid in labels:
            for row in bank[mid]['outputs']:
                seq = tuple(DD.requested_numbers(DD.parse_numbers(row['text']), row['expected_count']))
                if not seq or seq in seen:
                    raise ValueError('Missing or repeated scored sequence in evaluation fixtures.')
                seen.add(seq)
    if any(tuple(seq) in seen for g in verifier.art['rerank'] for seq in _unpack(g)):
        raise ValueError('A scored sequence is identical to a rerank reference; use different fixtures.')

    # Each of the two batches has 8 possible arrangements. Cache the actual
    # model scores, not the final decision, so the 64 cases cost only 16 ranks.
    batches = [{mask: verifier.score([bank[labels[bit]]['outputs'][i]
                                     for i, bit in enumerate(mask)])
                for mask in product((0, 1), repeat=3)} for bank in banks]
    pure, mixed, missed = {}, Counter(), []
    by_count = {i: Counter() for i in range(1, 6)}
    for mask in product((0, 1), repeat=6):
        inputs = [batches[0][mask[:3]], batches[1][mask[3:]]]
        review = verifier.compare(inputs)
        quality = V.quality_of([d for b in inputs for d in b.analysis['diagnostics']])
        result = V.summarize(review, quality, False)
        status = result['identity']['status']
        top = result['identity']['model']
        routing = result['routing']['status']
        n = sum(mask)
        if n in (0, 6):
            label = labels[mask[0]]
            pure[label] = dict(status=status, identified=top, correct=top == label, routing=routing)
        else:
            mixed[routing] += 1
            by_count[n][routing] += 1
            if routing == 'no_alert':
                missed.append(dict(pattern=''.join('LR'[bit] for bit in mask), identified=top))
    return dict(version=V.VERSION, left=left, right=right, uniqueReplies=len(seen),
                warning='Fixed, reused replies. Not independent trials or production accuracy.',
                pure=pure, mixed=mixed, mixedByRightCount=by_count, missedMixed=missed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('left')
    parser.add_argument('right')
    parser.add_argument('--fixtures', type=Path, nargs=2, metavar=('FIRST', 'SECOND'),
                        default=[DD.DEMO_SAMPLES_PATH, DD.DATA_DIR / 'dubias_retest_samples.json'])
    args = parser.parse_args()
    try:
        report = evaluate(V.Verifier(DD.DubiasDetector()), args.fixtures, args.left, args.right)
    except (OSError, KeyError, TypeError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if all(p['correct'] for p in report['pure'].values()) else 1


if __name__ == '__main__':
    raise SystemExit(main())
