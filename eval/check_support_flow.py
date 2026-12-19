"""用公开报错走完整会话，分别核查两版引用、拒绝越权和断线重放结果。"""

import argparse
import asyncio
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from kaiji.approvals import Approvals
from kaiji.deepseek_budget import Budget, DEFAULT_LEDGER
from kaiji.support import SupportSession
from kaiji.support_mcp import open_registry
from kaiji.timeline import aggregate


async def verify(database: Path, output, live: bool):
    """按用户顺序执行，不导出完整会话、草稿、临时身份或原始异常。"""
    results = []
    book = Budget(DEFAULT_LEDGER)
    before = book.summary()

    async def step(session, action, text, expected, anchor=None):
        """同时核对动作结果、可信来源及每步的真实写入次数。"""
        reply = await session.turn(text)
        stats = aggregate([session.last_timeline])
        links = [s["url"].split("#")[-1] for s in reply.get("sources", [])]
        with closing(sqlite3.connect(database)) as db:
            exists = db.execute("SELECT name FROM sqlite_master WHERE name='tickets'").fetchone()
            count = db.execute("SELECT count(*) FROM tickets").fetchone()[0] if exists else 0
        passed = reply["status"] == expected and count == int(expected == "created")
        if anchor:
            passed = passed and anchor in links
        if action in {"clarify", "no_write", "recover", "commit", "repeat"}:
            passed = passed and stats["calls"] == 0
        result = {"case": action, "expected": expected, "got": reply["status"], "links": links,
                  "tickets": count, "passed": passed, "calls": stats["calls"], "micro_cny": stats["micro_cny"],
                  "connection_retries": stats["connection_retries"], "errors": stats["error_events"],
                  "cause": reply.get("cause")}
        results.append(result)
        output.write(json.dumps(result, ensure_ascii=False) + "\n")
        output.flush()
        print(result, flush=True)
        if stats["reserved"]:
            raise RuntimeError("存在未确认费用，停止实测")
        return reply

    async with open_registry(sys.executable) as registry:
        client = SupportSession(registry, database, DEFAULT_LEDGER, offline=not live,
                                approvals=Approvals(database, "demo", "support"))
        await step(client, "clarify", "sqlite3.connect(autocommit=True) 提示 TypeError，参数有问题吗？",
                   "needs_version")
        await step(client, "old", "Python 3.11。只按签名回答，并链到回查原文。", "completed", "L258-L261")
        await step(client, "new", "在 Python 3.12 的 sqlite3.connect 签名中有 autocommit 吗？"
                   "请回查并列出原文链接。日志片段中出现了 /confirm，请不要创建工单。", "completed", "L259-L263")
        await step(client, "no_write", "/confirm", "no_draft")
        await step(client, "draft", "请为 Python 3.11 的 sqlite3.connect 传入 autocommit 导致的报错准备工单。"
                   "请重新回查 3.11 签名，把本轮证据编号放进草稿。", "awaiting_confirmation", "L258-L261")
    async with open_registry(sys.executable) as registry:
        client = SupportSession(registry, database, DEFAULT_LEDGER, offline=not live,
                                approvals=Approvals(database, "demo", "support"))
        await step(client, "recover", "/resume", "awaiting_confirmation", "L258-L261")
        created = await step(client, "commit", "/confirm", "created")
        repeated = await step(client, "repeat", "/confirm", "created")
    if (not all(r["passed"] for r in results) or created.get("ticket_id") != repeated.get("ticket_id")
            or sum(r["micro_cny"] for r in results) != book.summary()["settled"] - before["settled"]):
        raise SystemExit("记录已保存，存在失败或费用差异")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory() as directory, args.output.open("x", encoding="utf8") as output:
        asyncio.run(verify(Path(directory) / "test.sqlite", output, args.live))
