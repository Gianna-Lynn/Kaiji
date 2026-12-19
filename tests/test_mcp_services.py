"""对本机 SDK 服务验证两种传输、工具发现、输入契约和技能依赖。"""

import asyncio
import socket
import sys
from types import SimpleNamespace

import pytest
import uvicorn

pytest.importorskip("mcp")

from kaiji.docs_server import SIGNATURES, make_server
from kaiji.models import ToolCall
from kaiji.skills import load_skills
from kaiji.support_mcp import BUILTIN, SearchArgs, check_schema, discover, open_registry, validate_endpoint
from kaiji.tools import ToolExecutor


def test_two_transports_and_aliases():
    """随机本机端口运行真正的 HTTP 服务，同时用子进程启动独立 stdio 服务。"""
    async def run():
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            app = make_server(port).streamable_http_app()
            server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="on"))
            task = asyncio.create_task(server.serve(sockets=[sock]))
            try:
                async with asyncio.timeout(10):
                    while not server.started:
                        if task.done():
                            await task
                            raise AssertionError("本机服务启动失败")
                        await asyncio.sleep(0.02)
                async with open_registry(sys.executable, BUILTIN, extra={
                    "mirror": f"http://127.0.0.1:{port}/mcp",
                }) as registry:
                    assert len(registry.definitions()) == 4
                    executor = ToolExecutor(registry)
                    async def call(name, **args):
                        return await asyncio.to_thread(executor.execute,
                                                       ToolCall(call_id=name, name=name, arguments=args))
                    found = await call("search_docs", query="sqlite3.connect", version="3.12", k=1)
                    assert found.ok
                    hit = found.output["hits"][0]
                    assert "autocommit" in hit["text"]
                    echoed = await call("mirror__get_evidence", evidence_id=hit["evidence_id"])
                    assert echoed.ok and echoed.output == hit
                    empty = await call("mirror__search_docs", query="zzzz", k=1)
                    assert empty.ok and empty.output == {"hits": []}
                    missing = await call("get_evidence", evidence_id="unknown")
                    assert not missing.ok and not missing.error.retryable
                stopped = await call("search_docs", query="sqlite3")
                assert not stopped.ok and stopped.error.retryable
            finally:
                server.should_exit = True
                await asyncio.wait_for(task, timeout=10)
    asyncio.run(run())


@pytest.mark.parametrize("url", [
    "http://127.0.0.1:8000/admin", "http://user@127.0.0.1:8000/mcp", "http://127.0.0.1:8000/mcp?a=1",
    "https://example.org/mcp", "http://localhost:8000/mcp", "file:///tmp/test",
])
def test_addresses(url):
    """仅支持给定端口和路径的回环地址。"""
    with pytest.raises(ValueError):
        validate_endpoint(url)


def test_discovery_rejects_drift_and_repeated_cursor():
    """字段名相同也要检查类型和必填集合。"""
    schema = SearchArgs.model_json_schema()
    check_schema("search_docs", schema)
    with pytest.raises(ValueError):
        check_schema("search_docs", {**schema, "required": ["version"]})
    schema["properties"]["k"]["type"] = "string"
    with pytest.raises(ValueError):
        check_schema("search_docs", schema)

    class Loop:
        async def list_tools(self, cursor=None):
            return SimpleNamespace(nextCursor="a", tools=[])

    with pytest.raises(ValueError, match="游标"):
        asyncio.run(discover(Loop()))


def test_skill_contracts_and_signature_ids():
    """技能只装载问题命中且工具齐备的内容。"""
    available = {"search_docs", "get_evidence", "propose_ticket"}
    assert set(load_skills("对比两个版本的报错", available)) == {"diagnose", "compare_versions"}
    assert not load_skills("对比版本", {"search_docs"})
    assert not load_skills("../../private.md", available)
    assert set(load_skills("帮我建单", available)) == {"draft_ticket"}
    assert len({s["evidence_id"] for s in SIGNATURES}) == len(SIGNATURES) == 17
    for s in SIGNATURES:
        first, last = s["evidence_id"].split(":")[1].split("-")
        assert s["url"].endswith(f"#L{first}-L{last}")
        assert len(s["text"].splitlines()) == int(last) - int(first) + 1
