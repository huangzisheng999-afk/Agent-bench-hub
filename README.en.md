# Agent Bench

A local, Chinese-language dashboard for coding agents and a workbench for comparing model behavior across APIs. Monitor generation speed, context, cache and tools; replay synthetic sessions or run probes against an endpoint you choose.

[中文说明](README.md) · [Privacy and reporting](SECURITY.md) · [Contributing](CONTRIBUTING.md)

![Monitor with synthetic data](docs/monitor.png)

## Quick start

Windows 10/11 x64, Python 3.14. Run from the repository root:

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -X utf8 run_demo.py --browser
```

The default is a local demo using synthetic sessions and bundled reference samples. No API keys are required. Stop the server with Ctrl+C. For a native window run `.\host\build.ps1` and then `start-demo.cmd`. The build uses the Windows .NET Framework compiler and a hash-checked WebView2 SDK from NuGet. The WebView2 runtime must be available.

## Live use

Only pass `--live` on a trusted machine: this enables inspection of local agent configuration and logs. Choose **模型指纹** (fingerprints), select a provider in the upper-left card, and edit its base URL and key in the HTTP form. OpenCode Go, its separate Messages endpoint, D1 API and Custom each have their own profile. Review the destination before sending a request. **拉取模型** fetches the model list. Probes can cost money.

Keys are temporary unless you select **保存到本机** (Windows Credential Manager). Editing an address clears the key. **恢复默认** deletes that profile's stored configuration. See [data handling](SECURITY.md) before sharing a report.

Behavioral matches are evidence, not proof of a model's identity. A proxy or a changed sampling policy can change the result. Support and metrics vary by local client version.

MIT for original code. See the [reference data notices](app/data/THIRD_PARTY_NOTICES.md) for exceptions.
