"""Provenance, admission and privacy rules shared by all fingerprint entry points.

Only machine observations enter this module. In particular a candidate name or
a user's expected model is never an input to numeric quality or the ranker.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from functools import lru_cache
import hashlib
import hmac
import json
from pathlib import Path
import re
import secrets
import sqlite3
from contextlib import closing
from urllib.parse import urlsplit, urlunsplit

SCHEMA = 'bench-evidence-1'
SOURCES = ('http', 'loopback', 'cli', 'manual', 'journal', 'mcp', 'simulation', 'replay')
PRIVATE = re.compile(r'(?i)sk[-_][\w.-]{5,}|bearer\s|://|[a-z]:[\\/]|^[/~\\]|[\x00-\x1f]|[?=&@]|(?:^|/)\.\.(?:/|$)')
USES = ('canRank', 'canSupportIdentity', 'canSupportVersion', 'canAuditRouting',
        'canCompareHistory', 'canSaveTrustedBaseline')


def canonical(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def sha(text):
    return hashlib.sha256(text.encode('utf-8', errors='replace')).hexdigest()


def digest(obj):
    return sha(canonical(obj))


def public_name(value, *secrets_to_hide, default=''):
    name = str(value or '').strip()
    if (not name or PRIVATE.search(name) or len(name) > 160 or any(c in name for c in '<>[]{}') or '\\' in name
            or re.search(r'(?i)\b(?:token|secret|password|api[-_]?key)\s*[:=]|[a-z0-9_]{48,}',name)
            or any(k and str(k).casefold() in name.casefold() for k in secrets_to_hide)):
        return default
    return name


# Legacy projections can include selected metadata strings embedded in summaries.
# The primary workbench never projects these fields in the first place.
PRIVATE_TEXT=re.compile(
    r"(?i)://|(?:^|[\s'\"(])(?:[a-z]:[\\/]|[/\\]{2}|/(?:home|users|mnt|var|tmp)/)"
    r"|(?:^|\W)(?:oc_)?sk[-_][\w.-]{5,}|bearer\s|(?:api[-_]?key|authorization|password|secret)\s*[:=]"
    r"|mcp__[\w-]+|[\w.+-]+@[\w.-]+\.[a-z]{2,}")


def scrub_export(value):
    """Last defense for old free-form fields, never copy a private string as a label."""
    if isinstance(value,str):
        return '已隐藏' if PRIVATE_TEXT.search(value) else value
    if isinstance(value,dict):
        return {k:scrub_export(x) for k,x in value.items() if not PRIVATE_TEXT.search(str(k))}
    if isinstance(value,(list,tuple)):
        return [scrub_export(x) for x in value]
    return value


def same_model(left, right):
    """Only ignore a single optional namespace; do NOT compare tags alone."""
    a, b = [str(x or '').strip().casefold() for x in (left, right)]
    if not a or not b:
        return False
    if a == b:
        return True
    if a.count('/')+b.count('/')>1:
        return False
    return a.rsplit('/', 1)[-1] == b.rsplit('/', 1)[-1]


# Family metadata for all 89 identities inside shared_detector.bin
FAMILY_RULES: tuple[tuple[str, str, str], ...] = (
    ('deepseek', 'deepseek', 'DeepSeek'),
    ('gpt-', 'openai', 'OpenAI'),
    ('claude', 'anthropic', 'Anthropic'),
    ('gemini', 'google', 'Google'),
    ('qwen', 'qwen', 'Alibaba Qwen'),
    ('glm', 'zhipu', 'Zhipu AI (Z.ai)'),
    ('kimi', 'moonshot', 'Moonshot AI'),
    ('mistral', 'mistral', 'Mistral AI'),
    ('minimax', 'minimax', 'MiniMax'),
    ('grok', 'xai', 'xAI'),
    ('seed', 'bytedance', 'ByteDance Seed'),
    ('hy', 'tencent', 'Tencent Hunyuan'),
    ('step', 'stepfun', 'StepFun'),
    ('mimo', 'xiaomi', 'Xiaomi MiMo'),
    ('muse', 'meta', 'Meta Muse'),
    ('ergo', 'amazon', 'Amazon'),
    ('swe-', 'cognition', 'Cognition SWE'),
)

# A reference can also have the name of an unpinned service SKU. Matching the
# spelling is not evidence that the endpoint has been frozen to that release.
# DeepSeek migration notes (pricing page, 2026-12-26); no mapping to a winner.
UNPINNED_IDS=frozenset(('deepseek-flash','deepseek-v4-flash','deepseek-v4-flash-vision-exp',
                       'deepseek-v4.1-flash','deepseek-v4-pro'))


def exact_claim(model, ref):
    if not same_model(model, ref):
        return False
    raw = str(model).strip().lower()
    if raw.rsplit('/',1)[-1] in UNPINNED_IDS or re.search(r'[-:](?:latest|default|current|rolling|auto)$', raw):
        return False
    if '/' in raw and '/' not in ref:
        family=next((key for prefix,key,_ in FAMILY_RULES if str(ref).lower().startswith(prefix)),'other')
        aliases = {'openai': ('openai',), 'google': ('google', 'gemini'), 'zhipu': ('zai', 'z-ai', 'zhipu'),
                   'moonshot': ('moonshot', 'moonshotai'), 'qwen': ('alibaba', 'qwen')}
        return raw.rsplit('/', 1)[0] in aliases.get(family, (family,))
    return True


def store_path(owner):
    return Path(getattr(owner, 'version_audit_path', owner.runs_store_path)).with_name('service-audit.sqlite3')


def salt_for(owner):
    """Unexported, installation-local salt. No credentials in the scope database."""
    path = store_path(owner)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.execute('CREATE TABLE IF NOT EXISTS scope_salt (id INTEGER PRIMARY KEY, value BLOB NOT NULL)')
        row=db.execute('SELECT value FROM scope_salt WHERE id=1').fetchone()
        if row:
            return row[0]
        db.execute('INSERT OR IGNORE INTO scope_salt VALUES (1,?)', (secrets.token_bytes(32),))
        return db.execute('SELECT value FROM scope_salt WHERE id=1').fetchone()[0]


def private_id(salt, *values):
    return hmac.digest(salt, canonical(values).encode(), 'sha256').hex()


def canonical_url(value):
    """Same API base and full resource can be compared; never collapse tenant paths."""
    parts = urlsplit(str(value or '').strip())
    path = re.sub(r'/(?:chat/completions|responses|messages)/?$', '', parts.path.rstrip('/'))
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, parts.query, ''))


@dataclass(frozen=True, slots=True)
class Context:
    channel: str
    mode: str
    client: str
    provider: str
    endpointId: str
    accountId: str
    claimedModel: str
    model: str
    alias: str
    protocol: str
    deploymentId: str
    samplingDesign: str
    reasoning: str
    contextMode: str
    reference: str
    scorer: str
    group: str
    source: str
    channelId: str
    objectId: str

    def export(self):
        return asdict(self)


def context(owner, payload, *, source, claim, ref, protocol, reference, scorer, design,
            deployment=(), salt=None):
    if source not in SOURCES:
        raise ValueError('不支持的证据来源')
    mode = str(payload.get('mode') or 'http').strip().lower()
    key = str(payload.get('apiKey') or '').strip()
    salt = salt if salt is not None else salt_for(owner)
    client = '' if mode=='http' else str(payload.get('client') or payload.get('cliAgent') or
                                         ('antigravity' if mode=='desktop' else 'codex'))
    provider = str(payload.get('providerId') or payload.get('provider') or 'go') if mode=='http' else ''
    channel = owner.resolve_payload_channel(payload)
    endpoint = canonical_url(payload.get('endpoint')) if mode == 'http' else ''
    alias = 'unlisted' if not ref else 'exact' if exact_claim(claim, ref) else 'alias'
    group = private_id(salt, 'group', payload.get('groupId') or '', payload.get('groupModelId') or '')
    # Endpoint/account/channel are stable across protocol and deployment migrations.
    generation = payload.get('providerRevision') if mode=='http' else None
    extra = (generation,) if generation else ()
    line = private_id(salt, 'line', mode, client, channel, provider, endpoint, key, source, *extra)
    fields = dict(channel=public_name(channel, key, default='private'), mode=mode,
                  client=public_name(client, key), provider=public_name(provider, key),
                  endpointId=private_id(salt, 'endpoint', endpoint),
                  accountId=private_id(salt, 'account', provider, key, *extra),
                  claimedModel=public_name(claim, key, default='未公开'), model=public_name(ref, key),
                  alias=alias, protocol=protocol,
                  deploymentId=private_id(salt, 'environment', payload.get('auditDeployment') or '', deployment),
                  samplingDesign=digest(design), reasoning=public_name(payload.get('reasoning'),key,default='default'),
                  contextMode='fresh' if source in ('http','loopback') else 'unverified',
                  reference=reference, scorer=scorer, group=group, source=source, channelId=line)
    return Context(**fields, objectId=private_id(salt, 'object', fields, claim))


def is_loopback_url(url):
    try:
        parts=urlsplit(url)
        return parts.scheme in ('http','https') and parts.hostname in ('127.0.0.1','localhost','::1')
    except ValueError:
        return False


def source_of(run, payload=None):
    if run.get('simulated'):
        return 'simulation'
    if run.get('mode')=='http':
        return 'loopback' if is_loopback_url(str((payload or {}).get('endpoint') or run.get('target') or '')) else 'http'
    if run.get('mode') in ('mcp','cli'):
        return run['mode']
    return 'journal' if run.get('source')=='journal' else 'manual'


def transport_info(response, claim):
    """Ephemeral: never export provider IDs, model strings or deployment markers."""
    identifier=response.get('replyIdDigest')
    model=response.get('responseModel')
    fp=response.get('systemFingerprint')
    return dict(request=identifier if isinstance(identifier,str) and identifier.strip() else None,
                matches=isinstance(model,str) and same_model(model,claim),
                model=digest(model) if model else None,
                deployment=digest(fp) if fp else None,wire=response.get('wireFormat'),
                unreported=bool(response.get('terminalUnreported')),
                mismatch=bool(response.get('protocolMismatch')))


def collection_quality(metadata, rows=()):
    """Compact counters can be replayed without preserving private identifiers."""
    count=len(metadata)
    ids=[m.get('request') for m in metadata if m.get('request')]
    return dict(collected=count,unique=len(set(ids)),identified=len(ids),
        fixture=sum(fixture_match(d) for d in rows),
        missingModel=sum(not m.get('matches') for m in metadata),
        unknownTerminal=sum(bool(m.get('unreported')) for m in metadata),
        wrongProtocol=sum(bool(m.get('mismatch')) for m in metadata),
        changed=any(len({m.get(name) for m in metadata})>1 for name in ('model','wire','deployment')))


def collection_issue(summary):
    if summary.get('fixture'):
        return '回答与内置示例重合，只保留诊断记录'
    if summary.get('changed') or summary.get('wrongProtocol'):
        return '模板、协议或部署发生变化，不能合并'
    if not summary.get('collected') or summary.get('unique')!=summary.get('collected') or (
            summary.get('missingModel') or summary.get('unknownTerminal')):
        return '请求标识缺失或重复、型号不符或未报告终态，不能确认独立性'
    return ''


def legacy_bind(owner, run, payload, *, meter=None, seal=None):
    """Bind all older interfaces at collection, not when a user pins a result."""
    if meter is not None:
        run['transportBudget']=meter.snapshot()
    source = source_of(run, payload)
    p = dict(payload, mode=run.get('mode') or 'http')
    if run.get('mode') in ('desktop','mcp'):
        p['client'] = run.get('target','').partition(':')[2] or run.get('mode')
    ctx = context(owner, p, source=source, claim=run.get('claimedModel') or '', ref=run.get('claimedRef'),
        protocol=run.get('protocol') or p.get('protocol') or run.get('mode') or 'http',
        reference=run.get('referenceDigest') or '', scorer=run.get('scorerDigest') or '',
        design=[run.get('engine'),run.get('profile'),run.get('samplesRequested'),run.get('scoringMethod')],
        deployment=run.get('environmentTags') or ())
    run.update(source=source, context=ctx.export(), channel=ctx.channel, canSaveTrustedBaseline=False)
    issue = collection_issue(run.get('collectionQuality') or {}) if source=='http' else ''
    if issue:
        run.update(canSnapshot=False,canEnroll=False)
        if not run.get('versionReview') and run.get('verdict') not in ('NOT_MODEL_OUTPUT','INCONCLUSIVE'):
            run.update(verdict='WATCH_DRIFT',verdictLabel='来源待核 · 仅候选',tone='warn',summary=issue)
            for check in run.get('checks',[])[:2]:
                check.update(level='有限',tone='warn',note=issue)
    if run.get('challengeEvidence'):
        samples = []
        seen = set()
        for i, d in enumerate(run['challengeEvidence']):
            tags = keys(d)
            repeated = bool(seen.intersection(tags))
            seen.update(tags)
            samples.append(numeric_sample(d, run['id'], ctx.export(), i, repeated,
                session=run.get('sessionCode') or run['id']))
        if issue:
            for sample in samples:
                sample.update({key:False for key in USES[1:]})
                sample.update(independent=False,grade='B' if sample['grade']=='A' else sample['grade'])
                sample['reasons'].append(issue)
        run['samples'] = samples
        run['independentCount'] = sum(s['independent'] for s in samples)
    # Legacy snapshots are observations, never a service-audit trust anchor.
    if (source in ('journal','manual','mcp','cli','replay') or run.get('referenceMode')=='alias'
            or any(d.get('issues') for d in run.get('challengeEvidence',[]))
            or run.get('verdict') in ('SUSPECTED_SWAP','SUSPECTED_ROUTING','INCONCLUSIVE','NOT_MODEL_OUTPUT')):
        run['canSnapshot'] = False
    else:
        run.setdefault('canSnapshot', run.get('verdict')=='MATCHED_CLAIMED')
    if run.get('engine')=='pamela':
        complete=run.get('samplesValid')==run.get('samplesRequested')
        parts=urlsplit(str(payload.get('endpoint') or ''))
        calibration_host=parts.hostname=='openrouter.ai' and parts.scheme=='https' and parts.port in (None,443) and parts.path.rstrip('/') in (
            '/api/v1','/api/v1/chat/completions')
        # Preserve the old simulation transcript, never apply its cutoff to external routes.
        scoped=source=='http' and calibration_host and ctx.protocol=='openai' and not issue
        complete=bool(complete and run.get('observedCells') and
                      all(sum(v.values())==run.get('samplesPerCell') for v in run['observedCells'].values()))
        run.setdefault('calibration',{}).update(eligible=bool(complete and scoped and run.get('threshold') is not None),
            transport=source, protocol=ctx.protocol,
            cellValid={k:sum(v.values()) for k,v in run.get('observedCells',{}).items()})
        run['eerPct']=None
        if source!='simulation' and not run['calibration']['eligible']:
            run.update(threshold=None,canEnroll=False,canSnapshot=False,openSetRejected=False)
            if source=='http' and run.get('verdict')!='INCONCLUSIVE':
                run['verdict']='WATCH_DRIFT'
            run.update(verdictLabel='仅观察 · 未校准',tone='warn',evidenceVerdict='unverified',
                       summary='非同条件参考、采样缺失或宿主独立性未知，仅提供候选距离。')
    if run.get('checks') and seal is not None:
        seal(run)


def check_link(owner, run, group_id, model_id, channel=''):
    """The destination cannot supply missing provenance or change a prior attribution."""
    ctx = run.get('context') or {}
    if not ctx or ctx.get('source') != run.get('source') or not ctx.get('objectId'):
        raise ValueError('历史来源待核，不能作为新快照')
    ch = ctx['channel']
    if (ch != run.get('channel') or (channel and owner.normalize_channel(channel) != ch)
            or (run.get('groupId') or '') != group_id or (run.get('groupModelId') or '') != model_id
            or bool(group_id) != bool(model_id) or run.get('claimedModel') != ctx['claimedModel']
            or bool(run.get('simulated')) != (ctx['source']=='simulation')):
        raise ValueError('快照来源与目标渠道、分组、型号或环境不符')
    if group_id:
        grp, mdl = owner.get_group_model(group_id, model_id, channel=ch)
        if not grp or not mdl or mdl['name'].casefold()!=ctx['claimedModel'].casefold():
            raise ValueError('分组模型必须与原始声明型号一致')
    return 'demo' if run.get('simulated') else 'observation'


def compatible(left, right, *, strict=False):
    a, b = left.get('context') or {}, right.get('context') or {}
    if not a.get('objectId') or not b.get('objectId'):
        return False
    fields = ('objectId',) if strict else ('channelId','group','claimedModel','protocol',
                                            'source','reasoning','deploymentId')
    return all(a.get(k)==b.get(k) for k in fields)


def keys(d):
    return {d[k] for k in ('scoredDigest','sequenceDigest','prefixDigest') if d.get(k)}


def sequence_hash(ns):
    return sha(','.join(map(str, ns)))


@lru_cache(maxsize=1)
def fixture_hashes():
    data = Path(__file__).parent/'data'
    known=set()
    for kind in ('demo','retest'):
        for batch in json.loads((data/f'dubias_{kind}_samples.json').read_text(encoding='utf8')).values():
            for o in batch['outputs']:
                seq=[int(x) for x in re.findall(r'\d+',o['text'])]
                known.add(sequence_hash(seq))
                if len(seq)>=292:
                    known.add(sequence_hash(seq[:292]))
    return frozenset(known)


def fixture_match(row):
    return not keys(row).isdisjoint(fixture_hashes())


def annotate(d, output, parsed, scored):
    """Keep 55%-length answers rankable. Never silently repair them into full samples."""
    raw = str(output.get('text') or '')
    expected = int(output.get('expected_count') or 0)
    issues = []
    if output.get('truncated'):
        issues.append('truncated')
    if output.get('failure'):
        issues.append('request')
    if not d['accepted']:
        issues.append('unscorable')
    if d['raw_out_of_range_count']:
        issues.append('range')
    if re.search(r'[-−]\s*\d', raw):
        issues.append('negative')
    if re.search(r'\d[.．]\d|(?:^|[,\s])\.\d', raw):
        issues.append('decimal')
    if re.search(r'[^\d,\s，、;；|]', raw):
        issues.append('format')
    if d['raw_total_count'] != len(parsed) and not d['raw_out_of_range_count']:
        issues.append('extraneous')
    if expected and len(parsed)!=expected:
        issues.append('short' if len(parsed)<expected else 'long')
    if not expected and not 292 <= len(parsed) <= 332:
        issues.append('unboundLength')
    if len(scored)>=80 and any(scored[k:]==scored[:-k] for k in range(1,len(scored)//2+1)):
        issues.append('periodic')
    if output.get('misaligned'):
        issues.append('misaligned')
    if output.get('contextChanged'):
        issues.append('environment')
    if output.get('truncated') or output.get('failure') or {'negative','decimal','periodic'} & set(issues):
        d['accepted'] = False
    d.update(expected=expected, scoredLength=len(scored), issues=issues,
             answerDigest=sha(raw), fixture=False,
             requestStatus=output.get('failure') or ('truncated' if output.get('truncated') else 'ok' if raw else 'empty'))
    if parsed:
        d.update(scoredDigest=sequence_hash(scored), sequenceDigest=sequence_hash(parsed))
        # Different requested lengths can share a complete common ranking prefix.
        if len(scored)>=292:
            d['prefixDigest']=sequence_hash(scored[:292])
        d['fixture']=fixture_match(d)


def manual_latest(raw):
    """One current answer per issued slot. Revisions retain their own non-plaintext digests."""
    return {item['challengeId']:dict(item,at=event['at'],version=event['version'])
            for event in (raw.get('manual') or {}).get('log',[]) for item in event['updates']}


def numeric_sample(d, run_id, ctx, index, repeated, *, session, attempt=None):
    a = attempt or {}
    source = ctx['source']
    rank = bool(d.get('accepted') and d.get('shapeOk') and d.get('winner'))
    reasons = list(d.get('issues', ()))
    if not rank and 'unscorable' not in reasons:
        reasons.append('shape')
    if repeated:
        reasons.append('duplicate')
    limited = source!='http' or d.get('fixture') or not 292 <= d.get('expected',0) <= 332
    grade = 'D' if not rank else 'C' if reasons else 'B' if limited else 'A'
    if d.get('fixture'):
        reasons.append('fixture')
    if limited:
        reasons.append('unverifiedSource')
    full = grade=='A'
    sample_id = digest([run_id, index, d.get('answerDigest'), ctx['objectId']])
    return dict(sampleId=sample_id, runId=run_id, challengeId=f'number:{index+1}',
        attemptId=a.get('attemptId'), source=source, objectId=ctx['objectId'], session=session,
        at=a.get('at'), status=a.get('status') or d.get('requestStatus'),
        expected=d.get('expected'), returned=d.get('raw_total_count'), scored=d.get('scoredLength'),
        inputTokens=a.get('inputTokens'), outputTokens=a.get('outputTokens'),
        metering=a.get('metering','unknown'), truncated=d.get('requestStatus')=='truncated',
        rawDigest=d.get('answerDigest'), scoredDigest=d.get('scoredDigest'),
        duplicate=repeated, independent=full, grade=grade, reasons=reasons,
        canRank=rank, canSupportIdentity=full, canSupportVersion=full,
        canAuditRouting=full, canCompareHistory=full, canSaveTrustedBaseline=full)


def row_valid(d):
    if 'issues' not in d:  # pre-migration rules for legacy records
        return bool(d.get('accepted',True) and d.get('shapeOk') and d.get('winner')
                    and not d.get('out_of_range_exceeded'))
    return bool(d.get('accepted') and d.get('shapeOk') and d.get('winner')
                and not d.get('issues') and not d.get('raw_out_of_range_count')
                and d.get('parsed_numbers')==d.get('scoredLength')==d.get('raw_total_count')
                and (not d.get('expected') or d['expected']==d['scoredLength']))


def repeats(rows, *, include_prefix=True):
    seen=set()
    for d in rows:
        if not d.get('accepted',True):
            continue
        # The shortest full challenge is 292 positions. Sharing that much
        # content disqualifies independent support, even with a different end.
        k = keys(d) if include_prefix else {d[key] for key in ('sequenceDigest','scoredDigest') if d.get(key)}
        if seen.intersection(k):
            return True
        seen.update(k)
    return False
