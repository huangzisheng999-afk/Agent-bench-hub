# Agent Bench 1.1.2

Clean open-source release with a self-contained Windows installer (embedded Python 3.14 x64 runtime) and clean `--installed` offline mode.

## Downloads
- `AgentBench-Setup-1.1.2-win-x64.exe` — self-contained per-user Windows installer with bundled Python 3.14 x64 runtime, pre-installed dependencies, native WebView2 host, and desktop shortcut. **No separate Python installation required.**
- `AgentBench-1.1.2-win-x64.zip` — portable self-contained build (unzip and run `start-demo.cmd` or `start-live.cmd` directly).
- `SHA256SUMS.txt` — integrity checksums for all release assets.

## Highlights
- **Embedded Python 3.14 x64 runtime**: new Windows 10/11 x64 users can double-click `AgentBench-Setup-1.1.2-win-x64.exe` and run immediately without installing Python or creating virtual environments.
- **Clean `--installed` startup isolation**: installed builds start in clean offline mode without leaking demo fixtures, synthetic model lists, or desktop harvest data (`--live` or `--demo` remain explicit opt-in modes).
- **Clean open-source repository**: removed private workspace bridges and design archives, tightened release leak checks, and added a zero-source clean-machine E2E installer verification job in GitHub Actions.
