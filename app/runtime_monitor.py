"""Agent Runtime Monitor: real, passive runtime telemetry.

This module is deliberately UI-free.  It consumes the same native CLI event
stream, the same local usage relay records and the same persisted run payloads
that the desktop app already owns.  It never sends a model request, never edits
a prompt/tool definition and never writes into the agent's working directory.

Every value carries a source and an availability flag.  Unknown data stays
``None``; it is never replaced by zero, a random value or an invented score.
"""
from __future__ import annotations

import collections
import copy
import datetime as _dt
import hashlib
import json
import math
import queue
import threading
import time
from pathlib import Path

VERSION = 2

DEFAULT_CONFIG = {
    'stall_seconds': 120.0,
    'speed_window_seconds': 20.0,
    'cost_window_seconds': 60.0,
    'loop_window_calls': 12,
    'loop_suspect_repeats': 3,
    'loop_high_repeats': 5,
    'timeout_seconds': {
        'default': 120.0,
        'terminal': 120.0,
        'browser': 180.0,
        'mcp': 120.0,
        'filesystem': 60.0,
        'github': 120.0,
        'other': 120.0,
    },
    'category_labels': {
        'terminal': 'Terminal / CLI',
        'browser': 'Browser',
        'mcp': 'MCP',
        'filesystem': 'Filesystem',
        'github': 'GitHub',
        'other': '其他工具',
    },
}

EMPTY_TOKENS = {
    'input': None, 'output': None, 'reasoning': None,
    'cache_read': None, 'cache_write': None, 'total': None,
    'invalid': None, 'invalid_estimated': False, 'invalid_basis': '',
    'reports': 0, 'complete': False, 'usage_complete': False,
    'reasoning_available': False, 'cache_available': False,
    'source': 'none',
}

CATEGORY_ORDER = ('terminal', 'browser', 'mcp', 'filesystem', 'github', 'other')


# --------------------------------------------------------------------- utility
def parse_time(value):
    try:
        return _dt.datetime.fromisoformat(str(value)).timestamp()
    except (TypeError, ValueError):
        return None


def wall_now():
    return _dt.datetime.now().astimezone().isoformat(timespec='seconds')


def is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def number(value):
    return f'{value:,.0f}' if is_number(value) else '—'


def duration_text(seconds):
    if not is_number(seconds) or seconds < 0:
        return '—'
    seconds = int(round(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f'{hours}:{minutes:02d}:{secs:02d}'
    return f'{minutes:02d}:{secs:02d}'


def latency_text(seconds):
    """Milliseconds below one second, seconds above it."""
    if not is_number(seconds) or seconds < 0:
        return '—'
    if seconds < 1:
        return f'{seconds * 1000:.0f} ms'
    return f'{seconds:.2f} s'


def percent_text(value):
    return f'{value:.1f}%' if is_number(value) else '—'


def gauge_range(peak, default=100.0, minimum=10.0, majors=10):
    """Adaptive, never-clipping scale: the top tick is at least the peak."""
    peak = float(peak) if (is_number(peak) and math.isfinite(peak) and peak > 0) else 0.0
    target = max(peak, minimum) if peak > 0 else default
    exponent = math.floor(math.log10(target))
    base = 10 ** exponent
    top = 10 * base
    for multiplier in (1, 2, 2.5, 5, 10):
        if multiplier * base + 1e-9 >= target:
            top = multiplier * base
            break
    return {'min': 0.0, 'max': float(top), 'step': float(top / majors),
            'majors': int(majors)}


def tick_text(value, step):
    if step < 1:
        decimals = max(1, min(4, -int(math.floor(math.log10(step)))))
        return f'{value:.{decimals}f}'
    return f'{value:,.0f}'


def _merge_intervals(intervals, start=0.0, end=None):
    if end is None:
        end = max((b for _a, b in intervals), default=start)
    clipped = []
    for a, b in intervals:
        if not is_number(a) or not is_number(b):
            continue
        a, b = max(float(start), float(a)), min(float(end), float(b))
        if b > a:
            clipped.append((a, b))
    if not clipped:
        return []
    clipped.sort()
    merged = [clipped[0]]
    for a, b in clipped[1:]:
        cur_a, cur_b = merged[-1]
        if a <= cur_b:
            merged[-1] = (cur_a, max(cur_b, b))
        else:
            merged.append((a, b))
    return merged


def union_seconds(intervals, start=0.0, end=None):
    """Length of the union of real time intervals, clipped to [start, end].

    Overlapping model requests (parallel tools / retries) are counted once.
    """
    merged = _merge_intervals(intervals, start, end)
    return max(0.0, sum(b - a for a, b in merged))


def intersect_seconds(first, second, start=0.0, end=None):
    """Exact overlap duration between two sets of time intervals."""
    left = _merge_intervals(first, start, end)
    right = _merge_intervals(second, start, end)
    i = j = 0
    total = 0.0
    while i < len(left) and j < len(right):
        lo = max(left[i][0], right[j][0])
        hi = min(left[i][1], right[j][1])
        if hi > lo:
            total += hi - lo
        if left[i][1] < right[j][1]:
            i += 1
        else:
            j += 1
    return max(0.0, total)


def normalize_usage(usage):
    """Normalise provider usage without mixing input into generation tokens."""
    if not isinstance(usage, dict):
        return None
    result = None
    if 'input_tokens' in usage and 'output_tokens' in usage:
        read = usage.get('cache_read_input_tokens', 0) or 0
        write = usage.get('cache_creation_input_tokens', 0) or 0
        inp, out = usage['input_tokens'] + read + write, usage['output_tokens']
        result = {'input_tokens': inp, 'output_tokens': out,
                  'total_tokens': inp + out,
                  'reasoning_tokens': usage.get(
                      'reasoning_tokens',
                      ((usage.get('opencode') or {}).get('tokens') or {}).get('reasoning')),
                  'cache_read_tokens': read,
                  'cache_write_tokens': write}
    elif 'prompt_tokens' in usage and 'completion_tokens' in usage:
        inp, out = usage.get('prompt_tokens'), usage.get('completion_tokens')
        if not is_number(inp) or not is_number(out):
            return None
        details = usage.get('prompt_tokens_details') or {}
        comp = usage.get('completion_tokens_details') or {}
        provider = (usage.get('opencode') or {}).get('tokens') or {}
        result = {'input_tokens': inp, 'output_tokens': out,
                  'total_tokens': usage.get('total_tokens', inp + out),
                  'reasoning_tokens': comp.get('reasoning_tokens', provider.get('reasoning')),
                  'cache_read_tokens': details.get('cached_tokens', provider.get('cache_read')),
                  'cache_write_tokens': (
                      (provider.get('cache_write_5m', 0) + provider.get('cache_write_1h', 0))
                      if 'cache_write_5m' in provider or 'cache_write_1h' in provider
                      else None)}
    if result is None:
        return None
    # Keep billing evidence alongside the token fields.  Token speed uses only
    # the output fields above, so these never enter generation throughput.
    for key in ('cost', 'currency', 'opencode'):
        if key in usage:
            result[key] = usage[key]
    return result


def generation_seconds(record):
    duration = record.get('duration_seconds')
    if not is_number(duration) or duration <= 0:
        return None
    first, begin = record.get('first_token_at'), record.get('begin_perf')
    if is_number(first) and is_number(begin):
        wait = max(0.0, float(first) - float(begin))
    else:
        offset = record.get('first_token_seconds_from_request_start')
        if not is_number(offset) or float(offset) < 0:
            # A provider that only reports usage after the response cannot give a
            # generation window; do not turn the entire request wait into tokens/s.
            return None
        wait = float(offset)
    if wait >= float(duration) - 0.05:
        return None
    return max(0.05, float(duration) - wait)


def _first_content_seconds(record):
    first, begin = record.get('first_content_at'), record.get('begin_perf')
    if is_number(first) and is_number(begin):
        return max(0.0, float(first) - float(begin))
    return None


def _record_interval(record, run_begin, elapsed):
    begin = record.get('begin_perf')
    end = record.get('ended_at_perf')
    if not is_number(begin):
        return None
    start_offset = max(0.0, float(begin) - run_begin)
    if is_number(end):
        end_offset = max(start_offset, float(end) - run_begin)
    elif record.get('_in_flight'):
        end_offset = max(start_offset, elapsed)
    else:
        duration = record.get('duration_seconds')
        if not is_number(duration):
            return None
        end_offset = start_offset + max(0.0, float(duration))
    return start_offset, end_offset


def classify_tool(name):
    """Conservative tool-family classifier based on the real tool name."""
    raw = str(name or '').strip().lower()
    compact = raw.replace('_', '').replace('-', '').replace(' ', '')
    if not raw:
        return 'other'
    if (raw.startswith('mcp__') or raw.startswith('mcp:') or raw.startswith('mcp.')
            or raw.startswith('mcp_') or '/mcp' in raw or 'mcp_server' in raw):
        return 'mcp'
    if any(key in compact for key in (
            'browser', 'playwright', 'puppeteer', 'chromium', 'selenium',
            'navigate', 'screenshot', 'webpage', 'webview', 'devtools')):
        return 'browser'
    if any(key in compact for key in (
            'github', 'ghissue', 'ghpr', 'ghrepo', 'ghapi', 'pullrequest')):
        return 'github'
    if any(key in compact for key in (
            'bash', 'shell', 'terminal', 'powershell', 'pwsh', 'command',
            'execute', 'exec', 'subprocess', 'runterminal', 'runshell',
            'writestdin', 'stdin')):
        return 'terminal'
    if any(key in compact for key in (
            'read', 'write', 'edit', 'file', 'filesystem', 'glob', 'grep',
            'notebook', 'applypatch', 'patch', 'mkdir', 'listdir', 'ls',
            'move', 'copy', 'delete', 'remove', 'viewimage')):
        return 'filesystem'
    return 'other'


def classify_agent_event(agent, event):
    """Map a native CLI event to the first semantic agent activity.

    Text, thinking and tool activity remain distinct.  Thinking is not an
    effective response and never stops the first-response clock.
    """
    if not isinstance(event, dict):
        return 'unknown', ''
    typ = str(event.get('type') or '')
    if typ in ('tool_execution_start', 'tool_use'):
        return 'tool_call', str(event.get('toolName') or event.get('name') or 'tool')
    if typ == 'agent_end':
        return 'agent_end', ''
    if typ == 'result':
        return 'result', ''
    message = event.get('message') if isinstance(event.get('message'), dict) else None
    parts = []
    if message:
        parts = message.get('content') or []
    elif isinstance(event.get('content'), list):
        parts = event.get('content') or []
    elif isinstance(event.get('delta'), dict):
        parts = [event.get('delta')]
    has_text = False
    has_tool = False
    has_thinking = False
    tool_name = ''
    for part in parts:
        if not isinstance(part, dict):
            if isinstance(part, str) and part.strip():
                has_text = True
            continue
        kind = part.get('type')
        if kind in ('text', 'output_text'):
            if str(part.get('text') or '').strip():
                has_text = True
        elif kind in ('tool_use', 'toolCall'):
            has_tool = True
            tool_name = str(part.get('name') or part.get('toolName') or 'tool')
        elif kind in ('thinking', 'reasoning'):
            has_thinking = True
    if typ == 'message_update':
        delta = event.get('assistantMessageEvent') or event.get('delta') or {}
        if isinstance(delta, dict):
            if str(delta.get('text') or delta.get('delta') or '').strip():
                has_text = True
            if delta.get('type') in ('thinking', 'reasoning') or str(
                    delta.get('thinking') or '').strip():
                has_thinking = True
    if has_text:
        return 'assistant_text', ''
    if has_tool:
        return 'tool_call', tool_name
    if has_thinking:
        return 'thinking', ''
    return 'unknown', ''


# ------------------------------------------------------------------ configuration
def load_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError, TypeError):
        return copy.deepcopy(default)


def save_json(path, value):
    try:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    except OSError:
        pass


def load_config(data_dir):
    path = Path(data_dir) / 'monitor-config.json'
    config = copy.deepcopy(DEFAULT_CONFIG)
    stored = load_json(path, {})
    if isinstance(stored, dict):
        for key, value in stored.items():
            if key == 'timeout_seconds' and isinstance(value, dict):
                config['timeout_seconds'].update(value)
            elif key in config:
                config[key] = value
    else:
        save_json(path, config)
    return config


def load_pricing(data_dir):
    path = Path(data_dir) / 'pricing.json'
    data = load_json(path, None)
    if not isinstance(data, dict):
        data = {'currency': 'USD', 'models': {},
                'note': 'per 1,000,000 tokens; fill model rates to enable estimated cost'}
        save_json(path, data)
    data.setdefault('currency', 'USD')
    data.setdefault('models', {})
    return data


# --------------------------------------------------------------------- journal
class MonitorJournal:
    """Bounded asynchronous JSONL writer.  Monitoring failure never blocks a run."""

    def __init__(self, path, max_queue=4000):
        self.path = Path(path)
        self.queue = queue.Queue(maxsize=max_queue)
        self.dropped = 0
        self.closed = False
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def append(self, event):
        if self.closed:
            return
        try:
            self.queue.put_nowait(event)
        except queue.Full:
            self.dropped += 1

    def _run(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open('w', encoding='utf-8') as handle:
                while True:
                    item = self.queue.get()
                    if item is None:
                        break
                    try:
                        handle.write(json.dumps(item, ensure_ascii=False,
                                                separators=(',', ':')) + '\n')
                        if self.queue.empty():
                            handle.flush()
                    except (OSError, TypeError, ValueError):
                        self.dropped += 1
        except OSError:
            self.dropped += 1

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.queue.put_nowait(None)
        except queue.Full:
            pass
        self._thread.join(timeout=1.5)


# ------------------------------------------------------------------------- cost
class CostModel:
    """Costs from actual upstream fields, with optional local price estimates."""

    def __init__(self, pricing=None):
        self.pricing = pricing if isinstance(pricing, dict) else {}
        self.models = self.pricing.get('models') or {}
        self.currency = str(self.pricing.get('currency') or 'USD').upper()

    def _price_for(self, model):
        data = self.models.get(model) or self.models.get('default') or {}
        return data if isinstance(data, dict) else {}

    def configured_cost(self, model, usage):
        if not isinstance(usage, dict):
            return None
        price = self._price_for(model)
        if not price:
            return None
        def rate(name):
            value = price.get(name)
            return float(value) if is_number(value) else None
        input_rate = rate('input')
        output_rate = rate('output')
        reasoning_rate = rate('reasoning')
        read_rate = rate('cache_read')
        write_rate = rate('cache_write')
        if all(value is None for value in (input_rate, output_rate, reasoning_rate,
                                           read_rate, write_rate)):
            return None
        inp = usage.get('input_tokens')
        out = usage.get('output_tokens')
        reasoning = usage.get('reasoning_tokens') or 0
        cache_read = usage.get('cache_read_tokens') or 0
        cache_write = usage.get('cache_write_tokens') or 0
        if not is_number(inp) or not is_number(out):
            return None
        cached = max(0.0, float(cache_read)) + max(0.0, float(cache_write))
        billable_input = max(0.0, float(inp) - cached)
        if price.get('reasoning_in_output', True):
            billable_output = max(0.0, float(out) - float(reasoning))
        else:
            billable_output = float(out)
        amount = 0.0
        if input_rate is not None:
            amount += billable_input * input_rate / 1_000_000
        if output_rate is not None:
            amount += billable_output * output_rate / 1_000_000
        if reasoning_rate is not None:
            amount += float(reasoning) * reasoning_rate / 1_000_000
        if read_rate is not None:
            amount += float(cache_read) * read_rate / 1_000_000
        if write_rate is not None:
            amount += float(cache_write) * write_rate / 1_000_000
        return amount

    def breakdown(self, record, usage):
        """Return every reported ledger, never adding charge and allowance."""
        usage = usage or {}
        opencode = usage.get('opencode') or {}
        currency = str(usage.get('currency') or '').strip().upper()
        if not currency and opencode:
            currency = 'USD'
        direct = usage.get('cost')
        allowance = opencode.get('allowance')
        list_cost = opencode.get('list_cost')
        billing = str(opencode.get('billing_source') or '').strip()
        configured = self.configured_cost(
            record.get('request_model') or record.get('model')
            or (record.get('response_model') or ''), usage)
        direct = float(direct) if is_number(direct) else None
        allowance = float(allowance) if is_number(allowance) else None
        list_cost = float(list_cost) if is_number(list_cost) else None
        primary = None
        if allowance is not None and allowance > 0:
            primary = {'kind': 'allowance', 'label': '订阅额度消耗',
                       'amount': allowance, 'currency': currency or 'USD',
                       'estimated': False, 'source': 'upstream allowance' + (
                           ' · ' + billing if billing else '')}
        elif direct is not None:
            primary = {'kind': 'direct', 'label': '实际扣费',
                       'amount': direct, 'currency': currency or 'USD',
                       'estimated': False, 'source': 'upstream cost'}
        elif list_cost is not None:
            primary = {'kind': 'list', 'label': '目录参考价（估算）',
                       'amount': list_cost, 'currency': currency or 'USD',
                       'estimated': True, 'source': 'upstream list_cost'}
        elif configured is not None:
            primary = {'kind': 'configured', 'label': '本地价格配置（估算）',
                       'amount': configured, 'currency': self.currency,
                       'estimated': True, 'source': 'local pricing.json'}
        return {
            'direct': direct, 'allowance': allowance, 'list_cost': list_cost,
            'configured': configured, 'currency': currency or 'USD',
            'primary': primary, 'source': (primary or {}).get('source', 'not_reported'),
            'billing_source': billing,
        }

    def aggregate(self, records, usage_by_id=None, provisional=0.0):
        ledgers = []
        for record in records:
            usage = (usage_by_id or {}).get(record.get('id')) or normalize_usage(record.get('usage'))
            if usage is None and not record.get('usage'):
                continue
            ledgers.append(self.breakdown(record, usage or {}))
        direct = sum(x['direct'] or 0 for x in ledgers) if any(
            x['direct'] is not None for x in ledgers) else None
        allowance = sum(x['allowance'] or 0 for x in ledgers) if any(
            x['allowance'] is not None for x in ledgers) else None
        list_cost = sum(x['list_cost'] or 0 for x in ledgers) if any(
            x['list_cost'] is not None for x in ledgers) else None
        configured = sum(x['configured'] or 0 for x in ledgers) if any(
            x['configured'] is not None for x in ledgers) else None
        primary = None
        if allowance is not None and allowance > 0:
            primary = {'kind': 'allowance', 'label': '订阅额度消耗',
                       'amount': allowance, 'currency': self.currency,
                       'estimated': False, 'source': 'upstream allowance'}
        elif direct is not None:
            primary = {'kind': 'direct', 'label': '实际扣费',
                       'amount': direct, 'currency': self.currency,
                       'estimated': False, 'source': 'upstream cost'}
        elif list_cost is not None:
            primary = {'kind': 'list', 'label': '目录参考价（估算）',
                       'amount': list_cost, 'currency': self.currency,
                       'estimated': True, 'source': 'upstream list_cost'}
        elif configured is not None:
            primary = {'kind': 'configured', 'label': '本地价格配置（估算）',
                       'amount': configured, 'currency': self.currency,
                       'estimated': True, 'source': 'local pricing.json'}
        amount = (primary or {}).get('amount')
        if amount is not None:
            amount += max(0.0, float(provisional or 0.0))
            primary = {**primary, 'amount': amount,
                       'estimated': primary.get('estimated') or bool(provisional)}
        return {
            'direct': direct, 'allowance': allowance, 'list_cost': list_cost,
            'configured': configured, 'primary': primary,
            'actual_available': direct is not None,
            'allowance_available': allowance is not None,
            'estimated_available': list_cost is not None or configured is not None,
            'currency': self.currency,
            'source': (primary or {}).get('source', 'not_reported'),
        }


# ------------------------------------------------------------------------ tools
class ToolLedger:
    """Bounded tool-call ledger with real timing and content-free evidence."""

    def __init__(self, config):
        self.config = config
        self.calls = []
        self.by_id = {}
        self.seen_fingerprints = {}
        self.previous_result = {}
        self.started_fingerprints = set()
        self.total_started = 0

    def threshold(self, category):
        values = self.config.get('timeout_seconds') or {}
        return float(values.get(category, values.get('default', 120.0)))

    def start(self, ident, name, fingerprint, at):
        ident = str(ident)
        if ident in self.by_id:
            return None
        category = classify_tool(name)
        repeat = fingerprint in self.started_fingerprints
        self.started_fingerprints.add(fingerprint)
        call = {
            'id': ident, 'name': str(name or '未命名工具'),
            'category': category, 'fingerprint': str(fingerprint or ''),
            'started': float(at), 'ended': None, 'status': 'running',
            'duration': None, 'repeat': bool(repeat),
            'no_effect': None, 'timeout': False,
            'result_chars': None, 'result_hash': None,
        }
        self.calls.append(call)
        self.by_id[ident] = call
        self.total_started += 1
        return call

    def finish(self, ident, at, error, meta=None):
        call = self.by_id.get(str(ident))
        if call is None or call['ended'] is not None:
            return None
        meta = meta or {}
        call['ended'] = float(at)
        call['duration'] = max(0.0, float(at) - call['started'])
        call['status'] = 'failed' if error else 'success'
        call['result_chars'] = meta.get('result_chars')
        call['result_hash'] = meta.get('result_hash')
        empty = meta.get('result_empty')
        call['result_empty'] = empty
        call['timeout'] = call['duration'] >= self.threshold(call['category'])
        previous = self.previous_result.get(call['fingerprint'])
        if error:
            call['no_effect'] = True
        elif empty is True:
            call['no_effect'] = True
        elif call.get('result_chars') == 0:
            call['no_effect'] = True
        elif call['repeat'] and call['result_hash'] is not None and previous == call['result_hash']:
            call['no_effect'] = True
        elif meta:
            call['no_effect'] = False
        if call['result_hash'] is not None:
            self.previous_result[call['fingerprint']] = call['result_hash']
        return call

    def refresh(self, now):
        for call in self.calls:
            if call['ended'] is None:
                call['timeout'] = (float(now) - call['started']) >= self.threshold(call['category'])
        return None

    def intervals(self, now):
        rows = []
        for call in self.calls:
            start = call['started']
            end = call['ended'] if call['ended'] is not None else now
            if is_number(start) and is_number(end) and end > start:
                rows.append((start, end))
        return rows

    def progress(self, call):
        if call is None or call.get('status') != 'success':
            return False
        if call.get('no_effect') is True:
            return False
        # A result we cannot inspect is not confirmed progress.
        return call.get('result_chars') is not None and call.get('result_chars') > 0

    def snapshot(self, now, full=False):
        counts = collections.Counter()
        for call in self.calls:
            counts[call['status']] += 1
        total = len(self.calls)
        resolved = counts['success'] + counts['failed']
        repeat = sum(1 for call in self.calls if call.get('repeat'))
        no_effect_known = [call for call in self.calls
                           if call.get('no_effect') is not None]
        no_effect = sum(1 for call in no_effect_known if call.get('no_effect'))
        no_effect_unknown = total - len(no_effect_known)
        timeout = sum(1 for call in self.calls if call.get('timeout'))
        timeout_known = sum(1 for call in self.calls
                            if call.get('ended') is not None or call.get('timeout'))
        by_category = []
        category_counts = collections.Counter(call['category'] for call in self.calls)
        labels = (self.config.get('category_labels') or DEFAULT_CONFIG['category_labels'])
        for key in CATEGORY_ORDER:
            count = category_counts.get(key, 0)
            by_category.append({
                'key': key, 'label': labels.get(key, key), 'count': count,
                'ratio': (count / total * 100.0) if total else None,
            })
        def rate(value):
            return (value / total * 100.0) if total else None
        rows = self.calls[-200:] if not full else self.calls
        calls = []
        for call in rows:
            calls.append({
                'id': call['id'], 'name': call['name'],
                'category': call['category'],
                'category_label': labels.get(call['category'], call['category']),
                'status': call['status'], 'duration': call['duration'],
                'repeat': call['repeat'], 'no_effect': call['no_effect'],
                'timeout': call['timeout'], 'started': call['started'],
                'ended': call['ended'], 'result_chars': call['result_chars'],
            })
        return {
            'total': total, 'resolved': resolved, 'in_flight': total - resolved,
            'success': counts['success'], 'failed': counts['failed'],
            'interrupted': counts['interrupted'],
            'success_rate': rate(counts['success']),
            'failure_rate': rate(counts['failed']),
            'repeat_count': repeat, 'repeat_rate': rate(repeat),
            'no_effect_count': no_effect, 'no_effect_rate': rate(no_effect),
            'no_effect_known': len(no_effect_known),
            'no_effect_unknown': no_effect_unknown,
            'timeout_count': timeout, 'timeout_rate': rate(timeout),
            'timeout_known': timeout_known,
            'timeout_threshold_seconds': self.threshold('default'),
            'by_category': by_category,
            'calls': calls,
            'available': total > 0,
        }


# ----------------------------------------------------------------------- health
class HealthState:
    def __init__(self, config):
        self.config = config
        self.last_progress = 0.0
        self.last_progress_reason = '运行开始'
        self.anomalies = 0
        self.recent_anomalies = collections.deque(maxlen=20)
        self.stalls = 0
        self.recoveries = 0
        self.interruptions = 0
        self.stall_active = False
        self.unhealthy = False
        self.loop_state = 'normal'
        self.loop_reason = ''
        self.loop_evidence = {}
        self.last_anomaly_at = None

    def note_progress(self, at, reason='有效进展'):
        at = float(at)
        if at <= self.last_progress:
            return False
        self.last_progress = at
        self.last_progress_reason = reason
        self.stall_active = False
        if self.unhealthy:
            self.recoveries += 1
            self.unhealthy = False
        return True

    def note_anomaly(self, at, kind, detail=''):
        self.anomalies += 1
        self.last_anomaly_at = float(at)
        self.unhealthy = True
        self.recent_anomalies.append({'at': round(float(at), 3), 'kind': str(kind),
                                      'detail': str(detail)[:180]})
        return None

    def note_interrupt(self, at, kind):
        self.interruptions += 1
        self.last_anomaly_at = float(at)
        self.recent_anomalies.append({'at': round(float(at), 3), 'kind': 'interrupt',
                                      'detail': str(kind)[:180]})
        return None

    def evaluate(self, elapsed, active_model, active_tools, tool):
        since = max(0.0, float(elapsed) - self.last_progress)
        stalled = (since >= float(self.config.get('stall_seconds', 120.0))
                   and active_model == 0 and active_tools == 0)
        if stalled and not self.stall_active:
            self.stalls += 1
            self.stall_active = True
            self.unhealthy = True
        elif not stalled:
            self.stall_active = False
        # Deterministic loop indicator, never a probability score.
        window = max(4, int(self.config.get('loop_window_calls', 12)))
        calls = tool.calls[-window:]
        counts = collections.Counter(call['fingerprint'] for call in calls)
        top = max(counts.values(), default=0)
        no_effect = sum(1 for call in calls if call.get('no_effect') is True)
        duplicate_result = sum(1 for call in calls if call.get('repeat')
                               and call.get('no_effect') is True)
        suspect_repeats = int(self.config.get('loop_suspect_repeats', 3))
        high_repeats = int(self.config.get('loop_high_repeats', 5))
        high = ((top >= high_repeats and since >= 90)
                or (top >= max(suspect_repeats, 4) and no_effect >= 3 and since >= 120))
        suspect = (top >= suspect_repeats
                   and (no_effect >= 2 or duplicate_result >= 2)
                   and since >= 30)
        state = 'high' if high else ('suspected' if suspect else 'normal')
        if state != self.loop_state:
            self.loop_state = state
        self.loop_evidence = {
            'window_calls': len(calls), 'max_repeats': top,
            'no_effect_calls': no_effect,
            'duplicate_results': duplicate_result,
            'seconds_since_progress': round(since, 1),
        }
        if state == 'high':
            self.loop_reason = (f'最近 {len(calls)} 次调用中同一操作重复 {top} 次，'
                                f'{no_effect} 次无有效结果，已 {int(since)} 秒无进展')
        elif state == 'suspected':
            self.loop_reason = (f'最近 {len(calls)} 次调用中同一操作重复 {top} 次，'
                                f'{no_effect} 次无有效结果')
        else:
            self.loop_reason = ''
        waiting = 'model' if active_model else ('tool' if active_tools else None)
        return {
            'no_progress_seconds': round(since, 1),
            'last_progress_seconds': round(self.last_progress, 1),
            'last_progress_reason': self.last_progress_reason,
            'stalled': bool(stalled), 'stall_active': bool(self.stall_active),
            'anomalies': self.anomalies,
            'stalls': self.stalls, 'recoveries': self.recoveries,
            'interruptions': self.interruptions,
            'loop_state': state, 'loop_reason': self.loop_reason,
            'loop_evidence': dict(self.loop_evidence),
            'waiting': waiting,
            'active_model_requests': int(active_model),
            'active_tools': int(active_tools),
            'recent_anomalies': list(self.recent_anomalies),
        }


# ------------------------------------------------------------------------ speed
class SpeedWindow:
    """Short-window output-token speed from real stream deltas and usage.

    Streaming deltas are provider chunks, not tokens.  A per-run calibration
    (observable output tokens / observed stream characters from completed
    requests) converts chunk progress into a clearly-labelled estimate.  When a
    request closes, its final usage corrects the provisional token count.
    """

    def __init__(self, window_seconds=20.0):
        self.window = max(5.0, float(window_seconds))
        self.samples = collections.deque()
        self.measured = collections.deque(maxlen=120)
        # In-flight requests.  ``first`` is the absolute perf_counter stamp of
        # this request's first output token, so the generation window never
        # includes the first-token wait or tool gaps between requests.
        self.streams = {}
        self.last_chars = {}
        self.estimated_by_request = {}
        self.completed = set()
        self.calibration_chars = 0.0
        self.calibration_tokens = 0.0
        self.peak = None
        self.available = False
        self.seen_any = False

    def chars_per_token(self):
        if self.calibration_tokens > 0 and self.calibration_chars > 0:
            return max(0.5, self.calibration_chars / self.calibration_tokens)
        return 4.0

    def update(self, records, elapsed, now_perf=None):
        now = float(elapsed)
        now_abs = float(now_perf) if is_number(now_perf) else None
        for record in records:
            ident = record.get('id')
            if not ident:
                continue
            chars = record.get('stream_char_total')
            chars = float(chars) if is_number(chars) else 0.0
            if chars > 0:
                self.seen_any = True
            previous = self.last_chars.get(ident, 0.0)
            delta_tokens = 0.0
            if chars > previous:
                delta = chars - previous
                delta_tokens = delta / self.chars_per_token()
                self.samples.append((now, delta_tokens, ident))
                self.estimated_by_request[ident] = (
                    self.estimated_by_request.get(ident, 0.0) + delta_tokens)
            self.last_chars[ident] = max(previous, chars)
            first = record.get('first_token_at')
            if is_number(first):
                state = self.streams.get(ident) or {}
                state['first'] = float(first)
                state['tokens'] = self.estimated_by_request.get(ident, 0.0)
                if now_abs is not None and delta_tokens > 0:
                    last_at = state.get('at')
                    state['at'] = now_abs
                    if is_number(last_at):
                        # Speedometer: instantaneous rate between two chunk
                        # arrivals, smoothed so the needle moves with the
                        # stream instead of waiting for the request to end.
                        gap = max(0.05, now_abs - float(last_at))
                        instant = delta_tokens / gap
                        ema = state.get('ema')
                        state['ema'] = (instant if not is_number(ema)
                                        else 0.6 * instant + 0.4 * float(ema))
                self.streams[ident] = state
            usage = normalize_usage(record.get('usage'))
            ended = record.get('ended_at_perf') is not None or (
                usage is not None and not record.get('_in_flight'))
            if not ended or ident in self.completed:
                continue
            output = float(usage.get('output_tokens') or 0.0) if usage else 0.0
            if output > 0:
                self.available = True
                generation = generation_seconds(record)
                if generation is None:
                    # Buffered/non-streaming response: discard the provisional
                    # chunks rather than inventing a 9000 token/s spike.
                    self.samples = collections.deque(
                        item for item in self.samples if item[2] != ident)
                    self.estimated_by_request[ident] = 0.0
                else:
                    estimate = self.estimated_by_request.get(ident, 0.0)
                    correction = output - estimate
                    if abs(correction) > 1e-9:
                        self.samples.append((now, correction, ident))
                    if chars > 0:
                        self.calibration_chars += chars
                        self.calibration_tokens += output
                    tps = output / generation
                    self.measured.append({'at': now, 'tps': tps,
                                          'output_tokens': output,
                                          'generation_seconds': generation})
                    self.peak = max(self.peak or 0.0, tps)
            self.completed.add(ident)
            self.streams.pop(ident, None)
        cutoff = now - max(self.window, 60.0)
        while self.samples and self.samples[0][0] < cutoff:
            self.samples.popleft()
        while self.measured and self.measured[0]['at'] < cutoff:
            self.measured.popleft()
        return None

    def snapshot(self, elapsed, active_model, now_perf=None):
        now = float(elapsed)
        now_abs = float(now_perf) if is_number(now_perf) else None
        recent = [tokens for at, tokens, _ident in self.samples
                  if at >= now - self.window]
        window_rate = max(0.0, sum(recent)) / self.window
        measured_recent = [row for row in self.measured
                           if row['at'] >= now - self.window]
        measured = None
        if measured_recent:
            seconds = sum(row['generation_seconds'] for row in measured_recent)
            tokens = sum(row['output_tokens'] for row in measured_recent)
            measured = (tokens / seconds) if seconds > 0 else None
        # Model output speed of the requests still generating: estimated
        # tokens produced so far divided by the time since *their* first
        # token.  Wall-clock gaps (tool runs, queueing) never enter this
        # number, which is the difference from ``window_rate`` throughput.
        live_rates = []
        if now_abs is not None:
            for state in self.streams.values():
                first = state.get('first')
                if not is_number(first):
                    continue
                span = now_abs - float(first)
                tokens = float(state.get('tokens') or 0.0)
                if span < 0.2 or tokens <= 0:
                    continue
                ema = state.get('ema')
                last_chunk = state.get('at')
                if (is_number(ema) and ema > 0 and is_number(last_chunk)
                        and now_abs - float(last_chunk) <= 5.0):
                    live_rates.append(float(ema))
                else:
                    # No chunk for a few seconds: fall back to the request
                    # average instead of an old instantaneous reading.
                    live_rates.append(tokens / span)
        live_rate = (sum(live_rates) / len(live_rates)) if live_rates else None
        estimated = False
        if active_model > 0 and live_rate is not None:
            current = live_rate
            estimated = True
            status = 'streaming'
        elif active_model > 0 and measured is not None:
            # A request is open but its first token has not arrived yet: hold
            # the last completed request's measured generation speed.
            current = measured
            status = 'waiting'
        elif measured is not None:
            current = measured
            status = 'measured'
        elif self.measured:
            current = 0.0
            status = 'idle'
        else:
            current = None
            status = 'unavailable'
        if current is not None:
            self.peak = max(self.peak or 0.0, current)
        return {
            'tokens_per_second': current,
            'measured': measured,
            'window_rate': window_rate,
            'throughput_tps': window_rate,
            'estimated': estimated,
            'status': status,
            'window_seconds': self.window,
            'peak': self.peak if current is not None or self.measured else None,
            'available': current is not None,
            'chars_per_token': round(self.chars_per_token(), 3),
            'in_flight': int(active_model),
            'basis': '模型输出速度 · 首 Token 之后 ÷ 本次生成时长',
            'source': ('本次请求流式增量估算（首 Token 之后）' if estimated else
                       '已完成请求实测（输出 Token ÷ 生成长度）' if current is not None else
                       '服务端未提供可用的流式时长'),
        }


# -------------------------------------------------------------------- run state
class RunMonitor:
    """One run's passive event state and metric computation."""

    def __init__(self, run, begin_perf, config=None, pricing=None, journal_path=None):
        self.run = run
        self.run_id = run.get('id')
        self.agent = run.get('agent')
        self.begin = float(begin_perf)
        self.config = config or copy.deepcopy(DEFAULT_CONFIG)
        self.cost_model = CostModel(pricing)
        self.tool = ToolLedger(self.config)
        self.health = HealthState(self.config)
        self.speed = SpeedWindow(self.config.get('speed_window_seconds', 20.0))
        self.journal = MonitorJournal(journal_path) if journal_path else None
        self.events = collections.deque(maxlen=400)
        self._seq = 0
        self._first_response = None
        self._first_model_token = None
        self._first_content = None
        self._first_thinking = None
        self._anomaly_keys = set()
        self._model_intervals = []
        self._published_model_waits = set()
        self._active_model = 0
        self._usage_by_id = {}
        self._tool_ids_by_request = {}
        self._finished = False
        self._last_summary = None
        self._speed_series = collections.deque(maxlen=1200)
        self._cost_series = collections.deque(maxlen=1200)
        self._monitor_cost_series = collections.deque(maxlen=80)
        self._cost_marks = collections.deque(maxlen=400)
        self._event('run_start', {'status': run.get('status')}, 0.0)

    # ------------------------------------------------------------------ events
    def _event(self, kind, fields=None, at=None):
        self._seq += 1
        offset = (float(at) - self.begin) if is_number(at) else 0.0
        event = {
            'event_id': f'{self.run_id}:{self._seq}',
            'run_id': self.run_id, 'agent_id': self.agent,
            'seq': self._seq, 'ts': wall_now(),
            't': round(max(0.0, offset), 3), 'type': kind,
        }
        if fields:
            event.update(fields)
        self.events.append(event)
        if self.journal is not None:
            self.journal.append(event)
        return event

    def note_model_request(self, at=None):
        """Journal a real relay request boundary; observation only."""
        self._event('model_request', {}, at)

    def note_model_response(self, at=None):
        """Journal a completed model response boundary."""
        self._event('model_response', {}, at)

    def timeline(self):
        return [dict(event) for event in self.events]

    def note_agent_event(self, event, at):
        try:
            kind, detail = classify_agent_event(self.agent, event)
        except Exception:
            return None
        if kind in ('assistant_text', 'tool_call', 'result', 'agent_end'):
            if self._first_response is None:
                self._first_response = {
                    'seconds': round(max(0.0, float(at) - self.begin), 3),
                    'kind': kind, 'detail': str(detail)[:80],
                }
                self._event('first_response', {'kind': kind,
                                               'detail': str(detail)[:80]}, at)
            if kind == 'result':
                self._event('agent_result', {}, at)
        elif kind == 'thinking' and self._first_thinking is None:
            self._first_thinking = round(max(0.0, float(at) - self.begin), 3)
        return None

    def sync_tools(self, observer, at):
        """Read the existing observation ledger; never mutate the agent."""
        if observer is None:
            return None
        try:
            calls = getattr(observer, 'calls', []) or []
        except Exception:
            return None
        for call in calls:
            ident = str(call.get('id'))
            if ident not in self.tool.by_id:
                fingerprint = f"{call.get('name')}::{call.get('args_hash')}"
                row = self.tool.start(ident, call.get('name'), fingerprint,
                                      float(at) - self.begin)
                if row is not None:
                    self._event('tool_start', {
                        'call_id': ident, 'name': row['name'],
                        'category': row['category'], 'repeat': row['repeat']}, at)
                    if row['repeat']:
                        self._note_anomaly(at, 'repeat_tool',
                                           f"{row['name']} · 重复操作", call_id=ident)
            finished = getattr(observer, 'has_result', lambda _x: False)(ident)
            if not finished:
                continue
            existing = self.tool.by_id.get(ident)
            if existing is None or existing['ended'] is not None:
                continue
            meta = None
            if hasattr(observer, 'result_meta'):
                try:
                    meta = observer.result_meta(ident)
                except Exception:
                    meta = None
            try:
                error = bool(observer.result_error(ident))
            except Exception:
                error = False
            row = self.tool.finish(ident, float(at) - self.begin, error, meta)
            if row is None:
                continue
            self._event('tool_end', {
                'call_id': ident, 'name': row['name'],
                'category': row['category'], 'status': row['status'],
                'duration': round(row['duration'] or 0.0, 3),
                'repeat': row['repeat'], 'no_effect': row['no_effect'],
                'timeout': row['timeout']}, at)
            if row['status'] == 'failed':
                self._note_anomaly(at, 'tool_error', row['name'], call_id=ident)
            if row['timeout']:
                self._note_anomaly(at, 'tool_timeout', row['name'], call_id=ident)
            if self.tool.progress(row):
                self.health.note_progress(float(at) - self.begin,
                                          f"工具 {row['name']} 成功")
                self._event('progress', {'name': row['name']}, at)
        return None

    def note_anomaly(self, kind, detail='', at=None):
        self._note_anomaly(at, kind, detail)

    def _note_anomaly(self, at, kind, detail='', call_id=None):
        key = (kind, call_id, int(float(at) * 10))
        if key in self._anomaly_keys:
            return None
        self._anomaly_keys.add(key)
        offset = (float(at) - self.begin) if is_number(at) else 0.0
        self.health.note_anomaly(offset, kind, detail)
        self._event('anomaly', {'kind': kind, 'detail': str(detail)[:180],
                                **({'call_id': call_id} if call_id else {})}, at)
        return None

    def note_interrupt(self, kind, at=None):
        offset = (float(at) - self.begin) if is_number(at) else 0.0
        self.health.note_interrupt(offset, kind)
        self._event('interrupt', {'kind': str(kind)[:80]}, at)

    # --------------------------------------------------------------- ingestion
    def _ingest(self, records, elapsed):
        records = [record for record in (records or []) if isinstance(record, dict)]
        default_model = ((self.run.get('model') or {}).get('request_model')
                         or (self.run.get('model') or {}).get('selected_model'))
        intervals = []
        active = 0
        for record in records:
            if (default_model and not record.get('request_model')
                    and not record.get('model') and not record.get('response_model')):
                record['request_model'] = default_model
            usage = normalize_usage(record.get('usage'))
            ident = record.get('id')
            if ident:
                self._usage_by_id[ident] = usage
            interval = _record_interval(
                {**record, '_in_flight': record.get('ended_at_perf') is None},
                self.begin, elapsed)
            if interval is not None:
                intervals.append(interval)
            if record.get('ended_at_perf') is None:
                active += 1
            first = record.get('first_token_at')
            if is_number(first):
                offset = max(0.0, float(first) - self.begin)
                if self._first_model_token is None or offset < self._first_model_token:
                    self._first_model_token = offset
            elif is_number(record.get('first_token_seconds_from_cli_start')):
                offset = max(0.0, float(record['first_token_seconds_from_cli_start']))
                if self._first_model_token is None or offset < self._first_model_token:
                    self._first_model_token = offset
            request_begin = record.get('begin_perf')
            wait = (float(first) - float(request_begin)
                    if is_number(first) and is_number(request_begin)
                    else record.get('first_token_seconds_from_request_start'))
            if (ident and ident not in self._published_model_waits
                    and record.get('response_streamed') is not False
                    and is_number(request_begin) and is_number(wait) and wait >= 0
                    and record.get('started_at')):
                self._published_model_waits.add(ident)
                self._event('model_wait', {'duration': round(wait, 3),
                                           'ts': record['started_at']},
                            request_begin)
            content = record.get('first_content_at')
            if is_number(content):
                content = max(0.0, float(content) - self.begin)
                if self._first_content is None or content < self._first_content:
                    self._first_content = content
            ids = record.get('tool_call_ids')
            if ident and isinstance(ids, list):
                self._tool_ids_by_request[ident] = [str(x) for x in ids]
            error = record.get('error')
            status = record.get('http_status')
            if error or (is_number(status) and status >= 400):
                self._note_anomaly(
                    self.begin + float(elapsed), 'model_error',
                    str(error or f'HTTP {status}')[:180])
        self._model_intervals = intervals
        self._active_model = active
        self.speed.update(records, elapsed, self.begin + float(elapsed))
        self.tool.refresh(elapsed)
        return None

    def _tokens(self, records):
        totals = {key: None for key in (
            'input', 'output', 'reasoning', 'cache_read', 'cache_write', 'total')}
        reports = 0
        complete = 0
        reasoning_available = False
        cache_available = False
        seen = set()
        for record in records:
            ident = record.get('id')
            if ident and ident in seen:
                continue
            if ident:
                seen.add(ident)
            usage = self._usage_by_id.get(ident) or normalize_usage(record.get('usage'))
            if usage is None:
                continue
            reports += 1
            complete += 1 if record.get('usage') else 0
            for key, source in (('input', 'input_tokens'), ('output', 'output_tokens'),
                                ('reasoning', 'reasoning_tokens'),
                                ('cache_read', 'cache_read_tokens'),
                                ('cache_write', 'cache_write_tokens'),
                                ('total', 'total_tokens')):
                value = usage.get(source)
                if not is_number(value):
                    continue
                totals[key] = value if totals[key] is None else totals[key] + value
                if key == 'reasoning':
                    reasoning_available = True
                if key in ('cache_read', 'cache_write'):
                    cache_available = True
        if totals['total'] is None and totals['input'] is not None and totals['output'] is not None:
            totals['total'] = totals['input'] + totals['output']
        invalid, invalid_estimated, basis = self._invalid_tokens(records)
        return {
            'input': totals['input'], 'output': totals['output'],
            'reasoning': totals['reasoning'],
            'cache_read': totals['cache_read'], 'cache_write': totals['cache_write'],
            'total': totals['total'], 'invalid': invalid,
            'invalid_estimated': invalid_estimated, 'invalid_basis': basis,
            'reports': reports, 'complete': bool(reports) and complete == reports,
            'usage_complete': bool(reports) and complete == reports,
            'reasoning_available': reasoning_available,
            'cache_available': cache_available,
            'source': 'upstream' if reports else 'none',
        }

    def _invalid_tokens(self, records):
        known = False
        value = 0.0
        for record in records:
            ident = record.get('id')
            ids = self._tool_ids_by_request.get(ident) or []
            if not ids:
                continue
            usage = self._usage_by_id.get(ident) or normalize_usage(record.get('usage'))
            output = usage.get('output_tokens') if usage else None
            if not is_number(output):
                continue
            matched = 0
            invalid = 0
            for call_id in dict.fromkeys(ids):
                call = self.tool.by_id.get(call_id)
                if call is None:
                    continue
                matched += 1
                if (call.get('status') == 'failed' or call.get('repeat')
                        or call.get('no_effect') is True or call.get('timeout')):
                    invalid += 1
            if matched:
                known = True
                value += float(output) * (invalid / matched)
        if not known:
            return None, False, '请求与工具调用无法关联，未生成无效 Token 数值'
        return round(value, 1), True, '按重复／失败／超时工具调用在所属请求输出中的占比估算'

    def _model_errors(self, records):
        errors = 0
        for record in records:
            if record.get('error') or (is_number(record.get('http_status'))
                                       and record.get('http_status') >= 400):
                errors += 1
        return errors

    def _provisional_cost(self, records):
        """Estimate only the in-flight request from real stream progress."""
        total = 0.0
        for record in records:
            if record.get('ended_at_perf') is not None:
                continue
            usage = normalize_usage(record.get('usage'))
            if usage is not None:
                continue
            chars = record.get('stream_char_total')
            if not is_number(chars) or chars <= 0:
                continue
            tokens = chars / self.speed.chars_per_token()
            fake = {'input_tokens': 0, 'output_tokens': tokens,
                    'reasoning_tokens': 0, 'cache_read_tokens': 0,
                    'cache_write_tokens': 0}
            amount = self.cost_model.configured_cost(
                record.get('request_model') or record.get('model'), fake)
            if amount is not None:
                total += amount
        return total

    def _observed_model_wait_intervals(self, records, elapsed):
        intervals = []
        for record in records:
            begin = record.get('begin_perf')
            if not is_number(begin) or record.get('response_streamed') is False:
                return None
            first = record.get('first_token_at')
            offset = record.get('first_token_seconds_from_request_start')
            if is_number(first):
                end = float(first) - self.begin
            elif is_number(offset):
                end = float(begin) - self.begin + float(offset)
            elif record.get('ended_at_perf') is None:
                end = elapsed  # observed open request: no first token yet
            else:
                return None  # buffered/completed request with unknown split
            intervals.append((float(begin) - self.begin, end))
        return intervals if intervals else None

    def _observed_model_wait(self, records, elapsed):
        intervals = self._observed_model_wait_intervals(records, elapsed)
        return union_seconds(intervals, 0.0, elapsed) if intervals else None

    def _reported_cost(self, records, elapsed):
        """Monitor-only USD ledger; no allowance, stream estimates or fake usage."""
        window = max(5.0, float(self.config.get('cost_window_seconds', 60.0)))
        total = recent = 0.0
        seen = recent_seen = estimate = recent_estimate = False
        for record in records:
            end = record.get('ended_at_perf')
            usage = normalize_usage(record.get('usage'))
            if not is_number(end) or usage is None:
                continue
            billing_record = ({**record, 'request_model': record['response_model']}
                              if record.get('response_model') else record)
            ledger = self.cost_model.breakdown(billing_record, usage)
            if is_number(ledger.get('direct')) and ledger.get('currency') == 'USD':
                amount, estimated = ledger['direct'], False
            elif (self.cost_model.currency == 'USD'
                  and is_number(ledger.get('configured'))):
                amount, estimated = ledger['configured'], True
            elif ledger.get('currency') == 'USD' and is_number(ledger.get('list_cost')):
                amount, estimated = ledger['list_cost'], True
            else:
                continue
            total += amount
            seen = True
            estimate |= estimated
            if end - self.begin >= elapsed - window:
                recent += amount
                recent_seen = True
                recent_estimate |= estimated
        return (
            {'amount': total, 'estimated': estimate, 'currency': 'USD',
             'label': '已报告用量估价' if estimate else '实际扣费'} if seen else None,
            {'usd_per_minute': recent / max(5.0, min(window, elapsed)) * 60.0
             if recent_seen else None, 'available': recent_seen,
             'estimated': recent_estimate, 'window_seconds': window,
             'source': '已报告用量估价' if recent_estimate else '实报扣费'},
        )

    # ------------------------------------------------------------------ sample
    def sample(self, records, now_perf, status=None, runner_active=True):
        elapsed = max(0.0, float(now_perf) - self.begin)
        self._ingest(records, elapsed)
        active_tools = sum(1 for call in self.tool.calls if call['ended'] is None)
        stalls_before = self.health.stalls
        recoveries_before = self.health.recoveries
        health = self.health.evaluate(elapsed, self._active_model, active_tools, self.tool)
        if self.health.stalls > stalls_before:
            self._event('stall', {'seconds': health.get('no_progress_seconds')},
                        now_perf)
        if self.health.recoveries > recoveries_before:
            progress_at = health.get('last_progress_seconds')
            self._event('recovery', {'seconds': progress_at},
                        self.begin + float(progress_at or 0.0))
        records = [record for record in (records or []) if isinstance(record, dict)]
        model_union = union_seconds(self._model_intervals, 0.0, elapsed)
        tool_intervals = self.tool.intervals(elapsed)
        tool_union = union_seconds(tool_intervals, 0.0, elapsed)
        observed_wait_intervals = self._observed_model_wait_intervals(records, elapsed)
        observed_model_wait = (union_seconds(observed_wait_intervals, 0.0, elapsed)
                               if observed_wait_intervals else None)
        observed_wait_tool_overlap = (
            round(intersect_seconds(observed_wait_intervals, tool_intervals, 0.0, elapsed), 3)
            if observed_wait_intervals and tool_intervals else None)
        tokens = self._tokens(records)
        provisional = self._provisional_cost(records)
        cost = self.cost_model.aggregate(
            records, self._usage_by_id, provisional=provisional)
        speed = self.speed.snapshot(elapsed, self._active_model, now_perf)
        cost_rate = self._cost_rate(records, elapsed, provisional)
        monitor_total, monitor_rate = self._reported_cost(records, elapsed)
        model_errors = self._model_errors(records)
        tool_snapshot = self.tool.snapshot(elapsed)
        execution_events = (sum(1 for record in records
                                if record.get('ended_at_perf') is not None)
                            + tool_snapshot['resolved'])
        error_events = model_errors + tool_snapshot['failed']
        health['resolved_errors'] = (self._model_errors([record for record in records
                                        if record.get('ended_at_perf') is not None])
                                     + tool_snapshot['failed'])
        health['errors'] = error_events
        health['execution_events'] = execution_events
        health['error_rate'] = ((error_events / execution_events * 100.0)
                                if execution_events else None)
        health['anomaly_records'] = list(self.health.recent_anomalies)
        if self._first_response is not None:
            first_response = dict(self._first_response)
        else:
            first_response = None
        self._speed_series.append((round(elapsed, 3),
                                   speed.get('tokens_per_second')))
        self._cost_series.append((round(elapsed, 3),
                                  (cost_rate or {}).get('usd_per_minute')))
        self._monitor_cost_series.append((round(elapsed, 3), monitor_rate['usd_per_minute']))
        summary = {
            'version': VERSION,
            'sampled_at': wall_now(),
            'run_id': self.run_id,
            'agent': self.agent,
            'agent_name': str((self.run.get('model') or {}).get('label') or self.agent),
            'model': ((self.run.get('model') or {}).get('request_model')
                      or (self.run.get('model') or {}).get('selected_model') or ''),
            'task': str(self.run.get('task_name') or '未命名任务'),
            'created_at': self.run.get('created_at'),
            'started_at': self.run.get('started_at'),
            'ended_at': self.run.get('ended_at'),
            'status': status or self.run.get('status'),
            'elapsed_seconds': round(elapsed, 3),
            'live': not self._finished,
            'runner_active': bool(runner_active),
            'first_response': first_response,
            'first_model_token': (round(self._first_model_token, 3)
                                  if self._first_model_token is not None else None),
            'first_content': (round(self._first_content, 3)
                               if self._first_content is not None else None),
            'time': {
                'elapsed_seconds': round(elapsed, 3),
                'observed_model_wait_seconds': observed_model_wait,
                'observed_wait_tool_overlap_seconds': observed_wait_tool_overlap,
                'model_wait_seconds': round(model_union, 3),
                'model_wait_ratio': (model_union / elapsed * 100.0
                                     if elapsed > 0 else None),
                'model_available': bool(self._model_intervals),
                'tool_seconds': round(tool_union, 3),
                'tool_ratio': (tool_union / elapsed * 100.0
                               if elapsed > 0 else None),
                'tool_available': bool(self.tool.calls),
                'overlap_seconds': round(max(0.0, model_union + tool_union - elapsed), 3),
            },
            'tokens': tokens,
            'speed': {**speed, 'series': list(self._speed_series)},
            'cost': {
                **cost,
                'usd_total': (cost.get('primary') or {}).get('amount')
                if (cost.get('primary') or {}).get('currency') == 'USD' else None,
                'rate': cost_rate,
                'series': list(self._cost_series),
                'monitor_total': monitor_total,
                'monitor_rate': monitor_rate,
                'monitor_series': list(self._monitor_cost_series),
            },
            'tools': tool_snapshot,
            'health': health,
            'availability': {
                'first_response': first_response is not None,
                'time': bool(self._model_intervals) and elapsed > 0,
                'tool_time': bool(self.tool.calls),
                'tokens': tokens.get('reports', 0) > 0,
                'speed': speed.get('available', False),
                'cost': (cost.get('primary') is not None),
                'tools': tool_snapshot['total'] > 0,
                'health': True,
            },
            'sources': [
                'native CLI events.jsonl',
                'local usage relay (server usage)',
                'persisted run requests',
                'tool observation ledger',
            ],
            'monitor_events_file': (str(self.journal.path)
                                    if self.journal is not None else ''),
            'monitor_dropped_events': (self.journal.dropped
                                       if self.journal is not None else 0),
        }
        self._last_summary = summary
        return summary

    def _cost_rate(self, records, elapsed, provisional):
        currency = self.cost_model.currency
        window = float(self.config.get('cost_window_seconds', 60.0))
        cutoff = elapsed - window
        total = 0.0
        seen = False
        estimated = bool(provisional)
        for record in records:
            if record.get('ended_at_perf') is None:
                continue
            end = float(record['ended_at_perf']) - self.begin
            if end < cutoff:
                continue
            usage = self._usage_by_id.get(record.get('id')) or normalize_usage(
                record.get('usage'))
            if usage is None:
                continue
            ledger = self.cost_model.breakdown(record, usage)
            primary = ledger.get('primary')
            if not primary:
                continue
            if str(primary.get('currency') or '').upper() != 'USD':
                continue
            seen = True
            total += float(primary.get('amount') or 0.0)
            estimated = estimated or bool(primary.get('estimated'))
        if provisional:
            total += float(provisional)
        if not seen and not provisional:
            return {'usd_per_minute': None, 'estimated': False,
                    'window_seconds': window, 'available': False,
                    'source': '暂无费用数据'}
        span = max(5.0, min(window, max(0.001, elapsed)))
        rate = total / span * 60.0
        return {'usd_per_minute': rate, 'estimated': estimated,
                'window_seconds': window, 'available': True,
                'source': ('含流式输出估算，请求结束后校正' if provisional else
                           '已完成请求费用 / 时间窗口'),
                'currency': currency}

    def finish(self, run, records, status, now_perf):
        self.run = run
        self._finished = True
        self._live = False
        elapsed = max(0.0, float(now_perf) - self.begin)
        run['elapsed_seconds'] = round(elapsed, 3)
        # Calls still open at process exit remain visible as interruptions.
        for call in self.tool.calls:
            if call['ended'] is None:
                call['status'] = 'interrupted'
                call['ended'] = elapsed
                call['duration'] = max(0.0, elapsed - call['started'])
        if status in ('cancelled', 'interrupted', 'timeout'):
            self.note_interrupt(status, now_perf)
        elif status == 'failed':
            self._note_anomaly(now_perf, 'run_failed',
                               str(run.get('error') or '运行失败')[:180])
        summary = self.sample(records, now_perf, status=status, runner_active=False)
        summary['live'] = False
        summary['ended'] = True
        summary['runner_active'] = False
        summary['status'] = status
        summary['ended_at'] = run.get('ended_at')
        summary['elapsed_seconds'] = run['elapsed_seconds']
        summary['time']['elapsed_seconds'] = run['elapsed_seconds']
        elsec = self.speed.snapshot(elapsed, 0)
        summary['speed'] = {**elsec, 'series': list(self._speed_series)}
        summary['events_file'] = str(self.journal.path) if self.journal else ''
        summary['monitor_dropped_events'] = self.journal.dropped if self.journal else 0
        summary['health']['final'] = True
        self._event('run_end', {'status': status,
                                'elapsed': round(elapsed, 3)}, now_perf)
        if self.journal is not None:
            self.journal.close()
        self._last_summary = summary
        return summary


# ------------------------------------------------------------- historical view
def _historical_tokens(run):
    metrics = run.get('metrics') or {}
    totals = {
        'input': metrics.get('input_tokens'),
        'output': metrics.get('output_tokens'),
        'reasoning': metrics.get('reasoning_tokens'),
        'cache_read': metrics.get('cache_read_tokens'),
        'cache_write': metrics.get('cache_write_tokens'),
        'total': metrics.get('total_tokens'),
    }
    reports = 1 if any(is_number(value) for value in totals.values()) else 0
    if totals['total'] is None and is_number(totals['input']) and is_number(totals['output']):
        totals['total'] = totals['input'] + totals['output']
    return {
        **totals, 'invalid': None, 'invalid_estimated': False,
        'invalid_basis': '历史记录没有请求与工具调用关联，未生成无效 Token 数值',
        'reports': reports, 'complete': bool(metrics.get('usage_complete')),
        'usage_complete': bool(metrics.get('usage_complete')),
        'reasoning_available': is_number(totals['reasoning']),
        'cache_available': (is_number(totals['cache_read'])
                            or is_number(totals['cache_write'])),
        'source': 'persisted metrics' if reports else 'none',
    }


def _historical_tools(run, config):
    ledger = ToolLedger(config)
    observations = run.get('observations') or {}
    calls = observations.get('calls') or []
    for index, call in enumerate(calls):
        ident = str(call.get('id') or f'call:{index}')
        at = float(index)
        ledger.start(ident, call.get('name'),
                     f"{call.get('name')}::{call.get('args_hash')}", at)
        result = call.get('result')
        if result is not None:
            meta = {key: result.get(key) for key in
                    ('result_chars', 'result_hash', 'result_empty')}
            ledger.finish(ident, at + 0.001,
                          bool(result.get('is_error')), meta)
    snapshot = ledger.snapshot(0, full=True)
    # Historical calls have no reliable wall-clock duration.
    snapshot['time_available'] = False
    snapshot['timeout_threshold_seconds'] = None
    snapshot['timeout_count'] = None
    snapshot['timeout_rate'] = None
    snapshot['timeout_known'] = 0
    return snapshot, ledger


def _historical_model_intervals(run):
    elapsed = run.get('elapsed_seconds')
    run_start = parse_time(run.get('started_at'))
    intervals = []
    if run_start is not None and is_number(elapsed):
        for record in run.get('requests') or []:
            started = parse_time(record.get('started_at'))
            duration = record.get('duration_seconds')
            if started is None or not is_number(duration):
                continue
            a = max(0.0, started - run_start)
            intervals.append((a, a + max(0.0, float(duration))))
    return intervals, elapsed


def summarize_run(run, data_dir=None, config=None, pricing=None):
    """Return a persisted summary, or derive the honest subset available."""
    if not isinstance(run, dict):
        return None
    stored = run.get('monitor')
    if isinstance(stored, dict) and stored.get('version') == VERSION:
        summary = copy.deepcopy(stored)
        summary['live'] = False
        summary['runner_active'] = False
        return summary
    config = config or copy.deepcopy(DEFAULT_CONFIG)
    elapsed = run.get('elapsed_seconds')
    if not is_number(elapsed):
        started, ended = parse_time(run.get('started_at')), parse_time(run.get('ended_at'))
        elapsed = max(0.0, ended - started) if started is not None and ended is not None else 0.0
    elapsed = float(elapsed or 0.0)
    intervals, _ = _historical_model_intervals(run)
    model_union = union_seconds(intervals, 0.0, elapsed)
    tools, ledger = _historical_tools(run, config)
    records = run.get('requests') or []
    fallback_model = ((run.get('model') or {}).get('request_model')
                      or (run.get('model') or {}).get('selected_model'))
    if fallback_model:
        for record in records:
            if not record.get('request_model') and not record.get('model'):
                record['request_model'] = fallback_model
    usage_by_id = {}
    for record in records:
        usage_by_id[record.get('id')] = normalize_usage(record.get('usage'))
    cost_model = CostModel(pricing)
    cost = cost_model.aggregate(records, usage_by_id)
    first_token = min((record.get('first_token_seconds_from_cli_start')
                       for record in records
                       if is_number(record.get('first_token_seconds_from_cli_start'))),
                      default=None)
    model_errors = sum(1 for record in records
                       if record.get('error') or (is_number(record.get('http_status'))
                                                  and record.get('http_status') >= 400))
    execution_events = sum(1 for record in records
                           if record.get('usage') is not None) + tools['resolved']
    errors = model_errors + tools['failed']
    status = run.get('status')
    interruptions = 1 if status in ('cancelled', 'interrupted') else 0
    anomalies = (1 if run.get('error') else 0) + model_errors + tools['failed']
    no_progress = None
    # Loop evidence is still meaningful when only hashes were persisted.
    window = max(4, int(config.get('loop_window_calls', 12)))
    calls = ledger.calls[-window:]
    counts = collections.Counter(call['fingerprint'] for call in calls)
    top = max(counts.values(), default=0)
    no_effect = sum(1 for call in calls if call.get('no_effect') is True)
    loop_state = ('high' if (top >= 5 and no_effect >= 3) else
                  'suspected' if (top >= 3 and no_effect >= 2) else 'normal')
    loop_reason = (f'历史记录中同一操作重复 {top} 次，其中 {no_effect} 次无有效结果'
                   if loop_state != 'normal' else '')
    health = {
        'no_progress_seconds': no_progress,
        'last_progress_seconds': None,
        'last_progress_reason': '',
        'stalled': None,
        'anomalies': anomalies,
        'errors': errors,
        'execution_events': execution_events,
        'error_rate': (errors / execution_events * 100.0
                       if execution_events else None),
        'loop_state': loop_state,
        'loop_reason': loop_reason,
        'loop_evidence': {'window_calls': len(calls), 'max_repeats': top,
                          'no_effect_calls': no_effect,
                          'seconds_since_progress': None},
        'stalls': None, 'recoveries': None,
        'interruptions': interruptions,
        'waiting': None, 'active_model_requests': 0, 'active_tools': 0,
        'historical': True,
    }
    tokens = _historical_tokens(run)
    model = run.get('model') or {}
    return {
        'version': VERSION, 'run_id': run.get('id'),
        'agent': run.get('agent'),
        'agent_name': str(model.get('label') or run.get('agent') or ''),
        'model': str(model.get('request_model') or model.get('selected_model') or ''),
        'task': str(run.get('task_name') or '未命名任务'),
        'created_at': run.get('created_at'), 'started_at': run.get('started_at'),
        'ended_at': run.get('ended_at'), 'status': status,
        'elapsed_seconds': round(elapsed, 3), 'live': False,
        'runner_active': False, 'historical': True,
        'first_response': None,
        'first_model_token': (round(float(first_token), 3)
                               if is_number(first_token) else None),
        'first_content': None,
        'time': {
            'elapsed_seconds': round(elapsed, 3),
            'model_wait_seconds': round(model_union, 3),
            'model_wait_ratio': (model_union / elapsed * 100.0 if elapsed else None),
            'model_available': bool(intervals),
            'tool_seconds': None, 'tool_ratio': None, 'tool_available': False,
            'overlap_seconds': None,
            'historical_note': '历史记录未保存工具起止时间；模型等待区间来自逐请求时间。',
        },
        'tokens': tokens,
        'speed': {'tokens_per_second': None, 'measured': None, 'estimated': False,
                  'status': 'historical', 'window_seconds': 20,
                  'peak': None, 'available': False, 'in_flight': 0,
                  'source': '历史记录未保存流式采样', 'series': []},
        'cost': {**cost, 'usd_total': ((cost.get('primary') or {}).get('amount')
                                        if (cost.get('primary') or {}).get('currency') == 'USD'
                                        else None),
                 'rate': {'usd_per_minute': None, 'estimated': False,
                          'available': False, 'window_seconds': 60,
                          'source': '历史记录无实时速率'},
                 'series': []},
        'tools': tools, 'health': health,
        'availability': {
            'first_response': False,
            'time': bool(intervals),
            'tool_time': False,
            'tokens': tokens['reports'] > 0,
            'speed': False,
            'cost': cost.get('primary') is not None,
            'tools': tools['total'] > 0,
            'health': True,
        },
        'sources': ['persisted run requests', 'persisted tool observations'],
        'monitor_events_file': '',
        'monitor_dropped_events': 0,
    }


# ------------------------------------------------------------------- service
class MonitorService:
    """Owns at most one live run and serves both live and historical summaries."""

    def __init__(self, store):
        self.store = store
        self.data_dir = Path(getattr(store, 'data', Path('.')))
        self.config = load_config(self.data_dir)
        self.pricing = load_pricing(self.data_dir)
        self.live = None
        self.lock = threading.RLock()
        self.collaboration = CollaborationMonitorExtension()

    @property
    def active(self):
        return self.live is not None

    def begin(self, run, begin_perf, journal_path=None):
        with self.lock:
            self.config = load_config(self.data_dir)
            self.pricing = load_pricing(self.data_dir)
            self.live = RunMonitor(run, begin_perf, config=self.config,
                                   pricing=self.pricing, journal_path=journal_path)
            return self.live

    def note_agent_event(self, event, at):
        with self.lock:
            if self.live is not None:
                self.live.note_agent_event(event, at)

    def note_model_request(self, at=None):
        with self.lock:
            if self.live is not None:
                self.live.note_model_request(at)

    def note_model_response(self, at=None):
        with self.lock:
            if self.live is not None:
                self.live.note_model_response(at)

    def timeline(self):
        with self.lock:
            if self.live is not None:
                return self.live.timeline()
            return []

    def sync_tools(self, observer, at):
        with self.lock:
            if self.live is not None:
                self.live.sync_tools(observer, at)

    def note_interrupt(self, kind, at=None):
        with self.lock:
            if self.live is not None:
                self.live.note_interrupt(kind, at)

    def note_anomaly(self, kind, detail='', at=None):
        with self.lock:
            if self.live is not None:
                self.live.note_anomaly(kind, detail, at)

    def sample(self, records, now_perf, status=None, runner_active=True):
        with self.lock:
            if self.live is None:
                return None
            return self.live.sample(records, now_perf, status=status,
                                    runner_active=runner_active)

    def finish(self, run, records, status, now_perf):
        with self.lock:
            if self.live is None:
                return summarize_run(run, self.data_dir, self.config, self.pricing)
            summary = self.live.finish(run, records, status, now_perf)
            self.live = None
            return summary

    def summary_for(self, run):
        if run is None:
            return None
        with self.lock:
            if self.live is not None and run.get('id') == self.live.run_id:
                return self.live.sample(
                    self._live_records(), time.perf_counter(),
                    status=run.get('status'), runner_active=True)
        return summarize_run(run, self.data_dir, self.config, self.pricing)

    def _live_records(self):
        # The runner passes records explicitly for live samples; this fallback
        # is used only by UI paths that do not own the relay.
        return []

    def empty_snapshot(self):
        return {
            'version': VERSION, 'run_id': None, 'live': False,
            'status': 'idle', 'runner_active': False,
            'task': '等待运行', 'agent': '', 'agent_name': '',
            'model': '', 'elapsed_seconds': 0.0,
            'first_response': None, 'first_model_token': None,
            'time': {'elapsed_seconds': 0.0, 'model_wait_seconds': None,
                     'model_wait_ratio': None, 'model_available': False,
                     'tool_seconds': None, 'tool_ratio': None,
                     'tool_available': False, 'overlap_seconds': None},
            'tokens': dict(EMPTY_TOKENS),
            'speed': {'tokens_per_second': None, 'measured': None,
                      'estimated': False, 'status': 'unavailable',
                      'window_seconds': 20, 'peak': None, 'available': False,
                      'in_flight': 0, 'source': '暂无数据', 'series': []},
            'cost': {'primary': None, 'usd_total': None,
                     'rate': {'usd_per_minute': None, 'available': False,
                              'estimated': False, 'window_seconds': 60,
                              'source': '暂无费用数据'},
                     'series': [], 'actual_available': False,
                     'allowance_available': False,
                     'estimated_available': False, 'currency': 'USD',
                     'source': 'not_reported'},
            'tools': {'total': 0, 'resolved': 0, 'in_flight': 0,
                      'success': 0, 'failed': 0, 'success_rate': None,
                      'failure_rate': None, 'repeat_count': 0,
                      'repeat_rate': None, 'no_effect_count': 0,
                      'no_effect_rate': None, 'no_effect_known': 0,
                      'no_effect_unknown': 0, 'timeout_count': 0,
                      'timeout_rate': None, 'timeout_known': 0,
                      'timeout_threshold_seconds': 120,
                      'by_category': [{'key': key, 'label': label,
                                       'count': 0, 'ratio': None}
                                      for key, label in (
                                          ('terminal', 'Terminal / CLI'),
                                          ('browser', 'Browser'), ('mcp', 'MCP'),
                                          ('filesystem', 'Filesystem'),
                                          ('github', 'GitHub'),
                                          ('other', '其他工具'))],
                      'calls': [], 'available': False},
            'health': {'no_progress_seconds': None, 'last_progress_seconds': None,
                       'last_progress_reason': '', 'stalled': None,
                       'anomalies': 0, 'errors': 0, 'execution_events': 0,
                       'error_rate': None, 'loop_state': 'normal',
                       'loop_reason': '', 'loop_evidence': {},
                       'stalls': 0, 'recoveries': 0, 'interruptions': 0,
                       'waiting': None, 'active_model_requests': 0,
                       'active_tools': 0, 'recent_anomalies': []},
            'availability': {key: False for key in (
                'first_response', 'time', 'tool_time', 'tokens', 'speed',
                'cost', 'tools', 'health')},
            'sources': [], 'monitor_events_file': '',
            'monitor_dropped_events': 0,
        }


class CollaborationMonitorExtension:
    """Reserved extension point.  Deliberately disabled in this version."""

    enabled = False
    version = 1

    def snapshot(self):
        return {
            'enabled': False,
            'reason': '多 Agent 协作监控尚未实现；接口与页面入口已保留。',
            'sessions': [],
            'metrics': [],
        }

    def on_event(self, event):
        # Future collaboration events can be routed here without changing the
        # single-agent monitor's event contract.
        return None


def restore_interrupted(store):
    """Mark an interrupted run and preserve a partial summary if available."""
    for run in store.list():
        if run.get('status') in ('queued', 'preparing', 'running', 'validating'):
            run.update(status='interrupted',
                       error='应用上次退出时运行尚未完成；未自动重跑。',
                       ended_at=wall_now())
            if isinstance(run.get('monitor'), dict):
                run['monitor']['status'] = 'interrupted'
                run['monitor']['live'] = False
            store.save(run)
