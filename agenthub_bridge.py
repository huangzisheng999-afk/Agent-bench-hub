"""Isolated AgentHub BenchLink bridge for Agent Bench Moss & Stone WebView2 UI.

- Live mode: strictly calls AGENT_BENCH_HUB_PROVIDER after verifying
  its pinned SHA-256 digest, with a sanitized environment allow-list and no shell.
- Demo / Smoke / Capture mode: runs completely offline against rich deterministic
  in-memory fixtures; never reads production databases or mutates BenchLink/links.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone, timedelta
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from typing import Any
import uuid


PROVIDER = Path(os.environ.get('AGENT_BENCH_HUB_PROVIDER') or
                Path.home() / 'AgentHub/Manager/BenchLink/provider.py')
LINK_HASH = "f767ee2e6b8eb420977d1f35532c24d49fd56646d0ef77ae9a334d26091747b8"
SAFE_ENV_KEYS = frozenset({
    "SYSTEMROOT", "WINDIR", "USERPROFILE", "HOMEDRIVE", "HOMEPATH",
    "LOCALAPPDATA", "APPDATA", "TEMP", "TMP", "SYSTEMDRIVE", "PROGRAMDATA",
})
TZ_CN = timezone(timedelta(hours=8))

# Map Bench agent keys -> AgentHub source labels
BENCH_TO_HUB_AGENT = {
    "codex": "Codex",
    "claude": "Claude",
    "gemini": "Gemini",
    "antigravity": "Gemini",
    "qoder": "Qoder",
    "trae-cn": "Trae CN",
    "workbuddy": "WorkBuddy",
    "workbuddy-ai": "WorkBuddy AI",
    "pi": "Pi",
    "cline": "Cline",
    "zcode": "ZCode",
    "dsh": "DeepSeek Harness",
    "opencode": "OpenCode",
}


def _python_exe() -> Path:
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        cand = exe.with_name("python.exe")
        if cand.is_file():
            return cand
    return exe


class OfflineHubFixture:
    """Deterministic in-memory AgentHub dataset for --demo, --smoke, and --capture."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.stamp = "2026-12-15T00:05:12+08:00"
        self.projects = {
            "PRJ-001": {
                "id": "PRJ-001", "name": "AgentBench", "stage": "多版本",
                "category": "软件与评测", "p0": 7,
                "path": "D:\\agent-bench",
                "stats": [224, 377_482_110, 141],
            },
            "PRJ-006": {
                "id": "PRJ-006", "name": "Agent 文件资产管理", "stage": "基线",
                "category": "管理索引", "p0": 3,
                "path": "D:\\AgentHub\\Manager",
                "stats": [158, 50_421_880, 155],
            },
            "PRJ-003": {
                "id": "PRJ-003", "name": "桌面文档翻译工具", "stage": "桌面入口",
                "category": "本地工具", "p0": 14,
                "path": "D:\\codex_output\\2026-11-04\\ni\\outputs\\DocTranslator",
                "stats": [133, 9_440_557, 60],
            },
            "PRJ-004": {
                "id": "PRJ-004", "name": "微信机器人与本地接口", "stage": "桌面入口",
                "category": "本地工具", "p0": 17,
                "path": "D:\\AI\\wechat-ai-bot",
                "stats": [84, 83_102_910, 82],
            },
            "PRJ-015": {
                "id": "PRJ-015", "name": "信用卡违约可视化", "stage": "项目位置",
                "category": "课程与研究", "p0": 0,
                "path": "D:\\Gemini\\可视化作业1_信用卡违约分析",
                "stats": [23, 27_663_050, 8],
            },
            "NEW": {
                "id": "NEW", "name": "待归属", "stage": "待核",
                "category": "待核", "p0": 0,
                "path": "",
                "stats": [213, 216_380_084, 5],
            },
        }
        self.units = [
            {
                "id": "UNIT-6C9ECFEA81F4", "name": "Exp4_SeasonalMarket",
                "unit": "D:\\Gemini\\Exp4_SeasonalMarket", "agent": "Gemini",
                "projects": ["NEW"], "n": 213, "outputs": 4, "verified": 0,
                "ts": 1797254400000000000, "modified": "2026-12-14 21:20",
                "stage": "新候选",
            },
            {
                "id": "UNIT-A1B2C3D4E5F6", "name": "AgentHub_Manager_23",
                "unit": "D:\\codex_output\\2026-12-14\\hub\\outputs", "agent": "Codex",
                "projects": ["PRJ-006"], "n": 158, "outputs": 155, "verified": 6,
                "ts": 1797264000000000000, "modified": "2026-12-15 00:01",
                "stage": "有登记交付",
            },
            {
                "id": "UNIT-B7C8D9E0F1A2", "name": "bench-moss-stone-ui",
                "unit": "D:\\agent-bench\\demos\\complete-weather-ui", "agent": "Codex",
                "projects": ["PRJ-001"], "n": 224, "outputs": 141, "verified": 4,
                "ts": 1797261000000000000, "modified": "2026-12-14 23:10",
                "stage": "有交付线索",
            },
            {
                "id": "UNIT-C3D4E5F6A7B8", "name": "DocTranslator_RC3",
                "unit": "D:\\codex_output\\2026-11-04\\ni\\outputs\\DocTranslator", "agent": "Codex",
                "projects": ["PRJ-003"], "n": 133, "outputs": 60, "verified": 2,
                "ts": 1797192000000000000, "modified": "2026-12-14 04:00",
                "stage": "有交付线索",
            },
            {
                "id": "UNIT-D4E5F6A7B8C9", "name": "wechat-ai-bot-pack",
                "unit": "D:\\WorkBuddy-CN\\outputs\\2026-11-16_微信bot分享包", "agent": "WorkBuddy CN",
                "projects": ["PRJ-004"], "n": 84, "outputs": 82, "verified": 1,
                "ts": 1796587200000000000, "modified": "2026-12-07 04:00",
                "stage": "近期有修改",
            },
            {
                "id": "UNIT-E5F6A7B8C9D0", "name": "可视化作业1_信用卡违约分析",
                "unit": "D:\\Gemini\\可视化作业1_信用卡违约分析", "agent": "Gemini",
                "projects": ["PRJ-015"], "n": 23, "outputs": 8, "verified": 0,
                "ts": 1794513600000000000, "modified": "2026-11-13 04:00",
                "stage": "近期未见更新",
            },
        ]

        raw_files = [
            ("AgentHub_2.3_验收报告.md", "D:\\codex_output\\2026-12-14\\hub\\outputs\\AgentHub_2.3_验收报告.md",
             194_320, "2026-12-15 00:01", "交付", "PRJ-006", "Codex", "verified", True, "UNIT-A1B2C3D4E5F6", "文档"),
            ("bench-moss-stone-ui.penpot", "D:\\agent-bench\\demos\\complete-weather-ui\\bench-moss-stone-ui.penpot",
             684_977, "2026-12-14 23:10", "交付", "PRJ-001", "Codex", "verified", True, "UNIT-B7C8D9E0F1A2", "图像与设计"),
            ("Exp4_季节市场预测模型.ipynb", "D:\\Gemini\\Exp4_SeasonalMarket\\outputs\\Exp4_季节市场预测模型.ipynb",
             1_284_510, "2026-12-14 21:20", "交付", "NEW", "Gemini", "", False, "UNIT-6C9ECFEA81F4", "代码与网页"),
            ("seasonal_metrics.csv", "D:\\Gemini\\Exp4_SeasonalMarket\\outputs\\seasonal_metrics.csv",
             418_290, "2026-12-14 21:14", "交付", "NEW", "Gemini", "draft", True, "UNIT-6C9ECFEA81F4", "表格与数据"),
            ("settings.py", "D:\\WorkBuddy-CN\\outputs\\2026-11-16_微信bot分享包\\build\\bot\\微信AI机器人\\settings.py",
             14_820, "2026-12-14 18:42", "交付", "PRJ-004", "WorkBuddy CN", "verified", True, "UNIT-D4E5F6A7B8C9", "代码与网页"),
            ("DocTranslator_使用说明.pdf", "D:\\codex_output\\2026-11-04\\ni\\outputs\\DocTranslator\\DocTranslator_使用说明.pdf",
             982_412, "2026-12-14 17:39", "交付", "PRJ-003", "Codex", "delivered", True, "UNIT-C3D4E5F6A7B8", "文档"),
            ("model_fingerprint_report.xlsx", "D:\\agent-bench\\demos\\complete-weather-ui\\outputs\\model_fingerprint_report.xlsx",
             379_490, "2026-12-14 16:50", "交付", "PRJ-001", "Codex", "登记后变化", True, "UNIT-B7C8D9E0F1A2", "表格与数据"),
            ("信用卡违约分析汇报.pptx", "D:\\Gemini\\可视化作业1_信用卡违约分析\\outputs\\信用卡违约分析汇报.pptx",
             3_145_728, "2026-12-14 15:20", "交付", "PRJ-015", "Gemini", "delivered", True, "UNIT-E5F6A7B8C9D0", "演示"),
            ("天气仪表视觉规范.png", "D:\\agent-bench\\demos\\complete-weather-ui\\outputs\\天气仪表视觉规范.png",
             1_362_100, "2026-12-14 14:05", "交付", "PRJ-001", "Trae", "verified", True, "UNIT-B7C8D9E0F1A2", "图像与设计"),
            ("runtime_monitor.py", "D:\\codex_output\\2026-11-11\\jian\\outputs\\agent-bench-app\\runtime_monitor.py",
             91_527, "2026-12-14 11:30", "交付", "PRJ-001", "Codex", "", False, "UNIT-B7C8D9E0F1A2", "代码与网页"),
            ("Qoder_UI过渡动效评估.md", "D:\\codex_output\\2026-12-14\\hub\\outputs\\Qoder_UI过渡动效评估.md",
             42_810, "2026-12-13 22:18", "交付", "PRJ-006", "Qoder", "delivered", True, "UNIT-A1B2C3D4E5F6", "文档"),
            ("AgentHub_2.3_release_pack.zip", "D:\\codex_output\\2026-12-14\\hub\\outputs\\AgentHub_2.3_release_pack.zip",
             4_812_900, "2026-12-13 20:40", "交付", "PRJ-006", "WorkBuddy AI", "", False, "UNIT-A1B2C3D4E5F6", "安装与压缩包"),
            ("app.py", "D:\\Gemini\\Exp4_SeasonalMarket\\app.py",
             18_420, "2026-12-14 20:55", "工作区", "NEW", "Gemini", "", False, "UNIT-6C9ECFEA81F4", "代码与网页"),
            ("requirements.txt", "D:\\Gemini\\Exp4_SeasonalMarket\\requirements.txt",
             412, "2026-12-14 20:50", "工作区", "NEW", "Gemini", "", False, "UNIT-6C9ECFEA81F4", "文档"),
            ("chat-handler.ts", "D:\\WorkBuddy-CN\\outputs\\2026-11-16_微信bot分享包\\web\\chat-handler.ts",
             9_640, "2026-12-12 18:10", "工作区", "PRJ-004", "WorkBuddy CN", "", False, "UNIT-D4E5F6A7B8C9", "代码与网页"),
            ("benchmark_summary.json", "D:\\agent-bench\\demos\\complete-weather-ui\\benchmark_summary.json",
             12_480, "2026-12-14 22:55", "工作区", "PRJ-001", "Codex", "", False, "UNIT-B7C8D9E0F1A2", "表格与数据"),
        ]
        base_ns = 1_797_264_000_000_000_000
        self.files: list[dict[str, Any]] = []
        for idx, (name, path, size, modified, role, pid, agent, state, receipt, unit, cat) in enumerate(raw_files):
            self.files.append({
                "name": name, "path": path, "size": size,
                "mtime": str(base_ns - idx * 180_000_000_000),
                "modified": modified, "role": role, "pid": pid,
                "agent": agent, "state": state, "receipt": receipt,
                "unit": unit, "category": cat,
            })

        self.tasks: dict[str, dict[str, Any]] = {
            "LOCAL-DEMO0001A": {
                "id": "LOCAL-DEMO0001A",
                "name": "AgentHub 2.3 联调与验收",
                "pid": "PRJ-006",
                "status": "进行中",
                "scope": "UNIT-A1B2C3D4E5F6",
                "tracking": True,
                "at": "2026-12-14T23:15:00+08:00",
            },
            "LOCAL-DEMO0002B": {
                "id": "LOCAL-DEMO0002B",
                "name": "苔石风格 UI 融合评审",
                "pid": "PRJ-001",
                "status": "待处理",
                "scope": "",
                "tracking": False,
                "at": "2026-12-14T22:40:00+08:00",
            },
        }
        self.manual_links: dict[tuple[str, str], dict[str, Any]] = {
            ("LOCAL-DEMO0002B", self.files[1]["path"]): {
                "id": "LOCAL-DEMO0002B",
                "path": self.files[1]["path"],
                "size": self.files[1]["size"],
                "mtime": self.files[1]["mtime"],
            },
            ("LOCAL-DEMO0001A", self.files[0]["path"]): {
                "id": "LOCAL-DEMO0001A",
                "path": self.files[0]["path"],
                "size": self.files[0]["size"],
                "mtime": self.files[0]["mtime"],
            },
        }

        self.agents_stats = {
            "Codex": [36_594, 10_356_188_244, 1_235],
            "Gemini": [2_558, 3_190_038_996, 8],
            "WorkBuddy AI": [24_635, 2_007_431_324, 8],
            "WorkBuddy CN": [296, 1_984_921_709, 296],
            "Trae": [2_471, 757_984_349, 5],
            "WorkBuddy": [94, 78_361_684, 0],
            "Qoder": [147, 65_916_716, 0],
            "Trae CN": [15, 675_115, 0],
            "ChatGPT": [2, 1_994, 0],
            "Claude": [1, 614, 0],
            "Data Limit": [12, 340_700, 0],
        }

        self.storage_payload = {
            "disks": [
                {"label": "C:", "total": 322_123_591_680, "free": 37_438_590_976, "used": 284_685_000_704},
                {"label": "D:", "total": 699_697_983_488, "free": 115_745_050_624, "used": 583_952_932_864},
                {"label": "E:", "total": 256_042_332_160, "free": 44_133_425_152, "used": 211_908_907_008},
            ],
            "roles": [
                {"label": "过程与构建线索", "n": 23_874, "b": 8_206_278_954},
                {"label": "其他工作文件", "n": 29_380, "b": 6_506_272_750},
                {"label": "交付目录未核验", "n": 1_402, "b": 2_287_965_550},
                {"label": "备份与历史线索", "n": 979, "b": 934_195_096},
                {"label": "依赖与工具线索", "n": 11_227, "b": 507_310_542},
                {"label": "登记交付", "n": 11, "b": 69_851},
            ],
            "agents": [
                {"label": "Codex", "n": 36_638, "b": 10_356_410_112},
                {"label": "Gemini", "n": 2_558, "b": 3_190_038_996},
                {"label": "WorkBuddy AI", "n": 24_635, "b": 2_007_431_324},
                {"label": "WorkBuddy CN", "n": 297, "b": 1_984_936_529},
                {"label": "Trae", "n": 2_471, "b": 757_984_349},
                {"label": "WorkBuddy", "n": 94, "b": 78_361_684},
                {"label": "Qoder", "n": 147, "b": 65_916_716},
            ],
            "cache": [
                {"label": "Trae", "n": 14_289, "b": 1_675_551_838},
                {"label": "Codex", "n": 1_358, "b": 638_355_901},
                {"label": "WorkBuddy CN", "n": 512, "b": 12_011_252},
                {"label": "WorkBuddy AI", "n": 500, "b": 6_707_866},
                {"label": "Gemini", "n": 1, "b": 67_298},
            ],
            "timeline": {
                "first": {"id": 1, "at": "2026-12-09T09:00:12+08:00", "source": "daily", "n": 64_910, "b": 17_420_000_000},
                "last": {"id": 8, "at": "2026-12-14T23:40:40+08:00", "source": "manual", "n": 66_873, "b": 18_442_092_743},
                "dayCount": 6,
                "points": [
                    {"id": 1, "at": "2026-12-09T09:00:12+08:00", "source": "daily", "n": 64_910, "b": 17_420_000_000},
                    {"id": 2, "at": "2026-12-10T09:00:08+08:00", "source": "daily", "n": 65_184, "b": 17_568_420_000},
                    {"id": 3, "at": "2026-12-11T09:00:11+08:00", "source": "daily", "n": 65_602, "b": 17_740_110_000},
                    {"id": 4, "at": "2026-12-12T09:00:15+08:00", "source": "daily", "n": 65_980, "b": 17_885_640_000},
                    {"id": 5, "at": "2026-12-13T09:00:09+08:00", "source": "daily", "n": 66_383, "b": 17_972_153_502},
                    {"id": 6, "at": "2026-12-14T18:02:07+08:00", "source": "console", "n": 66_825, "b": 18_441_861_445},
                    {"id": 8, "at": "2026-12-14T23:40:40+08:00", "source": "manual", "n": 66_873, "b": 18_442_092_743},
                ],
            },
            "states": {"元数据相符": 137, "未见": 20},
            "groups": [
                {
                    "id": 104, "b": 18_432_000, "n": 3, "name": "Microsoft.Web.WebView2.Core.dll",
                    "sha": "9e81f2a4c7103b5d99210a41bc8d4f019a2f7841cc1290e4429b8a1c3f41a20e",
                    "level": "P0", "shared": 0, "result": "均与历史元数据相符",
                    "advice": "保护链：保留全部路径", "topics": ["PRJ-001", "PRJ-006"],
                    "items": [
                        {"path": "D:\\agent-bench\\demos\\complete-weather-ui\\2026-12-12-codex-live-fix\\host\\Microsoft.Web.WebView2.Core.dll", "level": "P0", "role": "运行依赖", "pid": "PRJ-001", "status": "元数据相符", "links": 1},
                        {"path": "D:\\AgentHub\\RC3\\AgentBench\\desktop-demo\\host\\Microsoft.Web.WebView2.Core.dll", "level": "P0", "role": "候选基线", "pid": "PRJ-006", "status": "元数据相符", "links": 1},
                        {"path": "D:\\codex_output\\2026-11-29\\ui\\outputs\\host\\Microsoft.Web.WebView2.Core.dll", "level": "P1", "role": "交付", "pid": "PRJ-001", "status": "元数据相符", "links": 1},
                    ],
                },
                {
                    "id": 217, "b": 6_291_456, "n": 2, "name": "pamela-openrouter-8cell-v1.json",
                    "sha": "41a9e7720cd51fa8338b7f441a98c103de81a02c57fa2b90e31784d91a30f6c1",
                    "level": "P1", "shared": 0, "result": "均与历史元数据相符",
                    "advice": "保留，按登记项分别核实用途", "topics": ["PRJ-001", "PRJ-015"],
                    "items": [
                        {"path": "D:\\agent-bench\\demos\\complete-weather-ui\\2026-12-14-model-fingerprint\\app\\data\\pamela-openrouter-8cell-v1.json", "level": "P1", "role": "参考数据", "pid": "PRJ-001", "status": "元数据相符", "links": 1},
                        {"path": "D:\\codex_output\\2026-12-14\\fp\\outputs\\pamela-openrouter-8cell-v1.json", "level": "P2", "role": "交付", "pid": "PRJ-015", "status": "元数据相符", "links": 1},
                    ],
                },
                {
                    "id": 312, "b": 2_450_110, "n": 2, "name": "DocTranslator_模板包.zip",
                    "sha": "7c2f0184a912bb4c09e17f23d50129ab641d2e89bc7f10a4431d98c2b105fa93",
                    "level": "P1", "shared": 0, "result": "存在变化或未核路径",
                    "advice": "版本或路径需再核实", "topics": ["PRJ-003", "HIS-3879889"],
                    "items": [
                        {"path": "D:\\codex_output\\2026-11-04\\ni\\outputs\\DocTranslator\\DocTranslator_模板包.zip", "level": "P1", "role": "交付", "pid": "PRJ-003", "status": "元数据相符", "links": 1},
                        {"path": "D:\\codex_output\\2026-11-16\\pai\\outputs\\Agent成果\\02_软件项目\\DocTranslator_模板包.zip", "level": "P1", "role": "归档", "pid": "HIS-3879889", "status": "未见", "links": 0},
                    ],
                },
                {
                    "id": 405, "b": 1_120_480, "n": 2, "name": "agent-bench-theme-pack.png",
                    "sha": "c8412f9b3a0d174e2a98b10f65d4109e2a73c51f0b98a21d64e7f09a3c1284b5",
                    "level": "P0", "shared": 0, "result": "均与历史元数据相符",
                    "advice": "保护链：保留全部路径", "topics": ["PRJ-001", "PRJ-004"],
                    "items": [
                        {"path": "D:\\agent-bench\\demos\\complete-weather-ui\\2026-12-12-moss-stone\\evidence\\webview2-monitor.png", "level": "P0", "role": "验收证据", "pid": "PRJ-001", "status": "元数据相符", "links": 1},
                        {"path": "D:\\WorkBuddy-CN\\outputs\\2026-11-16_微信bot分享包\\docs\\agent-bench-theme-pack.png", "level": "P2", "role": "交付", "pid": "PRJ-004", "status": "元数据相符", "links": 1},
                    ],
                },
            ],
        }

    def call(self, op: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        args = args or {}
        with self._lock:
            if op == "catalog":
                return self._build_catalog()
            if op == "catalog_summary":
                cat = self._build_catalog()
                return {
                    "v": 2,
                    "totals": cat["totals"],
                    "agents": cat["agents"],
                    "unit_count": len(cat["units"]),
                    "project_count": len(cat["projects"]),
                    "time": cat["time"],
                    "first": cat["first"],
                    "schedule": cat["schedule"],
                    "base": cat["base"],
                }
            if op == "files":
                return self._query_files(args)
            if op in ("outputs", "receipts", "pending"):
                cat = self._build_catalog()
                rows = cat[op]
                page = max(0, int(args.get("page", 0)))
                limit = min(100, max(1, int(args.get("limit", 30))))
                return {"v": 2, "rows": rows[page * limit:(page + 1) * limit], "total": len(rows), "page": page, "limit": limit}
            if op == "storage":
                return deepcopy(self.storage_payload)
            if op == "check":
                return self._check_path(str(args.get("path") or ""))
            if op == "folder":
                return {"ok": True, "simulated": True, "message": "离线演示模式不打开系统资源管理器"}
            if op == "create":
                name = str(args.get("name") or "").strip()
                if not 1 <= len(name) <= 60:
                    raise ValueError("请输入 1–60 字非敏感任务名")
                pid = str(args.get("pid") or "NEW")
                if pid not in self.projects:
                    raise ValueError("无效项目")
                scope = str(args.get("scope") or "")
                tid = "LOCAL-" + uuid.uuid4().hex[:12].upper()
                self.tasks[tid] = {
                    "id": tid, "name": name, "pid": pid, "status": "待处理",
                    "scope": scope, "tracking": bool(scope),
                    "at": datetime.now(TZ_CN).isoformat(timespec="seconds"),
                }
                return {"id": tid, "ok": True}
            if op == "set":
                tid = str(args.get("id") or "")
                status = str(args.get("status") or "")
                if tid not in self.tasks or status not in ("待处理", "进行中", "已完成", "已归档"):
                    raise ValueError("任务或状态无效")
                self.tasks[tid]["status"] = status
                return {"id": tid, "ok": True}
            if op == "tracking":
                tid = str(args.get("id") or "")
                if tid not in self.tasks or not self.tasks[tid].get("scope"):
                    raise ValueError("该任务未绑定工作单元")
                self.tasks[tid]["tracking"] = bool(args.get("tracking"))
                return {"id": tid, "ok": True}
            if op == "bind":
                tid = str(args.get("id") or "")
                path = str(args.get("path") or "")
                if tid not in self.tasks:
                    raise ValueError("本机任务不存在")
                match = next((f for f in self.files if f["path"] == path), None)
                if not match:
                    raise ValueError("不在最新可见索引")
                self.manual_links[(tid, path)] = {
                    "id": tid, "path": path, "size": match["size"], "mtime": match["mtime"],
                }
                return {"id": tid, "ok": True}
            if op == "unbind":
                tid = str(args.get("id") or "")
                path = str(args.get("path") or "")
                self.manual_links.pop((tid, path), None)
                return {"id": tid, "ok": True}
            raise ValueError(f"不支持的操作: {op}")

    def _build_catalog(self) -> dict[str, Any]:
        outputs = [f for f in self.files if f["role"] == "交付" or f["receipt"]]
        receipts = [f for f in outputs if f["receipt"]]
        pending = [f for f in outputs if f["pid"] in ("NEW", "SYS-HOLD") or f["state"] == "登记后变化"]
        by_path = {f["path"]: f for f in self.files}
        manual = []
        for (tid, path), link in self.manual_links.items():
            if tid not in self.tasks:
                continue
            row = by_path.get(path)
            if row:
                same = str(link["mtime"]) == str(row["mtime"]) and int(link["size"]) == int(row["size"])
                manual.append({**row, "task": tid, "linkstate": "手动关联" if same else "版本变化"})
            else:
                manual.append({
                    "task": tid, "path": path, "name": Path(path).name, "mtime": link["mtime"],
                    "size": link["size"], "linkstate": "索引未见", "modified": "—", "pid": "",
                    "state": "", "role": "未见", "unit": "", "agent": "", "category": "其他",
                })
        automatic = []
        for tid, task in self.tasks.items():
            if task.get("scope") and task.get("tracking"):
                for rec in outputs:
                    if rec["unit"] == task["scope"] and (tid, rec["path"]) not in self.manual_links:
                        automatic.append({**rec, "task": tid, "linkstate": "单元跟踪"})
        return deepcopy({
            "v": 1,
            "totals": {"n": 66_873, "b": 18_442_092_743, "outputs": 1_556, "receipts": 11},
            "agents": self.agents_stats,
            "projects": self.projects,
            "units": self.units,
            "outputs": outputs,
            "receipts": receipts,
            "pending": pending,
            "manual": manual,
            "automatic": automatic,
            "tasks": list(self.tasks.values()),
            "time": self.stamp,
            "first": self.storage_payload["timeline"]["first"],
            "schedule": {
                "active": True,
                "detection": "matched",
                "expected": "每天 09:00 · 北京时间",
                "expected_roots": 24,
                "created": "2026-12-14T18:00+08:00",
                "daily": [
                    {
                        "start": "2026-12-14T09:00:02+08:00",
                        "finish": "2026-12-14T09:00:05+08:00",
                        "ok": True, "dirs": 24, "errors": 0, "bad": 0,
                        "n": 66_825, "seconds": 2.08, "change": {"新增": 48}, "receipts": 3,
                    }
                ],
            },
            "base": "main",
        })

    def _query_files(self, args: dict[str, Any]) -> dict[str, Any]:
        q = str(args.get("q") or "").strip().casefold().replace("/", "\\")
        source = str(args.get("source") or "当前")
        page = max(0, int(args.get("page", 0)))
        limit = min(100, max(1, int(args.get("limit", 60))))
        pid = str(args.get("pid") or "")
        agent = str(args.get("agent") or "")
        category = str(args.get("category") or "")
        unit = str(args.get("unit") or "")
        sort_key = "size" if args.get("sort") == "大小" else "mtime"

        if source == "历史":
            if not q:
                raise ValueError("历史查询需要有效关键词")
            hist_rows = [
                {
                    "name": f["name"], "path": f["path"], "pid": f["pid"],
                    "size": f["size"], "role": "历史", "state": "", "agent": "快照",
                    "modified": f["modified"], "unit": "", "mtime": "", "category": f["category"],
                }
                for f in self.files
                if q in f["path"].casefold() and (not pid or f["pid"] == pid)
            ]
            return {"files": hist_rows[page * limit:(page + 1) * limit], "total": len(hist_rows), "history": True}

        found = []
        for f in self.files:
            if pid and f["pid"] != pid:
                continue
            if agent and f["agent"] != agent:
                continue
            if category and f["category"] != category:
                continue
            if unit and f["unit"] != unit:
                continue
            if q and q not in f["path"].casefold():
                continue
            found.append(f)
        found.sort(key=lambda r: (int(r["size"]) if sort_key == "size" else int(r["mtime"]), r["path"]), reverse=True)
        return {"files": deepcopy(found[page * limit:(page + 1) * limit]), "total": len(found), "history": False}

    def _check_path(self, path: str) -> dict[str, Any]:
        low = path.lower()
        if "agenthub" in low or "hub\\outputs" in low or "00_control" in low:
            return {
                "path": path, "level": "P0", "matches": 2,
                "policy": "快照仅供核对，不构成移动、删除、覆盖或提权许可。",
                "evidence": [
                    {"level": "P0", "relation": "处于保护树", "ids": "PRJ-006", "reason": "AgentHub 管理与回执基线", "path": "D:\\AgentHub"},
                    {"level": "P1", "relation": "处于保护树", "ids": "PRJ-006", "reason": "登记工作区输出", "path": "D:\\codex_output\\2026-12-14\\hub"},
                ],
            }
        if "agent-bench" in low or "doctranslator" in low or "微信" in low:
            return {
                "path": path, "level": "P1", "matches": 1,
                "policy": "快照仅供核对，不构成移动、删除、覆盖或提权许可。",
                "evidence": [
                    {"level": "P1", "relation": "处于保护树", "ids": "PRJ-001", "reason": "登记项目查阅与隔离演示目录", "path": "D:\\agent-bench"},
                ],
            }
        return {
            "path": path, "level": "P2", "matches": 1,
            "policy": "快照仅供核对，不构成移动、删除、覆盖或提权许可。",
            "evidence": [
                {"level": "P2", "relation": "处于保护树", "ids": "NEW", "reason": "待归属工作区文件 · 禁止推定可删", "path": "D:\\Gemini\\Exp4_SeasonalMarket"},
            ],
        }


class AgentHubBridge:
    """Thread-safe facade over live BenchLink provider or offline demo fixture."""

    def __init__(self, *, use_live_host: bool = False, installed: bool = False) -> None:
        self.use_live_host = bool(use_live_host)
        self.installed = bool(installed) and not self.use_live_host
        self._mode = "live" if self.use_live_host else ("installed" if self.installed else "demo")
        self._lock = threading.RLock()
        self._fixture = None if self.installed else OfflineHubFixture()
        self._saved_env = {
            k: v for k, v in os.environ.items() if k.upper() in SAFE_ENV_KEYS
        }
        self._catalog_cache: dict[str, Any] | None = None
        self._storage_cache: dict[str, Any] | None = None
        self._last_error: str = ""
        self._connected: bool = not self.use_live_host and not self.installed

    def _call_provider(self, op: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        if not PROVIDER.is_file():
            raise ValueError("未找到 AgentHub 独立接口 (AGENT_BENCH_HUB_PROVIDER)")
        actual = hashlib.sha256(PROVIDER.read_bytes()).hexdigest()
        if actual != LINK_HASH:
            raise ValueError("AgentHub 接口摘要已变化，请先核实版本")
        payload = json.dumps({"op": op, "args": args or {}}, ensure_ascii=False)
        proc = subprocess.run(
            [str(_python_exe()), "-B", "-I", "-X", "utf8", str(PROVIDER)],
            input=payload,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding="utf-8",
            errors="replace",
            timeout=50,
            creationflags=0x08000000,
            cwd=str(PROVIDER.parent),
            env=self._saved_env,
        )
        if not proc.stdout:
            raise RuntimeError("AgentHub 暂不可用，请检查依赖与索引")
        res = json.loads(proc.stdout)
        if "error" in res:
            raise ValueError(str(res["error"]))
        if proc.returncode:
            raise RuntimeError("AgentHub 接口未正常返回")
        return res["result"]

    def call(self, op: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self.use_live_host:
            if self.installed:
                raise ValueError("安装版离线模式不加载演示数据；本机实时索引需显式选择 --live")
            return self._fixture.call(op, args)
        return self._call_provider(op, args)

    def get_catalog(self, *, force: bool = False) -> dict[str, Any]:
        with self._lock:
            if not force and self._catalog_cache is not None:
                return deepcopy(self._catalog_cache)
        try:
            data = self.call("catalog", {})
            wrapped = {
                "ok": True,
                "mode": self._mode,
                "error": "",
                "providerPath": "" if self.installed else str(PROVIDER),
                "data": data,
            }
            with self._lock:
                self._catalog_cache = wrapped
                self._connected = True
                self._last_error = ""
            return deepcopy(wrapped)
        except Exception as exc:
            err = str(exc)
            with self._lock:
                self._connected = False
                self._last_error = err
                prev = deepcopy(self._catalog_cache["data"]) if self._catalog_cache else None
            return {
                "ok": False,
                "mode": self._mode,
                "error": err,
                "providerPath": "" if self.installed else str(PROVIDER),
                "data": prev,
            }

    def invalidate(self) -> None:
        with self._lock:
            self._catalog_cache = None
            self._storage_cache = None

    def get_storage(self, *, force: bool = False) -> dict[str, Any]:
        if self.installed:
            return {
                "ok": False,
                "mode": self._mode,
                "error": "安装版离线模式不加载演示数据；本机实时索引需显式选择 --live",
                "providerPath": "",
                "data": None,
            }
        with self._lock:
            if not force and self._storage_cache is not None:
                return deepcopy(self._storage_cache)
        data = self.call("storage", {})
        with self._lock:
            self._storage_cache = data
        return deepcopy(data)

    def query_files(self, params: dict[str, Any]) -> dict[str, Any]:
        return self.call("files", params)

    def check_path(self, path: str) -> dict[str, Any]:
        return self.call("check", {"path": path})

    def open_folder(self, path: str, size: int, mtime: str) -> dict[str, Any]:
        return self.call("folder", {"path": path, "size": int(size), "mtime": str(mtime)})

    def mutate_task(self, op: str, args: dict[str, Any]) -> dict[str, Any]:
        res = self.call(op, args)
        with self._lock:
            self._catalog_cache = None
        return res

    def status_summary(self) -> dict[str, Any]:
        with self._lock:
            cached = self._catalog_cache
            return {
                "mode": self._mode,
                "connected": self._connected,
                "error": self._last_error,
                "indexTime": (cached["data"].get("time") if cached and cached.get("data") else ""),
            }
