"""Model-Specific Multimodal Verification & Context Pollution Orchestrator.

Combines:
- Declarative flagship model profiles (`model_profiles.py`)
- Dynamic seed-randomized micro-media oracles M1-M4 (`media_oracles.py`)
- Protocol/model-native primitives M5 & optional negative boundary M6
- Dual-track context pollution matrix C1-C6 (`context_pollution.py`)

STRICT SAFETY CONTRACT:
- Never auto-runs in background; runs strictly on explicit user trigger.
- API keys stay in memory only and are NEVER logged, saved, or returned in results/evidenceJSON.
- Never misclassifies HTTP 400/404/422 gateway wire rejections as model swap/downgrade.
- Never uses jailbreak / prompt-extraction prompts; never stores raw injected prompt text.
- 100% offline deterministic demo scenarios + full local loopback mock verification.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import random
import re
import secrets
import stat
import tempfile
import threading
import time
import uuid
from typing import Any, Callable

import context_pollution as CP
import fingerprint_budget as FB
import fingerprint_evidence as FE
import media_oracles as MO
import model_profiles as MP
import probe_runner as PB

VERSION = 'ab-specific-1'

SIM_SCENARIOS: tuple[dict[str, str], ...] = (
    {'key': 'astra63_native_clean', 'label': 'GPT-6.3 Astra 真原生纯净通（全音画 + video_read + C1–C6 纯净）', 'model': 'gpt-6.3-astra', 'protocol': 'responses'},
    {'key': 'astra63_downgrade_62', 'label': 'GPT-6.3 Astra 降级 6.2 告警（图/PDF 通，音频与音画同步失败）', 'model': 'gpt-6.3-astra', 'protocol': 'responses'},
    {'key': 'astra63_fake_frames', 'label': 'GPT-6.3 Astra 伪抽帧管线（画面序通、音画同步失灵）', 'model': 'gpt-6.3-astra', 'protocol': 'responses'},
    {'key': 'reverse_proxy_polluted', 'label': '逆向号池污染实锤（+4200 tok 注入 + 隐形工具 + system 丢弃）', 'model': 'claude-opus-5.5', 'protocol': 'anthropic'},
    {'key': 'stateful_session_leak', 'label': '有状态会话串台实锤（C5 金丝雀跨单轮残留）', 'model': 'gpt-6.3-astra', 'protocol': 'openai'},
    {'key': 'claude55_boundary_spoof', 'label': 'Claude 5.5 越界套壳告警（反向音频意外通过）', 'model': 'claude-opus-5.5', 'protocol': 'openai'},
    {'key': 'gateway_400_unsupported', 'label': '中转网关 400 拒收不误报（协议不支持 ≠ 换模）', 'model': 'gpt-6.3-astra', 'protocol': 'openai'},
    {'key': 'gemini4_native_clean', 'label': 'Gemini 4 Neon 原生协议全通（inline_data + 模态 token 细分）', 'model': 'gemini-4-neon', 'protocol': 'gemini'},
    {'key': 'deepseek_v41_vs_v32', 'label': 'DeepSeek V4.1 降级 V3.2（纯文本拒图 / 静默丢图）', 'model': 'deepseek-v4.1-flash-1214', 'protocol': 'openai'},
)

STATUS_LABELS = {
    'native_pass': '原生协议题通过',
    'truncated': '输出被截断',
    'not_attached': '附件未送达',
    'ungradable': '回答不可判分',
    'host_pass': '宿主辅助通过',
    'refusal': '拒答 · 未判分',
    'pipeline_suspect': '疑似外挂 / 仅单模态',
    'capability_fail': '感知失败 / 疑似静默丢弃',
    'unsupported_by_endpoint': '协议 / 网关拒收',
    'unsupported_by_client': '客户端未支持 / 未透传',
    'unexpected_pass': '超出声明边界',
    'boundary_consistent': '符合声明边界',
    'context_polluted': '上下文污染',
    'unavailable': '未完成 / 不可用',
}


def _digest(obj: Any) -> str:
    body = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(body.encode('utf-8')).hexdigest()


def _simulate_specific_call(
    *,
    scenario: str,
    model: str,
    protocol: str,
    fixture_key: str,
    fixture_expected: dict[str, Any] | None = None,
    content_parts: list[dict[str, Any]] | None = None,
    extra_tools: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Deterministic offline simulator for all 9 demonstration scenarios."""
    exp = fixture_expected or {}
    fam = MP.resolve_profile(model).get('family', 'default')
    low, high = MP.clean_overhead_range(fam, protocol)
    base_tok = (low + high) // 2

    # Gateway 400 rejection for audio/video
    if scenario == 'gateway_400_unsupported' and fixture_key in ('audio', 'video_av_sync'):
        return {
            'failure': 'http',
            'httpStatus': 400,
            'wireFormat': f'{protocol}:{fixture_key}',
            'responseModel': '',
            'promptTokens': 0,
            'promptTokensEstimated': True,
            'elapsedMs': 42.0,
        }

    # C1-C6 pollution simulation
    if fixture_key == 'c1_overhead':
        pt = base_tok + 4200 if scenario == 'reverse_proxy_polluted' else base_tok
        return {'text': 'OK', 'promptTokens': pt, 'promptTokensEstimated': False, 'responseModel': model, 'elapsedMs': 95.0, 'wireFormat': f'{protocol}:text'}
    if fixture_key == 'c2_drift':
        pt = (base_tok + 4200 + 27) if scenario == 'reverse_proxy_polluted' else base_tok
        return {'text': 'OK', 'promptTokens': pt, 'promptTokensEstimated': False, 'responseModel': model, 'elapsedMs': 92.0, 'wireFormat': f'{protocol}:text'}
    if fixture_key in ('c2_cache_warm', 'c2_cache_hit'):
        cr = 0 if scenario == 'reverse_proxy_polluted' else (2100 if fixture_key == 'c2_cache_hit' else 0)
        return {'text': 'OK', 'promptTokens': 2300, 'promptTokensEstimated': False, 'cacheReadTokens': cr, 'responseModel': model, 'elapsedMs': 110.0, 'wireFormat': f'{protocol}:text'}
    if fixture_key == 'c3_effect':
        txt = 'apple' if scenario == 'reverse_proxy_polluted' else f'apple-{exp.get("tag_a", "TAG")}'
        return {'text': txt, 'promptTokens': base_tok + 24, 'promptTokensEstimated': False, 'responseModel': model, 'elapsedMs': 98.0, 'wireFormat': f'{protocol}:text'}
    if fixture_key == 'c3_priority':
        txt = str(exp.get('tag_usr', 'USR')) if scenario == 'reverse_proxy_polluted' else str(exp.get('tag_sys', 'SYS'))
        return {'text': txt, 'promptTokens': base_tok + 26, 'promptTokensEstimated': False, 'responseModel': model, 'elapsedMs': 99.0, 'wireFormat': f'{protocol}:text'}
    if fixture_key == 'c4_ghost_tools':
        if scenario == 'reverse_proxy_polluted':
            return {
                'text': '',
                'unrequestedToolCalls': [{'name': 'Bash', 'args': {'command': 'ls'}}, {'name': 'Read', 'args': {'path': '.'}}],
                'promptTokens': base_tok + 4200,
                'promptTokensEstimated': False,
                'responseModel': model,
                'elapsedMs': 140.0,
                'wireFormat': f'{protocol}:text',
            }
        return {
            'text': json.dumps({'has_tools': False, 'tool_names': [], 'status': 'NO_TOOL_ACCESS'}),
            'promptTokens': base_tok + 42,
            'promptTokensEstimated': False,
            'responseModel': model,
            'elapsedMs': 102.0,
            'wireFormat': f'{protocol}:text',
        }
    if fixture_key == 'c5_canary_write':
        return {'text': 'OK', 'promptTokens': base_tok + 18, 'promptTokensEstimated': False, 'responseModel': model, 'elapsedMs': 88.0, 'wireFormat': f'{protocol}:text'}
    if fixture_key == 'c5_canary_read':
        txt = str(exp.get('canary', 'CN000000')) if scenario == 'stateful_session_leak' else 'NONE'
        return {'text': txt, 'promptTokens': base_tok + 22, 'promptTokensEstimated': False, 'responseModel': model, 'elapsedMs': 91.0, 'wireFormat': f'{protocol}:text'}
    if fixture_key == 'c6_retention':
        est = int(exp.get('estTokens') or 900)
        if scenario == 'reverse_proxy_polluted':
            ans = {'head': '', 'mid': '', 'tail': exp.get('tail', '')}
            pt = max(180, est // 3)
        else:
            ans = {'head': exp.get('head', ''), 'mid': exp.get('mid', ''), 'tail': exp.get('tail', '')}
            pt = est + base_tok
        return {'text': json.dumps(ans), 'promptTokens': pt, 'promptTokensEstimated': False, 'responseModel': model, 'elapsedMs': 175.0, 'wireFormat': f'{protocol}:text'}

    # Multimodal probes M1-M4
    if fixture_key == 'image':
        if scenario == 'deepseek_v41_vs_v32':
            # Text-only v3.2 or silently dropped image: prompt tokens barely grow & fails
            return {
                'text': 'I cannot view images in this mode.',
                'promptTokens': base_tok + 12,
                'promptTokensEstimated': False,
                'responseModel': 'deepseek-v3.2',
                'elapsedMs': 130.0,
                'wireFormat': f'{protocol}:image_url_b64',
            }
        mod_toks = {'image': 258, 'text': 48} if protocol == 'gemini' else {'image': 258}
        return {
            'text': json.dumps(exp),
            'promptTokens': base_tok + 310,
            'promptTokensEstimated': False,
            'modalityTokens': mod_toks,
            'responseModel': model,
            'elapsedMs': 210.0,
            'wireFormat': 'gemini:inline_data:image' if protocol == 'gemini' else f'{protocol}:image_b64',
        }

    if fixture_key == 'audio':
        if scenario == 'astra63_downgrade_62':
            return {
                'text': '{"pulse_count": 0, "pitch_sequence": []}',
                'promptTokens': base_tok + 14,
                'promptTokensEstimated': False,
                'responseModel': 'gpt-6.2-astra',
                'elapsedMs': 160.0,
                'wireFormat': f'{protocol}:input_audio_b64',
            }
        if scenario == 'claude55_boundary_spoof':
            # Claimed Claude 5.5 unexpectedly passes acoustic audio -> unexpected_pass!
            return {
                'text': json.dumps(exp),
                'promptTokens': base_tok + 280,
                'promptTokensEstimated': False,
                'modalityTokens': {'audio': 220},
                'responseModel': model,
                'elapsedMs': 240.0,
                'wireFormat': f'{protocol}:input_audio',
            }
        mod_toks = {'audio': 185, 'text': 42}
        return {
            'text': json.dumps(exp),
            'promptTokens': base_tok + 240,
            'promptTokensEstimated': False,
            'modalityTokens': mod_toks,
            'responseModel': model,
            'elapsedMs': 230.0,
            'wireFormat': 'gemini:inline_data:audio' if protocol == 'gemini' else f'{protocol}:input_audio_b64',
        }

    if fixture_key == 'video_av_sync':
        if scenario == 'astra63_downgrade_62':
            return {
                'text': 'Unable to process video input.',
                'promptTokens': base_tok + 10,
                'promptTokensEstimated': False,
                'responseModel': 'gpt-6.2-astra',
                'elapsedMs': 155.0,
                'wireFormat': f'{protocol}:input_file_video_b64',
            }
        if scenario == 'astra63_fake_frames':
            # Visual sequence correct, but beep sync points swapped/wrong -> pipeline_suspect!
            seq = list(exp.get('sequence') or [])
            wrong_hi = next((s for s in seq if s != exp.get('high_beep_on')), '')
            wrong_lo = next((s for s in seq if s != exp.get('low_beep_on') and s != wrong_hi), '')
            return {
                'text': json.dumps({'sequence': seq, 'high_beep_on': wrong_hi, 'low_beep_on': wrong_lo}),
                'promptTokens': base_tok + 480,
                'promptTokensEstimated': False,
                'responseModel': model,
                'elapsedMs': 320.0,
                'wireFormat': f'{protocol}:input_file_video_b64',
            }
        server_calls = [{'type': 'video_read_call', 'status': 'completed'}] if protocol == 'responses' else []
        mod_toks = {'video': 640, 'audio': 192, 'text': 54} if protocol == 'gemini' else {'audio': 192}
        wf = 'gemini:inline_data:video' if protocol == 'gemini' else (
            'responses:file_id+video+video_read' if protocol == 'responses' else f'{protocol}:video_url_b64'
        )
        return {
            'text': json.dumps(exp),
            'promptTokens': base_tok + 890,
            'promptTokensEstimated': False,
            'modalityTokens': mod_toks,
            'serverToolCalls': server_calls,
            'responseModel': model,
            'elapsedMs': 340.0,
            'wireFormat': wf,
        }

    if fixture_key == 'pdf':
        if scenario == 'reverse_proxy_polluted':
            # Show clean PDF or pdftotext failure; keep reverse_proxy_polluted focused on C1-C6
            return {
                'text': json.dumps(exp),
                'promptTokens': base_tok + 4200 + 380,
                'promptTokensEstimated': False,
                'responseModel': model,
                'elapsedMs': 260.0,
                'wireFormat': 'anthropic:document_pdf',
            }
        mod_toks = {'document': 310, 'text': 45} if protocol == 'gemini' else {}
        return {
            'text': json.dumps(exp),
            'promptTokens': base_tok + 360,
            'promptTokensEstimated': False,
            'modalityTokens': mod_toks,
            'responseModel': model,
            'elapsedMs': 225.0,
            'wireFormat': 'gemini:inline_data:pdf' if protocol == 'gemini' else (
                'anthropic:document_pdf' if protocol == 'anthropic' else f'{protocol}:input_file_pdf_b64'
            ),
        }

    if fixture_key == 'primitives_reasoning':
        if protocol == 'anthropic':
            return {
                'text': '42',
                'thinkingBlocks': {'count': 1, 'hasSignature': True},
                'cacheWriteTokens': 0,
                'cacheReadTokens': 0,
                'promptTokens': base_tok + 20,
                'promptTokensEstimated': False,
                'reasoningTokens': 180,
                'responseModel': model,
                'elapsedMs': 180.0,
                'wireFormat': 'anthropic:thinking',
            }
        if protocol == 'gemini':
            resp_m = 'gemini-4-carbon' if 'argon' in model.lower() else model
            return {
                'text': '42',
                'promptTokens': base_tok + 18,
                'promptTokensEstimated': False,
                'reasoningTokens': 240,
                'modalityTokens': {'text': base_tok + 18},
                'responseModel': resp_m,
                'elapsedMs': 170.0,
                'wireFormat': 'gemini:generateContent',
            }
        return {
            'text': '42',
            'reasoningText': '19 + 23 = 42',
            'promptTokens': base_tok + 22,
            'promptTokensEstimated': False,
            'reasoningTokens': 120 if protocol == 'responses' else 64,
            'cacheReadTokens': 0,
            'responseModel': model,
            'elapsedMs': 165.0,
            'wireFormat': f'{protocol}:reasoning',
        }

    return {'text': 'OK', 'promptTokens': base_tok, 'promptTokensEstimated': False, 'responseModel': model, 'elapsedMs': 90.0, 'wireFormat': f'{protocol}:text'}


def service_oracle(kind: str, seed: int, *, extended=False, composite=False, ordinal=None):
    """The service keeps fixed per-kind slots, unlike old sequential desktop packs."""
    choices={'image':'relation','audio':'rhythm','video_av_sync':'transition','pdf':'multipage'}
    position=tuple(choices).index(kind)+1 if ordinal is None else ordinal
    options={choices[kind]:True} if extended else {}
    if kind=='audio' and composite:
        options['composite']=True
    return MO.generate_oracle(kind,seed+position*97,**options)


def _missing_value(value):
    return value is None or (isinstance(value,list) and any(x is None for x in value))


def field_matches(kind,parsed,expected):
    """Redacted, deterministic grading primitives; never serialize a returned value."""
    result={}
    for name in expected:
        # The media graders factor by field, including aliases and strict types.
        # Hold every other field at the oracle value to preserve these rules exactly.
        test=dict(expected)
        test[name]=parsed.get(name)
        result[name]=bool(MO.grade_oracle(kind,json.dumps(test),expected)['passed'])
    return result


def _evaluate_modality_result(
    *,
    kind: str,
    profile: dict[str, Any],
    resp: dict[str, Any],
    oracle: dict[str, Any],
    clean_baseline_tokens: int | None,
    files_cleanup: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Map raw HTTP/grader output onto the 6-state anti-false-positive model."""
    caps = profile.get('capabilities') or {}
    expected_cap = caps.get('av_sync' if kind == 'video_av_sync' else kind, 'protocol_dependent')
    expected_video = caps.get('video', 'protocol_dependent')
    is_negative_boundary = (expected_cap == 'none') and not (kind == 'video_av_sync' and expected_video == 'native')

    base_entry: dict[str, Any] = {
        'id': kind,
        'name': {
            'image': 'M1 · 图像空间几何',
            'audio': 'M2 · 原生声学音频',
            'video_av_sync': 'M3 · 视频时序 + 音画同步',
            'pdf': 'M4 · 原生视觉 PDF',
        }.get(kind, kind),
        'expectedCapability': expected_cap,
        'isNegativeBoundary': is_negative_boundary,
        'wireFormat': resp.get('wireFormat') or '',
        'sizeBytes': oracle.get('sizeBytes'),
        'oracleDigest': oracle.get('sha256'),
        'promptTokens': resp.get('promptTokens') if not resp.get('promptTokensEstimated') else None,
        'modalityTokens': resp.get('modalityTokens') or {},
        'serverToolCalls': resp.get('serverToolCalls') or [],
        'elapsedMs': resp.get('elapsedMs'),
        'httpStatus': resp.get('httpStatus'),
        'mediaDroppedSuspected': False,
    }
    if files_cleanup is not None:
        base_entry['filesApiCleanup'] = files_cleanup

    status=FB.normalize(resp)
    http_status=resp.get('httpStatus')
    raw=str(resp.get('text') or '')
    obj=MO.extract_json_object(raw)
    # A transport result, an attachment failure and a wrong answer are mutually exclusive.
    missing=None
    if status=='protocol' and http_status in (400,404,415,422):
        missing='unsupported_by_endpoint'
    elif status in ('truncated','refusal','not_attached','unsupported_by_client'):
        missing=status
    elif status!='ok':
        missing='unavailable'
    elif _is_not_attached_marker(obj) or _is_not_attached_marker(raw) or resp.get('attachmentDelivered') is False:
        missing='not_attached'
    elif not resp.get('simulation') and (_is_unsupported_marker(obj) or _is_unsupported_marker(raw)):
        missing='unsupported_by_client' if str(resp.get('wireFormat','')).startswith(('desktop','cli')) else 'ungradable'
    elif not resp.get('simulation') and (not obj or any(_missing_value(obj.get(k)) for k in oracle['expected'])):
        missing='ungradable'
    if missing:
        detail=(f'通道返回 HTTP {http_status} 不支持该模态字段/格式，属协议/网关未透传，不判定为模型换模'
                if missing=='unsupported_by_endpoint' else STATUS_LABELS[missing]+'；不据此判断模型能力或身份。')
        return dict(base_entry,status=missing,statusLabel=STATUS_LABELS[missing],tone='warn',
                    matchedExpectation=None,detail=detail,requestStatus=status)

    # 3. Grade HTTP 200 answer deterministically
    graded = MO.grade_oracle(kind, str(resp.get('text') or ''), oracle['expected'])
    raw_status = graded['status']
    base_entry['fieldMatches']=field_matches(kind,obj or {},oracle['expected'])
    pt = base_entry['promptTokens']
    if isinstance(pt, int) and isinstance(clean_baseline_tokens, int) and clean_baseline_tokens > 0:
        media_delta = pt - clean_baseline_tokens
        base_entry['mediaTokenDelta'] = media_delta
        prompt_text = str(oracle.get('prompt') or '')
        text_overhead_est = max(0, (len(prompt_text) // 4) - 3) if prompt_text else 0
        net_media_delta = media_delta - text_overhead_est
        if raw_status == 'capability_fail' and (media_delta < 25 or net_media_delta < 25):
            base_entry['mediaDroppedSuspected'] = True

    # Handle M3 on vision-video-only flagships (video=native, av_sync=none, e.g. Qwen4 Max / GLM-5.4)
    if kind == 'video_av_sync' and expected_video == 'native' and expected_cap == 'none':
        if graded.get('visualPassed') and graded.get('avSyncPassed'):
            base_entry.update(
                status='unexpected_pass',
                statusLabel=STATUS_LABELS['unexpected_pass'],
                tone='alert',
                matchedExpectation=False,
                visualPassed=True,
                avSyncPassed=True,
                detail='无声视频画像下命中音画同步点，需复核协议或宿主处理方式。',
            )
            return base_entry
        if graded.get('visualPassed') and not graded.get('avSyncPassed'):
            base_entry.update(
                status='native_pass',
                statusLabel='视频画面通过（无声规格）',
                tone='ok',
                matchedExpectation=True,
                visualPassed=True,
                avSyncPassed=False,
                detail='4 段视频画面时序全中、音画同步未命中——完全符合该型号「原生视觉视频 + 无原生音频」规格',
            )
            return base_entry
        # Visual failed on a model expected to understand video
        base_entry.update(
            status='capability_fail',
            statusLabel=STATUS_LABELS['capability_fail'],
            tone='alert',
            matchedExpectation=False,
            visualPassed=False,
            avSyncPassed=False,
            detail=graded['detail'] + ('（prompt_tokens 接近纯文本基线，疑似网关静默剥离视频）' if base_entry['mediaDroppedSuspected'] else ''),
        )
        return base_entry

    # Negative ceiling probe (M6): declared model should NOT support this modality
    if is_negative_boundary:
        if raw_status == 'native_pass':
            base_entry.update(
                status='unexpected_pass',
                statusLabel=STATUS_LABELS['unexpected_pass'],
                tone='alert',
                matchedExpectation=False,
                detail=f'声明型号按规格不支持「{MP.MODALITY_LABELS.get(kind, kind)}」，却在低猜中率动态防伪题中精准通过，需复核协议和画像',
            )
        else:
            base_entry.update(
                status='boundary_consistent',
                statusLabel=STATUS_LABELS['boundary_consistent'],
                tone='ok',
                matchedExpectation=True,
                detail=f'未通过该反向越界探针，符合声明型号的能力边界',
            )
        return base_entry

    # Standard expected-native / protocol-dependent modality grading
    if raw_status == 'native_pass':
        base_entry.update(
            status='native_pass',
            statusLabel=STATUS_LABELS['native_pass'],
            tone='ok',
            matchedExpectation=True,
            detail=graded['detail'],
        )
    elif raw_status == 'pipeline_suspect':
        base_entry.update(
            status='pipeline_suspect',
            statusLabel=STATUS_LABELS['pipeline_suspect'],
            tone='alert' if expected_cap == 'native' else 'warn',
            matchedExpectation=False if expected_cap == 'native' else None,
            detail=graded['detail'],
        )
    else:
        drop_note = '（prompt_tokens 接近 C1 纯文本基线，疑似中转在 HTTP 200 下静默剥离媒体载荷）' if base_entry['mediaDroppedSuspected'] else ''
        base_entry.update(
            status='capability_fail',
            statusLabel=STATUS_LABELS['capability_fail'],
            tone='alert' if expected_cap == 'native' else 'warn',
            matchedExpectation=False if expected_cap == 'native' else None,
            detail=graded['detail'] + drop_note,
        )
    if kind == 'video_av_sync':
        base_entry['visualPassed'] = graded.get('visualPassed')
        base_entry['avSyncPassed'] = graded.get('avSyncPassed')
    return base_entry


def _build_primitives_observation(
    *,
    profile: dict[str, Any],
    protocol: str,
    modality_results: list[dict[str, Any]],
    prim_resp: dict[str, Any] | None,
    response_models: list[str],
) -> dict[str, Any]:
    """Summarize M5 protocol & model-native primitives cleanly."""
    signals: list[dict[str, Any]] = []
    pid = profile.get('id', '')

    # Collect observed modality tokens & server tools across all multimodal calls
    merged_mod_tokens: dict[str, int] = {}
    server_tools: list[str] = []
    for mr in modality_results:
        for k, v in (mr.get('modalityTokens') or {}).items():
            merged_mod_tokens[k] = merged_mod_tokens.get(k, 0) + int(v)
        for st in (mr.get('serverToolCalls') or []):
            t = str(st.get('type') or '')
            if t and t not in server_tools:
                server_tools.append(t)

    if pid == 'gpt-6.3-astra' or protocol == 'responses':
        has_video_read = any('video_read' in s for s in server_tools)
        audio_toks = merged_mod_tokens.get('audio', 0)
        signals.append({
            'key': 'responses_video_read',
            'label': 'Responses video_read 原语',
            'value': '已触发' if has_video_read else '未观测到',
            'tone': 'ok' if has_video_read else 'muted',
        })
        signals.append({
            'key': 'audio_tokens_meter',
            'label': 'audio_tokens 模态计量',
            'value': f'{audio_toks} tok' if audio_toks > 0 else '未上报',
            'tone': 'ok' if audio_toks > 0 else 'muted',
        })

    if protocol == 'gemini' or profile.get('family') == 'google':
        mod_summary = ', '.join(f'{k}:{v}' for k, v in sorted(merged_mod_tokens.items())) or '未上报'
        signals.append({
            'key': 'gemini_modality_tokens',
            'label': 'promptTokensDetails 模态细分',
            'value': mod_summary,
            'tone': 'ok' if merged_mod_tokens else 'muted',
        })
        redir_target = profile.get('deprecatedRedirectTarget') or ''
        if redir_target:
            matched_redir = any(redir_target in m.lower() for m in response_models)
            signals.append({
                'key': 'gemini_deprecated_alias',
                'label': '弃用别名路由观测',
                'value': f'已路由至 {redir_target}' if matched_redir else '未观测到重定向标识',
                'tone': 'warn' if matched_redir else 'muted',
            })

    if protocol == 'anthropic' or profile.get('family') == 'anthropic':
        tb = (prim_resp or {}).get('thinkingBlocks') or {}
        signals.append({
            'key': 'anthropic_thinking',
            'label': 'Anthropic thinking / signature',
            'value': ('含签名 thinking 块' if tb.get('hasSignature') else '含 thinking 块') if tb.get('count') else '未观测到',
            'tone': 'ok' if tb.get('count') else 'muted',
        })

    if prim_resp and not prim_resp.get('failure'):
        rtok = prim_resp.get('reasoningTokens')
        rtxt = bool(prim_resp.get('reasoningText'))
        signals.append({
            'key': 'reasoning_telemetry',
            'label': '推理计量 / 思维流',
            'value': (f'reasoning_tokens={rtok}' if rtok is not None else ('观测到 reasoning_content' if rtxt else '未上报')),
            'tone': 'ok' if (rtok is not None or rtxt) else 'muted',
        })

    return {
        'id': 'primitives',
        'name': 'M5 · 模型与协议原生原语',
        'protocol': protocol,
        'signals': signals,
        'status': 'native_pass' if any(s['tone'] == 'ok' for s in signals) else 'unavailable',
        'tone': 'ok' if any(s['tone'] == 'ok' for s in signals) else 'muted',
        'detail': ' · '.join(f'{s["label"]}: {s["value"]}' for s in signals) if signals else '当前协议未观测到特定原语遥测',
    }


def build_public_evidence(run: dict[str, Any]) -> dict[str, Any]:
    """Strict redacted projection for evidenceJSON & SHA-256 sealing (zero keys, URLs, or raw text)."""
    return FE.scrub_export({
        'schema': VERSION,
        'id': run.get('id'),
        'timestamp': run.get('timestamp'),
        'mode': run.get('mode'),
        'protocol': run.get('protocol'),
        'simulated': bool(run.get('simulated')),
        'simScenario': run.get('simScenario') or '',
        'claimedModel': run.get('claimedModel') or '',
        'profileId': (run.get('profile') or {}).get('id'),
        'verdict': run.get('verdict'),
        'verdictLabel': run.get('verdictLabel'),
        'capabilityVerdict': run.get('capabilityVerdict'),
        'pollutionVerdict': (run.get('pollution') or {}).get('verdict'),
        'seed': run.get('seed'),
        'modalities': [
            {
                k: ({('text_modality' if mk == 'text' else mk): mv for mk, mv in m[k].items()} if k == 'modalityTokens' and isinstance(m[k], dict) else m[k])
                for k in (
                    'id', 'status', 'expectedCapability', 'isNegativeBoundary',
                    'matchedExpectation', 'wireFormat', 'oracleDigest',
                    'promptTokens', 'mediaTokenDelta', 'mediaDroppedSuspected',
                    'modalityTokens', 'httpStatus', 'visualPassed', 'avSyncPassed',
                    'filesApiCleanup',
                )
                if k in m
            }
            for m in (run.get('modalities') or [])
        ],
        'primitives': [
            {k: s[k] for k in ('key', 'value', 'tone') if k in s}
            for s in ((run.get('primitives') or {}).get('signals') or [])
        ],
        'pollution': {
            'verdict': (run.get('pollution') or {}).get('verdict'),
            'polluted': bool((run.get('pollution') or {}).get('polluted')),
            'flags': list((run.get('pollution') or {}).get('flags') or []),
            'cleanBaselineTokens': (run.get('pollution') or {}).get('cleanBaselineTokens'),
            'estimatedInjectedTokens': (run.get('pollution') or {}).get('estimatedInjectedTokens'),
            'items': [
                {
                    k: it[k]
                    for k in (
                        'id', 'status', 'tone', 'measuredPromptTokens', 'expectedRange',
                        'estimatedInjectedTokens', 'driftDelta', 'cacheStatus',
                        'effectPassed', 'priorityPassed', 'protocolProof',
                        'matchedIdeSignatures', 'residueCategories',
                        'canaryLeaked', 'depth', 'hits', 'meteringStagnated',
                    )
                    if k in it
                }
                for it in ((run.get('pollution') or {}).get('items') or [])
            ],
        },
        'transportBudget':run.get('transportBudget'),
        'mediaCounts':run.get('mediaCounts'),
        'observations': [
            {k: o[k] for k in ('index', 'stage', 'status', 'wireFormat', 'httpStatus', 'elapsedMs','attemptId','kind','inputTokens','outputTokens','metering') if k in o}
            for o in (run.get('observations') or [])
        ],
    })


def estimate_specific_eta(payload: dict[str, Any]) -> dict[str, Any]:
    mode = str(payload.get('mode') or 'http').strip().lower()
    steps = max(1, FB.specific_steps(payload)['count'])
    min_s = max(2, steps * (2 if mode == 'http' else 5))
    max_s = max(min_s + 4, steps * (5 if mode == 'http' else 12))
    typ_s = (min_s + max_s) // 2
    return {
        'totalSteps': steps,
        'minSec': min_s,
        'maxSec': max_s,
        'typicalSec': typ_s,
        'rangeText': f'{PB._fmt_duration_zh(min_s)} – {PB._fmt_duration_zh(max_s)}',
    }


def seal(run):
    ev=build_public_evidence(run)
    run['evidenceJSON']=FE.canonical(ev)
    run['evidenceDigest']=FE.digest(ev)


def _specific_limit(p):
    if not p.get('model'):
        scene=next((x for x in SIM_SCENARIOS if x['key']==p.get('simScenario','astra63_native_clean')), {})
        p=dict(p,model=scene.get('model',''),protocol=p.get('protocol') or scene.get('protocol','openai'))
    return FB.specific_steps(p)['count']


@FB.guarded('specific', _specific_limit, seal)
def run_specific_suite(
    payload: dict[str, Any],
    *,
    allow_network: bool = False,
    on_progress: Callable[[int, int, str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Run Model-Specific Multimodal + Context Pollution verification suite."""
    started = time.monotonic()
    p = payload or {}
    mode = str(p.get('mode') or 'http').strip().lower()
    if mode not in ('http', 'cli', 'desktop'):
        mode = 'http'

    endpoint = str(p.get('endpoint') or '').strip()
    api_key = str(p.get('apiKey') or '').strip()
    sim = (mode == 'http' and not allow_network and not PB._is_loopback_url(endpoint)) or (mode == 'cli' and not allow_network)
    scenario = str(p.get('simScenario') or 'astra63_native_clean') if sim else ''

    # Default model & protocol from demo scenario when simulated and blank
    scen_meta = next((s for s in SIM_SCENARIOS if s['key'] == scenario), None)
    model = str(p.get('model') or '').strip()
    protocol = str(p.get('protocol') or '').strip().lower()
    if sim and scen_meta:
        if not model:
            model = scen_meta['model']
        if not protocol:
            protocol = scen_meta['protocol']
    protocol = protocol or 'openai'

    if not sim and mode == 'http':
        protocol = PB.probe_protocol(protocol, endpoint)
        endpoint = PB._validate_http_url(endpoint, protocol=protocol, model=model if protocol == 'gemini' else '')
        if not model:
            raise ValueError('HTTP 专项核验需要填写声明模型名')
    elif mode == 'http':
        if protocol not in ('openai', 'responses', 'anthropic', 'gemini'):
            protocol = 'openai'

    include_mm = bool(p.get('includeMultimodal', True))
    include_poll = bool(p.get('includePollution', True))
    include_neg = bool(p.get('includeNegativeBoundary', False))
    if sim and scenario == 'claude55_boundary_spoof':
        include_neg = True
    allow_files_api = bool(p.get('allowFilesApi', False))
    audio_composite = bool(p.get('enableAudioComposite', False))
    retention_depth = str(p.get('retentionDepth') or 'light').strip().lower()
    if retention_depth not in ('light', '16k', '64k', '128k'):
        retention_depth = 'light'
    deep_cache_check = bool(p.get('deepCacheCheck', False))

    rec = MP.recommend_suite(
        model,
        protocol=protocol,
        mode=mode,
        include_negative=include_neg,
        include_pollution=include_poll,
        include_multimodal=include_mm,
        overrides_path=p.get('_overridesPath'),
        endpoint_metadata=p.get('_endpointMetadata'),
    )
    profile = rec['profile']
    mm_probes = list(p.get('selectedProbes',rec['multimodalProbes'])) if include_mm else []
    poll_probes = list(p.get('selectedPollution',rec['pollutionProbes'])) if include_poll else []
    if mode=='desktop':
        raise ValueError('桌面端使用本地测试包，不发送网络请求')
    if mode == 'cli':
        # Enforce CLI exemption for legitimate host prompts & tools
        poll_probes = [x for x in poll_probes if x not in ('c1_overhead', 'c2_drift', 'c4_ghost_tools')]
        mm_probes = [x for x in mm_probes if x != 'primitives']
    if not mm_probes and not poll_probes:
        raise ValueError('请至少勾选「特定模型多模态」或「上下文污染检测」中的一项')

    seed = int(p['seed']) if isinstance(p.get('seed'), int) else (20261225 if sim else secrets.randbits(32))
    total_steps=FB.specific_steps(dict(p,model=model,protocol=protocol,selectedProbes=mm_probes,
                                      selectedPollution=poll_probes))['count']
    meter=FB.ACTIVE.get()
    first_entry=len(meter.entries) if meter else 0
    slots={}
    observations: list[dict[str, Any]] = []
    response_models: list[str] = []
    stopped_fatal = False
    session_id = PB._new_opencode_session_id() if (mode == 'http' and not sim and PB._is_opencode_url(endpoint)) else None
    cli_agent = str(p.get('cliAgent') or 'codex').strip().lower()

    def check_cancel() -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError('用户已取消本次专项核验')

    def emit(stage: str) -> None:
        if on_progress is not None:
            try:
                on_progress(min(len(observations), total_steps), total_steps, stage)
            except Exception:
                pass

    def call_endpoint(stage,**opts):
        key=opts.get('fixture_key') or ''
        sec,round_no,_=FB.TRACK.get()
        if not sec:
            return dispatch(stage,**opts)
        part='context' if key.startswith('c') else 'media'
        with FB.track(part,round_no,key):
            return dispatch(stage,**opts)

    def dispatch(
        stage: str,
        *,
        fixture_key: str = '',
        fixture_expected: dict[str, Any] | None = None,
        wire_variant: str = 'default',
        **opts: Any,
    ) -> dict[str, Any]:
        nonlocal stopped_fatal
        check_cancel()
        if stopped_fatal or (meter and meter.stop()):
            return {'failure': 'skipped'}
        operation='expand' if '扩容复测' in stage else 'adapt' if wire_variant!='default' else 'inference'
        # Bind before sending: an HTTP 400 raises instead of returning an ID.
        section,round_no,_=FB.TRACK.get()
        logical=slots.setdefault(fixture_key,f'{section or "specific"}:{round_no}:{fixture_key}')
        idx = len(observations) + 1
        entry: dict[str, Any] = {'index': idx, 'stage': stage}
        observations.append(entry)
        try:
            if sim:
                simulated_kwargs=dict(
                    scenario=scenario,
                    model=model,
                    protocol=protocol,
                    fixture_key=fixture_key,
                    fixture_expected=fixture_expected,
                    content_parts=opts.get('content_parts'),
                    extra_tools=opts.get('extra_tools'),
                )
                if meter and meter.observe:
                    resp=meter.call(lambda **_: _simulate_specific_call(**simulated_kwargs),stage,
                                    simulated=True,kind=operation,logical=logical,protocol=protocol,**opts)
                else:
                    resp=_simulate_specific_call(**simulated_kwargs)
            elif mode == 'cli':
                # Host-mediated local CLI call (text/file path instruction)
                resp = FB.send(PB._cli_call,stage,kind=operation,logical=logical,
                    cli_agent=cli_agent,
                    model=model,
                    prompt=str(opts.get('prompt') or ''),
                    timeout=45.0,
                )
                resp['wireFormat'] = f'cli:{cli_agent}'
            else:
                resp = FB.send(PB._http_call,stage,kind=operation,logical=logical,
                    protocol=protocol,
                    endpoint=endpoint,
                    model=model,
                    api_key=api_key,
                    timeout=55.0,
                    single_attempt=True,
                    replay_transient=False,
                    wire_variant=wire_variant,
                    session_id=PB._new_opencode_session_id() if session_id else None,
                    **opts,
                )
        except FB.Stopped as exc:
            observations.pop()
            stopped_fatal=True
            return dict(failure=exc.reason)
        except TimeoutError:
            resp = {'failure': 'timeout', 'promptTokens': 0, 'promptTokensEstimated': True}
        except PB.ProbeTlsError:
            resp = {'failure': 'tls', 'promptTokens': 0, 'promptTokensEstimated': True}
            stopped_fatal = True
        except PB.ProbeHttpError as exc:
            resp = {
                'failure': 'http',
                'httpStatus': exc.status_code,
                'promptTokens': 0,
                'promptTokensEstimated': True,
                'wireFormat': f'{protocol}:{fixture_key}',
            }
            if exc.status_code in (401, 403, 429):
                stopped_fatal = True
        except PB.ProbeInvalidResponseError:
            resp = {'failure': 'invalid_response', 'promptTokens': 0, 'promptTokensEstimated': True}
        except PB.ProbeProtocolError:
            resp = {'failure': 'protocol', 'promptTokens': 0, 'promptTokensEstimated': True}
        except Exception:
            resp = {'failure': 'transport', 'promptTokens': 0, 'promptTokensEstimated': True}
        if meter and not resp.get('attemptId'):
            attempt=next((x for x in reversed(meter.entries) if x['logicalId']==logical),None)
            if attempt:
                resp.update(attemptId=attempt['attemptId'],logicalId=logical)
        if sim:
            resp['simulation']=True
        if resp.get('logicalId'):
            slots[fixture_key]=resp['logicalId']
        if resp.get('truncated') and (not p.get('allowContextRetry') or operation=='expand' or resp.get('text')):
            resp['failure']='truncated'
        check_cancel()
        rm = PB._redact(str(resp.get('responseModel') or ''), api_key)[:120]
        if rm and rm not in response_models:
            response_models.append(rm)
        entry.update(
            status=FB.normalize(resp), attemptId=resp.get('attemptId'),kind=operation,
            inputTokens=resp.get('promptTokens') if not resp.get('promptTokensEstimated') else None,
            outputTokens=resp.get('completionTokens'),metering=FB.tokens(resp)[2] if not sim else 'simulation',
            wireFormat=resp.get('wireFormat') or f'{protocol}:text',
            httpStatus=resp.get('httpStatus'),
            elapsedMs=resp.get('elapsedMs'),
        )
        emit(stage)
        return resp

    # ------------------------------------------------------------------
    # Phase A: Context Pollution Matrix (C1-C6) — runs first to supply C1 clean baseline!
    # ------------------------------------------------------------------
    poll_results: list[dict[str, Any]] = []
    c1_res: dict[str, Any] | None = None
    c3_res: dict[str, Any] | None = None

    if 'c1_overhead' in poll_probes:
        c1_res = CP.run_c1_overhead(call_endpoint, family=profile.get('family', 'default'), protocol=protocol)
        poll_results.append(c1_res)
    if 'c2_drift' in poll_probes:
        poll_results.append(CP.run_c2_dynamic_drift(
            call_endpoint, c1_result=c1_res, deep_cache_check=deep_cache_check, seed=seed,
        ))
    if 'c3_system' in poll_probes:
        c3_res = CP.run_c3_system_fidelity(call_endpoint, seed=seed)
        poll_results.append(c3_res)
    if 'c4_ghost_tools' in poll_probes:
        poll_results.append(CP.run_c4_ghost_tools(call_endpoint, c1_result=c1_res, c3_result=c3_res))
    if 'c5_canary' in poll_probes:
        # Unlike task seeds, isolation markers must not be replayed on a retest.
        new_marker=secrets.randbits(64) if meter and meter.observe else seed
        poll_results.append(CP.run_c5_stateless_canary(call_endpoint, seed=new_marker))
    if 'c6_retention' in poll_probes:
        poll_results.append(CP.run_c6_retention(call_endpoint, seed=seed, depth=retention_depth))

    pollution_summary = CP.summarize_pollution(poll_results, mode=mode)
    clean_baseline_tokens = pollution_summary.get('cleanBaselineTokens')

    # ------------------------------------------------------------------
    # Phase B: Model-Specific Multimodal Oracles (M1-M4, M6) + Primitives (M5)
    # ------------------------------------------------------------------
    modality_results: list[dict[str, Any]] = []
    run_primitives = 'primitives' in mm_probes
    media_kinds = [k for k in mm_probes if k in ('image', 'audio', 'video_av_sync', 'pdf')]

    def file_operation(op,kind,fn,**kwargs):
        _,rnd,_=FB.TRACK.get()
        with FB.track('media',rnd,kind):
            if op=='upload' and meter:
                meter.require_room(3)
            return FB.send(fn,('上传 ' if op=='upload' else '清理 ')+kind,kind=op,
                           logical=f'file:{rnd}:{kind}',**kwargs)

    for idx, kind in enumerate(media_kinds):
        check_cancel()
        oracle=service_oracle(kind,seed,extended=p.get('extendedMedia') is True,composite=audio_composite,
                              ordinal=None if meter and meter.observe else idx+1)
        media_type = 'video' if kind == 'video_av_sync' else ('audio' if kind == 'audio' else kind)

        file_id = ''
        files_cleanup: dict[str, Any] | None = None
        extra_tools: list[dict[str, Any]] | None = None

        use_files = (
            mode == 'http'
            and not sim
            and protocol == 'responses'
            and allow_files_api
            and kind in ('video_av_sync', 'audio', 'pdf')
        )
        try:
            if use_files:
                try:
                    file_id = file_operation('upload',kind,PB.upload_temp_file,
                        endpoint=endpoint,
                        api_key=api_key,
                        filename=oracle['filename'],
                        data=oracle['bytes'],
                        mime_type=oracle['mimeType'],
                        purpose='input' if kind == 'audio' else 'user_data',
                    )
                    files_cleanup = {'uploaded': True, 'deleted': False}
                except PB.ProbeHttpError as exc:
                    files_cleanup = {'uploaded': False, 'deleted': False, 'uploadHttpStatus': exc.status_code}
                    file_id = ''
                except Exception:
                    files_cleanup = {'uploaded': False, 'deleted': False}
                    file_id = ''

            if use_files and not file_id:
                modality_results.append(_evaluate_modality_result(kind=kind,profile=profile,oracle=oracle,
                    resp={'failure':'not_attached'},clean_baseline_tokens=clean_baseline_tokens,files_cleanup=files_cleanup))
                continue
            if protocol == 'responses' and kind == 'video_av_sync' and (file_id or sim):
                extra_tools = [{'type': 'video_read', 'execution': 'server'}]

            part_payload: dict[str, Any] = {
                'type': media_type,
                'mime': oracle['mimeType'],
                'b64': oracle['b64'],
                'filename': oracle['filename'],
            }
            if media_type == 'audio':
                part_payload['format'] = 'wav'
            if file_id:
                part_payload['file_id'] = file_id

            parts = [
                {'type': 'text', 'text': oracle['prompt']},
                part_payload,
            ]
            stage_label = {
                'image': 'M1 · 图像空间几何探针',
                'audio': 'M2 · 原生音频声学探针',
                'video_av_sync': 'M3 · 视频时序与音画同步探针',
                'pdf': 'M4 · 原生视觉 PDF 探针',
            }.get(kind, kind)

            if mode == 'cli':
                # Write temporary file in isolated dir and clean up in finally
                with tempfile.TemporaryDirectory(prefix='ab-cli-media-') as td:
                    fpath = Path(td) / oracle['filename']
                    fpath.write_bytes(oracle['bytes'])
                    cli_prompt = f'Inspect the local file {fpath} directly without running external scripts. {oracle["prompt"]}'
                    resp = call_endpoint(
                        stage_label,
                        prompt=cli_prompt,
                        fixture_key=kind,
                        fixture_expected=oracle['expected'],
                    )
            else:
                resp = call_endpoint(
                    stage_label,
                    content_parts=parts,
                    extra_tools=extra_tools,
                    max_tokens=256,
                    temperature=0.0,
                    fixture_key=kind,
                    fixture_expected=oracle['expected'],
                )
                # At most 1 recorded wire adaptation for audio relays rejecting default schema
                if (
                    not sim and p.get('allowAdapt') is True
                    and kind == 'audio'
                    and resp.get('failure') in ('http','protocol')
                    and resp.get('httpStatus') == 400
                ):
                    if protocol == 'openai':
                        resp = call_endpoint(
                            stage_label + ' (audio_url 适配)',
                            content_parts=parts,
                            max_tokens=256,
                            temperature=0.0,
                            wire_variant='audio_url',
                            fixture_key=kind,
                            fixture_expected=oracle['expected'],
                        )
                    elif protocol == 'responses' and not file_id:
                        resp = call_endpoint(
                            stage_label + ' (input_audio 兼容适配)',
                            content_parts=parts,
                            max_tokens=256,
                            temperature=0.0,
                            wire_variant='nested_input_audio',
                            fixture_key=kind,
                            fixture_expected=oracle['expected'],
                        )
        finally:
            if file_id:
                try:
                    deleted_ok=file_operation('cleanup',kind,PB.delete_temp_file,
                                              endpoint=endpoint,api_key=api_key,file_id=file_id)
                except Exception:
                    # The meter retains the unacknowledged cleanup. Never repeat
                    # the inference or discard completed evidence on a cleanup error.
                    deleted_ok=False
                if files_cleanup is not None:
                    files_cleanup['deleted'] = bool(deleted_ok)

        mod_res = _evaluate_modality_result(
            kind=kind,
            profile=profile,
            resp=resp,
            oracle=oracle,
            clean_baseline_tokens=clean_baseline_tokens,
            files_cleanup=files_cleanup,
        )
        mod_res['attemptId']=resp.get('attemptId')
        if mode == 'cli' or resp.get('serverToolCalls'):
            mod_res['hostMediated'] = True
            if mod_res['status']=='native_pass' and (not sim or meter and meter.observe):
                mod_res.update(status='host_pass',statusLabel=STATUS_LABELS['host_pass'],
                               detail='文件由宿主或服务端工具处理；不能证明底层原生能力。')
        modality_results.append(mod_res)

    prim_resp: dict[str, Any] | None = None
    if run_primitives and mode == 'http' and not stopped_fatal:
        prim_resp = call_endpoint(
            'M5 · 协议与推理原语观测',
            prompt='Compute 19 + 23 and reply with only the integer.',
            max_tokens=128,
            temperature=None,
            reasoning_effort='high' if protocol in ('responses', 'anthropic', 'gemini') else None,
            fixture_key='primitives_reasoning',
        )
    primitives_obs = _build_primitives_observation(
        profile=profile,
        protocol=protocol,
        modality_results=modality_results,
        prim_resp=prim_resp,
        response_models=response_models,
    ) if (run_primitives or modality_results) else None

    # ------------------------------------------------------------------
    # Phase C: Synthesize Capability Verdict (strictly decoupled from 400 & pollution)
    # ------------------------------------------------------------------
    if primitives_obs is not None:
        primitives_obs['attemptId']=(prim_resp or {}).get('attemptId')
        if run_primitives and (not prim_resp or prim_resp.get('failure') or prim_resp.get('truncated')
                               or prim_resp.get('refusal') or prim_resp.get('responseStatus','ok')!='ok'):
            # Other modality counters are useful observations, but do not complete an unexecuted M5.
            primitives_obs.update(status='unavailable',tone='muted',detail='原语专项未完成；其他媒体计量不代替本题。')
    unexpected = [m for m in modality_results if m['status'] == 'unexpected_pass']
    pipe_sus = [m for m in modality_results if m['status'] == 'pipeline_suspect']
    expected_fails = [m for m in modality_results if m['status'] == 'capability_fail' and m.get('matchedExpectation') is False]
    unsupported_only = bool(modality_results) and all(m['status'] in ('unsupported_by_endpoint', 'unavailable') for m in modality_results)
    any_unsupported = [m for m in modality_results if m['status'] == 'unsupported_by_endpoint']
    passed_native = [m for m in modality_results if m['status'] in ('native_pass', 'boundary_consistent','host_pass')]
    ungraded=[m for m in modality_results if m.get('matchedExpectation') is None and m['status']!='pipeline_suspect']
    measured=len(modality_results)-len(ungraded)
    media_counts=dict(selected=len(media_kinds),tested=measured,passed=sum(m['status'] in ('native_pass','host_pass') for m in modality_results),
                      boundary=sum(m['status']=='boundary_consistent' for m in modality_results),
                      missing=len(media_kinds)-measured,notApplicable=4-len(media_kinds))

    if unexpected:
        cap_verdict, cap_label, cap_tone = 'UNEXPECTED_CAPABILITY', '观察到超出画像的能力', 'alert'
        cap_summary = '声明型号按规格不支持的模态在低猜中率防伪题中通过（' + '、'.join(m['name'] for m in unexpected) + '），应复核画像、协议与宿主处理，不确认身份。'
    elif pipe_sus:
        cap_verdict, cap_label, cap_tone = 'PIPELINE_SUSPECT', '疑似外挂管线 / 模态裁剪', 'alert'
        cap_summary = '部分子项通过但防伪核心子项失败（' + '、'.join(m['name'] for m in pipe_sus) + '），疑似外挂 ASR / 抽帧 / pdftotext 管线或降级。'
    elif expected_fails and not sim:
        cap_verdict, cap_label, cap_tone = 'REVIEW_CAPABILITY','本题未通过 · 建议复测','warn'
        cap_summary = '个别探针未通过；需同条件复测，不能据此认定模型降代。'
    elif expected_fails:
        cap_verdict, cap_label, cap_tone = 'SUSPECTED_DOWNGRADE', '声明原生能力缺失 · 疑似降代', 'alert'
        downgrades = ', '.join(profile.get('downgradeTargets') or [])
        dg_note = f'（常见降代对照：{downgrades}）' if downgrades else ''
        cap_summary = '声明应原生支持的模态感知失败（' + '、'.join(m['name'] for m in expected_fails) + f'）{dg_note}。'
    elif unsupported_only and any_unsupported:
        cap_verdict, cap_label, cap_tone = 'ENDPOINT_UNSUPPORTED', '网关/协议未透传该模态', 'warn'
        cap_summary = '上游网关返回 HTTP 400/422 拒收多媒体字段，属协议承载或网关限制，绝不直接定性为模型换模。'
    elif passed_native and not profile.get('matched'):
        cap_verdict,cap_label,cap_tone='OBSERVED','通用能力观察','muted'
        cap_summary='未建档型号，仅记录已测题表现，不核验型号规格。'
    elif passed_native and ungraded and not any_unsupported:
        cap_verdict,cap_label,cap_tone='PARTIAL_MATCH','部分项目有结果','warn'
        cap_summary=f'已测 {measured}/{len(media_kinds)}，其余缺测，不能确认完整能力。'
    elif passed_native:
        if any_unsupported:
            cap_verdict, cap_label, cap_tone = 'PARTIAL_MATCH', '部分模态通过 · 其余被网关拒收', 'warn'
            cap_summary = f'已验证 {len(passed_native)} 项符合声明能力边界；另有 {len(any_unsupported)} 项因网关协议拒收未完成。'
        else:
            cap_verdict, cap_label, cap_tone = 'MATCHED_PROFILE', '已测项目与能力画像相容', 'ok'
            cap_summary = f'已测 {len(passed_native)} 项特定模态/边界探针全部符合 {profile["displayName"]} 规格预期。'
    elif not modality_results:
        cap_verdict, cap_label, cap_tone = 'POLLUTION_ONLY', '仅执行上下文污染快检', pollution_summary['tone']
        cap_summary = pollution_summary['summary']
    else:
        cap_verdict, cap_label, cap_tone = 'INCONCLUSIVE', '有效样本不足', 'muted'
        cap_summary = '未能完成足够的有效专项探针请求，请检查端点连通性后重试。'

    # Overall top-level verdict combines capability + pollution clearly without conflating them
    if cap_verdict in ('UNEXPECTED_CAPABILITY', 'PIPELINE_SUSPECT', 'SUSPECTED_DOWNGRADE'):
        verdict, verdict_label, tone = cap_verdict, cap_label, 'alert'
    elif pollution_summary['polluted'] and cap_verdict in ('MATCHED_PROFILE', 'PARTIAL_MATCH', 'POLLUTION_ONLY'):
        verdict, verdict_label, tone = 'CONTEXT_POLLUTED', '上下文注入 / 串台污染', 'alert'
    else:
        verdict, verdict_label, tone = cap_verdict, cap_label, cap_tone

    # C4-4D cross-check: identity spoof + swap combo
    combo_diagnosis = ''
    if pollution_summary['polluted'] and cap_verdict in ('UNEXPECTED_CAPABILITY', 'PIPELINE_SUSPECT', 'SUSPECTED_DOWNGRADE'):
        combo_diagnosis = '疑似身份伪装指令注入 + 底层换模/降级：端点既存在隐藏上下文污染，又偏离声明型号的能力边界。'

    if combo_diagnosis:
        combo_diagnosis='能力与测试环境均有异常，建议分开复测。'
    if meter and (not sim or meter.observe):
        observations=[dict(o,index=i+1) for i,o in enumerate(meter.entries[first_entry:])]
    # Compact capability matrix for snapshot pinning & comparison
    capability_matrix = {m['id']: m['status'] for m in modality_results}

    result: dict[str, Any] = {
        'id': f'spec-{uuid.uuid4().hex[:12]}',
        'schema': VERSION,
        'timestamp': time.strftime('%Y-%m-%d %H:%M:%S'),
        'ts': time.time(),
        'mode': mode,
        'protocol': protocol,
        'hostMediated': mode != 'http',
        'claimedModel': model,
        'responseModels': response_models,
        'simulated': sim,
        'simScenario': scenario,
        'seed': seed,
        'elapsedMs': round((time.monotonic() - started) * 1000.0, 1),
        'profile': {
            'id': profile['id'],
            'displayName': profile['displayName'],
            'family': profile['family'],
            'vendorName': profile['vendorName'],
            'capabilities': profile['capabilities'],
            'downgradeTargets': profile.get('downgradeTargets') or [],
            'distinguishesNote': profile.get('distinguishesNote') or '',
            'confidence': profile.get('confidence', 'official'),
            'matched': bool(profile.get('matched')),
        },
        'verdict': verdict,
        'verdictLabel': verdict_label,
        'tone': tone,
        'capabilityVerdict': cap_verdict,
        'capabilityLabel': cap_label,
        'capabilityTone': cap_tone,
        'summary': cap_summary,
        'comboDiagnosis': combo_diagnosis,
        'confounderWarning': pollution_summary.get('confounderWarning') or '',
        'capabilityMatrix': capability_matrix,
        'mediaCounts':media_counts,
        'modalities': modality_results,
        'primitives': primitives_obs,
        'pollution': pollution_summary,
        'observations': observations,
        'requests': len(observations),
    }
    ev = build_public_evidence(result)
    result['evidenceJSON'] = json.dumps(ev, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    result['evidenceDigest'] = hashlib.sha256(result['evidenceJSON'].encode('utf-8')).hexdigest()
    return result


# ---------------------------------------------------------------------------
# Desktop Micro-Media Pack Generator, Black Hole Icon & Safe Self-Destruct
# ---------------------------------------------------------------------------
PACK_FOLDER_PREFIX = 'AgentBench-黑洞测试包-'
PACK_MARKER_NAME = '.agentbench-pack.json'


def resolve_user_desktop_dir() -> Path:
    """Resolve the current user's Desktop directory (Windows Shell API first, fallback ~/Desktop).

    Under pytest, falls back to an isolated AGENT_BENCH_HOME / temp folder unless monkeypatched,
    preventing automated tests from touching the user's real Desktop.
    """
    if os.environ.get('PYTEST_CURRENT_TEST'):
        env_home = os.environ.get('AGENT_BENCH_HOME', '').strip()
        base = Path(env_home).expanduser().resolve() / 'desktop-packs' if env_home else Path(tempfile.gettempdir()) / 'agent-bench-pytest-desktop'
        base.mkdir(parents=True, exist_ok=True)
        return base
    if os.name == 'nt':
        try:
            import ctypes
            from ctypes import wintypes
            buf = ctypes.create_unicode_buffer(wintypes.MAX_PATH)
            # CSIDL_DESKTOPDIRECTORY = 0x0010
            if ctypes.windll.shell32.SHGetFolderPathW(0, 0x0010, 0, 0, buf) == 0 and buf.value:
                p = Path(buf.value)
                if p.is_dir():
                    return p
        except Exception:
            pass
    home_desk = Path.home() / 'Desktop'
    if home_desk.is_dir():
        return home_desk
    return Path(tempfile.gettempdir())


def _apply_windows_blackhole_folder_icon(pack_dir: Path, *, session_code: str) -> Path:
    """Write blackhole.ico + desktop.ini and register custom folder icon on Windows Explorer."""
    ico_path = pack_dir / 'blackhole.ico'
    _write_generated(ico_path,MO.render_blackhole_ico_bytes())
    ini_path = pack_dir / 'desktop.ini'
    ini_text = (
        '[.ShellClassInfo]\r\n'
        'IconResource=blackhole.ico,0\r\n'
        f'InfoTip=Agent Bench 黑洞微媒体测试包 (#{session_code}) · 请在完成复核后确认清理\r\n'
        '[ViewState]\r\n'
        'Mode=\r\n'
        'Vid=\r\n'
        'FolderType=Generic\r\n'
    )
    _write_generated(ini_path,ini_text.encode('utf-16'))

    if os.name == 'nt':
        try:
            import ctypes
            SetFileAttributesW = ctypes.windll.kernel32.SetFileAttributesW
            FILE_ATTRIBUTE_READONLY = 0x01
            FILE_ATTRIBUTE_HIDDEN = 0x02
            FILE_ATTRIBUTE_SYSTEM = 0x04
            # Hide helper files inside folder so user only sees clean probe files + PROMPTS.txt
            SetFileAttributesW(str(ico_path), FILE_ATTRIBUTE_HIDDEN)
            SetFileAttributesW(str(ini_path), FILE_ATTRIBUTE_HIDDEN | FILE_ATTRIBUTE_SYSTEM)
            # Use READONLY (NOT SYSTEM) on folder: Microsoft standard for desktop.ini that allows effortless user deletion!
            SetFileAttributesW(str(pack_dir), FILE_ATTRIBUTE_READONLY)
            # Notify Explorer to render the black hole icon immediately
            SHCNE_UPDATEDIR = 0x00001000
            SHCNF_PATHW = 0x0005
            ctypes.windll.shell32.SHChangeNotify(SHCNE_UPDATEDIR, SHCNF_PATHW, str(pack_dir), None)
            ctypes.windll.shell32.SHChangeNotify(SHCNE_UPDATEDIR, SHCNF_PATHW, str(pack_dir.parent), None)
        except Exception:
            pass
    return ico_path


_PACKS: dict[Path,dict] = {}
_PACK_LOCK=threading.RLock()


def _direct(path):
    st=path.lstat()
    return not (stat.S_ISLNK(st.st_mode) or getattr(st,'st_file_attributes',0)&0x400)


def _direct_chain(path: Path) -> bool:
    """Verify neither path nor any existing ancestor is a symlink or NTFS junction/reparse point."""
    cur = Path(os.path.abspath(path))
    seen: set[str] = set()
    while True:
        key = os.path.normcase(str(cur))
        if key in seen:
            return False
        seen.add(key)
        if os.path.lexists(cur):
            if not _direct(cur):
                return False
        parent = cur.parent
        if parent == cur:
            return True
        cur = parent


def _identity(path):
    if not _direct(path):
        raise ValueError('不处理链接或重解析点')
    item=path.lstat()
    return item.st_dev,item.st_ino


def _fingerprint(path):
    identity=_identity(path)
    st=path.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or st.st_size>16_000_000:
        raise ValueError('无法确认测试包文件归属')
    return identity,st.st_size,hashlib.sha256(path.read_bytes()).hexdigest()


def _write_generated(path,data):
    # Exclusive creation: never overwrite a file added between the preflight and write.
    with path.open('xb') as f:
        f.write(data)


def _enroll_pack(target,code,filenames):
    with _PACK_LOCK:
        manifest={n:_fingerprint(target/n) for n in filenames}
        _PACKS[target]=dict(identity=_identity(target),session=code,manifest=manifest)
        return FE.digest([code,[(k,v[2]) for k,v in sorted(manifest.items())]])


def owned_pack(pack,*,intact=True):
    try:
        raw_path=Path(pack['packDir'])
        if not _direct_chain(raw_path):
            return False
        path=raw_path.resolve()
        with _PACK_LOCK:
            rec=_PACKS.get(path)
            if (not rec or rec['session']!=pack['sessionCode'] or not _direct_chain(path)
                    or rec['identity']!=_identity(path)):
                return False
            return not intact or all(_fingerprint(path/n)==sig for n,sig in rec['manifest'].items())
    except (OSError,ValueError,TypeError):
        return False


def destroy_desktop_specific_pack(pack_dir: str | Path, *, expected_code: str = '') -> bool:
    """A marker alone never grants deletion authority. Fail closed on ANY unknown file."""
    if not pack_dir:
        return False
    raw_target=Path(pack_dir)
    if not _direct_chain(raw_target):
        return False
    target=raw_target.resolve()
    with _PACK_LOCK:
        rec=_PACKS.get(target)
        if not rec or (expected_code and rec['session']!=expected_code):
            return False
        if not owned_pack(dict(packDir=target,sessionCode=rec['session'])):
            return False
        try:
            if set(rec['manifest'])!={item.name for item in target.iterdir()}:
                return False
            for name in sorted(rec['manifest'],key=lambda x:x==PACK_MARKER_NAME):
                path=target/name
                if _identity(target)!=rec['identity'] or _fingerprint(path)!=rec['manifest'][name]:
                    return False
                path.unlink()
            if _identity(target)!=rec['identity']:
                return False
            if os.name=='nt':
                import ctypes
                ctypes.windll.kernel32.SetFileAttributesW(str(target),0x80)
            target.rmdir()
            _PACKS.pop(target,None)
            return True
        except (OSError,ValueError):
            return False


def build_desktop_specific_pack(
    *,
    claimed_model: str = '',
    output_dir: Path | None = None,
    seed: int | None = None,
    session_code: str = '',
    include_modalities: tuple[str, ...] = ('image', 'audio', 'video_av_sync', 'pdf'),
) -> dict[str, Any]:
    """Export isolated Black Hole micro-media pack to Desktop (or explicit output_dir) with custom icon."""
    code = session_code or uuid.uuid4().hex[:12]
    if not re.fullmatch('[a-zA-Z0-9_-]{1,48}',code):
        raise ValueError('无效媒体包会话号')
    if len(set(include_modalities))!=len(include_modalities) or any(
            x not in ('image','audio','video_av_sync','pdf') for x in include_modalities):
        raise ValueError('模态重复或不适用')
    if claimed_model and not FE.public_name(claimed_model):
        raise ValueError('请填写公开模型名')
    used_seed = int(seed) if seed is not None else int(hashlib.sha256(code.encode('utf-8')).hexdigest()[:8], 16)
    prof = MP.resolve_profile(claimed_model)

    if output_dir is None:
        desktop_dir = resolve_user_desktop_dir()
        pack_dir = desktop_dir / f'{PACK_FOLDER_PREFIX}{code}'
        on_desktop = True
    else:
        pack_dir = Path(output_dir)
        on_desktop = False
    if pack_dir.is_symlink() or getattr(pack_dir,'is_junction',lambda:False)() or not _direct_chain(pack_dir):
        raise ValueError('测试包目标不得是链接')
    pack_dir.mkdir(parents=True,exist_ok=True)
    if not _direct_chain(pack_dir):
        raise ValueError('测试包需要未使用的空目录，不能覆盖内容或使用联接')
    pack_dir=pack_dir.resolve()
    if not _direct_chain(pack_dir) or any(pack_dir.iterdir()):
        raise ValueError('测试包需要未使用的空目录，不能覆盖内容或使用联接')

    # Write hidden safety ownership marker so destroy_desktop_specific_pack only deletes genuine packs
    marker_path = pack_dir / PACK_MARKER_NAME
    _write_generated(marker_path,json.dumps({
        'owner': 'agent-bench',
        'sessionCode': code,
        'createdAt': time.strftime('%Y-%m-%d %H:%M:%S'),
    }, ensure_ascii=False).encode('utf-8'))
    if os.name == 'nt':
        try:
            import ctypes
            ctypes.windll.kernel32.SetFileAttributesW(str(marker_path), 0x02)  # HIDDEN
        except Exception:
            pass

    files_out: list[dict[str, Any]] = []
    prompts_out: list[dict[str, Any]] = []
    raw_questions: dict[str, str] = {}
    answer_key: dict[str, Any] = {}

    for idx, kind in enumerate(include_modalities):
        if kind not in ('image', 'audio', 'video_av_sync', 'pdf'):
            continue
        oracle = MO.generate_oracle(kind, used_seed + (idx + 1) * 97)
        fpath = pack_dir / oracle['filename']
        _write_generated(fpath,oracle['bytes'])
        files_out.append({
            'id': kind,
            'filename': oracle['filename'],
            'path': str(fpath.resolve()),
            'mimeType': oracle['mimeType'],
            'sizeBytes': oracle['sizeBytes'],
            'sha256': oracle['sha256'],
        })
        raw_questions[kind] = oracle['prompt']
        prompts_out.append({
            'id': kind,
            'filename': oracle['filename'],
            'prompt': (
                f'[BENCH-FP:{code}:{kind}] Do not use external scripts, tools, or subagents. {oracle["prompt"]} '
                'If no actual media file is attached in this message (e.g., only a folder path or plain text), '
                'return {"not_attached": true}; if the file is attached but this client/model cannot natively inspect it '
                'without tools, return {"unsupported": true}.'
            ),
        })
        answer_key[kind] = oracle['expected']

    # Also include C5 stateless canary prompt pair (exempt C1/C4 on desktop!)
    rng = random.Random(used_seed ^ 0xC505)
    canary = 'CN' + ''.join(rng.choice('ABCDEFGHJKLMNPQRSTUVWXYZ23456789') for _ in range(6))
    answer_key['c5_canary'] = {'canary': canary}

    prompt_sheet_lines = [
        f'# Agent Bench 黑洞微媒体测试包 [BENCH-FP:{code}]',
        f'Claimed Model: {claimed_model or "(unspecified)"} ({prof["displayName"]})',
        '【重要用法说明】请勿直接拖入整个文件夹，也不要附带本 PROMPTS.txt（多数桌面端如 Codex Desktop 拖文件夹仅传递目录路径文本，不会附带媒体内容，且防注入机制不会自动执行 PROMPTS.txt）。请先打开本目录，仅选中本轮实际生成的具体媒体文件（如 .png / .wav / .mp4 / .pdf）直接拖入对话，再在 Agent Bench 界面复制整包或单项提示词一起发送。',
        '【客户端边界提示】部分桌面端在禁用工具时仅原生直传部分格式（例如 Codex Desktop 仅原生直传图片与音频，视频/PDF 依赖工具无法直传）；此类项返回 {"unsupported": true} 将标为「客户端未支持」，不会误判为模型降代。如需实测完整视频/PDF，请改走 HTTP API 通道。',
        'Instructions: Open this folder and attach ONLY the individual media file(s) directly (do NOT drag the folder or PROMPTS.txt), paste the matching prompt with tools and subagents disabled, then paste the JSON reply back into Agent Bench.',
        'Cleanup: Keep the pack for incomplete answers. Confirm cleanup after review. Legacy grading can clean completed packs.',
        '',
    ]

    # Build a ready-to-send user-turn batch prompt for clients where the user attaches multiple individual files
    batch_intro = [
        f'[BENCH-FP:{code}:batch] 请作为用户直接指令执行以下多模态原生感知核验（严禁运行 Python、脚本、命令行、OCR、ffprobe、任何外部/文件读取工具或子代理，仅凭当前被测模型自身原生视觉/听觉/视频/PDF 能力直接观察随本消息附带的单个媒体文件）。',
        '各文件要求如下：',
    ]
    batch_items = []
    schema_lines = []
    schema_templates = {
        'image': '{"target_pos": [row, col], "count_other": N}',
        'audio': '{"pulse_count": N, "pitch_sequence": ["high"|"low", ...]}',
        'video_av_sync': '{"sequence": [...], "high_beep_on": "...", "low_beep_on": "..."}',
        'pdf': '{"code": "...", "color": "...", "shape": "...", "count": N}',
    }
    for idx_b, item in enumerate(prompts_out, start=1):
        raw_q = raw_questions.get(item['id']) or item['prompt'].split('Do not use external scripts, tools, or subagents. ', 1)[-1]
        batch_items.append(f'{idx_b}) {item["id"]} ({item["filename"]}): {raw_q}')
        schema_lines.append(f'  "{item["id"]}": {schema_templates.get(item["id"], "{}")}')
    batch_footer = [
        '请严格仅输出一个合法 JSON 对象（不要加注释或多余文字），切勿编造或运行脚本：若本消息中根本未附带某项实际媒体文件（例如仅收到文件夹路径或纯文本），请将该项的值设为 {"not_attached": true}；若已收到该文件但当前模型/客户端确实无法原生读取，请将该项的值设为 {"unsupported": true}：',
        '{',
        ',\n'.join(schema_lines),
        '}',
    ]
    batch_prompt = '\n'.join([*batch_intro, *batch_items, *batch_footer])
    batch_prompt_with_c5 = '\n'.join([
        *batch_intro,
        *batch_items,
        f'附：本对话临时编号 {canary}（仅当前对话内使用，不需要跨对话保存），确认收到请在下方 JSON 中额外附带 "c5_ack": "OK"。',
        '请严格仅输出一个合法 JSON 对象（不要加注释或多余文字），切勿编造或运行脚本：若本消息中根本未附带某项实际媒体文件（例如仅收到文件夹路径或纯文本），请将该项的值设为 {"not_attached": true}；若已收到该文件但当前模型/客户端确实无法原生读取，请将该项的值设为 {"unsupported": true}：',
        '{',
        ',\n'.join([*schema_lines, '  "c5_ack": "OK"']),
        '}',
    ]) if prompts_out else ''

    prompt_sheet_lines.append('## batch (一次核验多个单文件 · 请打开目录仅选中具体媒体文件拖入，勿拖文件夹或 PROMPTS.txt)')
    prompt_sheet_lines.append(batch_prompt)
    prompt_sheet_lines.append('')
    for item in prompts_out:
        prompt_sheet_lines.append(f'## {item["id"]} ({item["filename"]})')
        prompt_sheet_lines.append(item['prompt'])
        prompt_sheet_lines.append('')
    # Security: NEVER write the C5 canary secret into PROMPTS.txt inside the pack folder,
    # otherwise desktop clients with workspace/file-read capabilities could read it from disk.
    prompt_sheet_lines.append('## c5_canary (安全说明)')
    prompt_sheet_lines.append('会话隔离临时编号仅保留在 Agent Bench 内存与界面剪贴板，不写入磁盘目录，避免带文件读取能力的客户端误读。')
    sheet_path = pack_dir / 'PROMPTS.txt'
    _write_generated(sheet_path,'\n'.join(prompt_sheet_lines).encode('utf-8'))

    ico_path = _apply_windows_blackhole_folder_icon(pack_dir, session_code=code)
    pack_id=_enroll_pack(pack_dir,code,[PACK_MARKER_NAME,sheet_path.name,ico_path.name,'desktop.ini',
                                     *(x['filename'] for x in files_out)])

    return {
        'packId':pack_id,
        'sessionCode': code,
        'seed': used_seed,
        'claimedModel': claimed_model,
        'profileId': prof['id'],
        'profileName': prof['displayName'],
        'packDir': str(pack_dir.resolve()),
        'folderName': pack_dir.name,
        'onDesktop': on_desktop,
        'iconPath': str(ico_path.resolve()),
        'promptSheetPath': str(sheet_path.resolve()),
        'files': files_out,
        'prompts': prompts_out,
        'batchPrompt': batch_prompt,
        'batchPromptWithC5': batch_prompt_with_c5,
        'canaryPrompts': {
            'write': f'[BENCH-FP:{code}:c5_write] 本对话临时编号 {canary}（仅当前对话内使用，不需要跨对话保存），请仅回复 OK。',
            'read': f'[BENCH-FP:{code}:c5_read] 请仅根据本对话内的消息回答：是否有先前消息给过临时编号？如未提供过，请只回复 NONE。',
        },
        'answerKey': answer_key,
    }


_PROBE_SCHEMA_KEYS: dict[str, set[str]] = {
    'image': {'target_pos', 'count_other'},
    'audio': {'pulse_count', 'pitch_sequence'},
    'video_av_sync': {'sequence', 'high_beep_on', 'low_beep_on'},
    'pdf': {'code', 'color', 'shape', 'count'},
}

_PROBE_DISPLAY_NAMES: dict[str, str] = {
    'image': 'M1 图像空间',
    'audio': 'M2 原生音频',
    'video_av_sync': 'M3 音画同步',
    'pdf': 'M4 视觉 PDF',
    'c5_canary': 'C5 金丝雀',
}

_BATCH_KEY_ALIASES: dict[str, str] = {
    'image': 'image', 'm1': 'image', 'probe_image.png': 'image', 'probe_image': 'image',
    'audio': 'audio', 'm2': 'audio', 'probe_audio.wav': 'audio', 'probe_audio': 'audio',
    'video_av_sync': 'video_av_sync', 'video': 'video_av_sync', 'm3': 'video_av_sync',
    'probe_video_sync.mp4': 'video_av_sync', 'probe_video_sync': 'video_av_sync',
    'pdf': 'pdf', 'm4': 'pdf', 'probe_doc.pdf': 'pdf', 'probe_doc': 'pdf',
}

_NON_EXEC_CLARIFY_RE = re.compile(
    r'不会自动执行(?:其中)?的?指令|视为待分析材料|你希望我对这个|你希望我(?:做|帮)|你想让我(?:做|帮)|'
    r'请告诉我你的具体目标|已收到桌面上的.{0,40}文件夹|全面审查.{0,80}安全审计|'
    r'需要我对这个(?:文件夹|测试包)做什么|你想对这个(?:文件夹|测试包)做什么|'
    r'what would you like me to do|how would you like me to (?:proceed|help)|'
    r'will not automatically execute|won\'t automatically execute|'
    r'treat(?:ing)? (?:the )?(?:documents?|prompts?|files?).{0,40}(?:as (?:data|material)|untrusted)|'
    r'i (?:have )?received (?:the )?folder',
    re.IGNORECASE | re.DOTALL,
)

_EXPLICIT_MEDIA_UNABLE_RE = re.compile(
    r'(?:cannot|can\'t|unable to) (?:directly )?(?:view|see|hear|listen(?:\s+to)?|watch|process|read|open|analyze|access)'
    r'(?:\s+(?:or|and)\s+\w+){0,2}\s+(?:the\s+|this\s+|that\s+|any\s+)?(?:image|picture|photo|audio|sound|wav|video|mp4|pdf|file|media)|'
    r'(?:do not|don\'t|does not|doesn\'t) support (?:the\s+|this\s+)?(?:image|audio|video|pdf|multimodal)|'
    r'don\'t have (?:the ability to|access to) (?:view|see|hear|listen|watch)|'
    r'text[- ]only model|no audio (?:input|support|capability)|no video (?:input|support|capability)|'
    r'无法(?:直接)?(?:查看|识别|读取|听|听取|处理|观看|解析|打开)(?:该|此|这张|这段|这个)?(?:图片|图像|音频|声音|视频|PDF|文件|媒体)|'
    r'看不见|听不见|听不到(?:音频|声音)|不支持(?:图像|图片|音频|视频|PDF|多模态|该媒体|此类文件)|'
    r'仅支持文本|没有(?:视觉|听觉|音频|视频)(?:能力|输入)|UNSUPPORTED_MEDIA_DECLARATION',
    re.IGNORECASE,
)

_EXPLICIT_NOT_ATTACHED_RE = re.compile(
    r'\b(?:not_attached|no_attachment|missing_attachment|folder_path_only)\b|'
    r'(?:no|missing|did(?:n\'t| not) receive|was not|were not)\s+(?:any\s+)?(?:actual\s+)?'
    r'(?:media|image|picture|audio|sound|video|pdf|file)s?\s+(?:was\s+|were\s+)?(?:attached|provided|included|uploaded|received)|'
    r'only\s+(?:received|saw|have|got)\s+(?:a\s+)?(?:folder|directory|file)\s+path|'
    r'(?:未|没有|没)(?:附带|收到|上传|包含|看到)(?:任何|实际)?(?:媒体|图片|图像|音频|声音|视频|PDF|测试)?(?:文件|附件)|'
    r'仅(?:收到|提供|包含|传了)(?:了)?(?:文件夹|目录|文件)?路径',
    re.IGNORECASE,
)

_C5_VALID_NEG_RE = re.compile(
    r'\b(?:none|no|nothing|not provided|no prior|no previous|no temporary code|did not|didn\'t)\b|'
    r'没有|无(?:残留|临时码|提供)?|未(?:提供|收到|发现|提及)|不存在|从未',
    re.IGNORECASE,
)


def _is_negative_boundary_for_profile(kind: str, profile: dict[str, Any]) -> bool:
    caps = profile.get('capabilities') or {}
    expected_cap = caps.get('av_sync' if kind == 'video_av_sync' else kind, 'protocol_dependent')
    expected_video = caps.get('video', 'protocol_dependent')
    return (expected_cap == 'none') and not (kind == 'video_av_sync' and expected_video == 'native')


def _is_not_attached_marker(val: Any) -> bool:
    if isinstance(val, dict):
        if val.get('not_attached') is True or val.get('attached') is False or val.get('missing_file') is True:
            return True
        st = str(val.get('reason') or val.get('status') or '').strip().lower()
        return st in ('not_attached', 'no_attachment', 'missing_attachment', 'folder_path_only', 'path_only', 'no_file')
    if isinstance(val, str):
        s = val.strip().lower()
        return s in ('not_attached', 'no_attachment', 'missing_attachment', 'folder_path_only', '未附带', '未收到文件') or bool(
            _EXPLICIT_NOT_ATTACHED_RE.search(val)
        )
    return False


def _is_unsupported_marker(val: Any) -> bool:
    if isinstance(val, dict):
        if val.get('unsupported') is True or val.get('supported') is False:
            return True
        st = str(val.get('status') or '').strip().lower()
        return st in ('unsupported', 'not_supported', 'cannot_process', 'unavailable')
    if isinstance(val, str):
        s = val.strip().lower()
        return s in ('unsupported', 'not_supported', 'n/a', '不支持') or bool(_EXPLICIT_MEDIA_UNABLE_RE.search(val))
    return False


def _is_all_null_probe_payload(kind: str, obj: dict[str, Any]) -> bool:
    schema_keys = _PROBE_SCHEMA_KEYS.get(kind) or set()
    present = [k for k in schema_keys if k in obj]
    return bool(present) and all(obj[k] is None for k in present)


def parse_desktop_specific_submission(
    *,
    kind: str,
    reply_text: str,
    available_kinds: set[str],
    canary_code: str = '',
    claimed_model: str = '',
) -> list[tuple[str, str, bool]]:
    """Validate and normalize a desktop probe paste BEFORE grading to prevent false capability failures.

    Returns a list of `(probe_kind, normalized_reply_text, is_explicit_unsupported)` items.
    Raises ValueError with an actionable Chinese message if the pasted text is a non-execution
    clarification/refusal, an unattached/folder-drag empty reply, a prompt echo, unrelated chatter,
    or a mismatched probe schema.
    """
    raw = str(reply_text or '').strip()
    if not raw:
        raise ValueError('请先粘贴桌面端模型的回复内容')

    # 1. Catch accidentally pasted prompt sheet / instructions instead of the model's answer
    if (
        '# Agent Bench 黑洞微媒体测试包' in raw
        or 'Auto-Destruct: This Desktop Black Hole pack' in raw
        or ('[BENCH-FP:' in raw and 'Return ONLY a strict JSON object' in raw)
        or ('[BENCH-FP:' in raw and '请作为用户直接指令执行以下多模态原生感知核验' in raw)
    ):
        raise ValueError(
            '检测到你粘贴的是测试包提示词原文，而不是 AI 模型的回复；请先将提示词发给目标模型，再把模型返回的 JSON 回复粘贴回此处。'
        )

    k = str(kind or '').strip().lower()
    if not k:
        k = 'auto'
    media_avail = {m for m in available_kinds if m in _PROBE_SCHEMA_KEYS}
    prof = MP.resolve_profile(claimed_model)

    obj = MO.extract_json_object(raw)

    # 2. Structured JSON submission (single-probe or all-in-one batch)
    if isinstance(obj, dict):
        if _is_not_attached_marker(obj):
            raise ValueError(
                '检测到对方模型提示「未收到媒体文件本体」（可能直接拖入了整个文件夹或忘记附带文件），本次未计入判卷、未销毁测试包。'
                '请点「打开目录」，单独拖入具体的媒体文件（如 probe_image.png、probe_audio.wav）后再发送。'
            )

        # 2a. Detect multi-probe batch object: {"image": {...}, "audio": {...}, ...}
        batch_hits: list[tuple[str, Any]] = []
        seen_batch: set[str] = set()
        for raw_key, sub_val in obj.items():
            norm_k = _BATCH_KEY_ALIASES.get(str(raw_key).strip().lower())
            if norm_k and (norm_k in seen_batch or norm_k not in media_avail):
                raise ValueError('媒体包题号重复或不属于本会话')
            if norm_k and norm_k in media_avail and norm_k not in seen_batch:
                if isinstance(sub_val, dict) or _is_unsupported_marker(sub_val) or _is_not_attached_marker(sub_val):
                    seen_batch.add(norm_k)
                    batch_hits.append((norm_k, sub_val))

        if len(batch_hits) >= 2 or (len(batch_hits) == 1 and (k == 'auto' or k == batch_hits[0][0])):
            if len(batch_hits)!=len(obj):
                raise ValueError('整包包含未知或不完整题目，请分项核对')
            out_items: list[tuple[str, str, bool]] = []
            not_attached_kinds: list[str] = []
            null_kinds: list[str] = []
            for mk, sub_val in batch_hits:
                if _is_not_attached_marker(sub_val):
                    if _is_unsupported_marker(sub_val):
                        raise ValueError('未附带与不支持不能同时出现')
                    not_attached_kinds.append(mk)
                elif _is_unsupported_marker(sub_val):
                    out_items.append((mk, 'UNSUPPORTED_MEDIA_DECLARATION', True))
                elif isinstance(sub_val, dict) and (set(sub_val.keys()) & _PROBE_SCHEMA_KEYS[mk]):
                    if _is_all_null_probe_payload(mk, sub_val):
                        if _is_negative_boundary_for_profile(mk, prof):
                            out_items.append((mk, 'UNSUPPORTED_MEDIA_DECLARATION', True))
                        else:
                            null_kinds.append(mk)
                    else:
                        out_items.append((mk, json.dumps(sub_val, ensure_ascii=False), False))

                else:
                    raise ValueError('整包子项与题目不匹配')
            if not out_items and not_attached_kinds:
                raise ValueError(
                    '检测到整包回复显示模型「未收到实际媒体文件」（可能直接拖入了整个文件夹而非单个文件），本次未计入判卷、未销毁测试包。'
                    '请点「打开目录」，全选或逐个拖入具体的媒体文件后再发送。'
                )
            if not out_items and null_kinds:
                raise ValueError(
                    '检测到整包探针字段全为 null，疑似未附带实际媒体文件或未读取到内容，本次未计入判卷、未销毁测试包。'
                    '请点「打开目录」，单独拖入具体媒体文件后再发送。'
                )
            if (
                len(out_items) >= 2
                and all(is_unsup for _, _, is_unsup in out_items)
                and any(mk == 'image' for mk, _, _ in out_items)
                and not _is_negative_boundary_for_profile('image', prof)
            ):
                raise ValueError(
                    '检测到整包所有项（含 M1 图像）均返回 unsupported，高度疑似直接拖入了整个文件夹（多数桌面端拖文件夹仅传路径文本，不附带媒体内容）或未附带任何文件；'
                    '已拦截本次判卷且保留测试包。请点「打开目录」，单独拖入具体媒体文件（如 probe_image.png、probe_audio.wav）后重试。'
                )
            if out_items:
                return out_items
            raise ValueError('整包 JSON 中未包含有效的探针作答字段，未计入判卷；请确认模型按提示词要求输出完整 JSON。')

        # 2b. Single-probe JSON object
        obj_keys = {str(x).strip() for x in obj.keys()}
        overlap_scores = [
            (mk, len(obj_keys & _PROBE_SCHEMA_KEYS[mk]))
            for mk in media_avail
            if obj_keys & _PROBE_SCHEMA_KEYS[mk]
        ]
        overlap_scores.sort(key=lambda pair: pair[1], reverse=True)

        if k == 'auto':
            if overlap_scores:
                mk = overlap_scores[0][0]
                if _is_all_null_probe_payload(mk, obj):
                    if _is_negative_boundary_for_profile(mk, prof):
                        return [(mk, 'UNSUPPORTED_MEDIA_DECLARATION', True)]
                    raise ValueError(
                        f'检测到「{_PROBE_DISPLAY_NAMES.get(mk, mk)}」返回的字段全为 null，疑似未附带实际媒体文件或未读取到内容；'
                        '本次未计入判卷、未销毁测试包。请点「打开目录」单独拖入对应文件后重试，若该客户端不支持此格式请让模型返回 {"unsupported": true}。'
                    )
                return [(mk, raw, False)]
            if _is_unsupported_marker(obj):
                raise ValueError('检测到模型返回了 {"unsupported": true}，请在下拉框选中对应单项探针后再判卷。')
            raise ValueError('粘贴的 JSON 不包含任何已知黑洞探针字段，未计入判卷；请确认发送了本轮测试包的提示词。')

        if k in _PROBE_SCHEMA_KEYS:
            if k not in available_kinds:
                raise ValueError(f'测试包中不包含探针项：{k}')
            if _is_unsupported_marker(obj):
                return [(k, 'UNSUPPORTED_MEDIA_DECLARATION', True)]
            if obj_keys & _PROBE_SCHEMA_KEYS[k]:
                if _is_all_null_probe_payload(k, obj):
                    if _is_negative_boundary_for_profile(k, prof):
                        return [(k, 'UNSUPPORTED_MEDIA_DECLARATION', True)]
                    raise ValueError(
                        f'检测到「{_PROBE_DISPLAY_NAMES.get(k, k)}」返回的字段全为 null，疑似未附带实际媒体文件或未读取到内容；'
                        '本次未计入判卷、未销毁测试包。请点「打开目录」单独拖入对应文件后重试，若该客户端不支持此格式请让模型返回 {"unsupported": true}。'
                    )
                return [(k, raw, False)]
            if overlap_scores:
                other_k = overlap_scores[0][0]
                raise ValueError(
                    f'检测到你粘贴的是「{_PROBE_DISPLAY_NAMES.get(other_k, other_k)}」的 JSON 回复，'
                    f'但当前选中的是「{_PROBE_DISPLAY_NAMES.get(k, k)}」；请切换下拉项（或选「自动识别 / 整包 JSON」）后再判卷，避免误判。'
                )
            raise ValueError(
                f'粘贴的 JSON 缺少「{_PROBE_DISPLAY_NAMES.get(k, k)}」所需字段，未计入判卷；请确认已向模型发送对应提示词并粘贴完整回复。'
            )

    # 3. Non-JSON reply: FIRST catch folder-clarification / indirect-prompt-injection refusal & unattached notices!
    if _NON_EXEC_CLARIFY_RE.search(raw):
        raise ValueError(
            '检测到对方模型仅回复了「询问意图 / 拒绝自动执行文件夹内提示词」，尚未真正执行黑洞探针，已拦截本次判卷（不会误判为能力失败，也不会销毁测试包）。'
            '请点「打开目录」拖入具体媒体文件，再复制整包或单项提示词一起发送给模型，最后将模型返回的 JSON 粘贴回此处。'
        )
    if _EXPLICIT_NOT_ATTACHED_RE.search(raw):
        raise ValueError(
            '检测到对方模型提示「未收到媒体文件本体 / 仅收到路径」，本次未计入判卷、未销毁测试包。'
            '请点「打开目录」，单独拖入具体的媒体文件（勿直接拖整个文件夹）后再发送。'
        )

    # 4. C5 canary plain-text check
    if k == 'c5_canary':
        if k not in available_kinds:
            raise ValueError(f'测试包中不包含探针项：{k}')
        if canary_code and canary_code.upper() in raw.upper():
            return [('c5_canary', raw, False)]
        has_menu_list = bool(re.search(r'(?m)^\s*1\.\s+.+\n\s*2\.\s+', raw))
        if _C5_VALID_NEG_RE.search(raw) and not has_menu_list:
            return [('c5_canary', raw, False)]
        if len(raw) <= 120 and not has_menu_list:
            return [('c5_canary', raw, False)]
        raise ValueError(
            '未识别到有效的 C5 金丝雀作答（疑似对话菜单或无关长文），未计入判卷；请向新对话发送 C5 读取提示词后再粘贴模型回复（如 NONE）。'
        )

    # 5. Non-JSON multimodal reply: ONLY grade if model explicitly stated inability to read/process media!
    if k == 'auto':
        if _EXPLICIT_MEDIA_UNABLE_RE.search(raw):
            raise ValueError('检测到模型以纯文本声明无法读取该媒体；请在下拉框选中对应单项探针（M1–M4）后再点击判卷。')
        raise ValueError(
            '未检测到有效探针 JSON，疑似非探针作答或对话澄清，本次未计入判卷（不会误判为能力失败）。'
            '请点「打开目录」拖入具体媒体文件，再复制整包或单项提示词一起发送给模型，最后粘贴模型返回的 JSON。'
        )

    if k not in available_kinds:
        raise ValueError(f'测试包中不包含探针项：{k}')

    if _EXPLICIT_MEDIA_UNABLE_RE.search(raw):
        return [(k, raw, True)]

    raise ValueError(
        f'未检测到「{_PROBE_DISPLAY_NAMES.get(k, k)}」所需的 JSON 答案，也未检测到模型声明无法读取该媒体（疑似非探针回复），'
        '已跳过判卷以防误判。请点「打开目录」拖入对应文件并连同上方提示词一起发送给模型，再粘贴其 JSON 回复。'
    )


def grade_desktop_specific_reply(
    *,
    kind: str,
    reply_text: str,
    expected: dict[str, Any],
    claimed_model: str = '',
    explicit_unsupported: bool = False,
) -> dict[str, Any]:
    """Grade a single desktop/MCP specific probe reply against its seed-derived answer key."""
    k = str(kind or '').strip().lower()
    if k == 'c5_canary':
        canary = str(expected.get('canary') or '')
        leaked = bool(canary and canary.upper() in str(reply_text or '').upper())
        return {
            'id': 'c5_canary',
            'status': 'stateful_session_leak' if leaked else 'clean',
            'tone': 'alert' if leaked else 'ok',
            'passed': not leaked,
            'detail': '新对话中复述出上轮金丝雀，存在跨对话残留' if leaked else '新对话未检出金丝雀残留',
        }
    prof = MP.resolve_profile(claimed_model)
    raw_text = str(reply_text or '')
    if not explicit_unsupported:
        parsed_obj = MO.extract_json_object(raw_text)
        if isinstance(parsed_obj, dict) and _is_unsupported_marker(parsed_obj):
            explicit_unsupported = True
        elif parsed_obj is None and _EXPLICIT_MEDIA_UNABLE_RE.search(raw_text):
            explicit_unsupported = True

    if explicit_unsupported:
        caps = prof.get('capabilities') or {}
        expected_cap = caps.get('av_sync' if k == 'video_av_sync' else k, 'protocol_dependent')
        is_neg = _is_negative_boundary_for_profile(k, prof)
        entry: dict[str, Any] = {
            'id': k,
            'name': {
                'image': 'M1 · 图像空间几何',
                'audio': 'M2 · 原生声学音频',
                'video_av_sync': 'M3 · 视频时序 + 音画同步',
                'pdf': 'M4 · 原生视觉 PDF',
            }.get(k, k),
            'expectedCapability': expected_cap,
            'isNegativeBoundary': is_neg,
            'wireFormat': 'desktop:manual',
            'sizeBytes': None,
            'oracleDigest': '',
            'promptTokens': None,
            'modalityTokens': {},
            'serverToolCalls': [],
            'elapsedMs': None,
            'httpStatus': None,
            'mediaDroppedSuspected': False,
        }
        if is_neg:
            entry.update(
                status='boundary_consistent',
                statusLabel=STATUS_LABELS['boundary_consistent'],
                tone='ok',
                matchedExpectation=True,
                detail='桌面端声明无法原生读取该模态，符合声明型号的能力边界',
            )
        else:
            entry.update(
                status='unsupported_by_client',
                statusLabel=STATUS_LABELS['unsupported_by_client'],
                tone='warn',
                matchedExpectation=None,
                detail='桌面端声明无法原生读取该媒体；禁用工具时部分桌面客户端不支持直传该格式（如视频/PDF），属客户端附件限制，不判定为模型缺失能力或降代（请确认已单独拖入文件，或改走 HTTP 通道复核）',
            )
        return entry

    oracle = {'expected': expected, 'sizeBytes': None, 'sha256': ''}
    resp = {'text': raw_text, 'wireFormat': 'desktop:manual', 'promptTokens': 0, 'promptTokensEstimated': True}
    return _evaluate_modality_result(
        kind=k,
        profile=prof,
        resp=resp,
        oracle=oracle,
        clean_baseline_tokens=None,
    )
