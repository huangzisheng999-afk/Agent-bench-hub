"""Text-free tool-call observations parsed from native CLI events.

Only call ids, tool names, an argument hash and success/error flags are kept.
Raw arguments, prompts, tool results and assistant text never enter the
observation record.  The module is pure: it performs no I/O, model calls,
network access or database access.
"""
from __future__ import annotations

import hashlib
import json


def canonical_hash(value):
    """Stable hash of a value; the value itself is discarded."""
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), default=str)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def result_meta(value):
    """Content-free evidence about a tool result.

    The Runtime Monitor needs to distinguish an empty result, an error and a
    repeated result with no state change.  It never needs the text itself, so
    only a length, an empty flag and a stable hash leave this module.
    """
    if value is None:
        return {'result_chars': 0, 'result_hash': canonical_hash(None),
                'result_empty': True}
    try:
        raw = json.dumps(value, sort_keys=True, ensure_ascii=False,
                         separators=(',', ':'), default=str)
    except (TypeError, ValueError):
        raw = str(value)
    empty = value in (None, '', [], {}) or raw in ('""', '[]', '{}', 'null')
    return {'result_chars': len(raw), 'result_hash': canonical_hash(raw),
            'result_empty': bool(empty)}


class ObservationCollector:
    """Deduplicate calls by native id and attach tool-result error flags."""

    def __init__(self, agent):
        self.agent = agent
        self.calls = []
        self._by_id = {}
        self._results = {}
        self._event_index = 0
        self._turns = 0

    def consume(self, event):
        if not isinstance(event, dict):
            return
        index = self._event_index
        self._event_index += 1
        typ = event.get('type')
        if self.agent == 'pi':
            self._consume_pi(typ, event, index)
        else:
            self._consume_nested(typ, event, index)

    def _consume_pi(self, typ, event, index):
        if typ == 'turn_start':
            self._turns += 1
            return
        if typ == 'tool_execution_start':
            ident = event.get('toolCallId') or f'event:{index}'
            self._add_call(ident, event.get('toolName'), event.get('args'), index)
            return
        if typ == 'tool_execution_end':
            ident = event.get('toolCallId')
            if ident:
                result = event.get('result', event.get('output'))
                self._results[str(ident)] = {
                    'is_error': event.get('isError') is True,
                    'event_index': index,
                    **result_meta(result),
                }
            return
        # message_end / message_start copies of the same toolCall are ignored
        # on purpose: tool_execution_start already counted that call id.

    def _consume_nested(self, typ, event, index):
        if typ == 'tool_use':
            ident = event.get('id') or event.get('toolCallId') or f'event:{index}'
            self._add_call(ident, event.get('name') or event.get('toolName'),
                           event.get('input', event.get('arguments')), index)
            return
        if typ not in ('assistant', 'user'):
            return
        message = event.get('message')
        if not isinstance(message, dict):
            return
        for part in message.get('content') or []:
            if not isinstance(part, dict):
                continue
            if typ == 'assistant' and part.get('type') in ('tool_use', 'toolCall'):
                ident = part.get('id') or part.get('toolCallId') or f'event:{index}:{len(self.calls)}'
                self._add_call(ident, part.get('name') or part.get('toolName'),
                               part.get('input', part.get('arguments')), index)
            elif typ == 'user' and part.get('type') in ('tool_result', 'toolResult'):
                ident = part.get('tool_use_id') or part.get('toolCallId')
                if ident:
                    result = part.get('content', part.get('result'))
                    self._results[str(ident)] = {
                        'is_error': part.get('is_error') is True or part.get('isError') is True,
                        'event_index': index,
                        **result_meta(result),
                    }

    def _add_call(self, ident, name, arguments, index):
        ident = str(ident)
        if ident in self._by_id:
            return
        call = {
            'id': ident,
            'name': str(name) if name else None,
            'args_hash': canonical_hash(arguments),
            'event_index': index,
        }
        self.calls.append(call)
        self._by_id[ident] = call

    @property
    def tool_call_count(self):
        return len(self.calls)

    @property
    def finished_ids(self):
        """Call ids that already received a native result event."""
        return set(self._results)

    def has_result(self, ident):
        return str(ident) in self._results

    def result_error(self, ident):
        result = self._results.get(str(ident))
        return result.get('is_error') if result else None

    def result_meta(self, ident):
        result = self._results.get(str(ident))
        return dict(result) if result else None

    @property
    def turn_count(self):
        # No turn_start event means unknown, not a fabricated zero.
        return self._turns if self.agent == 'pi' and self._turns else None

    @property
    def repeated_actions(self):
        counts = {}
        for call in self.calls:
            if call.get('name') and call.get('args_hash'):
                key = (call['name'], call['args_hash'])
                counts[key] = counts.get(key, 0) + 1
        return sum(value - 1 for value in counts.values() if value > 1)

    def snapshot(self):
        calls = []
        for call in self.calls:
            row = dict(call)
            row['result'] = dict(self._results.get(call['id'])) if call['id'] in self._results else None
            calls.append(row)
        return {
            'available': True,
            'source': 'native events.jsonl',
            'calls': calls,
            'tool_call_count': len(calls),
            'turn_start_count': self.turn_count,
            'repeated_actions': self.repeated_actions,
            'malformed_lines': 0,
        }
