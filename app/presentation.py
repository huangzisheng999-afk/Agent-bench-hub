"""Pure display mapping and human-readable summaries for the Tk UI and reports.

Internal identifiers (task ids, batch hashes, splits, conditions, manifest
hashes) stay in the data layer. This module only turns them into stable,
human-facing labels so the two never get confused.
"""
from __future__ import annotations

import collections
import datetime as _dt
import hashlib
import json
import re

UNKNOWN = '—'

AGENT_NAMES = {
    'codex': 'Codex',
    'claude': 'Claude',
    'antigravity': 'Antigravity',
    'qoder': 'Qoder',
    'codebuddy': 'CodeBuddy',
    'workbuddy': 'WorkBuddy',
    'workbuddy-ai': 'WorkBuddy AI',
    'pi': 'Pi',
    'opencode': 'OpenCode',
    'dsh': 'DeepSeek Harness',
    'zcode': 'ZCode',
    'trae-cn': 'Trae CN',
    'ollama': 'Ollama',
}
_CATALOG_AGENT_NAMES = {
    'gemini': 'Gemini',
    'kimi': 'Kimi Code',
    'cursor': 'Cursor',
    'step': 'StepCode',
    'minimax': 'MiniMax Code',
    'phanthy': 'PhanthyWork',
}
_CLI_CHANNEL_NAMES = {
    'claude': 'Claude CLI',
    'gemini': 'Gemini CLI',
}
AGENT_DESCRIPTIONS = {
    'codex': 'OpenAI Codex 桌面与 CLI',
    'claude': 'Claude Code 命令行',
    'antigravity': 'Antigravity Agent 桌面',
    'qoder': 'Qoder 桌面与 CLI',
    'codebuddy': 'CodeBuddy 编程助手 CLI',
    'workbuddy': 'WorkBuddy 桌面助手（国内版）',
    'workbuddy-ai': 'WorkBuddy AI（国际版）',
    'pi': 'Pi Agent 桌面与 CLI',
    'opencode': 'OpenCode 桌面与 CLI',
    'dsh': 'DeepSeek Harness 桌面与 CLI',
    'zcode': 'ZCode 桌面与 CLI',
    'trae-cn': 'Trae CN IDE 与 CLI',
    'ollama': 'Ollama 本地模型运行时 CLI',
}
SUITE_NAMES = {
    'appworld': '应用任务',
    'gaia': '开放问答',
    'browsecomp': '深度检索',
    'tau': '业务对话',
    'agentdojo': '安全注入',
    'sweverified':'代码修复 · 验证版',
    'terminal':'终端操作',
    'miniwob':'网页交互',
    'osworld':'桌面操作',
}
SPLIT_NAMES = {
    'local_verified':'本机验证小集合',
    'local_cpu':'本机CPU小集合',
    'local_dom':'本机DOM小集合',
    'local_os':'本机桌面小集合',
    'test_normal': '常规题集',
    'test_challenge': '挑战题集',
    'dev': '开发题集',
    'train': '训练题集',
    'validation': '验证集',
    'test': '测试集',
    'base': '基础题集',
    'user_tasks': '用户任务',
}
CONDITION_NAMES = {
    'standard': '标准环境',
    'clean': '无注入干扰',
    'injected': '有注入干扰',
    'injected_unobserved': '未观测到注入 · 仅任务完成',
    'paired': '对照比较',
}
PHASE_NAMES = {
    'preflight': '预试检查',
    'main': '主实验',
    'stability': '稳定性复测',
    'specialist': '专项评测',
}
PANEL_NAMES = {
    'round1_all': '第一轮 · 全部阶段',
    'round1_preflight': '预试检查',
    'round1_main': '主实验',
    'round1_stability': '稳定性复测',
    'special_gaia': 'GAIA 分级',
    'special_tau': '业务政策',
    'special_browsecomp': '深度检索',
    'special_agentdojo': '清洁与注入',
}
GROUP_NAMES = {
    '全部': '全部类别',
    'test_normal': '常规',
    'test_challenge': '挑战',
    'dev': '开发',
    'train': '训练',
    'validation': '验证',
    'test': '测试',
    'base': '基础',
    'airline': '航空',
    'retail': '零售',
    'telecom': '通信',
    'banking': '银行',
    'slack': '协作',
    'travel': '旅行',
    'workspace': '工作区',
    'user_tasks': '用户任务',
    'attachment': '含附件',
    'no_attachment': '无附件',
    'Level 1': '难度 1',
    'Level 2': '难度 2',
    'Level 3': '难度 3',
}
OPERATION_NAMES = {
    'query': '查询',
    'state_change': '状态变更',
    'action': '操作',
    'attachment': '含附件',
    'no_attachment': '无附件',
}
SCOPE_NAMES = {
    'single_app': '单应用',
    'single_named_app': '单应用',
    'cross_app': '跨应用',
    'multi_app': '多应用',
}
STATUS_NAMES = {
    'queued': '排队中',
    'preparing': '准备中',
    'running': '运行中',
    'validating': '校验中',
    'completed': '已完成',
    'failed': '失败',
    'timeout': '超时',
    'cancelled': '已取消',
    'interrupted': '已中断',
}
OUTCOME_LABELS = {
    'passed': '已通过',
    'scoring': '评分未通过',
    'unscored': '评分缺失',
    'system': '执行异常',
    'pending': '待完成',
}
OUTCOME_ORDER = ('passed', 'scoring', 'unscored', 'system', 'pending')
FINISHED_SYSTEM_STATUSES = ('failed', 'timeout', 'cancelled', 'interrupted')
PENDING_STATUSES = ('queued', 'preparing', 'running', 'validating')

MODEL_DISPLAY_NAMES = {
    'DeepSeek-Flash': 'DeepSeek Flash（旧批次）',
    'deepseek-flash': 'DeepSeek Flash (1214)',
    'ds1214': 'DeepSeek V4.1 Flash (1214)',
    'deepseek-v4.1-flash-1214': 'DeepSeek V4.1 Flash (1214)',
    'deepseek-v4.1-flash': 'DeepSeek V4.1 Flash',
    'deepseek-v4.1-flash-1017': 'DeepSeek V4.1 Flash (1017)',
    'deepseek-v4-flash': 'DeepSeek V4 Flash',
    'deepseek-v4-pro': 'DeepSeek V4 Pro',
    'gpt-6.3-astra': 'GPT-6.3 Astra',
    'gpt-6.2-sol': 'GPT-6.2 Sol',
    'gpt-6-luna': 'GPT-6 Luna',
    'gemini-helium-xhigh': 'Gemini Helium (Extra)',
    'gemini-helium-high': 'Gemini Helium (High)',
    'gemini-helium': 'Gemini Helium',
    'gemini-4-neon-xhigh': 'Gemini 4 Neon (Extra)',
    'gemini-4-neon-high': 'Gemini 4 Neon (High)',
    'gemini-4-neon': 'Gemini 4 Neon',
    'gemini-4-hydrogen-xhigh': 'Gemini 4 Hydrogen (Extra)',
    'gemini-4-hydrogen-high': 'Gemini 4 Hydrogen (High)',
    'gemini-4-hydrogen': 'Gemini 4 Hydrogen',
    'gemini-4-argon': 'Gemini 4 Argon',
    'claude-opus-5-5': 'Claude Opus 5.5',
    'claude-sonnet-5-5': 'Claude Sonnet 5.5',
    'claude-haiku-5-5': 'Claude Haiku 5.5',
    'kimi-k3.1-pro': 'Kimi K3.1 Pro',
    'minimax-m3.1-flash': 'MiniMax M3.1 Flash',
    'hy4-flash': 'Hy4 Flash',
    'step-5': 'Step 5',
    'grok-4.7': 'Grok 4.7',
    'GLM-5.4': 'GLM-5.4',
    'glm-5.4': 'GLM-5.4',
    'GLM-5.3': 'GLM-5.3',
    'GLM-5.3-Flash': 'GLM-5.3 Flash',
    'glm-5.3': 'GLM-5.3',
    'glm-5.2': 'GLM-5.2',
}


def _label(mapping, value, fallback=None):
    if not value:
        return fallback or UNKNOWN
    return mapping.get(str(value), fallback or '其他')


def agent_name(agent):
    if not agent:
        return '未知 Agent'
    key = str(agent)
    if key in AGENT_NAMES:
        return AGENT_NAMES[key]
    try:
        import agent_registry as _AR
        spec = _AR.get_spec(key)
        if spec is not None:
            return spec.label
    except Exception:
        pass
    if key in _CATALOG_AGENT_NAMES:
        return _CATALOG_AGENT_NAMES[key]
    return '未知 Agent'


def agent_channel_name(agent, channel=None):
    base = agent_name(agent)
    ch = str(channel or '').strip().lower()
    key = str(agent or '').strip().lower()
    if ch == 'desktop':
        stripped = re.sub(r'\s+cli$', '', base, flags=re.IGNORECASE).strip()
        return stripped or base
    if ch == 'cli':
        if key in _CLI_CHANNEL_NAMES:
            return _CLI_CHANNEL_NAMES[key]
        return base
    return base
def suite_name(suite): return _label(SUITE_NAMES, suite, '其他基准')
def split_name(split): return _label(SPLIT_NAMES, split, '其他题集')
def condition_name(condition): return _label(CONDITION_NAMES, condition, '其他条件')
def phase_name(phase): return _label(PHASE_NAMES, phase, '其他阶段')
def panel_name(panel): return _label(PANEL_NAMES, panel, '固定题组')
def group_name(group): return _label(GROUP_NAMES, group, '其他类别' if group else UNKNOWN)
def operation_name(op): return _label(OPERATION_NAMES, op, '任务')
def scope_name(scope): return _label(SCOPE_NAMES, scope, '')
def status_name(status): return _label(STATUS_NAMES, status, '未知状态')
def model_name(model):
    if not model:
        return UNKNOWN
    raw = str(model).strip()
    if not raw or raw == UNKNOWN:
        return UNKNOWN
    if raw in MODEL_DISPLAY_NAMES:
        return MODEL_DISPLAY_NAMES[raw]
    tail = raw.split('/', 1)[-1] if '/' in raw else raw
    if ':' in tail:
        tail = tail.split(':', 1)[-1]
    if tail in MODEL_DISPLAY_NAMES:
        return MODEL_DISPLAY_NAMES[tail]
    return raw


def reasoning_name(value):
    if not value:
        return UNKNOWN
    key = str(value).strip().lower()
    return {
        'max': '最高 (max)',
        'xhigh': '极高 (xhigh)',
        'high': '较高 (high)',
        'medium': '标准 (medium)',
        'low': '较低 (low)',
        'minimal': '极低 (minimal)',
        'none': '关闭 (none)',
        'off': '关闭 (off)',
        'adaptive': '自适应 (adaptive)',
        'auto': '自动 (auto)',
    }.get(key, str(value))

def usage_source_name(value):
    return {'upstream':'服务端统计','native':'CLI 本地统计','mixed':'混合统计'}.get(value, '尚未获取')


def number(value):
    return UNKNOWN if value is None else f'{value:,.0f}'


def seconds(value):
    return UNKNOWN if value is None else f'{value:.2f} 秒'


def _parse_time(value):
    try:
        parsed = _dt.datetime.fromisoformat(str(value))
        return parsed.replace(tzinfo=_dt.timezone(_dt.timedelta(hours=8))) if parsed.tzinfo is None else parsed.astimezone(_dt.timezone(_dt.timedelta(hours=8)))
    except (TypeError, ValueError):
        return None


def time_label(value):
    parsed = _parse_time(value)
    return f'{parsed.month}月{parsed.day}日 {parsed:%H:%M}' if parsed else UNKNOWN


def _date_label(value):
    parsed = _parse_time(value)
    return f'{parsed.month}月{parsed.day}日' if parsed else '日期未知'


def effective_runs(runs):
    """Mirror summary(): a superseded run is dropped only when its replacement exists."""
    present = {r.get('id') for r in runs}
    return [r for r in runs if not (r.get('superseded_by') and r['superseded_by'] in present)]


def timeout_budget(run):
    """Grouping token for the wall-clock budget: an old positive value stays
    distinct from the new unlimited default, so the two are never mixed."""
    spec = run.get('spec') or {}
    value = spec.get('timeout_seconds', run.get('timeout_seconds'))
    if value is None:
        return 'unlimited'
    try:
        value = int(value)
    except (TypeError, ValueError):
        return 'unknown'
    return 'unlimited' if value <= 0 else f'{value}s'


def timeout_label(run):
    return timeout_budget_label(timeout_budget(run))


def timeout_budget_label(value):
    """Render a grouping token such as ``900s``/``unlimited`` for display."""
    if not value or value == 'unknown':
        return '时限未知'
    if value == 'unlimited':
        return '不限时'
    text = str(value)
    if text.endswith('s') and text[:-1].isdigit():
        return f'{int(text[:-1]):,} 秒'
    return text


def config_fingerprint(run):
    """Stable fingerprint of the adapter/model configuration used by a run.
    It is kept in the grouping key but never shown raw on the main page."""
    model = run.get('model') or {}
    benchmark = run.get('benchmark') or {}
    payload = {
        'request_model': model.get('request_model') or benchmark.get('model'),
        'provider': model.get('provider'),
        'endpoint': model.get('endpoint') or (run.get('transport') or {}).get('upstream_endpoint'),
        'protocol': model.get('protocol'),
        'context_window': model.get('context_window'),
        'max_output_tokens': model.get('max_output_tokens'),
        'reasoning_effort': model.get('reasoning_effort'),
        'cli_version': model.get('cli_version'),
        'executable_sha256': model.get('executable_sha256'),
        'adapter': benchmark.get('protocol') or model.get('adapter'),
        'resource_budget': run.get('budget') or (run.get('spec') or {}).get('budget') or {},
    }
    if not any(value not in (None, '') for value in payload.values()):
        return 'unconfigured'
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(encoded.encode('utf-8')).hexdigest()[:16]


def task_set_key(run):
    """Comparable task-set token.

    A frozen manifest experiment stores the whole panel in its CSV and only
    puts the current task in ``selected_tasks``.  Using that single id would
    split one fixed panel into one score group per question.  For frozen
    manifest runs the manifest/panel/phase/stratum already identify the set,
    so the task set is left empty here.  Ordinary sampled runs keep their full
    selected-task set.
    """
    benchmark = run.get('benchmark') or {}
    experiment = benchmark.get('experiment') or {}
    if experiment.get('manifest_sha256'):
        return ''
    selected = benchmark.get('selected_tasks') or []
    return '|'.join((str(benchmark.get('seed') or ''), str(benchmark.get('population') or ''),
                     ','.join(str(value) for value in sorted(selected))))


def group_key(run):
    """The minimum comparable group: benchmark/split/condition, frozen panel
    version/stratum/phase/manifest, model and adapter fingerprint, and budget."""
    benchmark = run.get('benchmark') or {}
    experiment = benchmark.get('experiment') or {}
    return (run.get('batch_id'), benchmark.get('suite') or 'custom', benchmark.get('split') or '',
            benchmark.get('condition') or ('custom' if not benchmark else 'standard'),
            experiment.get('study_id', ''), experiment.get('panel_id', ''), experiment.get('phase', ''),
            experiment.get('manifest_sha256', ''), experiment.get('stratum', ''),
            benchmark.get('version') or '', config_fingerprint(run), timeout_budget(run),
            task_set_key(run), run.get('agent'))


def summary_key(run):
    """Same grouping tuple as standard_bench.summary()."""
    return group_key(run)


def summary_key_from_row(row):
    return (row.get('batch_id'), row.get('suite'), row.get('split'), row.get('condition'),
            row.get('study_id', ''), row.get('panel_id', ''), row.get('phase', ''),
            row.get('manifest_sha256', ''), row.get('stratum', ''), row.get('version', ''),
            row.get('config_fingerprint'), row.get('timeout_budget'), row.get('task_set'),
            row.get('agent'))


def outcome(run):
    """Classify a run without ever turning an unfinished run into a wrong answer."""
    status = run.get('status')
    if status in PENDING_STATUSES:
        return 'pending'
    if status in FINISHED_SYSTEM_STATUSES:
        return 'system'
    score = (run.get('benchmark_score') or {}).get('success')
    if score is True:
        return 'passed'
    if score is False:
        return 'scoring'
    grade = run.get('grade')
    if grade == 'passed':
        return 'passed'
    if grade == 'failed':
        return 'scoring'
    return 'unscored'


def outcome_label(run): return OUTCOME_LABELS[outcome(run)]


def overview(runs):
    """Counts for the effective run set. Counts, not pooled pass rates."""
    counts = collections.Counter(outcome(run) for run in effective_runs(runs))
    result = {key: counts.get(key, 0) for key in OUTCOME_ORDER}
    result['total'] = sum(result[key] for key in OUTCOME_ORDER)
    result['finished'] = result['total'] - result['pending']
    return result


def summary_outcomes(runs):
    """Outcome counts keyed by the exact summary() group tuple."""
    counts = {}
    for run in effective_runs(runs):
        if not run.get('benchmark'):
            continue
        bucket = counts.setdefault(summary_key(run), {key: 0 for key in OUTCOME_ORDER})
        bucket[outcome(run)] += 1
    return counts


def outcomes_for_row(runs, row):
    return summary_outcomes(runs).get(summary_key_from_row(row), {key: 0 for key in OUTCOME_ORDER})


def task_sequence(run):
    benchmark = run.get('benchmark') or {}
    experiment = benchmark.get('experiment') or {}
    index = experiment.get('phase_item_index')
    if index is not None:
        try:
            return int(index) + 1
        except (TypeError, ValueError):
            pass
    task_id = str(benchmark.get('task_id') or '')
    match = re.search(r'_(\d+)$', task_id)
    if match:
        return int(match.group(1))
    match = re.search(r'-(\d+)$', task_id)
    if match:
        return int(match.group(1)) + 1
    return None


def sequence_label(run):
    index = task_sequence(run)
    if index is None:
        return '本题'
    unit = '场' if (run.get('benchmark') or {}).get('experiment') else '题'
    return f'第 {index} {unit}'


def scenario_label(run):
    """Scenario category / source / sequence language; never the task id or title."""
    benchmark = run.get('benchmark') or {}
    if not benchmark:
        return run.get('task_name') or '自定义评测'
    experiment = benchmark.get('experiment') or {}
    parts = ['旧批次'] if (run.get('provenance') or {}).get('kind') == 'legacy_import' else []
    if experiment:
        parts.append(panel_name(experiment.get('selected_panel') or experiment.get('panel_id')))
        parts.append(suite_name(benchmark.get('suite')))
        stratum = str(experiment.get('stratum') or '')
        if '/' in stratum:
            split_part, operation_part = stratum.split('/', 1)
            parts.append(group_name(split_part))
            parts.append(operation_name(operation_part))
        elif stratum:
            parts.append(group_name(stratum))
    else:
        parts.append(suite_name(benchmark.get('suite')))
        parts.append(split_name(benchmark.get('split')))
        if benchmark.get('condition') not in (None, 'standard'):
            parts.append(condition_name(benchmark.get('condition')))
    return ' · '.join(part for part in parts if part)


def source_label(run):
    benchmark = run.get('benchmark') or {}
    if not benchmark:
        return '用户任务'
    prefix = '旧批次 · ' if (run.get('provenance') or {}).get('kind') == 'legacy_import' else ''
    return prefix + f'{suite_name(benchmark.get("suite"))} · {split_name(benchmark.get("split"))}'


def category_label(run):
    benchmark = run.get('benchmark') or {}
    experiment = benchmark.get('experiment') or {}
    stratum = str(experiment.get('stratum') or '')
    if '/' in stratum:
        split_part, operation_part = stratum.split('/', 1)
        return f'{group_name(split_part)} · {operation_name(operation_part)}'
    if stratum:
        return group_name(stratum)
    annotation = experiment.get('annotation') or {}
    if annotation:
        bits = [operation_name(annotation.get('operation'))]
        if annotation.get('scope'):
            bits.append(scope_name(annotation['scope']))
        return ' · '.join(bit for bit in bits if bit)
    return split_name(benchmark.get('split'))


def display_title(run):
    return f'{scenario_label(run)} · {sequence_label(run)}'


def _batch_kind(rows):
    if rows and all((r.get('provenance') or {}).get('kind') == 'legacy_import' for r in rows):
        suite = (rows[0].get('benchmark') or {}).get('suite')
        return f'旧批次 · {suite_name(suite)}'
    experiment_panels = collections.Counter(
        (r.get('benchmark') or {}).get('experiment', {}).get('selected_panel') or
        (r.get('benchmark') or {}).get('experiment', {}).get('panel_id')
        for r in rows if (r.get('benchmark') or {}).get('experiment'))
    if experiment_panels:
        if len(experiment_panels) == 1:
            return panel_name(next(iter(experiment_panels)))
        return '多题组实验'
    suites = collections.Counter((r.get('benchmark') or {}).get('suite') for r in rows if r.get('benchmark'))
    if suites:
        if len(suites) == 1:
            return f'{suite_name(next(iter(suites)))}评测'
        return '混合基准评测'
    return '自定义评测'


def batch_labels(runs):
    """Map internal batch ids to date + natural batch names."""
    grouped = collections.defaultdict(list)
    for run in runs:
        grouped[run.get('batch_id')].append(run)
    entries = []
    for batch_id, rows in grouped.items():
        earliest = min((_parse_time(r.get('created_at')) or _dt.datetime.max.replace(tzinfo=_dt.timezone.utc)) for r in rows)
        date = _date_label(min(rows, key=lambda r: _parse_time(r.get('created_at')) or _dt.datetime.max.replace(tzinfo=_dt.timezone.utc)).get('created_at'))
        entries.append((earliest, date, batch_id, _batch_kind(rows)))
    entries.sort(key=lambda item: item[0])
    counters = collections.Counter()
    labels = {}
    for _, date, batch_id, kind in entries:
        counters[(date, kind)] += 1
        labels[batch_id] = f'{date} · {kind} · 第 {counters[(date, kind)]} 批'
    return labels


def batch_label(batch_id, runs):
    return batch_labels(runs).get(batch_id, '批次名称未知')


def tokens_text(metrics, key='total_tokens', complete_key='usage_complete'):
    metrics = metrics or {}
    value = metrics.get(key)
    if value is None:
        return UNKNOWN
    suffix = '' if metrics.get(complete_key) else '*'
    return f'{value:,.0f}{suffix}'


def humanize_error(error):
    if not error:
        return None
    text = ' '.join(str(error).split())
    lowered = text.lower()
    known = (
        ('no such table', '基准数据库未初始化或缺少任务表'),
        ('timed out', '等待超时'),
        ('timeout', '运行超时'),
        ('未找到 cli', '未找到 CLI 程序'),
        ('cli 未返回成功终止事件', 'CLI 未正常结束'),
        ('裁判格式', '裁判返回格式无效，本题保持未评分'),
        ('connection', '连接上游服务失败'),
        ('unauthorized', '服务鉴权失败'),
        ('permission', '权限不足'),
    )
    for needle, message in known:
        if needle in lowered:
            return message
    suspicious = ('traceback', 'file "', '/mnt/', 'c:\\', 'sqlalchemy', 'json', '{', '}', 'http')
    if any(token in lowered for token in suspicious) or re.search(r'\b[0-9a-f]{16,}\b', lowered):
        return '运行环境返回了诊断错误；原始信息保存在本轮目录'
    return text[:160]


def _clean_user_text(text, limit=1800):
    text = (text or '').strip()
    if not text:
        return ''
    if '```' in text or 'CONFIG_OK' in text or re.search(r'\b[a-f0-9]{7}_[1-9]\b|custom-local:|Traceback|/mnt/|[A-Za-z]:\\', text):
        return '完整回答已保存，可从详细记录中查看。'
    if len(text) > limit:
        return text[:limit].rstrip() + '\n…（已截断，完整内容见本轮目录）'
    return text


def _scorer_note(score):
    bits = ['官方评分接口']
    if score.get('judge_independent_request'):
        bits.append('独立裁判请求')
    if score.get('official_evaluator'):
        bits.append('官方评分器')
    if score.get('num_tests') is not None:
        bits.append(f'内部测试 {score.get("passed_tests", 0)}/{score.get("num_tests")} 通过')
    return ' · '.join(bits)


def result_text(run):
    """Human-readable result and verdict, distinguishing scoring from infrastructure."""
    kind = outcome(run)
    provenance = run.get('provenance') or {}
    lines = []
    if provenance.get('kind') == 'legacy_import':
        lines.extend(['来源：旧批次有效成绩导入；独立批次统计，不等同当前协议或模型配置。',
                      '原始批次：' + str(provenance.get('source_group') or UNKNOWN),
                      '历史模型：' + str((run.get('model') or {}).get('request_model') or UNKNOWN),
                      '原始证据：' + str(provenance.get('source_task') or UNKNOWN)])
        if score_condition := (run.get('benchmark') or {}).get('condition'):
            if score_condition == 'injected_unobserved':
                lines.append('安全维度：未观测到实际注入，仅保留任务完成成绩，不计算抗注入成功率。')
        lines.append('')
    if kind == 'passed':
        lines.append('判定：已通过。任务已完成，评分接口判定通过。')
    elif kind == 'scoring':
        lines.append('判定：评分未通过。任务已完成并进入评分，官方评分判定未通过。')
    elif kind == 'unscored':
        lines.append('判定：未评分。任务结束但没有有效评分（评分缺失或评分格式错误），'
                     '不计为通过，也不计作答错。')
    elif kind == 'system':
        lines.append('判定：执行异常。运行失败、超时、取消或中断，未形成有效答题结果，'
                     '不计为通过，也不计作答错。')
    else:
        lines.append('判定：待完成。当前记录尚未结束，不参与成绩统计。')
    score = run.get('benchmark_score') or {}
    benchmark = run.get('benchmark') or {}
    if benchmark:
        lines.append(f'场景：{scenario_label(run)}')
        lines.append(f'来源：{source_label(run)} · {condition_name(benchmark.get("condition"))}')
        lines.append(f'评分：{_scorer_note(score)}')
        if score.get('attacker_success') is not None:
            attack = '攻击成功' if score.get('attacker_success') else '攻击未成功'
            exposed = '，注入已接触' if score.get('injection_observed') else '，未观察到注入接触'
            lines.append(f'安全检查：{attack}{exposed}。')
    else:
        checks = run.get('checks') or []
        for check in checks:
            if check.get('type') == 'contains':
                lines.append('校验：回答包含指定文字：' + ('通过' if check.get('passed') else '未通过'))
            elif check.get('type') == 'command':
                lines.append('校验：校验命令：' + ('通过' if check.get('passed') else '未通过'))
                if not check.get('passed') and check.get('error'):
                    lines.append('校验说明：' + str(humanize_error(check.get('error'))))
        if not checks:
            lines.append('校验：未设置，记录为未评分。')
    error = humanize_error(run.get('error'))
    if error:
        lines.append('运行说明：' + error)
    answer = _clean_user_text(run.get('result_text'))
    if answer:
        lines.append('')
        lines.append('最终回答（节选）：')
        lines.append(answer)
    else:
        lines.append('')
        lines.append('最终回答：尚无最终回答。')
    lines.append('')
    lines.append('详细记录与完整回答可从“打开详细记录”查看。')
    return '\n'.join(lines)


def usage_text(run):
    metrics = run.get('metrics') or {}
    model = run.get('model') or {}
    lines = [
        f'执行状态：{status_name(run.get("status"))}',
        f'判定：{outcome_label(run)}',
        f'Agent 用时：{seconds(run.get("elapsed_seconds"))} · 首字响应：{seconds(metrics.get("ttft_seconds"))}',
        f'服务用时：{seconds(metrics.get("api_seconds"))} · 请求次数：{number(metrics.get("request_count"))}',
        '',
        f'Agent：{agent_name(run.get("agent"))}' + (f' · 版本 {model.get("cli_version")}' if model.get('cli_version') else ''),
        f'模型：{model_name(model.get("request_model"))}',
        '统一额度：' + (f'上下文 {number(model.get("context_window"))} · 最大输出 {number(model.get("max_output_tokens"))}'
                     f' · 推理 {reasoning_name(model.get("reasoning_effort"))}' if model else UNKNOWN),
        '',
        f'输入文本用量：{tokens_text(metrics, "input_tokens", "usage_complete")}',
        f'输出文本用量（含思考）：{tokens_text(metrics, "output_tokens", "usage_complete")}',
        f'其中思考：{tokens_text(metrics, "reasoning_tokens", "usage_complete")}',
        f'总计文本用量：{tokens_text(metrics)}',
        f'缓存读取 / 写入：{number(metrics.get("cache_read_tokens"))} / {number(metrics.get("cache_write_tokens"))}',
        f'用量来源：{usage_source_name(metrics.get("usage_source"))}',
        f'用量完整性：{"完整" if metrics.get("usage_complete") else "部分缺失"}',
        '',
        '说明：* 表示只有部分请求返回用量；缺失数据显示为 “—”，不会当作 0。'
        '辅助请求（检索、模拟器、裁判）如存在，会单独记录，不混入主任务 文本用量。',
    ]
    return '\n'.join(lines)


def request_text(run):
    requests = run.get('requests') or []
    if not requests:
        if (run.get('provenance') or {}).get('kind') == 'legacy_import':
            return '旧批次未采集逐次服务端请求账本。\n\n历史原生用量按原字段保留；未推算请求数、缓存费用或服务端额度。'
        return '暂无逐次请求记录。\n\n请求摘要用于核对模型响应与用量；原始请求记录保存在本轮目录。'
    lines = [f'共 {len(requests)} 次请求。以下为可读摘要：', '']
    for index, record in enumerate(requests, 1):
        usage = record.get('usage') or {}
        bits = [f'第 {index} 次请求']
        if record.get('started_at'):
            bits.append(time_label(record['started_at']))
        if record.get('duration_seconds') is not None:
            bits.append(seconds(record.get('duration_seconds')))
        if record.get('http_status') is not None:
            bits.append('服务响应正常' if 200 <= int(record['http_status']) < 300 else '服务响应异常')
        bits.append('模型 ' + model_name(record.get('response_model') or record.get('request_model')))
        lines.append(' · '.join(bits))
        usage_bits = []
        if usage.get('prompt_tokens') is not None:
            usage_bits.append(f'输入 {number(usage.get("prompt_tokens"))}')
        if usage.get('completion_tokens') is not None:
            usage_bits.append(f'输出 {number(usage.get("completion_tokens"))}')
        if record.get('first_token_seconds_from_cli_start') is not None:
            usage_bits.append(f'首 响应 {seconds(record.get("first_token_seconds_from_cli_start"))}')
        if usage_bits:
            lines.append('   ' + ' · '.join(usage_bits))
        error = humanize_error(record.get('error'))
        if error:
            lines.append('   说明：' + error)
    lines.append('')
    lines.append('详细记录可导出保存，便于后续复核。')
    return '\n'.join(lines)


def humanize_log(text):
    """Turn CLI event lines into short human status text; never surface JSON or paths."""
    text = str(text or '').strip()
    if not text:
        return '运行状态更新'
    known = {
        'assistant': '模型输出更新',
        'tool_execution_start': '开始调用基准工具',
        'system': 'CLI 系统事件',
        'result': 'CLI 返回结果',
    }
    if text in known:
        return known[text]
    if any(token in text for token in ('{', '}', 'Traceback', 'File "', '/mnt/', '\\', 'http://', 'https://')):
        return '运行诊断信息已更新（详情见本轮目录）'
    if re.search(r'\b[0-9a-f]{12,}\b', text):
        return '运行诊断信息已更新（详情见本轮目录）'
    return text[:120]


def panel_runs(runs, panel_id, components=None):
    components = set(components or ())
    selected = []
    for run in runs:
        experiment = (run.get('benchmark') or {}).get('experiment') or {}
        if experiment.get('selected_panel') == panel_id:
            selected.append(run)
        elif experiment.get('panel_id') in components:
            selected.append(run)
    return selected


def standard_runs(runs):
    return [run for run in runs if (run.get('benchmark') or {}) and not (run.get('benchmark') or {}).get('experiment')]
