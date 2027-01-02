# Agent Bench 1.2.3

Stability, monitoring-accuracy, offline-isolation, and release-chain hardening release built on `1.2.2` with zero scorer/report format changes.

## Downloads
- `AgentBench-Setup-1.2.3-win-x64.exe` — self-contained Windows installer with graphical Setup Wizard (choose any system or non-system drive/directory), bundled Python 3.14.3 x64 runtime (including NumPy 2.5.0), pre-installed dependencies, native WebView2 host, and automatic desktop shortcut. **No separate Python installation required.**
- `AgentBench-1.2.3-win-x64.zip` — portable self-contained build (unzip anywhere and run `start-demo.cmd` or `start-live.cmd` directly).
- `AgentBench-1.2.3-provenance.json` — non-sensitive build provenance manifest recording Git commit/clean state, toolchain versions, reference-bank digests, dynamic `release-files.txt` runtime inventory, and artifact hashes.
- `SHA256SUMS.txt` — pure-LF SHA-256 integrity checksums covering the Windows installer, portable ZIP, and provenance manifest.

## Highlights
- **Context Window Ownership on Model & Endpoint Switches (F1)**: switching the active model, changing endpoints, or switching models mid-session drops stale context-window values and occupancy ratios (`unknown` instead of silently inheriting the previous model's window), while preserving distinct UI labels across `config`, `endpoint`, `log`, `inferred`, and `unknown` sources.
- **Scoped Monitor Window Cache & Empty-Directory Revocation (F2)**: isolates `/models` endpoint context-window caching by full endpoint URL (path and port), protocol, provider + config revision, and account; revokes stale cached entries when a successful refresh returns an empty model directory; rejects out-of-order stale refreshes; keeps hand-entered secret or private-query channels session-only (never persisting secrets or raw accounts to SQLite); and degrades failed refreshes to stale/unverified instead of pretending current.
- **Strict Offline Demo & Single Startup Update Check in Live/Installed Modes (F3)**: guarantees zero outbound requests in `--demo`, `--capture`, and `--smoke` modes — blocking both `/api/update/check` and `/api/action/open-installer-release` on the backend and showing offline guidance instead of contacting the network. Interactive `--live` and `--installed` launches perform a single silent, non-blocking background update check after startup, staying silent when up-to-date or offline and displaying a small download icon beside **检查更新** (strictly allowlisted to this repository's GitHub Releases URLs, with a manual fallback link if the browser cannot be launched) when a newer release is available.
- **Hot Config Reload Verification (F4)**: verified live configuration edits (such as updating `model_context_window` or provider `contextWindow` from `64k` to `128k`) propagate to existing and newly opened sessions on the next refresh without overwriting explicit per-session `log` windows, while maintaining strict isolation across model switches and cold restarts.
- **Hardened Release Tag Gate, Provenance & LF Checksum Verification (A06)**: separates `workflow_dispatch` candidate verification builds from public releases; restricts public publishing strictly to exact `refs/tags/v<APP_VERSION>` tags protected by the GitHub `release` approval environment; verifies dynamic `release-files.txt` runtime file completeness, embedded payload byte equality, and provenance integrity; and enforces pure-LF `SHA256SUMS.txt` output with a CRLF-blocking gate for cross-platform `sha256sum -c` verification.

## Verification
Verify downloaded release files before running:

```powershell
# Windows PowerShell
Get-Content SHA256SUMS.txt
Get-FileHash .\AgentBench-Setup-1.2.3-win-x64.exe -Algorithm SHA256
Get-FileHash .\AgentBench-1.2.3-win-x64.zip -Algorithm SHA256
Get-FileHash .\AgentBench-1.2.3-provenance.json -Algorithm SHA256
```

```bash
# Linux / macOS / Git Bash
sha256sum -c SHA256SUMS.txt
```

Exported fingerprint JSON reports can be verified offline with `python verify_report.py report.json`. The scoring engine digest (`scorer_hash()`) is unchanged from `1.2.2`.

## Known Limitations
- Open-source releases are not currently signed with a commercial Authenticode certificate, so Windows Defender SmartScreen may display a prompt on first launch of `AgentBench-Setup-1.2.3-win-x64.exe`; verify `SHA256SUMS.txt` before choosing **More info → Run anyway**, or use the portable ZIP.
- Target runtime is Windows 10/11 x64; the native desktop window requires Microsoft Edge WebView2 Runtime and automatically falls back to the default browser when unavailable.
- Behavioral model identification and routing checks provide reproducible supporting evidence rather than cryptographic proof of backend identity.
