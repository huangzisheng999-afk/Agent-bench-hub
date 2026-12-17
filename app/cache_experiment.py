"""Manual prompt-prefix reuse experiment. Missing usage never means zero."""
from __future__ import annotations

import random
import secrets

STAGES = (('A1', '首发'), ('A2', '复用'), ('B1', '换前缀'), ('A3', '复测'))
MIN_DELTA = 128  # Local evidence floor, not an assertion about provider block size.


def count(value):
    if type(value) is int and 0 <= value < 2**53:
        return value
    return None


def meter(usage, protocol):
    """Return inclusive input, read, creation. Preserve missing counters."""
    if protocol == 'anthropic':
        raw = count(usage.get('input_tokens'))
        read = count(usage.get('cache_read_input_tokens'))
        write = count(usage.get('cache_creation_input_tokens'))
        total = None if raw is None else raw + (read or 0) + (write or 0)
        return total, read, write
    native = protocol == 'responses'
    total = count(usage.get('input_tokens') if native else usage.get('prompt_tokens', usage.get('input_tokens')))
    keys = ('input_tokens_details', 'prompt_tokens_details') if native else ('prompt_tokens_details', 'input_tokens_details')
    write = next((count(usage[key]['cache_write_tokens']) for key in keys
                  if isinstance(usage.get(key), dict) and 'cache_write_tokens' in usage[key]), None)
    for key in keys:
        details = usage.get(key)
        if isinstance(details, dict) and 'cached_tokens' in details:
            return total, count(details['cached_tokens']), write
    for key in ('prompt_cache_hit_tokens', 'cache_read_input_tokens', 'cached_tokens'):
        if key in usage:
            return total, count(usage[key]), write
    return total, None, write


def run(invoke, track):
    # Equal shape, independent content throughout; not just different first bytes.
    def fresh():
        rng = random.Random(secrets.token_bytes(16))
        return ' '.join(str(rng.randint(100000, 999999)) for _ in range(1380))
    prefixes = {k: fresh() for k in 'AB'}
    responses = []
    for tag, label in STAGES:
        response = invoke('Reply ' + tag, system=prefixes[tag[0]], cache_system=True,
                          temperature=None, max_tokens=64, stage=f'缓存对照 · {tag} {label}')
        track(response)
        responses.append(response)
        if response.get('failure') or response.get('timedOut'):
            # Do not replay a possibly billed request or treat an uncertain A1 as cold.
            responses.extend({'failure':'skipped'} for _ in range(len(STAGES)-len(responses)))
            break
    return summarize(responses)


def summarize(responses):
    rows = []
    for (tag, label), r in zip(STAGES, responses, strict=True):
        rows.append(dict(tag=tag, label=label, read=count(r.get('cacheReadTokens')),
                         write=count(r.get('cacheWriteTokens')),
                         total=None if r.get('promptTokensEstimated') else count(r.get('promptTokens')),
                         failure=r.get('failure'), elapsedMs=r.get('elapsedMs'),
                         reasoningTokens=count(r.get('reasoningTokens')),
                         output=count(r.get('reportedOutput')), limit=r.get('outputLimit')))
    reads = [r['read'] for r in rows]
    delta = None
    # A large shared prefix or gateway accounting can also explain these flags.
    flags = [r['tag'] for r in (rows[0], rows[2]) if r['total'] and r['total'] >= 1024
             and r['read'] is not None and .90*r['total'] <= r['read'] <= r['total']]
    completed = sum(not r['failure'] for r in rows)
    if any(r.get('timedOut') for r in responses):
        state, label = 'timeout', '采样超时，不能判断缓存'
    elif completed != 4:
        state, label = 'interrupted', '请求中断，保留已完成读数'
    elif any(len({r.get(field) or '' for r in responses}) > 1
           for field in ('responseModel', 'systemFingerprint')):
        state, label = 'changed', '响应标识变化，对照不可比'
    elif any(r['read'] is not None and r['total'] is not None and r['read'] > r['total'] for r in rows):
        state, label = 'invalid', '读取量超过输入，计量不可比'
    elif any(r['read'] is None or not r['total'] for r in rows):
        state, label = 'missing', '缺少有效计量，无法判断'
    elif max(r['total'] for r in rows) > 1.1 * min(r['total'] for r in rows):
        state, label = 'invalid', '输入计量波动过大，不可比'
    else:
        first, warm, control, repeat = reads
        delta = min(warm, repeat) - max(first, control)
        if flags:
            state, label = 'control_high', '新前缀高读取，无法确认复用'
        elif delta >= MIN_DELTA:
            state, label = 'observed', '两次均观察到前缀复用'
        elif max(reads) == 0:
            state, label = 'zero', '本轮未观察到缓存读取'
        elif max(warm, repeat) - max(first, control) >= MIN_DELTA:
            state, label = 'partial', '仅一次复用增量达标'
        else:
            state, label = 'ambiguous', '未区分共享缓存与前缀复用'
    quality = ('incomplete' if completed != 4 else 'inconsistent' if state in ('invalid','changed')
               else 'missing' if state == 'missing' else 'review' if flags else 'comparable')
    return dict(quality=quality, controlFlags=flags, completed=completed, state=state, label=label, rows=rows, minGain=delta, floor=MIN_DELTA,
                totalInput=sum(r['total'] for r in rows) if all(r['total'] for r in rows) else None,
                totalRead=sum(reads) if None not in reads else None)
