"""验证角色隔离、只读委派、证据覆盖与草稿交接。"""

import asyncio

import pytest

pytest.importorskip("mcp")

from kaiji.evidence_review import Verdict
from kaiji.support import SupportSession
from kaiji.support_mcp import Evidence, EvidenceArgs, SearchArgs, SearchResults
from kaiji.support_tickets import TicketDraft
from kaiji.team import Findings, SupportTeam, plan_for
from kaiji.tools import ToolDefinition, ToolRegistry
from kaiji.structured import RoleFailure
from kaiji.docs_server import SIGNATURES


def tools():
    """绑定无网络的只读替身，验证主管不会传递写权限。"""
    registry = ToolRegistry()
    for name, args, result in [("get_evidence", EvidenceArgs, Evidence), ("search_docs", SearchArgs, SearchResults)]:
        registry.register(ToolDefinition(name, name, args, result, lambda _: {}, read_only=True))
    return registry


def findings(self, task):
    """伪检索员返回一条确实出现于答案中的证据。"""
    source = Evidence.model_validate(SIGNATURES[0])
    return Findings(answer="3.11 " + source.url, evidence=[source], events=[{"role": "researcher"}])


def test_team_scope_and_verifier(monkeypatch, tmp_path):
    """核验员接收本轮材料，无法调用建单或看到其他角色的私有字段。"""
    from kaiji import team
    monkeypatch.setattr(SupportTeam, "_research", findings)
    calls = []

    def decide(role, instruction, payload, schema, ledger):
        calls.append((role, set(payload)))
        return Verdict(allow=True, reason="通过"), {"role": role}

    monkeypatch.setattr(team, "ask_json", decide)
    session = SupportSession(tools(), tmp_path / "db", tmp_path / "ledger", strategy="team")
    assert {t.name for t in session.team.reads.definitions()} == {"get_evidence", "search_docs"}
    reply = asyncio.run(session.turn("Python 3.11 的 sqlite3 怎么用？"))
    assert reply["status"] == "completed"
    assert [e["role"] for e in reply["agents"]] == ["supervisor", "researcher", "verifier"]
    assert calls == [("verifier", {"question", "versions", "answer", "sources"})]
    mismatch = asyncio.run(session.turn("Python 3.12 的 sqlite3 怎么用？"))
    assert mismatch["status"] == "needs_review" and len(calls) == 1
    assert session.pending is None and not (tmp_path / "db").exists()


@pytest.mark.parametrize("outcome", ["valid", "invented", "malformed"])
def test_ticket_handoff_never_writes_without_confirmation(outcome, monkeypatch, tmp_path):
    """只走一次交接，拒绝不存在的引用和无法解析的草稿。"""
    from kaiji import team
    monkeypatch.setattr(SupportTeam, "_research", findings)
    roles = []

    def decide(role, instruction, payload, schema, ledger):
        roles.append(role)
        if outcome == "malformed":
            raise RoleFailure("invalid_response")
        key = SIGNATURES[0]["evidence_id"] if outcome == "valid" else "fake"
        return TicketDraft(question="报错", environment="3.11", evidence_ids=(key,)), {"role": role}

    monkeypatch.setattr(team, "ask_json", decide)
    session = SupportSession(tools(), tmp_path / "db", tmp_path / "ledger", strategy="team")
    reply = asyncio.run(session.turn("Python 3.11 请建单"))
    assert roles == ["ticket"] and not (tmp_path / "db").exists()
    confirmed = asyncio.run(session.turn("/confirm"))
    if outcome == "valid":
        assert reply["status"] == "awaiting_confirmation"
        assert confirmed == {"status": "created", "ticket_id": 1}
        assert asyncio.run(session.turn("/confirm")) == confirmed
    else:
        assert reply["status"] in ("needs_review", "invalid_draft")
        assert confirmed["status"] == "no_draft"
        assert not (tmp_path / "db").exists()


def test_plan_scope_and_depth(tmp_path):
    """入口只接受显式分工，计划的工单意图尊重否定。"""
    assert not plan_for("请不要建单", "3.11").ticket
    assert plan_for("对比 3.12 和 3.11", None).versions == ("3.12", "3.11")
    with pytest.raises(ValueError):
        SupportSession(tools(), tmp_path / "db", tmp_path / "ledger", strategy="team", review="self")
    with pytest.raises(ValueError):
        SupportTeam(ToolRegistry(), tmp_path / "ledger")
