"""将待确认工单作为持久恢复点，按线程与草稿版本原子地处理确认、修改和拒绝。"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from contextlib import closing, contextmanager
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from kaiji.support_tickets import TicketDraft, write_ticket
from kaiji.trust import checked_source


class Approvals:
    """本机审批记录，终态与工单共享一次 SQLite 事务。"""

    def __init__(self, database: Path, owner: str, thread: str, *, ttl_seconds: int = 1800, clock=time.time):
        if any(not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", key)
               for key in (owner, thread)):
            raise ValueError("身份和线程标识不合法")
        if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 86400:
            raise ValueError("审批有效期必须为 1 至 86400 秒的整数")
        self.database = database
        self.scope = sha256(f"{owner}/{thread}".encode()).hexdigest()
        self.ttl_seconds = ttl_seconds
        self.clock = clock
        self.displayed: str | None = None
        database.parent.mkdir(parents=True, exist_ok=True)
        with self.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS approvals (
                scope TEXT PRIMARY KEY, revision TEXT NOT NULL UNIQUE,
                draft TEXT NOT NULL, sources TEXT NOT NULL, expires INTEGER NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('pending','created','rejected','expired')),
                ticket_id INTEGER,
                CHECK ((status='created')=(ticket_id IS NOT NULL)))""")

    @contextmanager
    def transaction(self):
        """同一时刻只有一个修改者可以读取后再变更审批状态。"""
        with closing(sqlite3.connect(self.database, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            yield db

    def _read(self, db):
        """以事务内时钟判定过期，已确认结果不会因时间推移而消失。"""
        row = db.execute("SELECT * FROM approvals WHERE scope=?", (self.scope,)).fetchone()
        if row and row["status"] == "pending" and row["expires"] <= int(self.clock()):
            db.execute("UPDATE approvals SET status='expired' WHERE scope=?", (self.scope,))
            row = db.execute("SELECT * FROM approvals WHERE scope=?", (self.scope,)).fetchone()
        return row

    @staticmethod
    def _restore(row):
        """恢复与写入之前都要重新校验引用和正文。"""
        draft = TicketDraft.model_validate_json(row["draft"])
        sources = [checked_source(source) for source in json.loads(row["sources"])]
        if tuple(s["evidence_id"] for s in sources) != draft.evidence_ids:
            raise ValueError("工单证据与草稿不一致")
        return draft, sources

    def _view(self, row) -> dict:
        """只把实际展示过的修订号绑定到此连接的下一次用户操作。"""
        if row is None:
            self.displayed = None
            return {"status": "no_draft"}
        self.displayed = row["revision"]
        if row["status"] == "created":
            return {"status": "created", "ticket_id": row["ticket_id"]}
        if row["status"] != "pending":
            return {"status": row["status"]}
        draft, sources = self._restore(row)
        return {"status": "awaiting_confirmation", "revision": row["revision"],
                "expires": row["expires"], "sources": sources, "draft": draft.model_dump(mode="json")}

    def resume(self) -> dict:
        """重新展示当前线程的草稿、终态或已写入编号。"""
        with self.transaction() as db:
            return self._view(self._read(db))

    def stage(self, draft: TicketDraft, evidence: dict[str, dict]) -> dict:
        """只保存已回查的来源。已有待确认草稿时要求先处理该草稿。"""
        if not isinstance(draft, TicketDraft):
            raise TypeError("工单草稿类型不正确")
        draft = TicketDraft.model_validate(draft.model_dump(mode="json"))
        sources = []
        for key in draft.evidence_ids:
            if key not in evidence or evidence[key].get("evidence_id") != key:
                raise ValueError("未知工单证据")
            sources.append(checked_source(evidence[key]))
        with self.transaction() as db:
            previous = self._read(db)
            if previous and previous["status"] == "pending":
                self.displayed = None
                return {"status": "pending_exists", "answer": "该线程已有待确认草稿。输入 /resume 查看。"}
            revision = uuid4().hex
            db.execute("""INSERT INTO approvals VALUES(?,?,?,?,?,'pending',NULL)
                ON CONFLICT(scope) DO UPDATE SET revision=excluded.revision, draft=excluded.draft,
                sources=excluded.sources, expires=excluded.expires, status='pending', ticket_id=NULL""",
                       (self.scope, revision, draft.model_dump_json(), json.dumps(sources, ensure_ascii=False),
                        int(self.clock()) + self.ttl_seconds))
            return self._view(self._read(db))

    def decide(self, command: str) -> dict:
        """仅接受精确命令。修改问题后换新标识，禁止旧页面确认新版草稿。"""
        if not isinstance(command, str):
            raise TypeError("审批命令必须为字符串")
        if command == "/resume":
            return self.resume()
        if command not in ("/confirm", "/reject") and not command.startswith("/edit "):
            raise ValueError("未知审批命令")
        with self.transaction() as db:
            row = self._read(db)
            if not row:
                return {"status": "no_draft"}
            if self.displayed != row["revision"]:
                return {"status": "stale_draft", "answer": "请先输入 /resume 核对当前草稿。"}
            if row["status"] != "pending":
                return self._view(row)
            if command == "/reject":
                db.execute("UPDATE approvals SET status='rejected' WHERE scope=?", (self.scope,))
            elif command == "/confirm":
                draft, _ = self._restore(row)
                ticket_id = write_ticket(db, row["revision"], draft)
                db.execute("UPDATE approvals SET status='created',ticket_id=? WHERE scope=?",
                           (ticket_id, self.scope))
            else:
                question = command[6:].strip()
                if not question or len(question) > 4000:
                    raise ValueError("修改后的问题须为 1 至 4000 个字符")
                draft = TicketDraft.model_validate_json(row["draft"])
                updated = TicketDraft.model_validate({**draft.model_dump(), "question": question})
                db.execute("UPDATE approvals SET revision=?,draft=? WHERE scope=?",
                           (uuid4().hex, updated.model_dump_json(), self.scope))
            return self._view(self._read(db))
