"""Automatic discovery and declarative registry for local AI agents and CLIs.

Combines three layers into one unified view:
1. Built-in agents (the 13 core agents in ``bench_core.AGENTS``).
2. Extended known catalog (extra clients in ``agent-icons/catalog.json`` plus
   widely used local AI CLIs / desktops such as Aider, Qwen Code, Goose, Cline,
   Roo, Amp, Windsurf, Copilot CLI, Kiro, Augment, Droid, Crush, Continue,
   OpenClaw, Cody) — surfaced automatically when detected on this machine.
3. User-defined declarative manifests in ``agents.d/*.json`` (under ``APP_HOME``
   or ``~/.agent-bench/agents.d``) and safe heuristic detection of local
   ``~/.<name>`` agent session directories that match an installed CLI.

Discovery is strictly read-only and never invokes subprocesses or network calls.
"""
from __future__ import annotations

import ctypes
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import shutil
import threading
from typing import Any, Callable


USER_HOME = Path.home()
APP_HOME = Path(os.environ.get('AGENT_BENCH_HOME')
                or Path(__file__).resolve().parent).resolve()

_KEY_RE = re.compile(r'^[a-z0-9][a-z0-9_-]{0,47}$')
_ACCENT_POOL = ('slate', 'clay', 'cobalt', 'sage', 'moss', 'teal', 'ochre', 'plum', 'harbor', 'umber', 'pine', 'ash')

# Directories under $HOME that are never standalone AI agent session stores.
_HEURISTIC_IGNORE = frozenset({
    '.git', '.ssh', '.gnupg', '.npm', '.pnpm', '.yarn', '.cache', '.config',
    '.local', '.vscode', '.vscode-insiders', '.idea', '.docker', '.kube',
    '.aws', '.azure', '.cargo', '.rustup', '.pyenv', '.nvm', '.conda',
    '.m2', '.gradle', '.dotnet', '.nuget', '.matplotlib', '.ipython',
    '.jupyter', '.pytest_cache', '.mypy_cache', '.ruff_cache', '.agent-bench',
    '.Trash', '.DS_Store', '.thumbnails', '.pki', '.mozilla', '.chrome',
})


@dataclass(frozen=True)
class AgentSpec:
    key: str
    label: str
    kind: str = 'CLI'
    builtin: bool = False
    source: str = 'builtin'  # builtin | catalog | detected | manifest | heuristic
    desktop_exe: Path | None = None
    cli_exe: Path | None = None
    has_desktop: bool = False
    has_cli: bool = False
    data_root: Path = field(default_factory=lambda: USER_HOME)
    sessions_subdir: str = 'sessions'
    session_glob: str = ''
    session_id_sep: str = ''
    sqlite_db: str = ''
    zstd_sessions: bool = False
    process_names: tuple[str, ...] = ()
    commands: tuple[str, ...] = ()
    aliases: tuple[str, ...] = ()
    accent: str = 'slate'
    edition: str = ''
    version_args: tuple[str, ...] = ('--version',)
    run_args: tuple[str, ...] = ()
    no_tools_args: tuple[str, ...] = ()
    stdin_prompt: bool = False
    output_format: str = 'text'  # stream-json | json | text
    extra_env: tuple[tuple[str, str], ...] = ()
    provider: str = ''
    protocol: str = ''
    default_model: str = ''
    config_files: tuple[str, ...] = ('settings.json', 'config.json', 'config.toml')

    @property
    def executable(self) -> Path:
        if self.cli_exe and self.cli_exe.is_file():
            return self.cli_exe
        if self.desktop_exe and self.desktop_exe.is_file():
            return self.desktop_exe
        if self.cli_exe:
            return self.cli_exe
        if self.desktop_exe:
            return self.desktop_exe
        return Path(self.commands[0]) if self.commands else Path(self.key)

    @property
    def installed(self) -> bool:
        return bool(self.has_desktop or self.has_cli)

    def to_summary(self) -> dict[str, Any]:
        return {
            'key': self.key,
            'label': self.label,
            'kind': self.kind,
            'builtin': self.builtin,
            'source': self.source,
            'installed': self.installed,
            'hasDesktop': self.has_desktop,
            'hasCli': self.has_cli,
            'executable': str(self.executable) if self.installed else '',
            'desktopExe': str(self.desktop_exe) if self.desktop_exe and self.desktop_exe.is_file() else '',
            'cliExe': str(self.cli_exe) if self.cli_exe and self.cli_exe.is_file() else '',
            'dataRoot': str(self.data_root),
            'commands': list(self.commands),
            'processNames': list(self.process_names),
            'runnable': bool(self.has_cli and (self.key in ('claude', 'codebuddy', 'qoder', 'pi') or self.run_args or self.stdin_prompt)),
            'outputFormat': self.output_format,
        }


def _packaged(family: str) -> bool:
    if os.name != 'nt' or not family:
        return False
    try:
        count, length = ctypes.c_uint(), ctypes.c_uint()
        status = ctypes.windll.kernel32.GetPackagesByPackageFamily(
            family, ctypes.byref(count), None, ctypes.byref(length), None)
        return status in (0, 122) and count.value > 0
    except (AttributeError, OSError):
        return False


def _expand_path(raw: str | Path, home: Path = USER_HOME) -> Path:
    text = os.path.expandvars(str(raw))
    if text.startswith('~/') or text.startswith('~\\'):
        return (home / text[2:]).resolve()
    if text == '~':
        return home.resolve()
    return Path(text)


def _accent_for(key: str) -> str:
    idx = sum(ord(c) for c in key) % len(_ACCENT_POOL)
    return _ACCENT_POOL[idx]


def _normalize_key(raw: str) -> str:
    text = re.sub(r'[^a-z0-9_-]+', '-', str(raw or '').strip().lower()).strip('-_')
    return text[:48]


def _scan_windows_uninstall_entries() -> list[dict[str, str]]:
    """Read-only scan of Windows Uninstall registry keys to locate apps installed outside %LOCALAPPDATA%\\Programs."""
    if os.name != 'nt':
        return []
    try:
        import winreg
    except ImportError:
        return []
    entries: list[dict[str, str]] = []
    roots = (
        (winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\CurrentVersion\Uninstall'),
        (winreg.HKEY_LOCAL_MACHINE, r'Software\Microsoft\Windows\CurrentVersion\Uninstall'),
        (winreg.HKEY_LOCAL_MACHINE, r'Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall'),
    )
    for hive, subkey in roots:
        try:
            with winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ) as root:
                count = winreg.QueryInfoKey(root)[0]
                for idx in range(count):
                    try:
                        name = winreg.EnumKey(root, idx)
                        with winreg.OpenKey(root, name, 0, winreg.KEY_READ) as item:
                            rec: dict[str, str] = {}
                            for field in ('DisplayName', 'InstallLocation', 'UninstallString', 'DisplayIcon'):
                                try:
                                    val, _ = winreg.QueryValueEx(item, field)
                                    if isinstance(val, str) and val.strip():
                                        rec[field] = val.strip()
                                except OSError:
                                    pass
                            if rec.get('DisplayName'):
                                entries.append(rec)
                    except OSError:
                        continue
        except OSError:
            continue
    return entries


def _clean_registry_path(raw: str) -> Path | None:
    text = str(raw or '').strip()
    if not text:
        return None
    # Strip trailing ",0" icon index from DisplayIcon
    text = re.sub(r',\s*-?\d+$', '', text).strip()
    if text.startswith('"'):
        end = text.find('"', 1)
        if end > 1:
            text = text[1:end]
    else:
        # Handle unquoted UninstallString with trailing switches like " /allusers"
        m = re.match(r'^(.+?\.(?:exe|ico))\b', text, re.IGNORECASE)
        if m:
            text = m.group(1)
    text = os.path.expandvars(text.strip())
    if not text:
        return None
    try:
        return Path(text)
    except OSError:
        return None


def _match_uninstall_exe(
    entries: list[dict[str, str]],
    display_names: tuple[str, ...],
    exe_names: tuple[str, ...],
) -> Path | None:
    if not entries or (not display_names and not exe_names):
        return None
    wanted_names = tuple(n.lower() for n in display_names if n)
    wanted_exes = tuple(e.lower() for e in exe_names if e)
    for rec in entries:
        dname = rec.get('DisplayName', '').lower()
        name_hit = any(dname == w or dname.startswith(w + ' ') or dname.startswith(w + '-') or w in dname for w in wanted_names)
        if not name_hit:
            continue
        # 1) Direct DisplayIcon exe match
        icon_p = _clean_registry_path(rec.get('DisplayIcon', ''))
        if icon_p and icon_p.suffix.lower() == '.exe' and icon_p.is_file():
            if not wanted_exes or icon_p.name.lower() in wanted_exes:
                return icon_p
        # 2) Candidate install directories from InstallLocation / UninstallString / DisplayIcon
        dirs: list[Path] = []
        for field in ('InstallLocation', 'UninstallString', 'DisplayIcon'):
            p = _clean_registry_path(rec.get(field, ''))
            if not p:
                continue
            cand_dir = p if p.is_dir() else p.parent
            if cand_dir.is_dir() and cand_dir not in dirs:
                dirs.append(cand_dir)
        for d in dirs:
            for exe_name in exe_names:
                cand = d / exe_name
                if cand.is_file():
                    return cand
                # Support one nested product directory (e.g. PiAgentDesktop/Pi Agent Desktop/Pi Agent Desktop.exe)
                try:
                    for sub in d.glob(f'*/{exe_name}'):
                        if sub.is_file():
                            return sub
                except OSError:
                    pass
    return None


def find_installed_exe(
    *,
    display_names: tuple[str, ...] = (),
    exe_names: tuple[str, ...] = (),
    uninstall_entries: list[dict[str, str]] | None = None,
) -> Path | None:
    """Locate an installed Windows desktop executable via Uninstall registry entries."""
    entries = _scan_windows_uninstall_entries() if uninstall_entries is None else uninstall_entries
    return _match_uninstall_exe(entries, display_names, exe_names)


def _first_existing_dir(candidates: tuple[Path, ...], fallback: Path) -> Path:
    for d in candidates:
        if d.is_dir():
            return d
    return fallback


def _known_specs(home: Path, local_app: Path, roaming: Path | None = None) -> list[dict[str, Any]]:
    """Extended known local AI agents and CLIs beyond the 13 built-in ones."""
    roaming = roaming or (home / 'AppData/Roaming')
    programs = local_app / 'Programs'
    roaming_npm = roaming / 'npm'
    local_bin = home / '.local/bin'
    bun_bin = home / '.bun/bin'
    return [
        # --- 6 agents already present in agent-icons/catalog.json ---
        {
            'key': 'kimi', 'label': 'Kimi Code', 'source': 'catalog',
            'commands': ('kimi',), 'aliases': ('kimi-code',),
            'process_names': ('Kimi Code.exe', 'kimi.exe'),
            'uninstall_names': ('Kimi Code',),
            'exe_names': ('Kimi Code.exe',),
            'desktop_paths': (programs / 'Kimi Code/Kimi Code.exe',),
            'cli_paths': (home / '.kimi-code/bin/kimi.exe', local_bin / 'kimi.exe'),
            'data_root': _first_existing_dir((home / '.kimi-code', home / '.kimi'), home / '.kimi-code'),
            'sessions_subdir': 'sessions',
            'provider': 'Moonshot Kimi', 'protocol': 'Kimi Code CLI',
            'run_args': ('-p', '{prompt}', '--output-format', 'stream-json'), 'output_format': 'stream-json',
            'config_files': ('config.toml', 'config.json', 'settings.json'),
            'accent': 'cobalt',
        },
        {
            'key': 'gemini', 'label': 'Gemini', 'source': 'catalog',
            'commands': ('gemini',), 'aliases': ('gemini-cli',),
            'process_names': ('Gemini.exe', 'gemini.exe'),
            'uninstall_names': ('Gemini',),
            'exe_names': ('Gemini.exe',),
            'desktop_paths': (local_app / 'Google/Gemini/Gemini.exe',),
            'cli_paths': (roaming_npm / 'gemini.cmd', local_bin / 'gemini.exe'),
            'data_root': home / '.gemini', 'sessions_subdir': 'tmp',
            'session_glob': '*/chats/session-*.json',
            'provider': 'Google Gemini', 'protocol': 'Gemini CLI',
            'run_args': ('-p', '{prompt}', '--output-format', 'stream-json', '--yolo'),
            'output_format': 'stream-json',
            'config_files': ('settings.json', 'config.json'),
            'accent': 'cobalt',
        },
        {
            'key': 'cursor', 'label': 'Cursor', 'source': 'catalog',
            'commands': ('cursor-agent', 'agent'), 'aliases': ('cursor-agent',),
            'process_names': ('Cursor.exe', 'cursor-agent.exe'),
            'uninstall_names': ('Cursor',),
            'exe_names': ('Cursor.exe',),
            'desktop_paths': (programs / 'cursor/Cursor.exe',),
            'cli_paths': (local_bin / 'cursor-agent.exe', local_app / 'cursor-agent/cursor-agent.exe'),
            'data_root': home / '.cursor', 'sessions_subdir': 'projects',
            'provider': 'Cursor', 'protocol': 'Cursor Agent CLI',
            'run_args': ('-p', '{prompt}', '--output-format', 'stream-json', '--force'),
            'output_format': 'stream-json',
            'config_files': ('cli-config.json', 'settings.json'),
            'accent': 'slate',
        },
        {
            'key': 'step', 'label': 'StepCode', 'source': 'catalog',
            'commands': ('step',), 'aliases': ('stepcode',),
            'process_names': ('StepCode.exe', 'step.exe'),
            'uninstall_names': ('StepCode',),
            'exe_names': ('StepCode.exe',),
            'desktop_paths': (programs / 'StepCode/StepCode.exe',),
            'cli_paths': (home / '.stepcode/bin/step.exe',),
            'data_root': home / '.stepcode', 'sessions_subdir': 'agent',
            'provider': 'StepFun', 'protocol': 'StepCode CLI',
            'run_args': ('-p', '--mode', 'json', '--no-session', '{prompt}'),
            'no_tools_args': ('-nt',),
            'output_format': 'stream-json',
            'config_files': ('config.toml', 'models.json', 'settings.json'),
            'accent': 'teal',
        },
        {
            'key': 'minimax', 'label': 'MiniMax Code', 'source': 'catalog',
            'commands': ('mcode',), 'aliases': ('minimax-code', 'mcode'),
            'process_names': ('MiniMax Code.exe', 'mcode.exe'),
            'uninstall_names': ('MiniMax Code', 'MiniMaxCode'),
            'exe_names': ('MiniMax Code.exe',),
            'desktop_paths': (
                programs / 'MiniMax Code/MiniMax Code.exe',
                Path(os.environ.get('AGENT_BENCH_MINIMAX_EXE') or programs/'MiniMaxCode/MiniMax Code.exe'),
            ),
            'cli_paths': (roaming_npm / 'mcode.cmd', local_bin / 'mcode.exe'),
            'data_root': home / '.minimax', 'sessions_subdir': 'v2/sessions',
            'provider': 'MiniMax', 'protocol': 'MiniMax Code CLI',
            'run_args': ('exec', '{prompt}'), 'output_format': 'text',
            'config_files': ('config.yaml', 'config.json', 'settings.json'),
            'accent': 'clay',
        },
        {
            'key': 'phanthy', 'label': 'PhanthyWork', 'source': 'catalog',
            'commands': ('phanthy-codeo',), 'aliases': ('phanthywork', 'phanthy-codeo'),
            'process_names': ('PhanthyWork.exe', 'phanthy-codeo.exe'),
            'uninstall_names': ('PhanthyWork', 'Phanthy Work'),
            'exe_names': ('PhanthyWork.exe',),
            'bundled_cli_names': ('phanthy-codeo.exe',),
            'desktop_paths': (
                programs / 'PhanthyWork/PhanthyWork.exe',
                Path(os.environ.get('AGENT_BENCH_PHANTHY_EXE') or Path(os.getenv('ProgramFiles') or programs)/'PhanthyWork/PhanthyWork.exe'),
            ),
            'cli_paths': (bun_bin / 'phanthy-codeo.exe', local_bin / 'phanthy-codeo.exe'),
            'data_root': _first_existing_dir((home / '.phanthy-code', home / '.phanthy'), home / '.phanthy-code'),
            'sessions_subdir': 'desktop/kernel-sessions',
            'provider': 'PhanthyWork', 'protocol': 'Phanthy CLI',
            'run_args': ('run', '--format', 'json', '{prompt}'), 'output_format': 'stream-json',
            'config_files': ('settings.json', 'config.json'),
            'accent': 'plum',
        },
        # --- Additional local desktop agents & Harness companions ---
        {
            'key': 'dsh-tauri', 'label': 'DSH Tauri', 'source': 'detected',
            'commands': (), 'aliases': ('deepseek-harness-desktop',),
            'process_names': ('deepseek-harness-desktop.exe', 'DSH Tauri.exe'),
            'uninstall_names': ('DSH Tauri', 'Deepseek Harness Desktop'),
            'exe_names': ('deepseek-harness-desktop.exe',),
            'desktop_paths': (),
            'fallback_desktop_paths': (local_app / 'Deepseek Harness Desktop/deepseek-harness-desktop.exe',),
            'cli_paths': (),
            'data_root': home / '.dsh', 'sessions_subdir': 'sessions',
            'session_glob': '*/*/session.v4.jsonl.zstd', 'zstd_sessions': True,
            'provider': 'DeepSeek Harness', 'protocol': 'DSH Tauri Desktop',
            'run_args': (), 'output_format': 'text',
            'config_files': ('settings.yaml', 'settings.yaml.imported'),
            'accent': 'harbor',
        },
        {
            'key': 'dsh-tui', 'label': 'DSH TUI', 'source': 'detected',
            'commands': ('dsh-tui', 'dst'), 'aliases': ('dsh-tui', 'dst'),
            'process_names': ('dsh-tui.exe', 'node.exe'),
            'desktop_paths': (),
            'cli_paths': (roaming_npm / 'dsh-tui.cmd',),
            'data_root': home / '.dsh', 'sessions_subdir': 'sessions',
            'session_glob': '*/*/session.v4.jsonl.zstd', 'zstd_sessions': True,
            'provider': 'DeepSeek Harness', 'protocol': 'DSH TUI Launcher',
            'run_args': ('-p', '{prompt}'), 'output_format': 'text',
            'config_files': ('settings.yaml', 'settings.yaml.imported'),
            'accent': 'harbor',
        },
        {
            'key': 'yan-agent', 'label': 'Yan Agent', 'source': 'detected',
            'commands': ('yan-agent',), 'aliases': ('yanagent',),
            'process_names': ('Yan Agent.exe',),
            'uninstall_names': ('Yan Agent', 'YanAgent'),
            'exe_names': ('Yan Agent.exe',),
            'desktop_paths': (programs / 'Yan Agent/Yan Agent.exe', programs / 'YanAgent/Yan Agent.exe'),
            'cli_paths': (),
            'data_root': roaming / 'yan-agent', 'sessions_subdir': 'sessions',
            'provider': 'Yan Agent', 'protocol': 'Yan Agent Desktop',
            'run_args': (), 'output_format': 'text',
            'config_files': ('settings.json', 'config.json'),
            'accent': 'clay',
        },
        {
            'key': 'doubao', 'label': '豆包', 'source': 'detected',
            'commands': (), 'aliases': ('doubao',),
            'process_names': ('Doubao.exe',),
            'uninstall_names': ('豆包', 'Doubao'),
            'exe_names': ('Doubao.exe',),
            'desktop_paths': (local_app / 'Doubao/Application/Doubao.exe',),
            'cli_paths': (),
            'data_root': roaming / 'Doubao', 'sessions_subdir': 'sessions',
            'provider': 'ByteDance Doubao', 'protocol': 'Doubao Desktop',
            'run_args': (), 'output_format': 'text',
            'config_files': ('public_config.json', 'config.json'),
            'accent': 'cobalt',
        },
        # --- Popular local AI coding agents & CLIs ---
        {
            'key': 'aider', 'label': 'Aider', 'source': 'detected',
            'commands': ('aider',), 'aliases': ('aider-chat',),
            'process_names': ('aider.exe',),
            'desktop_paths': (), 'cli_paths': (local_bin / 'aider.exe',),
            'data_root': home / '.aider', 'sessions_subdir': 'sessions',
            'provider': 'Aider', 'protocol': 'Aider CLI',
            'run_args': ('--message', '{prompt}', '--yes-always', '--no-auto-commits'),
            'output_format': 'text',
            'config_files': ('config.yml', 'settings.json'),
            'accent': 'sage',
        },
        {
            'key': 'qwen', 'label': 'Qwen Code', 'source': 'detected',
            'commands': ('qwen',), 'aliases': ('qwen-code',),
            'process_names': ('qwen.exe',),
            'desktop_paths': (), 'cli_paths': (roaming_npm / 'qwen.cmd',),
            'data_root': home / '.qwen', 'sessions_subdir': 'projects',
            'provider': 'Alibaba Qwen', 'protocol': 'Qwen Code CLI',
            'run_args': ('-p', '{prompt}', '--output-format', 'stream-json', '--yolo'),
            'output_format': 'stream-json',
            'config_files': ('settings.json', 'config.json'),
            'accent': 'plum',
        },
        {
            'key': 'goose', 'label': 'Goose', 'source': 'detected',
            'commands': ('goose',), 'aliases': ('block-goose',),
            'process_names': ('Goose.exe', 'goose.exe'),
            'desktop_paths': (programs / 'Goose/Goose.exe',),
            'cli_paths': (local_bin / 'goose.exe',),
            'data_root': home / '.config/goose', 'sessions_subdir': 'sessions',
            'provider': 'Goose', 'protocol': 'Goose CLI',
            'run_args': ('run', '--text', '{prompt}'), 'output_format': 'text',
            'config_files': ('config.yaml', 'config.json'),
            'accent': 'ochre',
        },
        {
            'key': 'cline', 'label': 'Cline CLI', 'source': 'detected',
            'commands': ('cline',), 'aliases': ('cline-cli',),
            'process_names': ('cline.exe',),
            'desktop_paths': (), 'cli_paths': (roaming_npm / 'cline.cmd',),
            'data_root': home / '.cline', 'sessions_subdir': 'sessions',
            'provider': 'Cline', 'protocol': 'Cline CLI',
            'run_args': ('-p', '{prompt}', '--yolo'), 'output_format': 'text',
            'config_files': ('config.json', 'settings.json'),
            'accent': 'harbor',
        },
        {
            'key': 'amp', 'label': 'Amp', 'source': 'detected',
            'commands': ('amp',), 'aliases': ('sourcegraph-amp',),
            'process_names': ('amp.exe',),
            'desktop_paths': (), 'cli_paths': (roaming_npm / 'amp.cmd',),
            'data_root': home / '.config/amp', 'sessions_subdir': 'sessions',
            'provider': 'Sourcegraph Amp', 'protocol': 'Amp CLI',
            'run_args': ('-x', '{prompt}'), 'output_format': 'text',
            'config_files': ('settings.json',),
            'accent': 'umber',
        },
        {
            'key': 'windsurf', 'label': 'Windsurf', 'source': 'detected',
            'commands': ('windsurf',), 'aliases': ('codeium-windsurf',),
            'process_names': ('Windsurf.exe',),
            'desktop_paths': (programs / 'Windsurf/Windsurf.exe',),
            'cli_paths': (),
            'data_root': home / '.codeium/windsurf', 'sessions_subdir': 'sessions',
            'provider': 'Windsurf', 'protocol': 'Windsurf IDE',
            'run_args': (), 'output_format': 'text',
            'config_files': ('config.json',),
            'accent': 'teal',
        },
        {
            'key': 'copilot', 'label': 'GitHub Copilot CLI', 'source': 'detected',
            'commands': ('copilot',), 'aliases': ('github-copilot',),
            'process_names': ('copilot.exe',),
            'desktop_paths': (), 'cli_paths': (roaming_npm / 'copilot.cmd',),
            'data_root': home / '.copilot', 'sessions_subdir': 'session-state',
            'provider': 'GitHub Copilot', 'protocol': 'Copilot CLI',
            'run_args': ('-p', '{prompt}', '--allow-all-tools'), 'output_format': 'text',
            'config_files': ('config.json',),
            'accent': 'slate',
        },
        {
            'key': 'kiro', 'label': 'Kiro', 'source': 'detected',
            'commands': ('kiro-cli', 'kiro'), 'aliases': ('kiro-cli',),
            'process_names': ('Kiro.exe', 'kiro-cli.exe'),
            'desktop_paths': (programs / 'Kiro/Kiro.exe',),
            'cli_paths': (local_bin / 'kiro-cli.exe',),
            'data_root': home / '.kiro', 'sessions_subdir': 'sessions',
            'provider': 'Kiro', 'protocol': 'Kiro CLI',
            'run_args': ('chat', '--no-interactive', '{prompt}'), 'output_format': 'text',
            'config_files': ('settings.json', 'config.json'),
            'accent': 'plum',
        },
        {
            'key': 'droid', 'label': 'Factory Droid', 'source': 'detected',
            'commands': ('droid',), 'aliases': ('factory-droid',),
            'process_names': ('droid.exe',),
            'desktop_paths': (), 'cli_paths': (local_bin / 'droid.exe',),
            'data_root': home / '.factory', 'sessions_subdir': 'sessions',
            'provider': 'Factory', 'protocol': 'Droid CLI',
            'run_args': ('exec', '{prompt}', '--output-format', 'stream-json'),
            'output_format': 'stream-json',
            'config_files': ('settings.json', 'config.json'),
            'accent': 'moss',
        },
        {
            'key': 'crush', 'label': 'Crush', 'source': 'detected',
            'commands': ('crush',), 'aliases': ('charm-crush',),
            'process_names': ('crush.exe',),
            'desktop_paths': (), 'cli_paths': (local_bin / 'crush.exe',),
            'data_root': home / '.config/crush', 'sessions_subdir': 'sessions',
            'provider': 'Charm Crush', 'protocol': 'Crush CLI',
            'run_args': ('run', '{prompt}'), 'output_format': 'text',
            'config_files': ('crush.json', 'config.json'),
            'accent': 'clay',
        },
        {
            'key': 'auggie', 'label': 'Augment CLI', 'source': 'detected',
            'commands': ('auggie',), 'aliases': ('augment',),
            'process_names': ('auggie.exe',),
            'desktop_paths': (), 'cli_paths': (roaming_npm / 'auggie.cmd',),
            'data_root': home / '.augment', 'sessions_subdir': 'sessions',
            'provider': 'Augment', 'protocol': 'Augment CLI',
            'run_args': ('--print', '{prompt}'), 'output_format': 'text',
            'config_files': ('settings.json', 'config.json'),
            'accent': 'cobalt',
        },
        {
            'key': 'openclaw', 'label': 'OpenClaw', 'source': 'detected',
            'commands': ('openclaw',), 'aliases': (),
            'process_names': ('openclaw.exe',),
            'desktop_paths': (), 'cli_paths': (roaming_npm / 'openclaw.cmd',),
            'data_root': home / '.openclaw', 'sessions_subdir': 'sessions',
            'provider': 'OpenClaw', 'protocol': 'OpenClaw CLI',
            'run_args': ('agent', '-m', '{prompt}'), 'output_format': 'text',
            'config_files': ('openclaw.json', 'config.json'),
            'accent': 'pine',
        },
    ]


def _default_manifest_dirs(home: Path = USER_HOME) -> list[Path]:
    dirs: list[Path] = []
    env_dir = os.environ.get('AGENT_BENCH_AGENTS_DIR', '').strip()
    if env_dir:
        dirs.append(_expand_path(env_dir, home))
    dirs.append(APP_HOME / 'agents.d')
    dirs.append(home / '.agent-bench' / 'agents.d')
    seen: set[str] = set()
    unique: list[Path] = []
    for d in dirs:
        key = str(d).lower()
        if key not in seen:
            seen.add(key)
            unique.append(d)
    return unique


def _load_manifest_file(path: Path, home: Path, which: Callable[[str], str | None]) -> AgentSpec | None:
    try:
        raw = json.loads(path.read_text('utf-8-sig'))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    if raw.get('enabled') is False:
        return None
    key = _normalize_key(raw.get('key') or path.stem)
    if not key or not _KEY_RE.match(key):
        return None
    label = str(raw.get('label') or key).strip() or key

    commands = tuple(str(c).strip() for c in (raw.get('commands') or ([raw['command']] if raw.get('command') else [])) if str(c).strip())
    aliases = tuple(str(a).strip() for a in (raw.get('aliases') or ()) if str(a).strip())

    desktop_exe = _expand_path(raw['desktop_executable'], home) if raw.get('desktop_executable') else None
    cli_exe = _expand_path(raw['executable'], home) if raw.get('executable') else None
    if cli_exe is None and raw.get('cli_executable'):
        cli_exe = _expand_path(raw['cli_executable'], home)
    if (cli_exe is None or not cli_exe.is_file()) and commands:
        for cmd in commands:
            found = which(cmd)
            if found:
                cli_exe = Path(found)
                break

    has_desktop = bool(desktop_exe and desktop_exe.is_file())
    has_cli = bool(cli_exe and cli_exe.is_file())

    kind = str(raw.get('kind') or '').strip()
    if not kind:
        if has_desktop and has_cli:
            kind = 'Desktop + CLI'
        elif has_desktop:
            kind = 'Desktop'
        else:
            kind = 'CLI'

    data_root = _expand_path(raw['data_root'], home) if raw.get('data_root') else (home / f'.{key}')
    process_names = tuple(str(p).strip() for p in (raw.get('process_names') or ()) if str(p).strip())
    if not process_names:
        inferred = []
        if desktop_exe:
            inferred.append(desktop_exe.name)
        if cli_exe:
            inferred.append(cli_exe.name)
        elif commands:
            inferred.append(commands[0] + ('.exe' if os.name == 'nt' and not commands[0].endswith('.exe') else ''))
        process_names = tuple(dict.fromkeys(inferred))

    run_args = tuple(str(x) for x in (raw.get('run_args') or ()))
    no_tools_args = tuple(str(x) for x in (raw.get('no_tools_args') or ()))
    version_args = tuple(str(x) for x in (raw.get('version_args') or ('--version',)))
    env_dict = raw.get('env') if isinstance(raw.get('env'), dict) else {}
    extra_env = tuple((str(k), str(v)) for k, v in env_dict.items())
    output_format = str(raw.get('output_format') or 'text').strip().lower()
    if output_format not in ('stream-json', 'json', 'text'):
        output_format = 'text'
    config_files = tuple(str(x) for x in (raw.get('config_files') or ('settings.json', 'config.json', 'config.toml')))

    return AgentSpec(
        key=key,
        label=label,
        kind=kind,
        builtin=False,
        source='manifest',
        desktop_exe=desktop_exe,
        cli_exe=cli_exe,
        has_desktop=has_desktop,
        has_cli=has_cli,
        data_root=data_root,
        sessions_subdir=str(raw.get('sessions_subdir', 'sessions')),
        session_glob=str(raw.get('session_glob', '')),
        session_id_sep=str(raw.get('session_id_sep', '')),
        sqlite_db=str(raw.get('sqlite_db', '')),
        zstd_sessions=bool(raw.get('zstd_sessions', False)),
        process_names=process_names,
        commands=commands or (key,),
        aliases=aliases,
        accent=str(raw.get('accent') or _accent_for(key)),
        edition=str(raw.get('edition') or ''),
        version_args=version_args,
        run_args=run_args,
        no_tools_args=no_tools_args,
        stdin_prompt=bool(raw.get('stdin_prompt', False)),
        output_format=output_format,
        extra_env=extra_env,
        provider=str(raw.get('provider') or label),
        protocol=str(raw.get('protocol') or 'Generic CLI'),
        default_model=str(raw.get('default_model') or ''),
        config_files=config_files,
    )


def _scan_heuristic_home_agents(
    home: Path,
    existing_keys: set[str],
    existing_roots: set[str],
    which: Callable[[str], str | None],
) -> list[AgentSpec]:
    """Safely detect unknown local agent CLIs that have both a ~/.<name> session store and a CLI in PATH."""
    found: list[AgentSpec] = []
    try:
        entries = list(home.iterdir())
    except OSError:
        return found
    for entry in entries:
        name = entry.name
        if not name.startswith('.') or name in _HEURISTIC_IGNORE or not entry.is_dir():
            continue
        try:
            resolved = str(entry.resolve()).lower()
        except OSError:
            continue
        if resolved in existing_roots:
            continue
        key = _normalize_key(name.lstrip('.'))
        if not key or not _KEY_RE.match(key) or key in existing_keys:
            continue
        # Require BOTH a recognizable agent session store AND a matching CLI executable on PATH.
        sessions_subdir = ''
        for sub in ('sessions', 'projects', 'conversations', 'chats'):
            sub_dir = entry / sub
            if sub_dir.is_dir():
                try:
                    has_jsonl = any(sub_dir.glob('*.jsonl')) or any(sub_dir.glob('*/*.jsonl'))
                except OSError:
                    has_jsonl = False
                if has_jsonl:
                    sessions_subdir = sub
                    break
        if not sessions_subdir:
            continue
        cli_path_str = which(key)
        if not cli_path_str:
            continue
        cli_exe = Path(cli_path_str)
        if not cli_exe.is_file():
            continue
        label = ' '.join(part.capitalize() for part in re.split(r'[-_]+', key) if part) or key
        found.append(AgentSpec(
            key=key,
            label=label,
            kind='CLI',
            builtin=False,
            source='heuristic',
            cli_exe=cli_exe,
            has_desktop=False,
            has_cli=True,
            data_root=entry,
            sessions_subdir=sessions_subdir,
            process_names=(cli_exe.name,),
            commands=(key,),
            accent=_accent_for(key),
            run_args=('-p', '{prompt}'),
            output_format='text',
            provider=label,
            protocol='Auto-discovered CLI',
            config_files=('settings.json', 'config.json', 'config.toml'),
        ))
        existing_keys.add(key)
        existing_roots.add(resolved)
    return found


def discover_agents(
    *,
    scan_host: bool = True,
    home: Path | None = None,
    local_app: Path | None = None,
    roaming: Path | None = None,
    manifest_dirs: list[Path] | None = None,
    which: Callable[[str], str | None] = shutil.which,
    package_check: Callable[[str], bool] = _packaged,
    uninstall_entries: list[dict[str, str]] | None = None,
) -> dict[str, AgentSpec]:
    """Return discovered non-builtin local agents & CLIs (catalog + detected + manifests + heuristic)."""
    if not scan_host:
        return {}
    home = home or USER_HOME
    local_app = local_app or Path(os.environ.get('LOCALAPPDATA') or (home / 'AppData/Local'))
    roaming = roaming or Path(os.environ.get('APPDATA') or (home / 'AppData/Roaming'))
    if uninstall_entries is None:
        # When called in a synthetic temp-home unit test without explicit uninstall entries,
        # avoid leaking the developer's real Windows registry entries.
        try:
            is_real_home = home.resolve() == USER_HOME.resolve()
        except OSError:
            is_real_home = True
        uninstall_entries = _scan_windows_uninstall_entries() if is_real_home else []
    discovered: dict[str, AgentSpec] = {}
    existing_keys = {
        'codex', 'claude', 'antigravity', 'qoder', 'codebuddy',
        'workbuddy', 'workbuddy-ai', 'pi', 'opencode', 'dsh',
        'zcode', 'trae-cn', 'ollama',
    }
    existing_roots: set[str] = set()
    for rel in ('.codex', '.claude', '.gemini/antigravity', '.qoder', '.codebuddy',
                '.workbuddy', '.workbuddy-ai', '.pi', '.local/share/opencode',
                '.dsh', '.zcode', '.trae-cn', '.ollama'):
        try:
            existing_roots.add(str((home / rel).resolve()).lower())
        except OSError:
            pass

    # 1. Extended known catalog & popular local AI CLIs (only include if actually installed/present).
    for item in _known_specs(home, local_app, roaming):
        key = item['key']
        desktop_exe = next((p for p in item.get('desktop_paths', ()) if p.is_file()), None)
        if desktop_exe is None and (item.get('uninstall_names') or item.get('exe_names')):
            desktop_exe = _match_uninstall_exe(
                uninstall_entries,
                tuple(item.get('uninstall_names', ())),
                tuple(item.get('exe_names', ())),
            )
        if desktop_exe is None:
            desktop_exe = next((p for p in item.get('fallback_desktop_paths', ()) if p.is_file()), None)
        has_desktop = desktop_exe is not None or bool(item.get('package_family') and package_check(item['package_family']))

        cli_exe = next((p for p in item.get('cli_paths', ()) if p.is_file()), None)
        if cli_exe is None and desktop_exe is not None:
            for bundled_name in item.get('bundled_cli_names', ()):
                cand = desktop_exe.parent / bundled_name
                if cand.is_file() and cand != desktop_exe:
                    cli_exe = cand
                    break
        if cli_exe is None:
            for cmd in item.get('commands', ()):
                found = which(cmd)
                if found:
                    cand = Path(found)
                    if cand.is_file() and cand != desktop_exe:
                        cli_exe = cand
                        break
        has_cli = cli_exe is not None
        if not (has_desktop or has_cli):
            continue

        kind = ('Desktop + CLI' if (has_desktop and has_cli)
                else 'Desktop' if has_desktop else 'CLI')
        data_root = item['data_root']
        spec = AgentSpec(
            key=key,
            label=item['label'],
            kind=kind,
            builtin=False,
            source=item.get('source', 'detected'),
            desktop_exe=desktop_exe,
            cli_exe=cli_exe,
            has_desktop=has_desktop,
            has_cli=has_cli,
            data_root=data_root,
            sessions_subdir=item.get('sessions_subdir', 'sessions'),
            session_glob=item.get('session_glob', ''),
            zstd_sessions=bool(item.get('zstd_sessions', False)),
            process_names=tuple(item.get('process_names', ())),
            commands=tuple(item.get('commands', (key,))),
            aliases=tuple(item.get('aliases', ())),
            accent=item.get('accent') or _accent_for(key),
            run_args=tuple(item.get('run_args', ())),
            no_tools_args=tuple(item.get('no_tools_args', ())),
            stdin_prompt=bool(item.get('stdin_prompt', False)),
            output_format=item.get('output_format', 'text'),
            provider=item.get('provider', item['label']),
            protocol=item.get('protocol', 'CLI'),
            default_model=item.get('default_model', ''),
            config_files=tuple(item.get('config_files', ('settings.json', 'config.json', 'config.toml'))),
        )
        discovered[key] = spec
        existing_keys.add(key)
        try:
            existing_roots.add(str(data_root.resolve()).lower())
        except OSError:
            pass

    # 2. Declarative user manifests in agents.d/*.json (can add any custom local agent/CLI or override discovered ones).
    for mdir in (manifest_dirs if manifest_dirs is not None else _default_manifest_dirs(home)):
        if not mdir.is_dir():
            continue
        try:
            files = sorted(mdir.glob('*.json'))
        except OSError:
            continue
        for f in files:
            spec = _load_manifest_file(f, home, which)
            if spec is None:
                continue
            # Never silently clobber a built-in core agent key from a manifest.
            if spec.key in {
                'codex', 'claude', 'antigravity', 'qoder', 'codebuddy',
                'workbuddy', 'workbuddy-ai', 'pi', 'opencode', 'dsh',
                'zcode', 'trae-cn', 'ollama',
            }:
                continue
            discovered[spec.key] = spec
            existing_keys.add(spec.key)
            try:
                existing_roots.add(str(spec.data_root.resolve()).lower())
            except OSError:
                pass

    # 3. Safe heuristic scan of ~/.<name> session stores paired with an installed CLI on PATH.
    for spec in _scan_heuristic_home_agents(home, existing_keys, existing_roots, which):
        discovered[spec.key] = spec

    return discovered


# ----------------------------------------------------------- module-level cache
_LOCK = threading.RLock()
_DISCOVERED: dict[str, AgentSpec] = {}
_SCANNED = False


def refresh_registry(
    *,
    scan_host: bool = True,
    home: Path | None = None,
    local_app: Path | None = None,
    manifest_dirs: list[Path] | None = None,
    which: Callable[[str], str | None] = shutil.which,
) -> dict[str, AgentSpec]:
    global _DISCOVERED, _SCANNED
    found = discover_agents(
        scan_host=scan_host,
        home=home,
        local_app=local_app,
        manifest_dirs=manifest_dirs,
        which=which,
    )
    with _LOCK:
        _DISCOVERED = found
        _SCANNED = True
        return dict(_DISCOVERED)


def get_discovered() -> dict[str, AgentSpec]:
    with _LOCK:
        return dict(_DISCOVERED)


def get_spec(key: str) -> AgentSpec | None:
    if not key:
        return None
    with _LOCK:
        return _DISCOVERED.get(key)


def set_discovered_for_test(specs: dict[str, AgentSpec]) -> None:
    global _DISCOVERED, _SCANNED
    with _LOCK:
        _DISCOVERED = dict(specs)
        _SCANNED = True


def export_summary() -> list[dict[str, Any]]:
    with _LOCK:
        return [spec.to_summary() for spec in _DISCOVERED.values()]
