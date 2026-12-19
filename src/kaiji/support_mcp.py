"""连接显式配置的文档 MCP 服务，按本地许可与结构契约暴露工具。"""

import asyncio
import re
from contextlib import AsyncExitStack, asynccontextmanager
from urllib.parse import urlsplit

import httpx
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from pydantic import BaseModel, ConfigDict, Field, model_validator

from kaiji.tools import ToolDefinition, ToolExecutionError, ToolRegistry
from kaiji.trust import checked_source


class SearchArgs(BaseModel):
    """查询及用户提供的软件版本。"""

    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=1024)
    version: str | None = Field(default=None, max_length=20)
    k: int = Field(default=3, ge=1, le=20, strict=True)


class EvidenceArgs(BaseModel):
    """回查搜索工具返回的稳定编号。"""

    model_config = ConfigDict(extra="forbid")
    evidence_id: str = Field(min_length=1, max_length=128)


class Evidence(EvidenceArgs):
    """可直接向用户展示的证据。"""

    version: str
    text: str
    url: str
    title: str

    @model_validator(mode="before")
    @classmethod
    def original(cls, data):
        """互不信任的传输适配器都要经过同一段落校验。"""
        return checked_source(data)


class SearchResults(BaseModel):
    """检索成功但没有命中时返回空列表。"""

    hits: list[Evidence]


BUILTIN = Path(__file__).with_name("docs_server.py")
CONTRACTS = {
    "search_docs": (SearchArgs, SearchResults, "按 Python 版本查找文档，未知版本可留空。"),
    "get_evidence": (EvidenceArgs, Evidence, "按当前服务返回的 evidence_id 读取原文和版本。"),
}


def validate_endpoint(address: str) -> str:
    """个人演示只连接给定端口的本机 /mcp，禁用重定向与环境代理。"""
    parts = urlsplit(address)
    if (parts.scheme != "http" or parts.hostname != "127.0.0.1" or not parts.port
            or parts.netloc != f"127.0.0.1:{parts.port}" or parts.path != "/mcp"
            or parts.query or parts.fragment):
        raise ValueError("HTTP 服务地址应为 http://127.0.0.1:端口/mcp")
    return address


def check_schema(name: str, schema: dict) -> None:
    """检查许可内的必填项和输入类型，远端描述不能更改本地授权。"""
    expected = CONTRACTS[name][0].model_json_schema()
    props = schema.get("properties", {})
    if (schema.get("type") != "object" or set(props) != set(expected["properties"])
            or set(schema.get("required", [])) != set(expected.get("required", []))):
        raise ValueError(f"MCP 工具输入字段不一致 {name}")
    for field, local in expected["properties"].items():
        incoming = props[field]
        types = {item.get("type") for item in incoming.get("anyOf", [incoming])}
        want = {item.get("type") for item in local.get("anyOf", [local])}
        if types != want:
            raise ValueError(f"MCP 工具输入类型不一致 {name}.{field}")


async def discover(client: ClientSession) -> set[str]:
    """读取有限页数的工具，拒绝重复名称与循环游标。"""
    names = set()
    cursors = set()
    cursor = None
    for _ in range(16):
        page = await client.list_tools(cursor=cursor) if cursor else await client.list_tools()
        for tool in page.tools:
            if tool.name in names:
                raise ValueError("远端工具名重复")
            names.add(tool.name)
            if tool.name in CONTRACTS:
                check_schema(tool.name, tool.inputSchema)
        cursor = page.nextCursor
        if not cursor:
            return names
        if cursor in cursors:
            raise ValueError("工具列表游标重复")
        cursors.add(cursor)
    raise ValueError("工具发现超过页数限制")


def bind_tool(loop, client, name):
    """在同步执行器线程中等待异步 MCP 回包，区分断连和业务拒绝。"""
    def invoke(args):
        """只提取允许的结构化字段，校验编号和版本。"""
        request = asyncio.run_coroutine_threadsafe(
            client.call_tool(name, args.model_dump(exclude_none=True)), loop)
        try:
            response = request.result(timeout=15)
        except Exception as exc:
            request.cancel()
            raise ToolExecutionError(f"MCP 连接或等待失败 {type(exc).__name__}", retryable=True) from exc
        if response.isError:
            raise ToolExecutionError(f"MCP 工具返回错误 {name}", retryable=False)
        try:
            return _extract(name, args, response.structuredContent)
        except (TypeError, ValueError, KeyError, AttributeError, UnicodeError):
            # 脱敏错误面向后续模型，禁止透传远端数据或 Pydantic 的原始输入。
            raise ToolExecutionError("MCP 文档未通过结构或来源核对", retryable=False) from None
    return invoke


def _extract(name: str, args, data):
    """只组装受许可的字段，不将远程额外描述带入模型。"""
    if not isinstance(data, dict):
        raise ToolExecutionError("MCP 响应缺少结构化数据", retryable=False)
    if name == "get_evidence":
        if data.get("evidence_id") != args.evidence_id:
            raise ToolExecutionError("回查证据编号不一致", retryable=False)
        return checked_source(data)
    if len(data) > 2 or set(data) - {"3.11.0", "3.12.0"}:
        raise ValueError("未知文档版本")
    hits = []
    for version, matches in data.items():
        if args.version and not (version == args.version or version.startswith(args.version + ".")):
            raise ToolExecutionError("搜索版本不一致", retryable=False)
        if not isinstance(matches, list) or len(matches) > args.k:
            raise ToolExecutionError("搜索结果数量不合法", retryable=False)
        for hit in matches:
            if hit.get("version", version) != version:
                raise ToolExecutionError("命中版本不一致", retryable=False)
            hits.append(Evidence(version=version, **{k: hit[k] for k in ("text", "url", "title", "evidence_id")}))
    if len(hits) != len({e.evidence_id for e in hits}):
        raise ValueError("重复证据编号")
    return {"hits": hits}


@asynccontextmanager
async def open_registry(python: str, server: Path | str = BUILTIN, *,
                        extra: dict[str, Path | str] | None = None):
    """主服务保留原工具名，额外服务用本地名称隔离，异常时逆序关闭全部资源。"""
    loop = asyncio.get_running_loop()
    services = {"": server}
    for alias, target in (extra or {}).items():
        if not re.fullmatch("[a-z][a-z0-9_]{0,23}", alias):
            raise ValueError("服务别名非法")
        services[alias] = target
    if len(services) > 4:
        raise ValueError("最多连接四个服务")
    registry = ToolRegistry()
    async with AsyncExitStack() as stack:
        for alias, target in services.items():
            if isinstance(target, str) and "://" in target:
                address = validate_endpoint(target)
                http = await stack.enter_async_context(httpx.AsyncClient(
                    timeout=20, trust_env=False, follow_redirects=False))
                streams = await stack.enter_async_context(streamable_http_client(address, http_client=http))
            else:
                path = Path(target).resolve(strict=True)
                params = StdioServerParameters(command=python, args=[str(path)])
                streams = await stack.enter_async_context(stdio_client(params))
            client = await stack.enter_async_context(ClientSession(*streams[:2]))
            async with asyncio.timeout(20):
                await client.initialize()
                names = await discover(client)
            if not CONTRACTS.keys() <= names:
                raise ValueError("文档 MCP 缺少必需工具")
            for name, (arguments, result, description) in CONTRACTS.items():
                public = f"{alias}__{name}" if alias else name
                registry.register(ToolDefinition(public, description, arguments, result,
                                                 bind_tool(loop, client, name), timeout_seconds=16,
                                                 read_only=True))
        yield registry
