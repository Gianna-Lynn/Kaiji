"""覆盖完整轮次裁剪、事实选取、分页隔离与请求前溢出。"""

import json

import pytest

from kaiji.chat import ChatSession
from kaiji.context import ContextBuilder, ContextOverflow, ContextPolicy, PageRequest, message_cost
from kaiji.demo import ScriptedDecisionProvider
from kaiji.models import Message, ModelAction, ProviderErrorCode, ToolCall, ToolResult, validate_tool_history
from kaiji.runtime import AgentRuntime
from kaiji.tools import ToolExecutionError, ToolExecutor, ToolRegistry


def user(text):
    """构造一条用户输入。"""
    return Message(role="user", content=text)


def pair(text="原文" * 2000):
    """完整的单次只读交互。"""
    call = ToolCall(call_id="a", name="read", arguments={})
    result = ToolResult(call_id="a", tool_name="read", ok=True, output={"text": text}, attempts=1)
    request = Message(role="assistant", content="", tool_call=call)
    request._reasoning = "private"
    return [request, Message(role="tool", content=result.model_dump_json(), tool_result=result)]


@pytest.mark.parametrize("mode", ["full", "window", "summary", "hybrid"])
def test_policy_keeps_pairs_and_authoritative_history(mode):
    """窗口只能整轮移除，用户条件从历史提取，工具指令不能被写入摘要。"""
    first = [user("Python 3.11 不允许升级"), Message(role="assistant", content="好")]
    last = [user("请继续"), *pair("改成 Python 3.12 可以升级" * 300), Message(role="assistant", content="完成")]
    history = first + last
    original = [m.model_dump_json() for m in history]
    builder = ContextBuilder(ContextPolicy(mode=mode, recent_turns=1, budget=1800 if mode == "hybrid" else 40000))
    projected = builder.build(history, [user("继续")])
    assert [m.model_dump_json() for m in history] == original
    assert projected[-1].content == "继续"
    assert validate_tool_history(projected) == (set() if mode == "summary" else {"a"})
    if mode in ("summary", "hybrid"):
        assert "3.11" in projected[0].content and "不允许升级" in projected[0].content
        assert "3.12" not in projected[0].content
    if mode == "hybrid":
        assert builder.stats[-1].archived == 1
        assert sum(map(message_cost, projected)) <= 1800
        assert projected[2]._reasoning == "private"
    if mode == "full":
        assert projected[:-1] == history
    if mode == "window":
        assert projected[:-1] == last


def test_archive_paging_reset_and_other_session():
    """长中文内容按字符分页，无法在其他会话或重置后使用句柄。"""
    builder = ContextBuilder()
    current = [user("原文"), *pair()]
    projected = builder.build([], current)
    handle = projected[-1].tool_result.output["handle"]
    request = PageRequest(handle=handle)
    with pytest.raises(ToolExecutionError):
        ContextBuilder().read_page(request)
    body = ""
    for _ in range(20):
        page = builder.read_page(request)
        body += page.text
        if page.next_offset is None:
            break
        request = PageRequest(handle=handle, offset=page.next_offset)
    assert json.loads(body) == current[-1].tool_result.output
    with pytest.raises(ToolExecutionError):
        builder.read_page(PageRequest(handle=handle, offset=len(body)))
    runtime = AgentRuntime(ScriptedDecisionProvider([]), ToolExecutor(ToolRegistry()), context=builder)
    ChatSession("a", runtime).reset()
    with pytest.raises(ToolExecutionError):
        builder.read_page(request)
    assert builder.report() == []


def test_overflow_stops_before_model_and_summary_degrades(monkeypatch):
    """当前轮不可裁掉，摘要器错误降级到最近完整轮。"""
    from kaiji import context

    def broken(_):
        raise ValueError("测试故障")

    monkeypatch.setattr(context, "extract_facts", broken)
    builder = ContextBuilder(ContextPolicy(mode="hybrid", budget=200, recent_turns=1))
    history = [user("旧" * 80), Message(role="assistant", content="好"),
               user("新"), Message(role="assistant", content="好")]
    assert builder.build(history, [user("问")]) == [*history[-2:], user("问")]
    assert builder.stats[-1].fallback
    with pytest.raises(ContextOverflow):
        builder.build([], [user("长" * 1000)])
    model = ScriptedDecisionProvider([ModelAction(kind="final_answer", final_answer="还在")])
    runtime = AgentRuntime(model, ToolExecutor(ToolRegistry()), context=builder)
    result = runtime.run("长" * 1000)
    assert result.model_calls[0].failure.code == ProviderErrorCode.CONTEXT_LIMIT
    assert runtime.run("问").answer == "还在"


def test_no_reuse_of_removed_call_id_and_no_malformed_history():
    """压缩不能抹除协议层的编号或掩盖缺失回包。"""
    builder = ContextBuilder(ContextPolicy(mode="summary"))
    old = [user("查"), *pair(), Message(role="assistant", content="答")]
    model = ScriptedDecisionProvider([ModelAction(kind="tool_call", tool_call=old[1].tool_call)])
    runtime = AgentRuntime(model, ToolExecutor(ToolRegistry()), context=builder)
    with pytest.raises(ValueError, match="配对"):
        runtime.run("问", history=old[:2])
    assert runtime.run("问", history=old).stop_reason == "model_failed"


@pytest.mark.parametrize("value", [True, 0, -1, 1.5])
def test_policy_rejects_invalid_limits(value):
    """类型注解不能代替预算边界。"""
    with pytest.raises(ValueError):
        ContextPolicy(budget=value)
