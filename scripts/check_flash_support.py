"""以固定公开问题验收 Flash Max、MCP 与引用回查，避免保存原始对话。"""

import argparse
import asyncio
import sys
from pathlib import Path

from kaiji.deepseek_budget import Budget, DEFAULT_LEDGER
from kaiji.support import SupportSession
from kaiji.support_mcp import open_registry


async def check(server: Path):
    """逐项核实模型动作与原文，任意失败均打印费用上界。"""
    try:
        async with open_registry(sys.executable, server) as registry:
            session = SupportSession(registry, Path(".cache/check-tickets.sqlite"), DEFAULT_LEDGER)
            prompt = "sqlite3.connect 提示 autocommit 是无效关键字，请查官方签名并引用原文，只回答参数是否存在。"
            clarification = await session.turn(prompt)
            assert clarification["status"] == "needs_version"
            answer = await session.turn("3.11")
            tools = [event["data"]["tool_name"] for event in answer["trace"]
                     if event["event"] == "tool_result" and event["data"]["ok"]]
            print("停止原因", answer["status"], "成功工具", tools)
            if answer["status"] != "completed":
                for event in answer["trace"]:
                    if event["event"] == "model_failure":
                        print("模型失败", event["data"].get("failure", {}).get("code"))
                raise RuntimeError("模型未完成")
            print(answer["answer"])
            assert tools.index("search_docs") < tools.index("get_evidence")
            assert any(e["version"].startswith("3.11") and "L258-L261" in e["url"]
                       and e["url"] in answer["answer"] for e in session.evidence.values())
    finally:
        print("账本（微元）", Budget(DEFAULT_LEDGER).summary())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    asyncio.run(check(parser.parse_args().server))
