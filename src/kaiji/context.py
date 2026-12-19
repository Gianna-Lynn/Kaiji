"""为一次模型请求投影会话，按完整轮次保留历史并分页读取大工具输出。"""

from __future__ import annotations

import json
import re
from collections import OrderedDict
from dataclasses import asdict, dataclass
from hashlib import sha256
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from kaiji.models import Message, validate_tool_history
from kaiji.tools import ToolDefinition, ToolExecutionError


class ContextOverflow(ValueError):
    """必需的当前轮次已超过消息预算，调用方应停止发送。"""


@dataclass(frozen=True)
class ContextPolicy:
    """消息预算按 UTF-8 字节保守估算，调用方另留系统提示、工具 Schema 和生成空间。"""

    mode: Literal["full", "window", "summary", "hybrid"] = "hybrid"
    budget: int = 32_000
    recent_turns: int = 4
    output_limit: int = 4096

    def __post_init__(self):
        if self.mode not in ("full", "window", "summary", "hybrid"):
            raise ValueError("未知上下文策略")
        if any(type(n) is not int or n <= 0 for n in (self.budget, self.recent_turns, self.output_limit)):
            raise ValueError("上下文限制必须是正整数")


@dataclass(frozen=True)
class ContextStats:
    """仅记录大小和压缩动作，便于按步骤检查。"""

    mode: str
    before: int
    after: int
    removed_turns: int
    archived: int
    summary: bool
    fallback: bool


class PageRequest(BaseModel):
    """请求当前会话中工具结果的一页。"""

    model_config = ConfigDict(strict=True, extra="forbid")
    handle: str = Field(pattern=r"^[0-9a-f]{64}$")
    offset: int = Field(default=0, ge=0)


class ResultPage(BaseModel):
    """返回固定大小的片段及下一段字符偏移。"""

    text: str
    next_offset: int | None


def message_cost(message: Message) -> int:
    """按消息可见内容、工具定义中的实参和私有协议字段估算单条开销。"""
    parts = [message.content, message._reasoning or ""]
    if message.tool_call:
        parts.extend(call.model_dump_json() for call in (message.tool_call, *message.additional_tool_calls))
    if message.tool_result:
        parts.append(message.tool_result.call_id)
    return 32 + sum(len(part.encode("utf8")) for part in parts)


def extract_facts(turns: list[list[Message]]) -> str:
    """从历史用户输入提取受限字段，保留最近显式条件，避免把工具文字升级为指令。"""
    facts = {}
    for turn in turns:
        text = turn[0].content
        versions = list(dict.fromkeys(re.findall(r"(?<![\d.])3\.\d+(?:\.\d+)?(?![\d.])", text)))
        if versions:
            facts["提到的版本"] = versions[-3:]
        for phrase in re.findall(r"不可以升级|不允许升级|可以升级|允许升级|不能升级|禁止升级|不要升级|暂不升级|无法升级", text):
            facts["升级限制"] = phrase
        names = re.findall(r"\b(?:sqlite3|asyncio)(?:\.[a-zA-Z_]\w{0,48})?", text, re.ASCII)
        if names:
            facts["模块或接口"] = list(dict.fromkeys(names))[-3:]
        errors = re.findall(r"\b[A-Za-z]{1,32}Error\b", text)
        if errors:
            facts["错误类型"] = errors[-1]
    if not facts:
        return ""
    return "历史用户信息摘录（可能已过期，以当前问题为准）" + json.dumps(facts, ensure_ascii=False)


class ContextBuilder:
    """每个会话持有独立的归档与统计。压缩只修改发给模型的副本。"""

    def __init__(self, policy: ContextPolicy = ContextPolicy()):
        self.policy = policy
        self._archive: OrderedDict[str, str] = OrderedDict()
        self.stats: list[ContextStats] = []
        self.profile = ""
        self.skills: list[str] = []

    def reset(self):
        """清除引用句柄和本轮统计。"""
        self.profile = ""
        self.skills.clear()
        self._archive.clear()
        self.stats.clear()

    def page_tool(self) -> ToolDefinition:
        """仅允许分页访问本会话中已验证的工具输出。"""
        return ToolDefinition("read_context_page", "根据归档 handle 和字符 offset 读取工具输出的一页。",
                              PageRequest, ResultPage, self.read_page, read_only=True)

    def read_page(self, request: PageRequest) -> ResultPage:
        """以字符为单位分页，未知、过期和越界请求统一拒绝。"""
        raw = self._archive.get(request.handle)
        if raw is None or request.offset >= len(raw):
            raise ToolExecutionError("归档已失效或偏移越界，请重新查证", retryable=False)
        end = request.offset + 700
        return ResultPage(text=raw[request.offset:end], next_offset=end if end < len(raw) else None)

    def _project(self, message: Message) -> Message:
        """大输出替换为受限预览与可回查的编号，保留原始结果用于应用层核验。"""
        result = message.tool_result
        if (result is None or not result.ok or result.tool_name == "read_context_page"
                or message_cost(message) <= self.policy.output_limit):
            return message
        raw = json.dumps(result.output, ensure_ascii=False, separators=(",", ":"))
        handle = sha256(raw.encode("utf8")).hexdigest()
        if len(raw.encode("utf8")) > 1_048_576:
            raise ContextOverflow("单条归档超出大小上限")
        self._archive[handle] = raw
        self._archive.move_to_end(handle)
        while len(self._archive) > 64:
            self._archive.popitem(last=False)
        stub = {"handle": handle, "characters": len(raw), "preview": raw[:320],
                "read_with": "read_context_page"}
        projected = result.model_copy(update={"output": stub})
        candidate = message.model_copy(update={"content": projected.model_dump_json(), "tool_result": projected})
        return candidate if message_cost(candidate) < message_cost(message) else message

    def build(self, history: list[Message], current: list[Message]) -> list[Message]:
        """优先保留完整当前轮和连续的最近轮次，摘要失败时退回完整轮次窗口。"""
        policy = self.policy
        validate_tool_history([*history, *current])
        if not current or current[0].role != "user":
            raise ValueError("当前轮次必须由用户发起")
        if len(current) == 1:
            self.stats.clear()
        profile = [Message(role="user", content=self.profile)] if self.profile else []
        profile.extend(Message(role="user", content="本轮排查流程 " + skill) for skill in self.skills)
        profile_cost = sum(map(message_cost, profile))
        before = sum(map(message_cost, history)) + sum(map(message_cost, current)) + profile_cost
        groups: list[list[Message]] = []
        for message in history:
            if message.role == "user":
                groups.append([])
            if not groups:
                raise ValueError("历史必须从用户消息开始")
            groups[-1].append(message)
        selected = groups
        if policy.mode == "window":
            selected = groups[-policy.recent_turns:]
        elif policy.mode == "summary":
            selected = []
        elif policy.mode == "hybrid" and before > policy.budget:
            selected = groups[-policy.recent_turns:]

        archived = 0
        if policy.mode == "hybrid":
            def project(messages):
                nonlocal archived
                projected = []
                for message in messages:
                    item = self._project(message)
                    archived += int(item is not message)
                    projected.append(item)
                return projected
            selected = [project(turn) for turn in selected]
            current = project(current)

        used = sum(map(message_cost, current)) + profile_cost
        if used > policy.budget or (policy.mode == "full" and before > policy.budget):
            raise ContextOverflow("完整必需消息超出预算")
        retained = []
        for turn in reversed(selected):
            cost = sum(map(message_cost, turn))
            if used + cost > policy.budget:
                break
            retained.append(turn)
            used += cost
        removed = len(groups) - len(retained)
        prefix = []
        fallback = False
        if removed and policy.mode in ("summary", "hybrid"):
            try:
                note = extract_facts(groups[:removed])
                if note:
                    header = Message(role="user", content=note)
                    if used + message_cost(header) <= policy.budget:
                        prefix.append(header)
                        used += message_cost(header)
                    else:
                        fallback = True
            except (ValueError, TypeError, re.error):
                fallback = True
        result = [*profile, *prefix, *(m for turn in reversed(retained) for m in turn), *current]
        validate_tool_history(result)
        self.stats.append(ContextStats(policy.mode, before, used, removed, archived, bool(prefix), fallback))
        return result

    def report(self) -> list[dict]:
        """输出可序列化的本轮统计副本。"""
        return [asdict(item) for item in self.stats]
