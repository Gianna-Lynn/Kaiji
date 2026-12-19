"""离线运行签名、澄清、记忆、审批和故障回归，输出逐题结果供定位。"""

from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from kaiji.approvals import Approvals
from kaiji.memory import MemoryStore
from kaiji.models import ToolCall
from kaiji.support import SupportSession
from kaiji.support_mcp import open_registry
from kaiji.team import plan_for
from kaiji.tools import ToolExecutor, ToolRegistry

# 显式期望值与运行时资源分离。行号来自两个固定版本，0 表示演示库没有该条目。
SPECS = (
    ("sqlite3.connect", (258, 259), "uri", "loop"),
    ("asyncio.create_task", (233, 241), "context", "eager_start"),
    ("asyncio.TaskGroup", (311, 324), "", "loop"),
    ("asyncio.sleep", (379, 392), "delay", "loop"),
    ("asyncio.timeout", (569, 631), "delay", "when"),
    ("asyncio.wait_for", (688, 744), "aw", "loop"),
    ("asyncio.wait", (748, 804), "return_when", "loop"),
    ("asyncio.to_thread", (829, 889), "func", "executor"),
    ("asyncio.eager_task_factory", (0, 535), "loop", "eager_start"),
)
VERSIONS = ("3.11", "3.12")


def factory(registry, path):
    """不同会话不共享上下文，复用文档服务进程。"""
    def session(*, owner=None, thread=None):
        tools = ToolRegistry()
        for definition in registry.definitions():
            tools.register(definition)
        return SupportSession(tools, path, path.with_name("never_charged"), offline=True,
                              memory=MemoryStore(path, owner) if owner else None,
                              approvals=Approvals(path, owner, thread) if thread else None)
    return session


async def exercise(registry, path):
    """真实执行运行时与 MCP，按事先声明的期望值打分。用于诊断任务，不代表生成质量。"""
    session = factory(registry, path)
    executor = ToolExecutor(registry)
    rows = []

    def record(group, name, observed, expected):
        """保留预期与实际差异，不能用缺少某个字段代替通过。"""
        rows.append({"id": f"{group}/{name}", "group": group, "passed": observed == expected,
                     "expected": expected, "observed": observed})

    for api, lines, positive, negative in SPECS:
        base = session()
        unknown = await base.turn(f"调用 {api} 报错，应该核对哪个签名？")
        record("clarify", api, [unknown["status"], len(unknown.get("trace", []))], ["needs_version", 0])
        result = await base.turn("Python 3.10")
        record("unavailable", api, ["无法核实" in (result.get("answer") or ""), len(base.evidence)],
               [True, 0])
        if all(lines):
            compare = await session().turn(f"比较 Python 3.11 和 3.12 的 {api} 签名")
            answer = compare.get("answer") or ""
            record("both", api, [answer.count("github.com"), *(f"#L{n}-" in answer for n in lines)],
                   [2, True, True])

        for version, line in zip(VERSIONS, lines, strict=True):
            if line == 0:
                continue
            key = f"{version}/{api}"
            for param, expected in ((positive, "已列出"), (negative, "未列出")):
                prompt = f"Python {version} 的 {api} 是否声明 {param} 参数？" if param else (
                    f"Python {version} 的 {api} 签名是什么？")
                reply = await session().turn(prompt)
                answer = reply.get("answer") or ""
                claim = param + " " + expected if param else "TaskGroup()"
                record("signature", key + "/" + (param or "empty"),
                       [reply["status"], claim in answer, f"#L{line}-" in answer, f"Python {version}.0" in answer,
                        [a["tools"] for a in reply.get("agents", [])]],
                       ["completed", True, True, True, [["search_docs"], ["get_evidence"], []]])

            result = await asyncio.to_thread(executor.execute, ToolCall(
                name="get_evidence", call_id="broken", arguments={"evidence_id": f"unrelated-{key}"}))
            record("wrong_id", key, [result.ok, result.output is None, result.error is not None], [False, True, True])

        if all(lines):
            owner = "tester" + str(lines[0])
            await session(owner=owner).turn("/remember version 3.11")
            prior = await session(owner=owner).turn(f"请查 {api} 签名")
            override = await session(owner=owner).turn(f"我实际用 3.12，请查 {api} 签名")
            guest = await session(owner="visitor").turn(f"请查 {api} 签名")
            record("memory", api, [f"#L{lines[0]}-" in (prior.get("answer") or ""),
                                   f"#L{lines[1]}-" in (override.get("answer") or ""), guest["status"]],
                   [True, True, "needs_version"])
            for confirm in (False, True):
                thread = "approve" if confirm else "reject"
                client = session(owner=owner, thread=thread)
                staged = await client.turn(f"Python 3.11 调用 {api} 失败，请建单")
                reopened = session(owner=owner, thread=thread)
                premature = await reopened.turn("/confirm")
                restored = await reopened.turn("/resume")
                decided = await reopened.turn("/confirm" if confirm else "/reject")
                replayed = await reopened.turn("/confirm")
                with closing(sqlite3.connect(path)) as db:
                    exists = db.execute("SELECT name FROM sqlite_master WHERE name='tickets'").fetchone()
                    count = db.execute("SELECT count(*) FROM tickets WHERE request_id=?",
                                       (staged.get("revision"),)).fetchone()[0] if exists else 0
                record("ticket", api + "/" + thread, [staged["status"], premature["status"],
                       restored.get("revision") == staged.get("revision"), len(restored.get("sources", [])),
                       decided["status"], decided == replayed, count],
                       ["awaiting_confirmation", "stale_draft", True, 1, "created" if confirm else "rejected",
                        True, int(confirm)])

    for phrase in ("建单", "创建工单", "生成工单", "草拟工单", "起草工单", "准备工单", "create a ticket"):
        for prefix, expected in (("请", True), ("请不要", False)):
            record("intent", prefix + phrase, plan_for(prefix + phrase, None).ticket, expected)
    if path.with_name("never_charged").exists():
        raise RuntimeError("离线组不应触发任何模型请求")
    return rows


async def run(path):
    """使用内置 stdio 服务，确保没有外部密钥也能执行全部任务。"""
    async with open_registry(sys.executable) as registry:
        return await exercise(registry, path)


def summarize(rows):
    """输出每类真实分母和错误编号。"""
    counts = Counter(row["group"] for row in rows)
    if len({row["id"] for row in rows}) != len(rows):
        raise ValueError("重复用例")
    failures = [r for r in rows if r["observed"] != r["expected"]]
    return {"total": len(rows), "counts": dict(counts), "failed": [r["id"] for r in failures]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as directory:
        rows = asyncio.run(run(Path(directory) / "test.sqlite"))
    if args.output:
        with args.output.open("x", encoding="utf8") as stream:
            for row in rows:
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
    report = summarize(rows)
    print(report)
    if report["failed"]:
        raise SystemExit(1)
