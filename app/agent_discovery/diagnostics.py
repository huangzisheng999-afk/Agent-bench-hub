"""Privacy-redacted discovery diagnostics report generator."""
from __future__ import annotations

import os
from pathlib import Path
import time
from typing import Any

from .models import DiscoveryConfig, DiscoveryResult


def redact_path(text: str, home: Path | None = None) -> str:
    if not text:
        return ''
    base = str(home or Path.home())
    if not base:
        return text
    # Case-insensitive replacement on Windows
    low_text = text.lower()
    low_base = base.lower()
    idx = low_text.find(low_base)
    if idx >= 0:
        return text[:idx] + '%USERPROFILE%' + text[idx + len(base):]
    return text


def _redact_obj(obj: Any, home: Path | None = None) -> Any:
    if isinstance(obj, str):
        return redact_path(obj, home)
    if isinstance(obj, list):
        return [_redact_obj(x, home) for x in obj]
    if isinstance(obj, dict):
        return {k: _redact_obj(v, home) for k, v in obj.items()}
    return obj


def build_diagnostics_report(
    result: DiscoveryResult,
    config: DiscoveryConfig,
    *,
    include_raw_paths: bool = False,
    home: Path | None = None,
) -> dict[str, Any]:
    """Build a structured diagnostic report; redacts local user profile paths by default."""
    agents_report = []
    for aid, inst in sorted(result.installations.items()):
        agents_report.append({
            'agentId': aid,
            'displayName': inst.display_name,
            'installed': inst.installed,
            'hasDesktop': inst.has_desktop,
            'hasCli': inst.has_cli,
            'desktopExe': inst.desktop_exe,
            'desktopSource': inst.desktop_source,
            'desktopVersion': inst.desktop_version,
            'cliExe': inst.cli_exe,
            'cliSource': inst.cli_source,
            'cliVersion': inst.cli_version,
            'validationStatus': inst.validation_status,
            'confidence': inst.confidence,
            'portable': inst.portable_installation,
            'manualOverride': dict(inst.manual_override),
            'manualInvalid': dict(inst.manual_invalid),
            'issues': [i.to_dict() for i in inst.discovery_issues],
            'desktopCandidateCount': len(inst.desktop_candidates),
            'cliCandidateCount': len(inst.cli_candidates),
        })

    payload: dict[str, Any] = {
        'generatedAt': time.time(),
        'redacted': not include_raw_paths,
        'platform': os.name,
        'stats': dict(result.stats),
        'durationMs': round(result.duration_ms, 2),
        'cacheHits': result.cache_hits,
        'pathDriftWarning': result.path_drift_warning,
        'sourcesEnabled': dict(config.sources),
        'scanDirs': [d.to_dict() for d in config.scan_dirs],
        'agents': agents_report,
    }
    if not include_raw_paths:
        return _redact_obj(payload, home=home)
    return payload
