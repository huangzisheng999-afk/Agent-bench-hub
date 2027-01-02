# Data handling · 数据与安全

**请勿把本工具暴露到公网、共享代理或不可信的多用户环境。** 主服务只绑定 127.0.0.1 的动态端口，限制浏览器来源，但不提供本机进程之间的用户隔离或登录认证。不要转发端口。

- 默认演示模式（`--demo` / `start-demo.cmd`）以及 `--capture` / `--smoke` 严格完全离线并使用合成数据，不需要真实账号，不自动或手动外联检查更新，也不会扫描本机 Agent、读写凭据或写入正式历史；Demo 模式下手动点击「检查更新」仅引导切换至实时模式（`--live`）或安装版。请勿在演示、截图或录屏中输入真实密钥。
- 安装版桌面启动（`--installed`）与实时模式（`--live` / `start-live.cmd`）允许只读检测本机客户端安装状态、进程、配置与会话日志，可能显示项目名、文件路径、提示词、模型标识和调用信息；交互启动后会在后台静默执行 1 次非阻塞的 Agent Bench 版本检查（仅请求本项目 GitHub Releases API，无更新或断网失败时不弹窗打扰；发现新版本时在侧边栏「检查更新」旁展示下载小图标，且下载地址严格校验为本项目 GitHub Releases 白名单）。仅在信任的个人电脑上查看你有权访问的数据。主动 CLI 探针会启动本机程序并沿用其权限与登录状态。
- HTTP 请求可能发送题目、模型名和授权信息。只使用可信地址，非回环地址携带密钥时强制要求 HTTPS，并始终启用严格 TLS 证书校验（优先使用系统原生信任库 `truststore`，缺失根证书时仅安全回退至 `certifi`，绝不禁用证书校验）。按需保存到本机时，密钥写入当前 Windows 用户的 `AgentBench/CustomProvider/v1/` 凭据条目，端点元数据存于本地配置，并非跨设备同步。浏览器扩展和同用户进程仍可能看到敏感信息。
- 本机观察代理是可选功能。启用后会处理经过它的请求与响应，包括认证头。只把自己的测试客户端指向它，并核对上游地址。参考库更新、天气定位、检查更新、独立 MCP 都不是离线演示的必要条件。
- 离线演示与冒烟模式使用临时目录；安装版/实时模式默认将评测历史、画像覆盖与应用设置持久化保存在 `%LOCALAPPDATA%\AgentBench\data`（指定 `AGENT_BENCH_HOME` 时保存在其 `data` 子目录）。应用内卸载默认保留持久数据目录，勾选清除时也仅移除已识别的 Agent Bench 数据文件，不对数据目录执行递归删除。主动保存的凭据、独立 MCP 的本机数据及其他 CLI 自己写入的日志有不同生命周期；分享报告或导出诊断前请逐项确认内容。
- Issues 和 PR 是公开的。请勿粘贴原始日志、凭据、配置、工单或真实会话。若曾泄露密钥，请先撤销并更换。

## Reporting

Use GitHub's private vulnerability reporting option if available. Otherwise open a minimal issue asking the maintainer for a private contact channel, without sensitive details. Include affected versions and a synthetic reproduction only in the private report.
