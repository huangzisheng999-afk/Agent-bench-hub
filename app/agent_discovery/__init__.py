"""AgentBench 1.1.5 — Universal Agent Discovery package."""
from __future__ import annotations

from .catalog import build_agent_catalog, catalog_by_id
from .diagnostics import build_diagnostics_report, redact_path
from .models import (
    AgentDefinition,
    AgentInstallation,
    DiscoveryCandidate,
    DiscoveryConfig,
    DiscoveryIssue,
    DiscoveryResult,
    DiscoverySource,
    ResolvedExecutable,
    ScanDirConfig,
    SOURCE_LABELS_ZH,
    STATUS_LABELS_ZH,
    ValidationStatus,
    load_discovery_config,
    save_discovery_config,
)
from .path_cache import clear_discovery_cache, load_discovery_cache
from .resolver import AgentDiscoveryService, discover_all, get_service

__all__ = [
    'AgentDefinition',
    'AgentDiscoveryService',
    'AgentInstallation',
    'DiscoveryCandidate',
    'DiscoveryConfig',
    'DiscoveryIssue',
    'DiscoveryResult',
    'DiscoverySource',
    'ResolvedExecutable',
    'SOURCE_LABELS_ZH',
    'STATUS_LABELS_ZH',
    'ScanDirConfig',
    'ValidationStatus',
    'build_agent_catalog',
    'build_diagnostics_report',
    'catalog_by_id',
    'clear_discovery_cache',
    'discover_all',
    'get_service',
    'load_discovery_cache',
    'load_discovery_config',
    'redact_path',
    'save_discovery_config',
]
