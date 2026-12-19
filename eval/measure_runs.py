"""封存同题运行的白名单事件，按原始账本核对付费部分，并注入一次过期审批。"""

import argparse
import asyncio
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from kaiji.approvals import Approvals
from kaiji.deepseek_budget import Budget, DEFAULT_LEDGER
from kaiji.support import SupportSession
from kaiji.support_mcp import open_registry
from kaiji.support_tickets import TicketDraft
from kaiji.timeline import aggregate


async def sample(destination: Path, database: Path, live=False):
    """只输出脱敏树。以独占账本执行真实样例，避免其他并发实验混入交叉核对。"""
    runs = []
    budget = Budget(DEFAULT_LEDGER)
    before = budget.summary()
    questions = (
        "Python 3.11 的 sqlite3.connect 是否声明了 autocommit 参数？请给出签名依据和链接。",
        "Python 3.12 的 asyncio.wait_for 有 loop 参数吗？请只回答签名与原文链接。",
    )
    with destination.open("x", encoding="utf8") as stream:
        for strategy in (("single", "team") if live else ("single",)):
            async with open_registry(sys.executable) as registry:
                assistant = SupportSession(registry, database, DEFAULT_LEDGER,
                                           strategy=strategy, offline=not live)
                for question in questions:
                    result = await assistant.turn(question)
                    trace = assistant.last_timeline
                    runs.append(trace)
                    stream.write(json.dumps(trace.record(), ensure_ascii=False) + "\n")
                    stream.flush()
                    print(strategy, result["status"], trace.trace_id, flush=True)
                    if budget.summary()["reserved"] > before["reserved"]:
                        raise RuntimeError("本次网络预留未释放，停止调用")
        if not live:
            now = [1]
            approvals = Approvals(database, "example", "test", ttl_seconds=1, clock=lambda: now[0])
            approvals.stage(TicketDraft(question="演示", environment="3.11"), {})
            now[0] += 1
            async with open_registry(sys.executable) as registry:
                session = SupportSession(registry, database, DEFAULT_LEDGER, offline=True, approvals=approvals)
                result = await session.turn("/confirm")
                assert result["status"] == "expired"
                runs.append(session.last_timeline)
                stream.write(json.dumps(runs[-1].record(), ensure_ascii=False) + "\n")
    after = budget.summary()
    metrics = aggregate(runs)
    for field, source in (("micro_cny", "settled"), ("reserved", "reserved"), ("calls", "requests")):
        if metrics[field] != after[source] - before[source]:
            raise ValueError("本轮统计与计量账本存在差异 " + field)
    print(metrics)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory() as tmp:
        asyncio.run(sample(args.output, Path(tmp) / "example.sqlite", args.live))
