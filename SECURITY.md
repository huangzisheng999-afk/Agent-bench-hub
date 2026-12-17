# Data handling · 数据与安全

**请勿把本工具暴露到公网、共享代理或不可信的多用户环境。** 主服务只绑定 127.0.0.1 的动态端口，限制浏览器来源，但不提供本机进程之间的用户隔离或登录认证。不要转发端口。

- 默认演示模式使用合成数据，不需要真实账号。请勿在演示、截图或录屏中输入真实密钥。
- `--live` 允许读取本机客户端状态、进程、配置与会话日志，可能显示项目名、文件路径、提示词、模型标识和调用信息。仅查看你有权访问的数据。主动 CLI 测试会启动本机程序并沿用其权限与登录状态。
- HTTP 请求可能发送题目、模型名和授权信息。只使用可信地址，非回环地址携带密钥时要求 HTTPS。按需保存时，地址和密钥成对写入当前 Windows 用户的 `AgentBench/OpenSource/v1/` 凭据条目，并非跨设备同步。浏览器扩展和同用户进程仍可能看到敏感信息。
- 本机观察代理是可选功能。启用后会处理经过它的请求与响应，包括认证头。只把自己的测试客户端指向它，并核对上游地址。参考库更新、天气定位、独立 MCP、协作服务都不是离线入门的必要条件。
- 主程序的评测记录使用临时目录；需要留存请退出前导出。异常退出可能留下临时文件。外观偏好、主动保存的凭据、独立 MCP 的本机数据及其他 CLI 自己写入的日志有不同生命周期。分享报告前逐项确认内容。
- Issues 和 PR 是公开的。请勿粘贴原始日志、凭据、配置、工单或真实会话。若曾泄露密钥，请先撤销并更换。

## Reporting

Use GitHub's private vulnerability reporting option if available. Otherwise open a minimal issue asking the maintainer for a private contact channel, without sensitive details. Include affected versions and a synthetic reproduction only in the private report.
