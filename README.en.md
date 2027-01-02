# Agent Bench

A local Windows dashboard for AI coding agents and a model evaluation workbench. Automatically discover and monitor local desktop/CLI coding agents in one window, and evaluate any API endpoint with reproducible blind identification, multimodal micro-media, and context pollution probes.

[中文 / Bilingual README](README.md) · [Privacy & Security](SECURITY.md) · [Contributing](CONTRIBUTING.md) · [Discord](https://discord.gg/BXmZNY89D) · QQ Group `191095524`

![Live Monitor in offline demo mode (Winter Snow Christmas theme): throughput, context usage, tool distribution, and session health](docs/monitor.png)

## Community

- **QQ Group**: `191095524`
- **Discord**: <https://discord.gg/BXmZNY89D>
- **Issues & PRs**: Please read [SECURITY.md](SECURITY.md) and [CONTRIBUTING.md](CONTRIBUTING.md) before posting (never upload API keys, private session logs, or local databases).

## Download Installer

- **Windows installer (Python bundled, recommended)**: download `AgentBench-Setup-<version>-win-x64.exe` from [GitHub Releases](https://github.com/huangzisheng999-afk/Agent-bench-hub/releases/latest). The same release provides a portable ZIP (`AgentBench-<version>-win-x64.zip`), a non-sensitive build provenance manifest (`AgentBench-<version>-provenance.json`), and pure-LF `SHA256SUMS.txt`.
- **Self-contained, zero prerequisites**: both the Windows installer and portable ZIP bundle the official **embedded Python 3.14 x64 runtime**, all pre-installed dependencies, and the native WebView2 host — **no separate Python installation is required**. Double-click the installer to launch the graphical setup wizard, choose any system or non-system drive/directory (such as `D:\AgentBench`), and automatically create an **Agent Bench** desktop shortcut. In-app update checking and clean uninstallation are also built in.
- **SmartScreen & SHA-256 note**: open-source releases are not currently Authenticode-signed, so Windows Defender SmartScreen may display a prompt on first launch. Verify your download against `SHA256SUMS.txt` with `Get-FileHash` before clicking **More info → Run anyway**, or use the portable ZIP (`start-demo.cmd` / `start-live.cmd`).
- **Safe installation guarantees**: requires Windows 10/11 x64 (WebView2 Runtime for the native desktop window; falls back to the default browser otherwise). Before writing, the installer checks the destination and all ancestors for symbolic links/junctions/reparse points, isolates non-empty target directories to `<requested>-isolated-<timestamp>` without touching existing files, and never overwrites existing `.lnk` files.
- **Build the self-contained installer locally** (outputs go to the Git-ignored `dist/` directory):

```powershell
.\.venv\Scripts\python.exe -X utf8 tools\build_installer.py --with-embedded-python
```

This produces `dist\AgentBench-Setup-<version>-win-x64.exe`, `dist\AgentBench-<version>-win-x64.zip`, and `dist\SHA256SUMS.txt`, and runs the built-in release gate checks. Silent installer options: `--quiet --install-dir <dir> --shortcut-dir <dir> --no-shortcut --no-launch --skip-deps`.

## Quick Start

Requires Windows 10/11 x64, Git, and 64-bit Python 3.14. Run from the repository root:

```powershell
git clone https://github.com/huangzisheng999-afk/Agent-bench-hub.git
cd Agent-bench-hub
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -X utf8 run_demo.py --demo --browser
```

- **Offline Demo (`--demo` / `start-demo.cmd`)**: strictly offline (as are `--capture` and `--smoke`) with synthetic sessions and bundled reference samples. **No API keys are required, no automatic or manual update checks touch the network, and no host agents, credentials, or durable history are accessed.** Clicking **检查更新** in Demo mode guides you to switch to Live (`--live`) or Installed (`--installed`) mode instead of making external requests. Defaults to the Winter Snow Christmas theme (toggle or switch seasons/weather anytime in **个性化**). Press **Ctrl+C** to stop the server.
- **Native WebView2 Window**: requires the .NET Framework 4.8 compiler and WebView2 Runtime. Build the native host once (fetches and hash-verifies a pinned WebView2 SDK from NuGet), then launch with `start-demo.cmd` or `start-live.cmd`:

```powershell
.\host\build.ps1
.\.venv\Scripts\python.exe -X utf8 run_demo.py --demo
```

If the native host is not built, the launcher automatically falls back to your browser. Pass `--smoke` to verify backend health only.

## Live Monitoring & Custom API Providers

> Read [SECURITY.md](SECURITY.md) first and only enable live local monitoring or active probes on a trusted machine.

- **Installed desktop launch (`--installed`)**: launching via the installer's desktop shortcut starts with clean user data (no demo fixtures), enables read-only local agent discovery and live monitoring automatically, and runs **one** silent non-blocking Agent Bench update check after interactive startup (silently ignored when up-to-date or offline; shows a small download icon beside **检查更新** when a newer GitHub Release is available, restricted to this repository's Releases URLs with a manual fallback link). Passing `--smoke` stays offline.
- **Source / portable live mode (`--live` / `start-live.cmd`)**: enables read-only local live monitoring and the same single silent startup update check:

```powershell
.\.venv\Scripts\python.exe -X utf8 run_demo.py --live
```

The **Universal Agent Discovery** engine detects installed desktop and CLI agents across the Windows Registry, MSIX/WindowsApps, shortcuts, running processes, PATH/package managers, and user-configured portable scan directories. Uninstalled agents and empty leftover folders are skipped. Use the Discovery & Path Settings modal to toggle sources, validate manual paths, switch multi-instance executables, or export redacted diagnostics.

### Configuring Custom API Endpoints

Starting with `1.2.0`, fixed third-party provider presets have been replaced by **user-managed Custom Providers**:

1. Open **模型指纹** (Model Fingerprints) and click the top-left provider card to add or switch custom API endpoints (supports full URLs such as `https://api.example.com/v1` as well as local shortcuts like `11434` or `localhost:8080`).
2. Pick the protocol (OpenAI Chat / Responses, Anthropic Messages, or Gemini Native) and enter an API key if required (unauthenticated local endpoints work without a key; non-loopback endpoints carrying a key enforce HTTPS with strict OS-native TLS verification via `truststore` and `certifi` fallback).
3. Click **拉取模型** (Fetch Models), select a target model, and optionally organize channel-isolated groups and pinned snapshots for side-by-side comparison. Model catalog lookups are counted separately (0 inference requests) and never consume inference budget.
4. **Monitor-to-Fingerprint Verification Flow (v1.3.0)**:
   - **Anomaly Handoff → Passive View First**: jumping from a monitored anomaly lands on the **Passive Monitor** view first using an in-memory, zero-sensitive-field `MonitorEventRef` (30-minute TTL, invalidated on restart), highlighting the exact `agent:channel` row without firing any inference request, never silently falling back to row 0 when hidden by filters, and providing a one-click return anchor back to Monitor.
   - **Explicit Multi-Candidate Confirmation**: initiating a new active check from Monitor when multiple channels/instances exist opens an inline channel disambiguation bar and keeps **Start** disabled until you explicitly pick a channel (never silently reusing a previously selected HTTP provider; choosing a custom HTTP endpoint is explicitly tagged `reference_only`). Follow-up actions inside an existing report bind directly to the parent report without re-triggering disambiguation.
   - **Plan-Diff Gate & Disconnect Recovery**: every active run requires single-use authorization with explicit 5-state cost reporting (unknown pricing and CLI internal provider requests are never displayed as free / 0 cost). If a catalog refresh, provider edit, reference bank update/rollback, profile override, or budget change invalidates the authorization, the backend rejects with structured `planDiff` (0 outbound inference) and refreshes the confirmation modal in place. If WebSocket disconnects or the page reloads mid-run, the workbench reattaches to progress or loads the persisted result with **zero automatic reruns**; cancellation stops only undispatched items while keeping in-flight accounting conserved.
   - **Read-Only 3-State Diff & Local Verification**: report comparisons, baseline diffs, and batch trees render read-only 3-state comparability (`comparable`, `reference_only`, `insufficient_evidence`), suppressing delta/degradation claims whenever runs are non-comparable or evidence is insufficient. Incremental supplements attach under the root report while full `repeat` runs spawn a new independent root. Exported redacted JSON reports support local **L1 / L2 / optional L3** verification in-app or via `python verify_report.py report.json`.

> **Explicit Boundaries & Limitations**: passive monitoring, monitor handoffs, catalog refreshes, and disconnect recovery **never send automatic inference requests**; `reference_only` and `insufficient_evidence` comparisons **never imply model degradation**; passing local L1/L2/L3 verification confirms local integrity and reproducible scoring only and **is not provider identity attestation (L4 external capture attestation is unavailable locally)**.

Temporary keys remain in memory for the current session only. Selecting **保存到本机** stores credentials in Windows Credential Manager under `AgentBench/CustomProvider/v1/`. Offline demo mode never reads or writes credentials.

![Model Fingerprint workbench in offline demo mode: Custom Provider configuration, 5-check verification, and multimodal/context probes](docs/providers.png)

## Capabilities

- **Live Monitor & Universal Agent Discovery**: supports 20+ desktop and CLI coding agents (Codex, Claude, Antigravity, Qoder, OpenCode, Cursor, Windsurf/Devin, CodeBuddy, WorkBuddy, Trae CN, DeepSeek Harness, Ollama, Gemini, Kimi, and more) with throughput, context ratio, cache hit rate, tool breakdown, anomaly diagnostics, multi-instance selection, and manual path validation.
- **Blind Identification, Read-Only Diff & Local Verification**: combines Dubias (NumPy rerank kernel), DeepSeek D2 experimental checks, and Pamela behavioral reference sets with monitor anomaly handoff, explicit multi-candidate confirmation, single-use authorization & plan-diff guards, zero-auto-rerun disconnect recovery, read-only 3-state diff explanations (`comparable` / `reference_only` / `insufficient_evidence`), and local L1/L2/optional L3 verification via `python verify_report.py report.json`. Behavioral similarity and local verification are reproducible supporting evidence, **not cryptographic or official provider identity attestation**.
- **Model-Specific Multimodal & Context Pollution Probes**: generates seed-randomized micro-media oracles (spatial geometry PNG, harmonic WAV audio, AV-sync MP4, vector PDF) and C1–C6 non-adversarial context pollution probes, plus an interactive **Desktop Black Hole** exporter for testing desktop AI apps with offline automatic reply grading.
- **Seasonal Weather & Snow Christmas Theme**: GPU-friendly Canvas + CSS weather themes (clear, cloudy, rainy, snowy) with bespoke Christmas tree gauge artwork and gift badge accents enabled by default in snowy mode (toggleable anytime).
- **Local Integration & App Lifecycle**: includes manual CLI probes, desktop log harvesting, an optional loopback observation proxy, standalone MCP tools, in-app GitHub Release update checking, and clean uninstallation.

## Development & License

FastAPI + WebSocket backend with vanilla JS/CSS frontend (no frontend build step). See [CONTRIBUTING.md](CONTRIBUTING.md) for the code map, optional environment variables, and test commands.

Original code is licensed under [MIT](LICENSE). Bundled PAMELA, Dubias, KBF, and micro-media atom reference data follow [THIRD_PARTY_NOTICES.md](app/data/THIRD_PARTY_NOTICES.md) and `app/data/media_atoms/NOTICE.txt`. WebView2 SDK and runtime are distributed separately under [Microsoft WebView2 NuGet](https://www.nuget.org/packages/Microsoft.Web.WebView2/1.0.3179.45).
