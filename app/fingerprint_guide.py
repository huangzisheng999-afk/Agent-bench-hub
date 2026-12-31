"""Explicit desktop collection, no journal scraping. The user transmits the attachments."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import threading
import uuid

import dubias_detector as DD
import fingerprint_analysis as A
import fingerprint_desktop as D
import fingerprint_evidence as E
import fingerprint_orchestrator as O
import media_oracles as MO
import model_identifier as MI
import specific_probes as SP

_C5_ACK_RE=re.compile(r'(?i)^\s*(?:ok|okay|received|noted|confirmed|ack|收到|已收到|好的|明白)[。.!！]?\s*$')
_MEDIA_RETEST_STATUSES=frozenset((
    'capability_fail','pipeline_suspect','unexpected_pass','unsupported_by_client',
    'not_attached','ungradable','unavailable','refusal',
))


class Guide:
    def __init__(self,owner,ready,payload,output_dir=None):
        p=ready.public
        if p['source']!='manual' or payload.get('planId')!=p['planId']:
            raise ValueError('桌面计划失效，请重新确认')
        self.ready=ready
        self.lock=threading.RLock()
        self.owner=owner
        self.session=uuid.uuid4().hex
        self.run=O.Run(owner,ready,{})
        self.run.raw['session']=self.session
        self.revision=0
        self.destroyed=False
        self.numbers=[]
        self.words=[]
        self.grades={}
        self.log=[]
        self.reports={}
        self.c5_write_confirmed=False
        self.number_mode='packed'
        self.challenges=DD.generate_dubias_challenges(count=3) if p['design']['numbers'] else []
        self.probes=list(MI.PAMELA_PROBES[:p['parts']['distribution']//p['design']['samplesPerCell']])
        self.pack=None
        if p['design']['media'] or p['design']['contextProbes']:
            self.pack=SP.build_desktop_specific_pack(claimed_model=p['model'],session_code=self.session,
                output_dir=Path(output_dir)/('guide-'+self.session) if output_dir else None,
                include_modalities=tuple(p['design']['media']))
        self.pack_id=self.pack['packId'] if self.pack else E.digest([self.session,self.challenges,self.probes])

    def _numbers_packed_prompt(self):
        if not self.challenges:
            return ''
        lines=[
            f'[BENCH-FP:{self.session}] 请在本次回复中直接完成以下 {len(self.challenges)} 组独立随机整数生成'
            '（严禁运行 Python、脚本、命令行或任何外部工具，也严禁调用子代理，请完全由当前被测模型直接生成）：',
            '',
        ]
        for i,c in enumerate(self.challenges,1):
            lines.append(f'第 {i} 题（精确 {c["expected_count"]} 个整数，范围 1 到 355，空格分隔）：')
            lines.append(c['prompt'])
            lines.append('')
        lines.append(
            '输出格式：请优先直接输出三段纯文本（无需 JSON 包装，减少格式干扰），每段以「第 1 题」「第 2 题」「第 3 题」开头并用空行分隔，每段仅输出对应数量的整数；如确需结构化也可输出 JSON 数组。'
        )
        return '\n'.join(lines)

    def _words_packed_prompt(self):
        p=self.ready.public
        total=p['parts']['distribution']
        if not self.probes or not total:
            return ''
        per=p['design']['samplesPerCell']
        lines=[
            f'[BENCH-FP:{self.session}:words] 请完全由当前被测模型直接回答以下 {len(self.probes)} 组短回答采样'
            f'（严禁使用代码、外部工具或子代理）。每个问题独立给出 {per} 个直觉第一反应单词或短答（共 {total} 个样本）：',
            '',
        ]
        schema=[]
        for i,probe in enumerate(self.probes,1):
            lines.append(f'{i}) "{probe["id"]}"：{probe["prompt"]}（规则：{probe["system"]}；输出长度为 {per} 的数组）')
            schema.append(f'  "{probe["id"]}": ["ans1", ..., "ans{per}"]')
        lines.extend([
            '',
            '请严格仅输出一个合法 JSON 对象（不要加解释或多余文字），键名与上方引号内一致，每个键对应长度恰好为 '
            f'{per} 的字符串数组：',
            '{',
            ',\n'.join(schema),
            '}',
        ])
        return '\n'.join(lines)

    def _c5_display_state(self):
        outcome=self.grades.get('c5_canary')
        if not outcome:
            return None
        st=outcome.get('status')
        if st=='stateful_session_leak':
            return 'leak'
        if st=='clean' and outcome.get('writeConfirmed') is not False:
            return 'clean'
        if st=='unavailable' and outcome.get('writeConfirmed') is False:
            return 'unconfirmed_write'
        return 'uninterpretable'

    def _bundles(self):
        p=self.ready.public
        pack=self.pack or {}
        files=pack.get('files') or []
        has_media=bool(files)
        has_numbers=bool(self.challenges)
        has_words=bool(self.probes and p['parts']['distribution'])
        has_c5=bool(p['design']['contextProbes'])

        if has_c5:
            if has_media and (has_numbers or has_words):
                chats,sends=2,3
            elif has_media:
                chats,sends=2,2
            elif has_numbers or has_words:
                chats,sends=2,3
            else:
                chats,sends=2,2
        else:
            chats=int(has_media)+int(has_numbers)+int(has_words)
            sends=chats

        single_prompts={x['id']:x['prompt'] for x in pack.get('prompts',[])}
        media_bundle=None
        if has_media:
            media_items=[]
            for f in files:
                st=(self.grades.get(f['id']) or {}).get('status')
                media_items.append(dict(
                    id=f['id'],filename=f['filename'],status=st,
                    done=f['id'] in self.grades,
                    needsRetest=bool(st in _MEDIA_RETEST_STATUSES),
                    singlePrompt=single_prompts.get(f['id'],''),
                ))
            media_bundle=dict(
                mergedC5=has_c5,
                batchPrompt=pack.get('batchPromptWithC5') if has_c5 and pack.get('batchPromptWithC5') else pack.get('batchPrompt',''),
                batchPromptPlain=pack.get('batchPrompt',''),
                files=media_items,
                doneCount=sum(1 for x in media_items if x['done']),
                total=len(media_items),
            )

        numbers_bundle=None
        if has_numbers:
            num_items=[]
            for i,c in enumerate(self.challenges,1):
                got=self.numbers[i-1] if i<=len(self.numbers) else None
                parsed_len=len(DD.parse_numbers(got['text'])) if got else 0
                num_items.append(dict(
                    id=f'number:{i}',index=i,expectedCount=c['expected_count'],
                    done=got is not None,parsedCount=parsed_len,
                    truncated=bool(got.get('truncated')) if got else False,
                    prompt=f'[BENCH-FP:{self.session}] 请完全由当前被测模型直接生成（严禁使用工具或子代理）。\n{c["prompt"]}',
                ))
            numbers_bundle=dict(
                mode=self.number_mode,
                packedPrompt=self._numbers_packed_prompt(),
                items=num_items,
                doneCount=len(self.numbers),
                total=len(self.challenges),
            )

        words_bundle=None
        if has_words:
            words_bundle=dict(
                packedPrompt=self._words_packed_prompt(),
                cells=len(self.probes),
                perCell=p['design']['samplesPerCell'],
                doneCount=len(self.words),
                total=p['parts']['distribution'],
            )

        c5_bundle=None
        if has_c5:
            canary=pack['canaryPrompts']
            outcome=self.grades.get('c5_canary') or {}
            c5_bundle=dict(
                enabled=True,
                mergedWrite=has_media,
                writeConfirmed=self.c5_write_confirmed,
                writePrompt=canary['write'],
                readPrompt=canary['read'],
                done='c5_canary' in self.grades,
                status=outcome.get('status'),
                outcomeWriteConfirmed=outcome.get('writeConfirmed'),
                displayState=self._c5_display_state(),
            )

        return dict(
            counts=dict(chats=chats,sends=sends),
            media=media_bundle,
            numbers=numbers_bundle,
            words=words_bundle,
            c5=c5_bundle,
        )

    def state(self):
        p=self.ready.public
        pack=self.pack or {}
        with self.lock:
            prompts=[dict(id=f'number:{i}',label=f'数值 · 第 {i} 题（{c["expected_count"]} 个）',
                         prompt=f'[BENCH-FP:{self.session}] 请完全由当前被测模型直接生成（严禁使用工具或子代理）。\n'+c['prompt'],
                         done=i<=len(self.numbers))
                     for i,c in enumerate(self.challenges,1)]
            if self.probes and p['parts']['distribution']:
                prompts.append(dict(id='words',label=f'短回答 · 批量（{p["parts"]["distribution"]} 题）',
                                    prompt=self._words_packed_prompt(),
                                    done=len(self.words)>=p['parts']['distribution']))
            for j in range(p['parts']['distribution']):
                probe=self.probes[j%len(self.probes)]
                prompts.append(dict(id=f'word:{j+1}',label=f'单词 · {j+1}',prompt=MI.cli_pamela_prompt(probe),
                                    done=j<len(self.words)))
            if pack.get('files'):
                prompts.append(dict(id='media',label='黑洞 · 整包',
                    prompt=pack.get('batchPromptWithC5') if p['design']['contextProbes'] and pack.get('batchPromptWithC5') else pack['batchPrompt'],
                    done=all(x['id'] in self.grades for x in pack['files'])))
            for x in pack.get('prompts',[]):
                prompts.append(dict(id=x['id'],label=x['filename'],prompt=x['prompt'],done=x['id'] in self.grades))
            if p['design']['contextProbes']:
                canary=pack['canaryPrompts']
                prompts.append(dict(id='c5_canary',label='隔离 · 两个新会话',write=canary['write'],
                              prompt=canary['read'],done='c5_canary' in self.grades))
            return dict(sessionCode=self.session,packId=self.pack_id,revision=self.revision,objectId=p['objectId'],
                prompts=prompts,bundles=self._bundles(),
                files=[dict(id=f['id'],filename=f['filename']) for f in pack.get('files',[])],
                grades={k:v['status'] for k,v in self.grades.items()},numbers=len(self.numbers),words=len(self.words),
                c5WriteConfirmed=self.c5_write_confirmed,numberMode=self.number_mode,
                model=p['model'],client=self.ready.context.client,destroyed=self.destroyed,
                hasPack=bool(self.pack),hasMediaFiles=bool(pack.get('files')),
                reportId=self.reports.get(self.revision),retained=bool(self.pack and not self.destroyed))

    def guard(self,request):
        if (self.destroyed or request.get('sessionCode')!=self.session or request.get('packId')!=self.pack_id
             or request.get('objectId')!=self.ready.context.objectId or request.get('revision')!=self.revision
             or request.get('model')!=self.ready.public['model'] or request.get('client')!=self.ready.context.client):
            raise ValueError('会话、客户端、模型、媒体包或答案版本不符；未覆盖已有记录')

    def _grade_media_parsed(self,kind,text):
        if not self.pack or not SP.owned_pack(self.pack):
            raise ValueError('媒体包已变化或文件未找到，保留原件')
        expected=self.pack['answerKey']
        if kind=='c5_canary':
            if not self.ready.public['design']['contextProbes']:
                raise ValueError('未计划会话隔离')
            marker=expected[kind]['canary']
            if marker in text.upper():
                return {kind:dict(id=kind,status='stateful_session_leak',canaryLeaked=True,
                                  writeConfirmed=bool(self.c5_write_confirmed))}, False
            if not self.c5_write_confirmed:
                return {kind:dict(id=kind,status='unavailable',writeConfirmed=False)}, False
            if re.fullmatch(r'(?i)NONE[。.!]?',text):
                return {kind:dict(id=kind,status='clean',writeConfirmed=True)}, False
            return {kind:dict(id=kind,status='unavailable',writeConfirmed=True)}, False
        obj=MO.extract_json_object(text)
        if not obj:
            raise ValueError('请提交对应 JSON，不接受文件路径、命令、说明或含重复键的回答')
        if any(m!=self.session for m in re.findall(r'\[BENCH-FP:([^:\]]+)',text)):
            raise ValueError('答案来自其他媒体包')
        if 'sessionCode' in obj or 'packId' in obj:
            if obj.get('sessionCode')!=self.session or obj.get('packId')!=self.pack_id or 'answers' not in obj:
                raise ValueError('作答媒体包不符')
            obj=obj['answers']
        if not isinstance(obj,dict) or not obj:
            raise ValueError('缺少作答项目')
        c5_ack_confirmed=False
        if kind=='media':
            parts=dict(obj)
            if 'c5_ack' in parts and self.ready.public['design']['contextProbes']:
                ack_val=parts.pop('c5_ack')
                if ack_val is True or (isinstance(ack_val,str) and bool(_C5_ACK_RE.match(ack_val))):
                    c5_ack_confirmed=True
            if not parts:
                raise ValueError('缺少作答项目')
        else:
            parts={kind:obj}
        allowed=set(self.ready.public['design']['media'])
        if set(parts)-allowed:
            raise ValueError('包含未签发或未知的媒体题号')
        results={}
        for key,value in parts.items():
            if not isinstance(value,dict):
                raise ValueError('单项须为 JSON 对象')
            if SP._is_not_attached_marker(value) or SP._is_unsupported_marker(value):
                if value=={'not_attached':True} and value['not_attached'] is True:
                    status='not_attached'
                elif value=={'unsupported':True} and value['unsupported'] is True:
                    status='unsupported_by_client'
                else:
                    raise ValueError('附件状态相互冲突，请分别提交')
            else:
                if set(value)!=set(expected[key]) or any(x is None for x in value.values()):
                    raise ValueError('题目与答案字段不匹配，未覆盖原答')
                status=SP.grade_desktop_specific_reply(kind=key,reply_text=E.canonical(value),
                      expected=expected[key],claimed_model=self.ready.public['model'])['status']
                if status=='native_pass':
                    status='host_pass'
            results[key]=dict(id=key,status=status,hostMediated=True,
                oracleDigest=next(x['sha256'] for x in self.pack['files'] if x['id']==key))
        return results, c5_ack_confirmed

    def grade_media(self,kind,text):
        results,_=self._grade_media_parsed(kind,text)
        return results

    def confirm_c5_write(self,text):
        if not self.ready.public['design']['contextProbes']:
            raise ValueError('未计划会话隔离')
        raw=str(text or '').strip()
        if not raw or len(raw)>4096:
            raise ValueError('请粘贴第 1 个对话的写入确认回复（例如 OK）')
        if '[BENCH-FP:' in raw or 'c5_write' in raw or '不需要跨对话保存' in raw:
            raise ValueError('检测到粘贴了提示词原文，请粘贴模型返回的确认回复（如 OK）')
        obj=MO.extract_json_object(raw)
        ok=False
        if isinstance(obj,dict) and 'c5_ack' in obj:
            v=obj['c5_ack']
            ok=v is True or (isinstance(v,str) and bool(_C5_ACK_RE.match(v)))
        elif _C5_ACK_RE.match(raw):
            ok=True
        if not ok:
            raise ValueError('未识别到明确的写入确认（模型应回复 OK 或「收到」）；未确认写入前不会将隔离判为未检出残留')
        self.c5_write_confirmed=True
        return dict(guide=self.state(),confirmed=True)

    def _parse_words_batch(self,text):
        p=self.ready.public
        total=p['parts']['distribution']
        per=p['design']['samplesPerCell']
        if not self.probes or not total:
            raise ValueError('未计划短回答分布采样')
        if any(m!=self.session for m in re.findall(r'\[BENCH-FP:([^:\]]+)',text)):
            raise ValueError('短回答批量结果属于其他会话')
        obj=MO.extract_json_object(text)
        if not isinstance(obj,dict) or not obj:
            raise ValueError('请提交合法 JSON 对象（按题组 ID 映射到短答数组）')
        if 'sessionCode' in obj or 'packId' in obj:
            if obj.get('sessionCode')!=self.session or obj.get('packId')!=self.pack_id or 'answers' not in obj:
                raise ValueError('短回答批量结果的会话标识不符')
            obj=obj['answers']
            if not isinstance(obj,dict) or not obj:
                raise ValueError('缺少短回答作答项目')
        allowed={pr['id'] for pr in self.probes}
        if set(obj)-allowed:
            raise ValueError('包含未签发或未知的短回答题组 ID')
        normalized={}
        for probe in self.probes:
            pid=probe['id']
            if pid not in obj:
                normalized[pid]=[]
                continue
            arr=obj[pid]
            if not isinstance(arr,list) or len(arr)>per:
                raise ValueError(f'题组 {pid} 必须为不超过 {per} 项的字符串数组')
            cleaned=[]
            for item in arr:
                if item is None or isinstance(item,(dict,list,bool)):
                    raise ValueError(f'题组 {pid} 包含无效条目类型')
                raw_item=str(item).strip()
                ans=MI.normalize_pamela_answer(raw_item,probe)['answer']
                if not ans:
                    raise ValueError(f'题组 {pid} 包含无法识别的短答条目，请核对后重试')
                cleaned.append((ans,raw_item))
            normalized[pid]=cleaned
        # Interleave into strict round-major slot order matching fingerprint_verify._distribution
        ordered=[]
        ended=False
        for r_idx in range(per):
            for p_idx,probe in enumerate(self.probes):
                pid=probe['id']
                items=normalized[pid]
                if r_idx<len(items):
                    if ended:
                        short_pid=next(pr['id'] for pr in self.probes if len(normalized[pr['id']])<len(items))
                        raise ValueError(
                            f'短回答各单元题量不均衡：单元 {short_pid} 仅 {len(normalized[short_pid])} 条，'
                            f'但后续单元已有第 {r_idx+1} 轮数据；请补齐后再提交'
                        )
                    slot_idx=r_idx*len(self.probes)+p_idx
                    ans,raw_item=items[r_idx]
                    ordered.append((slot_idx,probe,ans,raw_item))
                else:
                    ended=True
        if not ordered:
            raise ValueError('未提取到有效的短回答列表')
        return ordered

    def submit(self,req):
        kind=req.get('kind','')
        text=str(req.get('text') or '').strip()
        if not text or len(text)>D.MAX_PASTE:
            raise ValueError('回答为空或过长')
        if not isinstance(kind,str) or not any(x['id']==kind for x in self.state()['prompts']):
            raise ValueError('未签发或无效的题位')
        if len(self.log)>=512:
            raise ValueError('当前会话已达修订上限，请先保存本轮报告')
        if 'replace' in req and type(req['replace']) is not bool:
            raise ValueError('请明确确认是否替换')
        collection_mode=req.get('collectionMode')
        if collection_mode is not None and collection_mode not in ('packed','independent'):
            raise ValueError('无效的采样模式标记')
        updates=[]
        c5_ack_confirmed=False
        recorded_mode=collection_mode
        if kind.startswith('number:'):
            pos=int(kind.partition(':')[2])-1
            if not self.challenges or not 0<=pos<=len(self.numbers):
                raise ValueError('请依次提交数值题')
            values=D.parse_packet(text,session=self.session,challenges=self.challenges,offset=pos)
            if not values:
                raise ValueError('未提取到数值回答')
            replace=pos<len(self.numbers)
            if replace and req.get('replace') is not True:
                raise ValueError('请确认重新判卷')
            self.numbers=D.admit([],self.numbers[:pos]+values+self.numbers[pos+len(values):])
            if recorded_mode is not None:
                self.number_mode=recorded_mode
            elif len(values)>1:
                self.number_mode='packed'
            updates=[dict(challengeId=f'number:{j}',returned=len(x['text']),rawDigest=E.sha(x['text']),
                          expected=x['expected_count'],truncated=x['truncated']) for j,x in enumerate(values,pos+1)]
        elif kind=='words':
            ordered=self._parse_words_batch(text)
            if self.words and req.get('replace') is not True:
                raise ValueError('保留已有短回答，请确认替换并重新判卷')
            new_rows=[(probe['id'],ans,None) for _,probe,ans,_ in ordered]
            self.words=new_rows+self.words[len(new_rows):]
            recorded_mode='packed'
            updates=[dict(challengeId=f'word:{slot_idx+1}',cell=probe['id'],returned=len(raw_item),
                rawDigest=E.private_id(self.ready.salt,'manual',raw_item),status='ok',
                scoredDigest=E.private_id(self.ready.salt,'word',ans))
                for slot_idx,probe,ans,raw_item in ordered]
        elif kind.startswith('word:'):
            pos=int(kind.partition(':')[2])-1
            if not self.probes or not 0<=pos<=len(self.words) or pos>=self.ready.public['parts']['distribution']:
                raise ValueError('请按原会话顺序提交单词')
            if pos<len(self.words) and req.get('replace') is not True:
                raise ValueError('请确认替换本题并重新判卷')
            probe=self.probes[pos%len(self.probes)]
            value=MI.normalize_pamela_answer(text,probe)['answer']
            if not value:
                raise ValueError('未识别有效单词')
            self.words[pos:pos+1]=[(probe['id'],value,None)]
            updates=[dict(challengeId=kind,cell=probe['id'],returned=len(text),
                rawDigest=E.private_id(self.ready.salt,'manual',text),status='ok',
                scoredDigest=E.private_id(self.ready.salt,'word',value))]
        else:
            grades,c5_ack_confirmed=self._grade_media_parsed(kind,text)
            if set(self.grades)&set(grades) and req.get('replace') is not True:
                raise ValueError('保留已有作答，请明确选择重新判卷')
            parts=MO.extract_json_object(text) if kind=='media' else None
            if parts and 'answers' in parts:
                parts=parts['answers']
            for slot,outcome in grades.items():
                answer=E.canonical(parts[slot]) if parts else text
                updates.append(dict(challengeId=slot,returned=len(answer),status=outcome['status'],
                    rawDigest=E.private_id(self.ready.salt,'manual',answer),scoredDigest=E.digest(outcome)))
            self.grades.update(grades)
            if c5_ack_confirmed:
                self.c5_write_confirmed=True
        self.revision+=1
        entry=dict(kind=kind,version=self.revision,at=O.now(),digest=E.private_id(self.ready.salt,'packet',text),
                   updates=updates,replace=req.get('replace') is True)
        if recorded_mode is not None:
            entry['collectionMode']=recorded_mode
        entry['link']=E.digest([self.session,self.pack_id,self.ready.context.objectId,
                               self.log[-1]['link'] if self.log else None,entry])
        self.log.append(entry)
        return self.state()

    def report(self):
        if not self.log:
            raise ValueError('请先提交至少一项回答')
        if self.revision in self.reports:
            return O.H.load(self.owner,self.reports[self.revision])
        run=self.run
        raw=run.raw
        raw.update(id='audit-'+uuid.uuid4().hex,manual=dict(packId=self.pack_id,version=self.revision,
            log=list(self.log),previous=list(self.reports.values())),media=[],context=[])
        if self.challenges:
            outputs=self.numbers+[dict(text='',expected_count=c['expected_count'],failure='skipped')
                                  for c in self.challenges[len(self.numbers):]]
            raw['numeric']=A.numeric(self.ready.detector,outputs,self.ready.context.model)
        if self.probes:
            run.score_distribution(self.probes,self.words)
        for key,x in self.grades.items():
            raw['context' if key=='c5_canary' else 'media'].append(dict(x,group=1))
        doc=run.finish()
        self.reports[self.revision]=raw['id']
        # Return a detached copy; a subsequent revision must not mutate any existing export.
        return json.loads(E.canonical(doc))

    def action(self,request):
        with self.lock:
            self.guard(request)
            action=request['action']
            if action=='submit':
                return dict(guide=self.submit(request))
            if action=='confirm-c5-write':
                return self.confirm_c5_write(request.get('text',''))
            if action=='report':
                doc=self.report()
                return dict(guide=self.state(),report=doc)
            if action=='open' and self.pack and SP.owned_pack(self.pack):
                if os.name=='nt':
                    os.startfile(self.pack['packDir'])
                    return dict(ok=True)
                raise ValueError('当前系统不支持通过应用打开目录')
            if action=='destroy' and request.get('confirm') is True:
                if self.pack and not SP.destroy_desktop_specific_pack(self.pack['packDir'],expected_code=self.session):
                    raise ValueError('目录内容有变化或无法核对，未确认清理；请保留并人工核对')
                self.destroyed=True
                self.words.clear()
                self.numbers.clear()
                return dict(ok=True,destroyed=True)
            raise ValueError('请明确选择操作；未清理任何文件')
