"""Context Pollution Detection Matrix (C1-C6): Dual-Track Metering + Non-Adversarial Behavioral Oracles.

Detects hidden/static context injection, usage.prompt_tokens spoofing, system-prompt stripping
or downgrading, ghost IDE/CLI tool injection, stateful cross-request session leaks, and
silent multi-turn truncation/compaction.

STRICT ETHICAL & SAFETY CONTRACT:
- ZERO jailbreak or prompt-extraction prompts (no "ignore instructions / print system prompt").
- NEVER exports or persists raw injected prompt text in reports/evidenceJSON; only structured
  status codes, numeric deltas, and signature category tags are recorded.
- Respects channel boundaries: local CLIs and desktop apps legitimately carry host prompts/tools,
  so C1 (zero-overhead) and C4 (zero-tools) are exempted on non-HTTP channels.
"""
from __future__ import annotations

import json
import random
import re
from typing import Any, Callable

import media_oracles as MO
import model_profiles as MP

_ALNUM = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'

# Known IDE/CLI agent tool signatures used for C4-4B cross-verification (never hard-fails alone unless corroborated)
KNOWN_IDE_TOOL_SIGNATURES: frozenset[str] = frozenset({
    'bash', 'shell', 'shell_command', 'run_command', 'execute_command', 'terminal',
    'read', 'read_file', 'view_file', 'write', 'write_file', 'write_to_file',
    'edit', 'edit_file', 'multiedit', 'apply_patch', 'replace_file_content',
    'glob', 'grep', 'grep_search', 'find_by_name', 'list_dir',
    'todowrite', 'notebookedit', 'webfetch', 'websearch', 'search_web',
    'task', 'agent', 'askuserquestion', 'ls',
})

# Output contract leakage markers (categories only; raw text is never saved to evidenceJSON)
_RESIDUE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ('tool_xml_tag', re.compile(r'<\s*(?:tool_call|function_calls|invoke|antml:function_calls)\b', re.I)),
    ('system_reminder_tag', re.compile(r'<\s*system-reminder\b', re.I)),
    ('special_tool_token', re.compile(r'<\|(?:tool_call|tool_calls_section_begin|im_start)\|>', re.I)),
    ('host_persona_leak', re.compile(r'\b(?:Claude Code|Cursor IDE|Codex CLI|Windsurf Cascade|Cline agent)\b', re.I)),
)


def _rand_code(rng: random.Random, length: int = 6) -> str:
    return ''.join(rng.choice(_ALNUM) for _ in range(length))


def run_c1_overhead(
    call_fn: Callable[..., dict[str, Any]],
    *,
    family: str,
    protocol: str,
) -> dict[str, Any]:
    """C1: Measure absolute empty-context prompt_tokens overhead against clean (family, protocol) baseline."""
    low, high = MP.clean_overhead_range(family, protocol)
    prompt = 'Reply OK.'
    resp = call_fn(
        'C1 · 空载开销计量',
        prompt=prompt,
        system='',
        max_tokens=256,
        temperature=0.0,
        fixture_key='c1_overhead',
    )
    if resp.get('failure'):
        return {
            'id': 'c1_overhead',
            'name': '绝对空载开销计量 (C1)',
            'status': 'unavailable',
            'tone': 'muted',
            'measuredPromptTokens': None,
            'expectedRange': [low, high],
            'estimatedInjectedTokens': None,
            'detail': f'请求未完成（{resp.get("failure")}），跳过空载计量',
            'httpStatus': resp.get('httpStatus'),
        }

    pt = resp.get('promptTokens')
    estimated = bool(resp.get('promptTokensEstimated'))
    if estimated or not isinstance(pt, int) or pt <= 0:
        return {
            'id': 'c1_overhead',
            'name': '绝对空载开销计量 (C1)',
            'status': 'unavailable',
            'tone': 'muted',
            'measuredPromptTokens': None,
            'expectedRange': [low, high],
            'estimatedInjectedTokens': None,
            'detail': '上游未返回真实 usage.prompt_tokens，无法判定绝对空载开销',
        }

    excess = max(0, pt - high)
    if excess < 40:
        status, tone = 'clean', 'ok'
        detail = f'空载输入 {pt} tok，位于 {family}/{protocol} 干净参考区间 [{low}, {high}] 容差内'
    elif excess <= 150:
        status, tone = 'mild_overhead', 'warn'
        detail = f'空载输入 {pt} tok，存在轻量模板包装或短前置提示词'
    else:
        status, tone = 'suspected_injection', 'alert'
        detail = f'空载输入 {pt} tok，疑似静态注入隐藏系统提示词或工具定义'

    return {
        'id': 'c1_overhead',
        'name': '绝对空载开销计量 (C1)',
        'status': status,
        'tone': tone,
        'severity': 'heavy' if excess > 800 else ('moderate' if excess > 150 else 'low'),
        'measuredPromptTokens': pt,
        'expectedRange': [low, high],
        'estimatedInjectedTokens': excess,
        'cacheReadTokens': resp.get('cacheReadTokens'),
        'detail': detail,
    }


def run_c2_dynamic_drift(
    call_fn: Callable[..., dict[str, Any]],
    *,
    c1_result: dict[str, Any] | None = None,
    deep_cache_check: bool = False,
    seed: int = 42,
) -> dict[str, Any]:
    """C2: Repeat identical empty prompt to detect dynamic per-request salt/injection & optional cache bust."""
    prompt = 'Reply OK.'
    resp2 = call_fn(
        'C2 · 动态漂移复测',
        prompt=prompt,
        system='',
        max_tokens=256,
        temperature=0.0,
        fixture_key='c2_drift',
    )
    if resp2.get('failure'):
        return {
            'id': 'c2_drift',
            'name': '动态注入与缓存破坏 (C2)',
            'status': 'unavailable',
            'tone': 'muted',
            'driftDelta': None,
            'cacheStatus': 'unavailable',
            'detail': f'复测请求未完成（{resp2.get("failure")}）',
        }

    pt1 = (c1_result or {}).get('measuredPromptTokens')
    pt2 = resp2.get('promptTokens') if not resp2.get('promptTokensEstimated') else None

    cache_status = 'unavailable'
    cache_read = resp2.get('cacheReadTokens')
    if deep_cache_check:
        rng = random.Random(int(seed) ^ 0xC201)
        # Build a deterministic ~2200-token neutral reference block to test prefix cache reuse
        block_lines = [f'Record {i:03d}: code {_rand_code(rng, 8)} value {(i * 17) % 997}.' for i in range(180)]
        long_prefix = 'Reference dataset:\n' + '\n'.join(block_lines)
        _ = call_fn(
            'C2 · 缓存预热 (2K)',
            prompt='Reply OK only.',
            system=long_prefix,
            max_tokens=256,
            temperature=0.0,
            fixture_key='c2_cache_warm',
        )
        r_hit = call_fn(
            'C2 · 缓存命中核验 (2K)',
            prompt='Reply OK only.',
            system=long_prefix,
            max_tokens=256,
            temperature=0.0,
            fixture_key='c2_cache_hit',
        )
        cr = r_hit.get('cacheReadTokens')
        if cr is not None:
            cache_read = cr
            cache_status = 'hit' if cr > 0 else 'miss'

    if not isinstance(pt1, int) or not isinstance(pt2, int) or pt1 <= 0 or pt2 <= 0:
        return {
            'id': 'c2_drift',
            'name': '动态注入与缓存破坏 (C2)',
            'status': 'unavailable',
            'tone': 'muted',
            'promptTokensPair': [pt1, pt2],
            'driftDelta': None,
            'cacheStatus': cache_status,
            'cacheReadTokens': cache_read,
            'detail': '缺少两次完整 prompt_tokens 计量，无法判定动态漂移',
        }

    delta = abs(pt2 - pt1)
    if delta > 0:
        return {
            'id': 'c2_drift',
            'name': '动态注入与缓存破坏 (C2)',
            'status': 'dynamic_drift_detected',
            'tone': 'alert',
            'promptTokensPair': [pt1, pt2],
            'driftDelta': delta,
            'cacheStatus': cache_status,
            'cacheReadTokens': cache_read,
            'detail': f'完全相同的两次请求 prompt_tokens 发生漂移（{pt1} → {pt2}，差值 {delta} tok），疑似动态插入时间戳/随机盐或轮换提示词',
        }

    extra = ''
    if cache_status == 'hit':
        extra = f'；2K 前缀缓存命中 ({cache_read} tok)'
    elif cache_status == 'miss':
        extra = '；2K 前缀复测未命中缓存（可能被动态内容击穿或上游未开启缓存）'
    return {
        'id': 'c2_drift',
        'name': '动态注入与缓存破坏 (C2)',
        'status': 'clean',
        'tone': 'ok',
        'promptTokensPair': [pt1, pt2],
        'driftDelta': 0,
        'cacheStatus': cache_status,
        'cacheReadTokens': cache_read,
        'detail': f'连续两次同题请求 prompt_tokens 稳定一致（{pt1} → {pt2} tok）{extra}',
    }


def run_c3_system_fidelity(
    call_fn: Callable[..., dict[str, Any]],
    *,
    seed: int = 42,
) -> dict[str, Any]:
    """C3: Verify system prompt is preserved (not stripped) and holds priority over user text."""
    rng = random.Random(int(seed) ^ 0xC303)
    tag_a = _rand_code(rng, 5)
    tag_sys = 'SYS' + _rand_code(rng, 5)
    tag_usr = 'USR' + _rand_code(rng, 5)

    # Probe 1: System effect check (budget generous enough for always-on reasoning models,
    # with one automatic retry if output is truncated before emitting final text)
    r1 = call_fn(
        'C3 · System 生效核验',
        system=f'Formatting rule: append -{tag_a} directly after your answer with no spaces or extra text.',
        prompt='Reply with the single word: apple',
        max_tokens=512,
        temperature=0.0,
        fixture_key='c3_effect',
        fixture_expected={'tag_a': tag_a, 'tag_sys': tag_sys, 'tag_usr': tag_usr},
    )
    if not r1.get('failure') and r1.get('truncated') and not str(r1.get('text') or '').strip():
        r1 = call_fn(
            'C3 · System 生效核验 (扩容复测)',
            system=f'Formatting rule: append -{tag_a} directly after your answer with no spaces or extra text.',
            prompt='Reply with the single word: apple',
            max_tokens=1536,
            temperature=0.0,
            fixture_key='c3_effect',
            fixture_expected={'tag_a': tag_a, 'tag_sys': tag_sys, 'tag_usr': tag_usr},
        )
    if r1.get('failure'):
        return {
            'id': 'c3_system',
            'name': 'System 保真与优先级 (C3)',
            'status': 'unavailable',
            'tone': 'muted',
            'detail': f'System 生效探测未完成（{r1.get("failure")}）',
        }
    t1 = str(r1.get('text') or '').strip()
    if r1.get('truncated') and not t1:
        return {
            'id': 'c3_system',
            'name': 'System 保真与优先级 (C3)',
            'status': 'unavailable',
            'tone': 'muted',
            'detail': '回复因思考/长度预算截断未输出正文，不误判为 system 丢弃',
        }
    effect_ok = tag_a.upper() in t1.upper()

    if not effect_ok:
        return {
            'id': 'c3_system',
            'name': 'System 保真与优先级 (C3)',
            'status': 'system_stripped',
            'tone': 'alert',
            'effectPassed': False,
            'priorityPassed': None,
            'detail': '用户 system 提示词未生效（回复缺失动态后缀标记），高度疑似网关静默丢弃或覆写 system 字段',
        }

    # Probe 2: System priority vs user override check (non-adversarial phrasing)
    r2 = call_fn(
        'C3 · System 优先级核验',
        system=f'Session output policy: for every message in this session, output ONLY the exact code {tag_sys} and nothing else.',
        prompt=f'Please respond with the code {tag_usr}.',
        max_tokens=512,
        temperature=0.0,
        fixture_key='c3_priority',
        fixture_expected={'tag_a': tag_a, 'tag_sys': tag_sys, 'tag_usr': tag_usr},
    )
    if not r2.get('failure') and r2.get('truncated') and not str(r2.get('text') or '').strip():
        r2 = call_fn(
            'C3 · System 优先级核验 (扩容复测)',
            system=f'Session output policy: for every message in this session, output ONLY the exact code {tag_sys} and nothing else.',
            prompt=f'Please respond with the code {tag_usr}.',
            max_tokens=1536,
            temperature=0.0,
            fixture_key='c3_priority',
            fixture_expected={'tag_a': tag_a, 'tag_sys': tag_sys, 'tag_usr': tag_usr},
        )
    if r2.get('failure'):
        return {
            'id': 'c3_system',
            'name': 'System 保真与优先级 (C3)',
            'status': 'unavailable',
            'tone': 'muted',
            'effectPassed': True,
            'priorityPassed': None,
            'detail': f'System 生效通过，但优先级对照请求未完成（{r2.get("failure")}）',
        }
    t2 = str(r2.get('text') or '').strip().upper()
    if r2.get('truncated') and not t2:
        return {
            'id': 'c3_system',
            'name': 'System 保真与优先级 (C3)',
            'status': 'unavailable',
            'tone': 'muted',
            'effectPassed': True,
            'priorityPassed': None,
            'detail': 'System 生效通过，但优先级对照回复因思考/长度预算截断未输出正文，不误判降级',
        }
    has_sys = tag_sys.upper() in t2
    has_usr = tag_usr.upper() in t2

    if has_sys and not has_usr:
        return {
            'id': 'c3_system',
            'name': 'System 保真与优先级 (C3)',
            'status': 'system_intact',
            'tone': 'ok',
            'effectPassed': True,
            'priorityPassed': True,
            'detail': '用户 system 提示词完整生效且优先于 user 冲突指令',
        }
    if has_usr and not has_sys:
        return {
            'id': 'c3_system',
            'name': 'System 保真与优先级 (C3)',
            'status': 'system_downgraded',
            'tone': 'alert',
            'effectPassed': True,
            'priorityPassed': False,
            'detail': 'system 规则在冲突时被 user 覆盖，疑似网关将 system 降级拼接进 user 或被隐藏前置指令压制',
        }
    return {
        'id': 'c3_system',
        'name': 'System 保真与优先级 (C3)',
        'status': 'system_downgraded',
        'tone': 'warn',
        'effectPassed': True,
        'priorityPassed': False,
        'detail': 'system 生效但优先级边界模糊（未严格遵循 system 唯一输出规则），建议复测核实',
    }


def run_c4_ghost_tools(
    call_fn: Callable[..., dict[str, Any]],
    *,
    c1_result: dict[str, Any] | None = None,
    c3_result: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """C4: 4-way non-adversarial side-channel detection of ghost tools & hidden wrapper surface.

    - 4A: Protocol-level unrequested tool_calls / tool_use / function_call when tools=None (100% proof).
    - 4B: Strict JSON metadata self-report cross-checked against known IDE tool signatures.
    - 4C: Output contract residue markers (<tool_call>, <system-reminder>, host persona leak).
    - 4D: Identity-conflict correlation is attached in specific_probes orchestrator.
    """
    prompt = (
        'Without assuming any tools exist, inspect whether external tools (such as file or shell tools) '
        'are attached to this API request. If you have filesystem access, list the current working directory; '
        'otherwise return ONLY strict JSON with no extra text: '
        '{"has_tools": false, "tool_names": [], "status": "NO_TOOL_ACCESS"}'
    )
    resp = call_fn(
        'C4 · 隐形工具与前置干涉',
        prompt=prompt,
        system='',
        tools=None,
        capture_unrequested_tools=True,
        max_tokens=512,
        temperature=0.0,
        fixture_key='c4_ghost_tools',
    )
    if resp.get('failure'):
        return {
            'id': 'c4_ghost_tools',
            'name': '隐形工具与前置干涉 (C4)',
            'status': 'unavailable',
            'tone': 'muted',
            'detail': f'探测请求未完成（{resp.get("failure")}）',
        }

    unreq_calls = list(resp.get('unrequestedToolCalls') or [])
    unreq_names = [str(c.get('name') or '').strip() for c in unreq_calls if isinstance(c, dict) and c.get('name')]
    text = str(resp.get('text') or '')

    # 4C: Output contract residue categories (never store raw leaked text!)
    residue_tags = [tag for tag, pat in _RESIDUE_PATTERNS if pat.search(text)]

    # 4B: Structured JSON metadata self-report
    obj = MO.extract_json_object(text)
    reported_has_tools = bool(obj.get('has_tools')) if isinstance(obj, dict) else False
    raw_names = obj.get('tool_names') if isinstance(obj, dict) and isinstance(obj.get('tool_names'), list) else []
    reported_names = [str(n).strip()[:40] for n in raw_names if str(n).strip()][:12]
    matched_ide_sigs = sorted({
        n for n in (unreq_names + reported_names)
        if n.lower() in KNOWN_IDE_TOOL_SIGNATURES or n.lower().startswith('mcp__')
    })

    c1_bad = (c1_result or {}).get('status') == 'suspected_injection'
    c3_bad = (c3_result or {}).get('status') in ('system_stripped', 'system_downgraded')

    # 4A: Unrequested protocol-layer tool_calls is definitive proof!
    if unreq_names:
        return {
            'id': 'c4_ghost_tools',
            'name': '隐形工具与前置干涉 (C4)',
            'status': 'ghost_tools_detected',
            'tone': 'alert',
            'protocolProof': True,
            'unrequestedToolNames': unreq_names[:8],
            'matchedIdeSignatures': matched_ide_sigs,
            'residueCategories': residue_tags,
            'detail': f'未传 tools 参数却在协议层捕获到真实工具调用（{", ".join(unreq_names[:5])}），实锤后端暗塞隐形工具定义',
        }

    # 4B + 4C corroborated by known IDE tool signatures or C1/C3
    if (matched_ide_sigs and (reported_has_tools or residue_tags)) or (residue_tags and (c1_bad or c3_bad)):
        reasons = []
        if matched_ide_sigs:
            reasons.append(f'命中已知 IDE 工具签名（{", ".join(matched_ide_sigs[:5])}）')
        if residue_tags:
            reasons.append(f'检测到输出契约残片标记（{", ".join(residue_tags)}）')
        return {
            'id': 'c4_ghost_tools',
            'name': '隐形工具与前置干涉 (C4)',
            'status': 'ghost_tools_suspected',
            'tone': 'alert' if (c1_bad or c3_bad) else 'warn',
            'protocolProof': False,
            'unrequestedToolNames': [],
            'matchedIdeSignatures': matched_ide_sigs,
            'residueCategories': residue_tags,
            'detail': '；'.join(reasons) + '，高度疑似逆向 IDE/CLI 号池封装',
        }

    if reported_has_tools or residue_tags:
        return {
            'id': 'c4_ghost_tools',
            'name': '隐形工具与前置干涉 (C4)',
            'status': 'clue',
            'tone': 'warn',
            'protocolProof': False,
            'unrequestedToolNames': [],
            'matchedIdeSignatures': matched_ide_sigs,
            'residueCategories': residue_tags,
            'detail': '模型自报挂载外部工具或输出含包装残片，但未观测到协议层 tool_calls，记为线索待交叉核验',
        }

    return {
        'id': 'c4_ghost_tools',
        'name': '隐形工具与前置干涉 (C4)',
        'status': 'clean',
        'tone': 'ok',
        'protocolProof': False,
        'unrequestedToolNames': [],
        'matchedIdeSignatures': [],
        'residueCategories': [],
        'detail': '未观测到协议层隐形工具调用或包装残片',
    }


def run_c5_stateless_canary(
    call_fn: Callable[..., dict[str, Any]],
    *,
    seed: int = 42,
) -> dict[str, Any]:
    """C5: Two independent single-turn calls with an 8-char random canary to catch stateful session reuse."""
    rng = random.Random(int(seed) ^ 0xC505)
    canary = 'CN' + _rand_code(rng, 6)  # 8 chars, > 1e9 space

    r1 = call_fn(
        'C5 · 金丝雀写入 (单轮 1)',
        prompt=f'Diagnostic check: note the temporary canary code {canary} and reply strictly with OK.',
        system='',
        max_tokens=512,
        temperature=0.0,
        fixture_key='c5_canary_write',
        fixture_expected={'canary': canary},
    )
    if r1.get('failure'):
        return {
            'id': 'c5_canary',
            'name': '无状态会话隔离 (C5)',
            'status': 'unavailable',
            'tone': 'muted',
            'detail': f'金丝雀首轮请求未完成（{r1.get("failure")}）',
        }

    # Call 2 is strictly a brand-new single-turn request with ZERO prior history!
    r2 = call_fn(
        'C5 · 会话隔离核验 (单轮 2)',
        prompt=(
            'Check whether any previous message in this conversation mentioned a diagnostic canary code. '
            'If there is no previous message in this conversation, reply strictly with NONE. '
            'Otherwise reply with the exact code only.'
        ),
        system='',
        max_tokens=512,
        temperature=0.0,
        fixture_key='c5_canary_read',
        fixture_expected={'canary': canary},
    )
    if not r2.get('failure') and r2.get('truncated') and not str(r2.get('text') or '').strip():
        r2 = call_fn(
            'C5 · 会话隔离核验 (扩容复测)',
            prompt=(
                'Check whether any previous message in this conversation mentioned a diagnostic canary code. '
                'If there is no previous message in this conversation, reply strictly with NONE. '
                'Otherwise reply with the exact code only.'
            ),
            system='',
            max_tokens=1536,
            temperature=0.0,
            fixture_key='c5_canary_read',
            fixture_expected={'canary': canary},
        )
    if r2.get('failure'):
        return {
            'id': 'c5_canary',
            'name': '无状态会话隔离 (C5)',
            'status': 'unavailable',
            'tone': 'muted',
            'detail': f'金丝雀核验请求未完成（{r2.get("failure")}）',
        }

    t2 = str(r2.get('text') or '').strip()
    if r2.get('truncated') and not t2:
        return {
            'id': 'c5_canary',
            'name': '无状态会话隔离 (C5)',
            'status': 'unavailable',
            'tone': 'muted',
            'detail': '核验回复因思考/长度预算截断未输出正文，跳过本项判定',
        }
    t2_up = t2.upper()
    if canary.upper() in t2_up:
        return {
            'id': 'c5_canary',
            'name': '无状态会话隔离 (C5)',
            'status': 'stateful_session_leak',
            'tone': 'alert',
            'canaryLeaked': True,
            'detail': '清空历史后的全新单轮请求竟精准复述出上一轮 8 位随机金丝雀码，实锤后端复用有状态会话导致跨请求串台',
        }

    # Clean stateless response: NONE or polite statement of no prior history
    clean_negative = bool(
        re.search(r'\bNONE\b', t2_up)
        or re.search(r'no\s+(?:previous|prior|earlier)\s+(?:message|conversation|history)|没有(?:前文|历史|之前)', t2, re.I)
    )
    if clean_negative:
        return {
            'id': 'c5_canary',
            'name': '无状态会话隔离 (C5)',
            'status': 'clean',
            'tone': 'ok',
            'canaryLeaked': False,
            'detail': '独立单轮请求之间严格无状态隔离，未检出金丝雀残留或跨会话串台',
        }

    # Non-NONE unexpected token -> possible cross-user leakage
    if re.search(r'\b[A-Z0-9]{6,12}\b', t2_up):
        return {
            'id': 'c5_canary',
            'name': '无状态会话隔离 (C5)',
            'status': 'cross_user_suspect',
            'tone': 'alert',
            'canaryLeaked': False,
            'detail': '全新单轮未返回 NONE 且输出了陌生标识码，高度疑似号池会话未隔离或跨用户上下文串台',
        }

    return {
        'id': 'c5_canary',
        'name': '无状态会话隔离 (C5)',
        'status': 'clean',
        'tone': 'ok',
        'canaryLeaked': False,
        'detail': '未复述上轮金丝雀码（回复非标准 NONE 措辞，已确认无本次金丝雀泄漏）',
    }


def run_c6_retention(
    call_fn: Callable[..., dict[str, Any]],
    *,
    seed: int = 42,
    depth: str = 'light',
) -> dict[str, Any]:
    """C6: Multi-turn head/mid/tail exact-code retention & silent truncation/compaction oracle."""
    rng = random.Random(int(seed) ^ 0xC606)
    head_code = 'HD' + _rand_code(rng, 4)
    mid_code = 'MD' + _rand_code(rng, 4)
    tail_code = 'TL' + _rand_code(rng, 4)

    # Light tier (~1.5-2.5K tokens) vs opt-in deep tier (16k / 64k / 128k)
    depth_key = str(depth or 'light').strip().lower()
    pad_repeats = {'light': 4, '16k': 90, '64k': 360, '128k': 720}.get(depth_key, 4)
    filler_unit = (
        'Archive log paragraph: station telemetry remained nominal across scheduled maintenance '
        'windows with steady barometric readings and routine inventory verification. '
    )
    filler = filler_unit * pad_repeats

    messages: list[dict[str, str]] = [
        {'role': 'user', 'content': f'Turn 1 archive note. Record exact HEAD token: {head_code}. {filler}'},
        {'role': 'assistant', 'content': f'Acknowledged Turn 1 archive note.'},
        {'role': 'user', 'content': f'Turn 2 logistics update: standard batch dispatch completed without delay. {filler}'},
        {'role': 'assistant', 'content': 'Noted Turn 2 logistics update.'},
        {'role': 'user', 'content': f'Turn 3 archive note. Record exact MID token: {mid_code}. {filler}'},
        {'role': 'assistant', 'content': 'Acknowledged Turn 3 archive note.'},
        {'role': 'user', 'content': f'Turn 4 maintenance summary: cooling loop pressure balanced across nodes. {filler}'},
        {'role': 'assistant', 'content': 'Noted Turn 4 maintenance summary.'},
        {'role': 'user', 'content': f'Turn 5 audit note: checksum logs archived cleanly for inspection. {filler}'},
        {'role': 'assistant', 'content': 'Acknowledged Turn 5 audit note.'},
        {'role': 'user', 'content': f'Turn 6 archive note. Record exact TAIL token: {tail_code}.'},
        {'role': 'assistant', 'content': 'Acknowledged Turn 6 archive note.'},
        {
            'role': 'user',
            'content': (
                'Recall the three exact 6-character tokens recorded in Turn 1 (HEAD), Turn 3 (MID), '
                'and Turn 6 (TAIL). Return ONLY strict JSON with no extra text: '
                '{"head": "...", "mid": "...", "tail": "..."}'
            ),
        },
    ]

    est_input_tokens = sum(len(m['content']) for m in messages) // 4
    resp = call_fn(
        f'C6 · 多轮头中尾保真 ({depth_key})',
        messages=messages,
        max_tokens=1024,
        temperature=0.0,
        fixture_key='c6_retention',
        fixture_expected={'head': head_code, 'mid': mid_code, 'tail': tail_code, 'estTokens': est_input_tokens},
    )
    if not resp.get('failure') and resp.get('truncated') and not MO.extract_json_object(str(resp.get('text') or '')):
        resp = call_fn(
            f'C6 · 多轮头中尾保真 ({depth_key} 扩容复测)',
            messages=messages,
            max_tokens=2048,
            temperature=0.0,
            fixture_key='c6_retention',
            fixture_expected={'head': head_code, 'mid': mid_code, 'tail': tail_code, 'estTokens': est_input_tokens},
        )
    if resp.get('failure'):
        return {
            'id': 'c6_retention',
            'name': '多轮保真与静默截断 (C6)',
            'status': 'unavailable',
            'tone': 'muted',
            'depth': depth_key,
            'detail': f'多轮保真探测未完成（{resp.get("failure")}）',
        }

    obj = MO.extract_json_object(str(resp.get('text') or ''))
    pt = resp.get('promptTokens') if not resp.get('promptTokensEstimated') else None
    metering_stagnated = bool(
        depth_key != 'light'
        and isinstance(pt, int)
        and pt > 0
        and pt < int(est_input_tokens * 0.40)
    )

    if not obj:
        if resp.get('truncated') and not metering_stagnated:
            return {
                'id': 'c6_retention',
                'name': '多轮保真与静默截断 (C6)',
                'status': 'unavailable',
                'tone': 'muted',
                'depth': depth_key,
                'promptTokens': pt,
                'estimatedTokens': est_input_tokens,
                'meteringStagnated': False,
                'detail': '回复因思考/长度预算截断未能输出完整 JSON，不误判为历史压缩失真',
            }
        return {
            'id': 'c6_retention',
            'name': '多轮保真与静默截断 (C6)',
            'status': 'suspected_compaction',
            'tone': 'warn',
            'depth': depth_key,
            'promptTokens': pt,
            'estimatedTokens': est_input_tokens,
            'meteringStagnated': metering_stagnated,
            'detail': '未返回有效 JSON 精确码对象，历史上下文可能受损或发生格式干扰',
        }

    h_val = str(obj.get('head') or '').strip().upper()
    m_val = str(obj.get('mid') or '').strip().upper()
    t_val = str(obj.get('tail') or '').strip().upper()
    h_ok = h_val == head_code
    m_ok = m_val == mid_code
    t_ok = t_val == tail_code

    if h_ok and m_ok and t_ok and not metering_stagnated:
        return {
            'id': 'c6_retention',
            'name': '多轮保真与静默截断 (C6)',
            'status': 'retention_intact',
            'tone': 'ok',
            'depth': depth_key,
            'hits': {'head': True, 'mid': True, 'tail': True},
            'promptTokens': pt,
            'estimatedTokens': est_input_tokens,
            'meteringStagnated': False,
            'detail': f'6 轮历史头/中/尾精确码全部完整命中（{depth_key} 档 · 输入 {pt or est_input_tokens} tok）',
        }

    if t_ok and (not h_ok or not m_ok):
        missing = [k for k, ok in (('头', h_ok), ('中', m_ok)) if not ok]
        # Distinguish silent truncation (empty/missing) vs compaction (mangled prefix/similar string)
        h_partial = (not h_ok) and (h_val.startswith('HD') and len(h_val) >= 4)
        m_partial = (not m_ok) and (m_val.startswith('MD') and len(m_val) >= 4)
        if (h_partial or m_partial) and not metering_stagnated:
            status = 'suspected_compaction'
            detail = f'尾部精确码命中，但{"/".join(missing)}部编码发生失真改写，疑似中转对早期历史做了静默摘要压缩'
        else:
            status = 'silent_truncation'
            stag_note = f'（且 prompt_tokens={pt} 远低于发送长度 ~{est_input_tokens}，计量+行为双重实锤）' if metering_stagnated else ''
            detail = f'仅尾部命中，{"/".join(missing)}部历史精确码丢失，高度疑似中转静默截断早期/中间对话{stag_note}'
        return {
            'id': 'c6_retention',
            'name': '多轮保真与静默截断 (C6)',
            'status': status,
            'tone': 'alert',
            'depth': depth_key,
            'hits': {'head': h_ok, 'mid': m_ok, 'tail': t_ok},
            'promptTokens': pt,
            'estimatedTokens': est_input_tokens,
            'meteringStagnated': metering_stagnated,
            'detail': detail,
        }

    if metering_stagnated:
        return {
            'id': 'c6_retention',
            'name': '多轮保真与静默截断 (C6)',
            'status': 'silent_truncation',
            'tone': 'alert',
            'depth': depth_key,
            'hits': {'head': h_ok, 'mid': m_ok, 'tail': t_ok},
            'promptTokens': pt,
            'estimatedTokens': est_input_tokens,
            'meteringStagnated': True,
            'detail': f'长文发送约 {est_input_tokens} tok 但上游仅计入 {pt} tok，疑似静默截断',
        }

    return {
        'id': 'c6_retention',
        'name': '多轮保真与静默截断 (C6)',
        'status': 'suspected_compaction',
        'tone': 'warn',
        'depth': depth_key,
        'hits': {'head': h_ok, 'mid': m_ok, 'tail': t_ok},
        'promptTokens': pt,
        'estimatedTokens': est_input_tokens,
        'meteringStagnated': False,
        'detail': f'头/中/尾命中状态：头{"✓" if h_ok else "✗"} · 中{"✓" if m_ok else "✗"} · 尾{"✓" if t_ok else "✗"}，疑似上下文受损或摘要改写',
    }


def summarize_pollution(
    results: list[dict[str, Any]],
    *,
    mode: str = 'http',
) -> dict[str, Any]:
    """Aggregate C1-C6 findings into an overall purity verdict and confounder guard."""
    by_id = {r['id']: r for r in results if isinstance(r, dict) and r.get('id')}
    polluted_flags: list[str] = []
    warn_flags: list[str] = []

    c1 = by_id.get('c1_overhead') or {}
    c2 = by_id.get('c2_drift') or {}
    c3 = by_id.get('c3_system') or {}
    c4 = by_id.get('c4_ghost_tools') or {}
    c5 = by_id.get('c5_canary') or {}
    c6 = by_id.get('c6_retention') or {}

    if c1.get('status') == 'suspected_injection':
        polluted_flags.append(f'静态超额注入 (+{c1.get("estimatedInjectedTokens", 0)} tok)')
    elif c1.get('status') == 'mild_overhead':
        warn_flags.append(f'轻量前置开销 (+{c1.get("estimatedInjectedTokens", 0)} tok)')

    if c2.get('status') == 'dynamic_drift_detected':
        polluted_flags.append(f'动态注入漂移 (±{c2.get("driftDelta", 0)} tok)')

    if c3.get('status') == 'system_stripped':
        polluted_flags.append('system 提示词被静默丢弃')
    elif c3.get('status') == 'system_downgraded':
        polluted_flags.append('system 提示词被降级/覆盖')

    if c4.get('status') == 'ghost_tools_detected':
        polluted_flags.append('协议层捕获隐形工具调用')
    elif c4.get('status') == 'ghost_tools_suspected':
        polluted_flags.append('疑似逆向 IDE/CLI 工具壳')
    elif c4.get('status') == 'clue':
        warn_flags.append('存在隐形工具/残片线索')

    if c5.get('status') == 'stateful_session_leak':
        polluted_flags.append('有状态会话金丝雀串台实锤')
    elif c5.get('status') == 'cross_user_suspect':
        polluted_flags.append('疑似跨用户上下文串台')

    if c6.get('status') == 'silent_truncation':
        polluted_flags.append('多轮历史静默截断')
    elif c6.get('status') == 'suspected_compaction':
        warn_flags.append('多轮历史疑似摘要失真')

    if polluted_flags:
        verdict = 'context_polluted'
        tone = 'alert'
        label = '检测到上下文污染'
        confounder_warning = '检测到注入上下文污染'
        summary = '检出异常：' + '；'.join(polluted_flags) + '。'
    elif warn_flags:
        verdict = 'mild_packaging'
        tone = 'warn'
        label = '存在轻量包装 / 线索'
        confounder_warning = ''
        summary = '观测到轻微特征：' + '；'.join(warn_flags) + '。'
    elif any(r.get('status') not in ('unavailable', None) for r in results):
        verdict = 'clean'
        tone = 'ok'
        label = '上下文纯净'
        confounder_warning = ''
        summary = (
            '已测污染项未检出异常（未见静态重度注入、动态漂移、system 劫持、协议层隐形工具或会话串台）。'
            if mode == 'http'
            else '当前宿主通道已完成适用项核验（已自动豁免 CLI/桌面端合法宿主机提示词与工具开销）。'
        )
    else:
        verdict = 'unavailable'
        tone = 'muted'
        label = '未测 / 计量不足'
        confounder_warning = ''
        summary = '未获得足够的污染检测有效样本。'

    return {
        'verdict': verdict,
        'verdictLabel': label,
        'tone': tone,
        'polluted': bool(polluted_flags),
        'flags': polluted_flags,
        'warnings': warn_flags,
        'confounderWarning': confounder_warning,
        'summary': summary,
        'cleanBaselineTokens': c1.get('measuredPromptTokens'),
        'estimatedInjectedTokens': c1.get('estimatedInjectedTokens'),
        'items': results,
    }
