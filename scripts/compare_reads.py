"""在相同的两次只读调用上测量串行与并行调度，并可选运行真实跨版本查询。"""

import argparse
import asyncio
import sys
from pathlib import Path
from statistics import median
from time import perf_counter, sleep

from pydantic import BaseModel

from kaiji.deepseek_budget import DEFAULT_LEDGER, Budget
from kaiji.models import ToolCall
from kaiji.tools import ToolDefinition, ToolExecutor, ToolRegistry


class Version(BaseModel):
    """固定实验的版本输入与输出。"""
    version: str


def read(args):
    """每个请求模拟同样的外部等待。"""
    sleep(0.05)
    return args


def compare():
    """交替运行两种策略，断言每次返回顺序一致。"""
    registry = ToolRegistry()
    registry.register(ToolDefinition("read", "读取版本", Version, Version, read, read_only=True))
    executor = ToolExecutor(registry)
    calls = tuple(ToolCall(call_id=v, name="read", arguments={"version": v}) for v in ("3.11", "3.12"))
    times = {1: [], 2: []}
    for trial in range(10):
        for workers in ((1, 2) if trial % 2 else (2, 1)):
            start = perf_counter()
            results = executor.execute_many(calls, workers=workers)
            times[workers].append((perf_counter() - start) * 1000)
            assert [r.output["version"] for r in results] == ["3.11", "3.12"]
    for workers, values in times.items():
        print(f"{workers} 线程，10 轮中位耗时 {median(values):.2f} ms")


async def live(server):
    """检查真实工具调用的分组、证据版本及最终引用。"""
    from kaiji.support import SupportSession
    from kaiji.support_mcp import open_registry

    events = []
    async with open_registry(sys.executable, server) as registry:
        session = SupportSession(registry, Path(".cache/compare.sqlite"), DEFAULT_LEDGER, progress=events.append)
        result = await session.turn(
            "对比 Python 3.11 和 3.12 的 sqlite3.connect 签名，哪版支持 autocommit？"
            "请一次并行搜索两个版本，再并行回查两处官方签名。只给结论并分别链接原文。")
        print("进度", events)
        print(result["status"], result["answer"])
        print("费用上界（微元）", Budget(DEFAULT_LEDGER).summary())
        assert result["status"] == "completed"
        for version in ("3.11", "3.12"):
            assert any(e["version"].startswith(version) and e["url"] in result["answer"]
                       for e in session.evidence.values())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-server", type=Path)
    args = parser.parse_args()
    compare()
    if args.live_server:
        asyncio.run(live(args.live_server))
