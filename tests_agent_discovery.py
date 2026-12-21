"""Tests for automatic local agent/CLI discovery, generic live parsing, and generic CLI execution."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import time

DEMO = Path(__file__).resolve().parent
if str(DEMO) not in sys.path:
    sys.path.insert(0, str(DEMO))
if str(DEMO / 'app') not in sys.path:
    sys.path.insert(0, str(DEMO / 'app'))

import agent_icons as AI
import agent_registry as AR
import bench_core as BC
import live_agents as LA
import presentation as PR
import probe_runner as PB


def test_discover_catalog_manifest_and_heuristic():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        home = root / 'home'
        local_app = root / 'localapp'
        bin_dir = root / 'bin'
        manifest_dir = root / 'agents.d'
        for d in (home, local_app, bin_dir, manifest_dir):
            d.mkdir(parents=True, exist_ok=True)

        # 1) Installed extended CLI (aider)
        aider_exe = bin_dir / 'aider.exe'
        aider_exe.write_bytes(b'exe')

        # 2) Installed catalog CLI (gemini)
        gemini_exe = bin_dir / 'gemini.cmd'
        gemini_exe.write_text('@echo 1.2.3\r\n', encoding='utf-8')

        # 3) Custom declarative manifest in agents.d
        custom_exe = bin_dir / 'my-bot.cmd'
        custom_exe.write_text('@echo my-bot 0.9.0\r\n', encoding='utf-8')
        (manifest_dir / 'my-bot.json').write_text(json.dumps({
            'key': 'my-bot',
            'label': 'My Local Bot',
            'executable': str(custom_exe),
            'data_root': str(home / '.my-bot'),
            'sessions_subdir': 'sessions',
            'run_args': ['--prompt', '{prompt}'],
            'output_format': 'text',
            'provider': 'LocalCustom',
            'default_model': 'local-qwen-32b',
        }), encoding='utf-8')

        # Disabled manifest must be ignored
        (manifest_dir / 'disabled-bot.json').write_text(json.dumps({
            'key': 'disabled-bot',
            'enabled': False,
            'executable': str(custom_exe),
        }), encoding='utf-8')

        # 4) Heuristic ~/.flux/sessions/s1.jsonl + flux on PATH
        flux_sessions = home / '.flux' / 'sessions'
        flux_sessions.mkdir(parents=True)
        (flux_sessions / 's1.jsonl').write_text('{"role":"user","content":"hi"}\n', encoding='utf-8')
        flux_exe = bin_dir / 'flux.exe'
        flux_exe.write_bytes(b'exe')

        # Noise directory (.git) must be ignored even if git is on PATH
        (home / '.git' / 'sessions').mkdir(parents=True)
        (home / '.git' / 'sessions' / 'a.jsonl').write_text('{}\n', encoding='utf-8')

        which_map = {
            'aider': str(aider_exe),
            'gemini': str(gemini_exe),
            'flux': str(flux_exe),
            'git': str(flux_exe),
        }
        found = AR.discover_agents(
            scan_host=True,
            home=home,
            local_app=local_app,
            manifest_dirs=[manifest_dir],
            which=lambda name: which_map.get(name),
            package_check=lambda _: False,
        )

        assert 'aider' in found and found['aider'].source == 'detected' and found['aider'].has_cli
        assert 'gemini' in found and found['gemini'].source == 'catalog' and found['gemini'].has_cli
        assert 'my-bot' in found and found['my-bot'].source == 'manifest' and found['my-bot'].label == 'My Local Bot'
        assert 'flux' in found and found['flux'].source == 'heuristic' and found['flux'].has_cli
        assert 'disabled-bot' not in found
        assert 'git' not in found
        # Uninstalled extended tools must not leak
        assert 'goose' not in found
        assert 'cline' not in found


def test_generic_live_session_parser_and_adapter_sync():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        sessions_dir = root / '.my-bot' / 'sessions'
        sessions_dir.mkdir(parents=True)
        journal = sessions_dir / 'sess-001.jsonl'
        lines = [
            {'type': 'user', 'role': 'user', 'content': 'Explain Python GIL', 'timestamp': 1700000001},
            {'type': 'tool_call', 'id': 'tc1', 'name': 'bash', 'arguments': {'cmd': 'python --version'}, 'timestamp': 1700000002},
            {'type': 'tool_result', 'call_id': 'tc1', 'status': 'success', 'output': 'Python 3.12', 'timestamp': 1700000003},
            {
                'type': 'assistant',
                'role': 'assistant',
                'model': 'custom-reasoner-v1',
                'content': 'The GIL serializes bytecode execution.',
                'usage': {'input_tokens': 120, 'output_tokens': 45, 'cache_read_input_tokens': 20},
                'timestamp': 1700000005,
            },
        ]
        journal.write_text('\n'.join(json.dumps(x) for x in lines) + '\n', encoding='utf-8')

        spec = AR.AgentSpec(
            key='my-bot',
            label='My Local Bot',
            kind='CLI',
            source='manifest',
            has_cli=True,
            data_root=root / '.my-bot',
            sessions_subdir='sessions',
            process_names=('my-bot.exe',),
            commands=('my-bot',),
        )
        adapter = LA.adapter_from_spec(spec)
        st = LA.SessionState(adapter, journal, 'demo-proj', 'sess-001')
        count = st.read_new()
        assert count == 4
        assert st.model == 'custom-reasoner-v1'
        assert st.prompts == 1
        assert st.input_tokens == 120
        assert st.output_tokens == 45
        assert st.cached_tokens == 20
        assert len(st.tools) == 1
        assert st.tools[0]['name'] == 'bash'
        assert st.tools[0]['status'] == 'success'

        svc = LA.LiveAgentService(adapters=LA.ADAPTERS)
        changed = svc.sync_adapters(LA.merged_adapters({'my-bot': spec}))
        assert changed is True
        assert any(a.key == 'my-bot' for a in svc.adapters)
        # Idempotent sync returns False
        assert svc.sync_adapters(LA.merged_adapters({'my-bot': spec})) is False


def test_bench_core_generic_snapshot_and_runner_execution():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        script = root / 'mock_cli.cmd'
        # Echoes the prompt argument back on stdout and returns version on --version
        script.write_text(
            '@echo off\r\n'
            'if "%~1"=="--version" (\r\n'
            '  echo mock-cli 2.3.4\r\n'
            '  exit /b 0\r\n'
            ')\r\n'
            'echo MOCK_REPLY:%~2\r\n',
            encoding='utf-8',
        )
        data_root = root / '.mock-cli'
        data_root.mkdir()
        (data_root / 'config.json').write_text(json.dumps({
            'model': 'mock-model-7b',
            'provider': 'MockProvider',
        }), encoding='utf-8')

        spec = AR.AgentSpec(
            key='mock-cli',
            label='Mock CLI',
            kind='CLI',
            source='manifest',
            cli_exe=script,
            has_cli=True,
            data_root=data_root,
            commands=('mock-cli',),
            run_args=('-p', '{prompt}'),
            output_format='text',
            provider='MockProvider',
            protocol='Generic CLI',
        )
        prev = AR.get_discovered()
        try:
            AR.set_discovered_for_test({'mock-cli': spec})
            assert BC.is_known_agent('mock-cli')
            assert 'mock-cli' in BC.all_agents()
            assert PR.agent_name('mock-cli') == 'Mock CLI'
            assert 'mock-cli' in PB.allowed_cli_agents()

            snap = BC.model_snapshot('mock-cli', with_hash=False)
            assert snap['installed'] is True
            assert snap['label'] == 'Mock CLI'
            assert snap['cli_version'] == 'mock-cli 2.3.4'
            assert snap['request_model'] == 'mock-model-7b'
            assert snap['provider'] == 'MockProvider'
            assert snap['adapter'] == 'declarative CLI manifest'

            # InstalledIcons includes extra discovered spec without breaking CATALOG rules
            icons = AI.InstalledIcons({}, extra_specs={'mock-cli': spec})
            assert 'mock-cli' in icons.entries
            assert icons.entries['mock-cli']['cli'] is True
            assert icons.read('mock-cli', 'auto') is None

            # End-to-end Runner execution with generic CLI (no opencode-go credential needed)
            store = BC.Store(home=root / 'bench_home', read_only=False)
            runner = BC.Runner(store)
            batch_id = runner.submit({
                'task_name': 'Generic CLI smoke',
                'prompt': 'hello-world',
                'agents': ['mock-cli'],
                'repeats': 1,
            })
            assert batch_id
            deadline = time.time() + 15
            while runner.active and time.time() < deadline:
                time.sleep(0.05)
            runs = store.list_snapshot()
            assert len(runs) == 1
            r = runs[0]
            assert r['status'] == 'completed', r
            assert r['exit_code'] == 0
            assert 'MOCK_REPLY:hello-world' in r['result_text']
        finally:
            AR.set_discovered_for_test(prev)


def test_claude_exe_path_distinguishes_desktop_from_cli():
    # Claude Desktop main app & its bundled claude-code sidecar under AppData\Roaming\Claude
    assert LA._classify_claude_channel([
        r'C:\TestProfiles\Example\AppData\Local\AnthropicClaude\app-1.0.0\claude.exe',
    ]) == ('desktop', 'Claude 桌面版', 'Desktop')
    assert LA._classify_claude_channel([
        r'C:\Program Files\WindowsApps\Claude_1.1.0_x64__pzs8sxrjxfjjc\app\Claude.exe',
        r'C:\TestProfiles\Example\AppData\Roaming\Claude\claude-code\2.1.0\claude.exe',
    ]) == ('desktop', 'Claude 桌面版', 'Desktop')
    # Any Electron desktop directory containing resources/app.asar
    with tempfile.TemporaryDirectory() as td:
        desk_dir = Path(td) / 'CustomClaude'
        (desk_dir / 'resources').mkdir(parents=True)
        (desk_dir / 'resources' / 'app.asar').write_bytes(b'asar')
        desk_exe = desk_dir / 'claude.exe'
        desk_exe.write_bytes(b'exe')
        assert LA._classify_claude_channel([str(desk_exe)]) == ('desktop', 'Claude 桌面版', 'Desktop')
    # Real standalone Claude Code CLI paths
    assert LA._classify_claude_channel([
        r'C:\TestProfiles\Example\.local\bin\claude.exe',
    ]) == ('cli', 'Claude CLI', 'CLI')
    assert LA._classify_claude_channel([
        r'C:\TestProfiles\Example\AppData\Roaming\npm\node_modules\@anthropic-ai\claude-code\bin\claude.exe',
    ]) == ('cli', 'Claude CLI', 'CLI')
    # Both running simultaneously
    assert LA._classify_claude_channel([
        r'C:\TestProfiles\Example\AppData\Roaming\Claude\claude-code\2.1.0\claude.exe',
        r'C:\TestProfiles\Example\.local\bin\claude.exe',
    ]) == ('both', 'Claude', 'Desktop + CLI')


def test_uninstall_registry_discovery_and_verified_cli_flags():
    import desktop_probe as DP

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        home = root / 'home'
        local_app = root / 'localapp'
        roaming = root / 'roaming'
        custom = root / 'custom-apps'
        for d in (home, local_app, roaming, custom):
            d.mkdir(parents=True, exist_ok=True)

        # Apps installed outside %LOCALAPPDATA%\Programs, discovered via Uninstall entries
        minimax_dir = custom / 'MiniMaxCode'
        minimax_dir.mkdir()
        minimax_exe = minimax_dir / 'MiniMax Code.exe'
        minimax_exe.write_bytes(b'exe')

        phanthy_dir = custom / 'PhanthyWork'
        phanthy_dir.mkdir()
        phanthy_exe = phanthy_dir / 'PhanthyWork.exe'
        phanthy_exe.write_bytes(b'exe')
        phanthy_cli = phanthy_dir / 'phanthy-codeo.exe'
        phanthy_cli.write_bytes(b'cli')

        yan_dir = custom / 'YanAgent'
        yan_dir.mkdir()
        yan_exe = yan_dir / 'Yan Agent.exe'
        yan_exe.write_bytes(b'exe')

        dsh_dir = custom / 'DSH Tauri'
        dsh_dir.mkdir()
        dsh_exe = dsh_dir / 'deepseek-harness-desktop.exe'
        dsh_exe.write_bytes(b'exe')

        kimi_cli = home / '.kimi-code' / 'bin' / 'kimi.exe'
        kimi_cli.parent.mkdir(parents=True)
        kimi_cli.write_bytes(b'cli')
        (home / '.kimi-code' / 'config.toml').write_text(
            'default_model = "kimi-code/kimi-for-coding"\n'
            '[models."kimi-code/kimi-for-coding"]\n'
            'max_context_size = 1048576\n'
            'default_effort = "max"\n',
            encoding='utf-8',
        )

        step_cli = home / '.stepcode' / 'bin' / 'step.exe'
        step_cli.parent.mkdir(parents=True)
        step_cli.write_bytes(b'cli')
        (home / '.stepcode' / 'config.toml').write_text(
            'defaultProvider = "step"\ndefaultModel = "step-5"\n',
            encoding='utf-8',
        )

        mcode_cmd = roaming / 'npm' / 'mcode.cmd'
        mcode_cmd.parent.mkdir(parents=True)
        mcode_cmd.write_text('@echo 0.8.8\r\n', encoding='utf-8')
        (home / '.minimax').mkdir(parents=True)
        (home / '.minimax' / 'config.yaml').write_text(
            'provider:\n  minimax:\n    models:\n      MiniMax-M3:\n        limit:\n          context: 512000\n          output: 128000\n',
            encoding='utf-8',
        )

        (home / '.phanthy-code').mkdir(parents=True)
        (home / '.phanthy-code' / 'settings.json').write_text(
            json.dumps({'lastUsedModel': {'providerId': None, 'modelId': 'phanthy/Phano-6.3a'}}),
            encoding='utf-8',
        )

        uninstall_entries = [
            {'DisplayName': 'MiniMax Code 3.1.24', 'UninstallString': f'"{minimax_dir / "Uninstall MiniMax Code.exe"}" /currentuser'},
            {'DisplayName': 'PhanthyWork', 'InstallLocation': f'"{phanthy_dir}"', 'DisplayIcon': f'"{phanthy_exe}"'},
            {'DisplayName': 'Yan Agent 2.0.0', 'DisplayIcon': f'{yan_exe},0'},
            {'DisplayName': 'DSH Tauri', 'InstallLocation': f'"{dsh_dir}"', 'DisplayIcon': f'"{dsh_exe}"'},
        ]

        found = AR.discover_agents(
            scan_host=True,
            home=home,
            local_app=local_app,
            roaming=roaming,
            manifest_dirs=[],
            which=lambda _: None,
            package_check=lambda _: False,
            uninstall_entries=uninstall_entries,
        )

        assert found['kimi'].has_cli and '--print' not in found['kimi'].run_args
        assert found['kimi'].data_root == home / '.kimi-code'
        assert found['step'].has_cli and found['step'].run_args == ('-p', '--mode', 'json', '--no-session', '{prompt}')
        assert found['step'].no_tools_args == ('-nt',)
        assert found['minimax'].has_desktop and found['minimax'].has_cli
        assert found['minimax'].desktop_exe == minimax_exe
        assert found['minimax'].run_args == ('exec', '{prompt}')
        assert found['phanthy'].has_desktop and found['phanthy'].has_cli
        assert found['phanthy'].cli_exe == phanthy_cli
        assert found['phanthy'].data_root == home / '.phanthy-code'
        assert found['phanthy'].run_args == ('run', '--format', 'json', '{prompt}')
        assert found['yan-agent'].has_desktop and found['yan-agent'].desktop_exe == yan_exe
        assert found['dsh-tauri'].has_desktop and found['dsh-tauri'].desktop_exe == dsh_exe

        prev = AR.get_discovered()
        try:
            AR.set_discovered_for_test(found)
            # Dynamic desktop harvest client list includes discovered desktop agents
            dclients = {c['key'] for c in DP.desktop_clients()}
            assert {'minimax', 'phanthy', 'yan-agent', 'dsh-tauri', 'generic'} <= dclients
            # Config parsing reads Kimi TOML, Step TOML, MiniMax YAML, Phanthy JSON
            ksnap = BC.model_snapshot('kimi', with_hash=False)
            assert ksnap['request_model'] == 'kimi-code/kimi-for-coding'
            assert ksnap['context_window'] == 1048576
            ssnap = BC.model_snapshot('step', with_hash=False)
            assert ssnap['request_model'] == 'step-5'
            assert ssnap['provider'] == 'step'
            msnap = BC.model_snapshot('minimax', with_hash=False)
            assert msnap['request_model'] == 'MiniMax-M3'
            assert msnap['context_window'] == 512000
            psnap = BC.model_snapshot('phanthy', with_hash=False)
            assert psnap['request_model'] == 'phanthy/Phano-6.3a'
            # probe_runner accepts & resolves dynamic CLI agents via spec.run_args
            mock_cli = root / 'mock_sub.cmd'
            mock_cli.write_text('@echo off\r\necho SUB:%~1:%~2:%~3\r\n', encoding='utf-8')
            custom_spec = AR.AgentSpec(
                key='custom-sub',
                label='Custom Sub',
                kind='CLI',
                source='manifest',
                cli_exe=mock_cli,
                has_cli=True,
                data_root=root / '.custom-sub',
                run_args=('exec', '{prompt}'),
                no_tools_args=('--no-tools',),
                output_format='text',
            )
            AR.set_discovered_for_test({'custom-sub': custom_spec})
            assert 'custom-sub' in PB.allowed_cli_agents()
            assert PB._resolve_cli_exe('custom-sub') == str(mock_cli)
            res = PB._cli_call(cli_agent='custom-sub', model='', prompt='hi-probe', timeout=10)
            assert 'SUB:exec:hi-probe:--no-tools' in res['text']
        finally:
            AR.set_discovered_for_test(prev)


if __name__ == '__main__':
    test_discover_catalog_manifest_and_heuristic()
    test_generic_live_session_parser_and_adapter_sync()
    test_bench_core_generic_snapshot_and_runner_execution()
    test_claude_exe_path_distinguishes_desktop_from_cli()
    test_uninstall_registry_discovery_and_verified_cli_flags()
    print('ALL AGENT DISCOVERY TESTS PASSED')
