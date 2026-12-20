"""AgentHub Moss & Stone 融合工作台后端接口、同源防护与离线/实机桥接回归测试。"""
from __future__ import annotations

import hashlib
from pathlib import Path
import sys

from fastapi.testclient import TestClient
import pytest

DEMO = Path(__file__).resolve().parent
if str(DEMO) not in sys.path:
    sys.path.insert(0, str(DEMO))

import agenthub_bridge as HB
from backend_server import BenchBackendState, create_app

HUB_HEADERS = {"X-Bench-Hub": "1"}


@pytest.fixture()
def demo_client():
    state = BenchBackendState(
        use_live_host=False,
        initial_season="spring",
        initial_weather="clear-day",
        auto_weather=False,
        allow_geo_sync=False,
        is_capture=True,
    )
    try:
        with TestClient(create_app(state), base_url="http://127.0.0.1:50021") as client:
            yield client, state
    finally:
        state.stop()


def test_bootstrap_and_static_assets_contract(demo_client):
    client, _ = demo_client
    boot = client.get("/api/bootstrap").json()
    assert "hub" in boot
    hub = boot["hub"]
    assert hub["ok"] is True
    assert hub["mode"] == "demo"
    assert len(hub["clients"]) == 13
    assert any(c["key"] == "codex" and c["hubAgent"] == "Codex" and c["files"] > 0 for c in hub["clients"])

    # 前端 HTML 与静态脚本完整包含 8 个 AgentHub 工作台视图且遵循四季纯色体系
    html = client.get("/").text
    for page_id in (
        "page-hub-home", "page-hub-clients", "page-hub-tasks", "page-hub-files",
        "page-hub-projects", "page-hub-results", "page-hub-storage", "page-hub-connect",
    ):
        assert page_id in html
    assert "/static/agenthub.css" in html
    assert "/static/agenthub.js" in html

    css = client.get("/static/agenthub.css").text
    js = client.get("/static/agenthub.js").text
    assert client.get("/static/agenthub.css").status_code == 200
    assert client.get("/static/agenthub.js").status_code == 200
    assert "window.BenchHub" in js
    # 不强行加入天气粒子/雷达等特定元素，纯用主题 token
    assert "WeatherDial" not in js
    assert "var(--surface)" in css and "var(--accent)" in css


def test_hub_read_routes_and_file_search(demo_client):
    client, _ = demo_client
    cat = client.get("/api/hub/catalog").json()
    assert cat["ok"] is True
    assert cat["data"]["totals"]["n"] == 66873
    assert len(cat["data"]["projects"]) == 6
    assert len(cat["data"]["units"]) == 6

    clients = client.get("/api/hub/clients").json()
    assert clients["ok"] is True
    assert len(clients["clients"]) == 13

    # 当前索引检索与筛选
    f_all = client.get("/api/hub/files").json()
    assert f_all["total"] >= 10
    assert len(f_all["files"]) >= 10

    f_q = client.get("/api/hub/files", params={"q": "AgentHub", "agent": "Codex"}).json()
    assert f_q["total"] >= 1
    assert all("codex" in r["agent"].lower() for r in f_q["files"])

    # 历史快照空词必须被 422 拦截，输入关键词可查询
    assert client.get("/api/hub/files", params={"source": "历史", "q": ""}).status_code == 422
    f_hist = client.get("/api/hub/files", params={"source": "历史", "q": "AgentHub"}).json()
    assert f_hist["total"] >= 1

    # 存储分析接口完整返回磁盘、分类、来源、增长趋势与重复组
    st = client.get("/api/hub/storage").json()
    assert len(st["disks"]) == 3
    assert len(st["roles"]) >= 4
    assert len(st["agents"]) >= 4
    assert len(st["timeline"]["points"]) >= 5
    assert len(st["groups"]) >= 3


def test_hub_guard_enforces_local_same_origin(demo_client):
    client, _ = demo_client
    # 缺少 X-Bench-Hub 请求头一律 403
    assert client.post("/api/hub/refresh").status_code == 403
    assert client.post("/api/hub/check", json={"path": r"D:\AgentHub\Manager\manage.py"}).status_code == 403
    assert client.post("/api/hub/tasks", json={"name": "非法请求"}).status_code == 403

    # 伪造跨站 Origin 或 Sec-Fetch-Site 一律 403
    assert client.post(
        "/api/hub/refresh",
        headers={**HUB_HEADERS, "Origin": "https://evil.example"},
    ).status_code == 403
    assert client.post(
        "/api/hub/refresh",
        headers={**HUB_HEADERS, "Sec-Fetch-Site": "cross-site"},
    ).status_code == 403

    # 合法同源请求正常放行
    r = client.post("/api/hub/refresh", headers=HUB_HEADERS)
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_hub_check_folder_and_task_lifecycle(demo_client):
    client, _ = demo_client

    # 保护等级核查（P0 / P1 / 未命中）
    p0 = client.post("/api/hub/check", headers=HUB_HEADERS, json={"path": r"D:\AgentHub\00_Control\hub.py"}).json()
    assert p0["level"] == "P0"
    assert p0["matches"] >= 1 and len(p0["evidence"]) >= 1

    p1 = client.post("/api/hub/check", headers=HUB_HEADERS, json={"path": r"D:\agent-bench\README.md"}).json()
    assert p1["level"] == "P1"

    # Demo 模式下 folder 不真正拉起资源管理器
    fl = client.post(
        "/api/hub/folder",
        headers=HUB_HEADERS,
        json={"path": r"D:\codex_output\2026-12-14\hub\outputs\AgentHub_2.3_验收报告.md", "size": 194320, "mtime": "2026-12-15T00:01:00+08:00"},
    ).json()
    assert fl["ok"] is True

    # 任务全生命周期：新建 -> 切换状态 -> 绑定文件 -> 切换自动跟踪 -> 解除绑定
    created = client.post(
        "/api/hub/tasks",
        headers=HUB_HEADERS,
        json={"name": "测试四季 UI 验收任务", "pid": "PRJ-001", "scope": "UNIT-A1B2C3D4E5F6"},
    )
    assert created.status_code == 200
    tid = created.json()["created"]["id"]
    assert any(t["id"] == tid for t in created.json()["hub"]["data"]["tasks"])

    # 非法状态返回 422
    assert client.post(
        "/api/hub/tasks/status", headers=HUB_HEADERS, json={"id": tid, "status": "未知状态"}
    ).status_code == 422

    st_res = client.post(
        "/api/hub/tasks/status", headers=HUB_HEADERS, json={"id": tid, "status": "已完成"}
    )
    assert st_res.status_code == 200
    task_now = next(t for t in st_res.json()["hub"]["data"]["tasks"] if t["id"] == tid)
    assert task_now["status"] == "已完成"

    tr_res = client.post(
        "/api/hub/tasks/tracking", headers=HUB_HEADERS, json={"id": tid, "tracking": True}
    )
    assert tr_res.status_code == 200
    task_now = next(t for t in tr_res.json()["hub"]["data"]["tasks"] if t["id"] == tid)
    assert task_now["tracking"] is True

    sample_path = r"D:\agent-bench\demos\complete-weather-ui\bench-moss-stone-ui.penpot"
    bind_res = client.post(
        "/api/hub/tasks/bind",
        headers=HUB_HEADERS,
        json={"id": tid, "path": sample_path, "size": 684970, "mtime": "2026-12-14T23:10:00+08:00"},
    )
    assert bind_res.status_code == 200
    assert any(m["task"] == tid and m["path"] == sample_path for m in bind_res.json()["hub"]["data"]["manual"])

    unbind_res = client.post(
        "/api/hub/tasks/unbind",
        headers=HUB_HEADERS,
        json={"id": tid, "path": sample_path},
    )
    assert unbind_res.status_code == 200
    assert all(not (m["task"] == tid and m["path"] == sample_path) for m in unbind_res.json()["hub"]["data"]["manual"])


def test_live_benchlink_readonly_integration():
    """在存在真实 AgentHub 2.3 环境时，做严格只读的 SHA-256 钉扎与索引读取验证。"""
    if not HB.PROVIDER.is_file():
        pytest.skip("Host AgentHub provider.py not present")

    actual_hash = hashlib.sha256(HB.PROVIDER.read_bytes()).hexdigest()
    assert actual_hash == HB.LINK_HASH

    bridge = HB.AgentHubBridge(use_live_host=True)
    cat = bridge.get_catalog(force=True)
    assert cat["ok"] is True
    assert cat["mode"] == "live"
    assert cat["data"]["totals"]["n"] > 0
    assert len(cat["data"]["projects"]) >= 1

    res = bridge.query_files({"q": "README", "source": "当前", "limit": 5, "page": 0})
    assert "files" in res and isinstance(res["files"], list) and len(res["files"]) >= 1

    chk = bridge.check_path(r"D:\AgentHub\Manager\manage.py")
    assert chk["level"] in ("P0", "P1", "P2", "未命中")
