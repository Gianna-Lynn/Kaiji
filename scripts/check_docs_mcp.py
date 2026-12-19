"""从 Kaiji 执行器对独立 Azusa MCP 服务验证搜索、回查、空结果和工具错误。"""

import argparse
import asyncio
import sys
from pathlib import Path

from kaiji.models import ToolCall
from kaiji.support_mcp import BUILTIN, open_registry
from kaiji.tools import ToolExecutor


async def check(server: Path | str):
    """执行真实 stdio 往返并核对结构化工具结果。"""
    async with open_registry(sys.executable, server) as registry:
        executor = ToolExecutor(registry)

        async def call(name, **args):
            return await asyncio.to_thread(executor.execute, ToolCall(call_id=name, name=name, arguments=args))

        found = await call("search_docs", query="sqlite3.connect autocommit", version="3.12", k=1)
        assert found.ok, found.error
        hit = found.output["hits"][0]
        evidence = await call("get_evidence", evidence_id=hit["evidence_id"])
        assert evidence.ok and evidence.output == hit
        empty = await call("search_docs", query="zzzzqzxynothere")
        assert empty.ok and empty.output == {"hits": []}
        invalid = await call("get_evidence", evidence_id="missing")
        assert not invalid.ok and not invalid.error.retryable
    disconnected = await call("get_evidence", evidence_id=hit["evidence_id"])
    assert not disconnected.ok and disconnected.error.retryable
    print("通过：实际命中、原文回查、空结果、工具错误与断连")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", nargs="?", default=BUILTIN)
    asyncio.run(check(parser.parse_args().server))
