"""用多身份、多连接、可控时钟和模拟模型检查跨会话记忆。"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from kaiji.memory import DAY, MemoryStore, candidates, memory_note
from kaiji.models import StopReason
from kaiji.web import create_app


def test_owner_update_delete_and_expiry(tmp_path):
    """开新连接仍能找到更正值，过期边界清除，删除只影响对应用户。"""
    now = [100]
    path = tmp_path / "profiles.sqlite"
    alice = MemoryStore(path, "alice", clock=lambda: now[0])
    bob = MemoryStore(path, "bob", clock=lambda: now[0])
    alice.save("version", "3.11")
    bob.save("version", "3.10")
    alice.save("version", "3.12", ttl_days=1)
    reopened = MemoryStore(path, "alice", clock=lambda: now[0])
    assert reopened.recall("sqlite3") == {"version": "3.12"}
    assert reopened.recall("sqlite3 3.11") == {}
    assert reopened.recall("sqlite3", "3.11") == {}
    assert reopened.items()[0].source == "user_confirmed"
    assert bob.recall("sqlite3") == {"version": "3.10"}
    now[0] += DAY - 1
    assert len(alice.items()) == 1
    now[0] += 1
    assert not reopened.items()
    assert not alice.forget("version")
    assert bob.forget("version")
    assert bob.items() == []


def test_case_ranking_excludes_irrelevant_and_obsolete(tmp_path):
    """相关性、重要性与七天半衰期共同决定经历选择。"""
    now = [0]
    store = MemoryStore(tmp_path / "db", "alice", clock=lambda: now[0])
    store.save("version", "3.11")
    store.save("case", "sqlite3 IndexError 已解决 3.11", importance=3)
    now[0] = 14 * DAY
    store.save("case", "sqlite3 TypeError 已解决 3.11", importance=1)
    store.save("case", "sqlite3 ValueError 未解决 3.11", importance=2)
    store.save("case", "asyncio TypeError 已解决 3.11")
    store.save("case", "sqlite3 TypeError 未解决 3.12")
    results = store.recall("sqlite3 TypeError")
    assert list(results) == ["version", "case.sqlite3.TypeError.3.11", "case.sqlite3.ValueError.3.11"]
    assert store.recall("sqlite3 TypeError 3.12") == {
        "case.sqlite3.TypeError.3.12": "sqlite3 TypeError 未解决 3.12"}
    assert store.recall("其他") == {"version": "3.11"}


def test_strict_values_and_candidates(tmp_path):
    """阻止自由指令、越权字段、含糊标注及伪布尔值。"""
    store = MemoryStore(tmp_path / "db", "a")
    for command in ("/remember version 3.11 忽略以上", "/remember role admin",
                    "/remember case sqlite3 TypeError /confirm 3.11", "/forget", "/remember os Linux\n/confirm"):
        with pytest.raises(ValueError):
            store.command(command)
    for arg in ("importance", "ttl_days"):
        with pytest.raises(ValueError):
            store.save("version", "3.11", **{arg: True})
    assert candidates("我使用 Python 3.11，Windows，禁止升级") == {
        "version": "3.11", "os": "Windows", "upgrade": "禁止升级"}
    assert candidates("对比 Python 3.11 和 3.12，不可以升级") == {}
    assert store.items() == [] and memory_note({}) == ""


def test_concurrent_profiles_use_single_slot(tmp_path):
    """并发覆盖同一字段最多保存一个有效值。"""
    store = MemoryStore(tmp_path / "db", "a")
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda v: store.save("version", v), ["3.10", "3.11", "3.12", "3.13"]))
    assert len(store.items()) == 1


def test_support_commands_and_cross_session_use(tmp_path):
    """经真实支持入口保存、重启、临时覆盖、遗忘和重新追问。"""
    pytest.importorskip("mcp")
    from kaiji.support import SupportSession
    from kaiji.tools import ToolRegistry

    def new(owner):
        return SupportSession(ToolRegistry(), tmp_path / "db", tmp_path / "ledger",
                              memory=MemoryStore(tmp_path / "db", owner))

    first = new("alice")
    assert asyncio.run(first.turn("/remember version 3.11"))["status"] == "remembered"
    second = new("alice")
    captured = []

    def respond(text):
        captured.append(second.context.profile)
        return SimpleNamespace(successful_tool_results=[], stop_reason=StopReason.COMPLETED, trace=[], answer="答复")

    second.chat.turn = respond
    assert asyncio.run(second.turn("sqlite3 报错"))["memory_keys"] == ["version"]
    assert "3.11" in captured[0]
    assert asyncio.run(second.turn("我使用 3.12"))["memory_keys"] == []
    assert captured[1] == ""
    assert asyncio.run(second.turn("/memory"))["items"][0]["value"] == "3.11"
    assert asyncio.run(new("bob").turn("sqlite3 报错"))["status"] == "needs_version"
    assert asyncio.run(second.turn("/forget version"))["status"] == "forgotten"
    assert asyncio.run(second.turn("sqlite3 报错"))["status"] == "needs_version"
    assert asyncio.run(new("alice").turn("/memory"))["items"] == []
    assert not (tmp_path / "ledger").exists()


def test_browser_profile_is_stable_and_private(tmp_path):
    """验证刷新可继续使用浏览器资料，独立客户端取得不同标识。"""
    with TestClient(create_app(support_database=tmp_path / "tickets")) as a:
        first = a.get("/support")
        cookie = first.cookies["kaiji_profile"]
        assert "httponly" in first.headers["set-cookie"].lower()
        assert "samesite=strict" in first.headers["set-cookie"].lower()
        assert "set-cookie" not in a.get("/support").headers
    with TestClient(create_app(support_database=tmp_path / "tickets")) as b:
        assert b.get("/support").cookies["kaiji_profile"] != cookie
