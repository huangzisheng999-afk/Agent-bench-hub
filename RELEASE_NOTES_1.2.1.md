# Agent Bench 1.2.1

Patch release fixing portable ZIP startup (`start-demo.cmd` / `start-live.cmd`) under the bundled embedded Python 3.14.3 runtime and aligning repository documentation and screenshots with `1.2.0+`.

## Downloads
- `AgentBench-Setup-1.2.1-win-x64.exe` — self-contained Windows installer with graphical Setup Wizard (choose any system or non-system drive/directory), bundled Python 3.14.3 x64 runtime, pre-installed dependencies, native WebView2 host, and automatic desktop shortcut. **No separate Python installation required.**
- `AgentBench-1.2.1-win-x64.zip` — portable self-contained build (unzip anywhere and run `start-demo.cmd` or `start-live.cmd` directly).
- `SHA256SUMS.txt` — SHA-256 integrity checksums for all release assets.

## What's Fixed in 1.2.1
- **Fix portable ZIP startup crash on embedded Python (`ModuleNotFoundError: No module named 'tkinter'`)**: moved the legacy Tkinter CLI import inside `app/tests/ui_smoke.py:main()` so `start-demo.cmd` (`--demo`) and `start-live.cmd` (`--live`) run cleanly on the bundled embedded Python 3.14.3 runtime without requiring `tkinter`.
- **Expanded zero-Python CI E2E verification**: CI and Release workflows now verify `--demo --smoke` and `--live --smoke` on both the installed build and extracted portable ZIP in a zero-Python Windows environment, plus a unit regression test with `tkinter` blocked.
- **Documentation & screenshots synced to 1.2.0+**: updated `README.md`, `README.en.md`, `SECURITY.md`, `CONTRIBUTING.md`, `SNOWY_DEMO.md`, and refreshed offline screenshots (`docs/monitor.png` and `docs/providers.png`) to reflect Custom Provider management, Universal Agent Discovery, Multimodal/Context Pollution probes, and the Snow Christmas UI.
