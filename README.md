# Agent Bench

本地运行的 AI 编程助手监控与模型评测工具。把不同客户端的会话速度、上下文、缓存与工具调用放在一个窗口里看，也可以用同一组题对照两个 API 的表现。

A local Windows dashboard for AI coding agents and a model evaluation workbench. Monitor session speed, context usage, cache, and tool calls in one window, and compare API endpoints side by side with reproducible probes.

**Windows x64 · Python 3.14 · 中文界面 · 默认离线**　|　[English](README.en.md) · [贡献指南](CONTRIBUTING.md) · [数据与安全](SECURITY.md) · [Discord](https://discord.gg/BXmZNY89D) · QQ 群 `191095524`

![从离线样例生成的实时监控页：模型速度、上下文、缓存和工具调用](docs/monitor.png)

## 交流与反馈 · Community

- **QQ 群 / QQ Group**：`191095524`
- **Discord 频道 / Discord**：<https://discord.gg/BXmZNY89D>
- **Issues / PRs**：请在提交前先阅读[数据与安全](SECURITY.md)与[贡献指南](CONTRIBUTING.md)（请勿上传真实密钥、个人日志或本地数据库）。

## 第一次运行 · Quick Start

准备好 Windows 10/11、Git 和 64 位 Python 3.14。在 PowerShell 中运行：  
Requires Windows 10/11 x64, Git, and Python 3.14. Run in PowerShell:

```powershell
git clone https://github.com/huangzisheng999-afk/Agent-bench-hub.git
cd Agent-bench-hub
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -X utf8 run_demo.py --browser
```

安装依赖后，无需 API Key 即可体验。默认打开本地浏览器，使用模拟会话和离线参考样本。点「模型指纹 → 模型身份盲测 → 五项联检」查看逐项依据。按 **Ctrl+C** 停止服务；只关浏览器标签页不会退出服务。  
No API key is required for the default offline demo, which runs in your browser with synthetic sessions and bundled reference samples. Open **模型指纹 → 模型身份盲测 → 五项联检** to inspect item-by-item evidence. Press **Ctrl+C** to stop the server.

想用独立桌面窗口？需要系统自带的 .NET Framework 4.8 编译器与 WebView2 Runtime。首次运行以下命令，从 NuGet 获取并校验固定版本的 WebView2 SDK，然后在本地构建。之后可直接双击 `start-demo.cmd`。  
For the native WebView2 desktop window (.NET Framework 4.8 compiler + WebView2 Runtime required), build the host once and launch with `start-demo.cmd`:

```powershell
.\host\build.ps1
.\.venv\Scripts\python.exe -X utf8 run_demo.py --demo
```

没有构建原生窗口时，启动器会自动使用浏览器。只检查后端可用性可传入 `--smoke`。  
If the native host is not built, the launcher falls back to your browser. Pass `--smoke` to verify backend health only.

## 使用自己的 API · Live Mode

真实模式会读取本机支持的客户端配置与会话日志。请先阅读[数据边界](SECURITY.md)，只在你信任的电脑上启用：  
Live mode inspects supported local agent configs and session logs. Read [SECURITY.md](SECURITY.md) first and only enable `--live` on a trusted machine:

```powershell
.\.venv\Scripts\python.exe -X utf8 run_demo.py --live
```

1. 打开「模型指纹」，点击左上角的服务商卡片，选择 **OpenCode Go**、**D1 API** 或 **自定义配置**。
2. 在「模型身份盲测」或「能力探针」里选 HTTP 和协议。检查接口地址，按需修改并输入 API Key。先点「拉取模型」，再选择目标模型；也可按渠道建立「分组与模型」并保存信道快照用于对比。
3. 手动开始评测。拉取列表、运行探针和联检会向所选服务发请求，**可能产生费用**。没有密钥也能测试无需认证的本地服务。

1. Open **模型指纹**, click the provider card at the top left, and choose **OpenCode Go**, **D1 API**, or **自定义配置** (Custom).
2. Under **模型身份盲测** (Blind Identification) or **能力探针** (Capability Probe), select HTTP and protocol, verify the endpoint, enter an API key if needed, click **拉取模型** (Fetch Models), and select a model. You can also organize channel-isolated **groups & models** and pin channel snapshots for side-by-side comparison.
3. Start evaluations manually. Fetching models, running probes, and 5-check verification send requests to your chosen endpoint and **may incur usage costs**. Unauthenticated local endpoints work without a key.

![D1 API 的独立地址、密钥、恢复默认与本机保存入口，截图为离线模式](docs/providers.png)

| 配置 / Profile | 初始地址 / Default Base URL |
| --- | --- |
| OpenCode Go · Chat / Responses | `https://opencode.ai/zen/go/v1` |
| OpenCode Go · Messages | `https://opencode.ai/inference/go/anthropic/v1` |
| D1 API | `https://d1api.xin/v1` |
| 自定义配置 / Custom | 留空，例如填入 `http://127.0.0.1:11434/v1` |

地址只是便捷预设，不代表背书或可用性保证。各行有独立配置。临时密钥只在当前页面使用；改地址会清空密钥。点击「保存到本机」才写入 Windows 凭据管理器。「恢复默认」会清除当前配置保存的地址和密钥，其他配置不受影响。离线模式不读写凭据。  
Preset URLs are conveniences, not endorsements. Each profile is isolated. Temporary keys stay in memory for the current session and clear when the endpoint changes. **保存到本机** stores credentials in Windows Credential Manager; **恢复默认** clears that profile's saved URL and key.

## 能测什么 · Capabilities

- **实时监控 / Live Monitor**：在 Codex、Claude CLI、Qoder、OpenCode 等数据源之间切换，查看生成速度、上下文使用、缓存、工具调用和异常。各客户端日志格式不同，缺测不等于零。 / Switch between Codex, Claude CLI, Qoder, OpenCode, and more to inspect throughput, context, cache, tool calls, and anomalies.
- **模型指纹与分组快照 / Fingerprints & Group Snapshots**：支持 Dubias / Pamela 模型身份盲测、五项联检、能力探针与按渠道隔离的分组模型信道快照对比。可导出记录并用 `python verify_report.py report.json` 校验。行为相似度不是模型身份认证，代理、采样与参考库覆盖都会影响判断。 / Compare model identity, 5-check verification, capability probes, and channel-isolated group/model snapshots. Verify exported reports with `python verify_report.py report.json`.
- **本地接入 / Local Integration**：支持手动 CLI 探针、桌面回采、可选回环代理和独立的 MCP 工具。协作页在离线模式展示示例；实时接入需要另行提供可信的本机服务配置。公开版不包含个人文件管理工作台或数据库。 / Supports manual CLI probes, desktop log harvesting, optional loopback proxy, standalone MCP tools, and read-only Superagent collaboration snapshots (`--live --superagent-config <path>`).

## 开发与许可 · Development & License

后端为 FastAPI + WebSocket，前端为原生 JS/CSS，无需前端构建。代码地图、可选路径变量、测试命令见[贡献指南](CONTRIBUTING.md)。  
FastAPI + WebSocket backend with vanilla JS/CSS frontend (no frontend build step). See [CONTRIBUTING.md](CONTRIBUTING.md) for the code map, environment variables, and test commands.

原创代码采用 [MIT](LICENSE)。随附的 PAMELA、Dubias、KBF 参考数据按[各自许可](app/data/THIRD_PARTY_NOTICES.md)分发。WebView2 SDK 和运行时不随仓库分发，相关条款见 [Microsoft WebView2 NuGet](https://www.nuget.org/packages/Microsoft.Web.WebView2/1.0.3179.45)。  
Original code is licensed under [MIT](LICENSE). Bundled PAMELA, Dubias, and KBF reference data follow [THIRD_PARTY_NOTICES.md](app/data/THIRD_PARTY_NOTICES.md). WebView2 SDK and runtime are distributed separately under [Microsoft WebView2 NuGet](https://www.nuget.org/packages/Microsoft.Web.WebView2/1.0.3179.45).
