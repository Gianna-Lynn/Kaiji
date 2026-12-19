"""验证排查台首屏示例、真实离线 MCP、浏览器身份和持久化审批边界。"""

import json
import runpy
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

pytest.importorskip("mcp")

from kaiji.desk import create_desk, create_offline_desk
from kaiji.docs_server import SIGNATURES
from kaiji.support_web import STATIC

ORIGIN = "http://localhost"
EXAMPLE = "sqlite3.connect(':memory:', autocommit=True)"
ROOT = Path(__file__).resolve().parents[1]


def channel(client, mode="offline"):
    """与本机前端一致，使用当前 Cookie 和同源地址。"""
    return client.websocket_connect("ws://localhost/api/support/" + mode, headers={"origin": ORIGIN})


def ask(ws, message, status):
    """消费进度帧，只接受无费用且无原始对话跟踪的离线终态。"""
    ws.send_text(message)
    progress = []
    for _ in range(40):
        packet = ws.receive_json()
        if "progress" in packet:
            progress.append(packet["progress"])
            continue
        assert packet["status"] == status
        assert "trace" not in packet
        assert packet["metrics"]["calls"] == packet["metrics"]["micro_cny"] == packet["metrics"]["reserved"] == 0
        assert packet["timeline"]["events"][0]["name"] == "offline"
        if packet["metrics"]["tools"]:
            assert progress
        return packet
    pytest.fail("超过进度帧上限")


def test_first_example_is_real_and_versioned():
    html = (STATIC / "support.html").read_text(encoding="utf8")
    assert "<code>" + EXAMPLE + "</code>" in html and 'data-ask="' + EXAMPLE in html
    connect = {entry["version"]: entry for entry in SIGNATURES if entry["title"] == "sqlite3.connect"}
    assert "autocommit" not in connect["3.11.0"]["text"]
    assert "autocommit" in connect["3.12.0"]["text"]
    # 运行固定代码，绝不执行页面或用户传入的字符串。
    if sys.version_info[:2] == (3, 11):
        with pytest.raises(TypeError, match="autocommit"):
            sqlite3.connect(":memory:", autocommit=True)
    elif sys.version_info[:2] == (3, 12):
        with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
            assert db.autocommit is True


def test_report_and_bundled_assets_match_archive():
    report = runpy.run_path(str(ROOT / "scripts/build_report.py"))["build"]()
    assert len(report) == 4
    assert json.loads((STATIC / "evaluations.json").read_text(encoding="utf8")) == report
    for card in report:
        assert (ROOT / "eval" / card["source"]).is_file()


@pytest.mark.parametrize("filename", ["team_flash_max.jsonl", "signature_judgments.jsonl", "flow_scoped.jsonl"])
def test_report_rejects_wrong_or_missing_records(monkeypatch, filename):
    """删掉一题或使评分指纹失效，报告构建就必须拒绝更新。"""
    module = runpy.run_path(str(ROOT / "scripts/build_report.py"))
    build, read = module["build"], module["rows"]

    def corrupted(name):
        items = read(name)
        if name == filename:
            if name == "signature_judgments.jsonl":
                items[0]["digest"] = "changed"
            else:
                items.pop()
        return items

    monkeypatch.setitem(build.__globals__, "rows", corrupted)
    with pytest.raises(ValueError, match="四组策略|裁判记录|工单记录"):
        build()


def test_observed_desk_cost_matches_individual_ledger_rows():
    """对照手工记录的网页统计与四笔真实模型用量。"""
    record = json.loads((ROOT / "eval/desk_observation.json").read_text(encoding="utf8"))
    assert record["strategy"] == "team" and record["model"] == "deepseek-flash"
    assert record["reasoning_effort"] == "max" and len(record["ledger"]) == 4
    assert record["tools"] == {"research": 1, "search_docs": 2, "get_evidence": 2}
    for row in record["ledger"]:
        assert row["micro_cny"] == 2 * row["input"] + 8 * row["output"]
    assert record["display"] == {
        key: sum(row[key] for row in record["ledger"]) for key in ("micro_cny", "input", "output")
    }


def test_offline_factory_never_exposes_key(monkeypatch):
    marker = "placeholder_for_tests_only"
    monkeypatch.setenv("DEEPSEEK_API_KEY", marker)
    with TestClient(create_offline_desk(), base_url=ORIGIN) as client:
        assert client.get("/health/live").json() == {"status": "ok"}
        page = client.get("/")
        assert page.url.path == "/support"
        assert "HttpOnly" in page.headers["set-cookie"] and "SameSite=strict" in page.headers["set-cookie"]
        assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
        assert marker not in page.text and "TypeError" in page.text
        assert client.get("/api/support/config").json() == {"live": False}
        assert client.get("/openapi.json").status_code == 404
        for name in ("support.css", "support.js", "answer.js", "evaluations.json", "mark.svg", "rail.svg", "support-record.json"):
            response = client.get("/static/" + name)
            assert response.status_code == 200 and marker not in response.text
        with channel(client, "live") as ws:
            assert "密钥" in ws.receive_json()["error"]
    with TestClient(create_desk(), base_url=ORIGIN) as live:
        # 仅查询功能开关，不连接模型。
        assert live.get("/api/support/config").json() == {"live": True}


def test_web_offline_approval_recovery_and_profile_isolation(tmp_path, monkeypatch):
    ledger = tmp_path / "never-bill.sqlite"
    database = tmp_path / "tickets.sqlite"
    offline = tmp_path / "offline-tickets.sqlite"
    monkeypatch.setenv("DEEPSEEK_API_KEY", "placeholder_for_tests_only")
    # 离线连接即便继承了密钥和无效的实时服务，也只能连接本地受信样本。
    app = create_desk(database, tmp_path / "not-a-server.py", ledger)
    with TestClient(app, base_url=ORIGIN) as client:
        client.get("/support")
        owner = client.cookies["kaiji_profile"]
        with channel(client) as ws:
            assert ws.receive_json() == {"ready": True, "profile": {}}
            ask(ws, EXAMPLE + " 报 TypeError", "needs_version")
            old = ask(ws, "3.11", "completed")
            assert "autocommit 未列出" in old["answer"]
            assert old["sources"][0]["url"].endswith("#L258-L261") and old["metrics"]["tools"] == 2
            current = ask(ws, "那 3.12 呢？", "completed")
            assert "autocommit 已列出" in current["answer"] and current["metrics"]["tools"] == 2
            ask(ws, "/remember version 3.11", "remembered")
            both = ask(ws, "对比 3.11 和 3.12 的 " + EXAMPLE, "completed")
            assert both["metrics"]["tools"] == 4
            assert [s["version"] for s in both["sources"]] == ["3.11.0", "3.12.0"]
            draft = ask(ws, "请为上一个问题准备工单", "awaiting_confirmation")
            assert EXAMPLE in draft["draft"]["question"]
            assert draft["draft"]["environment"] == "Python 3.11、3.12"
            assert draft["draft"]["evidence_ids"] == [s["evidence_id"] for s in both["sources"]]
            edited = ask(ws, "/edit 人工核实 autocommit", "awaiting_confirmation")
            assert edited["draft"]["question"] == "人工核实 autocommit"
            ask(ws, "/remember version 3.12", "remembered")
            ask(ws, "/confirm", "stale_draft")
        with closing(sqlite3.connect(offline)) as db:
            assert db.execute("SELECT status FROM approvals").fetchall() == [("pending",)]
            assert not db.execute("SELECT name FROM sqlite_master WHERE name='tickets'").fetchall()
        client.get("/support")
        assert client.cookies["kaiji_profile"] == owner
        with channel(client) as ws:
            assert ws.receive_json()["profile"] == {"version": "3.12"}
            ask(ws, "/confirm", "stale_draft")
            restored = ask(ws, "/resume", "awaiting_confirmation")
            assert restored["draft"] == edited["draft"] and restored["sources"] == edited["sources"]
            for _ in range(2):
                assert ask(ws, "/confirm", "created")["ticket_id"] == 1
            assert "autocommit 已列出" in ask(ws, EXAMPLE, "completed")["answer"]
            ask(ws, "对比 3.11 和 3.12", "completed")
            ask(ws, "/forget version", "forgotten")
            ask(ws, "请为上一个问题准备工单", "no_evidence")
            ask(ws, EXAMPLE, "needs_version")
        client.cookies.clear()
        client.get("/support")
        assert client.cookies["kaiji_profile"] != owner
        with channel(client) as ws:
            assert ws.receive_json()["profile"] == {}
            ask(ws, "/resume", "no_draft")
            ask(ws, "/confirm", "no_draft")
            ask(ws, "Python 3.11 asyncio.eager_task_factory 的签名", "no_evidence")
    with closing(sqlite3.connect(offline)) as db:
        assert db.execute("SELECT id FROM tickets").fetchall() == [(1,)]
        assert db.execute("SELECT status FROM approvals").fetchall() == [("created",)]
    assert not ledger.exists() and not database.exists()
    assert not (tmp_path / "web-memory.sqlite").exists() and not (tmp_path / "replay-tickets.sqlite").exists()


def test_unrelated_question_cannot_reuse_previous_evidence(tmp_path):
    """切换主题后，陌生模块、多个目标和重复指代均不得自动套用旧的 SQLite 问题。"""
    app = create_desk(tmp_path / "tickets.sqlite", None)
    with TestClient(app, base_url=ORIGIN) as client:
        client.get("/support")
        with channel(client) as ws:
            assert ws.receive_json()["ready"]
            for message in (
                "Python 3.12 请为 requests.get 准备工单",
                "Python 3.12 请为 mysql.connector.connect 准备工单",
                "Python 3.12 请为 asyncio.wait 和 asyncio.wait_for 准备工单",
                "Python 3.12 请为另一个登录问题准备工单",
            ):
                ask(ws, "Python 3.11 " + EXAMPLE, "completed")
                refused = ask(ws, message, "no_evidence")
                assert refused["metrics"]["tools"] == 0
                assert not refused["sources"] and "draft" not in refused
                ask(ws, "请为上一个问题准备工单", "no_evidence")
                ask(ws, "/resume", "no_draft")
            ask(ws, "Python 3.11 " + EXAMPLE, "completed")
            other = ask(ws, "那 Python 3.12 呢？", "completed")
            assert "autocommit 已列出" in other["answer"]
            draft = ask(ws, "请为上一个问题准备工单", "awaiting_confirmation")
            assert draft["draft"]["environment"] == "Python 3.12"
            assert "3.12" in draft["draft"]["question"]
            assert draft["draft"]["evidence_ids"] == [other["sources"][0]["evidence_id"]]
            ask(ws, "/reject", "rejected")
            ask(ws, ("Python 3.11 " + EXAMPLE).ljust(4000, "字"), "completed")
            ask(ws, "那 3.12 呢？", "completed")
            refused = ask(ws, "请为上一个问题准备工单", "no_evidence")
            assert "精简" in refused["answer"] and refused["metrics"]["tools"] == 0
            ask(ws, "/resume", "rejected")


def test_reject_cross_site_missing_cookie_and_offline_team(tmp_path):
    app = create_desk(tmp_path / "tickets.sqlite", None)
    with TestClient(app, base_url=ORIGIN) as client:
        with pytest.raises(WebSocketDisconnect) as error:
            with channel(client):
                pytest.fail("无身份不应成功连接")
        assert error.value.code == 1008
        client.get("/support")
        with pytest.raises(WebSocketDisconnect) as error:
            with client.websocket_connect("ws://localhost/api/support/offline", headers={"origin": "http://localhost:9999"}):
                pytest.fail("跨端口不应成功连接")
        assert error.value.code == 1008
        with channel(client, "offline?strategy=team") as ws:
            with pytest.raises(WebSocketDisconnect) as error:
                ws.receive_json()
            assert error.value.code == 1008
        assert not list(tmp_path.glob("*.sqlite"))
