"""将独立进程中发现的 Azusa MCP 只读工具封装成 Kaiji 工具。"""

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from pydantic import BaseModel, ConfigDict, Field

from kaiji.tools import ToolDefinition, ToolExecutionError, ToolRegistry


class SearchArgs(BaseModel):
    """查询及用户提供的软件版本。"""

    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1)
    version: str | None = None
    k: int = Field(default=3, ge=1, le=20)


class EvidenceArgs(BaseModel):
    """回查搜索工具返回的稳定编号。"""

    model_config = ConfigDict(extra="forbid")
    evidence_id: str = Field(min_length=1)


class Evidence(EvidenceArgs):
    """可直接向用户展示的证据。"""

    version: str
    text: str
    url: str
    title: str


class SearchResults(BaseModel):
    """检索成功但没有命中时返回空列表。"""

    hits: list[Evidence]


@asynccontextmanager
async def open_registry(python: str, server: Path):
    """在整个会话期间复用 stdio；运行时须在事件循环以外的线程执行。"""
    loop = asyncio.get_running_loop()
    params = StdioServerParameters(command=python, args=[str(server.resolve(strict=True))])
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()
        remote = {t.name: t for t in (await client.list_tools()).tools}
        registry = ToolRegistry()

        def handler(name):
            def invoke(args):
                request = asyncio.run_coroutine_threadsafe(
                    client.call_tool(name, args.model_dump(exclude_none=True)), loop)
                try:
                    response = request.result(timeout=15)
                except Exception as exc:
                    request.cancel()
                    raise ToolExecutionError(f"MCP 连接或等待失败 {type(exc).__name__}", retryable=True) from exc
                if response.isError:
                    raise ToolExecutionError(f"MCP 工具返回错误 {name}", retryable=False)
                data = response.structuredContent
                if not isinstance(data, dict):
                    raise ToolExecutionError("MCP 响应缺少结构化数据", retryable=False)
                if name == "get_evidence":
                    if data.get("evidence_id") != args.evidence_id:
                        raise ToolExecutionError("回查证据编号不一致", retryable=False)
                    return data
                return {"hits": [Evidence(version=version, **{k:hit[k] for k in ("text","url","title","evidence_id")})
                                 for version,hits in data.items() for hit in hits]}
            return invoke

        for name, arguments, result in [("search_docs", SearchArgs, SearchResults),
                                        ("get_evidence", EvidenceArgs, Evidence)]:
            tool = remote[name]
            expected = set(arguments.model_fields)
            if set(tool.inputSchema["properties"]) != expected:
                raise ValueError(f"MCP 工具输入契约与本地不一致 {name}")
            registry.register(ToolDefinition(name, tool.description, arguments, result,
                                             handler(name), timeout_seconds=16, read_only=True))
        yield registry
