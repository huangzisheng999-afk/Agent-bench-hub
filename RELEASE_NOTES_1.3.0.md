# Agent Bench 1.3.0

Stage B release introducing the closed-loop **Monitor Anomaly → Passive Landing → Explicit Channel Confirmation → Plan-Diff & Zero-Rerun Recovery → Read-Only 3-State Diff Explanation → Local L1/L2/Optional L3 Verification** workbench workflow, built on `1.2.3` with **zero changes to `SCORERS` or `scorer_hash()`** and full backward compatibility with `1.2.2` / `1.2.3` reports and databases.

## Downloads
- `AgentBench-Setup-1.3.0-win-x64.exe` — self-contained Windows installer with graphical Setup Wizard (choose any system or non-system drive/directory), bundled Python 3.14.3 x64 runtime (including NumPy 2.5.0), pre-installed dependencies, native WebView2 host, and automatic desktop shortcut. **No separate Python installation required.**
- `AgentBench-1.3.0-win-x64.zip` — portable self-contained build (unzip anywhere and run `start-demo.cmd` or `start-live.cmd` directly).
- `AgentBench-1.3.0-provenance.json` — non-sensitive build provenance manifest recording Git commit/clean state, toolchain versions, reference-bank digests, dynamic `release-files.txt` runtime inventory, and artifact hashes.
- `SHA256SUMS.txt` — pure-LF SHA-256 integrity checksums covering the Windows installer, portable ZIP, and provenance manifest.

## Highlights (Stage B)
- **Monitor Anomaly Handoff & Passive Landing First (Decisions 1A / 3A)**: jumping from a live Monitor anomaly into the Model Fingerprint workbench issues a memory-only, zero-sensitive-field `MonitorEventRef` (30-minute TTL, invalidated on backend restart; never persisted to SQLite, URLs, or storage and strips session IDs, file paths, window titles, prompts, and tokens). The workbench defaults to `#sa-passive`, highlights the exact `agent:channel` row without firing any inference request, refuses silent fallback to row 0 when the target row is hidden by active filters, preserves sanitized summaries on `target_missing` or `expired` states, and provides a one-click return anchor back to the original Monitor position.
- **Explicit Multi-Candidate Channel Disambiguation (Decision 2A)**: when initiating a new active check (`intent: 'new'`) from a Monitor event with multiple candidate instances or channels, an inline disambiguation bar opens and disables **Start** until a channel is explicitly chosen (never silently reusing the last saved HTTP provider or guessing by model name). Choosing an external HTTP provider marks the check as independent `reference_only`. Follow-up actions inside an existing report (`missing` / `anomalies` / `version` / `routing` / `repeat`) bind directly to `parentId` + stored recipe and never trigger channel disambiguation.
- **Single-Use Plan Authorization, Structured `planDiff`, 5-State Cost Reporting & Disconnect Recovery (T04 / T05)**:
  - Model `/models` catalog lookups are tracked independently (0 inference requests) and never consume inference budget.
  - Five explicit cost states (`local_free`, `estimated_priced`, `unknown_price`, `host_unobservable`, `partial_priced`) ensure unknown-price HTTP endpoints and CLI host runs never display "free" or "0 cost".
  - Any catalog refresh, provider edit, reference bank update/rollback, capability profile override, or budget change invalidates the old single-use authorization with HTTP 422 + structured `planDiff` (0 outbound inference) and refreshes the confirmation dialog in place.
  - Duplicate or concurrent submissions sharing the same authorization or `clientAttemptId` execute at most once (HTTP 409 `duplicate_submit` pointing to `rootId || reportId`).
  - Cancellation stops only undispatched items while conserving in-flight accounting (`dispatched = succeeded + invalid + inFlight`, `dispatched + notDispatched = limit`).
  - WebSocket disconnects and full page reloads recover active progress or persisted `lastCompleted` results automatically with **zero automatic reruns** (`auto-rerun === 0`), falling back to recent history lookup when the backend restarted.
- **Read-Only 3-State Diff Explanation & Batch-Tree Lineage (T06 / T07)**: adds read-only `POST /api/fingerprint/service/diff` (`pair`, `baseline`, `batch_tree`) and `.sa-diff-view` rendering three comparability tiers — `comparable`, `reference_only`, and `insufficient_evidence`. Non-comparable (cross-protocol, cross-source, historical-scorer) or insufficient-evidence (simulation, env/model conflict, no baseline) comparisons explicitly list mismatch/evidence gaps and **never emit delta or degradation verdicts**. Incremental supplements (`missing`, `anomalies`, `version`, `routing`) attach to the root report tree, while full `repeat` runs create an independent new root.
- **Local L1 / L2 / Optional L3 Verification & Local Observation Fix (Decision 4A / 5A)**: aligns frontend short-answer local compare/enroll actions with the sealed `local-compare` / `enroll` endpoints (`sha256` + `confirm: true`), clarifies local verification dialogs and CLI output around L1/L2/optional L3 (explicitly marking L4 external capture attestation as unavailable locally with zero official-certification claims), and preserves exact `scorer_hash()` invariance.
- **Responsive Narrow-Viewport Workbench & Accessibility (T09)**: verified at `1280×720` and `900×700` across `100% / 125% / 150%` scaling with auto-expanding narrow target strips during disambiguation, pinned confirmation dialog footers, layered `Escape` / `Tab` focus restoration, and `prefers-reduced-motion` compliance.

## A → B Compatibility & Read-Only Fallback
- **Zero Scorer Drift**: `SCORERS` and `app/dubias_kernel/*.py` are untouched; `scorer_hash()` remains identical to `1.2.2` and `1.2.3` (`d34b854dc4689bd82d9d76d059f4c85374c94a11dd085bdb37de9d9dcd07236e`).
- **Seamless Historical Upgrade**: existing `1.2.2` and `1.2.3` `service-audit.sqlite3` stores, single-batch reports, merged supplement bundles, redacted JSON exports, and L1/L2/optional L3 verifications load and continue merging losslessly without migration scripts.
- **Historical Scorer Read-Only Fallback**: reports generated under older/different scorer digests remain readable, pass L1/L2 integrity verification, and appear as `reference_only` in diff views rather than silently claiming comparability or degradation.

## Verification
Verify downloaded release files before running:

```powershell
# Windows PowerShell
Get-Content SHA256SUMS.txt
Get-FileHash .\AgentBench-Setup-1.3.0-win-x64.exe -Algorithm SHA256
Get-FileHash .\AgentBench-1.3.0-win-x64.zip -Algorithm SHA256
Get-FileHash .\AgentBench-1.3.0-provenance.json -Algorithm SHA256
```

```bash
# Linux / macOS / Git Bash
sha256sum -c SHA256SUMS.txt
```

Verify exported fingerprint JSON reports offline (0 outbound requests):

```powershell
python verify_report.py report.json --level 2
# Optional L3 verification when local raw evidence is provided:
python verify_report.py report.json --local-evidence local-evidence.json
```

## Known Limitations
- Open-source releases are not currently signed with a commercial Authenticode certificate, so Windows Defender SmartScreen may display a prompt on first launch of `AgentBench-Setup-1.3.0-win-x64.exe`; verify `SHA256SUMS.txt` before choosing **More info → Run anyway**, or use the portable ZIP.
- Target runtime is Windows 10/11 x64; the native desktop window requires Microsoft Edge WebView2 Runtime and automatically falls back to the default browser when unavailable.
- Passive monitoring, monitor handoffs, catalog refreshes, and disconnect recovery never send automatic inference requests; all active checks require explicit user confirmation.
- `reference_only` and `insufficient_evidence` comparisons never constitute evidence of model degradation or routing changes.
- Behavioral model identification, routing checks, and passing local L1/L2/L3 verification confirm local record integrity and reproducible scoring only — they are **not** official provider identity certification or cryptographic backend attestation (L4 is unavailable locally).
