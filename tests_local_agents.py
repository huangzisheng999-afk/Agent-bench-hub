"""Local Agent auto-discovery: installed Agents attach, missing ones are skipped."""
import os
from pathlib import Path
import stat
import subprocess
import time

import pytest

import bench_core as BC
import live_agents as LA
import offline_fixtures as fx
from backend_server import BenchBackendState


def _offline_process_facts(adapters):
    return {
        adapter.key: {'running': False, 'pids': [], 'main_pid': None, 'exe': None,
                      'started_at': None, 'session_ids': set()}
        for adapter in adapters
    }


class _StubLiveService:
    def __init__(self, on_refresh=None):
        base = fx.live_fixture()
        sources = [s for s in base['sources'] if s['key'] in ('codex', 'claude')]
        self._snap = {
            **base,
            'sources': sources,
            'agents': [],
            'events': [],
            'totals': {
                'sources': len(sources), 'running': 0, 'agents': 0,
                'live_agents': 0, 'tool_calls': 0, 'output_tokens': 0,
            },
        }

    def start(self):
        pass

    def stop(self):
        pass

    def refresh_once(self):
        pass

    def snapshot(self):
        return self._snap

    def tool_calls(self, *args, **kwargs):
        return []


def _wait_models_refresh(state, timeout=5.0):
    deadline = time.time() + timeout
    while (state._models_refresh_inflight or state._loading_agents) and time.time() < deadline:
        time.sleep(0.02)


def test_agent_installed_uses_executable_cli_or_local_data(tmp_path, monkeypatch):
    exe = tmp_path / 'codex.exe'
    exe.write_text('')
    claude_home = tmp_path / 'claude-home'
    claude_home.mkdir()
    missing_home = tmp_path / 'missing-home'
    missing_exe = tmp_path / 'missing.exe'

    monkeypatch.setattr(BC, 'which_cli', lambda agent: None)
    assert BC.agent_installed('codex', program=exe, home=missing_home)
    assert BC.cli_available('codex', program=exe)
    # An empty directory alone is not local data.
    assert not BC.agent_installed('claude', program=missing_exe, home=claude_home)
    (claude_home / 'settings.json').write_text('{}')
    assert BC.agent_installed('claude', program=missing_exe, home=claude_home)
    # Local data attaches the Agent, but does not provide a CLI executable.
    assert not BC.cli_available('claude', program=missing_exe)
    assert not BC.agent_installed('zcode', program=missing_exe, home=missing_home)

    monkeypatch.setattr(
        BC, 'which_cli',
        lambda agent: str(tmp_path / 'qodercli.cmd') if agent == 'qoder' else None)
    assert BC.agent_installed('qoder', program=missing_exe, home=missing_home)


def test_root_env_overrides_data_dir_without_hiding_cli(tmp_path, monkeypatch):
    # Isolated fake environment: no real machine CLI or data is consulted.
    monkeypatch.setattr(
        BC, 'paths',
        lambda agent: (tmp_path / f'{agent}.exe', tmp_path / f'home-{agent}'))
    monkeypatch.setattr(BC, 'which_cli', lambda agent: None)

    env_root = tmp_path / 'env-root'
    monkeypatch.setenv('AGENT_BENCH_QODER_ROOT', str(env_root))
    assert not BC.agent_installed('qoder')
    env_root.mkdir()
    assert not BC.agent_installed('qoder')
    (env_root / 'state.json').write_text('{}')
    assert BC.agent_installed('qoder')

    # ROOT only replaces the data directory; an existing PATH CLI still counts.
    empty_root = tmp_path / 'empty-root'
    empty_root.mkdir()
    monkeypatch.setenv('AGENT_BENCH_QODER_ROOT', str(empty_root))
    cli_shim = tmp_path / 'qodercli.cmd'
    cli_shim.write_text('@echo off\n')
    monkeypatch.setattr(
        BC, 'which_cli',
        lambda agent: str(cli_shim) if agent == 'qoder' else None)
    assert BC.agent_installed('qoder')
    adapter = LA.Adapter('qoder', 'Qoder', ('Qoder.exe',), '.qoder')
    assert adapter.is_installed()
    assert LA.discover_adapters([adapter]) == (adapter,)

    # ... and an explicit program resolved by paths also counts.
    program = tmp_path / 'qoder.exe'
    program.write_text('')
    monkeypatch.setattr(BC, 'which_cli', lambda agent: None)
    monkeypatch.setattr(
        BC, 'paths',
        lambda agent: (program, tmp_path / f'home-{agent}'))
    assert BC.agent_installed('qoder')
    assert adapter.is_installed()


def test_empty_leftover_directories_are_not_installed(tmp_path, monkeypatch):
    monkeypatch.setattr(BC, 'which_cli', lambda agent: None)
    monkeypatch.setattr(
        BC, 'paths',
        lambda agent: (tmp_path / f'{agent}.exe', tmp_path / f'home-{agent}'))
    home = tmp_path / 'home-codex'
    (home / 'sessions').mkdir(parents=True)
    assert not BC.has_local_data(home)
    assert not BC.agent_installed('codex')
    (home / 'sessions' / 'state.txt').write_text('x')
    assert BC.has_local_data(home)
    assert BC.agent_installed('codex')

    empty_root = tmp_path / 'empty-adapter'
    (empty_root / 'projects').mkdir(parents=True)
    adapter = LA.Adapter('alpha', 'Alpha', ('alpha.exe',), '.alpha', root=empty_root)
    assert not LA.adapter_installed(adapter)
    assert LA.discover_adapters([adapter]) == ()

    env_root = tmp_path / 'env-empty'
    (env_root / 'nested').mkdir(parents=True)
    monkeypatch.setenv('AGENT_BENCH_QODER_ROOT', str(env_root))
    qoder_adapter = LA.Adapter('qoder', 'Qoder', ('Qoder.exe',), '.qoder')
    assert not LA.adapter_installed(qoder_adapter)
    (env_root / 'nested' / 'settings.json').write_text('{}')
    assert LA.adapter_installed(qoder_adapter)


class _FakeStat:
    def __init__(self, mode, reparse=False):
        self.st_mode = mode
        self.st_file_attributes = 0x400 if reparse else 0


class _FakeDirEntry:
    def __init__(self, path, *, kind='dir', reparse=False):
        self.path = str(path)
        self._kind = kind
        self._reparse = reparse

    def stat(self, follow_symlinks=True):
        mode = stat.S_IFDIR if self._kind == 'dir' else stat.S_IFREG
        return _FakeStat(mode, self._reparse)

    def is_file(self, follow_symlinks=True):
        return self._kind == 'file' and (follow_symlinks or not self._reparse)

    def is_dir(self, follow_symlinks=True):
        return self._kind == 'dir' and (follow_symlinks or not self._reparse)

    def is_symlink(self):
        return self._reparse


class _FakeScandir:
    def __init__(self, entries):
        self._entries = entries

    def __enter__(self):
        return iter(self._entries)

    def __exit__(self, *exc_info):
        return False


def test_many_empty_directories_exceeding_scan_limit_are_not_installed(tmp_path, monkeypatch):
    root = tmp_path / 'directory-only-tree'
    root.mkdir()
    root_text = str(root)
    many_dirs = [_FakeDirEntry(root / f'v{index:05d}') for index in range(20005)]

    def fake_scandir(path, *args, **kwargs):
        text = str(path)
        if text == root_text:
            entries = list(many_dirs)
            real_dir = root / 'd00000'
            if real_dir.exists():
                entries.append(_FakeDirEntry(real_dir))
            return _FakeScandir(entries)
        if text.startswith(root_text + os.sep + 'v'):
            return _FakeScandir([])
        return real_scandir(path, *args, **kwargs)

    real_scandir = BC.os.scandir
    monkeypatch.setattr(BC.os, 'scandir', fake_scandir)
    assert not BC.has_local_data(root)

    monkeypatch.setattr(BC, 'which_cli', lambda agent: None)
    monkeypatch.setattr(
        BC, 'paths',
        lambda agent: (tmp_path / f'{agent}.exe', root))
    assert not BC.agent_installed('codex')
    adapter = LA.Adapter('alpha', 'Alpha', ('alpha.exe',), '.alpha', root=root)
    assert not LA.adapter_installed(adapter)
    assert LA.discover_adapters([adapter]) == ()
    assert BC.installed_agents(['codex']) == []

    # Only a real file inside the tree turns it into valid local data.
    (root / 'd00000').mkdir()
    (root / 'd00000' / 'state.json').write_text('{}')
    assert BC.has_local_data(root)
    assert BC.agent_installed('codex')
    assert LA.adapter_installed(adapter)
    assert BC.installed_agents(['codex']) == ['codex']


def test_internal_reparse_points_do_not_count_external_files(tmp_path, monkeypatch):
    root = tmp_path / 'root'
    root.mkdir()
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'external.json').write_text('{}')
    root_text = str(root)
    entries = [
        _FakeDirEntry(outside, kind='dir', reparse=True),
        _FakeDirEntry(outside / 'external.json', kind='file', reparse=True),
    ]
    real_scandir = BC.os.scandir

    def fake_scandir(path, *args, **kwargs):
        if str(path) == root_text:
            return _FakeScandir(entries)
        return real_scandir(path, *args, **kwargs)

    monkeypatch.setattr(BC.os, 'scandir', fake_scandir)
    monkeypatch.setattr(BC, 'which_cli', lambda agent: None)
    assert not BC.has_local_data(root)
    assert not BC.agent_installed('codex', program=tmp_path / 'missing.exe', home=root)
    adapter = LA.Adapter('alpha', 'Alpha', ('alpha.exe',), '.alpha', root=root)
    assert not LA.adapter_installed(adapter)


def _create_dir_link(link, target):
    try:
        os.symlink(target, link, target_is_directory=True)
        return True
    except (OSError, NotImplementedError):
        pass
    if os.name == 'nt':
        try:
            result = subprocess.run(
                ['cmd', '/c', 'mklink', '/J', str(link), str(target)],
                capture_output=True, timeout=15)
            return result.returncode == 0 and link.exists()
        except Exception:
            return False
    return False


def _remove_dir_link(link):
    try:
        if link.is_symlink() or (hasattr(os.path, 'isjunction') and os.path.isjunction(link)):
            os.rmdir(link)
    except OSError:
        try:
            os.unlink(link)
        except OSError:
            pass


def test_root_may_be_link_but_inner_reparse_points_are_not_followed(tmp_path, monkeypatch):
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'external.json').write_text('{}')
    root = tmp_path / 'data-root'
    root.mkdir()
    inner_link = root / 'linked-outside'
    if not _create_dir_link(inner_link, outside):
        pytest.skip('directory links are not available')
    try:
        monkeypatch.setattr(BC, 'which_cli', lambda agent: None)
        monkeypatch.setattr(BC, 'paths',
                            lambda agent: (tmp_path / f'{agent}.exe', tmp_path / f'home-{agent}'))
        assert not BC.has_local_data(root)
        assert not BC.agent_installed('codex', program=tmp_path / 'missing.exe', home=root)
        adapter = LA.Adapter('alpha', 'Alpha', ('alpha.exe',), '.alpha', root=root)
        assert not LA.adapter_installed(adapter)

        # Real files in a normal nested directory count.
        nested = root / 'sessions'
        nested.mkdir()
        (nested / 'real.jsonl').write_text('{}\n')
        assert BC.has_local_data(root)
        assert BC.agent_installed('codex', program=tmp_path / 'missing.exe', home=root)
        assert LA.adapter_installed(adapter)
        (nested / 'real.jsonl').unlink()
        assert not BC.has_local_data(root)

        # The explicitly selected root itself may be a link/junction.
        root_link = tmp_path / 'root-link'
        if not _create_dir_link(root_link, outside):
            pytest.skip('directory links are not available')
        try:
            assert BC.has_local_data(root_link)
            assert BC.agent_installed('codex', program=tmp_path / 'missing.exe', home=root_link)
            linked_adapter = LA.Adapter('alpha', 'Alpha', ('alpha.exe',), '.alpha', root=root_link)
            assert LA.adapter_installed(linked_adapter)
        finally:
            _remove_dir_link(root_link)
    finally:
        _remove_dir_link(inner_link)


def test_installed_agents_filters_missing_locally(tmp_path, monkeypatch):
    monkeypatch.setattr(BC, 'which_cli', lambda agent: None)
    monkeypatch.setattr(
        BC, 'paths',
        lambda agent: (tmp_path / f'{agent}.exe', tmp_path / f'home-{agent}'))
    (tmp_path / 'codex.exe').write_text('')
    (tmp_path / 'home-claude').mkdir()
    (tmp_path / 'home-claude' / 'settings.json').write_text('{}')
    assert BC.installed_agents(['codex', 'claude', 'zcode']) == ['codex', 'claude']


def test_paths_resolves_cli_shims_on_path(tmp_path, monkeypatch):
    qoder_shim = tmp_path / 'qodercli.cmd'
    qoder_shim.write_text('@echo off\n')
    pi_shim = tmp_path / 'pi.cmd'
    pi_shim.write_text('@echo off\n')

    def fake_which(name):
        return {'qodercli': str(qoder_shim), 'qoder': str(qoder_shim),
                'pi': str(pi_shim)}.get(name)

    monkeypatch.setattr(BC.shutil, 'which', fake_which)
    monkeypatch.setattr(BC, 'QODER_EXE', tmp_path / 'missing' / 'Qoder.exe')
    monkeypatch.setattr(BC, 'USER_HOME', tmp_path / 'user')
    monkeypatch.setattr(BC, 'pi_program',
                        lambda: tmp_path / 'missing' / 'Pi Agent Desktop.exe')

    program, home = BC.paths('qoder')
    assert Path(program) == qoder_shim
    assert home == tmp_path / 'user' / '.qoder'

    program, home = BC.paths('pi')
    assert Path(program) == pi_shim
    assert home == tmp_path / 'user' / '.pi' / 'agent'


def test_discover_adapters_skips_missing_agents(tmp_path, monkeypatch):
    present_root = tmp_path / 'alpha'
    present_root.mkdir()
    present = LA.Adapter('alpha', 'Alpha', ('alpha.exe',), '.alpha', root=present_root)
    missing = LA.Adapter('beta', 'Beta', ('beta.exe',), '.beta',
                         root=tmp_path / 'beta-missing')
    assert not LA.adapter_installed(present)  # empty root is a leftover, not data
    (present_root / 'projects').mkdir()
    (present_root / 'projects' / 'demo.jsonl').write_text('', encoding='utf-8')
    assert LA.adapter_installed(present)
    assert not LA.adapter_installed(missing)
    assert LA.discover_adapters([present, missing]) == (present,)

    env_root = tmp_path / 'qoder-root'
    monkeypatch.setenv('AGENT_BENCH_QODER_ROOT', str(env_root))
    monkeypatch.setattr(BC, 'which_cli', lambda agent: None)
    monkeypatch.setattr(
        BC, 'paths',
        lambda agent: (tmp_path / f'{agent}.exe', tmp_path / f'home-{agent}'))
    adapter = LA.Adapter('qoder', 'Qoder', ('Qoder.exe',), '.qoder')
    assert not LA.adapter_installed(adapter)
    env_root.mkdir()
    assert not LA.adapter_installed(adapter)
    (env_root / 'settings.json').write_text('{}')
    assert LA.adapter_installed(adapter)

    # ROOT does not hide a PATH CLI even when the overridden data dir is empty.
    empty_root = tmp_path / 'qoder-empty'
    empty_root.mkdir()
    monkeypatch.setenv('AGENT_BENCH_QODER_ROOT', str(empty_root))
    monkeypatch.setattr(
        BC, 'which_cli',
        lambda agent: str(tmp_path / 'qodercli.cmd') if agent == 'qoder' else None)
    assert LA.adapter_installed(adapter)
    assert adapter.is_installed()


def test_live_service_only_integrates_installed_adapters(tmp_path, monkeypatch):
    alpha_root = tmp_path / 'alpha'
    session_dir = alpha_root / 'projects' / 'demo'
    session_dir.mkdir(parents=True)
    (session_dir / 'sess-1.jsonl').write_text('', encoding='utf-8')
    present = LA.Adapter('alpha', 'Alpha', ('alpha.exe',), '.alpha', root=alpha_root)
    missing = LA.Adapter('beta', 'Beta', ('beta.exe',), '.beta',
                         root=tmp_path / 'beta-missing')
    monkeypatch.setattr(LA, 'ADAPTERS', (present, missing))
    monkeypatch.setattr(LA, 'discover_processes', _offline_process_facts)

    service = LA.LiveAgentService(interval=0.05, discovery_interval=60.0)
    assert service.adapters == (present,)
    service.refresh_once()
    snap = service.snapshot()
    assert [src['key'] for src in snap['sources']] == ['alpha']
    assert snap['totals']['sources'] == 1
    assert {item['agent'] for item in snap['agents']} == {'alpha'}

    # A directory-only leftover still skips the Agent.
    beta_root = tmp_path / 'beta-missing'
    (beta_root / 'projects').mkdir(parents=True)
    service._last_discovery = 0.0
    service.refresh_once()
    snap = service.snapshot()
    assert [src['key'] for src in snap['sources']] == ['alpha']
    assert service.adapters == (present,)

    # Once real local data lands, the Agent is picked up on the next discovery pass.
    (beta_root / 'projects' / 'sess-2.jsonl').write_text('', encoding='utf-8')
    service._last_discovery = 0.0
    service.refresh_once()
    snap = service.snapshot()
    assert [src['key'] for src in snap['sources']] == ['alpha', 'beta']
    assert service.adapters == (present, missing)


def test_backend_attaches_only_discovered_agents_in_live_mode(monkeypatch):
    monkeypatch.setattr(LA, 'LiveAgentService', _StubLiveService)
    calls = []

    def fake_model_snapshot(agent, with_hash=False):
        calls.append(agent)
        return {'agent': agent, 'installed': True}

    monkeypatch.setattr(BC, 'model_snapshot', fake_model_snapshot)
    state = BenchBackendState(use_live_host=True, auto_weather=False, allow_geo_sync=False)
    try:
        state.trigger_models_refresh()
        _wait_models_refresh(state)
        assert sorted(calls) == ['claude', 'codex']
        assert sorted(state.models) == ['claude', 'codex']

        # A single-agent refresh for an undiscovered Agent is rejected.
        calls.clear()
        blocked = state.trigger_models_refresh(agent='pi')
        assert blocked['coalesced'] is True
        time.sleep(0.05)
        assert calls == []
        assert 'pi' not in state.models
        assert 'pi' not in state._loading_agents

        models = state.build_models_payload()
        assert [card['agent'] for card in models['cards']] == ['codex', 'claude']
        assert models['counts']['all'] == 2
        assert models['skipped'] == len(BC.AGENTS) - 2
        assert all(card['installed'] for card in models['cards'])
        assert f'跳过 {len(BC.AGENTS) - 2} 个未安装项' in models['summary']

        monitor = state.build_monitor_payload()
        assert [src['key'] for src in monitor['sources']] == ['auto', 'codex', 'claude']

        scope_keys = [opt['key'] for opt in state.build_agent_monitor_payload()['scopeOptions']]
        assert 'agent:codex' in scope_keys and 'agent:claude' in scope_keys
        assert 'agent:pi' not in scope_keys and 'agent:qoder' not in scope_keys
        assert scope_keys.count('desktop:all') == 1
        assert 'desktop:codex' in scope_keys and 'desktop:pi' not in scope_keys

        fingerprint = state.build_fingerprint_payload()
        assert [opt['key'] for opt in fingerprint['cliOptions']] == ['codex', 'claude']
        assert all(opt['installed'] for opt in fingerprint['cliOptions'])
        harvest_keys = [c['key'] for c in fingerprint['desktopHarvest']['clients']]
        assert harvest_keys == ['codex', 'generic']
    finally:
        state.stop()


def test_backend_marks_cli_probes_unavailable_without_executable(monkeypatch):
    import probe_runner as PB

    monkeypatch.setattr(LA, 'LiveAgentService', _StubLiveService)
    monkeypatch.setattr(
        BC, 'model_snapshot',
        lambda agent, with_hash=False: {'agent': agent, 'installed': False})
    monkeypatch.setattr(BC, 'cli_available', lambda agent, **kwargs: False)
    monkeypatch.setattr(PB, '_resolve_cli_exe', lambda key: None)
    state = BenchBackendState(use_live_host=True, auto_weather=False, allow_geo_sync=False)
    try:
        state.trigger_models_refresh()
        _wait_models_refresh(state)
        # Attached from valid local data, but no CLI executable is available.
        monitor = state.build_monitor_payload()
        assert [src['key'] for src in monitor['sources']] == ['auto', 'codex', 'claude']
        models = state.build_models_payload()
        assert [card['agent'] for card in models['cards']] == ['codex', 'claude']
        assert all(card['installed'] is False for card in models['cards'])

        fingerprint = state.build_fingerprint_payload()
        assert [opt['key'] for opt in fingerprint['cliOptions']] == ['codex', 'claude']
        assert all(opt['installed'] is False for opt in fingerprint['cliOptions'])
    finally:
        state.stop()


def test_backend_with_no_detected_agents_clears_models_inflight(monkeypatch):
    class EmptyLiveService(_StubLiveService):
        def __init__(self, on_refresh=None):
            super().__init__(on_refresh)
            self._snap = {**self._snap, 'sources': [], 'agents': [], 'events': []}

    monkeypatch.setattr(LA, 'LiveAgentService', EmptyLiveService)
    state = BenchBackendState(use_live_host=True, auto_weather=False, allow_geo_sync=False)
    sent = []
    state.broadcast = sent.append
    try:
        assert state.build_models_payload()['inflight'] is True
        result = state.trigger_models_refresh(initial=True)
        assert result['coalesced'] is True
        models = state.build_models_payload()
        assert models['inflight'] is False
        assert models['cards'] == []
        assert models['skipped'] == len(BC.AGENTS)
        assert sent and sent[-1]['type'] == 'models'
        assert sent[-1]['models']['inflight'] is False
    finally:
        state.stop()
