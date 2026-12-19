"""保存经用户确认的技术支持工单，以事务和请求标识处理重复提交。"""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, StrictStr


class TicketDraft(BaseModel):
    """保存用户实际确认的环境、问题与本轮已经取得的引用编号。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, frozen=True)
    question: StrictStr = Field(min_length=1)
    environment: StrictStr = Field(min_length=1)
    evidence_ids: tuple[StrictStr, ...] = ()


def submit_ticket(database: Path, request_id: str, draft: TicketDraft, *, confirmed: bool) -> int | None:
    """同一确认请求只产生一张工单；同一标识携带不同内容时拒绝覆盖。"""
    if type(confirmed) is not bool:
        raise TypeError("确认状态必须为布尔值")
    if not confirmed:
        return None
    if not isinstance(request_id, str) or not request_id.strip():
        raise ValueError("请求标识不能为空")
    payload = json.dumps(draft.model_dump(mode="json"), ensure_ascii=False, sort_keys=True)
    with closing(sqlite3.connect(database, timeout=10)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS tickets "
                   "(id INTEGER PRIMARY KEY, request_id TEXT NOT NULL UNIQUE, draft TEXT NOT NULL)")
        db.execute("INSERT INTO tickets(request_id,draft) VALUES (?,?) "
                   "ON CONFLICT(request_id) DO NOTHING", (request_id, payload))
        ticket_id, saved = db.execute("SELECT id,draft FROM tickets WHERE request_id=?",
                                      (request_id,)).fetchone()
        if saved != payload:
            raise ValueError("同一确认请求对应的草稿已经改变，请重新确认")
        return ticket_id
