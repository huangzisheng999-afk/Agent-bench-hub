"""Atomic, append-only report ledger. A pin is a link, never an update to evidence."""
from __future__ import annotations

from contextlib import contextmanager, closing
from datetime import datetime
import hmac
import json
import secrets
import sqlite3

import audit_risk as AR
import audit_sessions as AS
import audit_timeline as T
import fingerprint_analysis as A
import fingerprint_evidence as E
import fingerprint_merge as M
import fingerprint_plan as P
import fingerprint_report as R


def _ensure_schema(db):
    db.execute('CREATE TABLE IF NOT EXISTS scope_salt (id INTEGER PRIMARY KEY, value BLOB NOT NULL)')
    db.execute('''CREATE TABLE IF NOT EXISTS reports (
        id TEXT PRIMARY KEY, line TEXT NOT NULL, object TEXT NOT NULL, epoch INTEGER NOT NULL,
        summary TEXT NOT NULL, checkpoint TEXT NOT NULL, audit TEXT NOT NULL, compare TEXT NOT NULL,
        body TEXT NOT NULL, seal TEXT NOT NULL)''')
    db.execute('CREATE INDEX IF NOT EXISTS timeline ON reports(line)')
    db.execute('CREATE TABLE IF NOT EXISTS links (id TEXT, tier TEXT, at TEXT NOT NULL, PRIMARY KEY(id,tier))')
    db.execute('CREATE TABLE IF NOT EXISTS tokens (line TEXT, tag TEXT, PRIMARY KEY (line,tag))')
    db.execute('CREATE TABLE IF NOT EXISTS boundaries (id TEXT PRIMARY KEY, action TEXT, at TEXT)')
    db.execute('''CREATE TABLE IF NOT EXISTS integrity (
        area TEXT, key TEXT, mac TEXT NOT NULL, PRIMARY KEY(area,key))''')


def _salt(db):
    row=db.execute('SELECT value FROM scope_salt WHERE id=1').fetchone()
    if row:
        return row[0]
    db.execute('INSERT OR IGNORE INTO scope_salt VALUES (1,?)',(secrets.token_bytes(32),))
    return db.execute('SELECT value FROM scope_salt WHERE id=1').fetchone()[0]


@contextmanager
def transaction(owner,*,write=False):
    path=E.store_path(owner)
    path.parent.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(path,timeout=10)) as db,db:
        db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
        ready=db.execute(
            "SELECT count(*) FROM sqlite_master WHERE (type='table' AND name IN "
            "('scope_salt','reports','links','tokens','boundaries','integrity')) "
            "OR (type='index' AND name='timeline')").fetchone()[0]==7
        if not ready:
            _ensure_schema(db)
        yield db


def _line(ctx):
    return E.digest([ctx[k] for k in ('channelId','claimedModel','group','source')])


def _mac(db,salt,area,key,data,*,write=False):
    """Accidental corruption guard, not an external attestation or rollback protection."""
    mac=E.private_id(salt,'bench-index-v1',area,key,data)
    if write:
        db.execute('INSERT OR REPLACE INTO integrity VALUES (?,?,?)',(area,key,mac))
    else:
        stored=db.execute('SELECT mac FROM integrity WHERE area=? AND key=?',(area,key)).fetchone()
        if not stored or not hmac.compare_digest(stored[0],mac):
            raise ValueError('本地历史索引或快照关联损坏，请保留数据库并恢复完整备份')


def _controls(db,salt,rid,*,write=False):
    links=list(db.execute('SELECT tier,at FROM links WHERE id=? ORDER BY tier',(rid,)))
    boundary=db.execute('SELECT action,at FROM boundaries WHERE id=?',(rid,)).fetchone()
    _mac(db,salt,'controls',rid,[links,boundary],write=write)


def _token_index(db,salt,scope,*,write=False):
    tags=[r[0] for r in db.execute('SELECT tag FROM tokens WHERE line=? ORDER BY tag',(scope,))]
    if tags or write or db.execute("SELECT 1 FROM integrity WHERE area='tokens' AND key=?",(scope,)).fetchone():
        _mac(db,salt,'tokens',scope,tags,write=write)


def _check(db,salt,scope=None,*,collect=False):
    """Verify the exact materialized columns used for comparisons before trusting them.

    Reading an indexed timeline need not deserialize all historical evidence. The
    original full document is separately verified whenever opened, exported or pinned.
    """
    # Batch auxiliary index reads: keep the same per-document guard without
    # executing four individual SQL statements for every historical record.
    macs={(area,key):mac for area,key,mac in db.execute(
        "SELECT area,key,mac FROM integrity WHERE area IN ('projection','controls')")}
    links={}
    for rid,tier,at in db.execute('SELECT id,tier,at FROM links ORDER BY id,tier'):
        links.setdefault(rid,[]).append((tier,at))
    boundaries={rid:(action,at) for rid,action,at in db.execute('SELECT id,action,at FROM boundaries')}
    items=[] if collect else None
    for row in db.execute('SELECT id,line,object,epoch,summary,checkpoint,audit,compare,seal FROM reports ORDER BY rowid'):
        rid=row[0]
        row_links=links.pop(rid,[])
        row_boundary=boundaries.pop(rid,None)
        controls=[row_links,row_boundary]
        for area,data in (('projection',row),('controls',controls)):
            mac=macs.pop((area,rid),None)
            if not isinstance(mac,str) or not hmac.compare_digest(mac,E.private_id(salt,'bench-index-v1',area,rid,data)):
                raise ValueError('本地历史索引或快照关联损坏，请保留数据库并恢复完整备份')
        if collect:
            items.append((row[4],[tier for tier,_ in row_links],row_boundary is not None))
    if macs or boundaries or links:
        raise ValueError('本地历史索引条数不匹配，未自动迁移或接受旧记录')
    if scope:
        _token_index(db,salt,scope)
    return items


def preflight(owner,scope):
    with transaction(owner) as db:
        _check(db,_salt(db),scope)


def _get(db,rid,salt):
    row=db.execute('SELECT body,seal FROM reports WHERE id=?',(rid,)).fetchone()
    if not row:
        raise ValueError('未找到本机报告')
    doc=json.loads(row[0])
    sha=E.digest({k:v for k,v in doc.items() if k!='sha256'})
    if doc['sha256']!=sha or not hmac.compare_digest(row[1],E.private_id(salt,'report',rid,sha)):
        raise ValueError('本机报告摘要异常，禁止纳入检测')
    return doc


def load(owner,rid):
    with transaction(owner) as db:
        return _get(db,rid,_salt(db))


def _resolve_root_id(db,rid,salt):
    cur=rid
    for _ in range(8):
        doc=_get(db,cur,salt)
        if not M.is_supplement_doc(doc):
            return cur
        cur=doc['evidence']['plan']['parentId']
    raise ValueError('补测链路层级异常')


def resolve_root_id(owner,rid):
    with transaction(owner) as db:
        return _resolve_root_id(db,rid,_salt(db))


def _supplement_docs_for(db,root_id,salt):
    sup_ids=[]
    for bid,summary_s in db.execute('SELECT id,summary FROM reports ORDER BY rowid'):
        if bid==root_id:
            continue
        x=json.loads(summary_s)
        if x.get('parentId')==root_id and M.is_supplement_summary(x):
            sup_ids.append(bid)
    return [_get(db,bid,salt) for bid in sup_ids]


def _load_bundle(db,rid,salt):
    doc=_get(db,rid,salt)
    if M.is_supplement_doc(doc):
        return doc,[],doc
    sups=_supplement_docs_for(db,rid,salt)
    merged=M.merge_report(doc,sups) if sups else doc
    return doc,sups,merged


def load_bundle(owner,rid):
    with transaction(owner) as db:
        return _load_bundle(db,rid,_salt(db))


def merged_report(owner,rid):
    with transaction(owner) as db:
        return _load_bundle(db,rid,_salt(db))[2]


def _latest_root_id(db,line):
    for rid,summary_s in db.execute('SELECT id,summary FROM reports WHERE line=? ORDER BY rowid DESC',(line,)):
        if not M.is_supplement_summary(json.loads(summary_s)):
            return rid
    return None


def comparison(doc):
    e,r=doc['evidence'],doc['result']
    ctx=r['context']
    return dict(id=e['id'],channelId=ctx['channelId'],objectId=ctx['objectId'],model=ctx['claimedModel'],
        primary=r['identity']['primary'],tokenizer=r['tokenizer']['nearest'] if r['tokenizer']['stable'] else None,
        taskKey=R.task_key(e,ctx),tasks=R.comparable_tasks(e,'tasks'),tools=R.comparable_tasks(e,'tools'),
        taskComparable=not e['environment']['changed'] and not e['environment']['responseConflict'])


def _sample_keys(raw,ctx):
    attempts={a['attemptId']:a for a in raw['ledger']['entries']}
    keys=set()
    if ctx['source']=='http':
        for d in raw['numeric']['rows']:
            keys.update(A.duplicate_keys(d,attempts.get(d.get('attemptId'),{})))
        for a in attempts.values():
            if a.get('requestTag'):
                keys.add('reply:'+a['requestTag'])
        if raw.get('followup'):
            for d in raw['followup']['rows']:
                keys.update(A.duplicate_keys(d,{}))
    return keys


def already_seen(owner,raw,ctx):
    # Cost guard before an optional contrast. The store transaction repeats the
    # authoritative check, because another window could finish in the meantime.
    with transaction(owner) as db:
        _check(db,_salt(db),ctx['channelId'])
        return any(db.execute('SELECT 1 FROM tokens WHERE line=? AND tag=?',
                              (ctx['channelId'],k)).fetchone() for k in _sample_keys(raw,ctx))


def _prior(db,raw,ctx,salt):
    line=_line(ctx)
    keys=_sample_keys(raw,ctx)
    # Account and endpoint + source, not a mutable group or a user-selected model label.
    scope=ctx['channelId']
    seen=sorted(k for k in keys if db.execute('SELECT 1 FROM tokens WHERE line=? AND tag=?',(scope,k)).fetchone())
    db.executemany('INSERT OR IGNORE INTO tokens VALUES (?,?)',[(scope,k) for k in keys])
    rounds=[]
    timeline=[]
    offset=0
    prev=baseline=None
    now=datetime.fromisoformat(raw['at'])
    previous_obj=None
    rows_on_line=list(db.execute('''
        SELECT r.id,r.object,r.epoch,r.summary,r.checkpoint,r.audit,r.compare,
        EXISTS(SELECT 1 FROM links WHERE id=r.id AND tier='trusted'),
        (SELECT action FROM boundaries WHERE id=r.id)
        FROM reports r WHERE r.line=? ORDER BY r.rowid''',(line,)))
    root_rows=[]
    sup_by_root={}
    for row in rows_on_line:
        summary=json.loads(row[3])
        if M.is_supplement_summary(summary):
            sup_by_root.setdefault(summary['parentId'],[]).append(row[0])
        else:
            root_rows.append(row)
    had_sup_in_seg=False
    for rid,obj,epoch,summary_s,mark_s,aud_s,cmp_s,linked,boundary in root_rows:
        sup_ids=sup_by_root.get(rid)
        if sup_ids:
            root_doc=_get(db,rid,salt)
            sup_docs=[_get(db,sid,salt) for sid in sup_ids]
            merged_r=M.merge_report(root_doc,sup_docs)
            mark=merged_r['result']['checkpoint']
            aud=merged_r['result']['routing']['row']
            cmp=M.comparison_merged(merged_r)
        else:
            mark=json.loads(mark_s)
            aud=json.loads(aud_s)
            cmp=json.loads(cmp_s)
        # A→B→A does not re-open the old evidence stream.
        if rounds and (obj!=previous_obj or epoch!=offset):
            offset+=T.segment(rounds)[1]
            rounds=[]
            had_sup_in_seg=False
        previous_obj=obj
        if obj!=ctx['objectId']:
            prev=baseline=None
        if epoch>offset:
            offset=epoch
        rounds.append(aud)
        if sup_ids:
            had_sup_in_seg=True
        if had_sup_in_seg:
            seg,ep=T.segment(rounds)
            rk=AR.decide(seg,offset+ep)
            mark=dict(mark,risk=rk['level'],alarm=rk['alarm'])
        timeline.append(mark)
        if obj==ctx['objectId']:
            prev=cmp
            if linked and mark['risk']=='clear' and not mark['alarm'] and mark['identity']:
                baseline=prev
        if raw['plan']['parentId']==rid:
            prev=cmp
        if boundary:
            offset+=T.segment(rounds)[1]
            rounds=[]
            had_sup_in_seg=False
    if rounds and (previous_obj!=ctx['objectId'] or len(rounds)>=AS.MAX_ROUNDS or
            now-datetime.fromisoformat(rounds[0]['at'])>=AS.MAX_AGE or now<datetime.fromisoformat(rounds[-1]['at'])):
        offset+=T.segment(rounds)[1]
        rounds=[]
    if raw['plan']['parentId']:
        parent_id=raw['plan']['parentId']
        if raw['plan'].get('contrast'):
            if not db.execute('SELECT 1 FROM reports WHERE id=?',(parent_id,)).fetchone():
                raise ValueError('未找到关联原报告')
            if prev and prev['id']!=parent_id:
                prev=None
        elif not any(r[0]==parent_id for r in root_rows):
            raise ValueError('缺少同渠道父报告')
    return dict(seen=seen,rounds=rounds,timeline=timeline,previous=prev,baseline=baseline,offset=offset)


def store(owner,raw):
    ctx=A.observed_context(raw['plan'],raw['environment'])
    with transaction(owner,write=True) as db:
        salt=_salt(db)
        _check(db,salt,ctx['channelId'])
        raw['prior']=_prior(db,raw,ctx,salt)
        doc=R.build(raw)
        r=doc['result']
        seal=E.private_id(salt,'report',raw['id'],doc['sha256'])
        projection=(
            raw['id'],_line(ctx),ctx['objectId'],raw['prior']['offset'],E.canonical(R.index(doc)),
            E.canonical(r['checkpoint']),E.canonical(r['routing']['row']),E.canonical(comparison(doc)),
            seal)
        db.execute('INSERT INTO reports VALUES (?,?,?,?,?,?,?,?,?,?)',(*projection[:-1],E.canonical(doc),seal))
        _mac(db,salt,'projection',raw['id'],projection,write=True)
        _controls(db,salt,raw['id'],write=True)
        if ctx['source']=='http':
            _token_index(db,salt,ctx['channelId'],write=True)
    return doc


def pin(owner,p):
    with transaction(owner,write=True) as db:
        salt=_salt(db)
        root_doc,_,doc=_load_bundle(db,p.get('id'),salt)
        ctx=doc['result']['context']
        _check(db,salt,ctx['channelId'])
        if (p.get('objectId')!=ctx['objectId'] or p.get('channelId')!=ctx['channelId'] or
                p.get('model')!=ctx['claimedModel'] or p.get('group')!=ctx['group'] or
                p.get('sha256')!=doc['sha256'] or
                any(k in p and ctx.get(k)!=p[k] for k in ('channel','provider','client','mode','source',
                                      'protocol','deploymentId','accountId','endpointId','claimedModel')) or
                any(k in p for k in ('groupId','groupModelId','target','endpoint','apiKey'))):
            raise ValueError('快照只能关联原始环境、授权渠道和分组')
        tier=p.get('tier')
        if tier=='trusted':
            latest=_latest_root_id(db,_line(ctx))
            original=root_doc['evidence']['plan']
            if (not doc['result']['canSaveTrustedBaseline'] or latest!=p['id'] or
                    P.reference_hash(owner)!=original['reference'] or P.scorer_hash()!=original['scorer'] or
                    not P.knowledge_unchanged(owner,original) or
                    db.execute('SELECT 1 FROM boundaries WHERE id=?',(p['id'],)).fetchone()):
                raise ValueError('当前证据不可用作可信基线')
        elif tier!=doc['result']['snapshotTier']:
            raise ValueError('快照等级与来源不符')
        at=datetime.now().astimezone().isoformat()
        db.execute('INSERT OR IGNORE INTO links VALUES (?,?,?)',(p['id'],tier,at))
        _controls(db,salt,p['id'],write=True)
        return dict(ok=True,id=p['id'],tier=tier,sha256=doc['sha256'])


def archive(owner,p):
    """Stop a segment without deleting its measurements, alerts or replay guard."""
    with transaction(owner,write=True) as db:
        salt=_salt(db)
        doc=_get(db,p.get('id'),salt)
        ctx=doc['result']['context']
        _check(db,salt,ctx['channelId'])
        latest=_latest_root_id(db,_line(ctx))
        if p.get('objectId')!=ctx['objectId'] or latest!=p['id']:
            raise ValueError('只能归档当前渠道最后一轮所在分段')
        db.execute("INSERT OR IGNORE INTO boundaries VALUES (?,'archive',?)",(p['id'],datetime.now().astimezone().isoformat()))
        _controls(db,salt,p['id'],write=True)
        return dict(ok=True,archived=p['id'])


def history(owner,filters=None):
    f=filters or {}
    fields=('provider','channel','channelId','client','model','preset','status','source','mode','protocol',
            'demo','alarm','objectId','historicalAlarm','v2Alert','group','parentId')
    for key in ('alarm','v2Alert','historicalAlarm','review','demo'):
        if key in f and type(f[key]) is not bool:
            raise ValueError('请明确选择历史记录类型')
    if 'query' in f and not isinstance(f['query'],str):
        raise ValueError('历史搜索条件无效')
    allowed=set(fields)|{'from','to','quality','tier','limit','offset','review','query'}
    if set(f)-allowed:
        raise ValueError('未知历史筛选字段')
    start=f.get('offset',0)
    size=f.get('limit',100)
    if type(start) is not int or type(size) is not int or start<0 or not 1<=size<=500:
        raise ValueError('历史分页参数不符')
    for key in ('from','to'):
        if f.get(key):
            try:
                datetime.fromisoformat(f[key])
            except (TypeError,ValueError):
                raise ValueError('日期筛选条件无效') from None
    if f.get('from') and f.get('to') and f['from'][:10]>f['to'][:10]:
        return dict(total=0,items=[],offset=start,limit=size,warning='开始日期不能晚于结束日期')
    terms=[tok for tok in str(f.get('query') or '').casefold().split() if tok]
    result=[]
    include_batches='parentId' in f
    with transaction(owner) as db:
        salt=_salt(db)
        verified=_check(db,salt,collect=True)
        parsed=[(json.loads(summary),tiers,archived) for summary,tiers,archived in verified]
        sup_by_root={}
        if not include_batches:
            for item,_,_ in parsed:
                if M.is_supplement_summary(item):
                    sup_by_root.setdefault(item['parentId'],[]).append(item['id'])
        entries=[]
        for item,tiers,archived in reversed(parsed):
            if not include_batches:
                if M.is_supplement_summary(item):
                    continue
                sup_ids=sup_by_root.get(item['id'])
                if sup_ids:
                    root_doc=_get(db,item['id'],salt)
                    sup_docs=[_get(db,sid,salt) for sid in sup_ids]
                    x=M.index_merged(root_doc,sup_docs)
                else:
                    x=dict(item,supplementCount=0,mergedCount=0,contrastCount=0,
                           lastUpdatedAt=item.get('at'),hasHistoricalAnomaly=False)
            else:
                x=dict(item)
            x.update(tiers=tiers if tiers else ['record'],archived=archived)
            entries.append(x)
    for x in entries:
        if 'review' in f and bool(x.get('parentId'))!=f['review']:
            continue
        if any(k in f and f[k]!=x[k] for k in fields):
            continue
        if terms:
            hay=' '.join(str(x.get(k) or '') for k in ('model','primary','nearest','channel','provider','client','id','title')).casefold()
            if not all(tok in hay for tok in terms):
                continue
        if (f.get('quality') and f['quality'] not in x['quality'] or f.get('tier') and f['tier'] not in x['tiers']
            or f.get('from') and x['at']<f['from'] or f.get('to') and x['at'][:len(f['to'])]>f['to']):
            continue
        result.append(x)
    return dict(total=len(result),items=result[start:start+size],offset=start,limit=size)


def recipe(owner,rid):
    """Recover only non-secret fields. The provider vault is resolved at plan/run, not here."""
    doc=load(owner,resolve_root_id(owner,rid))
    p=doc['evidence']['plan']
    ctx=p['binding']
    if p['source'] not in ('http','loopback','simulation','cli'):
        raise ValueError('桌面端请从会话管理中继续原始材料')
    d=p['design']
    b=p['budget']
    params=dict(mode=p['mode'],model=p['model'],demo=p['source']=='simulation',preset=p['preset'],
        engine=p['engine'],versionRefill=bool(d['refill']),dynamic=p['dynamic'],retries=p['parts']['retry'],
        selectedProbes=d['media'],selectedPollution=d['contextProbes'],retentionDepth=d['depth'],
        samplesPerCell=d['samplesPerCell'],rounds=d['rounds'],reasoningMode=p['reasoningMode'],
        auditRate=p['rate'],auditTarget=p['target'],maxSeconds=b['seconds'],concurrency=b['concurrency'],
        **p['flags'],**p['options'])
    if d['numbers']:
        params['numericBudget']=d['numbers']
    if p['requestCeiling'] is not None:
        params['maxRequests']=p['requestCeiling']
    for k in ('maxInputTokens','maxOutputTokens','inputPrice','outputPrice','maxCost'):
        if b[k] is not None:
            params[k]=b[k]
    if p['mode']=='cli':
        params['cliAgent']=ctx['client']
    else:
        params['protocol']=p['protocol']
        params['providerId']=ctx['provider']
    salt=E.salt_for(owner)
    if ctx['group']!=E.private_id(salt,'group','',''):
        match=next(((g['id'],m['id']) for g in owner.list_groups(channel=ctx['channel'])
                    for m in g.get('models',[]) if E.private_id(salt,'group',g['id'],m['id'])==ctx['group']),None)
        if not match:
            raise ValueError('原分组已改变，不能将报告移至新分组')
        params.update(groupId=match[0],groupModelId=match[1])
    return dict(parameters=params,needsDeployment=ctx['deploymentId']!=E.private_id(salt,'environment','',()))


def increment(owner,payload):
    """Prepare a fresh, incremental authorization. Never sum two copies of the original evidence."""
    p=dict(payload)
    root_id=resolve_root_id(owner,p['parentId'])
    p['parentId']=root_id
    root_doc,_,merged=load_bundle(owner,root_id)
    old=root_doc['evidence']['plan']
    ctx=old['binding']
    result=merged['result']
    intent=p.get('intent')
    contrast=bool(p.get('allowContrast'))
    if 'd2' in old['design'] and intent!='repeat':
        raise ValueError('D2 仅支持重新执行完整方案，不自动改为其他检测。')
    # A direct retest must not silently shed limits just because the caller
    # omitted the UI recipe. Explicit changes are bound to a fresh plan/grant.
    if old['requestCeiling'] is not None:
        p.setdefault('maxRequests',old['requestCeiling'])
    for key in ('maxInputTokens','maxOutputTokens','inputPrice','outputPrice','maxCost'):
        if old['budget'][key] is not None:
            p.setdefault(key,old['budget'][key])
    p.setdefault('maxSeconds',old['budget']['seconds'])
    if intent=='repeat':
        p['_targets']=old['design']['slots']
        return p
    if intent not in ('missing','anomalies','version','routing'):
        raise ValueError('缺少复测用途')
    if intent in ('version','routing'):
        selected={'numbers'}
    else:
        selected=set(result[intent])
        if 'knowledge' in selected:
            selected.add('numbers')
    if not selected:
        raise ValueError('本轮没有对应的待复测项目')
    for key in P.FLAGS:
        p[key]=key in selected
    if 'numbers' in selected:
        grouped=old['design']['numbers']
        n=max(6,grouped) if intent=='routing' else 3 if grouped==3 and intent=='missing' else 6
        p.update(identity=True,routing=intent=='routing' or old['flags']['routing'],
                 engine='dubias',numericBudget=n)
    if 'distribution' in selected:
        p['samplesPerCell']=old['design']['samplesPerCell']
    p['_targets']={}
    value=None if intent=='missing' else False
    for key,cap in result['capabilities'].items():
        slots=[]
        if key in selected:
            slots=[[x['group'],x.get('item') or x.get('id')] for x in cap['items']
                   if x['passed'] is value or (key=='context' and intent=='missing' and cap.get('cacheMissing')
                   and x.get('id')=='c2_drift' and x.get('cacheStatus') not in ('hit','miss'))]
        p['_targets'][key]=slots
        selection={'media':'selectedProbes','context':'selectedPollution'}.get(key)
        if selection:
            p[selection]=list(dict.fromkeys(item for _,item in slots))
    if intent=='missing' and result['capabilities']['context'].get('cacheMissing'):
        p['deepCacheCheck']=True
    p.update(preset=old['preset'],rounds=old['design']['rounds'],dynamic=False)
    if not contrast:
        p.update(reasoningMode=ctx['reasoning'],retentionDepth=old['design']['depth'])
    else:
        p.setdefault('reasoningMode',ctx['reasoning'])
        p.setdefault('retentionDepth',old['design']['depth'])
    return p


def require_parent(owner,plan):
    doc=load(owner,plan['parentId'])
    old=doc['evidence']['plan']
    if plan.get('contrast') and M.is_supplement_intent(plan['intent']):
        if 'd2' in old['design']:
            raise ValueError('D2 仅支持重新执行完整方案，不自动改为其他检测。')
        return
    keys=('channelId','mode','client','provider','endpointId','accountId','claimedModel','group','source',
          'protocol','deploymentId','reasoning','reference','scorer')
    if any(old['binding'][k]!=plan['binding'][k] for k in keys):
        raise ValueError('复测对象或环境不符，请重新检测')
    if plan['intent']=='repeat' and (old['design']!=plan['design'] or old['flags']!=plan['flags']):
        raise ValueError('同题复测需使用原采样设计')
