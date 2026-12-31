"""Parse complete desktop/MCP numerical packets without inventing delimiters."""
from __future__ import annotations

import json
import re
import dubias_detector as DD
import fingerprint_evidence as FE

MAX_PASTE = 131072
HEADER = re.compile(
    r'^\s*(?:[-#*]+\s*)?(?:第\s*|挑战\s*|回答\s*|答案\s*|round\s*|challenge\s*|answer\s*|Q\s*)'
    r'([1-3])(?:\s*(?:轮|题|段|组|次|/3))?(?:\s*[\(（][^\n）)]{0,55}[）)])?\s*[-:：.*]*\s*', re.I)


def _mapping(pairs):
    out={}
    for k,v in pairs:
        if k in out:
            raise ValueError('同一题号重复')
        out[k]=v
    return out


def _text(value):
    if isinstance(value, list) and all(type(x) is int for x in value):
        return ' '.join(map(str,value))
    if not isinstance(value,str):
        raise ValueError('每一题需要独立的整数数组或文本')
    return value.strip()


def parse_packet(text, *, session='', challenges=(), offset=0):
    """Return [] for non-numeric text. Reject ambiguous/malformed numerical packets."""
    raw=str(text or '').strip()
    if not raw:
        return []
    if len(raw)>MAX_PASTE:
        raise ValueError('提交过长，请按三题一组提交')
    markers=re.findall(r'\[BENCH-FP:([^\]]+)\]',raw,re.I)
    if markers and (not session or any(m!=session for m in markers)):
        raise ValueError('回答属于另一会话')
    raw=re.sub(r'\[BENCH-FP:[^\]]+\]', '', raw)
    raw=re.sub(r'(?im)^\s*'+'```'+r'(?:json|text|plaintext)?\s*$', '\n',raw).strip()
    try:
        data=json.loads(raw,object_pairs_hook=_mapping)
    except json.JSONDecodeError:
        data=None
    if isinstance(data, dict):
        if any(k in data for k in ('source','simulated','context','objectId','runId')):
            raise ValueError('不导入其他检测记录')
        if 'outputs' in data and 'answers' in data:
            raise ValueError('只接受一种回答集合')
        if 'sessionCode' in data and data['sessionCode']!=session:
            raise ValueError('整包回答的会话号不匹配')
        if 'outputs' in data or 'answers' in data:
            data=data.get('outputs',data.get('answers'))
            if not isinstance(data,(dict,list)):
                raise ValueError('整包回答格式不正确')
        if isinstance(data,dict):
            keys = [f'dubias-c{i}' for i in range(1,4)]
            if not set(keys).intersection(data) and not any(str(i) in data for i in range(1,4)):
                return []
            data=[dict(id=k,text=v) for k,v in data.items() if k!='sessionCode']
    if isinstance(data,list):
        if all(type(x) is int for x in data):
            data=[data]
        blocks=data
    else:
        if len(re.findall(r'\d+',raw))<80:
            return []
        rows=[]
        for line in raw.splitlines():
            m=HEADER.match(line)
            if m:
                rows.append(dict(id=m[1], text=line[m.end():]))
            elif not line.strip():
                if rows and rows[-1]['text'].strip():
                    rows.append(dict(text=''))
            elif rows:
                rows[-1]['text']+='\n'+line
            else:
                rows.append(dict(text=line))
        rows=[r for r in rows if r['text'].strip()]
        if len(rows)==1 and not rows[0].get('id'):
            lines=[s.strip() for s in rows[0]['text'].splitlines() if s.strip()]
            # A normal answer wrapped over short lines is still ONE answer.
            if 2<=len(lines)<=3 and all(len(DD.parse_numbers(s))>=160 for s in lines) and len(DD.parse_numbers(raw))>355:
                rows=[dict(text=s) for s in lines]
            elif challenges and len(DD.parse_numbers(raw))>355:
                # The exact requested lengths must all coincide with existing line
                # breaks. Never cut a free-form run of numbers at guessed positions.
                groups=[]
                pending=[]
                length=0
                for line in lines:
                    pos=offset+len(groups)
                    if pos>=len(challenges):
                        break
                    pending.append(line)
                    length+=len(DD.parse_numbers(line))
                    if length==challenges[pos]['expected_count']:
                        groups.append(dict(text='\n'.join(pending)))
                        pending=[]
                        length=0
                else:
                    if not pending and len(groups)>=2:
                        rows=groups
        blocks=rows
    if not blocks:
        return []
    if len(blocks)+offset>3:
        raise ValueError('已超出本轮三题；请在新会话提交下一组')
    out=[]
    for i, block in enumerate(blocks, offset+1):
        obj=block if isinstance(block,dict) else dict(text=block)
        if str(obj.get('id',obj.get('challengeId',i))) not in (str(i),f'dubias-c{i}'):
            raise ValueError('回答题号错位或重复，请按原顺序提交')
        if obj.get('sessionCode',session)!=session:
            raise ValueError('回答属于另一会话')
        if any(k in obj for k in ('source','simulated','context','objectId','runId')):
            raise ValueError('请仅提交本轮回答，不能导入其他来源的记录')
        if 'truncated' in obj and type(obj['truncated']) is not bool:
            raise ValueError('截断标志必须是布尔值')
        if len(set(obj)&{'text','numbers','answer'})!=1:
            raise ValueError('单项回答缺失或重复')
        value=_text(obj.get('text',obj.get('numbers',obj.get('answer'))))
        nums=DD.parse_numbers(value)
        if len(nums)<80:
            raise ValueError('数值回答不足 80 个有效整数，请补齐后重试')
        if len(nums)>500:
            raise ValueError('无法确定回答分界，请用空行或 JSON 数组分隔各题')
        expected=challenges[i-1]['expected_count'] if challenges else None
        given=obj.get('expected_count')
        if given is not None and (type(given) is not int or given<80 or given>500 or expected and given!=expected):
            raise ValueError('目标长度与题目不符')
        out.append(dict(text=value,expected_count=expected or given or 0, challengeId=f'dubias-c{i}',
                        truncated=bool(obj.get('truncated'))))
    return out


def admit(prior, more):
    seen=set()
    for b in [*prior,*more]:
        nums=DD.parse_numbers(b['text'])
        ns=DD.requested_numbers(nums,b.get('expected_count') or 0)
        tags={FE.sequence_hash(nums), FE.sequence_hash(ns)}
        if len(ns)>=292:
            tags.add(FE.sequence_hash(ns[:292]))
        if seen.intersection(tags):
            raise ValueError('数列或计分前缀重复，未累计')
        seen.update(tags)
    return [*prior,*more]
