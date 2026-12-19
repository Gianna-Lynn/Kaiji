"""离线复核真实支持会话的结局，在全新 SQLite 库重放确认和重复确认。"""

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from kaiji.support_tickets import TicketDraft, submit_ticket


def main():
    """原模型答复从已封存记录读取，确认写入在本次进程真实执行。"""
    evidence = Path(__file__).resolve().parents[1] / "eval/support_session_results.json"
    record = json.loads(evidence.read_text(encoding="utf8"))
    query, reply = record["clarify"]
    assert query["status"] == "needs_version" and "L258-L261" in reply["answer"]
    assert "L259-L263" in record["direct"][0]["answer"]
    rejected, _, pending, first, retry = record["ticket"]
    assert rejected["status"] == "invalid_draft"
    assert pending["status"] == "awaiting_confirmation" and first["ticket_id"] == retry["ticket_id"]
    draft = TicketDraft.model_validate(pending["draft"])
    with TemporaryDirectory() as directory:
        database = Path(directory) / "tickets.sqlite"
        assert submit_ticket(database, "demo", draft, confirmed=False) is None
        assert not database.exists()
        ticket = submit_ticket(database, "demo", draft, confirmed=True)
        assert submit_ticket(database, "demo", draft, confirmed=True) == ticket
        with closing(sqlite3.connect(database)) as db:
            rows = db.execute("SELECT id,draft FROM tickets").fetchall()
        assert len(rows) == 1 and rows[0][0] == ticket
        assert json.loads(rows[0][1]) == record["database"]["draft"]
    print(query["answer"])
    print(reply["answer"])
    print("离线复核通过：拒绝后零写入，两次确认后只有一张工单。")


if __name__ == "__main__":
    main()
