# Contributing · 参与开发

请用合成数据复现问题。Windows x64 / Python 3.14 是当前验证目标。先按 README 创建虚拟环境，再在仓库根目录运行：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -X utf8 -m pytest -q
.\.venv\Scripts\python.exe -X utf8 run_demo.py --smoke
.\.venv\Scripts\python.exe -X utf8 tools/check_release.py
```

测试需要可用的本机回环端口，不需要供应商密钥。发布检查读取 Git 暂存区而非工作区，检查常见隐私文件、疑似密钥和 6 份参考数据的 SHA-256，不能代替人工审查。更新数据时请一并核对来源、许可、摘要和回归结果。CI 另外使用 Node.js 做语法检查，并编译原生窗口。

## 代码地图

- `run_demo.py` 决定启动模式，`backend_server.py` 组织临时会话、API、WebSocket 与前端资源。
- `app/offline_fixtures.py` 提供模拟数据。添加客户端时，把真实日志裁减成最小的虚构示例，勿提交日志原件。
- `app/live_agents.py`、`app/live_monitor.py`、`app/bench_core.py` 负责日志适配、指标与模型配置。
- `provider_presets.py` 统一管理供应商地址、密钥与存储槽；`app/probe_runner.py`、`app/model_identifier.py`、`app/six_checks.py` 负责请求、匹配与判分。
- `web/` 包含界面；`host/` 是可选的 Windows 原生窗口。界面改动请附带离线截图，并验证窄窗口和键盘操作。

## 可选配置

如果程序安装位置非标准，可在启动前设置进程级环境变量。Pi 使用目录 `AGENT_BENCH_PI_ROOT`，其余使用可执行文件路径：`AGENT_BENCH_QODER_EXE`、`AGENT_BENCH_WORKBUDDY_EXE`、`AGENT_BENCH_WORKBUDDY_AI_EXE`、`AGENT_BENCH_ZCODE_EXE`、`AGENT_BENCH_DSH_EXE`。只指定可信程序。

`--live --superagent-config <path>` 只在显式提供本地配置时启用协作服务读取。无需该服务即可单独运行 Agent Bench。IP 天气查询另需 `--live --geo`，也可以用 `--weather sunny` 固定效果。

## Pull requests

Explain the user-visible change and how you tested it. Use fictional keys and localhost fixtures. Never submit credentials, proprietary session files, generated SDK binaries or unsanitized screenshots.
