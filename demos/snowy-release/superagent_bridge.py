"""Read-only, loopback-only Superagent management API adapter for Bench."""
from __future__ import annotations

from datetime import datetime, timezone
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import re
from threading import Lock
import time

DEFAULT_CONFIG = Path(os.environ.get('AGENT_BENCH_SUPERAGENT_CONFIG') or Path.home()/'.superagent/config.json')
MAX_BYTES = 16 * 1024 * 1024
PATHS = frozenset(('/health', '/state', '/agents', '/agents/connections'))


class BridgeError(Exception):
    def __init__(self, code):
        self.code = code


def text(value, limit=220):
    return value.strip()[:limit] if isinstance(value, str) else ''


def obj(value):
    return value if isinstance(value, dict) else {}


def rows(value):
    return (row for row in value if isinstance(row, dict)) if isinstance(value, list) else ()


def instant(value):
    try:
        dt = datetime.fromisoformat(text(value, 64))
        return dt.timestamp() if dt.tzinfo else 0
    except (ValueError, OSError, OverflowError):
        return 0


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def stage(ticket, assignment, stuck):
    # Mirrors standalone/src/core/stage.ts; stuck workers are surfaced separately.
    if ticket.get('ended'):
        end = obj(ticket['ended']).get('outcome')
        return 'ended', end if end in ('completed', 'merged', 'closed', 'dropped', 'stopped') else 'ended'
    if stuck:
        return 'attention', 'stuck'
    if ticket.get('delivery'):
        return 'attention', 'delivery'
    if ticket.get('attention'):
        return 'attention', 'answer'
    report = obj(assignment.get('report'))
    value = report.get('state')
    if value == 'ready':
        return 'attention', 'review'
    if value in ('blocked', 'failed') and not any(
        i.get('kind') == 'trigger' and i.get('human') is True and not i.get('context')
        and instant(i.get('at')) > instant(report.get('at'))
        for i in rows(ticket.get('inputs'))
    ):
        return 'attention', value
    if not assignment or assignment.get('state') == 'pending':
        return 'queued', 'queued'
    if value == 'waiting' or assignment.get('state') == 'ended':
        return 'idle', 'idle'
    if assignment.get('state') == 'running':
        return 'running', 'running'
    return 'unknown', 'unknown'


def project(health, state, agents, connections):
    """Keep credentials, prompts, arguments, paths and full source payloads server-side."""
    routes = {r.get('ticketId'): r.get('workerId') for r in rows(state.get('workerRoutes'))
              if isinstance(r.get('ticketId'), str)}
    stuck = {r.get('ticketId') for r in rows(state.get('stuckSessions'))
             if r.get('role') == 'worker' and isinstance(r.get('ticketId'), str)}
    progress = {}
    for event in rows(state.get('workerProgress')):
        ticket_id = text(event.get('ticketId'), 128)
        if ticket_id and instant(event.get('at')) >= instant(obj(progress.get(ticket_id)).get('at')):
            progress[ticket_id] = event
    workers = []
    active_routes = {}
    for row in rows(connections):
        key = text(row.get('id'), 80)
        if not key:
            continue
        ids = row.get('activeTicketIds')
        active_ids = {v for v in ids if isinstance(v, str)} if isinstance(ids, list) else None
        for tid in active_ids or ():
            active_routes[tid] = key
        workers.append({
            'id': key, 'label': text(row.get('label'), 80) or key,
            'kind': text(row.get('type'), 40),
            'effort': text(row.get('reasoningLevel'), 16) if row.get('reasoningLevel') in ('low','high','max') else '',
            'context': row.get('contextTokens') if type(row.get('contextTokens')) is int and row['contextTokens'] > 0 else None,
            'attached': row.get('attached') if isinstance(row.get('attached'), bool) else None,
            'active': len(active_ids) if active_ids is not None else None,
        })
    workers.sort(key=lambda w: (w['attached'] is not True, w['label'].casefold()))
    worker_labels = {w['id']: w['label'] for w in workers}
    master = obj(agents.get('routingMaster'))
    master_view = {
        'kind': text(master.get('type'), 50), 'model': text(master.get('model'), 80),
        'busy': master.get('busy') if isinstance(master.get('busy'), bool) else None,
    } if master else None

    counts = dict.fromkeys(('running', 'queued', 'attention', 'ended', 'idle', 'unknown'), 0)
    tickets = []
    for row in rows(state.get('tickets')):
        tid = text(row.get('id'), 128)
        if not tid:
            continue
        assignments = list(rows(row.get('assignments')))
        assignment = assignments[-1] if assignments else {}
        group, status = stage(row, assignment, tid in stuck)
        counts[group] += 1
        worker_id = text(active_routes.get(tid) or routes.get(tid), 80)
        # Historical work can predate route records. Do not assign a guessed worker.
        phases = []
        event = progress.get(tid, {})
        if not assignments or instant(event.get('at')) >= instant(assignment.get('startedAt') or assignment.get('createdAt')):
            if group in ('running', 'idle'):
                phase = text(event.get('phase'), 80)
                if phase:
                    phases.append({'kind': 'progress', 'label': phase, 'at': text(event.get('at'), 64), 'text': ''})
        for a in assignments[-8:]:
            if a.get('startedAt'):
                phases.append({'kind': 'started', 'at': text(a.get('startedAt'), 64), 'text': ''})
            report = obj(a.get('report'))
            if report.get('at'):
                phases.append({'kind': 'report', 'at': text(report['at'], 64), 'text': text(report.get('summary'), 600)})
        ended = obj(row.get('ended'))
        if ended.get('at'):
            phases.append({'kind': 'ended', 'at': text(ended['at'], 64), 'text': ''})
        elif group == 'attention' and status == 'answer':
            phases.append({'kind': 'attention', 'at': text(row.get('updatedAt'), 64), 'text': text(obj(row.get('attention')).get('question'), 600)})
        phases.sort(key=lambda e: instant(e['at']), reverse=True)
        sources = dict.fromkeys(s for channel in rows(row.get('channels')) if (s := text(channel.get('source'), 32)))
        tickets.append({
            'id': tid, 'title': text(row.get('title')) or '未命名工单', 'group': group, 'status': status,
            'worker': worker_labels.get(worker_id, worker_id), 'sources': list(sources)[:3],
            'updated': text(row.get('updatedAt'), 64), 'created': text(row.get('createdAt'), 64),
            'events': phases[:6],
        })
    tickets.sort(key=lambda t: (instant(t['updated']), t['id']), reverse=True)
    total = len(tickets)
    # Include active work first when the history exceeds the read-only page budget.
    if total > 300:
        open_rows = [t for t in tickets if t['group'] != 'ended']
        past = [t for t in tickets if t['group'] == 'ended']
        tickets = sorted((open_rows + past)[:300], key=lambda t: (instant(t['updated']), t['id']), reverse=True)
    attention = obj(health.get('attention'))
    warnings = attention.get('securityWarnings')
    return {'at': stamp(), 'counts': counts, 'total': total, 'tickets': tickets,
            'workers': workers, 'master': master_view, 'paused': bool(health.get('paused')),
            'healthy': health.get('healthy'), 'warningCount': warnings if type(warnings) is int else None}


def _get(port, path, token=None):
    if path not in PATHS:
        raise ValueError('unsupported management endpoint')
    headers = {'Accept': 'application/json'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    # HTTPConnection uses no system proxy and never follows redirects.
    conn = HTTPConnection('127.0.0.1', port, timeout=1.5)
    try:
        conn.request('GET', path, headers=headers)
        with conn.getresponse() as response:
            if response.status in (401, 403):
                raise BridgeError('auth')
            if response.status != 200 or response.headers.get_content_type() != 'application/json':
                raise BridgeError('incompatible')
            raw = response.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise BridgeError('oversize')
            try:
                return json.loads(raw)
            except (ValueError, UnicodeError, RecursionError):
                raise BridgeError('incompatible') from None
    except (ConnectionRefusedError, ConnectionResetError, TimeoutError, HTTPException, OSError):
        raise BridgeError('offline') from None
    finally:
        conn.close()


def _token(env_key, dpapi_file):
    token = os.getenv(env_key)
    if not token:
        try:
            import win32crypt
            raw = bytes.fromhex(dpapi_file.read_text(encoding='utf-8-sig').strip())
            token = win32crypt.CryptUnprotectData(raw, None, None, None, 0)[1].decode('utf-16-le')
        except Exception:
            raise BridgeError('auth') from None
    if not re.fullmatch(r'[\x21-\x7e]{1,4096}', token):
        raise BridgeError('auth')
    return token


class SuperagentBridge:
    def __init__(self, config: Path):
        self.config = config
        self._lock = Lock()
        self._last = 0.0
        self._result = None
        self._last_good = None
        self._endpoint = None

    def _read(self):
        try:
            config = json.loads(self.config.read_text(encoding='utf-8-sig'))
            server = config['server']
            port, key, state_dir = server['port'], server['tokenEnv'], config['stateDir']
            if type(port) is not int or not 0 < port <= 65535 or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', key):
                raise ValueError()
            if not isinstance(state_dir, str) or not state_dir.strip():
                raise ValueError()
            dpapi = (self.config.parent / state_dir / 'management-token.dpapi').resolve()
        except (OSError, ValueError, TypeError, KeyError, RuntimeError):
            raise BridgeError('config') from None

        endpoint = (port, key, dpapi)
        if endpoint != self._endpoint:
            self._last_good = None
            self._endpoint = endpoint
        health = _get(port, '/health')
        if not isinstance(health, dict) or not all(type(health.get(k)) is bool for k in ('ok', 'healthy', 'paused')):
            raise BridgeError('incompatible')
        token = _token(key, dpapi)
        agents = _get(port, '/agents', token)
        connections = _get(port, '/agents/connections', token)
        if not isinstance(agents, dict) or not isinstance(connections, list):
            raise BridgeError('incompatible')
        # /state also contains unrelated history. A failed ticket read must
        # not turn a verified worker roster into an empty or disconnected team.
        try:
            state = _get(port, '/state', token)
            if not isinstance(state, dict) or not isinstance(state.get('tickets'), list):
                raise BridgeError('incompatible')
        except BridgeError as exc:
            if exc.code not in ('offline', 'oversize', 'incompatible'):
                raise
            data = project(health, {}, agents, connections)
            data.update(ticketError=exc.code, total=None, counts=dict.fromkeys(data['counts']))
            return data
        return project(health, state, agents, connections)

    def snapshot(self):
        with self._lock:
            if self._result is not None and time.monotonic() - self._last < 3:
                return self._result
            try:
                self._last_good = self._read()
                self._result = {'mode': 'live', 'connection': 'connected', 'data': self._last_good}
            except BridgeError as exc:
                if exc.code not in ('offline', 'oversize'):
                    self._last_good = None
                self._result = {'mode': 'live', 'connection': exc.code, 'data': self._last_good}
            self._last = time.monotonic()
            return self._result


def demo_snapshot(case='normal'):
    """Synthetic data only; no service, filesystem state, or credentials."""
    now = '2026-11-30T03:42:18Z'
    profiles = [
        {'id': 'pi', 'label': 'Pi', 'type': 'pi', 'attached': True, 'activeTicketIds': ['demo-01']},
        {'id': 'qoder', 'label': 'Qoder', 'type': 'qoder', 'attached': True, 'activeTicketIds': []},
        {'id': 'workbuddy', 'label': 'WorkBuddy 国内版', 'type': 'workbuddy', 'attached': True, 'activeTicketIds': []},
    ]
    for profile in profiles:
        profile.update(reasoningLevel='high', contextTokens=128000)
    specs = [
        ('整理项目运行日志与异常摘要', 'running', 'pi', 'manual'),
        ('验证 Windows 桌面版启动流程', 'pending', 'qoder', 'manual'),
        ('汇总本周工作端验收结果', 'blocked', 'workbuddy', 'wechat'),
        ('整理 API 文档与变更说明', 'completed', 'pi', 'manual'),
        ('复核工单状态映射', 'waiting', 'qoder', 'manual'),
        ('验证样例输出的目录结构', 'completed', 'qoder', 'wechat'),
    ]
    tickets, routes = [], []
    for idx, (title, status, worker, source) in enumerate(specs, 1):
        tid = f'demo-{idx:02}'
        updated = f'2026-11-30T03:{42 - idx * 2:02}:18Z'
        created = f'2026-11-30T03:{41 - idx * 2:02}:02Z'
        a = {'state': 'pending' if status == 'pending' else 'running', 'createdAt': created}
        if status != 'pending':
            a['startedAt'] = created
        if status == 'blocked':
            a['report'] = {'at': updated, 'state': 'blocked', 'summary': '验收范围需要确认：是否将尚未配置的工作端纳入本次复核？'}
        if status == 'waiting':
            a['report'] = {'at': updated, 'state': 'waiting', 'summary': '已提交映射清单，等待下一轮输入。'}
        ticket = dict(id=tid, title=title, updatedAt=updated, createdAt=created, assignments=[a], channels=[{'source': source}])
        if status == 'completed':
            ticket['ended'] = {'outcome': 'completed', 'at': updated}
            a['report'] = {'at': updated, 'state': 'ready', 'summary': '已完成复核并提交简要结果。'}
        tickets.append(ticket)
        routes.append({'ticketId': tid, 'workerId': worker})
    if case == 'offline':
        return {'mode': 'demo', 'connection': 'offline', 'data': None}
    health = {'healthy': True, 'paused': False, 'attention': {'securityWarnings': 0}}
    agents = {'routingMaster': {'type': 'codex', 'model': None, 'busy': False}}
    state = {'tickets': tickets if case != 'empty' else [], 'workerRoutes': routes,
             'workerProgress': [{'ticketId': 'demo-01', 'phase': 'tool_started', 'at': now}]}
    if case == 'empty':
        profiles[0]['activeTicketIds'] = []
    data = project(health, state, agents, profiles)
    if case == 'partial':
        data.update(ticketError='oversize', tickets=[], total=None, counts=dict.fromkeys(data['counts']))
    data['at'] = now
    return {'mode': 'demo', 'connection': 'connected', 'data': data}

