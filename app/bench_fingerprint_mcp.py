"""Lightweight Stdio MCP Server (JSON-RPC 2.0) for Desktop In-Session Model Fingerprinting.

Pure Python standard library, zero external dependencies, read-only against bundled
reference banks (`pamela-openrouter-8cell-v1.json` + `tokenizer_bank.json`).

Desktop clients that support MCP (Antigravity, Codex App, Claude Desktop, Cursor,
Trae, WorkBuddy) can invoke these tools directly inside a chat session without
exposing API keys:
- `get_pamela_probes`: Fetch exact 4-cell or 8-cell Pamela multilingual prompts.
- `identify_from_samples`: Score collected answers against the 161-model reference bank
  (+ custom enrolled models) and return Top-5 real models, JSD, threshold & verdict.
- `search_fingerprint_bank`: Query built-in 161 behavioral + 280 tokenizer coverage.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from typing import Any

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import dubias_detector as DD
import model_identifier as MI
import model_profiles as MP
import specific_probes as SP

SERVER_INFO = {
    'name': 'agent-bench-fingerprint',
    'version': '1.0.0',
}

TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        'name': 'get_dubias_challenges',
        'description': 'Return 3 independent Dubias 2026-12 integer-choice challenges [1..355] that identify 89 latest flagship models including deepseek-v4.1-flash-1214 (ds1214), deepseek-v4.1-flash-1017, gpt-6.3-astra, gemini-4-neon, gemini-helium, and claude-opus-5.6.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'count': {'type': 'integer', 'default': 3, 'minimum': 1, 'maximum': 3},
            },
        },
    },
    {
        'name': 'identify_from_dubias_outputs',
        'description': 'Score 1-3 Dubias integer-choice replies against the 2026-12-22 89-model flagship detector (covers ds1214 / deepseek-v4.1-flash-1214, gpt-6.3-astra, gemini-4/helium, claude-5.6) and return calibrated Top-5 probabilities & swap verdict.',
        'inputSchema': {
            'type': 'object',
            'required': ['outputs'],
            'properties': {
                'outputs': {
                    'type': 'array',
                    'items': {
                        'type': 'object',
                        'properties': {
                            'text': {'type': 'string'},
                            'expected_count': {'type': 'integer', 'default': 300},
                        },
                        'required': ['text'],
                    },
                },
                'claimed_model': {'type': 'string', 'default': ''},
            },
        },
    },
    {
        'name': 'get_pamela_probes',
        'description': 'Return the exact Pamela multilingual behavioral fingerprint prompts (4-cell quick or 8-cell standard) for independent sampling inside a desktop client.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'profile': {
                    'type': 'string',
                    'enum': ['quick', 'standard'],
                    'default': 'quick',
                    'description': 'quick (4 cells x 5 samples) or standard (8 cells x 5 samples)',
                },
            },
        },
    },
    {
        'name': 'identify_from_samples',
        'description': 'Compare collected Pamela probe answers against the bundled 161-model behavioral bank (+ custom enrolled models) and return Top-5 most likely real models, JSD scores, open-set rejection, and swap verdict.',
        'inputSchema': {
            'type': 'object',
            'required': ['samples'],
            'properties': {
                'samples': {
                    'type': 'object',
                    'description': 'Mapping from Pamela cell id (e.g. "animal-random|en") to list of answer strings or {answer: count} dict.',
                },
                'claimed_model': {
                    'type': 'string',
                    'default': '',
                    'description': 'Optional claimed model name to check for swap/mismatch.',
                },
            },
        },
    },
    {
        'name': 'search_fingerprint_bank',
        'description': 'Search the bundled 161 behavioral + 280 tokenizer reference fingerprint bank.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'query': {'type': 'string', 'default': ''},
                'limit': {'type': 'integer', 'default': 30},
            },
        },
    },
    {
        'name': 'get_model_specific_probes',
        'description': 'Generate seed-randomized micro-media probes (image/audio/video_av_sync/pdf + stateless canary) and return their isolated file paths, prompts, and declarative capability profile for the claimed model.',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'claimed_model': {'type': 'string', 'default': ''},
                'modalities': {
                    'type': 'array',
                    'items': {'type': 'string', 'enum': ['image', 'audio', 'video_av_sync', 'pdf']},
                },
            },
        },
    },
    {
        'name': 'grade_model_specific_reply',
        'description': 'Deterministically grade a reply to a model-specific micro-media or stateless canary probe generated by get_model_specific_probes using its seed and kind.',
        'inputSchema': {
            'type': 'object',
            'required': ['kind', 'seed', 'reply_text'],
            'properties': {
                'kind': {'type': 'string', 'enum': ['image', 'audio', 'video_av_sync', 'pdf', 'c5_canary']},
                'seed': {'type': 'integer'},
                'pack_id': {'type': 'string'},
                'revision': {'type': 'integer'},
                'reply_text': {'type': 'string'},
                'claimed_model': {'type': 'string', 'default': ''},
            },
        },
    },
]


def _default_identifier() -> MI.ModelIdentifier:
    home = Path(os.environ.get('AGENT_BENCH_HOME') or (APP_DIR.parent / 'mcp-data'))
    data_dir = home / 'data' if (home / 'data').exists() else home
    return MI.ModelIdentifier(
        custom_bank_path=data_dir / 'custom-fingerprint-bank.json',
        runs_store_path=data_dir / 'ident-runs.json',
    )


def handle_rpc_request(
    req: dict[str, Any],
    *,
    identifier: MI.ModelIdentifier | None = None,
) -> dict[str, Any] | None:
    """Process one JSON-RPC 2.0 MCP request and return a JSON-RPC response (or None for notifications)."""
    method = str(req.get('method') or '')
    req_id = req.get('id')
    params = req.get('params') if isinstance(req.get('params'), dict) else {}

    if method == 'notifications/initialized' or (method.startswith('notifications/') and req_id is None):
        return None

    def ok(result: Any) -> dict[str, Any]:
        return {'jsonrpc': '2.0', 'id': req_id, 'result': result}

    def err(code: int, message: str) -> dict[str, Any]:
        return {'jsonrpc': '2.0', 'id': req_id, 'error': {'code': code, 'message': message}}

    if method == 'initialize':
        return ok({
            'protocolVersion': '2024-11-05',
            'capabilities': {'tools': {}},
            'serverInfo': SERVER_INFO,
        })

    if method == 'ping':
        return ok({})

    if method == 'tools/list':
        return ok({'tools': TOOLS_SCHEMA})

    if method == 'tools/call':
        name = str(params.get('name') or '')
        args = params.get('arguments') if isinstance(params.get('arguments'), dict) else {}
        ident = identifier or _default_identifier()

        try:
            if name == 'get_dubias_challenges':
                cnt = max(1, min(3, int(args.get('count') or 3)))
                chs = DD.generate_dubias_challenges(count=cnt)
                out = {
                    'engine': 'dubias-2026-12',
                    'modelsCount': len(ident.dubias.model_ids),
                    'challenges': chs,
                    'guidance': 'Answer each of the 3 challenges in an independent context without tools/code, then pass all 3 replies to identify_from_dubias_outputs (covers deepseek-v4.1-flash-1214 / ds1214, gpt-6.3-astra, gemini-4-neon, claude-opus-5.5).',
                }
            elif name == 'identify_from_dubias_outputs':
                raw_outputs = args.get('outputs')
                if not isinstance(raw_outputs, list) or not raw_outputs:
                    raise ValueError('outputs must be a non-empty array of strings or {text, expected_count}')
                from fingerprint_desktop import parse_packet, admit
                norm_outputs = parse_packet(json.dumps(raw_outputs))
                admit([], norm_outputs)
                report = ident.score_dubias_outputs(
                    norm_outputs,
                    claimed_model=str(args.get('claimed_model') or ''),
                    source_mode='mcp',
                    target='mcp:desktop-session',
                    simulated=False,
                    note=f'通过 MCP 工具回传的 Dubias 2026-12（{len(ident.dubias.model_ids)} 旗舰）数值序列回答。',
                    record=False,
                )
                out = {
                    'engine': 'dubias-2026-12',
                    'source': report['source'], 'samples':report.get('samples',[]),
                    'canSaveTrustedBaseline':False, 'context':report['context'],
                    'verdict': report['verdict'],
                    'verdictLabel': report['verdictLabel'],
                    'summary': report['summary'],
                    'claimedModel': report['claimedModel'],
                    'claimedMatch': report['claimedMatch'],
                    'topMatches': report['topMatches'],
                    'samplesValid': report['samplesValid'],
                    'checks': report.get('checks',[]),
                    'evidenceDigest': report.get('evidenceDigest'),
                    'challengeEvidence': report.get('challengeEvidence',[]),
                    'mixScreen': report.get('mixScreen'),
                }
            elif name == 'get_pamela_probes':
                prof = 'standard' if str(args.get('profile') or 'quick').lower() == 'standard' else 'quick'
                n = 8 if prof == 'standard' else 4
                probes = list(MI.PAMELA_PROBES[:n])
                out = {
                    'profile': prof,
                    'cells': n,
                    'recommendedSamplesPerCell': 5,
                    'probes': probes,
                    'guidance': 'For accurate behavioral attribution, sample each probe across independent fresh contexts or subagents with temperature ~1.0, then pass all answers to identify_from_samples.',
                }
            elif name == 'identify_from_samples':
                raw_samples = args.get('samples')
                if not isinstance(raw_samples, dict) or not raw_samples:
                    raise ValueError('samples must be a non-empty object mapping cell_id -> answers')
                probe_map = {p['id']: p for p in MI.PAMELA_PROBES}
                observed: dict[str, dict[str, int]] = {}
                for cid, val in raw_samples.items():
                    probe = probe_map.get(str(cid))
                    if not probe:
                        continue
                    bucket: dict[str, int] = {}
                    if isinstance(val, list):
                        for item in val:
                            norm = MI.normalize_pamela_answer(item, probe)
                            if norm['answerClass'] == 'valid' and norm['answer']:
                                bucket[norm['answer']] = bucket.get(norm['answer'], 0) + 1
                    elif isinstance(val, dict):
                        for ans, cnt in val.items():
                            norm = MI.normalize_pamela_answer(ans, probe)
                            if norm['answerClass'] == 'valid' and norm['answer']:
                                if type(cnt) is not int or not 1<=cnt<=15:
                                    raise ValueError('invalid per-cell count')
                                bucket[norm['answer']] = bucket.get(norm['answer'], 0) + cnt
                    elif isinstance(val, str):
                        norm = MI.normalize_pamela_answer(val, probe)
                        if norm['answerClass'] == 'valid' and norm['answer']:
                            bucket[norm['answer']] = 1
                    if bucket:
                        observed[probe['id']] = bucket
                report = ident.score_observed_cells(
                    observed,
                    claimed_model=str(args.get('claimed_model') or ''),
                    source_mode='mcp',
                    target='mcp:desktop-session',
                    profile_key='standard' if len(observed) >= 6 else 'quick',
                    simulated=False,
                    note='通过 MCP 会话内自测工具回传的 Pamela 行为分布。',
                    record=False,
                )
                out = {
                    'verdict': report['verdict'],
                    'verdictLabel': report['verdictLabel'],
                    'summary': report['summary'],
                    'threshold': report['threshold'],
                    'eerPct': report['eerPct'],
                    'openSetRejected': report['openSetRejected'],
                    'claimedModel': report['claimedModel'],
                    'claimedMatch': report['claimedMatch'],
                    'topMatches': report['topMatches'],
                    'samplesValid': report['samplesValid'],
                    'checks': report.get('checks',[]),
                    'evidenceDigest': report.get('evidenceDigest'),
                    'challengeEvidence': report.get('challengeEvidence',[]),
                    'mixScreen': report.get('mixScreen'),
                }
            elif name == 'search_fingerprint_bank':
                out = ident.list_bank(
                    query=str(args.get('query') or ''),
                    limit=int(args.get('limit') or 30),
                )
            elif name == 'get_model_specific_probes':
                claimed = str(args.get('claimed_model') or '').strip()
                mods_raw = args.get('modalities')
                mods = tuple(str(x) for x in mods_raw) if isinstance(mods_raw, list) and mods_raw else ('image', 'audio', 'video_av_sync', 'pdf')
                pack = SP.build_desktop_specific_pack(claimed_model=claimed, include_modalities=mods)
                with ident._lock:
                    if not hasattr(ident,'_issued_packs'):
                        ident._issued_packs={}
                    ident._issued_packs[pack['seed']]=(pack,{})
                out = {k: v for k, v in pack.items() if k != 'answerKey'}
                out['profile'] = MP.resolve_profile(claimed)
            elif name == 'grade_model_specific_reply':
                kind = str(args.get('kind') or '').strip().lower()
                seed_val = int(args['seed'])
                reply_txt = str(args.get('reply_text') or '')
                claimed = str(args.get('claimed_model') or '').strip()
                with ident._lock:
                    issued=getattr(ident,'_issued_packs',{}).get(seed_val)
                    if not issued or not SP.owned_pack(issued[0]):
                        raise ValueError('请使用当前 MCP 会话签发且未变更的测试包')
                    pack,versions=issued
                    revision=versions.get(kind,0)
                    if (kind not in pack['answerKey'] or claimed and claimed!=pack['claimedModel']
                        or args.get('pack_id',pack['packId'])!=pack['packId'] or args.get('revision',0)!=revision):
                        raise ValueError('媒体包、题目、声明或提交版本不符')
                    exp=pack['answerKey'][kind]
                    validated=SP.parse_desktop_specific_submission(kind=kind,reply_text=reply_txt,
                        available_kinds={kind},claimed_model=pack['claimedModel'],
                        canary_code=exp.get('canary',''))
                    if len(validated)!=1 or validated[0][0]!=kind:
                        raise ValueError('请按原题提交')
                    out=SP.grade_desktop_specific_reply(kind=kind,reply_text=validated[0][1],
                        expected=exp,claimed_model=pack['claimedModel'],explicit_unsupported=validated[0][2])
                    versions[kind]=revision+1
                    out.update(packId=pack['packId'],revision=revision+1,source='mcp',canSaveTrustedBaseline=False)
            else:
                return err(-32601, f'Unknown tool: {name}')

            return ok({
                'content': [{'type': 'text', 'text': json.dumps(out, ensure_ascii=False, indent=2)}],
            })
        except Exception as exc:
            return ok({
                'isError': True,
                'content': [{'type': 'text', 'text': f'Error: {exc}'}],
            })

    return err(-32601, f'Method not found: {method}')


def build_mcp_integration_snippets(demo_dir: Path) -> dict[str, Any]:
    """Generate copy-ready MCP config JSON & in-session Skill prompt without modifying host configs."""
    script_path = str((demo_dir / 'app' / 'bench_fingerprint_mcp.py').resolve())
    mcp_config = {
        'mcpServers': {
            'agent-bench-fingerprint': {
                'command': 'python',
                'args': ['-X', 'utf8', '-B', script_path],
            }
        }
    }
    skill_prompt = (
        '请使用 `agent-bench-fingerprint` MCP 工具对当前对话所用的模型做一次最新 2026-12 指纹归因（支持 ds1214 / deepseek-v4.1-flash-1214 / gpt-6.3-astra / gemini-4）：\n'
        '1. 先调用 `get_dubias_challenges(count=3)` 获取 3 道 [1..355] 随机整数挑战；\n'
        '2. 若当前桌面端支持独立子代理/子会话，请用独立上下文分别直接回答 3 道挑战（禁止调用 Python/工具生成随机数）；\n'
        '3. 将 3 条回答传给 `identify_from_dubias_outputs(outputs=..., claimed_model="当前模型名")`；\n'
        '4. 直接展示返回的 Top-5 最可能真实模型、闭集置信度与结论。'
    )
    return {
        'scriptPath': script_path,
        'mcpConfigJson': json.dumps(mcp_config, ensure_ascii=False, indent=2),
        'skillPrompt': skill_prompt,
        'tools': [t['name'] for t in TOOLS_SCHEMA],
    }


def main() -> None:
    ident = _default_identifier()
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError:
            resp = {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32700, 'message': 'Parse error'}}
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + '\n')
            sys.stdout.flush()
            continue
        resp = handle_rpc_request(req, identifier=ident)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + '\n')
            sys.stdout.flush()


if __name__ == '__main__':
    main()
