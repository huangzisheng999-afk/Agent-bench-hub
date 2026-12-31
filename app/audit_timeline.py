"""Event-time summaries. Only supported numerical identities can change the baseline."""
from __future__ import annotations

from collections import Counter
from datetime import datetime
from itertools import groupby

from degradation_detector import PageHinkleyDetector, CusumDetector
import audit_risk as risk


def recurring(values):
    """An exact ordering hint, never a clock period, significance test or alarm.
    Check a bounded suffix with at least three whole blocks and eight observations.
    A gap is never removed to manufacture repetition.
    """
    data=values[-36:]
    if len(data)<8 or not all(data) or len(set(data))<2:
        return None
    for period in range(2,len(data)//3+1):
        if data[period:]==data[:-period]:
            return dict(period=period,observations=len(data),wholeBlocks=len(data)//period)
    return None


def events(rows):
    # Missing readings are not negative votes; retain them on the public timeline.
    good = [r for r in rows if r['eligible'] and r['identity']]
    runs = []
    by_hour = {}
    for mid, group in groupby(good, key=lambda x: x['identity']):
        block = list(group)
        runs.append(dict(model=mid, start=block[0]['at'], end=block[-1]['at'],
                         rounds=len(block), n=sum(x['independent'] for x in block)))
        for r in block:
            hour = datetime.fromisoformat(r['at']).hour
            by_hour.setdefault(hour, Counter())[mid] += 1
    old = runs[0]['model'] if runs else None
    now = good[-1]['identity'] if good and good[-1] is rows[-1] else None
    changes = []
    for a, b in zip(runs, runs[1:]):
        changes.append(dict(before=a['model'], after=b['model'], interval=[a['end'], b['start']],
                            beforeN=a['n'], afterN=b['n'], corroborated=min(a['rounds'], b['rounds']) >= 2))
    switched = bool(now and changes and changes[-1]['corroborated'])
    recovered = bool(now and len(runs) > 2 and runs[-3]['model'] == now)
    pattern = 'insufficient'
    if now and len(good) >= 2:
        if len(changes) >= 3 and not switched:
            pattern = 'intermittent'
        elif recovered:
            pattern = 'recovered'
        elif switched:
            pattern = 'replacement'
        elif changes:
            pattern = 'possible_shift'
        else:
            pattern = 'stable'
    slots = [Counter(), Counter()]
    for hour, counts in by_hour.items():
        slots[int(7 <= hour < 19)].update(counts)
    split = (all(sum(c.values()) >= 2 and max(c.values())/sum(c.values()) >= .75 for c in slots)
             and slots[0].most_common(1)[0][0] != slots[1].most_common(1)[0][0])
    peaks = {str(h): c.most_common(1)[0][0] for h,c in by_hour.items()
             if sum(c.values()) >= 2 and max(c.values())/sum(c.values()) >= .75}
    return dict(historical=old, current=now, pattern=pattern, changes=changes,
                periodicity=recurring([r['identity'] if r['eligible'] else None for r in rows]),
                dayNight=split, hourModes=peaks, byHour={str(h): dict(c) for h,c in by_hour.items()},
                timeDependent=len(set(peaks.values())) > 1, rebaseline=switched and not recovered,
                confounders=sorted({x for r in rows for x in r['warnings']}))


def segment(rows):
    # Invalidate the evidence stream on primary changes. Never pool A→B→A.
    start, epoch, main = 0, 1, None
    for i, row in enumerate(rows):
        if not row['eligible']:
            continue
        if main and main != row['primary']:
            start, epoch = i, epoch+1
        main = row['primary']
    return rows[start:], epoch


def alarm_history(rows, offset=0):
    """Reconstruct every monitoring checkpoint, including a crossed-then-faded boundary."""
    levels = ('insufficient','outside','clear','weak','isolated','persistent','watch','alarm')
    marks, peak, n = [], 'insufficient', 0
    for pos, row in enumerate(rows,1):
        if row['eligible']:
            n += row['independent']
        active, epoch = segment(rows[:pos])
        r = risk.decide(active,offset+epoch)
        if levels.index(r['level'])>levels.index(peak):
            peak = r['level']
        if r['alarm']:
            marks.append(dict(at=row['at'],position=n,round=pos,segment=epoch+offset))
    return dict(ever=bool(marks), peak=peak, firstPosition=marks[0]['position'] if marks else None,
                firstAt=marks[0]['at'] if marks else None, lastAt=marks[-1]['at'] if marks else None,
                checkpoints=marks)


def summarize(rows, goal, rate, offset=0):
    active, epoch = segment(rows)
    decision = risk.decide(active, offset+epoch)
    trend = events(rows)
    frequencies = [sum(a['strong'] for a in r['alternatives'].values())/r['independent']
                   for r in active if r['eligible']]
    ph = PageHinkleyDetector(direction='up', delta=.01, threshold=.12).evaluate(frequencies)
    cusum = CusumDetector().evaluate(frequencies, baseline_std=.05)
    trend.update(pageHinkley=ph, cusum=cusum, rising=bool(ph['drifted'] or
                 (cusum['status'] == 'drifted' and cusum['direction'] == 'up')))
    return dict(risk=decision, trend=trend, alarmHistory=alarm_history(rows,offset),
                coverage=risk.coverage(decision['n'], goal, rate),
                total=sum(x['independent'] for x in rows if x['eligible']))
