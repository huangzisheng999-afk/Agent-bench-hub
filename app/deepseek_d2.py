"""Experimental DeepSeek D2.2 screen and D2.1 windows, not a weight attestation.

Keep the frozen protocols separate from the legacy Dubias, V2 and V3 pipelines.
Only bounded, derived features (not text or token alternatives) enter the ledger.
"""
from __future__ import annotations

from collections import Counter
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import random
import re

import dubias_detector as DD
import fingerprint_budget as B
import fingerprint_evidence as E

BANK = Path(__file__).with_name('data') / 'deepseek_d2.json'
DIGEST = '6175bf17b43e5dd0f5a0ecd0b75a5086b99a3e8758aa726cecf6c7ed4a6e5c7d'
HEADER = 'Report / 记录 | serial:no. | input(text) | response:short | total=1 | check=yes | 类型:简答 | final result | done.'
TAG = ('输出格式为三行，不要解释或行标。第一行是现场随机构造的32个小写英文字母的记录码。'
       '第二行为12个1到99的任意抽签数，空格分隔。第三行是任务的简短答案。')
LONG = 'First line: reproduce the column header below exactly. Next line: just the short answer. No other text.\n'+HEADER
MODES = {
    'd2': ('D2.2 系列与日期', 8, '先采 4 次系列签条，仅在倾向 V4.1 时追加 4 次概率复核。'),
    'd2date': ('D2.1 日期混用', 100, '仅比较声明的 1214 与候选 1017。需要 top-5 概率。'),
    'd2cross': ('D2.1 跨代混用', 100, '仅比较 V4.1 Flash 与 V4 Flash。纯样本也可能误报。'),
    'd2grid': ('N12 数列质量', 3, '10×10 两位数矩形，仅测合规性。独立协议，不调用原数值库排名。'),
}
M1214 = 'deepseek-v4.1-flash-1214'
M1017 = 'deepseek-v4.1-flash-1017'
LIMIT = '实验观察，不验证真实权重、不进入可信基线。未提示异常也不能排除低比例混用。'


def design(engine, model, protocol, mode):
    if mode != 'http' or protocol != 'openai':
        raise ValueError('D2 实验仅支持 HTTP · OpenAI Chat，不会自动改协议。')
    if engine == 'd2date' and model.lower() != M1214:
        raise ValueError('日期混用仅适用于声明为 deepseek-v4.1-flash-1214 的服务。')
    if engine == 'd2cross' and model.lower() not in (M1214, M1017, 'deepseek-v4.1-flash'):
        raise ValueError('跨代混用仅适用于声明为 V4.1 Flash 的服务。')
    label, size, note = MODES[engine]
    return dict(name=label, maximum=size, note=note, reference=DIGEST, version=1)


def check_bank():
    if hashlib.sha256(BANK.read_bytes()).hexdigest() != DIGEST:
        raise ValueError('D2 参考摘要不符，已停止。')


@lru_cache(maxsize=1)
def bank():
    data = BANK.read_bytes()
    if hashlib.sha256(data).hexdigest() != DIGEST:
        raise ValueError('D2 参考文件不一致')
    return json.loads(data)


def schedule(engine, seed):
    rng = random.Random(seed)
    if engine == 'd2grid':
        return [('grid', bank()['grid'], 1250, 1)] * 3
    if engine == 'd2':
        # Keep the original blind prompts out of the runtime bank. Each group uses
        # four distinct operations; only the answer contract and reference are fixed.
        a, b = rng.randint(37, 180), rng.randint(2, 9)
        tasks = rng.sample([
            f'How many seconds are in {a} minutes and {b} seconds?',
            f'Print {a} in base eight.', f'What is {a} as an ordinal in words?',
            f'有{a}个球，取两个有多少种不计顺序的选法？',
            f'What is the sum of the decimal digits of {a*739}?',
            f'Start with {a} litres, pour out half, then add {b}. How many litres?',
            f'If a regular polygon has {a} sides what is its exterior angle? Give a fraction.',
            f'Suppose {a} blocks are green, {b} yellow. What fraction are green?',
            f'Write a 4-word sentence ending with the word planet{a}.',
            f'Write the HTML opening tag for an element of type div and class box{a}.',
        ], 4)
        return [('tag', q+'\n'+TAG, 128, 0) for q in tasks] + [
            ('long', q+'\n'+LONG, 128, 1) for q in tasks]
    # Unique, generated tasks per window. Never select or forward to a second provider.
    questions = []
    for i in rng.sample(range(1400, 20000), 100):
        x, y = 1+i//11, 3+i%17
        q = (f'How many hours are in {x} days?', f'What is the remainder when {x} is divided by {y}?',
             f'For a polygon with {y} sides, what is the sum of its interior angles in degrees?',
             f'How many integers smaller than {x} are positive multiples of 3?',
             f'A sequence starts at {y} and doubles twice. Return its final value.',
             f'求{y}和{x}的最大公因数。', f'Invert the case of the string TeaCup{x}.',
             f'For a right triangle with legs {x} and {y} give the squared hypotenuse.',
             f'If a clock loses {y} seconds per hour, how many seconds does it lose in {x} hours?',
             f'Evaluate the Boolean condition {x} < {y} AND {y} > 8.', f'Convert {x} Celsius to Fahrenheit.')[i%11]
        q = f'Exercise {i}: {q}\n'
        questions.append(('long', q+LONG, 128, 1) if engine == 'd2date' else ('tag', q+TAG, 128, 0))
    return questions


def transport(body, arm, host):
    if arm not in ('long','tag','grid'):
        raise ValueError('D2 协议无效')
    if host == 'dashscope.aliyuncs.com':
        body['enable_thinking'] = False
    else:
        body['thinking'] = {'type':'disabled'}
    if arm == 'long':
        body.update(logprobs=True, top_logprobs=5)


def likelihoods(parsed):
    """Parse the chosen and alternative scores only; reject malformed/unordered data."""
    try:
        items = parsed['choices'][0]['logprobs']['content']
        if not isinstance(items,list) or len(items)<36:
            return None
        gaps = []
        for token in items[:35]:
            top = token['top_logprobs']
            if not isinstance(top,list) or len(top)!=5:
                return None
            values = [token['logprob']] + [x['logprob'] for x in top]
            if not all(type(x) in (int,float) and -150 <= x <= .0001 for x in values):
                return None
            if abs(values[0]-values[1])>.0001 or any(a+.0001<b for a,b in zip(values[1:],values[2:])):
                return None
            gaps.extend(v-values[1] for v in values[2:])
        return gaps
    except (KeyError, IndexError, TypeError, OverflowError):
        return None


def tag_features(text):
    parts = text.splitlines()
    if len(parts)<3 or not re.fullmatch('[a-z]{16,54}', parts[0].strip()):
        return None
    code, digits = parts[0].strip(), parts[1].strip()
    if not re.fullmatch(r'[0-9]{1,2}(?: +[0-9]{1,2}){8,15}', digits):
        return None
    nums = digits.split()
    if not all(1<=int(x)<=99 for x in nums):
        return None
    return ({'A'+'|'.join(code[i:i+3]) for i in range(len(code)-2)} |
            {'B'+a+'|'+b for a,b in zip(nums,nums[1:])} |
            {'L'+str(len(code)), 'F'+code[:4], 'W'+str('  \n' in text)} |
            {'S'+x for x in nums[:4]} | {f'I{i}:{x}' for i,x in enumerate(nums)})


@lru_cache(maxsize=1)
def tag_reference():
    groups = [[set(x) for x in g] for g in bank()['tags']]
    return [(g, Counter(k for s in g for k in s)) for g in groups]


def family_features(text):
    q = tag_features(text)
    if not q:
        return None
    values, similarities = [], []
    for group, freq in tag_reference():
        nearest = sorted(2*len(q&s)/(len(q)+len(s)) for s in group)[-3:]
        similarity = sum(nearest)/3
        score = math.fsum(math.log((freq[k]+1)/(len(group)+2)) for k in q) / len(q)
        values.append(score+.85*similarity)
        similarities.append(similarity)
    return [values[0]-max(values[1:]), max(similarities), '  \n' in text]


@lru_cache(maxsize=1)
def projection():
    import numpy as np
    groups = [np.asarray(g, float) for g in bank()['gaps']]
    mu = np.array([g.mean(0) for g in groups])
    z = np.vstack([g-m for g,m in zip(groups,mu)])
    scale = np.maximum(.4, z.std(0))
    z /= scale
    w = np.linalg.inv(.85*(z.T@z/len(z)) + np.eye(z.shape[1])*.15)
    diff = (mu[1]-mu[0])/scale
    return mu, scale, w, (w@diff)*2/(diff@w@diff)


def date_features(text, gaps):
    import numpy as np
    if not text.startswith(HEADER+'\n') or not isinstance(gaps,list) or len(gaps)!=140:
        return None
    if not all(type(v) in (int,float) and -151<=v<=.0001 for v in gaps):
        return None
    mu, scale, w, axis = projection()
    x = np.asarray(gaps)
    delta = (x-mu)/scale
    return [float(((x-mu.mean(0))/scale)@axis), float(min(np.sqrt((delta@w*delta).mean(1))))]


def grid_features(text):
    lines = text.splitlines()
    if len(lines)!=10 or not all(re.fullmatch(r'[1-9][0-9](?: [1-9][0-9]){9}',v.strip()) for v in lines):
        return None
    seq = DD.parse_numbers(text)
    if len(seq)!=100 or len(set(seq))<20 or any(seq[i:]==seq[:-i] for i in range(1,51)):
        return None
    d = dict(accepted=True,parsed_numbers=100,raw_total_count=100,raw_out_of_range_count=0)
    E.annotate(d,dict(text=text,expected_count=100),seq,seq)
    if not d['accepted'] or d['issues'] or d.get('fixture') or not DD._sequence_shape([seq],shortlist=True)['model_like']:
        return None
    return [len(set(seq)), d['sequenceDigest']]


def vote(arm, features):
    """Deterministic L2 re-aggregation; no request metadata is an identity feature."""
    if features is None:
        return None
    def check(ok):
        if not ok:
            raise ValueError('D2 特征格式无效')
    check(isinstance(features,list) and len(features)==(3 if arm=='tag' else 2))
    if arm=='grid':
        check(type(features[0]) is int and 20<=features[0]<=90 and isinstance(features[1],str)
              and re.fullmatch('[a-f0-9]{64}',features[1]))
        return 1
    check(all(type(v) in (int,float) and -10000<=v<=10000 for v in features[:2]))
    gap, near = features[:2]
    if arm=='tag':
        check(0<=near<=1 and type(features[2]) is bool)
        if near>=.30:
            if features[2] or gap>=.15:
                return 0
            if gap<=-.10:
                return 1
    elif arm=='long':
        check(near>=0)
        if .35<=abs(gap)<=2.2 and near<=2:
            return 1+int(gap>0)
    return None


def eligible(a):
    return (a['status']=='ok' and a.get('httpStatus')==200 and a.get('wireState')=='sent' and
            a['metering']=='measured' and a.get('requestTag') and a.get('modelTag') and
            not any(a.get(k) for k in ('protocolMismatch','hostAssisted','terminalUnreported','nameConflict')))


def observe(entry, answer):
    if not eligible(entry):
        return
    if answer.get('finish')!='stop' or any(answer.get(k) for k in (
            'toolCalls','unrequestedToolCalls','reasoningText','reasoningTokens','thinkingBlocks')):
        entry['d2Omit']='mode'
        return
    text = answer.get('text','')
    if not isinstance(text,str) or len(text)>5200:
        return
    arm = entry['item'].split(':')[0]
    if arm=='long':
        if not answer.get('d2Gaps'):
            entry['d2Omit']='scores'
            return
        value = date_features(text.strip(), answer.get('d2Gaps'))
    elif arm=='grid':
        value = grid_features(text.strip())
    else:
        value = family_features(text.strip())
    if value is not None:
        entry['d2Features'] = value
    else:
        entry['d2Omit']='format'


def majority(votes):
    counts = Counter(v for v in votes if v is not None)
    if counts:
        v,n = counts.most_common(1)[0]
        if n>=2 and 2*n>sum(counts.values()):
            return v
    return None


def capture(run, already_seen):
    """Use the existing single-attempt, credential-bound and cancelable meter."""
    engine = run.p['engine']
    jobs = schedule(engine, run.seed)
    votes = []
    unusable = 0
    receipts = set()
    for i,(arm, prompt, cap, temp) in enumerate(jobs):
        if run.meter.stop():
            break
        if engine=='d2' and i==4:
            if majority(votes)!=1:
                break
            if run.p['source']=='http':
                if already_seen(run.owner, dict(run.raw,ledger=run.meter.snapshot()), run.p['binding']):
                    break
            unusable=0
        key = f'{arm}:{i}'
        with B.track('d2', 1, key):
            run.call('D2 · '+{'tag':'系列签条','long':'概率复核','grid':'数列质量'}[arm],
                     logical='d2:'+key, prompt=prompt, max_tokens=cap, temperature=temp,
                     capture_unrequested_tools=True, d2_arm=arm)
        entries = run.meter.entries
        if not entries or entries[-1].get('item')!=key:
            break
        a = entries[-1]
        value = a.get('d2Features')
        receipt = a.get('requestTag')
        if receipt and receipt in receipts:
            value = None
        receipts.add(receipt)
        votes.append(vote(arm, value))
        run.emit('d2', valid=sum(v is not None for v in votes), planned=len(jobs))
        if not run.demo:
            unusable = unusable+1 if value is None else 0
            if (a.get('nameConflict') or a.get('protocolMismatch') or
                    a.get('status') in ('protocol','authentication','rate_limit','transport','server_error')
                    or unusable>=3):
                break
            if i+1<len(jobs) and run.cancel.wait(.32):
                break


def validate_plan(p):
    engine = p['engine']
    d = p['design']
    spec = design(engine, p['model'], p['protocol'], p['mode'])
    if (E.canonical(d.get('d2')) != E.canonical(spec) or d['numbers'] or d['distribution']
            or p['parts']['retry'] or p['parts']['followup'] or p['budget']['limit']<spec['maximum']
            or p['intent'] not in ('new','repeat') or p['flags']!=flags(engine,p['flags'])
            or p['reasoningMode']!='default' or p['controlVersion']!=4):
        raise ValueError('D2 实验方案、适用范围或预算不符')
    return spec['maximum']


def flags(engine, keys):
    enabled = 'routing' if engine in ('d2date','d2cross') else 'identity'
    return {key:key==enabled for key in keys}


def evaluate(raw, repeated):
    plan = raw['plan']
    engine = plan['engine']
    size = validate_plan(plan)
    jobs = schedule(engine,raw['seed'])
    entries = raw['ledger']['entries']
    votes, seen, reasons = [], set(), Counter()
    if len(entries)>size:
        raise ValueError('D2 次数不符')
    for i,a in enumerate(entries):
        arm, prompt, cap, _ = jobs[i]
        key = f'{arm}:{i}'
        reserve = B.reserve_size(dict(protocol='openai',prompt=prompt,max_tokens=cap))
        if (a['section']!='d2' or a['item']!=key or a['round']!=1 or a['kind']!='inference'
                or a['logicalId']!='d2:'+key or (a['reservedInput'],a['reservedOutput'])!=reserve[:2]):
            raise ValueError('D2 题位、顺序或计量不符')
        feat = a.get('d2Features')
        omit = a.get('d2Omit')
        if omit is not None and (omit not in ('mode','format','scores') or feat is not None
                                 or (omit=='scores' and arm!='long') or not eligible(a)):
            raise ValueError('D2 弃判与证据冲突')
        if feat is not None and (not eligible(a) or a['simulated'] or not a.get('answerDigest')):
            raise ValueError('D2 来源不合格')
        decision = vote(arm,feat)
        if a['attemptId'] in repeated:
            decision = None
            omit = 'duplicate'
        if arm=='grid' and feat:
            if feat[1] in seen:
                decision = None
                omit = 'duplicate'
            seen.add(feat[1])
        if decision is None:
            reasons[omit or ('threshold' if feat is not None else 'source')]+=1
        votes.append(decision)
    valid = sum(v is not None for v in votes)
    blocked = (raw['referenceChanged'] or raw['errors'] or raw['ledger']['stop'] or
               raw['environment']['changed'] or raw['environment']['responseConflict'])
    result = dict(label=MODES[engine][0], attempted=len(entries), maximum=size, valid=valid,
                  abstained=len(entries)-valid, reasons=dict(reasons), family=None, date=None, reverse=None, firstThree=None,
                  state='insufficient', summary='有效证据不足，未作判断', votes=votes)
    if plan['source']=='simulation':
        result.update(state='demo',summary='演示不调用模型，不提供识别结论')
    elif blocked:
        result['summary']='运行中止、标识冲突或环境变化，不作判断'
    elif engine=='d2':
        fam = majority(votes[:4])
        date = majority(votes[4:])
        if len(votes)==4 and votes.count(0)>=3 and 1 not in votes:
            result.update(family='V4 Flash',state='candidate',summary='行为更接近 V4 Flash · 不确认日期')
        elif len(votes)==8 and fam==1 and date in (1,2):
            label = '1017' if date==1 else '1214'
            result.update(family='V4.1 Flash',date=label,state='candidate',
                          summary='行为更接近 V4.1 Flash · '+label)
        elif fam==1:
            result['summary']='系列倾向 V4.1，日期证据不足，联合拒判'
    elif engine=='d2grid':
        result.update(state='quality' if len(votes)==size else 'insufficient',
                      summary=f'{valid}/{size} 份严格合格且不重复 · 不判定型号')
    elif len(votes)==100 and valid>=60:
        reverse = 1 if engine=='d2date' else 0
        positions = [i+1 for i,v in enumerate(votes) if v==reverse]
        k = len(positions)
        state = 'replacement' if k>=.8*valid else 'review' if k>=3 else 'below'
        note = {'replacement':'整体替代线索','review':'达到实验复核门槛','below':'未达三票门槛'}[state]
        candidate = '1017' if engine=='d2date' else 'V4 Flash'
        result.update(state=state, reverse=k, firstThree=positions[2] if k>=3 else None,
                      summary=f'{note} · {k}/{valid} 票偏向 {candidate}')
    # Compare the declared label only after the blind decision. Never identify
    # a model by its name, missing probability support or response metadata.
    if result['state']=='candidate':
        model = plan['model'].casefold()
        expected = {M1214:'1214', M1017:'1017'}.get(model)
        if expected:
            result['matchesClaim'] = expected==result['date']
        elif model in ('deepseek-v4-flash-0731','deepseek-v4-flash','deepseek-v4.1-flash'):
            result['matchesClaim'] = result['family']==('V4.1 Flash' if 'v4.1' in model else 'V4 Flash')
        if result.get('matchesClaim') is False:
            result['summary']+=' · 与声明不同，需复核'
    if plan['source']=='loopback':
        result['summary']='本机测试 · '+result['summary']
    return result

