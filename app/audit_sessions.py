"""Local-only V3 sessions. No import, enrolment or scheduled transport."""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager, closing
from datetime import datetime, timedelta
import hashlib
import hmac
import json
from pathlib import Path
import secrets
import sqlite3

import audit_risk as risk
import audit_timeline as timeline

MAX_ROUNDS = 120
MAX_AGE = timedelta(days=30)
SAMPLING = dict(length=[292, 332], temperature=1, maxTokens=8192, timeout=55,
                reasoning='protocol-default', languages=['zh', 'en'], parallel=3)


def canonical(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def path_for(owner):
    return getattr(owner, 'version_audit_path', Path(owner.runs_store_path).with_name('version-audit.sqlite3'))


@contextmanager
def transaction(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('CREATE TABLE IF NOT EXISTS meta(salt BLOB)')
        if not db.execute('SELECT 1 FROM meta').fetchone():
            db.execute('INSERT INTO meta VALUES(?)', (secrets.token_bytes(32),))
        db.execute('''CREATE TABLE IF NOT EXISTS sessions(
            sid TEXT PRIMARY KEY, scope TEXT, archived INTEGER, offset INTEGER, body TEXT)''')
        db.execute('CREATE UNIQUE INDEX IF NOT EXISTS active ON sessions(scope) WHERE archived=0')
        db.execute('CREATE TABLE IF NOT EXISTS seen(scope TEXT, token TEXT, sid TEXT, PRIMARY KEY(scope,token))')
        db.execute('CREATE TABLE IF NOT EXISTS spent(scope TEXT PRIMARY KEY, floor INTEGER NOT NULL)')
        yield db


def context_key(db, payload, run, environment):
    # Rotate the private scope when the provider account changes. Never persist
    # credentials, deployment labels, provider identifiers, URLs or this key in exports.
    salt = db.execute('SELECT salt FROM meta').fetchone()[0]
    context = {k: payload.get(k) for k in ('providerId','provider','endpoint','channel',
               'groupId','groupModelId','apiKey','auditDeployment','versionRefill','versionKnowledge')}
    context.update({k: run.get(k) for k in ('claimedModel','referenceDigest','scorerDigest','protocol')})
    context.update(env=environment, sampling=SAMPLING, version=risk.VERSION,
                   knowledge=run['audit'].get('knowledgeDigest'))
    return hmac.digest(salt, canonical(context).encode(), 'sha256').hex()


def tokens(run, requests):
    # Treat a repeated prefix or full answer as a duplicate even if requested
    # lengths differ. A single record can legitimately have identical digests.
    result = []
    for i, d in enumerate(run['challengeEvidence']):
        if d.get('scoredDigest'):
            group={'a:'+d['scoredDigest'],'a:'+d['sequenceDigest'],
                   'q:'+(requests.get(i) or run['id']+':'+str(i))}
            if d.get('prefixDigest'):
                group.add('a:'+d['prefixDigest'])
            result.append(group)
    return result


def complete(row, sets, seen):
    novel = 0
    for keys in sets:
        novel += int(not keys.intersection(seen))
        seen.update(keys)
    row['duplicates'] = len(sets)-novel
    row['independent'] = min(novel, row['valid'])
    if row['duplicates'] or row['independent'] != row['valid'] or not row['independent']:
        row.update(eligible=False, reason='重复回答、请求或缺测，本轮不混入历史统计')
        row['warnings'].append('重复或缺测')
    if row.get('diagnosticOnly'):
        # Keep a separate diagnostic counter for the legacy collection-progress
        # view. None of these positions belongs to the statistical denominator.
        row.update(observed=row['independent'],independent=0,eligible=False)
    return row


def build(sid, rows, goal, rate, offset, source):
    doc=dict(version=risk.VERSION, source=source, session=sid, rounds=rows, offset=offset,
             design=SAMPLING, **timeline.summarize(rows, goal, rate, offset))
    if any(r.get('diagnosticOnly') for r in rows):
        if not all(r.get('diagnosticOnly') and r.get('observed',-1) in range(r['valid']+1)
                   and not r['eligible'] and not r['independent'] and not r['identity'] for r in rows):
            raise ValueError('诊断位置不能混入统计段')
        observed=sum(r['observed'] for r in rows)
        # Backwards compatibility: total/remaining describe legacy collection
        # progress only. Do not assign coverage probabilities to those replies.
        doc.update(diagnosticOnly=True,total=observed,eligibleTotal=0)
        doc['coverage'].update(diagnosticOnly=True,remaining=max(0,goal-observed))
    return doc


def append(path, payload, run, row, sets, environment):
    goal, rate = risk.options(payload)
    if run.get('simulated') or run['sampling']['source'] != 'http':
        raise ValueError('模拟数据不能写入正式审计')
    with transaction(path) as db:
        scope = context_key(db, payload, run, environment)
        last = db.execute('SELECT sid,archived,offset,body FROM sessions WHERE scope=? ORDER BY rowid DESC LIMIT 1',
                          (scope,)).fetchone()
        sid, offset, rows = None, 0, []
        if last:
            old, archived, offset, body = last
            rows = json.loads(body)['rounds']
            now = datetime.fromisoformat(row['at'])
            age = now-datetime.fromisoformat(rows[0]['at'])
            if archived or len(rows) >= MAX_ROUNDS or age >= MAX_AGE or now < datetime.fromisoformat(rows[-1]['at']):
                offset += timeline.segment(rows)[1]
                db.execute('UPDATE sessions SET archived=1 WHERE sid=?', (old,))
                rows = []
            else:
                sid = old
        spent=db.execute('SELECT floor FROM spent WHERE scope=?',(scope,)).fetchone()
        if spent:
            offset=max(offset,spent[0])
        sid = sid or secrets.token_hex(10)
        keys = set().union(*sets)
        seen = {key for key in keys if db.execute('SELECT 1 FROM seen WHERE scope=? AND token=?',
                                                   (scope, key)).fetchone()}
        rows.append(complete(row, sets, seen))
        doc = build(sid, rows, goal, rate, offset, 'live')
        db.execute('''INSERT INTO sessions VALUES (?,?,0,?,?)
                   ON CONFLICT(sid) DO UPDATE SET body=excluded.body''', (sid, scope, offset, canonical(doc)))
        db.executemany('INSERT OR IGNORE INTO seen VALUES (?,?,?)', [(scope, k, sid) for k in keys])
        return doc


def manage(path, action, sid=''):
    if action not in ('list','view','export','archive','clear') or not isinstance(sid, str):
        raise ValueError('不支持该审计操作')
    if action == 'list' and not path.exists():
        return dict(sessions=[])
    with transaction(path) as db:
        if action == 'list':
            items = []
            for key, archived, body in db.execute('SELECT sid,archived,body FROM sessions ORDER BY rowid DESC'):
                doc = json.loads(body)
                items.append(dict(session=key, archived=bool(archived), at=doc['rounds'][-1]['at'],
                                  rounds=len(doc['rounds']), n=doc.get('eligibleTotal',doc['total']),
                                  diagnosticOnly=bool(doc.get('diagnosticOnly')),current=doc['trend']['current']))
            return dict(sessions=items)
        item = db.execute('SELECT body,scope,offset FROM sessions WHERE sid=?', (sid,)).fetchone()
        if not item:
            raise ValueError('审计会话不存在')
        if action == 'archive':
            db.execute('UPDATE sessions SET archived=1 WHERE sid=?', (sid,))
        elif action == 'clear':
            # Clearing the visible session must not re-admit its evidence, nor
            # reset multiplicity spending when the latest session disappears.
            spent=item[2]+timeline.segment(json.loads(item[0])['rounds'])[1]
            db.execute('''INSERT INTO spent VALUES(?,?) ON CONFLICT(scope)
                       DO UPDATE SET floor=max(floor,excluded.floor)''',(item[1],spent))
            db.execute("UPDATE seen SET sid='' WHERE sid=?", (sid,))
            db.execute('DELETE FROM sessions WHERE sid=?', (sid,))
        elif action == 'export':
            return dict(record=item[0], sha256=hashlib.sha256(item[0].encode()).hexdigest())
        else:
            return json.loads(item[0])
        return dict(ok=True)


def attach(owner, payload, run, persist):
    """Called after the original scorer has bound its reference and source digests."""
    goal, rate = risk.options(payload)
    verifier, batches, quality, metadata = run.pop('_auditInput')
    facts = risk.Reference(verifier).extract(run['versionReview'], batches, quality)
    requests = {i: x.get('request') for i,x in enumerate(metadata)}
    fps = sorted({x.get('deployment') for x in metadata if x.get('deployment')})
    wire = sorted({x.get('wire') for x in metadata if x.get('wire')})
    obs = run['audit']['observations']
    s = run['sampling']
    warnings = []
    if run['versionReview']['nameChanges']:
        warnings.append('响应标识不稳定')
    if len(fps) > 1 or len(wire) > 1:
        warnings.append('部署或模板发生变化')
        facts.update(eligible=False, reason='部署或协议不一致')
    failures = [o['status'] for o in obs if o['status'] != 'ok']
    if failures:
        warnings.append('请求异常：'+'、'.join(sorted(set(failures))))
    if facts['reason']:
        warnings.append(facts['reason'])
    row = dict(facts, at=datetime.now().astimezone().isoformat(timespec='seconds'),
               warnings=warnings, planned=s['numericBudget'], requested=s['numericRequests'],
               cap=run['audit']['limit'], attempts=len(obs), refills=s['refillUsed'],
               returned=sum(o['status'] in ('ok','truncated') and o['stage'].startswith('数值') for o in obs),
               valid=run['samplesValid'], inputTokens=sum(o['inputTokens'] for o in obs) if obs and all(o.get('inputTokens') is not None for o in obs) else None,
               outputTokens=sum(o['outputTokens'] for o in obs) if obs and all(o.get('outputTokens') is not None for o in obs) else None,
               elapsedMs=sum(o.get('elapsedMs') or 0 for o in obs))
    keys = tokens(run, requests)
    if persist and not run['simulated']:
        import fingerprint_evidence as E
        issue=E.collection_issue(run.get('collectionQuality') or {})
        if issue:
            row.update(diagnosticOnly=True,eligible=False,identity=None,reason=issue)
            warnings.append('来源待核；仅显示去重收集进度，统计有效位置为零')
        env=[fps,wire,'diagnostic'] if issue else [fps,wire]
        doc = append(path_for(owner), payload, run, row, keys, env)
    else:
        doc = build(None, [complete(row, keys, set())], goal, rate, 0,
                    'simulation' if run['simulated'] else 'transient')
    run['versionAudit'] = doc
    run['canSnapshot'] = run['canSnapshot'] and snapshot_safe(doc)


def snapshot_safe(doc):
    return (doc['risk']['level'] in ('clear','weak') and not doc['risk']['strong']
            and not (doc.get('alarmHistory') or {}).get('ever')
            and doc['trend']['pattern'] in ('stable','insufficient'))


def verify(doc):
    """Replay the redacted summary, not authenticity or the inaccessible raw answers."""
    rows, coverage = doc['rounds'], doc['coverage']
    if not 1 <= len(rows) <= MAX_ROUNDS or type(doc['offset']) is not int or doc['offset'] < 0:
        raise ValueError('审计分段不符')
    goal, rate = risk.options(dict(auditTarget=coverage['target'], auditRate=coverage['rate']))
    for r in rows:
        if r['eligible'] and (r.get('reason') or not r['primary'] or
                              (r['identity'] and r['identity'] != r['primary'])):
            raise ValueError('不可累计该轮版本证据')
        counts = Counter((s['winner'], s['strong']) for s in r['signals'])
        if (not 0 <= r['independent'] <= r['valid'] <= r['planned'] <= 600 or
                r['eligible'] and (r['duplicates'] or r['independent'] < 6 or not r['votes']
                                   or r['state'] in ('insufficient','outside')) or
                r['models'] < 2 or set(r['alternatives']) != {s['winner'] for s in r['signals']} or
                len(r['signals']) > r['valid']):
            raise ValueError('审计有效样本不符')
        for mid, a in r['alternatives'].items():
            ref = a['reference']
            if (mid == r['primary'] or not .01 <= ref['tailNoise'] <= ref['noise'] <= 1 or
                    any(s['extreme'] and not s['strong'] for s in r['signals']) or
                    a['strong'] != counts[mid, True] or
                    a['extreme'] != sum(s['extreme'] for s in r['signals'] if s['winner']==mid) or
                    a['weak'] != counts[mid, False]):
                raise ValueError('反向信号计数不符')
    replay=build(doc['session'], rows, goal, rate, doc['offset'], doc['source'])
    if 'alarmHistory' not in doc:  # pre-audit service projection
        replay.pop('alarmHistory')
    if 'periodicity' not in doc['trend']:  # legacy timeline without ordering hints
        replay['trend'].pop('periodicity')
    if replay != doc:
        raise ValueError('无法复核累计证据或时间趋势')
