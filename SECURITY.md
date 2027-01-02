# Data handling · 数据与安全

**请勿把本工具暴露到公网、共享代理或不可信的多用户环境。** 主服务只绑定 127.0.0.1 的动态端口，限制浏览器来源，但不提供本机进程之间的用户隔离或登录认证。不要转发端口。

- 默认演示模式（`--demo` / `start-demo.cmd`）以及 `--capture` / `--smoke` 严格完全离线并使用合成数据，不需要真实账号，不自动或手动外联检查更新，也不会扫描本机 Agent、读写凭据或写入正式历史；Demo 模式下手动点击「检查更新」仅引导切换至实时模式（`--live`）或安装版。请勿在演示、截图或录屏中输入真实密钥。
- 安装版桌面启动（`--installed`）与实时模式（`--live` / `start-live.cmd`）允许只读检测本机客户端安装状态、进程、配置与会话日志，可能显示项目名、文件路径、提示词、模型标识和调用信息；交互启动后会在后台静默执行 1 次非阻塞的 Agent Bench 版本检查（仅请求本项目 GitHub Releases API，无更新或断网失败时不弹窗打扰；发现新版本时在侧边栏「检查更新」旁展示下载小图标，且下载地址严格校验为本项目 GitHub Releases 白名单）。仅在信任的个人电脑上查看你有权访问的数据。主动 CLI 探针会启动本机程序并沿用其权限与登录状态。
- HTTP 请求可能发送题目、模型名和授权信息。只使用可信地址，非回环地址携带密钥时强制要求 HTTPS，并始终启用严格 TLS 证书校验（优先使用系统原生信任库 `truststore`，缺失根证书时仅安全回退至 `certifi`，绝不禁用证书校验）。按需保存到本机时，密钥写入当前 Windows 用户的 `AgentBench/CustomProvider/v1/` 凭据条目，端点元数据存于本地配置，并非跨设备同步。浏览器扩展和同用户进程仍可能看到敏感信息。
- **监控跳转脱敏与零自动外发边界（v1.3.0）**：从监控页跳转至模型指纹工作台仅传递内存态、脱敏后的 `MonitorEventRef`（仅含 agent、端别线索、脱敏时间与模型名、异常类型枚举及 30 分钟 TTL，绝不包含 `session_id`、文件路径、窗口标题、项目路径、错误堆栈、提示词或密钥，不写入 SQLite/URL/localStorage，后端重启即失效）。被动监控、跳转定位、目录查询、断连重连与页面刷新均**不会自动发送任何推理请求**；多候选渠道必须由用户显式选择确认，执行前强制单次授权与计划变更（`planDiff`）校验；取消仅停止未派发请求，断连恢复严格零自动重跑。
- **解释与验签边界**：差异解释视图为只读分析，`reference_only` 与 `insufficient_evidence` 状态不构成退化或版本变更结论；本地 L1 / L2 / 可选 L3 复核（UI 与 `verify_report.py`）仅校验本机报告摘要、协议封存与可复现评分，**不等于供应商官方身份认证**，本机自测不支持 L4 第三方不可否认采集证明。
- 本机观察代理是可选功能。启用后会处理经过它的请求与响应，包括认证头。只把自己的测试客户端指向它，并核对上游地址。参考库更新、天气定位、检查更新、独立 MCP 都不是离线演示的必要条件。
- 离线演示与冒烟模式使用临时目录；安装版/实时模式默认将评测历史、画像覆盖与应用设置持久化保存在 `%LOCALAPPDATA%\AgentBench\data`（指定 `AGENT_BENCH_HOME` 时保存在其 `data` 子目录）。应用内卸载默认保留持久数据目录，勾选清除时也仅移除已识别的 Agent Bench 数据文件，不对数据目录执行递归删除。主动保存的凭据、独立 MCP 的本机数据及其他 CLI 自己写入的日志有不同生命周期；分享报告或导出诊断前请逐项确认内容。
- Issues 和 PR 是公开的。请勿粘贴原始日志、凭据、配置、工单或真实会话。若曾泄露密钥，请先撤销并更换。

## Reporting

Use GitHub's private vulnerability reporting option if available. Otherwise open a minimal issue asking the maintainer for a private contact channel, without sensitive details. Include affected versions and a synthetic reproduction only in the private report.
