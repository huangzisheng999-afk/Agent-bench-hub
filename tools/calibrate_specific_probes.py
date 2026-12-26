"""Phase 0 Real-Endpoint Calibration Utility for Model-Specific & Context Pollution Probes.

Reads the API key strictly from an environment variable (never CLI args or disk),
runs N seeded trials against a live official or relay endpoint, and prints calibrated
C1 empty-overhead token ranges, M1-M4 pass rates, wire formats, and C3-C6 false-positive
rates as redacted JSON.

Example:
    $env:OPENAI_API_KEY="sk-..."
    python tools/calibrate_specific_probes.py --endpoint https://api.openai.com/v1/responses ^
        --protocol responses --model gpt-6.3-astra --api-key-env OPENAI_API_KEY --allow-files-api --runs 3
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import statistics
import sys

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import specific_probes as SP


def main() -> int:
    parser = argparse.ArgumentParser(description='Calibrate Agent Bench specific & context-pollution probes on a live endpoint.')
    parser.add_argument('--endpoint', required=True, help='Target API URL (OpenAI / Responses / Anthropic / Gemini)')
    parser.add_argument('--protocol', default='openai', choices=['openai', 'responses', 'anthropic', 'gemini'])
    parser.add_argument('--model', required=True, help='Claimed model ID')
    parser.add_argument('--api-key-env', default='', help='Environment variable name holding the transient API key')
    parser.add_argument('--runs', type=int, default=1, help='Number of calibration rounds (default 1)')
    parser.add_argument('--allow-files-api', action='store_true', help='Opt-in temporary Files API upload + immediate DELETE')
    parser.add_argument('--negative-boundary', action='store_true', help='Also run M6 negative boundary probe')
    parser.add_argument('--no-multimodal', action='store_true', help='Only calibrate C1-C6 context pollution')
    parser.add_argument('--no-pollution', action='store_true', help='Only calibrate M1-M5 multimodal probes')
    parser.add_argument('--retention-depth', default='light', choices=['light', '16k', '64k', '128k'])
    args = parser.parse_args()

    api_key = os.environ.get(args.api_key_env, '').strip() if args.api_key_env else ''
    trials = []
    c1_tokens = []
    mod_stats: dict[str, list[str]] = {}
    pol_stats: dict[str, list[str]] = {}

    for idx in range(max(1, args.runs)):
        res = SP.run_specific_suite(
            {
                'mode': 'http',
                'protocol': args.protocol,
                'endpoint': args.endpoint,
                'apiKey': api_key,
                'model': args.model,
                'includeMultimodal': not args.no_multimodal,
                'includePollution': not args.no_pollution,
                'includeNegativeBoundary': args.negative_boundary,
                'allowFilesApi': args.allow_files_api,
                'retentionDepth': args.retention_depth,
            },
            allow_network=True,
        )
        ev = json.loads(res['evidenceJSON'])
        trials.append(ev)
        c1 = ev.get('pollution', {}).get('cleanBaselineTokens')
        if isinstance(c1, int) and c1 > 0:
            c1_tokens.append(c1)
        for m in ev.get('modalities') or []:
            mod_stats.setdefault(m['id'], []).append(m['status'])
        for p_item in ev.get('pollution', {}).get('items') or []:
            pol_stats.setdefault(p_item['id'], []).append(p_item['status'])

    summary = {
        'model': args.model,
        'protocol': args.protocol,
        'runs': len(trials),
        'c1ObservedTokens': {
            'samples': c1_tokens,
            'min': min(c1_tokens) if c1_tokens else None,
            'max': max(c1_tokens) if c1_tokens else None,
            'median': statistics.median(c1_tokens) if c1_tokens else None,
        },
        'modalityOutcomes': mod_stats,
        'pollutionOutcomes': pol_stats,
        'evidenceDigests': [SP._digest(t) for t in trials],
        'trials': trials,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
