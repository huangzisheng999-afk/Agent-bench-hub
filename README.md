# Agent Bench

本地运行的 AI 编程助手监控与模型评测工具。自动发现并统一观测本机各类桌面/CLI Agent 的生成速度、上下文占用、缓存命中与工具调用，也可以用可复现的盲测、多模态微媒体与上下文污染探针检验任意 API 端点的真实模型表现。

A local Windows dashboard for AI coding agents and a model evaluation workbench. Automatically discover and monitor local desktop/CLI agents in one window, and test any API endpoint with reproducible blind identification, multimodal micro-media, and context pollution probes.

**Windows x64 · 内置 Python 3.14 运行时 · 中文界面 · 支持离线演示与本机实时监控**　|　[English](README.en.md) · [贡献指南](CONTRIBUTING.md) · [数据与安全](SECURITY.md) · [Discord](https://discord.gg/BXmZNY89D) · QQ 群 `191095524`

![离线演示模式下的实时监控页（冬季雪天圣诞装扮）：输出速度、上下文占用、工具分布与会话健康](docs/monitor.png)

## 交流与反馈 · Community

- **QQ 群 / QQ Group**：`191095524`
- **Discord 频道 / Discord**：<https://discord.gg/BXmZNY89D>
- **Issues / PRs**：请在提交前先阅读[数据与安全](SECURITY.md)与[贡献指南](CONTRIBUTING.md)（请勿上传真实密钥、个人日志或本地数据库）。

## 下载安装包 · Download

- **Windows 安装包（免装 Python，推荐）**：在 [GitHub Releases](https://github.com/huangzisheng999-afk/Agent-bench-hub/releases/latest) 下载 `AgentBench-Setup-<版本>-win-x64.exe`；同一页面提供免安装便携版 ZIP（`AgentBench-<版本>-win-x64.zip`）、构建来源清单（`AgentBench-<版本>-provenance.json`）与纯 LF 校验清单 `SHA256SUMS.txt`。
- **零依赖自包含**：安装包与便携版 ZIP 均内置官方 **Python 3.14 x64 嵌入式运行时**、全部预装依赖与原生 WebView2 宿主，**无需提前安装 Python**。双击安装包会打开图形化安装向导，支持一键切换系统盘/非系统盘（如 `D:\AgentBench`）或浏览自定义目录，默认自动创建并刷新桌面快捷方式，之后双击桌面图标即可启动；应用内同时支持检查更新与安全卸载。
- **SmartScreen 与校验提示**：开源发布包目前未使用商业代码签名证书，首次运行 `.exe` 时 Windows Defender SmartScreen 可能弹出「Windows 已保护你的电脑」提示。建议先用 `Get-FileHash` 对照 `SHA256SUMS.txt` 核验哈希一致，再点击「更多信息 → 仍要运行」，或直接下载便携版 ZIP 解压后运行 `start-demo.cmd` / `start-live.cmd`。
- **安装安全保护**：仅需 Windows 10/11 x64（原生桌面窗口需系统自带 WebView2 Runtime；缺失时自动回退浏览器）。安装前会校验目标路径及全部上级目录，拒绝任何符号链接、junction、重解析点或同名普通文件；非空目录一律视为已有用户数据，不探测或覆盖原内容，自动安全隔离到同级新目录 `<原目录>-isolated-<时间>` 并保留原目录逐字节不变；桌面快捷方式同样绝不覆盖已有同名 `.lnk`。
- **源码本地打包**（输出到已被 Git 忽略的 `dist/`）：

```powershell
.\.venv\Scripts\python.exe -X utf8 tools\build_installer.py --with-embedded-python
```

将生成 `dist\AgentBench-Setup-<版本>-win-x64.exe`、`dist\AgentBench-<版本>-win-x64.zip` 与 `dist\SHA256SUMS.txt`，并通过内置发布门禁校验。本地构建需 64 位 Python 3.14；安装程序支持静默参数：`--quiet --install-dir <目录> --shortcut-dir <目录> --no-shortcut --no-launch --skip-deps`。

## 第一次运行 · Quick Start

准备好 Windows 10/11 x64、Git 和 64 位 Python 3.14。在 PowerShell 中运行：  
Requires Windows 10/11 x64, Git, and Python 3.14. Run in PowerShell:

```powershell
git clone https://github.com/huangzisheng999-afk/Agent-bench-hub.git
cd Agent-bench-hub
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -X utf8 run_demo.py --demo --browser
```

- **离线演示模式（`--demo` / `start-demo.cmd`）**：严格完全离线（含 `--capture`、`--smoke`），使用合成会话和内置参考库，**无需 API Key，不自动检查更新，也不会扫描本机 Agent、读写凭据或写入正式历史**；在 Demo 模式下手动点击「检查更新」不会发起外网请求，而是引导切换到实时模式（`--live`）或安装版。默认呈现冬季雪天与圣诞树装扮主题（可在「个性化」中随时切换季节、天气或开关圣诞装扮）。按 **Ctrl+C** 停止服务。
- **原生桌面窗口**：需要系统自带的 .NET Framework 4.8 编译器与 WebView2 Runtime。首次从源码运行需编译原生宿主（从 NuGet 获取并校验固定哈希的 WebView2 SDK），之后可直接双击 `start-demo.cmd` 或 `start-live.cmd`：

```powershell
.\host\build.ps1
.\.venv\Scripts\python.exe -X utf8 run_demo.py --demo
```

没有构建原生窗口时，启动器会自动回退浏览器。仅验证后端可用性可传入 `--smoke`。

## 本机实时监控与自定义 API · Live Mode & Custom Providers

> 请先阅读[数据与安全](SECURITY.md)，只在你信任的个人电脑上启用本机实时监控或主动探针。

- **安装版桌面启动（`--installed`）**：双击安装包创建的桌面快捷方式启动，**不加载演示样例数据**，默认启用只读的本机 Agent 自动发现与实时监控（read-only local agent discovery & live monitoring；`--smoke` 仅验证后端，不扫描本机也不联网检查更新）。交互启动后会在后台静默执行 **1 次** 非阻塞的 Agent Bench 版本更新检查（无更新或断网失败时不弹窗打扰）；若检测到新版本，会在侧边栏「检查更新」旁显示下载小图标（仅允许打开本项目 GitHub Releases 下载地址，浏览器无法自动打开时提供手动下载链接）。
- **源码/便携版实时模式（`--live` / `start-live.cmd`）**：与安装版同样启用只读本机实时监控及启动后单次静默更新检查：

```powershell
.\.venv\Scripts\python.exe -X utf8 run_demo.py --live
```

程序通过 **通用 Agent 发现引擎**（Windows 注册表、MSIX/WindowsApps、快捷方式、运行进程、PATH 与自定义便携扫描目录）自动识别本机已安装的桌面与 CLI Agent；未安装的客户端自动跳过，空残留目录不会误接入。点击右上角或侧边栏的「发现与路径设置」可管理扫描来源、添加便携目录、手动校验可执行路径或导出脱敏诊断报告。

### 配置自定义 API 进行模型评测

自 `1.2.0` 起，模型指纹不再硬编码第三方预设地址，全面改为**用户自定义接口管理**：

1. 打开「模型指纹」，点击左上角接口配置卡片，新增或切换自己的自定义 API 端点（支持完整 URL 如 `https://api.example.com/v1`，也支持直接填写本机端口快捷方式如 `11434` 或 `localhost:8080`）。
2. 选择协议（OpenAI Chat / Responses、Anthropic Messages 或 Gemini Native），按需输入 API Key（无需鉴权的本机服务可留空；非回环地址携带密钥时强制 HTTPS，并使用系统原生根证书 `truststore` + `certifi` 严格校验 TLS）。
3. 点击「拉取模型」并选择目标模型，也可按渠道建立分组与模型快照用于横向对比。目录查询独立计数（0 推理），不计入推理预算上限。
4. **监控异常定位与可控主动核查闭环（v1.3.0）**：
   - **监控异常定位 → 被动监控默认落点**：从监控页异常会话跳转至模型指纹时，仅通过零敏感字段的内存态 `MonitorEventRef`（30 分钟 TTL / 重启失效）默认落入「被动监控」并精准高亮对应 `agent:channel` 行（绝不自动发送推理请求；目标被筛选隐藏时不静默跳选第 0 行；支持一键返回监控原位置）。
   - **多候选显式确认**：从监控首次发起新检测且存在多个可用渠道/实例时，内联展开渠道消歧条，在显式选择渠道前禁用「开始检测」，绝不静默沿用上次已保存的 HTTP 服务商；选择自定义 HTTP 服务商时自动标记为「独立对照（`reference_only`）」。已在报告内发起的补测/复测直接绑定原报告，不重复消歧。
   - **计划变更门禁与断连恢复**：每次主动发送前须核对单次授权与五态费用口径（未知单价与 CLI 宿主内部请求数绝不显示「免费/0 元」）；若目录刷新、服务商修改、参考库更新/回退、画像覆盖或预算调整导致旧授权失效，后端拦截返回结构化 `planDiff`（0 外发）并在确认弹窗原地重算。执行中若 WS 断开或页面刷新，重连后自动回查进度或加载已落库结果，**绝不自动重跑**；取消仅停止未派发请求，在途分账守恒。
   - **只读三态差异解释与本地复核**：对比任意两份报告、对比历史基线或查看补测批次树时，只读展示三态可比性结论（`comparable` / `reference_only` / `insufficient_evidence`），**不可比或证据不足时不生成涨跌/退化结论**；四类增量补测挂载在原报告树下，整轮重测（`repeat`）另起独立新根。导出脱敏 JSON 报告后可在弹窗或通过 `python verify_report.py report.json` 完成本机 **L1 / L2 / 可选 L3** 复核。

> **明确边界与限制**：被动监控、页面跳转、目录刷新与断连恢复均**不自动发送推理请求**；`reference_only` 与 `insufficient_evidence` 仅作只读对照，**不构成模型退化或版本变更结论**；本地 L1/L2/L3 校验通过仅验证本机记录完整与评分可复现，**不等于供应商官方身份认证（本机无 L4 第三方采集证明）**。

临时密钥仅保留在当前会话内存中；只有主动点击「保存到本机」时，密钥才会写入当前 Windows 用户的凭据管理器（条目命名空间 `AgentBench/CustomProvider/v1/`）。离线演示模式不读写凭据。

![模型指纹页（离线演示模式）：自定义接口配置、五项联检与多模态/上下文污染探针入口](docs/providers.png)

## 核心能力 · Capabilities

- **实时监控与通用 Agent 发现 / Live Monitor & Universal Agent Discovery**：覆盖 20+ 常见桌面与 CLI 编程助手（Codex、Claude、Antigravity、Qoder、OpenCode、Cursor、Windsurf/Devin、CodeBuddy、WorkBuddy、Trae CN、DeepSeek Harness、Ollama、Gemini、Kimi 等），统一展示生成速度、上下文占比、缓存命中、工具调用分布与异常诊断，支持多实例切换与手动路径校正。
- **模型身份盲测、差异解释与本地复核 / Blind Identification, Read-Only Diff & Local Verification**：统一「模型指纹工作台」（检测与报告 / 历史与对比 / 被动监控 / 参考库与画像），内置 Dubias（NumPy 重排内核）、DeepSeek D2 实验引擎与 Pamela 行为参考集，支持监控异常定位与多候选显式确认、单次授权与计划变更对比、断连零重跑恢复、只读三态差异解释（`comparable` / `reference_only` / `insufficient_evidence`）、补测批次树以及导出脱敏 JSON 报告并通过 `python verify_report.py report.json` 进行本机 L1/L2/可选 L3 复核（离线复现见 `python evaluate_versions_offline.py`）。行为匹配与本地验签属于可复现辅助证据，**不等于供应商官方身份认证**。
- **特定模型多模态与上下文污染探针 / Multimodal & Context Pollution Probes**：按渠道隔离 `/models` 能力元数据并绑定预算计划，内置动态随机种子微媒体考题（PNG 空间几何、WAV 谐波音频、MP4 音画同步、矢量 PDF）与 C1–C6 非对抗上下文污染探针；针对不支持直接 HTTP 调用的桌面端客户端，提供「桌面黑洞」一键导出微媒体考题包并支持粘贴回复自动离线批改。
- **四季天气动效与雪天圣诞装扮 / Seasonal Weather & Snow Christmas Theme**：原生 Canvas + CSS 驱动的晴/多云/雨/雪四季视觉主题，冬季雪天默认开启圣诞树仪表盘与礼盒徽标装扮，支持一键切换或关闭。
- **本地扩展与生命周期 / Local Integration & App Lifecycle**：支持手动 CLI 探针、桌面回采、可选本机回环观察代理、独立 MCP 工具，以及持久化用户数据目录（`%LOCALAPPDATA%\AgentBench\data`）、应用内 GitHub Releases 更新检测与按边界安全卸载。

## 开发与许可 · Development & License

后端为 FastAPI + WebSocket，前端为原生 JS/CSS，无需前端构建步骤。代码地图、环境变量与完整测试命令见[贡献指南](CONTRIBUTING.md)。  
FastAPI + WebSocket backend with vanilla JS/CSS frontend (no frontend build step). See [CONTRIBUTING.md](CONTRIBUTING.md) for the code map, environment variables, and test commands.

原创代码采用 [MIT](LICENSE) 许可。随附的 PAMELA、Dubias、KBF 与微媒体原子参考数据按[第三方声明](app/data/THIRD_PARTY_NOTICES.md)及 `app/data/media_atoms/NOTICE.txt` 各自许可分发。WebView2 SDK 与运行时不随仓库分发，相关条款见 [Microsoft WebView2 NuGet](https://www.nuget.org/packages/Microsoft.Web.WebView2/1.0.3179.45)。
