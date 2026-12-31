"""Small local oracles. Model output is data, never Python."""
from __future__ import annotations

import itertools
import json
import math
import random

VERSION = 'bench-anchors-1'
NAMES = {'state': '事务回滚', 'code': '程序反例', 'plan': '约束优化', 'json': '事件归并'}


def transaction(rng):
    values = dict(zip('ABCD', rng.sample(range(2, 16), 4)))
    start = values.copy()
    stack, steps = [], []
    for action in ['update', 'begin', 'swap', 'update', 'begin', 'update', 'swap',
                   rng.choice(['rollback', 'commit']), 'update', 'commit', 'swap', 'update']:
        if action == 'begin':
            stack.append(values.copy())
        elif action == 'commit':
            stack.pop()
        elif action == 'rollback':
            values = stack.pop()
        else:
            x, y = rng.sample('ABCD', 2)
            if action == 'swap':
                values[x], values[y] = values[y], values[x]
            else:
                values[x] = (3 * values[x] + values[y]) % 17
            action += ' ' + x + ' ' + y
        steps.append(action)
    return (f'初值 {start}。begin 压入快照，commit 只弹出快照，rollback 弹出并恢复快照；'
            'swap X Y 交换两值，update X Y 仅令 X=(3*X+Y)%17。依次执行：'
            + '; '.join(steps) + '。仅输出最终 [A,B,C,D] 的 JSON 数组。', list(values.values()))


def counterexample(rng):
    lo = rng.randint(0, 4)
    step = rng.choice([2, 3])
    offset = rng.randrange(step)
    hi = lo + 2 * step + rng.randrange(2)
    cut = rng.choice(['[:-1]', '[1:]'])
    def f(seq):
        return sum(x for x in seq if (x + offset) % step == 0)
    # Requiring four distinct outputs rules out the trivial [x,x] witness.
    for size in range(2, 5):
        for xs in itertools.product(range(lo, hi + 1), repeat=size):
            part = xs[:-1] if cut == '[:-1]' else xs[1:]
            if len({f(xs), f(set(xs)), f(part), f(set(part))}) == 4:
                return (f'Python: p=lambda x:(x+{offset})%{step}==0。令 f(L)=sum(filter(p,L))。'
                        f'求整数列表 X，使 f(X)、f(set(X))、f(X{cut})、f(set(X{cut})) 两两不同。'
                        f'每项在闭区间 [{lo},{hi}]，长度 2~4。最短优先，同长度取字典序最小。'
                        '只输出 JSON 数组。', list(xs))
    raise AssertionError('missing witness')


def planning(rng, size):
    ids = 'ABCDEFGHI'[:size]
    for _ in range(512):
        costs = rng.choices(range(2, 8), k=size)
        gains = rng.sample(range(3, 23), size)
        a, b, c, d, e, f = rng.sample(ids, 6)
        cap = rng.randint(11, 15)
        options = []
        for n in range(1, 5):
            for indices in itertools.combinations(range(size), n):
                chosen = [ids[i] for i in indices]
                if sum(costs[i] for i in indices) > cap:
                    continue
                if (a in chosen and b not in chosen) or (c in chosen and d in chosen):
                    continue
                if (e in chosen) == (f in chosen):
                    continue
                options.append((sum(gains[i] for i in indices), chosen))
        if len(options) >= 5:
            best = min(options, key=lambda pair: (-pair[0], pair[1]))
            if len(best[1]) >= 3:
                break
    else:
        raise RuntimeError('未生成有效约束题')
    table = dict(zip(ids, zip(costs, gains)))
    return (f'项目:(成本,收益)={table}。每项至多一次，最多选四项，总成本≤{cap}。'
            f'选{a}必选{b}，{c}与{d}互斥，{e}和{f}恰选一项。最大化总收益。'
            '名称升序，平局取名称列表字典序最小者。仅输出 JSON [名称数组,总收益]。', [best[1], best[0]])


def events(rng):
    rows = [[k, rng.randint(1, 4), rng.randint(1, 9), 1] for k in 'ABCDBCD']
    rows.extend([['A', 5, 8, 0], ['B', 5, 4, 1], ['B', 5, 7, 1]])
    rng.shuffle(rows)
    latest = {}
    for k, t, v, on in rows:
        if k not in latest or latest[k][0] <= t:
            latest[k] = t, v, on
    keys = sorted((k for k in latest if latest[k][2]), key=lambda k: (-latest[k][1], k))
    return (f'记录为 [id,时间,分值,有效]：{json.dumps(rows)}。每个 id 先保留时间最大者，'
            '同时间保留输入更靠后者。再过滤有效=0。按分值降序、同分 id 升序。'
            '严格只返回 JSON 对象，ids 为排序后 id 数组，total 为保留分值总和。',
            {'ids': keys, 'total': sum(latest[k][1] for k in keys)})


def generate(seed):
    rng = random.Random(seed)
    tasks = {'state': transaction(rng), 'code': counterexample(rng),
             'plan': planning(rng, 7), 'json': events(rng), 'effort': planning(rng, 9)}
    # One short multi-hop control, not an estimate of the context window.
    chain = [rng.sample(range(100, 999), 10) for _ in range(3)]
    edges = [f'{p}{x}->{q}{y}' for i, (p, q) in enumerate(('PD', 'DU'))
             for x, y in zip(chain[i], chain[i+1])]
    rng.shuffle(edges)
    tasks['needle'] = ('按两跳关系查找 P' + str(chain[0][0]) + ' 最终对应的 U 编号。'
                       '仅返回 U 和三位数字。' + ';'.join(edges), 'U' + str(chain[2][0]))
    return {k: {'prompt': p, 'expected': a} for k, (p, a) in tasks.items()}


def normalized_answer(text):
    def distinct(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError('duplicate key')
        return dict(pairs)
    try:
        parsed = json.loads(text, object_pairs_hook=distinct)
        # Avoid Python's True == 1 and 1 == 1.0.
        return json.dumps(parsed, sort_keys=True,allow_nan=False)
    except (ValueError, TypeError, RecursionError):
        return None


def grade(text, expected):
    return normalized_answer(text)==json.dumps(expected,sort_keys=True,allow_nan=False)


def paired(base, current):
    keys = [k for k in NAMES if type(base.get(k)) is bool and type(current.get(k)) is bool]
    lost = sum(base[k] and not current[k] for k in keys)
    gained = sum(current[k] and not base[k] for k in keys)
    n = lost + gained
    p = sum(math.comb(n, k) for k in range(lost, n+1)) / 2**n
    return dict(pairs=len(keys), lost=lost, gained=gained, p=p,
                delta=round(100*(gained-lost)/len(keys), 1) if keys else None)
