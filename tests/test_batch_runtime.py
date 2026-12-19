"""用真实并发屏障与伪模型检验批量协议、审批边界和停止条件。"""

import asyncio
import json
from threading import Barrier, Event

import httpx
import pytest
from fastapi import WebSocketDisconnect
from pydantic import BaseModel

from kaiji.demo import ScriptedDecisionProvider
from kaiji.models import ModelAction, StopReason, ToolCall, validate_tool_history
from kaiji.providers.openai_compatible import OpenAICompatibleConfig, OpenAICompatibleProvider
from kaiji.runtime import AgentRuntime
from kaiji.support_web import live_conversation
from kaiji.tools import ToolDefinition, ToolExecutor, ToolRegistry


class Version(BaseModel):
    """用一个字段表示待查版本。"""
    version: str


def lookup(i, version, name="read"):
    """为同一工具分配独立请求编号。"""
    return ToolCall(call_id=i, name=name, arguments={"version": version})


def action(*calls):
    """按给定顺序组织一个决策。"""
    return ModelAction(kind="tool_call", tool_call=calls[0], additional_tool_calls=calls[1:])


def registry(handler):
    """登记一个只读工具和一个只允许单独调度的工具。"""
    tools = ToolRegistry()
    for name in ("read", "write"):
        tools.register(ToolDefinition(name, name, Version, Version, handler, read_only=name == "read"))
    return tools


def test_batch_protocol_roundtrip_and_real_concurrency(monkeypatch):
    """两线程必须并发抵达；第二次请求必须包含一组助手调用与两个结果。"""
    monkeypatch.setenv("KAIJI_FAKE", "dummy")
    gate = Barrier(2, timeout=1.0)
    second_finished = Event()
    captured = []

    def handle(args):
        gate.wait()
        if args.version == "3.12":
            second_finished.set()
        else:
            assert second_finished.wait(1)
        return args

    def respond(request):
        captured.append(json.loads(request.content))
        message = {"role": "assistant"}
        if len(captured) == 1:
            message["tool_calls"] = [
                {"type": "function", "function": {"name": "read", "arguments": json.dumps({"version": v})},
                 "id": v} for v in ("3.11", "3.12")
            ]
            message["reasoning_content"] = "private-marker"
        else:
            message["content"] = "已比较"
        return httpx.Response(200, json={"choices": [{"message": message}], "usage": {"total_tokens": 5}})

    tools = registry(handle)
    provider = OpenAICompatibleProvider(
        OpenAICompatibleConfig(base_url="https://model.invalid", model="test", api_key_env="KAIJI_FAKE",
                               multi_call_policy="batch", thinking="enabled"),
        tools, transport=httpx.MockTransport(respond))
    result = AgentRuntime(provider, ToolExecutor(tools), max_tokens=10).run("比较")
    assert result.answer == "已比较"
    assert [r.call_id for r in result.successful_tool_results] == ["3.11", "3.12"]
    assert [event.event for event in result.trace] == [
        "model_action", "tool_result", "tool_result", "model_action", "stop"]
    messages = captured[1]["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant", "tool", "tool"]
    assert messages[1]["reasoning_content"] == "private-marker"
    assert "private-marker" not in result.model_dump_json()
    assert [c["id"] for c in messages[1]["tool_calls"]] == [m["tool_call_id"] for m in messages[2:]]
    assert validate_tool_history(result.messages) == {"3.11", "3.12"}
    with pytest.raises(ValueError):
        validate_tool_history([*result.messages[:2], result.messages[3], result.messages[2]])
    with pytest.raises(ValueError):
        validate_tool_history(result.messages[:3])


@pytest.mark.parametrize("other,limits,reason", [
    (lookup("a", "3.12"), {}, StopReason.MODEL_FAILED),
    (lookup("b", "3.11"), {}, StopReason.DUPLICATE_CALL),
    (lookup("b", "3.12", "write"), {}, StopReason.MODEL_FAILED),
    (lookup("b", "3.12"), {"max_calls": 1}, StopReason.CALL_LIMIT),
    (lookup("b", "3.12"), {"max_tokens": 1}, StopReason.TOKEN_LIMIT),
])
def test_whole_batch_stops_before_handlers(other, limits, reason):
    """即便第一项合法，批次被拒绝时也必须零执行。"""
    seen = []
    model = ScriptedDecisionProvider([action(lookup("a", "3.11"), other)])
    result = AgentRuntime(model, ToolExecutor(registry(seen.append)), **limits).run("查询")
    assert result.stop_reason == reason
    assert not seen and not result.successful_tool_results and len(result.messages) == 1
    assert result.trace[-1].data["reason"] == reason


def test_replan_read_only_and_cancel():
    """错误可供改写查询，不能充当成功证据；取消后不接受下一次决策。"""
    def handler(args):
        if args.version == "unknown":
            raise ValueError("未知版本")
        return args

    def run(name, cancel=None, progress=None, replan=True):
        model = ScriptedDecisionProvider([
            action(lookup("a", "unknown", name)),
            action(lookup("b", "3.11")),
            ModelAction(kind="final_answer", final_answer="已回查"),
        ])
        return AgentRuntime(model, ToolExecutor(registry(handler)), replan_reads=replan,
                            cancel=cancel, progress=progress).run("查询")

    assert run("write").stop_reason == StopReason.TOOL_FAILED
    immediate = run("read", replan=False)
    assert immediate.steps == 1 and immediate.stop_reason == StopReason.TOOL_FAILED
    assert not immediate.successful_tool_results
    result = run("read")
    assert result.steps == 3 and result.answer == "已回查"
    assert not result.messages[2].tool_result.ok
    assert [r.call_id for r in result.successful_tool_results] == ["b"]
    cancelled = Event()
    stopped = run("read", cancelled, lambda event: cancelled.set() if event["phase"] == "tools" else None)
    assert stopped.stop_reason == StopReason.CANCELLED
    assert len(stopped.messages) == 1 and not stopped.successful_tool_results


def test_live_progress_and_cancellation(monkeypatch, tmp_path):
    """浏览器发出取消后仍收到稳定的状态，后续会话能继续接收消息。"""
    import kaiji.support

    class Session:
        def __init__(self, *args, progress, cancel, memory=None, strategy="single", approvals=None, offline=False):
            self.progress, self.cancel, self.evidence = progress, cancel, {}

        async def turn(self, message):
            await asyncio.to_thread(self.progress, {"phase": "model", "step": 1})
            assert await asyncio.to_thread(self.cancel.wait, 2)
            return {"status": "cancelled"}

    class Socket:
        def __init__(self):
            self.sent = []
            self.inputs = asyncio.Queue()
            self.inputs.put_nowait("查询")

        async def send_json(self, item):
            self.sent.append(item)
            if "progress" in item:
                self.inputs.put_nowait("/cancel")
            if "status" in item:
                self.inputs.put_nowait(None)

        async def receive_text(self):
            item = await self.inputs.get()
            if item is None:
                raise WebSocketDisconnect()
            return item

    monkeypatch.setattr(kaiji.support, "SupportSession", Session)
    socket = Socket()
    with pytest.raises(WebSocketDisconnect):
        asyncio.run(live_conversation(socket, None, tmp_path / "db", tmp_path / "ledger"))
    assert socket.sent == [{"ready": True}, {"progress": {"phase": "model", "step": 1}},
                           {"status": "cancelled", "sources": []}]
