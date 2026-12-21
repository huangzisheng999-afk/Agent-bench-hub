# Agent Bench 1.1.3

Self-contained Windows release featuring an interactive graphical Setup Wizard (custom drive/directory selection & instant desktop shortcut refresh), expanded local Agent discovery with Desktop/CLI channel splitting, and upgraded UI polish.

## Downloads
- `AgentBench-Setup-1.1.3-win-x64.exe` — self-contained Windows installer with graphical Setup Wizard (choose any system or non-system drive/directory), bundled Python 3.14 x64 runtime, pre-installed dependencies, native WebView2 host, and automatic desktop shortcut. **No separate Python installation required.**
- `AgentBench-1.1.3-win-x64.zip` — portable self-contained build (unzip anywhere and run `start-demo.cmd` or `start-live.cmd` directly).
- `SHA256SUMS.txt` — SHA-256 integrity checksums for all release assets.

## Highlights
- **Graphical Windows Setup Wizard & Non-System Drive Support**: double-clicking `AgentBench-Setup-1.1.3-win-x64.exe` opens a high-DPI wizard to switch drives with one click (e.g. `D:\AgentBench`), browse/create custom target directories, preview disk space and path checks in real time, and install with live progress reporting (`--quiet` silent CLI flags and non-empty directory isolation remain fully supported).
- **Instant Desktop Shortcut Refresh**: automatically creates the **Agent Bench** desktop shortcut during installation (and via the in-app shortcut button) and notifies Windows Shell via `SHChangeNotify` so the icon appears immediately on Windows 11 desktops without pressing F5.
- **Clean Live-Host `--installed` Startup & Expanded Agent Catalog**: installed desktop builds start cleanly without demo fixtures while automatically detecting installed local Agents, splitting Desktop and CLI channels across Models, Live Monitor, and Passive Fingerprint views, and bundling updated Agent icons and radar visuals.
- **Monitoring & Provider Isolation Improvements**: refined live monitor session switching, model/tool error counters, Antigravity workspace detection, and isolated provider preset persistence.
