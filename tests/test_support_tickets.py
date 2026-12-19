"""独立读取工单库，验证拒绝、确认、并发重试和草稿冲突的写入语义。"""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from kaiji.support_tickets import TicketDraft, submit_ticket


def test_confirmed_ticket_lost_response_and_retries(tmp_path):
    db = tmp_path / "tickets.sqlite"
    draft = TicketDraft(question="connect raises TypeError", environment="Python 3.11")
    assert submit_ticket(db, "request", draft, confirmed=False) is None
    with pytest.raises(TypeError):
        submit_ticket(db, "request", draft, confirmed="yes")
    assert not db.exists()
    # 首次提交的回包丢失，调用者只能用同一个请求标识再次提交。
    submit_ticket(db, "request", draft, confirmed=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        ids = list(pool.map(lambda _: submit_ticket(db, "request", draft, confirmed=True), range(6)))
    with pytest.raises(ValueError):
        submit_ticket(db, "request", draft.model_copy(update={"environment": "3.12"}), confirmed=True)
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT id FROM tickets").fetchall() == [(ids[0],)]
    assert ids == [ids[0]] * 6
