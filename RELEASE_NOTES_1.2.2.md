# Agent Bench 1.2.2

Feature and stability release introducing the unified Fingerprint Workbench, DeepSeek D2 experimental engine, durable user data storage with safe uninstall boundaries, channel-isolated model capability planning, and expanded real-time context-window monitoring.

## Downloads
- `AgentBench-Setup-1.2.2-win-x64.exe` — self-contained Windows installer with graphical Setup Wizard (choose any system or non-system drive/directory), bundled Python 3.14.3 x64 runtime (including NumPy 2.5.0), pre-installed dependencies, native WebView2 host, and automatic desktop shortcut. **No separate Python installation required.**
- `AgentBench-1.2.2-win-x64.zip` — portable self-contained build (unzip anywhere and run `start-demo.cmd` or `start-live.cmd` directly).
- `SHA256SUMS.txt` — SHA-256 integrity checksums for all release assets.

## Highlights
- **Unified Fingerprint Workbench & Audit History (`fingerprint-workbench.js`)**: consolidates model evaluation into four clear views (检测与报告 / 历史与对比 / 被动监控 / 参考库与画像), backed by a persistent SQLite audit ledger, supplement re-testing & report merging, coverage radar/bar visualizations, and privacy-redacted report export.
- **DeepSeek D2 Experimental Engine & Version Verification**: adds the `deepseek_d2` reference engine and NumPy-backed Dubias reranking kernel for version separation and routing-mixture screening (`versionReview.identity` / `versionReview.routing`), with offline verification scripts (`evaluate_versions_offline.py`, `evaluate_service_offline.py`, `verify_report.py`).
- **Channel-Isolated Model Catalog, Recommendation & Budget Consistency**: isolates `/models` capability metadata by provider, config revision, protocol, endpoint, and account; refreshes replace stale metadata without cross-channel leakage; preview, budget calculation, authorization ticket, and actual wire payloads share the same server-bound capability snapshot.
- **Persistent User Data & Safe Uninstall Boundary**: installed and live modes store history databases, profile overrides, and app settings under `%LOCALAPPDATA%\AgentBench\data` (or `%AGENT_BENCH_HOME%\data`), aligned across "Open Data Directory", history storage, and uninstall preview. Default uninstall preserves user data; explicit clear removes only recognized Agent Bench files and never recursively deletes unrelated files in the data directory.
- **Real-Time Monitoring & Context Window Calibration**: tracks live context-window source (`config`, `env`, `compaction`, `endpoint`, or `unknown`) across sessions without hardcoded caps, while keeping full 35-agent Desktop/CLI discovery support.
