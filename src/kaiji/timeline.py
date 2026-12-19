"""采集单轮真实时钟和白名单数值，支持跨线程时间线、离线统计与失败回放。"""

from __future__ import annotations

import math
import threading
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from time import perf_counter_ns
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from kaiji.models import ProviderErrorCode, StopReason, ToolErrorCode


NAMES = frozenset({
    "offline", "single", "planned", "self", "team", "research", "verifier", "ticket", "judge",
    "planner", "context", "assistant", "local", "deepseek", "search_docs", "get_evidence",
    "read_context_page", "propose_ticket", "memory", "approval", "other",
})
STATES = frozenset({
    "ok", "error", "other", "incomplete", "cancelled", "created", "rejected", "no_draft",
    "expired", "needs_review", "needs_version", "research_failed", "pending_exists", "invalid_approval",
    "memory", "remembered", "forgotten", "missing_memory", "memory_disabled", "memory_invalid",
    "stale_draft", "invalid_draft", "awaiting_confirmation", "budget_exhausted", "network_error",
    "missing_key", "context_limit", "recovery_disabled", "blocked", "unsupported", "no_evidence",
    *(e.value for group in (StopReason, ProviderErrorCode, ToolErrorCode) for e in group),
})
NORMAL = {"ok", "completed", "created", "rejected", "needs_version", "memory", "remembered", "forgotten",
          "awaiting_confirmation", "no_draft", "missing_memory"}


class TimedEvent(BaseModel):
    """禁止自由文本属性，记录相对微秒和以微元计的金额。"""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    id: int = Field(ge=1)
    parent: int | None = Field(default=None, ge=1)
    kind: Literal["turn", "role", "decision", "tool", "transport", "state"]
    name: str
    state: str = "ok"
    start_us: int = Field(ge=0)
    duration_us: int = Field(ge=0)
    step: int | None = Field(default=None, ge=1)
    attempts: int | None = Field(default=None, ge=0)
    input: int | None = Field(default=None, ge=0)
    output: int | None = Field(default=None, ge=0)
    cache_read: int | None = Field(default=None, ge=0)
    micro_cny: int | None = Field(default=None, ge=0)
    reserved: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def validate_attributes(self):
        """回放也校验枚举、费用归属和命中量，不能通过导入文件插入任意文字。"""
        if self.name not in NAMES or self.state not in STATES:
            raise ValueError("事件包含未知名称或状态")
        metrics = (self.input, self.output, self.cache_read, self.micro_cny, self.reserved)
        if self.kind != "transport" and any(v is not None for v in metrics):
            raise ValueError("只允许从实际传输事件统计费用")
        if self.cache_read is not None and (self.input is None or self.cache_read > self.input):
            raise ValueError("缓存命中超过输入")
        if self.micro_cny is not None and (
            self.input is None or self.output is None or self.reserved or
            self.micro_cny != self.input * 2 + self.output * 8
        ):
            raise ValueError("计量数值与请求上界不符")
        return self


class Timeline(BaseModel):
    """一个封闭的单根有序事件树。"""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    trace_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    events: list[TimedEvent] = Field(min_length=1, max_length=1024)

    @model_validator(mode="after")
    def check_tree(self):
        """父节点必须已出现且覆盖子节点时间。"""
        seen = {}
        for event in self.events:
            if event.id in seen:
                raise ValueError("重复事件编号")
            if not seen:
                if event.kind != "turn" or event.parent is not None:
                    raise ValueError("时间线必须从单次会话开始")
            else:
                parent = seen.get(event.parent)
                if not parent or event.kind == "turn" or event.start_us < parent.start_us or (
                        event.start_us + event.duration_us > parent.start_us + parent.duration_us):
                    raise ValueError("子事件不属于当前父节点")
            seen[event.id] = event
        return self

    def record(self) -> dict:
        """输出只含白名单字段的可跨进程传输值。"""
        return self.model_dump(mode="json", exclude_none=True)

    def tree(self) -> str:
        """按开始顺序输出嵌套时间线，不重放副作用或模型请求。"""
        depth = {None: -1}
        lines = [self.trace_id]
        for event in self.events:
            depth[event.id] = depth[event.parent] + 1
            lines.append("  " * depth[event.id] +
                         f"+{event.start_us / 1000:.3f}ms {event.kind}/{event.name} "
                         f"{event.state} {event.duration_us / 1000:.3f}ms")
        return "\n".join(lines)


class Recorder:
    """一次请求一个收集器。超时返回后不接纳晚到的子事件。"""

    def __init__(self):
        self.trace_id = uuid4().hex
        self.start = perf_counter_ns()
        self.lock = threading.Lock()
        self.items = []
        self.closed = False

    def now(self):
        """相对于请求开始的单调时钟，避免系统校时影响。"""
        return (perf_counter_ns() - self.start) // 1000

    def snapshot(self) -> Timeline:
        """调用方在根事件结束后取一次快照。父级超时时将未完成事件标为截断。"""
        with self.lock:
            self.closed = True
            if not self.items or "duration_us" not in self.items[0]:
                raise ValueError("根事件尚未结束")
            events = []
            for item in self.items:
                data = item.copy()
                if data["parent"] is not None:
                    parent = events[data["parent"] - 1]
                    end = parent.start_us + parent.duration_us
                    start = min(data["start_us"], end)
                    if "duration_us" not in data or data["start_us"] + data["duration_us"] > end:
                        data.update(state="incomplete", start_us=start, duration_us=end - start)
                events.append(TimedEvent.model_validate(data))
            return Timeline(trace_id=self.trace_id, events=events)


_active: ContextVar[tuple[Recorder, int] | None] = ContextVar("kaiji_timeline", default=None)


@contextmanager
def observe(kind: str, name: str, *, root: Recorder | None = None, step: int | None = None):
    """按调用上下文绑定父事件。未知的模型工具名只能被记录为 other。"""
    active = _active.get()
    if root is None and active is None:
        yield {}
        return
    recorder, parent = (root, None) if root else active
    with recorder.lock:
        if recorder.closed:
            item = None
        else:
            item = dict(id=len(recorder.items) + 1, parent=parent, kind=kind,
                        name=name if name in NAMES else "other", start_us=recorder.now(), step=step)
            recorder.items.append(item)
    if item is None:
        yield {}
        return
    token = _active.set((recorder, item["id"]))
    attrs = {}
    try:
        yield attrs
    except BaseException:
        attrs.setdefault("state", "error")
        raise
    finally:
        _active.reset(token)
        with recorder.lock:
            if not recorder.closed:
                if attrs.get("state", "ok") not in STATES:
                    attrs["state"] = "other"
                item.update(attrs, duration_us=recorder.now() - item["start_us"])


def aggregate(traces: list[Timeline]) -> dict:
    """用单轮墙钟的最近秩计算延迟，只累计传输节点，区分未知和真实零值。"""
    if not traces or len({trace.trace_id for trace in traces}) != len(traces):
        raise ValueError("空样本或重复时间线")
    times = sorted(t.events[0].duration_us for t in traces)
    status = Counter(t.events[0].state for t in traces)
    events = [e for t in traces for e in t.events]
    attempts = [e for e in events if e.kind == "transport"]
    calls = [e for e in attempts if e.state != "budget_exhausted"]
    cached = [e for e in calls if e.cache_read is not None]
    known_input = sum(e.input for e in cached)
    return {
        "turns": len(times), "status": dict(status),
        "p50_ms": times[math.ceil(len(times) * .5) - 1] / 1000,
        "p95_ms": times[math.ceil(len(times) * .95) - 1] / 1000,
        "blocked_requests": len(attempts) - len(calls),
        "calls": len(calls), "unknown_usage": sum(e.input is None or e.output is None for e in calls),
        "input": sum(e.input or 0 for e in calls), "output": sum(e.output or 0 for e in calls),
        "cache_known_calls": len(cached),
        "cache_ratio": sum(e.cache_read for e in cached) / known_input if known_input else None,
        "micro_cny": sum(e.micro_cny or 0 for e in calls), "reserved": sum(e.reserved or 0 for e in calls),
        "tools": sum(e.kind == "tool" for e in events),
        "connection_retries": sum(e.attempts == 2 for e in calls),
        "retries": sum(max(0, (e.attempts or 0) - 1) for e in events if e.kind == "tool"),
        "affected_turns": sum(any(e.state not in NORMAL for e in t.events) for t in traces),
        "error_events": dict(Counter(e.state for e in events if e.state not in NORMAL)),
    }
