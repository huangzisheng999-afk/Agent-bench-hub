# Agent Bench 1.1.1 — unified snowy release

Starting with `1.1.1`, the latest snowy UI, weather/instrument system, AgentHub pages, and offline-first runtime are promoted directly to the repository root so the Windows installer and portable ZIP match the latest local build.

## Downloads
- `AgentBench-Setup-1.1.1-win-x64.exe` — per-user Windows installer containing the latest unified snowy build (with offline wheels, native WebView2 host, and desktop shortcut).
- `AgentBench-1.1.1-win-x64.zip` — portable build of the same unified snowy app.
- `AgentBench-1.1.1-snowy-runtime.zip` — allow-listed standalone snowy runtime archive.
- `AgentBench-1.1.1-snowy-source.zip` — complete allow-listed source and offline test suite.
- `SHA256SUMS.txt` — integrity checksums for all release assets.

## Changes since 1.1.0
- Promoted `demos/snowy-release/` into the repository root as the single source of truth so `Setup.exe` and the portable ZIP ship the latest snowy build (including `snow.js`, `rain.js`, `instruments.js`, `agent-icons`, `agenthub`, and bundled fonts).
- Preserved `/api/installer`, `/api/installer/download`, `/api/installer/shortcut`, `/api/action/open-installer-release`, sidebar installer controls, `installer_support.py`, and security/installer tests.
- Unified CI checks and release packaging under one pinned Python 3.14 x64 dependency set (`requirements.txt` + `constraints.txt`).

Requires Windows 10/11 x64, Python 3.14 x64, and Microsoft Edge WebView2 Runtime for the native window.
