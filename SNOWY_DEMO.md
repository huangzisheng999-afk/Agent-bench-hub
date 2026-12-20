# Agent Bench · 极简动漫雪落 / Agent Bench 1.1.0 · Snowy Demo

Windows 10/11 x64 源码试用版。需要 Python 3.14 x64（py -3.14 或 PATH 的 python）、Tk、Microsoft Edge WebView2 Runtime。解压到新的可写目录；不要在压缩包中或旧版本上直接运行。

1. 首次双击 setup.cmd。联网按 requirements.txt 安装依赖到项目 .venv；看到 SMOKE_OK、Ready 后再启动。若有报错，请保留控制台输出。不要用管理员权限运行。
2. 双击 start-demo.cmd，默认离线、冬季雪天、合成会话、无须密钥。关闭原生窗口会停止本次后端。设置只在演示会话中生效。
3. 只有主动选择 start-live.cmd 或 --live 才读取本机 Agent 信息。不要转发个人目录的 appearance.json、custom_providers.json 或任何数据文件。不要把本地配置、数据库和缓存打进压缩包。

PowerShell 等价步骤：

    py -3.14 -m venv .venv
    .\.venv\Scripts\python.exe -m pip install --no-cache-dir -r requirements.txt
    .\.venv\Scripts\python.exe -B -X utf8 run_demo.py --smoke
    .\.venv\Scripts\python.exe -B -X utf8 run_demo.py --demo --weather snowy --season winter

可选集成不影响离线演示。自定义路径通过 AGENT_BENCH_HUB_PROVIDER、AGENT_BENCH_SUPERAGENT_CONFIG、AGENT_BENCH_QODER_EXE、AGENT_BENCH_NODE_EXE 和 AGENT_BENCH_<名称>_EXE 设置。仅使用可信文件，BenchLink 摘要不一致时不要绕过检查。Qoder SDK 需要 Node.js。拉取模型可再次点击取消，超时后可重试。

开发者验证（完整源码包）：另装 Node.js 24 和 Edge；先运行 host\build.ps1 编译本地 WebView2 宿主，再用 .venv 解释器安装 -r requirements-dev.txt 并运行 python verify_offline.py。它会重新采集实际 WebView2 夹具并执行全部 pytest。真实 BenchLink 集成仅在有外部已钉扎接口时执行。独立界面回归：verify_controls.py、verify_collab_ui.py、verify_focus.py、verify_instruments.py review。请在隔离副本进行；生成程序会更新本地设计稿。python build_release.py 输出新白名单包，不会复制用户配置。

模型匹配为基于参考样本的辅助判断，不是身份保证。六题少于四题有效或数列重复不能确认，部分有效仅供复核；越界信号禁止确认及快照。报告用 verify_report.py 在本地校验。内置资料说明见 app/data。
