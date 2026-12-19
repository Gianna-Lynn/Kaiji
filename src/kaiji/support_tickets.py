"""保存经用户确认的技术支持工单，以事务和请求标识处理重复提交。"""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, StrictStr, field_validator

from kaiji.trust import safe_text


class TicketDraft(BaseModel):
    """保存用户实际确认的环境、问题与本轮已经取得的引用编号。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, frozen=True)
    question: StrictStr = Field(min_length=1, max_length=4000)
    environment: StrictStr = Field(min_length=1, max_length=512)
    evidence_ids: tuple[StrictStr, ...] = Field(default=(), max_length=20)

    @field_validator("question", "environment")
    @classmethod
    def validate_text(cls, text: str) -> str:
        """工单是持久数据，拒绝含凭证和控制符的文本。"""
        if not safe_text(text):
            raise ValueError("请删除敏感字段")
        return text

    @field_validator("evidence_ids")
    @classmethod
    def validate_ids(cls, keys: tuple[str, ...]) -> tuple[str, ...]:
        """拒绝空编号和重复引用，保证用户看到的每一项都能单独核查。"""
        if len(set(keys)) != len(keys) or any(not key or len(key) > 256 for key in keys):
            raise ValueError("工单证据编号无效或重复")
        return keys


def submit_ticket(database: Path, request_id: str, draft: TicketDraft, *, confirmed: bool) -> int | None:
    """同一确认请求只产生一张工单；同一标识携带不同内容时拒绝覆盖。"""
    if type(confirmed) is not bool:
        raise TypeError("确认状态必须为布尔值")
    if not confirmed:
        return None
    with closing(sqlite3.connect(database, timeout=10)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        return write_ticket(db, request_id, draft)


def write_ticket(db: sqlite3.Connection, request_id: str, draft: TicketDraft) -> int:
    """仅供已完成审批的分支复用。调用方持有事务，负责提交或回滚。"""
    if not db.in_transaction:
        raise RuntimeError("写入必须处于审批事务中")
    if not isinstance(request_id, str) or not request_id.strip():
        raise ValueError("请求标识不能为空")
    checked = TicketDraft.model_validate(draft.model_dump(mode="json"))
    payload = json.dumps(checked.model_dump(mode="json"), ensure_ascii=False, sort_keys=True)
    db.execute("CREATE TABLE IF NOT EXISTS tickets "
               "(id INTEGER PRIMARY KEY, request_id TEXT NOT NULL UNIQUE, draft TEXT NOT NULL)")
    db.execute("INSERT INTO tickets(request_id,draft) VALUES (?,?) "
               "ON CONFLICT(request_id) DO NOTHING", (request_id, payload))
    ticket_id, saved = db.execute("SELECT id,draft FROM tickets WHERE request_id=?",
                                  (request_id,)).fetchone()
    if saved != payload:
        raise ValueError("同一确认请求对应的草稿已经改变，请重新确认")
    return ticket_id
