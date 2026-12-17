# Agent Bench

本地运行的 AI 编程助手监控与模型评测工具。把不同客户端的会话速度、上下文、缓存与工具调用放在一个窗口里看，也可以用同一组题对照两个 API 的表现。

**Windows x64 · Python 3.14 · 中文界面 · 默认离线**　|　[English](README.en.md) · [贡献指南](CONTRIBUTING.md) · [数据与安全](SECURITY.md)

![从离线样例生成的实时监控页：模型速度、上下文、缓存和工具调用](docs/monitor.png)

## 第一次运行

准备好 Windows 10/11、Git 和 64 位 Python 3.14。在 PowerShell 中运行：

```powershell
git clone https://github.com/huangzisheng999-afk/Agent-bench-hub.git
cd Agent-bench-hub
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -X utf8 run_demo.py --browser
```

安装依赖后，无需 API Key 即可体验。默认打开本地浏览器，使用模拟会话和离线参考样本。点「模型指纹 → 模型身份盲测 → 六项联检」查看逐项依据。按 **Ctrl+C** 停止服务；只关浏览器标签页不会退出服务。

想用独立桌面窗口？需要系统自带的 .NET Framework 4.8 编译器与 WebView2 Runtime。首次运行以下命令，从 NuGet 获取并校验固定版本的 WebView2 SDK，然后在本地构建。之后可直接双击 `start-demo.cmd`。

```powershell
.\host\build.ps1
.\.venv\Scripts\python.exe -X utf8 run_demo.py --demo
```

没有构建原生窗口时，启动器会自动使用浏览器。只检查后端可用性可传入 `--smoke`。

## 使用自己的 API

真实模式会读取本机支持的客户端配置与会话日志。请先阅读[数据边界](SECURITY.md)，只在你信任的电脑上启用：

```powershell
.\.venv\Scripts\python.exe -X utf8 run_demo.py --live
```

1. 打开「模型指纹」，点击左上角的服务商卡片，选择 **OpenCode Go**、**D1 API** 或 **自定义配置**。
2. 在「模型身份盲测」或「能力与缓存」里选 HTTP 和协议。检查接口地址，按需修改并输入 API Key。先点「拉取模型」，再选择目标模型。
3. 手动开始评测。拉取列表、运行探针和联检会向所选服务发请求，**可能产生费用**。没有密钥也能测试无需认证的本地服务。

![D1 API 的独立地址、密钥、恢复默认与本机保存入口，截图为离线模式](docs/providers.png)

| 配置 | 初始地址 |
| --- | --- |
| OpenCode Go · Chat / Responses | `https://opencode.ai/zen/go/v1` |
| OpenCode Go · Messages | `https://opencode.ai/inference/go/anthropic/v1` |
| D1 API | `https://d1api.xin/v1` |
| 自定义配置 | 留空，例如填入 `http://127.0.0.1:11434/v1` |

地址只是便捷预设，不代表背书或可用性保证。各行有独立配置。临时密钥只在当前页面使用；改地址会清空密钥。点击「保存到本机」才写入 Windows 凭据管理器。「恢复默认」会清除当前配置保存的地址和密钥，其他配置不受影响。离线模式不读写凭据。

## 能测什么

- **实时监控**：在 Codex、Claude CLI、Qoder、OpenCode 等数据源之间切换，查看生成速度、上下文使用、缓存、工具调用和异常。各客户端日志格式不同，缺测不等于零。
- **模型指纹**：比较模型家族、版本、混合路由、推理、工具与缓存信号。可复用题目进行对照，或导出记录后用 `python verify_report.py report.json` 检查。行为相似度不是模型身份认证，代理、采样和参考库覆盖都会影响判断。
- **本地接入**：支持手动 CLI 探针、桌面回采、可选回环代理和独立的 MCP 工具。协作页在离线模式展示示例；实时接入需要另行提供可信的本机服务配置。公开版不包含个人文件管理工作台或数据库。

## 开发与许可

后端为 FastAPI + WebSocket，前端为原生 JS/CSS，无需前端构建。代码地图、可选路径变量、测试命令见[贡献指南](CONTRIBUTING.md)。

原创代码采用 [MIT](LICENSE)。随附的 PAMELA、Dubias、KBF 参考数据按[各自许可](app/data/THIRD_PARTY_NOTICES.md)分发。WebView2 SDK 和运行时不随仓库分发，相关条款见 [Microsoft WebView2 NuGet](https://www.nuget.org/packages/Microsoft.Web.WebView2/1.0.3179.45)。
