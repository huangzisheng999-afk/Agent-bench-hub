# Agent Bench

A local, Chinese-language dashboard for coding agents and a workbench for comparing model behavior across APIs. Monitor generation speed, context, cache and tools; replay synthetic sessions or run probes against an endpoint you choose.

[中文 / Bilingual README](README.md) · [Privacy and reporting](SECURITY.md) · [Contributing](CONTRIBUTING.md) · [Discord](https://discord.gg/BXmZNY89D) · QQ Group `191095524`

![Monitor with synthetic data](docs/monitor.png)

## Community

- **QQ Group**: `191095524`
- **Discord**: <https://discord.gg/BXmZNY89D>
- **Issues & PRs**: Please read [SECURITY.md](SECURITY.md) and [CONTRIBUTING.md](CONTRIBUTING.md) before posting (never upload API keys, private session logs, or local databases).

## Download installer

- **Windows installer**: download `AgentBench-Setup-<version>-win-x64.exe` from [GitHub Releases](https://github.com/huangzisheng999-afk/Agent-bench-hub/releases/latest). The same release provides a portable ZIP and `SHA256SUMS.txt`.
- **Unified snowy release (1.1.1)**: starting with `1.1.1`, `AgentBench-Setup-1.1.1-win-x64.exe` and `AgentBench-1.1.1-win-x64.zip` include the latest snowy UI and offline-first runtime directly from the repository root. The same Release also includes `AgentBench-1.1.1-snowy-runtime.zip` and `AgentBench-1.1.1-snowy-source.zip` (see [SNOWY_DEMO.md](SNOWY_DEMO.md)).
- Double-click the installer to install per-user (default `%LOCALAPPDATA%\Programs\AgentBench`). It creates a Python virtual environment, installs dependencies, and adds an **Agent Bench** desktop shortcut so the app can be launched without a terminal.
- Installation requires Windows 10/11 x64, 64-bit Python 3.14, and the WebView2 Runtime. Before writing, the installer checks the destination and every ancestor: symbolic links, junctions, or other reparse points are rejected, as is an existing regular file target. Any non-empty directory is treated as existing user data: its `install-manifest.json`, `.venv`, or other files are never probed, trusted, modified, or executed. Instead, installation is safely isolated to a unique sibling directory `<requested>-isolated-<timestamp>`, leaving the original directory byte-for-byte unchanged and pointing the desktop shortcut at the new directory. Only an absent path or an empty directory receives an in-place fresh install; `.venv` is always created and verified as 64-bit Python 3.14. The installer probes only trusted standard Python 3.14 installation locations and never executes interpreters from PATH, the `py` launcher, arbitrary `--python` paths, or old environments. Any candidate inside the original install directory, an old virtual environment (`.venv`, `Scripts`, or `pyvenv.cfg`/`conda-meta` markers in any ancestor), the current directory, or an excluded environment-variable root is rejected before any probe or execution. Probes and child processes use an isolated minimal environment and a dedicated safe working directory so untrusted directories and `PYTHON*`/`VENV` environment variables cannot load modules. Shortcut directories, their ancestors, and the final `.lnk` target likewise reject links/junctions or overlap with install directories, and no existing same-name or fallback `.lnk` is ever overwritten (ownership is never inferred from forgeable metadata such as description or arguments): all existing regular files are preserved, a preflight-validated safe new name is chosen, the file is committed without overwriting, and the actual written shortcut is read back and verified before its path is recorded in `install-info.json`. The `installer_support.py` shortcut entry likewise protects the app directory and original install roots recorded in `install-info.json`, and `shortcut_status` reports the actual verified shortcut path/status. If the native window was not built, the launcher still falls back to the default browser.
- In the app sidebar, **下载安装包** downloads a local `dist/` artifact when present or opens the Releases page otherwise; if the system browser cannot open automatically, the UI shows a clickable manual download link. **创建桌面快捷方式** recreates the desktop shortcut on demand; this entry also rejects directories reached through junctions/symbolic links, paths overlapping the app directory, and unknown same-name `.lnk` files, and verifies the shortcut that was actually written.
- Build the installer locally (outputs go to the Git-ignored `dist/` directory):

```powershell
.\.venv\Scripts\python.exe -X utf8 tools\build_installer.py
```

This produces `dist\AgentBench-Setup-<version>-win-x64.exe`, `dist\AgentBench-<version>-win-x64.zip`, and `dist\SHA256SUMS.txt`. Local builds require 64-bit Python 3.14. Pass `--with-wheels` to bundle dependency wheels for Python 3.14 x64: wheel tags are checked against the real runtime's `packaging.tags.sys_tags` (compatible `abi3` tags are accepted; incompatible Python/architecture tags are rejected), then the real local pip runs `--dry-run --ignore-installed --no-index --only-binary=:all:` against `requirements.txt` to verify complete offline resolution, so missing or corrupt wheels fail validation. Wheels are downloaded only for an explicit build with a missing cache; `--refresh-wheels` downloads into a temporary directory and replaces the cache only after full validation, preserving the original cache without leftovers on download or validation failure. `--wheelhouse-dir <dir>` reuses and validates an existing wheel directory without modifying it on failure. Installation tries bundled wheels offline first and falls back to online installation if needed; `--skip-host` skips the native WebView2 host build. Silent installer options: `--quiet --install-dir <dir> --shortcut-dir <dir> --no-shortcut --no-launch --skip-deps`.

## Quick start

Windows 10/11 x64, Python 3.14. Run from the repository root:

```powershell
git clone https://github.com/huangzisheng999-afk/Agent-bench-hub.git
cd Agent-bench-hub
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -X utf8 run_demo.py --browser
```

When running from source, install dependencies first. The default is a local demo using synthetic sessions and bundled reference samples. No API keys are required. Open **模型指纹 → 模型身份盲测 → 五项联检** (5-check verification) to inspect evidence. Stop the server with Ctrl+C. For a native window run `.\host\build.ps1` and then `start-demo.cmd`. The build uses the Windows .NET Framework compiler and a hash-checked WebView2 SDK from NuGet. The WebView2 runtime must be available. Pass `--smoke` to verify backend health only.

## Live use

Only pass `--live` on a trusted machine: this enables inspection of local agent configuration and logs. Installed local Agents are detected and attached automatically (executable, PATH CLI, or a local data directory containing real files; empty leftover directories are ignored); Agents not present on this machine are skipped from live sources, model cards, Agent scopes, and refresh targets. CLI probe options are marked available only when an executable/CLI is present:

```powershell
.\.venv\Scripts\python.exe -X utf8 run_demo.py --live
```

1. Choose **模型指纹** (fingerprints), select a provider in the upper-left card (**OpenCode Go**, **D1 API**, or **自定义配置**), and edit its base URL and key in the HTTP form under **模型身份盲测** or **能力探针** (Capability Probe).
2. OpenCode Go, its separate Messages endpoint, D1 API, and Custom each have their own isolated profile. You can also create channel-isolated **groups & models** and pin channel snapshots to compare subsequent probes directly.
3. Review the destination before sending a request. **拉取模型** fetches the model list. Probes and 5-check verification can cost money.

![Isolated API profile settings in offline mode](docs/providers.png)

| Profile | Default Base URL |
| --- | --- |
| OpenCode Go · Chat / Responses | `https://opencode.ai/zen/go/v1` |
| OpenCode Go · Messages | `https://opencode.ai/inference/go/anthropic/v1` |
| D1 API | `https://d1api.xin/v1` |
| Custom | Empty (e.g. `http://127.0.0.1:11434/v1`) |

Keys are temporary unless you select **保存到本机** (Windows Credential Manager). Editing an address clears the key. **恢复默认** deletes that profile's stored configuration. See [data handling](SECURITY.md) before sharing a report.

## Capabilities

- **Live Monitor**: Auto-detects installed local Agents and skips uninstalled ones; switch across Codex, Claude CLI, Qoder, OpenCode, and other local sources to inspect generation speed, context usage, cache, tool calls, and anomalies.
- **Model Fingerprints & Group Snapshots**: Behavioral identification (Dubias / Pamela), 5-check verification, capability probes, and channel-isolated group/model snapshot comparison. Verify exported reports with `python verify_report.py report.json`. Behavioral matches are evidence, not proof of a model's identity.
- **Local Integration**: Manual CLI probes, desktop log harvesting, optional loopback proxy, standalone MCP tools, and read-only Superagent collaboration (`--live --superagent-config <path>`).

## Development & License

FastAPI + WebSocket backend with vanilla JS/CSS frontend (no frontend build step). See [CONTRIBUTING.md](CONTRIBUTING.md) for the code map, optional environment variables, and test commands.

MIT for original code. See [THIRD_PARTY_NOTICES.md](app/data/THIRD_PARTY_NOTICES.md) for bundled PAMELA, Dubias, and KBF reference data licenses, and [Microsoft WebView2 NuGet](https://www.nuget.org/packages/Microsoft.Web.WebView2/1.0.3179.45) for WebView2 terms.
