# Agent Bench 1.1.0 — official release

This release adds an isolated snowy, offline-first demo distribution alongside the existing Windows installer.

## Downloads
- AgentBench-Setup-1.1.0-win-x64.exe — per-user Windows installer for the main Agent Bench app.
- AgentBench-1.1.0-win-x64.zip — portable main app.
- AgentBench-1.1.0-snowy-runtime.zip — isolated snowy demo, starts offline with synthetic data and no API key.
- AgentBench-1.1.0-snowy-source.zip — complete demo source and offline test suite.
- SHA256SUMS.txt — hashes for all release archives/installers.

## Verification
The snowy source suite runs from an empty profile and empty AGENT_BENCH_HOME: 435 passed, 1 skipped. The only skip is a read-only AgentHub integration requiring a host-only provider not present in a clean offline environment. Runtime startup, static assets, invalid endpoints, empty-key and timeout/cancel/retry cases were validated locally.

Requires Windows 10/11 x64, Python 3.14 x64 and WebView2 Runtime for the desktop window. See the README inside each package. The snowy demo is separate from the existing installation.
