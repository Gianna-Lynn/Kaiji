"""验证进程边界、事务回滚、过期与并发确认的工单不变量。"""

import json
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest

from kaiji.approvals import Approvals
from kaiji.support_tickets import TicketDraft

DRAFT = TicketDraft(question="无效关键字", environment="Python 3.11")


def tickets(path):
    """通过独立连接核查数据库中真正写入的行。"""
    with closing(sqlite3.connect(path)) as db:
        if not db.execute("SELECT name FROM sqlite_master WHERE name='tickets'").fetchone():
            return []
        return db.execute("SELECT id,draft FROM tickets").fetchall()


def test_subprocess_confirm_lost_response(tmp_path):
    """在另一进程提交后立刻退出，重新打开仍可取回同一编号。"""
    path = tmp_path / "db"
    first = Approvals(path, "alice", "job")
    first.stage(DRAFT, {})
    code = """
import os, sys
from pathlib import Path
root = Path(sys.argv[1])
sys.path.insert(0, str(root / "src"))
import kaiji
assert Path(kaiji.__file__).resolve().parent == root / "src/kaiji"
from kaiji.approvals import Approvals
approval = Approvals(Path(sys.argv[2]), "alice", "job")
assert approval.resume()["status"] == "awaiting_confirmation"
assert approval.decide("/confirm")["status"] == "created"
os._exit(37)
"""
    result = subprocess.run([sys.executable, "-B", "-c", code, str(Path(__file__).resolve().parents[1]),
                             str(path)], timeout=30, check=False)
    assert result.returncode == 37
    reopened = Approvals(path, "alice", "job")
    assert reopened.resume() == {"status": "created", "ticket_id": 1}
    assert first.decide("/confirm") == reopened.decide("/confirm") == reopened.resume()
    assert len(tickets(path)) == 1


def test_edit_stale_scope_expiry_and_reject(tmp_path):
    """其他用户、其他线程、未查看的新连接与已过期的修订均无写权限。"""
    now = [100]
    path = tmp_path / "db"
    def open_thread():
        return Approvals(path, "alice", "job", ttl_seconds=10, clock=lambda: now[0])

    a, b = open_thread(), open_thread()
    original = a.stage(DRAFT, {})
    assert Approvals(path, "bob", "job").resume()["status"] == "no_draft"
    assert Approvals(path, "alice", "job2").resume()["status"] == "no_draft"
    assert b.decide("/confirm")["status"] == "stale_draft"
    assert b.resume() == original
    assert b.stage(DRAFT, {})["status"] == "pending_exists"
    edited = a.decide("/edit 校正后的问题")
    assert edited["revision"] != original["revision"]
    assert edited["draft"]["question"] == "校正后的问题"
    assert b.decide("/confirm")["status"] == "stale_draft"
    assert b.resume() == edited
    now[0] += 10
    assert a.decide("/confirm")["status"] == "expired"
    a.stage(DRAFT, {})
    assert a.decide("/reject")["status"] == "rejected"
    assert a.decide("/confirm")["status"] == "rejected"
    assert not tickets(path)


def test_concurrent_atomic_confirm(tmp_path):
    """多个连接确认同一修订，数据库始终只保留修改后的一单。"""
    path = tmp_path / "db"
    clients = [Approvals(path, "alice", "job") for _ in range(5)]
    clients[0].stage(DRAFT, {})
    clients[0].decide("/edit 最新问题")
    for c in clients:
        c.resume()
    with ThreadPoolExecutor(5) as workers:
        replies = list(workers.map(lambda c: c.decide("/confirm"), clients))
    assert replies == [{"status": "created", "ticket_id": 1}] * 5
    rows = tickets(path)
    assert len(rows) == 1 and json.loads(rows[0][1])["question"] == "最新问题"


def test_failure_after_insert_rolls_back_and_retries(tmp_path, monkeypatch):
    """故障注入在写单与更新审批状态之间，必须全部回滚。"""
    from kaiji import approvals
    path = tmp_path / "db"
    client = Approvals(path, "alice", "job")
    client.stage(DRAFT, {})
    original = approvals.write_ticket
    def fail(*args):
        original(*args)
        raise RuntimeError("模拟宕机")

    with monkeypatch.context() as scoped:
        scoped.setattr(approvals, "write_ticket", fail)
        with pytest.raises(RuntimeError):
            client.decide("/confirm")
    assert not tickets(path)
    assert client.resume()["status"] == "awaiting_confirmation"
    assert client.decide("/confirm")["ticket_id"] == 1


def test_approval_input_is_strict(tmp_path):
    """拒绝模糊审批值、未知证据与非法 TTL。"""
    path = tmp_path / "db"
    with pytest.raises(ValueError):
        Approvals(path, "a", "job", ttl_seconds=True)
    approval = Approvals(path, "a", "job")
    with pytest.raises(ValueError):
        approval.stage(DRAFT.model_copy(update={"evidence_ids": ("missing",)}), {})
    approval.stage(DRAFT, {})
    for command in (True, 1, "", "yes", "/confirm now", "/edit    "):
        with pytest.raises((ValueError, TypeError)):
            approval.decide(command)
    assert not tickets(path)
