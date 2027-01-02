"""Read-only diff explanation view model (B05 / bench-diff-view-1).

Strictly outside SCORERS: zero writes to SQLite, zero modifications to sealed reports,
and fail-closed three-state comparability across all 7 dimensions.
"""
from __future__ import annotations

import statistics
from typing import Any

import deepseek_d2 as D2
import fingerprint_history as H
import fingerprint_merge as M
import fingerprint_plan as P
import fingerprint_report as R
import six_checks as SC

SCHEMA = 'bench-diff-view-1'
MODES = ('pair', 'baseline', 'batch_tree')
COMPARE_TO_VALUES = ('previous', 'baseline', 'auto')

COMPARABILITY_LABELS = {
    'comparable': '可比',
    'reference_only': '仅对照（不生成增减结论）',
    'insufficient_evidence': '证据不足',
}

LIMITS = [
    '不可比不算退化，缺测不算失败。',
    '行为相似性不等于官方供应商身份认证。',
]


def _tiers_for(owner, report_id: str) -> list[str]:
    try:
        with H.transaction(owner) as db:
            rows = list(db.execute('SELECT tier FROM links WHERE id=? ORDER BY tier', (report_id,)))
            tiers = [r[0] for r in rows if r and r[0]]
            return tiers if tiers else ['record']
    except Exception:
        return ['record']


def _side_summary(owner, doc: dict | None) -> dict[str, Any] | None:
    if doc is None:
        return None
    e = doc['evidence']
    r = doc['result']
    ctx = r['context']
    sup = doc.get('supplements')
    rid = e['id']
    return {
        'id': rid,
        'at': e['at'],
        'model': ctx['claimedModel'],
        'channel': ctx['channel'],
        'source': ctx['source'],
        'batchCount': len(sup['batches']) if isinstance(sup, dict) and sup.get('batches') else 1,
        'tiers': _tiers_for(owner, rid),
    }


def _batch_ids_of(doc: dict | None) -> list[str]:
    if doc is None:
        return []
    sup = doc.get('supplements')
    if isinstance(sup, dict) and sup.get('batches'):
        return [b['id'] for b in sup['batches'] if b.get('role') != 'contrast']
    return [doc['evidence']['id']]


def _scorable_modules(doc: dict) -> set[str]:
    r = doc['result']
    out: set[str] = set()
    if r.get('valid', 0) > 0 or r.get('rankable', 0) > 0:
        out.add('numbers')
    dist = r.get('distribution') or {}
    if dist.get('enabled') and int(dist.get('valid') or 0) > 0:
        out.add('distribution')
    tok = r.get('tokenizer') or {}
    if tok.get('enabled') and tok.get('complete'):
        out.add('tokenizer')
    caps = r.get('capabilities') or {}
    for sec in ('reasoning', 'tools', 'media', 'context'):
        if int((caps.get(sec) or {}).get('tested') or 0) > 0:
            out.add(sec)
    if 'd2' in r and int((r['d2'] or {}).get('valid') or 0) > 0:
        out.add('d2')
    return out


def _tag_set(env: dict, key: str) -> set[str]:
    return {x for x in (env.get(key) or ()) if x}


def _check_seven_dimensions(left_doc: dict, right_doc: dict) -> list[dict[str, Any]]:
    le, lr = left_doc['evidence'], left_doc['result']
    re_, rr = right_doc['evidence'], right_doc['result']
    lp, rp = le['plan'], re_['plan']
    lctx, rctx = lr['context'], rr['context']
    lenv, renv = le['environment'], re_['environment']
    ld, rd = lp['design'], rp['design']

    mismatches: list[dict[str, Any]] = []

    # 1. model
    if (lctx.get('claimedModel') != rctx.get('claimedModel')
            or lctx.get('model') != rctx.get('model')
            or lctx.get('alias') != rctx.get('alias')):
        mismatches.append({
            'dimension': 'model',
            'code': 'model_changed',
            'label': '声明模型或目标版本名不同',
            'left': lctx.get('claimedModel'),
            'right': rctx.get('claimedModel'),
        })

    # 2. channel
    if lctx.get('source') != rctx.get('source'):
        mismatches.append({
            'dimension': 'channel',
            'code': 'source_changed',
            'label': '采集来源类别不同',
            'left': lctx.get('source'),
            'right': rctx.get('source'),
        })
    elif any(lctx.get(k) != rctx.get(k) for k in (
        'channelId', 'mode', 'provider', 'client', 'endpointId', 'accountId', 'group'
    )):
        mismatches.append({
            'dimension': 'channel',
            'code': 'channel_changed',
            'label': '渠道、账号、接入方式或分组不同',
            'left': lctx.get('channel'),
            'right': rctx.get('channel'),
        })

    # 3. protocol
    l_wires, r_wires = _tag_set(lenv, 'wireTag'), _tag_set(renv, 'wireTag')
    if lctx.get('protocol') != rctx.get('protocol') or (l_wires and r_wires and l_wires != r_wires):
        mismatches.append({
            'dimension': 'protocol',
            'code': 'protocol_changed',
            'label': '接口协议或响应传输形态不同',
            'left': lctx.get('protocol'),
            'right': rctx.get('protocol'),
        })

    # 4. deployment
    l_deps, r_deps = _tag_set(lenv, 'deploymentTag'), _tag_set(renv, 'deploymentTag')
    l_mods, r_mods = _tag_set(lenv, 'modelTag'), _tag_set(renv, 'modelTag')
    if (lctx.get('deploymentId') != rctx.get('deploymentId')
            or (l_deps and r_deps and l_deps != r_deps)
            or (l_mods and r_mods and l_mods != r_mods)):
        mismatches.append({
            'dimension': 'deployment',
            'code': 'deployment_changed',
            'label': '环境备注、服务端部署指纹或返回型号标识不同',
            'left': (lctx.get('deploymentId') or '')[:12],
            'right': (rctx.get('deploymentId') or '')[:12],
        })

    # 5. reference
    l_tok_dig, r_tok_dig = ld.get('tokenizerDigest'), rd.get('tokenizerDigest')
    tok_mismatch = bool(l_tok_dig and r_tok_dig and l_tok_dig != r_tok_dig)
    if (lctx.get('reference') != rctx.get('reference')
            or lp.get('knowledgeDigest') != rp.get('knowledgeDigest')
            or tok_mismatch):
        mismatches.append({
            'dimension': 'reference',
            'code': 'reference_changed',
            'label': '参考库、知识库或词表版本不同',
            'left': (lctx.get('reference') or '')[:12],
            'right': (rctx.get('reference') or '')[:12],
        })
    elif ld.get('profile') != rd.get('profile'):
        mismatches.append({
            'dimension': 'reference',
            'code': 'profile_changed',
            'label': '能力画像版本或覆盖配置不同',
            'left': (ld.get('profile') or '')[:12],
            'right': (rd.get('profile') or '')[:12],
        })

    # 6. scorer
    if lctx.get('scorer') != rctx.get('scorer'):
        mismatches.append({
            'dimension': 'scorer',
            'code': 'scorer_changed',
            'label': '评分器版本不同（旧报告保留只读，不强制重算）',
            'left': (lctx.get('scorer') or '')[:12],
            'right': (rctx.get('scorer') or '')[:12],
        })

    # 7. sampling
    l_eng, r_eng = lp.get('engine'), rp.get('engine')
    if (l_eng in D2.MODES or r_eng in D2.MODES) and l_eng != r_eng:
        mismatches.append({
            'dimension': 'sampling',
            'code': 'd2_isolated',
            'label': 'D2 独立实验与常规检测引擎隔离，不可直接对比',
            'left': l_eng,
            'right': r_eng,
        })
    else:
        c6_used = ('c6_retention' in (ld.get('contextProbes') or [])
                   or 'c6_retention' in (rd.get('contextProbes') or []))
        depth_diff = c6_used and ld.get('depth') != rd.get('depth')
        sampling_diff = (
            l_eng != r_eng
            or lp.get('reasoningMode') != rp.get('reasoningMode')
            or depth_diff
            or ld.get('taskVersion') != rd.get('taskVersion')
            or ld.get('rounds') != rd.get('rounds')
            or ld.get('temperature') != rd.get('temperature')
            or ld.get('output') != rd.get('output')
            or lp.get('controlVersion') != rp.get('controlVersion')
        )
        if sampling_diff:
            left_s = f"{l_eng}/{lp.get('reasoningMode')}/{ld.get('depth')}"
            right_s = f"{r_eng}/{rp.get('reasoningMode')}/{rd.get('depth')}"
            mismatches.append({
                'dimension': 'sampling',
                'code': 'sampling_changed',
                'label': '检测引擎、推理档位、长上下文深度或采样条件不同',
                'left': left_s,
                'right': right_s,
            })

    return mismatches


def _evaluate_comparability(
    left_doc: dict | None,
    right_doc: dict,
    *,
    missing_reason: str = '',
) -> dict[str, Any]:
    insufficiency: list[dict[str, str]] = []

    if left_doc is None:
        insufficiency.append({
            'code': 'no_baseline',
            'label': missing_reason or '缺少历史对照或可信基线（首次观测）',
        })
        return {
            'level': 'insufficient_evidence',
            'label': COMPARABILITY_LABELS['insufficient_evidence'],
            'allowDeltaClaims': False,
            'allowAccumulate': False,
            'mismatchReasons': [],
            'insufficiencyReasons': insufficiency,
        }

    le, lr = left_doc['evidence'], left_doc['result']
    re_, rr = right_doc['evidence'], right_doc['result']
    lctx, rctx = lr['context'], rr['context']

    if lctx.get('source') == 'simulation' or rctx.get('source') == 'simulation':
        insufficiency.append({
            'code': 'simulation_sample',
            'label': '包含演示样本，不用于正式对比判定',
        })
    if le['environment'].get('changed') or re_['environment'].get('changed'):
        insufficiency.append({
            'code': 'environment_changed',
            'label': '检测期间部署、模板或响应标识发生变化，环境不稳定',
        })
    if le['environment'].get('responseConflict') or re_['environment'].get('responseConflict'):
        insufficiency.append({
            'code': 'response_conflict',
            'label': '存在返回型号与声明型号冲突',
        })
    if le.get('referenceChanged') or re_.get('referenceChanged'):
        insufficiency.append({
            'code': 'reference_changed_mid_run',
            'label': '检测运行期间参考库或评分器发生变化',
        })

    overlap = _scorable_modules(left_doc) & _scorable_modules(right_doc)
    if not overlap:
        insufficiency.append({
            'code': 'no_overlap',
            'label': '两侧在已启用维度上的共同可判分项为 0',
        })

    mismatches = _check_seven_dimensions(left_doc, right_doc)
    if re_['plan'].get('contrast') and not mismatches:
        mismatches.append({
            'dimension': 'channel',
            'code': 'contrast_isolated',
            'label': '该批次标记为独立对照批次，不与主统计混用',
            'left': 'primary',
            'right': 'contrast',
        })

    if insufficiency:
        return {
            'level': 'insufficient_evidence',
            'label': COMPARABILITY_LABELS['insufficient_evidence'],
            'allowDeltaClaims': False,
            'allowAccumulate': False,
            'mismatchReasons': mismatches,
            'insufficiencyReasons': insufficiency,
        }

    if mismatches:
        return {
            'level': 'reference_only',
            'label': COMPARABILITY_LABELS['reference_only'],
            'allowDeltaClaims': False,
            'allowAccumulate': False,
            'mismatchReasons': mismatches,
            'insufficiencyReasons': [],
        }

    return {
        'level': 'comparable',
        'label': COMPARABILITY_LABELS['comparable'],
        'allowDeltaClaims': True,
        'allowAccumulate': True,
        'mismatchReasons': [],
        'insufficiencyReasons': [],
    }


def _identity_display(doc: dict | None) -> str:
    if doc is None:
        return '—'
    r = doc['result']
    ident = r['identity']
    p = doc['evidence']['plan']
    if not (p['flags']['identity'] and (p['design']['numbers'] or p['parts']['distribution'])):
        return '未检测'
    if ident['compatible'] is True:
        return f"相容（{ident['primary']}）"
    if ident['compatible'] is False:
        return f"与声明不符（主候选 {ident['primary']}）"
    if ident['batchCompatible'] is True:
        return f"初筛相容（{ident['nearest']}）"
    if ident['batchCompatible'] is False:
        return f"初筛不符（最近 {ident['nearest']}）"
    return f"仅供观察（{ident['nearest'] or '无候选'}）"


def _version_display(doc: dict | None) -> str:
    if doc is None:
        return '—'
    r = doc['result']
    if not r['numericPlanned']:
        return '未检测'
    ident = r['identity']
    if ident['versionSupported']:
        return f"支持（{ident['primary']} · 独立 {r['independent']}/{r['numericPlanned']}）"
    return f"未确认（有效 {r['valid']}/{r['numericPlanned']} · 独立 {r['independent']}）"


def _routing_display(doc: dict | None) -> str:
    if doc is None:
        return '—'
    r = doc['result']
    return str(r['routing']['label'])


def _cap_display(cap: dict | None) -> str:
    if not cap or not cap.get('planned'):
        return '未检测'
    return f"通过 {cap['passed']}/{cap['tested']}（计划 {cap['planned']}，缺测 {cap['missing']}）"


def _tokenizer_display(doc: dict | None) -> str:
    if doc is None:
        return '—'
    tok = doc['result']['tokenizer']
    if not tok['enabled']:
        return '未检测'
    if not tok['complete']:
        return '缺测'
    st = '稳定' if tok['stable'] else '波动'
    return f"{tok['nearest'] or '未匹配'}（{st}）"


def _dist_display(doc: dict | None) -> str:
    if doc is None:
        return '—'
    dist = doc['result']['distribution']
    if not dist['enabled']:
        return '未检测'
    return f"{dist.get('first') or '无候选'}（有效 {dist['valid']}/{dist['planned']}）"


def _median_ms(doc: dict | None) -> float | None:
    if doc is None:
        return None
    entries = doc['evidence']['ledger'].get('entries') or []
    vals = [x['elapsedMs'] for x in entries if not x.get('simulated') and isinstance(x.get('elapsedMs'), (int, float))]
    return round(float(statistics.median(vals)), 1) if vals else None


def _latency_display(doc: dict | None) -> str:
    if doc is None:
        return '—'
    med = _median_ms(doc)
    ledger = doc['evidence']['ledger']
    cost_v = ledger.get('estimatedCost')
    lat_s = f'中位 {med} ms' if med is not None else '延迟未测'
    cost_s = f'估算 {cost_v:.5f}' if isinstance(cost_v, (int, float)) else '费用未知'
    return f'{lat_s} · {cost_s}'


def _paired_cap_items(doc: dict, section: str) -> list[dict]:
    items = doc['result']['capabilities'][section]['items']
    return [
        {'group': x['group'], 'item': x.get('item'), 'test': x.get('test'), 'passed': x.get('passed')}
        for x in items
        if x.get('status') != 'duplicate'
    ]


def _build_dimensions(left_doc: dict | None, right_doc: dict, comp: dict[str, Any]) -> list[dict[str, Any]]:
    g_level = comp['level']
    allow_delta = bool(comp['allowDeltaClaims'])
    l_batches = _batch_ids_of(left_doc)
    r_batches = _batch_ids_of(right_doc)
    prov = {'leftBatchIds': l_batches, 'rightBatchIds': r_batches}

    lr = left_doc['result'] if left_doc else None
    rr = right_doc['result']
    le = left_doc['evidence'] if left_doc else None
    re_ = right_doc['evidence']

    def _dim(key, label, l_disp, r_disp, changed, sub_level, delta_text, gaps, extra=None):
        eff_delta = delta_text if (allow_delta and sub_level == 'comparable') else None
        row = {
            'key': key,
            'label': label,
            'subLevel': sub_level,
            'leftDisplay': l_disp,
            'rightDisplay': r_disp,
            'changed': bool(changed),
            'deltaText': eff_delta,
            'evidenceGaps': list(gaps),
            'provenance': dict(prov),
        }
        if extra:
            row.update(extra)
        return row

    dims: list[dict[str, Any]] = []

    # 1. identity
    l_id_disp, r_id_disp = _identity_display(left_doc), _identity_display(right_doc)
    id_gaps = []
    if left_doc and lr['numericPlanned'] and lr['independent'] < 6:
        id_gaps.append(f"左侧有效独立数值仅 {lr['independent']}/{lr['numericPlanned']} 条")
    if rr['numericPlanned'] and rr['independent'] < 6:
        id_gaps.append(f"右侧有效独立数值仅 {rr['independent']}/{rr['numericPlanned']} 条")
    l_prim = lr['identity']['primary'] if lr else None
    r_prim = rr['identity']['primary']
    id_sub = g_level if (left_doc and l_prim and r_prim) else (
        'insufficient_evidence' if g_level == 'comparable' else g_level
    )
    id_changed = bool(left_doc and l_id_disp != r_id_disp)
    id_delta = None
    if id_sub == 'comparable':
        id_delta = '主要候选未变' if l_prim == r_prim else f'主要候选变化：{l_prim} → {r_prim}'
    dims.append(_dim('identity', '与声明一致', l_id_disp, r_id_disp, id_changed, id_sub, id_delta, id_gaps))

    # 2. version
    l_ver_disp, r_ver_disp = _version_display(left_doc), _version_display(right_doc)
    ver_gaps = []
    ver_insufficient = False
    for side_label, doc_s in (('左侧', left_doc), ('右侧', right_doc)):
        if doc_s is None:
            ver_insufficient = True
            continue
        rs = doc_s['result']
        src = rs['context']['source']
        if src in ('cli', 'manual'):
            ver_insufficient = True
            ver_gaps.append(f'{side_label}来源为 {src}，宿主独立性不可自证')
        if rs['independent'] < 6:
            ver_insufficient = True
            ver_gaps.append(f"{side_label}有效独立数值不足 6 条（当前 {rs['independent']}）")
    ver_sub = 'insufficient_evidence' if (g_level == 'comparable' and ver_insufficient) else g_level
    ver_delta = None
    if ver_sub == 'comparable' and lr:
        if lr['identity']['versionSupported'] == rr['identity']['versionSupported'] and l_prim == r_prim:
            ver_delta = f'版本结论一致（{r_prim}）'
        else:
            ver_delta = f'版本支持变化：{l_prim or "未确认"} → {r_prim or "未确认"}'
    dims.append(_dim('version', '具体版本复核', l_ver_disp, r_ver_disp,
                     bool(left_doc and l_ver_disp != r_ver_disp), ver_sub, ver_delta, ver_gaps))

    # 3. routing
    l_rt_disp, r_rt_disp = _routing_display(left_doc), _routing_display(right_doc)
    rt_gaps = list(ver_gaps)
    rt_sub = 'insufficient_evidence' if (g_level == 'comparable' and ver_insufficient) else g_level
    rt_delta = None
    if rt_sub == 'comparable' and lr:
        rt_delta = '混用初筛状态一致' if l_rt_disp == r_rt_disp else f'混用状态变化：{l_rt_disp} → {r_rt_disp}'
    dims.append(_dim('routing', '混用与路由审计', l_rt_disp, r_rt_disp,
                     bool(left_doc and l_rt_disp != r_rt_disp), rt_sub, rt_delta, rt_gaps))

    # 4. ability (reasoning + tools + media)
    l_ab_disp = _cap_display(lr['ability']) if lr else '—'
    r_ab_disp = _cap_display(rr['ability'])
    ab_gaps = []
    if left_doc and lr['ability']['missing']:
        ab_gaps.append(f"左侧能力题缺测 {lr['ability']['missing']} 项")
    if rr['ability']['missing']:
        ab_gaps.append(f"右侧能力题缺测 {rr['ability']['missing']} 项")
    ab_sub = g_level
    ab_delta = None
    paired_info = {}
    if left_doc and g_level == 'comparable':
        if not lr['ability']['tested'] or not rr['ability']['tested']:
            ab_sub = 'insufficient_evidence'
            ab_gaps.append('至少一侧无有效可判分能力项')
        else:
            same_key = R.task_key(le, lr['context']) == R.task_key(re_, rr['context'])
            if same_key:
                total_pairs = 0
                total_lost = 0
                total_gained = 0
                for sec, pkey in (('reasoning', 'tasks'), ('tools', 'tools')):
                    a_items = _paired_cap_items(left_doc, sec)
                    b_items = _paired_cap_items(right_doc, sec)
                    if a_items and b_items:
                        old_map = {(x['group'], x['item']): x for x in a_items}
                        paired_left = [old_map.get((x['group'], x['item']), {'test': '', 'passed': None}) for x in b_items]
                        diff_t = SC.compare_trials(paired_left, b_items)
                        if diff_t['pairs']:
                            paired_info[pkey] = diff_t
                            total_pairs += diff_t['pairs']
                            total_lost += diff_t['lost']
                            total_gained += diff_t['gained']
                if total_pairs > 0:
                    if total_lost == 0 and total_gained == 0:
                        ab_delta = f'同题配对 {total_pairs} 项未见变化'
                    else:
                        ab_delta = f'同题配对 {total_pairs} 项：新增通过 {total_gained}，回退 {total_lost}'
                else:
                    ab_delta = f"通过数：{lr['ability']['passed']} → {rr['ability']['passed']}（无同题配对）"
            else:
                ab_delta = '种子或题库条件不同，仅展示各自通过数，不作同题增减判定'
    dims.append(_dim('ability', '能力表现', l_ab_disp, r_ab_disp,
                     bool(left_doc and l_ab_disp != r_ab_disp), ab_sub, ab_delta, ab_gaps,
                     extra={'paired': paired_info} if paired_info else None))

    # 5. environment (context)
    l_env_disp = _cap_display(lr['environment']) if lr else '—'
    r_env_disp = _cap_display(rr['environment'])
    env_gaps = []
    if left_doc and lr['environment']['missing']:
        env_gaps.append(f"左侧上下文探针缺测 {lr['environment']['missing']} 项")
    if rr['environment']['missing']:
        env_gaps.append(f"右侧上下文探针缺测 {rr['environment']['missing']} 项")
    env_sub = g_level
    if g_level == 'comparable' and (not lr or not lr['environment']['tested'] or not rr['environment']['tested']):
        env_sub = 'insufficient_evidence'
    env_delta = None
    if env_sub == 'comparable' and lr:
        dp = rr['environment']['passed'] - lr['environment']['passed']
        env_delta = '上下文通过项未变' if dp == 0 else f'上下文通过项变化：{dp:+d}'
    dims.append(_dim('environment', '上下文完整性', l_env_disp, r_env_disp,
                     bool(left_doc and l_env_disp != r_env_disp), env_sub, env_delta, env_gaps))

    # 6. tokenizer
    l_tok_disp, r_tok_disp = _tokenizer_display(left_doc), _tokenizer_display(right_doc)
    tok_gaps = []
    tok_sub = g_level
    if g_level == 'comparable' and (not lr or not lr['tokenizer']['complete'] or not rr['tokenizer']['complete']):
        tok_sub = 'insufficient_evidence'
        tok_gaps.append('词表计量未在两侧完整执行')
    tok_delta = None
    if tok_sub == 'comparable' and lr:
        ln, rn = lr['tokenizer'].get('nearest'), rr['tokenizer'].get('nearest')
        tok_delta = '最接近词表未变' if ln == rn else f'最接近词表变化：{ln} → {rn}'
    dims.append(_dim('tokenizer', '输入计量与词表', l_tok_disp, r_tok_disp,
                     bool(left_doc and l_tok_disp != r_tok_disp), tok_sub, tok_delta, tok_gaps))

    # 7. distribution
    l_dist_disp, r_dist_disp = _dist_display(left_doc), _dist_display(right_doc)
    dist_gaps = []
    dist_sub = g_level
    if g_level == 'comparable' and (not lr or not lr['distribution']['complete'] or not rr['distribution']['complete']):
        dist_sub = 'insufficient_evidence'
        dist_gaps.append('短回答分布未在两侧完整采样')
    dist_delta = None
    if dist_sub == 'comparable' and lr:
        lf, rf = lr['distribution'].get('first'), rr['distribution'].get('first')
        dist_delta = '短回答首选未变' if lf == rf else f'短回答首选变化：{lf} → {rf}'
    dims.append(_dim('distribution', '短回答分布', l_dist_disp, r_dist_disp,
                     bool(left_doc and l_dist_disp != r_dist_disp), dist_sub, dist_delta, dist_gaps))

    # 8. latency_cost
    l_lc_disp, r_lc_disp = _latency_display(left_doc), _latency_display(right_doc)
    lc_gaps = []
    l_med, r_med = _median_ms(left_doc), _median_ms(right_doc)
    lc_sub = g_level
    if g_level == 'comparable' and (l_med is None or r_med is None):
        lc_sub = 'insufficient_evidence'
        lc_gaps.append('至少一侧缺少有效延迟测量')
    lc_delta = None
    if lc_sub == 'comparable' and l_med is not None and r_med is not None:
        dm = round(r_med - l_med, 1)
        lc_delta = f'中位延迟变化 {dm:+.1f} ms（仅反映本次观测）'
    dims.append(_dim('latency_cost', '延迟与费用观测', l_lc_disp, r_lc_disp,
                     bool(left_doc and l_lc_disp != r_lc_disp), lc_sub, lc_delta, lc_gaps))

    return dims


def _build_lineage(root_doc: dict, merged_doc: dict) -> dict[str, Any]:
    root_e = root_doc['evidence']
    root_p = root_e['plan']
    root_id = root_e['id']
    sup = merged_doc.get('supplements')
    if isinstance(sup, dict) and sup.get('batches'):
        batches = [
            {
                'id': b['id'],
                'intent': b['intent'],
                'role': b['role'],
                'at': b['at'],
                'isolationReasons': list(b.get('isolationReasons') or []),
            }
            for b in sup['batches']
        ]
        merged_count = int(sup.get('mergedCount') or 0)
        contrast_count = int(sup.get('contrastCount') or 0)
        hist_anom_count = len(sup.get('historicalAnomalies') or [])
    else:
        batches = [{
            'id': root_id,
            'intent': root_p['intent'],
            'role': 'initial',
            'at': root_e['at'],
            'isolationReasons': [],
        }]
        merged_count = 0
        contrast_count = 0
        hist_anom_count = len(merged_doc['result'].get('historicalAnomalies') or [])

    return {
        'rootId': root_id,
        'isRepeatRoot': bool(root_p.get('intent') == 'repeat' and bool(root_p.get('parentId'))),
        'parentId': str(root_p.get('parentId') or ''),
        'mergedBatchCount': merged_count,
        'contrastBatchCount': contrast_count,
        'historicalAnomalyCount': hist_anom_count,
        'batches': batches,
    }


def _build_recommended_actions(owner, root_doc: dict, merged_doc: dict) -> list[dict[str, Any]]:
    r = merged_doc['result']
    p = root_doc['evidence']['plan']
    root_id = root_doc['evidence']['id']
    source = r['context']['source']
    is_d2 = 'd2' in p['design']

    needs_deploy = False
    if source in ('http', 'loopback', 'simulation', 'cli'):
        try:
            needs_deploy = bool(H.recipe(owner, root_id).get('needsDeployment'))
        except Exception:
            needs_deploy = False

    missing = list(r.get('missing') or [])
    anomalies = list(r.get('anomalies') or [])
    indep = int(r.get('independent') or 0)
    num_planned = int(r.get('numericPlanned') or 0)

    can_inc = source in ('http', 'loopback', 'simulation', 'cli') and not is_d2
    return [
        {
            'intent': 'missing',
            'label': '补采缺测项',
            'treeBehavior': 'attach_to_root',
            'treeBehaviorNote': '挂入原批次树原地合并（失败不覆盖有效项，历史异常永久保留）',
            'enabled': bool(can_inc and missing),
            'needsDeploymentInput': needs_deploy,
            'reason': ('当前有缺测项：' + '、'.join(P.NAMES.get(k, k) for k in missing)) if missing else '当前无缺测项目',
        },
        {
            'intent': 'anomalies',
            'label': '重测异常项',
            'treeBehavior': 'attach_to_root',
            'treeBehaviorNote': '挂入原批次树原地更新现状，但永久保留原始异常记录（不可升格可信基线）',
            'enabled': bool(can_inc and anomalies),
            'needsDeploymentInput': needs_deploy,
            'reason': ('当前有待复核异常项：' + '、'.join(P.NAMES.get(k, k) for k in anomalies)) if anomalies else '当前无异常项目',
        },
        {
            'intent': 'version',
            'label': '追加版本采样',
            'treeBehavior': 'attach_to_root',
            'treeBehaviorNote': '挂入原批次树去重累计独立数值样本',
            'enabled': bool(can_inc and num_planned > 0 and source in ('http', 'loopback')),
            'needsDeploymentInput': needs_deploy,
            'reason': (f'当前有效独立数值 {indep} 条，追加采样可增强版本证据' if num_planned > 0 else '本轮未启用数值版本检测'),
        },
        {
            'intent': 'routing',
            'label': '追加混用采样',
            'treeBehavior': 'attach_to_root',
            'treeBehaviorNote': '挂入原批次树扩充本轮混用采样（参数或环境变化自动隔离为对照批）',
            'enabled': bool(can_inc and num_planned > 0 and source in ('http', 'loopback')),
            'needsDeploymentInput': needs_deploy,
            'reason': '扩充同轮混用检测样本量（不虚增历史轮次）' if num_planned > 0 else '本轮未启用数值混用检测',
        },
        {
            'intent': 'repeat',
            'label': '整轮重测',
            'treeBehavior': 'new_root',
            'treeBehaviorNote': '另起新根生成独立新报告，并与原报告并排对比',
            'enabled': source in ('http', 'loopback', 'simulation', 'cli'),
            'needsDeploymentInput': needs_deploy,
            'reason': '按相同采样条件执行独立新一轮检测',
        },
    ]


def build_diff(owner, payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError('差异对比参数格式无效')
    mode = str(payload.get('mode') or '').strip()
    if mode not in MODES:
        raise ValueError('不支持的差异对比模式')

    left_doc: dict | None = None
    right_doc: dict
    lineage_root: dict
    lineage_merged: dict
    missing_reason = ''

    if mode == 'pair':
        left_id = str(payload.get('leftId') or '').strip()
        right_id = str(payload.get('rightId') or '').strip()
        if not left_id or not right_id:
            raise ValueError('双报告对比需要提供 leftId 与 rightId')
        _, _, left_doc = H.load_bundle(owner, left_id)
        r_root, _, right_doc = H.load_bundle(owner, right_id)
        lineage_root, lineage_merged = r_root, right_doc

    elif mode == 'baseline':
        report_id = str(payload.get('reportId') or '').strip()
        if not report_id:
            raise ValueError('基线对比需要提供 reportId')
        compare_to = str(payload.get('compareTo') or 'auto').strip()
        if compare_to not in COMPARE_TO_VALUES:
            raise ValueError('不支持的基线对比目标')
        root_id = H.resolve_root_id(owner, report_id)
        r_root, _, right_doc = H.load_bundle(owner, root_id)
        lineage_root, lineage_merged = r_root, right_doc

        prior = r_root['evidence'].get('prior') or {}
        prev_ref = prior.get('previous')
        base_ref = prior.get('baseline')
        chosen_id = None
        if compare_to == 'baseline':
            chosen_id = base_ref['id'] if isinstance(base_ref, dict) else None
            if not chosen_id:
                missing_reason = '当前渠道尚无同条件可信基线可供对比'
        elif compare_to == 'previous':
            chosen_id = prev_ref['id'] if isinstance(prev_ref, dict) else None
            if not chosen_id:
                missing_reason = '当前渠道尚无上一轮历史报告可供对比'
        else:  # auto: prefer trusted baseline, fallback to previous
            if isinstance(base_ref, dict) and base_ref.get('id'):
                chosen_id = base_ref['id']
            elif isinstance(prev_ref, dict) and prev_ref.get('id'):
                chosen_id = prev_ref['id']
            else:
                missing_reason = '无历史基线或上一轮记录可对比（首次观测）'

        if chosen_id:
            _, _, left_doc = H.load_bundle(owner, chosen_id)

    else:  # mode == 'batch_tree'
        root_id_raw = str(payload.get('rootId') or '').strip()
        if not root_id_raw:
            raise ValueError('批次树视图需要提供 rootId')
        root_id = H.resolve_root_id(owner, root_id_raw)
        root_doc, sup_docs, merged_doc = H.load_bundle(owner, root_id)
        lineage_root, lineage_merged = root_doc, merged_doc
        left_doc = root_doc
        if sup_docs:
            sup_meta = merged_doc.get('supplements') or {}
            if int(sup_meta.get('mergedCount') or 0) > 0:
                right_doc = merged_doc
            else:
                # Only contrast batches exist -> compare root against latest contrast batch
                right_doc = sup_docs[-1]
        else:
            right_doc = root_doc

    comp = _evaluate_comparability(left_doc, right_doc, missing_reason=missing_reason)
    dimensions = _build_dimensions(left_doc, right_doc, comp)
    lineage = _build_lineage(lineage_root, lineage_merged)
    actions = _build_recommended_actions(owner, lineage_root, lineage_merged)

    return {
        'schema': SCHEMA,
        'mode': mode,
        'comparability': comp,
        'left': _side_summary(owner, left_doc),
        'right': _side_summary(owner, right_doc),
        'dimensions': dimensions,
        'batchLineage': lineage,
        'recommendedActions': actions,
        'limits': list(LIMITS),
    }
