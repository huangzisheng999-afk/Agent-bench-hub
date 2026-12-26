"""Data models and configuration persistence for the unified Agent Discovery system."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import json
import math
import os
from pathlib import Path
import threading
import time
from typing import Any


class DiscoverySource(str, Enum):
    MANUAL = 'manual'
    MSIX = 'msix'
    REGISTRY_UNINSTALL = 'registry_uninstall'
    REGISTRY_APP_PATHS = 'registry_app_paths'
    RUNNING_PROCESS = 'running_process'
    DEFAULT_PATH = 'default_path'
    SHORTCUT_DESKTOP = 'shortcut_desktop'
    SHORTCUT_START_MENU = 'shortcut_start_menu'
    PROCESS_PATH = 'process_path'
    REGISTRY_USER_PATH = 'registry_user_path'
    REGISTRY_SYSTEM_PATH = 'registry_system_path'
    PACKAGE_MANAGER = 'package_manager'
    BUNDLED_CLI = 'bundled_cli'
    CUSTOM_SCAN_DIR = 'custom_scan_dir'
    HISTORY_CACHE = 'history_cache'
    APP_EXECUTION_ALIAS = 'app_execution_alias'
    MANIFEST = 'manifest'
    HEURISTIC = 'heuristic'
    UNKNOWN = 'unknown'


SOURCE_LABELS_ZH: dict[str, str] = {
    DiscoverySource.MANUAL.value: '用户手动指定',
    DiscoverySource.MSIX.value: 'MSIX / 应用商店',
    DiscoverySource.REGISTRY_UNINSTALL.value: 'Windows 安装注册表',
    DiscoverySource.REGISTRY_APP_PATHS.value: 'Windows App Paths',
    DiscoverySource.RUNNING_PROCESS.value: '正在运行的进程',
    DiscoverySource.DEFAULT_PATH.value: '默认安装目录',
    DiscoverySource.SHORTCUT_DESKTOP.value: '桌面快捷方式',
    DiscoverySource.SHORTCUT_START_MENU.value: '开始菜单快捷方式',
    DiscoverySource.PROCESS_PATH.value: '进程 PATH',
    DiscoverySource.REGISTRY_USER_PATH.value: '用户注册表 PATH',
    DiscoverySource.REGISTRY_SYSTEM_PATH.value: '系统注册表 PATH',
    DiscoverySource.PACKAGE_MANAGER.value: '包管理器目录',
    DiscoverySource.BUNDLED_CLI.value: '桌面端内置 CLI',
    DiscoverySource.CUSTOM_SCAN_DIR.value: '自定义扫描目录',
    DiscoverySource.HISTORY_CACHE.value: '历史有效路径',
    DiscoverySource.APP_EXECUTION_ALIAS.value: 'Windows 应用执行别名',
    DiscoverySource.MANIFEST.value: '自定义声明文件',
    DiscoverySource.HEURISTIC.value: '启发式发现',
    DiscoverySource.UNKNOWN.value: '未知来源',
}


class ValidationStatus(str, Enum):
    VERIFIED = 'verified'
    VALID_UNVERIFIED = 'valid_unverified'
    MISSING_RUNTIME = 'missing_runtime'
    PATH_INVALID = 'path_invalid'
    INVALID_FILE_TYPE = 'invalid_file_type'
    INVALID_EXECUTABLE = 'invalid_executable'
    IDENTITY_MISMATCH = 'identity_mismatch'
    CHANNEL_MISMATCH = 'channel_mismatch'
    PENDING_CONFIRMATION = 'pending_confirmation'
    NOT_FOUND = 'not_found'
    ERROR = 'error'


STATUS_LABELS_ZH: dict[str, str] = {
    ValidationStatus.VERIFIED.value: '已安装',
    ValidationStatus.VALID_UNVERIFIED.value: '已发现但未验证',
    ValidationStatus.MISSING_RUNTIME.value: '运行依赖缺失',
    ValidationStatus.PATH_INVALID.value: '路径失效',
    ValidationStatus.INVALID_FILE_TYPE.value: '文件类型无效',
    ValidationStatus.INVALID_EXECUTABLE.value: '无效可执行文件',
    ValidationStatus.IDENTITY_MISMATCH.value: '产品身份不匹配',
    ValidationStatus.CHANNEL_MISMATCH.value: '渠道类型不匹配',
    ValidationStatus.PENDING_CONFIRMATION.value: '等待确认',
    ValidationStatus.NOT_FOUND.value: '未发现',
    ValidationStatus.ERROR.value: '检测失败',
}


class ManualPathValidationError(ValueError):
    """Structured validation failure when saving or validating a manual Desktop/CLI path."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str = 'MANUAL_PATH_INVALID',
        validation_status: str = ValidationStatus.PATH_INVALID.value,
        requires_confirmation: bool = False,
        expected_product: str = '',
        detected_product: str = '',
        confirmation_fingerprint: str = '',
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.error_message = message
        self.validation_status = validation_status
        self.requires_confirmation = requires_confirmation
        self.expected_product = expected_product
        self.detected_product = detected_product
        self.confirmation_fingerprint = confirmation_fingerprint

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            'ok': False,
            'configSaved': False,
            'errorCode': self.error_code,
            'errorMessage': self.error_message,
            'detail': self.error_message,
            'validationStatus': self.validation_status,
            'requiresConfirmation': self.requires_confirmation,
        }
        if self.expected_product:
            payload['expectedProduct'] = self.expected_product
        if self.detected_product:
            payload['detectedProduct'] = self.detected_product
        if self.confirmation_fingerprint:
            payload['confirmationFingerprint'] = self.confirmation_fingerprint
        return payload


class InvocationError(FileNotFoundError):
    """Structured error raised when an agent invocation is blocked by validation or missing manual/discovered path."""

    def __init__(self, message: str, *, failure_code: str = 'MANUAL_PATH_NOT_FOUND') -> None:
        super().__init__(message)
        self.failure_code = failure_code
        self.failure_message = message


@dataclass(frozen=True)
class DiscoveryIssue:
    code: str
    severity: str  # info | warning | error
    message: str
    channel: str = ''  # desktop | cli | ''
    path: str = ''
    source: str = ''

    def to_dict(self) -> dict[str, Any]:
        return {
            'code': self.code,
            'severity': self.severity,
            'message': self.message,
            'channel': self.channel,
            'path': self.path,
            'source': self.source,
        }


@dataclass
class DiscoveryCandidate:
    channel: str  # desktop | cli
    path: str
    source: str
    score: int = 0
    identity_score: int = 0
    confidence: str = 'high'  # high | medium | low
    verified: bool = True
    product_name: str = ''
    company_name: str = ''
    file_description: str = ''
    version: str = ''
    package_identity: str = ''
    runtime_required: str = ''
    runtime_available: bool = True
    shortcut_origin: str = ''
    canonical_key: str = ''
    portable: bool = False
    merged_sources: list[str] = field(default_factory=list)
    identity_evidence: list[str] = field(default_factory=list)
    selection_reason: str = ''
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            'channel': self.channel,
            'path': self.path,
            'source': self.source,
            'sourceLabel': SOURCE_LABELS_ZH.get(self.source, self.source),
            'mergedSources': list(self.merged_sources) if self.merged_sources else [self.source],
            'score': self.score,
            'identityScore': self.identity_score,
            'confidence': self.confidence,
            'verified': self.verified,
            'productName': self.product_name,
            'companyName': self.company_name,
            'fileDescription': self.file_description,
            'version': self.version,
            'packageIdentity': self.package_identity,
            'runtimeRequired': self.runtime_required,
            'runtimeAvailable': self.runtime_available,
            'shortcutOrigin': self.shortcut_origin,
            'portable': self.portable,
            'identityEvidence': list(self.identity_evidence),
            'selectionReason': self.selection_reason,
        }


@dataclass(frozen=True)
class ResolvedExecutable:
    path: str = ''
    source: str = ''
    version: str = ''
    confidence: str = 'high'
    validation_status: str = ValidationStatus.NOT_FOUND.value
    runtime_required: str = ''
    runtime_available: bool = True
    package_identity: str = ''
    is_manual: bool = False
    manual_path_invalid: bool = False
    installation_root: str = ''
    portable: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            'path': self.path,
            'source': self.source,
            'sourceLabel': SOURCE_LABELS_ZH.get(self.source, self.source) if self.source else '',
            'version': self.version,
            'confidence': self.confidence,
            'validationStatus': self.validation_status,
            'runtimeRequired': self.runtime_required,
            'runtimeAvailable': self.runtime_available,
            'packageIdentity': self.package_identity,
            'isManual': self.is_manual,
            'manualPathInvalid': self.manual_path_invalid,
            'installationRoot': self.installation_root,
            'portable': self.portable,
        }


@dataclass(frozen=True)
class AgentDefinition:
    agent_id: str
    display_name: str
    historical_names: tuple[str, ...] = ()
    aliases: tuple[str, ...] = ()
    builtin: bool = False
    source_kind: str = 'detected'  # builtin | catalog | detected | manifest | heuristic
    desktop_exe_names: tuple[str, ...] = ()
    compatible_desktop_exe_names: tuple[str, ...] = ()
    cli_commands: tuple[str, ...] = ()
    cli_exe_names: tuple[str, ...] = ()
    uninstall_names: tuple[str, ...] = ()
    app_paths_names: tuple[str, ...] = ()
    shortcut_keywords: tuple[str, ...] = ()
    dir_keywords: tuple[str, ...] = ()
    default_desktop_rel: tuple[str, ...] = ()
    default_cli_rel: tuple[str, ...] = ()
    bundled_cli_patterns: tuple[str, ...] = ()
    package_family: str = ''
    publishers: tuple[str, ...] = ()
    product_keywords: tuple[str, ...] = ()
    exclude_keywords: tuple[str, ...] = ()
    process_names: tuple[str, ...] = ()
    desktop_process_names: tuple[str, ...] = ()
    cli_process_names: tuple[str, ...] = ()
    data_root_rel: tuple[str, ...] = ()
    sessions_subdir: str = 'sessions'
    session_glob: str = ''
    session_id_sep: str = ''
    sqlite_db: str = ''
    zstd_sessions: bool = False
    version_args: tuple[str, ...] = ('--version',)
    run_args: tuple[str, ...] = ()
    no_tools_args: tuple[str, ...] = ()
    stdin_prompt: bool = False
    output_format: str = 'text'
    provider: str = ''
    protocol: str = ''
    default_model: str = ''
    config_files: tuple[str, ...] = ('settings.json', 'config.json', 'config.toml')
    accent: str = 'slate'
    edition: str = ''
    env_exe_override: str = ''
    env_root_override: str = ''
    dynamic_display_by_exe: tuple[tuple[str, str], ...] = ()


@dataclass
class AgentInstallation:
    agent_id: str
    display_name: str
    product_name: str = ''
    aliases: tuple[str, ...] = ()
    builtin: bool = False
    installed: bool = False
    has_desktop: bool = False
    has_cli: bool = False
    desktop_exe: str = ''
    cli_exe: str = ''
    desktop_source: str = ''
    cli_source: str = ''
    desktop_version: str = ''
    cli_version: str = ''
    installation_root: str = ''
    package_identity: str = ''
    desktop_candidates: list[DiscoveryCandidate] = field(default_factory=list)
    cli_candidates: list[DiscoveryCandidate] = field(default_factory=list)
    validation_status: str = ValidationStatus.NOT_FOUND.value
    desktop_status: str = ValidationStatus.NOT_FOUND.value
    cli_status: str = ValidationStatus.NOT_FOUND.value
    confidence: str = 'high'
    last_verified: float = 0.0
    discovery_issues: list[DiscoveryIssue] = field(default_factory=list)
    manual_override: dict[str, bool] = field(default_factory=lambda: {'desktop': False, 'cli': False})
    manual_invalid: dict[str, bool] = field(default_factory=lambda: {'desktop': False, 'cli': False})
    portable_installation: bool = False
    running_desktop: bool = False
    running_cli: bool = False
    cli_runtime_required: str = ''
    cli_runtime_available: bool = True
    desktop_resolved: ResolvedExecutable | None = None
    cli_resolved: ResolvedExecutable | None = None
    source_kind: str = 'detected'

    @property
    def kind(self) -> str:
        if self.has_desktop and self.has_cli:
            return 'Desktop + CLI'
        if self.has_desktop:
            return 'Desktop'
        if self.has_cli:
            return 'CLI'
        return 'Desktop' if self.builtin else 'CLI'

    @property
    def channel_status_label(self) -> str:
        if self.manual_invalid.get('desktop') or self.manual_invalid.get('cli'):
            if not self.installed:
                return '路径失效'
        if self.has_cli and not self.cli_runtime_available and not self.has_desktop:
            return '运行依赖缺失'
        if self.has_desktop and self.has_cli:
            return '双端已安装'
        if self.has_desktop:
            return '仅桌面端'
        if self.has_cli:
            return '仅 CLI'
        if any(c.confidence == 'low' for c in self.desktop_candidates + self.cli_candidates):
            return '等待确认'
        return '未发现'

    def to_dict(self) -> dict[str, Any]:
        return {
            'agentId': self.agent_id,
            'displayName': self.display_name,
            'productName': self.product_name or self.display_name,
            'aliases': list(self.aliases),
            'builtin': self.builtin,
            'installed': self.installed,
            'hasDesktop': self.has_desktop,
            'hasCli': self.has_cli,
            'desktopExe': self.desktop_exe,
            'cliExe': self.cli_exe,
            'desktopSource': self.desktop_source,
            'desktopSourceLabel': SOURCE_LABELS_ZH.get(self.desktop_source, self.desktop_source) if self.desktop_source else '',
            'cliSource': self.cli_source,
            'cliSourceLabel': SOURCE_LABELS_ZH.get(self.cli_source, self.cli_source) if self.cli_source else '',
            'desktopVersion': self.desktop_version,
            'cliVersion': self.cli_version,
            'installationRoot': self.installation_root,
            'packageIdentity': self.package_identity,
            'desktopCandidates': [c.to_dict() for c in self.desktop_candidates],
            'cliCandidates': [c.to_dict() for c in self.cli_candidates],
            'validationStatus': self.validation_status,
            'desktopStatus': self.desktop_status,
            'cliStatus': self.cli_status,
            'channelStatusLabel': self.channel_status_label,
            'confidence': self.confidence,
            'lastVerified': self.last_verified,
            'discoveryIssues': [i.to_dict() for i in self.discovery_issues],
            'manualOverride': dict(self.manual_override),
            'manualInvalid': dict(self.manual_invalid),
            'portableInstallation': self.portable_installation,
            'runningDesktop': self.running_desktop,
            'runningCli': self.running_cli,
            'cliRuntimeRequired': self.cli_runtime_required,
            'cliRuntimeAvailable': self.cli_runtime_available,
            'sourceKind': self.source_kind,
        }


DEFAULT_EXCLUDED_DIRS: tuple[str, ...] = (
    '.git', 'node_modules', 'Cache', 'Code Cache', 'GPUCache',
    'DawnCache', 'GrShaderCache', 'ShaderCache', 'logs', 'temp',
    'tmp', '__pycache__', 'Crashpad', 'Blob_storage',
)

DEFAULT_SOURCE_TOGGLES: dict[str, bool] = {
    'default_paths': True,
    'windows_registry': True,
    'msix': True,
    'desktop_shortcuts': True,
    'start_menu_shortcuts': True,
    'cli_env_path': True,
    'package_managers': True,
    'running_processes': True,
    'history_cache': True,
}


@dataclass
class ScanDirConfig:
    path: str
    enabled: bool = True
    max_depth: int = 3
    last_scanned: float | None = None
    found_count: int | None = None
    status: str = 'idle'  # idle | ok | missing | offline | disabled | network_skipped | cancelled | error | unavailable | stale
    stats_available: bool = False
    stats_revision: int = 0

    def to_persisted_dict(self) -> dict[str, Any]:
        """Serialize ONLY persistent user settings (never dynamic scan statistics)."""
        return {
            'path': self.path,
            'enabled': bool(self.enabled),
            'maxDepth': int(self.max_depth),
        }

    def to_dict(self) -> dict[str, Any]:
        """Serialize user settings + resolved dynamic display statistics."""
        return {
            'path': self.path,
            'enabled': bool(self.enabled),
            'maxDepth': int(self.max_depth),
            'lastScanned': self.last_scanned,
            'foundCount': self.found_count,
            'status': self.status,
            'statsAvailable': bool(self.stats_available),
            'statsRevision': int(self.stats_revision),
        }

    @classmethod
    def from_dict(
        cls,
        raw: dict[str, Any],
        *,
        strict: bool = False,
        require_complete: bool = False,
    ) -> 'ScanDirConfig':
        if not isinstance(raw, dict):
            if strict:
                raise ValueError('scanDirs item must be a JSON object')
            return cls(path='')
        if strict:
            for c_key, s_key in (
                ('maxDepth', 'max_depth'),
                ('lastScanned', 'last_scanned'),
                ('foundCount', 'found_count'),
            ):
                if c_key in raw and s_key in raw:
                    raise ValueError(f'scanDirs item has conflicting aliases "{c_key}" and "{s_key}"')
            if 'path' not in raw or not isinstance(raw['path'], str) or not raw['path'].strip():
                raise ValueError('scanDirs item field "path" must be a non-empty string')
            path_val = raw['path'].strip()

            if 'enabled' in raw:
                en_raw = raw['enabled']
                if not isinstance(en_raw, bool):
                    raise ValueError('scanDirs item field "enabled" must be a boolean')
                enabled_val = en_raw
            elif require_complete:
                raise ValueError('scanDirs item missing required field "enabled"')
            else:
                enabled_val = True

            has_depth = ('maxDepth' in raw) or ('max_depth' in raw)
            if has_depth:
                depth_raw = raw['maxDepth'] if 'maxDepth' in raw else raw['max_depth']
                if isinstance(depth_raw, bool) or not isinstance(depth_raw, int) or not (1 <= depth_raw <= 8):
                    raise ValueError('scanDirs item field "maxDepth" must be an integer between 1 and 8')
                depth_val = depth_raw
            elif require_complete:
                raise ValueError('scanDirs item missing required field "maxDepth"')
            else:
                depth_val = 3

            # Validate optional legacy RC8 dynamic field types without trusting them as authoritative stats
            if ('foundCount' in raw) or ('found_count' in raw):
                fc_raw = raw['foundCount'] if 'foundCount' in raw else raw['found_count']
                if fc_raw is not None and (isinstance(fc_raw, bool) or not isinstance(fc_raw, int) or fc_raw < 0):
                    raise ValueError('scanDirs item field "foundCount" must be a non-negative integer or null')
            if ('lastScanned' in raw) or ('last_scanned' in raw):
                ls_raw = raw['lastScanned'] if 'lastScanned' in raw else raw['last_scanned']
                if ls_raw is not None and (
                    isinstance(ls_raw, bool)
                    or not isinstance(ls_raw, (int, float))
                    or not math.isfinite(ls_raw)
                    or ls_raw < 0
                ):
                    raise ValueError('scanDirs item field "lastScanned" must be a non-negative number or null')
            if 'status' in raw and raw['status'] is not None and not isinstance(raw['status'], str):
                raise ValueError('scanDirs item field "status" must be a string')

            return cls(
                path=path_val,
                enabled=enabled_val,
                max_depth=depth_val,
                last_scanned=None,
                found_count=None,
                status='disabled' if not enabled_val else 'idle',
                stats_available=False,
                stats_revision=0,
            )

        path_val = str(raw.get('path') or '').strip()
        en_raw = raw.get('enabled', True)
        enabled_val = en_raw if isinstance(en_raw, bool) else bool(en_raw)
        try:
            depth_val = max(1, min(8, int(raw.get('maxDepth', raw.get('max_depth', 3)) or 3)))
        except (TypeError, ValueError):
            depth_val = 3
        return cls(
            path=path_val,
            enabled=enabled_val,
            max_depth=depth_val,
            last_scanned=None,
            found_count=None,
            status='disabled' if not enabled_val else 'idle',
            stats_available=False,
            stats_revision=0,
        )


@dataclass
class DiscoveryConfig:
    version: int = 1
    config_revision: int = 0
    sources: dict[str, bool] = field(default_factory=lambda: dict(DEFAULT_SOURCE_TOGGLES))
    scan_dirs: list[ScanDirConfig] = field(default_factory=list)
    manual_desktop_paths: dict[str, str] = field(default_factory=dict)
    manual_cli_paths: dict[str, str] = field(default_factory=dict)
    manual_confirmations: dict[str, dict[str, Any]] = field(default_factory=dict)
    preferred_instances: dict[str, dict[str, str]] = field(default_factory=dict)
    excluded_dir_names: list[str] = field(default_factory=lambda: list(DEFAULT_EXCLUDED_DIRS))

    def to_persisted_dict(self) -> dict[str, Any]:
        """Serialize authoritative on-disk configuration (user settings only, zero dynamic scan stats)."""
        return {
            'version': self.version,
            'configRevision': int(self.config_revision),
            'sources': dict(self.sources),
            'scanDirs': [d.to_persisted_dict() for d in self.scan_dirs],
            'manualDesktopPaths': dict(self.manual_desktop_paths),
            'manualCliPaths': dict(self.manual_cli_paths),
            'manualConfirmations': {k: dict(v) for k, v in self.manual_confirmations.items()},
            'preferredInstances': {k: dict(v) for k, v in self.preferred_instances.items()},
            'excludedDirNames': list(self.excluded_dir_names),
        }

    def to_dict(self) -> dict[str, Any]:
        """Serialize configuration with resolved display metadata for UI/API responses."""
        return {
            'version': self.version,
            'configRevision': int(self.config_revision),
            'sources': dict(self.sources),
            'scanDirs': [d.to_dict() for d in self.scan_dirs],
            'manualDesktopPaths': dict(self.manual_desktop_paths),
            'manualCliPaths': dict(self.manual_cli_paths),
            'manualConfirmations': {k: dict(v) for k, v in self.manual_confirmations.items()},
            'preferredInstances': {k: dict(v) for k, v in self.preferred_instances.items()},
            'excludedDirNames': list(self.excluded_dir_names),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None, *, strict: bool = False) -> 'DiscoveryConfig':
        if not isinstance(raw, dict):
            if strict:
                raise ValueError('discovery_config.json must be a JSON object')
            return cls()

        def _get_field(camel: str, snake: str | None = None, *, required: bool = True) -> tuple[bool, Any]:
            has_c = camel in raw
            has_s = bool(snake and (snake in raw))
            if strict and has_c and has_s:
                raise ValueError(f'discovery_config.json has conflicting aliases "{camel}" and "{snake}"')
            if has_c:
                return True, raw[camel]
            if has_s and snake is not None:
                return True, raw[snake]
            if strict and required:
                raise ValueError(f'discovery_config.json missing required field "{camel}"')
            return False, None

        # 1) version
        has_ver, ver_raw = _get_field('version', required=True)
        if strict:
            if isinstance(ver_raw, bool) or not isinstance(ver_raw, int) or ver_raw != 1:
                raise ValueError('discovery_config.json field "version" must be integer 1')

        # 2) configRevision
        has_rev, raw_rev = _get_field('configRevision', 'config_revision', required=True)
        if strict:
            if isinstance(raw_rev, bool) or not isinstance(raw_rev, int) or raw_rev < 0:
                raise ValueError('discovery_config.json field "configRevision" must be a non-negative integer')
            rev = raw_rev
        else:
            try:
                rev = max(0, int(raw_rev or 0)) if has_rev else 0
            except (TypeError, ValueError):
                rev = 0

        # 3) sources
        has_sources, raw_sources = _get_field('sources', required=True)
        sources = dict(DEFAULT_SOURCE_TOGGLES)
        if has_sources:
            if not isinstance(raw_sources, dict):
                if strict:
                    raise ValueError('discovery_config.json field "sources" must be an object')
            else:
                if strict:
                    missing_src = [k for k in DEFAULT_SOURCE_TOGGLES if k not in raw_sources]
                    if missing_src:
                        raise ValueError(
                            f'discovery_config.json field "sources" missing required keys: {", ".join(missing_src)}'
                        )
                for k, v in raw_sources.items():
                    if strict and (not isinstance(k, str) or not isinstance(v, bool)):
                        raise ValueError(f'discovery_config.json field "sources.{k}" must be a boolean')
                    if k in sources:
                        sources[k] = bool(v)

        # 4) scanDirs
        has_scan_dirs, raw_scan_dirs = _get_field('scanDirs', 'scan_dirs', required=True)
        scan_dirs: list[ScanDirConfig] = []
        seen_dirs: set[str] = set()
        if has_scan_dirs and not isinstance(raw_scan_dirs, list):
            if strict:
                raise ValueError('discovery_config.json field "scanDirs" must be a list')
            raw_scan_dirs = []
        for item in (raw_scan_dirs or []):
            if strict:
                if not isinstance(item, dict):
                    raise ValueError('discovery_config.json scanDirs items must be objects')
                cfg_item = ScanDirConfig.from_dict(item, strict=True, require_complete=True)
            else:
                if isinstance(item, str):
                    item = {'path': item}
                if not isinstance(item, dict) or not str(item.get('path') or '').strip():
                    continue
                cfg_item = ScanDirConfig.from_dict(item, strict=False, require_complete=False)
            norm = os.path.normcase(os.path.normpath(cfg_item.path))
            if norm not in seen_dirs:
                seen_dirs.add(norm)
                scan_dirs.append(cfg_item)

        # 5 & 6) manualDesktopPaths & manualCliPaths
        def _parse_str_map(key_camel: str, key_snake: str) -> dict[str, str]:
            present, val = _get_field(key_camel, key_snake, required=True)
            if not present:
                return {}
            if not isinstance(val, dict):
                if strict:
                    raise ValueError(f'discovery_config.json field "{key_camel}" must be an object')
                return {}
            out: dict[str, str] = {}
            for k, v in val.items():
                if strict and (
                    not isinstance(k, str) or not k.strip() or not isinstance(v, str) or not v.strip()
                ):
                    raise ValueError(f'discovery_config.json field "{key_camel}.{k}" must be a non-empty string')
                ks = str(k).strip().lower()
                vs = str(v).strip()
                if ks and vs:
                    out[ks] = vs
            return out

        manual_desk = _parse_str_map('manualDesktopPaths', 'manual_desktop_paths')
        manual_cli = _parse_str_map('manualCliPaths', 'manual_cli_paths')

        # 7) manualConfirmations
        has_conf, raw_conf = _get_field('manualConfirmations', 'manual_confirmations', required=True)
        manual_confirmations: dict[str, dict[str, Any]] = {}
        if has_conf:
            if not isinstance(raw_conf, dict):
                if strict:
                    raise ValueError('discovery_config.json field "manualConfirmations" must be an object')
                raw_conf = {}
            for k, v in raw_conf.items():
                if not isinstance(v, dict) or (strict and not isinstance(k, str)):
                    if strict:
                        raise ValueError(f'discovery_config.json field "manualConfirmations.{k}" must be an object')
                    continue
                ks = str(k).strip().lower()
                if strict:
                    if ':' not in ks:
                        raise ValueError(f'discovery_config.json confirmation key "{k}" must be "<agent>:<channel>"')
                    c_aid, c_ch = ks.split(':', 1)
                    if not c_aid.strip() or c_ch not in ('desktop', 'cli'):
                        raise ValueError(f'discovery_config.json confirmation key "{k}" has invalid agent/channel')
                    if 'normalizedPath' in v and 'normalized_path' in v:
                        raise ValueError(f'discovery_config.json confirmation "{k}" has conflicting normalizedPath aliases')
                    if 'confirmedAt' in v and 'confirmed_at' in v:
                        raise ValueError(f'discovery_config.json confirmation "{k}" has conflicting confirmedAt aliases')
                norm_raw = v.get('normalizedPath') if 'normalizedPath' in v else v.get('normalized_path')
                fp_raw = v.get('fingerprint')
                has_ts = ('confirmedAt' in v) or ('confirmed_at' in v)
                ts_raw = v.get('confirmedAt') if 'confirmedAt' in v else v.get('confirmed_at')
                if strict:
                    if not isinstance(norm_raw, str) or not norm_raw.strip():
                        raise ValueError(f'discovery_config.json confirmation "{k}" normalizedPath must be a non-empty string')
                    if not isinstance(fp_raw, str) or not fp_raw.strip():
                        raise ValueError(f'discovery_config.json confirmation "{k}" fingerprint must be a non-empty string')
                    if not has_ts or isinstance(ts_raw, bool) or not isinstance(ts_raw, (int, float)) or not math.isfinite(ts_raw) or ts_raw < 0:
                        raise ValueError(f'discovery_config.json confirmation "{k}" confirmedAt must be a non-negative number')
                    manual_confirmations[ks] = {
                        'normalizedPath': norm_raw.strip(),
                        'fingerprint': fp_raw.strip(),
                        'confirmedAt': float(ts_raw),
                    }
                else:
                    norm_p = str(norm_raw or '').strip()
                    fp = str(fp_raw or '').strip()
                    if ks and norm_p and fp:
                        try:
                            ts_f = float(ts_raw or 0.0)
                        except (TypeError, ValueError):
                            ts_f = 0.0
                        manual_confirmations[ks] = {
                            'normalizedPath': norm_p,
                            'fingerprint': fp,
                            'confirmedAt': ts_f,
                        }

        # 8) preferredInstances
        has_pref, raw_pref = _get_field('preferredInstances', 'preferred_instances', required=True)
        preferred: dict[str, dict[str, str]] = {}
        if has_pref:
            if not isinstance(raw_pref, dict):
                if strict:
                    raise ValueError('discovery_config.json field "preferredInstances" must be an object')
                raw_pref = {}
            for k, v in raw_pref.items():
                if not isinstance(v, dict) or (strict and (not isinstance(k, str) or not k.strip())):
                    if strict:
                        raise ValueError(f'discovery_config.json field "preferredInstances.{k}" must be an object')
                    continue
                ch_map: dict[str, str] = {}
                for ch, p in v.items():
                    if strict:
                        if ch not in ('desktop', 'cli'):
                            raise ValueError(f'discovery_config.json preferredInstances.{k}.{ch} has invalid channel')
                        if not isinstance(p, str) or not p.strip():
                            raise ValueError(f'discovery_config.json preferredInstances.{k}.{ch} must be a non-empty string')
                    if ch in ('desktop', 'cli') and isinstance(p, str) and p.strip():
                        ch_map[ch] = p.strip()
                if str(k).strip():
                    preferred[str(k).strip().lower()] = ch_map

        # 9) excludedDirNames (distinguish valid empty list [] from missing key!)
        has_excl, raw_excl = _get_field('excludedDirNames', 'excluded_dir_names', required=True)
        if has_excl:
            if not isinstance(raw_excl, list):
                if strict:
                    raise ValueError('discovery_config.json field "excludedDirNames" must be a list')
                excluded = list(DEFAULT_EXCLUDED_DIRS)
            else:
                if strict and any((not isinstance(x, str) or not x.strip()) for x in raw_excl):
                    raise ValueError('discovery_config.json field "excludedDirNames" items must be non-empty strings')
                excluded = [str(x).strip() for x in raw_excl if isinstance(x, str) and x.strip()]
        else:
            excluded = list(DEFAULT_EXCLUDED_DIRS)

        return cls(
            version=1,
            config_revision=rev,
            sources=sources,
            scan_dirs=scan_dirs,
            manual_desktop_paths=manual_desk,
            manual_cli_paths=manual_cli,
            manual_confirmations=manual_confirmations,
            preferred_instances=preferred,
            excluded_dir_names=excluded,
        )


def atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'{path.name}.{os.getpid()}.{time.time_ns()}.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    last_exc: OSError | None = None
    for attempt in range(20):
        try:
            tmp.replace(path)
            return
        except PermissionError as exc:
            last_exc = exc
            time.sleep(min(0.01 * (attempt + 1), 0.1))
        except OSError as exc:
            if getattr(exc, 'winerror', None) in (5, 32):
                last_exc = exc
                time.sleep(min(0.01 * (attempt + 1), 0.1))
                continue
            last_exc = exc
            break
    try:
        tmp.unlink(missing_ok=True)
    except OSError:
        pass
    if last_exc is not None:
        raise last_exc


from contextlib import contextmanager


def config_path(home: Path | None = None) -> Path:
    base = home or Path.home()
    return base / '.agent-bench' / 'discovery_config.json'


def migration_marker_path(home: Path | None = None) -> Path:
    return config_path(home).parent / 'discovery_migrated.json'


def scan_stats_path(home: Path | None = None) -> Path:
    return config_path(home).parent / 'discovery_scan_stats.json'


def staged_scan_stats_path(home: Path | None = None) -> Path:
    return config_path(home).parent / 'discovery_scan_stats.staged.json'


def scan_stats_rev_path(home: Path | None = None, result_revision: int = 0) -> Path:
    return config_path(home).parent / f'discovery_scan_stats.rev{int(result_revision)}.json'


def legacy_cli_paths_file(home: Path | None = None) -> Path:
    return config_path(home).parent / 'cli_paths.json'


class ConfigReadError(RuntimeError):
    """Raised when discovery_config.json is corrupted, unreadable, rolled back, or missing after v1.1.5 migration."""

    def __init__(self, message: str, *, error_code: str = 'CONFIG_READ_ERROR', reason: str = ''):
        super().__init__(message)
        self.error_code = error_code
        self.reason = reason


class ConfigRollbackError(ConfigReadError):
    """Raised when discovery_config.json revision lags behind trusted persistent commit evidence."""

    def __init__(self, message: str, *, error_code: str = 'CONFIG_ROLLBACK_CONFLICT', reason: str = ''):
        super().__init__(message, error_code=error_code, reason=reason)


@dataclass(frozen=True)
class ScanDirStatsState:
    available: bool
    expected_rev: int
    loaded_rev: int
    dirs: dict[str, dict[str, Any]]
    reason: str = ''
    config_revision: int = 0
    cache_epoch: int = 0


class ConfigStatePersistError(OSError):
    """Raised when discovery_config.json succeeded (configSaved=True) but discovery_state.json failed."""

    def __init__(self, message: str, *, config: DiscoveryConfig, error_code: str = 'STATE_PERSIST_FAILED'):
        super().__init__(message)
        self.config = config
        self.config_saved = True
        self.error_code = error_code


_CONFIG_LOCK_STATE = threading.local()


@contextmanager
def config_file_lock(home: Path | None = None, timeout: float = 5.0):
    """Reentrant-per-thread, cross-process advisory file lock for discovery_config.json writes."""
    lock_path = config_path(home).with_suffix('.lock')
    lock_key = os.path.normcase(os.path.normpath(str(lock_path)))
    held: dict[str, int] = getattr(_CONFIG_LOCK_STATE, 'held', None)
    if held is None:
        held = {}
        _CONFIG_LOCK_STATE.held = held
    depth = held.get(lock_key, 0)
    if depth > 0:
        held[lock_key] = depth + 1
        try:
            yield
        finally:
            held[lock_key] = depth
        return

    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = None
    locked = False
    try:
        fh = lock_path.open('a+b')
        deadline = time.monotonic() + max(0.2, timeout)
        while True:
            try:
                if os.name == 'nt':
                    import msvcrt
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.02)
        if not locked:
            raise TimeoutError(f'Timed out acquiring discovery lock: {lock_path}')
        held[lock_key] = 1
        yield
    finally:
        if locked:
            held.pop(lock_key, None)
        if fh is not None:
            if locked:
                try:
                    if os.name == 'nt':
                        import msvcrt
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
            try:
                fh.close()
            except OSError:
                pass


def _read_stats_file(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text('utf-8-sig'))
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def _parse_rev_from_filename(name: str, prefix: str, suffix: str = '.json') -> int | None:
    if not (name.startswith(prefix) and name.endswith(suffix)):
        return None
    mid = name[len(prefix):-len(suffix)]
    if not mid.isdigit():
        return None
    return int(mid)


def _read_migration_marker_evidence(home: Path | None = None) -> dict[str, Any]:
    marker = migration_marker_path(home)
    if not marker.exists():
        return {'status': 'absent', 'rev': 0, 'reason': ''}
    if not marker.is_file():
        return {'status': 'corrupt', 'rev': 0, 'reason': 'marker_not_file'}
    try:
        raw = json.loads(marker.read_text('utf-8-sig'))
    except (OSError, ValueError):
        return {'status': 'corrupt', 'rev': 0, 'reason': 'marker_unreadable_or_invalid_json'}
    if not isinstance(raw, dict):
        return {'status': 'corrupt', 'rev': 0, 'reason': 'marker_not_object'}
    ver = raw.get('version')
    if isinstance(ver, bool) or ver != 1:
        return {'status': 'corrupt', 'rev': 0, 'reason': 'marker_invalid_version'}
    if raw.get('migrated') is not True:
        return {'status': 'corrupt', 'rev': 0, 'reason': 'marker_invalid_migrated'}
    rev = raw.get('configRevision')
    if isinstance(rev, bool) or not isinstance(rev, int) or rev < 0:
        return {'status': 'corrupt', 'rev': 0, 'reason': 'marker_invalid_revision'}
    return {'status': 'ok', 'rev': rev, 'reason': ''}


def _read_shared_state_evidence(home: Path | None = None) -> dict[str, Any]:
    state_p = discovery_state_path(home)
    if not state_p.exists():
        return {'status': 'absent', 'rev': 0, 'migrated': False, 'has_migrated_field': False, 'reason': ''}
    if not state_p.is_file():
        return {'status': 'corrupt', 'rev': 0, 'migrated': False, 'has_migrated_field': False, 'reason': 'state_not_file'}
    try:
        raw = json.loads(state_p.read_text('utf-8-sig'))
    except (OSError, ValueError):
        return {'status': 'corrupt', 'rev': 0, 'migrated': False, 'has_migrated_field': False, 'reason': 'state_unreadable_or_invalid_json'}
    if not isinstance(raw, dict):
        return {'status': 'corrupt', 'rev': 0, 'migrated': False, 'has_migrated_field': False, 'reason': 'state_not_object'}
    if 'version' in raw:
        ver = raw['version']
        if isinstance(ver, bool) or ver != 1:
            return {'status': 'corrupt', 'rev': 0, 'migrated': False, 'has_migrated_field': False, 'reason': 'state_invalid_version'}
    rev = raw.get('configRevision')
    if isinstance(rev, bool) or not isinstance(rev, int) or rev < 0:
        return {'status': 'corrupt', 'rev': 0, 'migrated': False, 'has_migrated_field': False, 'reason': 'state_invalid_revision'}
    for int_field in ('cacheEpoch', 'resultRevision', 'statsResultRevision'):
        if int_field in raw:
            iv = raw[int_field]
            if isinstance(iv, bool) or not isinstance(iv, int) or iv < 0:
                return {'status': 'corrupt', 'rev': 0, 'migrated': False, 'has_migrated_field': False, 'reason': f'state_invalid_{int_field}'}
    has_mig = 'configMigrated' in raw
    mig_val = False
    if has_mig:
        if not isinstance(raw['configMigrated'], bool):
            return {'status': 'corrupt', 'rev': 0, 'migrated': False, 'has_migrated_field': True, 'reason': 'state_invalid_migrated'}
        mig_val = raw['configMigrated']
        if not mig_val and rev > 0:
            return {'status': 'corrupt', 'rev': rev, 'migrated': False, 'has_migrated_field': True, 'reason': 'state_migrated_contradiction'}
    return {'status': 'ok', 'rev': rev, 'migrated': mig_val, 'has_migrated_field': has_mig, 'reason': ''}


def _validate_config_version_evidence(home: Path | None, cfg_rev: int) -> None:
    """Validate primary config revision against independent persistent commit evidence (never taking a sloppy max)."""
    marker = _read_migration_marker_evidence(home)
    state = _read_shared_state_evidence(home)
    if marker['status'] == 'corrupt':
        raise ConfigReadError(
            f'持久化迁移标记 discovery_migrated.json 损坏或不可读（{marker["reason"]}），已拒绝加载主配置。请修复或恢复有效配置副本。',
            reason=f'marker_evidence_invalid:{marker["reason"]}',
        )
    if state['status'] == 'corrupt':
        raise ConfigReadError(
            f'持久化共享状态 discovery_state.json 损坏或不可读（{state["reason"]}），已拒绝加载主配置。请修复或恢复有效配置副本。',
            reason=f'state_evidence_invalid:{state["reason"]}',
        )
    if marker['status'] == 'ok' and state['status'] == 'ok' and state['has_migrated_field'] and not state['migrated']:
        raise ConfigReadError(
            '持久化迁移标记与共享状态存在矛盾，已拒绝自动信任主配置。请检查或恢复一致的配置与状态副本。',
            reason='evidence_contradiction',
        )
    evidenced_revs: list[int] = []
    if marker['status'] == 'ok':
        evidenced_revs.append(int(marker['rev']))
    if state['status'] == 'ok':
        evidenced_revs.append(int(state['rev']))
    if cfg_rev > 0 and not evidenced_revs:
        raise ConfigReadError(
            '缺少独立持久版本证据（discovery_migrated.json 与 discovery_state.json 均不存在），无法确认主配置未回滚，已拒绝自动授权。',
            reason='missing_version_evidence',
        )
    max_ev_rev = max(evidenced_revs, default=0)
    if cfg_rev < max_ev_rev:
        raise ConfigRollbackError(
            f'主配置文件 discovery_config.json 版本冲突/回滚：文件版本 rev {cfg_rev} 落后于持久提交记录 rev {max_ev_rev}，已拒绝扫描授权、选路和增量保存以防止已撤销入口复活。请恢复 rev {max_ev_rev} 的有效 discovery_config.json 副本后重试。',
            error_code='CONFIG_ROLLBACK_CONFLICT',
            reason=f'config_rollback:{cfg_rev}<{max_ev_rev}',
        )


def has_v115_migration_history(home: Path | None = None) -> tuple[bool, str]:
    """Return (True, reason) if persistent v1.1.5 config migration/commit history exists in this home directory."""
    base_dir = config_path(home).parent
    if not base_dir.is_dir():
        return False, ''
    marker = _read_migration_marker_evidence(home)
    if marker['status'] != 'absent':
        return True, ('migration_marker' if marker['status'] == 'ok' else f'marker_invalid:{marker["reason"]}')
    state = _read_shared_state_evidence(home)
    if state['status'] == 'corrupt':
        return True, f'state_invalid:{state["reason"]}'
    if state['status'] == 'ok' and (state['migrated'] or state['rev'] > 0):
        return True, 'state_config_history'
    return False, ''


def _extract_valid_stats_payload(raw: dict[str, Any] | None, *, expected_rev: int) -> tuple[bool, dict[str, dict[str, Any]], int, int]:
    if not isinstance(raw, dict):
        return False, {}, 0, 0
    if 'version' in raw:
        v = raw['version']
        if isinstance(v, bool) or v != 1:
            return False, {}, 0, 0
    if expected_rev > 0:
        file_rev = raw.get('resultRevision')
        if isinstance(file_rev, bool) or not isinstance(file_rev, int) or file_rev != expected_rev:
            return False, {}, 0, 0
    elif 'resultRevision' in raw:
        file_rev = raw.get('resultRevision')
        if isinstance(file_rev, bool) or not isinstance(file_rev, int) or file_rev > 0:
            return False, {}, 0, 0
    dirs = raw.get('dirs')
    if not isinstance(dirs, dict):
        return False, {}, 0, 0
    cfg_rev = raw.get('configRevision', 0)
    if isinstance(cfg_rev, bool) or not isinstance(cfg_rev, int) or cfg_rev < 0:
        cfg_rev = 0
    cache_ep = raw.get('cacheEpoch', 0)
    if isinstance(cache_ep, bool) or not isinstance(cache_ep, int) or cache_ep < 0:
        cache_ep = 0
    cleaned = {str(k): v for k, v in dirs.items() if isinstance(k, str) and isinstance(v, dict)}
    return True, cleaned, cfg_rev, cache_ep


def load_scan_dir_stats_state(home: Path | None = None) -> ScanDirStatsState:
    """Load dynamic per-directory scan statistics with explicit availability status against committed revision."""
    shared = load_shared_state(home)
    committed_rev = int(shared.get('resultRevision', 0) or 0)
    expected_rev = int(shared.get('statsResultRevision', 0) or 0)
    if expected_rev <= 0 and not shared.get('_hasStatsRevField', False):
        expected_rev = committed_rev
    if expected_rev > 0:
        for candidate in (
            scan_stats_rev_path(home, expected_rev),
            staged_scan_stats_path(home),
            scan_stats_path(home),
        ):
            ok, dirs, c_rev, c_ep = _extract_valid_stats_payload(_read_stats_file(candidate), expected_rev=expected_rev)
            if ok:
                return ScanDirStatsState(
                    available=True,
                    expected_rev=expected_rev,
                    loaded_rev=expected_rev,
                    dirs=dirs,
                    reason='',
                    config_revision=c_rev,
                    cache_epoch=c_ep,
                )
        return ScanDirStatsState(
            available=False,
            expected_rev=expected_rev,
            loaded_rev=0,
            dirs={},
            reason='STATS_UNAVAILABLE',
        )

    ok, dirs, c_rev, c_ep = _extract_valid_stats_payload(_read_stats_file(scan_stats_path(home)), expected_rev=0)
    if ok:
        return ScanDirStatsState(
            available=True,
            expected_rev=0,
            loaded_rev=0,
            dirs=dirs,
            reason='',
            config_revision=c_rev,
            cache_epoch=c_ep,
        )
    return ScanDirStatsState(
        available=True,
        expected_rev=0,
        loaded_rev=0,
        dirs={},
        reason='',
    )


def load_scan_dir_stats(home: Path | None = None) -> dict[str, dict[str, Any]]:
    """Load dynamic per-directory scan statistics, strictly verified against committed revision."""
    state = load_scan_dir_stats_state(home)
    return dict(state.dirs) if state.available else {}


def save_scan_dir_stats(
    stats_map: dict[str, dict[str, Any]],
    home: Path | None = None,
    *,
    result_revision: int | None = None,
    config_revision: int | None = None,
    cache_epoch: int | None = None,
    staged: bool = False,
    raise_on_error: bool = False,
) -> None:
    """Persist dynamic per-directory scan statistics without modifying discovery_config.json."""
    payload: dict[str, Any] = {
        'version': 1,
        'updatedAt': time.time(),
        'dirs': stats_map,
    }
    if result_revision is not None:
        payload['resultRevision'] = int(result_revision)
    if config_revision is not None:
        payload['configRevision'] = int(config_revision)
    if cache_epoch is not None:
        payload['cacheEpoch'] = int(cache_epoch)
    if staged:
        target = scan_stats_rev_path(home, result_revision) if result_revision is not None else staged_scan_stats_path(home)
    else:
        target = scan_stats_path(home)
    try:
        atomic_write_json(target, payload)
    except OSError:
        if raise_on_error:
            raise


def gc_old_scan_dir_stats(home: Path | None = None, committed_rev: int = 0) -> None:
    """Remove scan stats rev files strictly older than committed_rev (never deleting committed_rev)."""
    base_dir = (home or Path.home()) / '.agent-bench'
    if not base_dir.is_dir():
        return
    try:
        staged_scan_stats_path(home).unlink(missing_ok=True)
    except OSError:
        pass
    try:
        for child in base_dir.iterdir():
            rev = _parse_rev_from_filename(child.name, 'discovery_scan_stats.rev')
            if rev is not None and rev < int(committed_rev):
                try:
                    child.unlink(missing_ok=True)
                except OSError:
                    pass
    except OSError:
        pass


def promote_staged_scan_dir_stats(home: Path | None = None, result_revision: int | None = None) -> None:
    if result_revision is not None:
        staged = scan_stats_rev_path(home, result_revision)
        gc_old_scan_dir_stats(home, committed_rev=int(result_revision))
    else:
        staged = staged_scan_stats_path(home)
    if not staged.is_file():
        return
    target = scan_stats_path(home)
    for attempt in range(10):
        try:
            staged.replace(target)
            return
        except OSError:
            time.sleep(0.01 * (attempt + 1))


def discard_staged_scan_dir_stats(home: Path | None = None, result_revision: int | None = None) -> None:
    try:
        if result_revision is not None:
            shared = load_shared_state(home)
            committed_stats = int(shared.get('statsResultRevision', 0) or 0)
            committed_res = int(shared.get('resultRevision', 0) or 0)
            if int(result_revision) not in (committed_stats, committed_res):
                scan_stats_rev_path(home, result_revision).unlink(missing_ok=True)
        else:
            staged_scan_stats_path(home).unlink(missing_ok=True)
    except OSError:
        pass


def _apply_scan_dir_stats(cfg: DiscoveryConfig, home: Path | None = None) -> None:
    """Overlay verified dynamic scan statistics onto scan_dirs without falling back to stale values."""
    if not cfg.scan_dirs:
        return
    stats_state = load_scan_dir_stats_state(home)
    for sd in cfg.scan_dirs:
        if not sd.enabled:
            sd.found_count = None
            sd.last_scanned = None
            sd.status = 'disabled'
            sd.stats_available = False
            sd.stats_revision = 0
            continue
        if stats_state.expected_rev > 0 and not stats_state.available:
            sd.found_count = None
            sd.last_scanned = None
            sd.status = 'unavailable'
            sd.stats_available = False
            sd.stats_revision = 0
            continue
        norm = os.path.normcase(os.path.normpath(sd.path))
        rep = stats_state.dirs.get(norm)
        if not isinstance(rep, dict):
            sd.found_count = None
            sd.last_scanned = None
            sd.status = 'idle'
            sd.stats_available = False
            sd.stats_revision = 0
            continue
        rep_depth = rep.get('maxDepth')
        if isinstance(rep_depth, bool) or not isinstance(rep_depth, int):
            sd.found_count = None
            sd.last_scanned = None
            sd.status = 'unavailable'
            sd.stats_available = False
            sd.stats_revision = 0
            continue
        if rep_depth != sd.max_depth:
            sd.found_count = None
            sd.last_scanned = None
            sd.status = 'stale'
            sd.stats_available = False
            sd.stats_revision = 0
            continue
        rep_status = rep.get('status')
        if not isinstance(rep_status, str) or not rep_status.strip():
            sd.found_count = None
            sd.last_scanned = None
            sd.status = 'unavailable'
            sd.stats_available = False
            sd.stats_revision = 0
            continue
        if rep_status == 'disabled':
            sd.found_count = None
            sd.last_scanned = None
            sd.status = 'stale'
            sd.stats_available = False
            sd.stats_revision = 0
            continue
        rep_count = rep.get('foundCount')
        rep_ts = rep.get('lastScanned')
        if isinstance(rep_count, bool) or not isinstance(rep_count, int) or rep_count < 0:
            sd.found_count = None
            sd.last_scanned = None
            sd.status = 'unavailable'
            sd.stats_available = False
            sd.stats_revision = 0
            continue
        if isinstance(rep_ts, bool) or not isinstance(rep_ts, (int, float)) or not math.isfinite(rep_ts) or rep_ts < 0:
            sd.found_count = None
            sd.last_scanned = None
            sd.status = 'unavailable'
            sd.stats_available = False
            sd.stats_revision = 0
            continue
        sd.found_count = rep_count
        sd.last_scanned = float(rep_ts)
        sd.status = rep_status
        sd.stats_available = True
        sd.stats_revision = stats_state.loaded_rev


def load_discovery_config(home: Path | None = None, *, strict: bool = False) -> DiscoveryConfig:
    if not strict:
        try:
            return load_discovery_config(home, strict=True)
        except ConfigReadError:
            # Fail closed on non-strict reads: never authorize default sources or resurrect manual paths
            return DiscoveryConfig(sources={k: False for k in DEFAULT_SOURCE_TOGGLES})

    path = config_path(home)
    cfg = DiscoveryConfig()
    config_exists = path.exists()
    if config_exists:
        if not path.is_file():
            raise ConfigReadError(f'discovery_config.json 不是普通文件：{path}', reason='config_not_file')
        try:
            raw = json.loads(path.read_text('utf-8-sig'))
            if not isinstance(raw, dict):
                raise ValueError('discovery_config.json must be a JSON object')
            cfg = DiscoveryConfig.from_dict(raw, strict=True)
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            raise ConfigReadError(f'无法读取或解析 discovery_config.json：{exc}', reason='config_corrupted_or_unreadable') from exc
        # Verify primary config revision against independent persistent commit evidence
        _validate_config_version_evidence(home, int(cfg.config_revision))
    else:
        # Merge legacy cli_paths.json ONLY for genuine 1.1.4 -> 1.1.5 first-time migration
        # (discovery_config.json absent AND zero v1.1.5 migration/commit history).
        migrated, mig_reason = has_v115_migration_history(home)
        if migrated:
            raise ConfigReadError(
                f'主配置文件 discovery_config.json 缺失（检测到 v1.1.5 历史状态：{mig_reason}），已禁止回退读取旧版 cli_paths.json',
                reason=f'config_missing_after_migration:{mig_reason}',
            )
        legacy = legacy_cli_paths_file(home)
        if legacy.is_file():
            try:
                raw_legacy = json.loads(legacy.read_text('utf-8-sig'))
                if not isinstance(raw_legacy, dict):
                    raise ValueError('cli_paths.json must be a JSON object')
                for k, v in raw_legacy.items():
                    if not isinstance(k, str) or not isinstance(v, str):
                        raise ValueError('cli_paths.json entries must be string-to-string')
                    key = k.strip().lower()
                    val = v.strip()
                    if key and val and key not in cfg.manual_cli_paths:
                        cfg.manual_cli_paths[key] = val
            except (OSError, ValueError) as exc:
                raise ConfigReadError(f'无法读取旧版 cli_paths.json：{exc}', reason='legacy_config_unreadable') from exc

    _apply_scan_dir_stats(cfg, home)
    return cfg


def discovery_state_path(home: Path | None = None) -> Path:
    return config_path(home).parent / 'discovery_state.json'


def load_shared_state(home: Path | None = None) -> dict[str, Any]:
    """Read cross-process persistent state versions (configRevision, cacheEpoch, resultRevision, statsResultRevision)."""
    p = discovery_state_path(home)
    state: dict[str, Any] = {
        'configRevision': 0,
        'cacheEpoch': 0,
        'resultRevision': 0,
        'statsResultRevision': 0,
        'configMigrated': False,
        '_hasStatsRevField': False,
    }
    if p.is_file():
        try:
            raw = json.loads(p.read_text('utf-8-sig'))
            if isinstance(raw, dict):
                state['configRevision'] = max(0, int(raw.get('configRevision', 0) or 0))
                state['cacheEpoch'] = max(0, int(raw.get('cacheEpoch', 0) or 0))
                state['resultRevision'] = max(0, int(raw.get('resultRevision', 0) or 0))
                if 'statsResultRevision' in raw:
                    state['statsResultRevision'] = max(0, int(raw.get('statsResultRevision', 0) or 0))
                    state['_hasStatsRevField'] = True
                state['configMigrated'] = bool(raw.get('configMigrated', False))
        except (OSError, ValueError, TypeError):
            pass
    # Reconcile configRevision with migration marker and primary config for monotonic version tracking
    mp = migration_marker_path(home)
    if mp.is_file():
        try:
            raw_m = json.loads(mp.read_text('utf-8-sig'))
            if isinstance(raw_m, dict):
                m_rev = raw_m.get('configRevision', 0)
                if not isinstance(m_rev, bool) and isinstance(m_rev, int) and m_rev > state['configRevision']:
                    state['configRevision'] = m_rev
                if raw_m.get('migrated') is True:
                    state['configMigrated'] = True
        except (OSError, ValueError, TypeError):
            pass
    cp = config_path(home)
    if cp.is_file():
        try:
            raw_cfg = json.loads(cp.read_text('utf-8-sig'))
            if isinstance(raw_cfg, dict):
                cfg_rev = raw_cfg.get('configRevision', raw_cfg.get('config_revision', 0))
                if not isinstance(cfg_rev, bool) and isinstance(cfg_rev, int) and cfg_rev > state['configRevision']:
                    state['configRevision'] = cfg_rev
        except (OSError, ValueError, TypeError):
            pass
    return state


def update_shared_state(
    home: Path | None = None,
    *,
    config_revision: int | None = None,
    bump_cache_epoch: bool = False,
    bump_result_revision: bool = False,
    stats_result_revision: int | None = None,
    config_migrated: bool | None = None,
) -> dict[str, Any]:
    """Atomically update cross-process persistent state versions under config_file_lock."""
    with config_file_lock(home):
        cur = load_shared_state(home)
        if config_revision is not None:
            cur['configRevision'] = max(cur['configRevision'], int(config_revision))
        if bump_cache_epoch:
            cur['cacheEpoch'] = cur['cacheEpoch'] + 1
        if bump_result_revision:
            cur['resultRevision'] = cur['resultRevision'] + 1
        if stats_result_revision is not None:
            cur['statsResultRevision'] = max(cur['statsResultRevision'], int(stats_result_revision))
            cur['_hasStatsRevField'] = True
        if config_migrated is not None:
            cur['configMigrated'] = bool(cur['configMigrated']) or bool(config_migrated)
        payload = {
            'version': 1,
            'configRevision': cur['configRevision'],
            'cacheEpoch': cur['cacheEpoch'],
            'resultRevision': cur['resultRevision'],
            'statsResultRevision': cur['statsResultRevision'],
            'configMigrated': bool(cur['configMigrated']),
            'updatedAt': time.time(),
        }
        atomic_write_json(discovery_state_path(home), payload)
        return cur


def save_discovery_config(
    cfg: DiscoveryConfig,
    home: Path | None = None,
    *,
    bump_revision: bool = True,
) -> DiscoveryConfig:
    with config_file_lock(home):
        if bump_revision:
            disk_rev = load_shared_state(home)['configRevision']
            cfg.config_revision = max(int(cfg.config_revision), disk_rev) + 1
        # Commit point for configuration: discovery_config.json (persistent user settings ONLY)
        atomic_write_json(config_path(home), cfg.to_persisted_dict())
        # Persist dedicated migration marker so later missing or rolled-back primary config is detected
        try:
            atomic_write_json(
                migration_marker_path(home),
                {
                    'version': 1,
                    'migrated': True,
                    'configRevision': cfg.config_revision,
                    'updatedAt': time.time(),
                },
            )
        except OSError:
            pass
        # Keep legacy cli_paths.json in sync for backward compatibility; record explicit warning on failure
        legacy_warning = ''
        try:
            atomic_write_json(legacy_cli_paths_file(home), dict(cfg.manual_cli_paths))
        except OSError as exc:
            legacy_warning = f'主配置已生效，旧映射未同步（cli_paths.json 写入失败）：{exc}'
        setattr(cfg, 'legacy_sync_warning', legacy_warning)
        # Propagate configRevision to discovery_state.json; if this fails, config IS already saved!
        try:
            update_shared_state(home, config_revision=cfg.config_revision, config_migrated=True)
        except OSError as exc:
            raise ConfigStatePersistError(str(exc), config=cfg, error_code='STATE_PERSIST_FAILED') from exc
    return cfg


@dataclass
class DiscoveryResult:
    installations: dict[str, AgentInstallation]
    stats: dict[str, int]
    scanned_at: float
    duration_ms: float
    path_drift_warning: str = ''
    scan_dir_results: list[dict[str, Any]] = field(default_factory=list)
    cache_hits: int = 0
    generation: int = 0
    config_revision: int = 0
    cache_epoch: int = 0
    result_revision: int = 0
    committed: bool = True
    stale: bool = False
    error_code: str = ''

    def to_dict(self) -> dict[str, Any]:
        return {
            'installations': {k: v.to_dict() for k, v in self.installations.items()},
            'stats': dict(self.stats),
            'scannedAt': self.scanned_at,
            'durationMs': round(self.duration_ms, 2),
            'pathDriftWarning': self.path_drift_warning,
            'scanDirResults': list(self.scan_dir_results),
            'cacheHits': self.cache_hits,
            'generation': self.generation,
            'configRevision': self.config_revision,
            'cacheEpoch': self.cache_epoch,
            'resultRevision': self.result_revision,
            'committed': self.committed,
            'stale': self.stale,
            'errorCode': self.error_code,
        }
