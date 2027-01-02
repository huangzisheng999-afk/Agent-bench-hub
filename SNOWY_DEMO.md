# Agent Bench · 极简动漫雪落 / Agent Bench 1.3.0 · Snowy Demo

Windows 10/11 x64 运行版。便携版/安装包已内置 Python 3.14 x64 运行时；从源码运行需要 Python 3.14 x64 与 Microsoft Edge WebView2 Runtime。解压到新的可写目录；不要在压缩包中直接运行。

1. 便携版或已安装版本直接双击 `start-demo.cmd` 即可离线体验；源码运行请先双击 `setup.cmd` 安装依赖到项目 `.venv`，看到 `SMOKE_OK`、`Ready` 后再启动。
2. 双击 `start-demo.cmd`（`--demo`），严格完全离线（与 `--capture`、`--smoke` 相同），默认冬季雪天（默认开启圣诞树仪表盘与礼盒徽标装扮，可在个性化面板随时取消）、合成会话、无须密钥，不扫描本机 Agent、不读写凭据也不联网；在 Demo 模式下点击「检查更新」不会联网，仅提示切换至实时模式（`--live`）或安装版。关闭原生窗口会停止本次后端，设置只在演示会话中生效。
3. 双击安装版桌面快捷方式（`--installed`）或主动选择 `start-live.cmd` / `--live` 才会读取本机 Agent 信息。安装版（`--installed`）与实时模式（`--live`）交互启动后会静默自动检查 1 次 Agent Bench 更新，发现新版本时在侧边栏「检查更新」旁显示下载小图标（下载地址严格限定为本项目 GitHub Releases；无更新或无网络时静默跳过，不弹窗打扰）。不要转发个人目录的 `appearance.json`、`custom_providers.json` 或任何数据文件，也不要把本地配置、数据库和缓存打进压缩包。

PowerShell 等价步骤：

    py -3.14 -m venv .venv
    .\.venv\Scripts\python.exe -m pip install --no-cache-dir -r requirements.txt
    .\.venv\Scripts\python.exe -B -X utf8 run_demo.py --smoke
    .\.venv\Scripts\python.exe -B -X utf8 run_demo.py --demo --weather snowy --season winter

可选集成不影响离线演示。自定义路径可通过应用内「发现与路径设置」管理，或通过 `AGENT_BENCH_QODER_EXE`、`AGENT_BENCH_NODE_EXE` 和 `AGENT_BENCH_<名称>_EXE` 设置；仅使用可信文件。Qoder SDK 需要 Node.js。拉取模型可再次点击取消，超时后可重试。

开发者验证（完整源码包）：另装 Node.js 24 和 Edge；先运行 `host\build.ps1` 编译本地 WebView2 宿主，再用 `.venv` 解释器安装 `-r requirements-dev.txt` 并运行 `python verify_offline.py`。`python tools/build_installer.py --with-embedded-python` 可构建内置 Python 3.14 运行时的 Windows 安装包，不会复制用户配置。

模型匹配为基于参考样本的辅助判断，不是供应商官方身份认证。从监控异常跳转至模型指纹默认落入被动监控视图（零自动推理），首次主动核查多候选渠道须显式确认，执行前校验单次授权与计划变更（`planDiff`），断连与刷新后自动回查结果且绝不自动重跑；差异解释区分 `comparable` / `reference_only` / `insufficient_evidence`（不可比不算退化）。六题少于四题有效或数列重复不能确认，部分有效仅供复核；越界信号禁止确认及快照。报告可在界面或通过 `verify_report.py` 在本地完成 L1 / L2 / 可选 L3 复核（本机无 L4 第三方采集证明）。内置资料说明见 `app/data`。
