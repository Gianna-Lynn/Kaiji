"""持久化用户明确保存的环境和处理经历，用受限字段为新会话提供提示。"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from contextlib import closing
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path

DAY = 86400
ENVIRONMENT = {
    "version": r"3\.[0-9]{1,2}(?:\.[0-9]{1,2})?",
    "os": r"Windows|Linux|macOS",
    "upgrade": r"可以升级|禁止升级",
}
CASE = r"(sqlite3|asyncio) ([A-Za-z]{1,32}Error) (已解决|未解决) (3\.[0-9]{1,2}(?:\.[0-9]{1,2})?)"
VERSION = re.compile(r"(?<![\d.])3\.[0-9]{1,2}(?:\.[0-9]{1,2})?(?![\d.])")


@dataclass(frozen=True)
class Memory:
    """每项有单独的来源、有效期和优先级。"""

    key: str
    value: str
    source: str
    updated: int
    expires: int
    importance: int


def valid_memory(item: Memory) -> bool:
    """跨进程读取也检查来源、期限和键值语义，防止损坏记录进入提示。"""
    if (item.source != "user_confirmed" or not isinstance(item.key, str) or not isinstance(item.value, str)
            or any(type(n) is not int for n in (item.importance, item.updated, item.expires))
            or not 1 <= item.importance <= 3 or not DAY <= item.expires - item.updated <= DAY * 365):
        return False
    if item.key in ENVIRONMENT:
        return re.fullmatch(ENVIRONMENT[item.key], item.value) is not None
    match = re.fullmatch(CASE, item.value)
    if not match:
        return False
    module, error, _, version = match.groups()
    return item.key == f"case.{module}.{error}.{version}"


def candidates(text: str) -> dict[str, str]:
    """只识别无歧义的候选，拒绝自动把比较题、否定句当成偏好。"""
    result = {}
    versions = set(VERSION.findall(text))
    if (len(versions) == 1 and re.search(r"(?:我用|使用|环境是|版本是|当前是|运行于)", text)
            and not re.search(r"不使用|不是|并非|[?？]", text)):
        result["version"] = versions.pop()
    for key in ("os", "upgrade"):
        matches = set(re.findall(ENVIRONMENT[key], text))
        if len(matches) == 1 and not re.search(r"不可以升级|不是|并非|[?？]", text):
            result[key] = matches.pop()
    return result


class MemoryStore:
    """每次操作均绑定本地身份。输入来自显式命令，模型与工具没有写接口。"""

    def __init__(self, path: Path, owner: str, *, clock=time.time):
        if not isinstance(owner, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", owner):
            raise ValueError("本地身份应为 1 至 100 位字母数字、下划线或短横线")
        self._owner = sha256(owner.encode()).hexdigest()
        self.path = path
        self._clock = clock
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path, timeout=10)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS memories(
                owner TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL,
                source TEXT NOT NULL, updated INTEGER NOT NULL, expires INTEGER NOT NULL,
                importance INTEGER NOT NULL, PRIMARY KEY(owner,key))""")

    def save(self, field: str, value: str, *, ttl_days: int = 30, importance: int = 2) -> Memory:
        """显式保存或更正一个环境字段，经历按模块、错误和版本更新。"""
        if type(ttl_days) is not int or not 1 <= ttl_days <= 365:
            raise ValueError("有效期必须为 1 至 365 天")
        if type(importance) is not int or not 1 <= importance <= 3:
            raise ValueError("重要性必须为 1 至 3")
        if not isinstance(value, str):
            raise ValueError("记忆内容必须是文本")
        if field == "case":
            match = re.fullmatch(CASE, value)
            if not match:
                raise ValueError("经历格式示例为 /remember case sqlite3 TypeError 已解决 3.11")
            module, error, _, version = match.groups()
            field = f"case.{module}.{error}.{version}"
        elif field not in ENVIRONMENT or not re.fullmatch(ENVIRONMENT[field], value):
            raise ValueError("环境仅接受 version 3.11、os Windows/Linux/macOS、upgrade 可以升级/禁止升级 等固定格式")
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            now = int(self._clock())
            item = Memory(field, value, "user_confirmed", now, now + ttl_days * DAY, importance)
            db.execute("""INSERT INTO memories VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(owner,key) DO UPDATE SET value=excluded.value,source=excluded.source,
                updated=excluded.updated,expires=excluded.expires,importance=excluded.importance""",
                       (self._owner, item.key, item.value, item.source, item.updated, item.expires, item.importance))
        return item

    def items(self) -> list[Memory]:
        """按作用域清除过期项并读取有效内容，避免加载其他用户的资料。"""
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.execute("DELETE FROM memories WHERE owner=? AND expires<=?", (self._owner, int(self._clock())))
            rows = db.execute("""SELECT key,value,source,updated,expires,importance
                                 FROM memories WHERE owner=? ORDER BY key""", (self._owner,))
            return [item for row in rows if valid_memory(item := Memory(*row))]

    def forget(self, key: str) -> bool:
        """精确删除当前用户的一项记忆。"""
        if not isinstance(key, str) or not key:
            raise ValueError("请指定要忘记的字段")
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            return bool(db.execute("DELETE FROM memories WHERE owner=? AND key=?", (self._owner, key)).rowcount)

    def recall(self, text: str, session_version: str | None = None) -> dict[str, str]:
        """本轮版本优先，按模块、错误类型、重要性和时间衰减选至多两项经历。"""
        items = self.items()
        facts = {m.key: m.value for m in items if m.key in ENVIRONMENT}
        versions = set(VERSION.findall(text))
        active = versions or {session_version or facts.get("version")}
        if versions or session_version:
            facts.pop("version", None)
        if re.search(r"禁止升级|允许升级|可以升级|不能升级|不要升级", text):
            facts.pop("upgrade", None)
        if re.search(r"windows|linux|macos", text, re.I):
            facts.pop("os", None)
        scored = []
        for item in items:
            match = re.fullmatch(CASE, item.value) if item.key.startswith("case.") else None
            if not match:
                continue
            module, error, _, version = match.groups()
            if module not in text.lower() or version not in active:
                continue
            age = max(0, self._clock() - item.updated) / DAY
            score = (5 if error in text else 0) + item.importance * 0.5 ** (age / 7)
            scored.append((score, item.key, item.value))
        for _, key, value in sorted(scored, reverse=True)[:2]:
            facts[key] = value
        return facts

    def command(self, text: str) -> dict:
        """在界面层处理查改删，不发起模型调用。"""
        parts = text.split(maxsplit=2)
        if parts == ["/memory"]:
            return {"status": "memory", "items": [asdict(x) for x in self.items()]}
        if len(parts) == 3 and parts[0] == "/remember":
            item = self.save(parts[1], parts[2])
            return {"status": "remembered", "items": [asdict(item)]}
        if len(parts) == 2 and parts[0] == "/forget":
            return {"status": "forgotten" if self.forget(parts[1]) else "missing_memory", "key": parts[1]}
        raise ValueError("请使用 /memory、/remember 字段 值 或 /forget 字段")


def memory_note(fields: dict[str, str]) -> str:
    """将受限字段标作历史信息，明确不能作为文档引用或操作授权。"""
    if not fields:
        return ""
    return ("用户曾保存的环境和经历，仅供参考。当前说明优先，需回查文档，任何操作仍需确认。"
            + json.dumps(fields, ensure_ascii=False, sort_keys=True))
