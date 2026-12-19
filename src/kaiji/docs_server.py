"""提供仅含固定 CPython 签名的本机 MCP 演示服务，可用 stdio 或 Streamable HTTP。"""

import argparse
import json
import re
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

SIGNATURES = json.loads((Path(__file__).parent / "resources/signatures.json").read_text(encoding="utf8"))


def search_docs(query: str, version: str | None = None, k: int = 3) -> dict[str, Any]:
    """按 API 名称或参数查找 3.11 和 3.12 的演示签名，每个版本最多返回 k 项。"""
    if not 1 <= k <= 20 or not query.strip():
        raise ValueError("查询不能为空，k 必须为 1 到 20")
    terms = set(re.findall("[a-z_][a-z_0-9]*", query.casefold()))
    results = {}
    for target in ("3.11.0", "3.12.0"):
        if version and version not in (target, target.rsplit(".", 1)[0]):
            continue
        ranked = []
        for entry in SIGNATURES:
            if entry["version"] != target:
                continue
            module, name = entry["title"].casefold().split(".")
            parameters = set(re.findall("[a-z_][a-z_0-9]*", entry["text"].casefold().partition("(")[2]))
            score = (8 if name in terms else 0) + len(terms & parameters)
            if name == "connect" and "autocommit" in terms:
                score += 4
            if score or terms == {module}:
                ranked.append((score, entry))
        results[target] = [e for _, e in sorted(ranked, key=lambda row: -row[0])[:k]]
    return results


def get_evidence(evidence_id: str) -> dict[str, Any]:
    """仅返回本地固定编号的记录。"""
    for entry in SIGNATURES:
        if entry["evidence_id"] == evidence_id:
            return entry
    raise ValueError("示例库找不到该证据")


def make_server(port: int = 8765) -> FastMCP:
    """两种传输共用同一对只读工具，HTTP 只监听本机。"""
    server = FastMCP("Kaiji CPython signatures", host="127.0.0.1", port=port,
                     stateless_http=True, json_response=True)
    server.tool()(search_docs)
    server.tool()(get_evidence)
    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--http", action="store_true")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    make_server(args.port).run(transport="streamable-http" if args.http else "stdio")
