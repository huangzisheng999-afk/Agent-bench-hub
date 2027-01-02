# Contributing · 参与开发

请用合成数据复现问题。Windows x64 / Python 3.14 是当前验证目标。先按 README 创建虚拟环境，再在仓库根目录运行：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -X utf8 -m pytest -q
.\.venv\Scripts\python.exe -X utf8 run_demo.py --smoke
.\.venv\Scripts\python.exe -X utf8 tools/check_release.py
python.exe -X utf8 tools/build_installer.py --skip-host
```

安装包构建输出到已被 Git 忽略的 `dist/`（含安装包 EXE、便携 ZIP、`AgentBench-<版本>-provenance.json` 来源清单与 `SHA256SUMS.txt`）。测试需要可用的本机回环端口，不需要供应商密钥。发布检查读取 Git 暂存区而非工作区，检查常见隐私文件、疑似密钥和 `tools/banks.json` 中登记的全部参考数据（当前共 10 份，以清单为准）的 SHA-256，不能代替人工审查。更新数据时请一并核对来源、许可、摘要和回归结果。CI 另外使用 Node.js 做语法检查，并编译原生窗口；发布工作流将 `workflow_dispatch` 候选验证与公开发布严格分离：公开发布仅允许标签全名严格等于 `refs/tags/v<APP_VERSION>`（阻止 `v*-rc*` 等预发或失配标签），经由 GitHub `release` 环境人工批准门禁后，再将已通过动态 `release-files.txt` 全量核验与净机 E2E 的同一份资产（含来源清单与校验文件）发布到 GitHub Release。

## 图标规范与测试验收要求

项目同时维护两套品牌图标，**不可混用或互相覆盖**：

- **详细图标**（多环仪表盘 + 指针，高细节，适合大尺寸展示）：
  - 文件：`installer/AgentBench.ico`（安装器构建时复制为安装根目录 `AgentBench.ico`；源码运行下保留在 `installer/AgentBench.ico`）。
  - 使用位置：**桌面快捷方式 / 开始菜单快捷方式**（`installer_support.py`、`installer/AgentBenchInstaller.cs`）与安装向导程序图标。
- **极简图标**（分段外弧 + 简洁内弧指针，小尺寸清晰度优先）：
  - 文件：`app/agent-bench.ico`（含 16/24/32/48/64/128/256 多分辨率帧）与透明底 `web/agent-bench-icon.png`。
  - 使用位置：
    - 窗口左上角侧边栏品牌标识（`Agent Bench` 左侧）：`web/agent-bench-icon.png`；
    - Windows **任务栏 / 窗口图标**（`run_demo.py --icon`、`app/app.py`、`host/BenchWebViewHost.exe` 内嵌 `/win32icon`）：`app/agent-bench.ico`；
    - 浏览器标签页 `/favicon.ico`：`app/agent-bench.ico`。

**测试与验收清单**：

1. **文件分离校验**：确认 `installer/AgentBench.ico`（详细图标）与 `app/agent-bench.ico`（极简图标）内容不同，且均为有效的多分辨率 `.ico`（至少包含 16、32、48、256 尺寸）。
2. **快捷方式验收**：检查桌面快捷方式的 `IconLocation` 指向 `AgentBench.ico`（安装版根目录）或 `installer/AgentBench.ico`（源码运行），桌面显示为**详细图标**。
3. **运行界面与任务栏验收**：重启应用（如修改了 `host/build.ps1` 需先关闭运行中的窗口并重新执行 `.\host\build.ps1`），目视确认两处均显示为**极简图标**：
   - 应用窗口左上角 `Agent Bench` 左侧图标；
   - Windows 任务栏中正在运行的 `Agent Bench` 窗口图标。
4. **自动化回归**：运行 `pytest -q tests_release.py`（含 `test_icon_assignment_contract` 与 `test_favicon_assets_and_empty_home`）。

## 代码地图

- `run_demo.py` 决定启动模式，`backend_server.py` 组织临时会话、API、WebSocket 与前端资源。
- `version.py` 保存版本号；`installer_support.py` 提供安装包下载入口与桌面快捷方式创建；`tools/build_installer.py` 与 `installer/AgentBenchInstaller.cs` 生成 Windows 安装包。界面侧边栏提供「下载安装包」和「创建桌面快捷方式」入口。
- `app/offline_fixtures.py` 提供模拟数据。添加客户端时，把真实日志裁减成最小的虚构示例，勿提交日志原件。
- `app/live_agents.py`、`app/live_monitor.py`、`app/bench_core.py`、`app/agent_discovery/` 负责通用 Agent 发现、日志适配、指标与模型配置。
- `provider_presets.py` 统一管理用户自定义接口配置、密钥与凭据存储；`app/tls_http.py` 负责严格 TLS 校验；`app/probe_runner.py`、`app/model_identifier.py`、`app/six_checks.py`、`app/specific_probes.py`、`app/media_oracles.py`、`app/context_pollution.py` 负责请求、盲测匹配、多模态与上下文污染探针及判分。
- `web/` 包含界面（含 `web/discovery.js` 通用发现设置、`web/blackhole.js` 桌面黑洞、`web/snow.js` 雪天与圣诞装扮）；`host/` 是可选的 Windows 原生窗口。界面改动请附带离线截图，并验证窄窗口和键盘操作。

## 可选配置

如果程序安装位置非标准，可在启动前设置进程级环境变量。Pi 使用目录 `AGENT_BENCH_PI_ROOT`，其余使用可执行文件路径：`AGENT_BENCH_QODER_EXE`、`AGENT_BENCH_WORKBUDDY_EXE`、`AGENT_BENCH_WORKBUDDY_AI_EXE`、`AGENT_BENCH_ZCODE_EXE`、`AGENT_BENCH_DSH_EXE`。只指定可信程序。

实时模式会自动识别本机 Agent：找到可执行文件（标准安装目录、上述路径变量或 PATH 中的 CLI），或本地数据/配置目录确实包含实际文件（空目录/仅目录残留不算；根目录本身可为链接，但内部软链接、Windows 目录联接及其他重解析点不会被跟随）时视为本地已存在并接入。`AGENT_BENCH_<AGENT>_ROOT`（如 `AGENT_BENCH_QODER_ROOT`）只替换数据目录，不会屏蔽已存在的可执行文件或 PATH CLI；均不存在则跳过，不扫描也不展示，单项刷新同样受可用集合限制。CLI 探针选项与模型卡片的“已安装”状态取决于是否存在可执行文件或 PATH CLI，仅有本地数据不会让探针显示可用。识别逻辑在 `app/bench_core.py` 的 `agent_installed()`/`cli_available()`/`has_local_data()` 与 `app/live_agents.py` 的 `discover_adapters()`。

IP 天气查询另需 `--live` 模式开启自动同步，也可以用 `--weather sunny` 固定效果。

自动化验证可通过进程级环境变量 `AGENT_BENCH_PORT` 指定本地回环端口，并用 `AGENT_BENCH_NO_BROWSER=1` 抑制自动打开浏览器（界面 HTTP 服务仍会启动）。Windows 安装包统一要求 64 位 Python 3.14：安装器在任何写入或执行前拒绝任何包含符号链接/junction/重解析点的路径，也不信任 `install-manifest.json` 等可复制标记；非空目录不改动、不探测、不执行已有 `.venv`，而是隔离到同级新目录并保留原目录。安装器只探测可信的标准 Python 3.14 安装位置，绝不执行 PATH、`py` 启动器、任意 `--python` 路径或旧环境中的解释器；候选路径在任何探测/执行前排除原安装目录、旧虚拟环境（`.venv`、`Scripts`，以及任意上级目录中的 `pyvenv.cfg`/`conda-meta` 标记）、当前目录和环境变量排除目录。探针与依赖操作使用隔离的最小环境及独立安全工作目录，避免从不可信目录或 `PYTHON*`/`VENV` 环境变量加载模块。快捷方式创建（安装器与 `installer_support.py`）同样在写入前校验各级路径并选择、验证实际备用文件名，拒绝 junction/链接、目录重叠和目录/链接型同名目标；不依据描述或参数等易伪造元数据判断归属，也不覆盖任何已存在的同名或备用名 `.lnk`，已有普通文件全部保留并改用安全新名称，以不覆盖方式提交、回读校验并把实际路径写入 `install-info.json`；`shortcut_status` 返回实际校验到的路径/状态，`installer_support.py` 还保护 `install-info.json` 记录的原安装目录。`--with-wheels` 用实际 64 位 Python 3.14 的 `packaging.tags.sys_tags` 校验 wheel 标签，并用真实 pip 离线 `--dry-run` 解析校验 requirements 完整依赖；缺失/损坏/标签不兼容的缓存不会被修改，也不会触发隐式下载，`--refresh-wheels` 仅在临时下载并通过完整校验后原子替换缓存。

## Pull requests

Explain the user-visible change and how you tested it. Use fictional keys and localhost fixtures. Never submit credentials, proprietary session files, generated SDK binaries or unsanitized screenshots.
