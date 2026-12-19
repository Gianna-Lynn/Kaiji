"""用有限规则完成公开签名查询，供无密钥体验和离线端到端回归。"""

from __future__ import annotations

import re
from time import perf_counter
from uuid import uuid4

from kaiji.models import Message, ModelAction, ModelCallMetadata, ModelCallResult, ModelUsage, ToolCall
from kaiji.team import Plan


API = ("sqlite3.connect", "asyncio.create_task", "asyncio.wait_for", "asyncio.wait",
       "asyncio.timeout", "asyncio.sleep", "asyncio.TaskGroup", "asyncio.to_thread",
       "asyncio.eager_task_factory")
PARAMS = ("autocommit", "check_same_thread", "isolation_level", "cached_statements", "uri",
          "eager_start", "loop", "context", "name", "result", "when", "return_when", "delay",
          "timeout", "coro", "aw", "aws", "executor", "args", "func", "kwargs")


def matches(text: str, term: str) -> bool:
    """匹配完整标识符，兼容没有空格的中文问题。"""
    return re.search(r"(?<![a-z0-9_])" + re.escape(term) + r"(?![a-z0-9_])", text, re.I) is not None


def target(question: str) -> str | None:
    """先认完整 API 名，模糊时要求用户补充，不随意选择第一个结果。"""
    full = [api for api in API if matches(question, api)]
    if not full:
        full = [api for api in API if matches(question, api.split(".")[1])]
    if len(full) == 1:
        return full[0]
    if not full and matches(question, "autocommit") and matches(question, "sqlite3"):
        return API[0]
    return None


def action(name: str, arguments: list[dict]) -> ModelAction:
    """按目标版本分别生成只读调用。写草稿时只构造一个请求。"""
    calls = [ToolCall(name=name, call_id=uuid4().hex, arguments=item) for item in arguments]
    return ModelAction(kind="tool_call", tool_call=calls[0], additional_tool_calls=calls[1:])


def final(text: str) -> ModelAction:
    """结束有限状态机，只回传普通文本。"""
    return ModelAction(kind="final_answer", final_answer=text)


def explain(question: str, source: dict) -> str:
    """给出参数是否显式列出和原文，不推断未记录的行为。"""
    api = source["title"]
    signature = source["text"].split("::", 1)[-1].strip().replace("\\", "")
    signature = " ".join(signature.split())
    args = signature.partition("(")[-1]
    remainder = re.sub(re.escape(api), "", question, flags=re.I)
    params = [name for name in PARAMS if matches(remainder, name) and not (
        name == api.split(".")[1] and not matches(question, api))]
    statements = []
    for name in params:
        present = matches(args, name)
        statements.append(f"{name} " + ("已列出" if present else "未列出"))
    detail = "，".join(statements) if statements else "已查到签名"
    if api == "sqlite3.connect" and "autocommit" in params and "autocommit" not in args:
        detail += "。请检查调用中是否传入了 autocommit，可对照 3.12 的签名"
    return f"Python {source['version']} · {api}\n{detail}。\n{signature}\n{source['url']}"


class LocalDecision:
    """只替代模型决策。仍走实际运行时、MCP、审批、记忆与事件记录。"""

    def __init__(self):
        self.api = None
        self.question = ""
        self.plan = Plan((), False)

    def prepare(self, question: str, plan: Plan) -> None:
        """按本轮用户输入选择目标，后续建单可以沿用上一轮的 API。"""
        api = target(question)
        self.api = api or (self.api if plan.ticket or re.fullmatch(r"[\s.\d和与、对比比较再查呢？?]+", question) else None)
        self.question, self.plan = question, plan

    def decide(self, messages: list[Message]) -> ModelCallResult:
        """从最近一次用户输入之后的回包判断当前状态。不会发出网络模型请求。"""
        start = perf_counter()
        last = max(i for i, msg in enumerate(messages) if msg.role == "user")
        results = [msg.tool_result for msg in messages[last + 1:] if msg.tool_result]
        decision = self._next(results)
        return ModelCallResult(action=decision, metadata=ModelCallMetadata(
            model="local-rules", latency_ms=(perf_counter() - start) * 1000,
            usage=ModelUsage(input_tokens=0, output_tokens=0, total_tokens=0)))

    def _next(self, results) -> ModelAction:
        """固定路线为检索、回查、可选提案和结束。任一步失败都不合成证据。"""
        versions = self.plan.versions
        if not versions or len(versions) > 2:
            return final("请指定一个版本，或同时指定 Python 3.11 和 3.12。")
        if not self.api:
            return final("离线模式只查一个 API 的签名。请提供名称，例如 sqlite3.connect 或 asyncio.wait_for。")
        if not results:
            return action("search_docs", [{"query": self.api, "version": v, "k": 1} for v in versions])
        if any(not r.ok for r in results):
            return final("文档工具未成功返回，无法核实签名。")
        if results[-1].tool_name == "propose_ticket":
            return final("已整理草稿，核对后可写入本地工单库。")
        search = [r.output["hits"] for r in results if r.tool_name == "search_docs"]
        if len(search) != len(versions) or any(
            len(hits) != 1 or hits[0]["title"] != self.api for hits in search
        ):
            return final("本地库缺少对应的版本或签名，暂时无法核实。")
        sources = [r.output for r in results if r.tool_name == "get_evidence"]
        if not sources:
            return action("get_evidence", [{"evidence_id": hits[0]["evidence_id"]} for hits in search])
        if sources != [hits[0] for hits in search]:
            return final("检索和回查结果不一致，请核对数据源。")
        if self.plan.ticket:
            return action("propose_ticket", [{"question": self.question, "environment": "Python " + "、".join(versions),
                                               "evidence_ids": [s["evidence_id"] for s in sources]}])
        return final("\n\n".join(explain(self.question, s) for s in sources))
