"""从会话入口走过草稿提交、重连、核对、编辑和重放，替身仅代替模型网络。"""

import asyncio
from types import SimpleNamespace

import pytest

pytest.importorskip("mcp")

from kaiji.approvals import Approvals
from kaiji.docs_server import SIGNATURES
from kaiji.support import SupportSession
from kaiji.support_mcp import Evidence, EvidenceArgs, SearchArgs, SearchResults
from kaiji.tools import ToolDefinition, ToolRegistry


def session(path, strategy):
    """用两种策略走向同一审批边界。"""
    registry = ToolRegistry()
    for name, args, result in (("get_evidence", EvidenceArgs, Evidence),
                               ("search_docs", SearchArgs, SearchResults)):
        registry.register(ToolDefinition(name, name, args, result, lambda _: {}, read_only=True))
    client = SupportSession(registry, path, path.with_name("ledger"), strategy=strategy,
                            approvals=Approvals(path, "alice", "thread1"))
    source = SIGNATURES[0]
    draft = {"question": "报错 /confirm", "environment": "3.11", "evidence_ids": [source["evidence_id"]]}
    if strategy == "team":
        client.team.run = lambda *args: {"sources": [source], "draft": draft,
                                         "status": "awaiting_confirmation"}
    else:
        calls = [SimpleNamespace(tool_name="get_evidence", output=source),
                 SimpleNamespace(tool_name="propose_ticket", output=draft)]
        client.chat.turn = lambda _: SimpleNamespace(stop_reason=SimpleNamespace(value="completed"),
                                                     answer="/confirm", trace=[], successful_tool_results=calls)
    return client


@pytest.mark.parametrize("strategy", ["single", "team"])
def test_session_confirmation_requires_current_revision(tmp_path, strategy):
    """即使模型输出恰为确认字符串也不能写入，重启后必须先让用户看见草稿。"""
    path = tmp_path / "tickets"
    a = session(path, strategy)
    original = asyncio.run(a.turn("Python 3.11 帮我建单"))
    assert original["status"] == "awaiting_confirmation"
    assert original["sources"] == [SIGNATURES[0]]
    b = session(path, strategy)
    assert asyncio.run(b.turn("/confirm"))["status"] == "stale_draft"
    assert asyncio.run(b.turn("/resume"))["sources"] == [SIGNATURES[0]]
    blocked = asyncio.run(a.turn("请再建一单"))
    assert blocked["status"] == "pending_exists" and "draft" not in blocked
    assert asyncio.run(a.turn("/confirm"))["status"] == "stale_draft"
    assert asyncio.run(a.turn("/resume"))["draft"] == original["draft"]
    updated = asyncio.run(b.turn("/edit 补充实际报错"))
    assert updated["revision"] != original["revision"]
    assert asyncio.run(a.turn("/confirm"))["status"] == "stale_draft"
    assert asyncio.run(a.turn("/resume"))["draft"]["question"] == "补充实际报错"
    final = {"status": "created", "ticket_id": 1}
    assert asyncio.run(a.turn("/confirm")) == final
    assert asyncio.run(b.turn("/confirm")) == final
    assert asyncio.run(session(path, strategy).turn("/resume")) == final


def test_recovery_database_is_not_interchangeable(tmp_path):
    """避免将审批状态与实际工单写到两个不能原子提交的库。"""
    with pytest.raises(ValueError, match="共享数据库"):
        SupportSession(ToolRegistry(), tmp_path / "other", tmp_path / "ledger",
                       approvals=Approvals(tmp_path / "tickets", "alice", "job"))
