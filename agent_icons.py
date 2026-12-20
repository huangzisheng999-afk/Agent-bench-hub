"""Curated product marks; installation signals never come from the artwork itself."""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
from pathlib import Path
import shutil
from functools import lru_cache

LIBRARY = Path(__file__).resolve().parent/'app/assets/agent-icons'
CATALOG = json.loads((LIBRARY/'catalog.json').read_text('utf8'))
PACKAGES = {'codex': 'OpenAI.Codex_2p2nqsd0c76g0', 'claude': 'Claude_pzs8sxrjxfjjc'}


def packaged(family):
    if os.name != 'nt':
        return False
    try:
        count, length = ctypes.c_uint(), ctypes.c_uint()
        status = ctypes.windll.kernel32.GetPackagesByPackageFamily(
            family, ctypes.byref(count), None, ctypes.byref(length), None)
        return status in (0, 122) and count.value > 0
    except (AttributeError, OSError):
        return False


def locations(core):
    local = Path(os.environ.get('LOCALAPPDATA') or Path.home()/'AppData/Local')
    programs = local/'Programs'
    home = Path.home()
    desktop = {
        'codex': [programs/'Codex/Codex.exe', programs/'OpenAI/Codex/Codex.exe'],
        'claude': [local/'AnthropicClaude/claude.exe', programs/'Claude/Claude.exe'],
        'antigravity': [programs/'antigravity/Antigravity.exe'],
        'qoder': [core.QODER_EXE, programs/'Qoder/Qoder.exe'],
        'codebuddy': [programs/'CodeBuddy/CodeBuddy.exe',programs/'CodeBuddy CN/CodeBuddy CN.exe'],
        'workbuddy': [core.WORKBUDDY_EXE,programs/'WorkBuddy/WorkBuddy.exe'],
        'workbuddy-ai': [core.WORKBUDDY_AI_EXE,programs/'WorkBuddyAI/WorkBuddyAI.exe'],
        'pi': [core.pi_program(),programs/'Pi Agent Desktop/Pi Agent Desktop.exe'],
        'opencode': [programs/'ai.opencode.desktop/OpenCode.exe'],
        'dsh': [core.DSH_EXE,programs/'DSH Desktop/DSH Desktop.exe'],
        'zcode': [core.ZCODE_EXE,programs/'ZCode/ZCode.exe'],
        'trae-cn': [programs/'Trae CN/Trae CN.exe'],
        'ollama': [programs/'Ollama/ollama app.exe'],
        'kimi': [programs/'Kimi Code/Kimi Code.exe'],
        'gemini': [local/'Google/Gemini/Gemini.exe'],
        'cursor': [programs/'cursor/Cursor.exe'],
        'step': [programs/'StepCode/StepCode.exe'],
        'minimax': [programs/'MiniMax Code/MiniMax Code.exe', Path(os.environ.get('AGENT_BENCH_MINIMAX_EXE') or programs/'MiniMaxCode/MiniMax Code.exe')],
        'phanthy': [programs/'PhanthyWork/PhanthyWork.exe',Path(os.environ.get('AGENT_BENCH_PHANTHY_EXE') or Path(os.getenv('ProgramFiles') or programs)/'PhanthyWork/PhanthyWork.exe')],
    }
    # Do not use bench_core.paths(key) as a CLI check: for many keys it
    # returns a desktop GUI executable even when no command is installed.
    cli = {
        'codex':[programs/'OpenAI/Codex/bin/codex.exe'],
        'claude':[home/'.local/bin/claude.exe',home/'AppData/Roaming/npm/node_modules/@anthropic-ai/claude-code/bin/claude.exe'],
        'codebuddy':[local/'codebuddy/bin/codebuddy.exe'],
        'antigravity':[local/'agy/bin/agy.exe'],
        'opencode':[programs/'ai.opencode.desktop/resources/opencode-cli.exe',home/'.opencode/bin/opencode.exe'],
        'trae-cn':[programs/'TraeCLI/bin/traecli.cmd'],
        'ollama':[programs/'Ollama/ollama.exe'],
        'dsh':[local/'deepseek-harness/bin/dsh.cmd'],
        'zcode':[p.parent/'resources/glm/zcode.cjs' for p in desktop['zcode']],
        'kimi':[home/'.kimi-code/bin/kimi.exe'],
        'step':[home/'.stepcode/bin/step.exe'],
    }
    return desktop,cli


def detect(core):
    desks, commands = locations(core)
    return scan(desks, commands, shutil.which, packaged)


def scan(desks, commands, which, package):
    """Installation-only file checks. Never run a client or inspect its data."""
    result = {}
    for key, meta in CATALOG.items():
        roots = desks.get(key, ())
        installed = any(p.is_file() for p in roots)
        if not installed and key in PACKAGES:
            installed = package(PACKAGES[key])
        candidates = list(commands.get(key, ()))
        for name in meta['commands']:
            found = which(name)
            if found:
                candidates.append(Path(found))
        cli = any(p.is_file() and p not in roots for p in candidates)
        if installed:  # Recognize the CLI actually bundled with an installed client.
            for exe in roots:
                if cli or not exe.is_file():
                    continue
                if key in ('workbuddy','workbuddy-ai'):
                    cli = any(p.is_file() for p in exe.parent.glob(
                        'versions/*/resources/app.asar.unpacked/cli/bin/codebuddy'))
                elif key == 'opencode':
                    cli = (exe.parent/'resources/opencode-cli.exe').is_file()
        if installed or cli:
            result[key] = (installed,cli)
    return result


def synthetic(models):
    """Capture fixtures are independent of the developer's installed products."""
    return {key: ('desktop' in m.get('kind','').lower(), 'cli' in m.get('kind','').lower())
            for key,m in models.items() if key in CATALOG and m.get('installed')}


@lru_cache(maxsize=64)
def asset(key, channel):
    if key not in CATALOG or channel not in ('desktop','cli'):
        return None
    spec = CATALOG[key][channel]
    if spec.get('fallback')=='desktop':
        spec=CATALOG[key]['desktop']
    try:
        raw=(LIBRARY/spec['file']).read_bytes()
    except OSError:
        return None
    if hashlib.sha256(raw).hexdigest()!=spec['sha256']:
        return None
    return raw


class InstalledIcons:
    def __init__(self, detected, extra_specs=None):
        self.entries={}
        self._extra_paths={}
        for key,(desktop,cli) in detected.items():
            if key not in CATALOG or not (desktop or cli):
                continue
            meta=CATALOG[key]
            self.entries[key]=dict(desktop=desktop,cli=cli,label=meta['label'],
                aliases=meta['aliases'],distinct='file' in meta['cli'],
                desktopLogo=desktop and bool(asset(key,'desktop')),
                cliLogo=cli and bool(asset(key,'cli')))
        for key,spec in (extra_specs or {}).items():
            if key in self.entries or not getattr(spec, 'installed', False):
                continue
            desk_exe=getattr(spec, 'desktop_exe', None)
            cli_exe=getattr(spec, 'cli_exe', None)
            has_desk=bool(getattr(spec, 'has_desktop', False))
            has_cli=bool(getattr(spec, 'has_cli', False))
            logo_exe=desk_exe if (desk_exe and desk_exe.is_file()) else (cli_exe if (cli_exe and cli_exe.is_file()) else None)
            if logo_exe is not None:
                self._extra_paths[key]=logo_exe
            has_logo=False
            if key in CATALOG:
                has_desk_logo=has_desk and bool(asset(key,'desktop'))
                has_cli_logo=has_cli and bool(asset(key,'cli'))
            else:
                has_desk_logo=False
                has_cli_logo=False
            self.entries[key]=dict(
                desktop=has_desk,
                cli=has_cli,
                label=getattr(spec, 'label', key),
                aliases=list(getattr(spec, 'aliases', ())),
                distinct=False,
                desktopLogo=has_desk_logo or has_logo,
                cliLogo=has_cli_logo or has_logo,
            )

    def read(self,key,channel='auto'):
        item=self.entries.get(key)
        if not item:
            return None
        if channel=='auto':
            channel='desktop' if item['desktopLogo'] else 'cli'
        if channel not in ('desktop','cli') or not item[channel+'Logo']:
            return None
        return asset(key,channel)
