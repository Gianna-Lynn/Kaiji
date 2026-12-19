"""验证并行事件树、不泄露输入、缓存统计、费用预留及不可重复汇总。"""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import httpx
import pytest
from pydantic import BaseModel, ValidationError

from kaiji.deepseek_budget import Budget, MeteredTransport
from kaiji.models import ToolCall
from kaiji.timeline import Recorder, Timeline, aggregate, observe
from kaiji.tools import ToolDefinition, ToolExecutor, ToolRegistry


class Secret(BaseModel):
    """敏感字段只允许在工具内部使用。"""
    payload: str


def test_threads_and_nested_handler():
    """两个会话同时并行查询，四个处理函数只向各自的父级记录。"""
    gate = Barrier(4, timeout=8)
    registry = ToolRegistry()

    def handle(args):
        with observe("state", "context"):
            gate.wait()
            return args

    registry.register(ToolDefinition("search_docs", "查询", Secret, Secret, handle,
                                     read_only=True, timeout_seconds=10))
    executor = ToolExecutor(registry)

    def task(name):
        recorder = Recorder()
        with observe("turn", name, root=recorder):
            with observe("role", "assistant"):
                calls = tuple(ToolCall(call_id=str(i), name="search_docs",
                                       arguments={"payload": "绝密内容"}) for i in range(2))
                assert all(r.ok for r in executor.execute_many(calls, workers=2))
        return recorder.snapshot()

    with ThreadPoolExecutor(2) as pool:
        a, b = pool.map(task, ("single", "planned"))
    assert a.trace_id != b.trace_id
    assert aggregate([a, b])["tools"] == 4
    for trace in a, b:
        assert "绝密" not in trace.model_dump_json()
        assert len(trace.events) == 6
        tool_ids = [e.id for e in trace.events if e.kind == "tool" and e.parent == 2]
        assert len(tool_ids) == 2
        assert sorted(e.parent for e in trace.events if e.kind == "state") == tool_ids
        assert trace == Timeline.model_validate(trace.record())
    with pytest.raises(ValueError):
        aggregate([a, a])


def test_recorded_request_cost_and_timeout(monkeypatch, tmp_path):
    """缓存命中量与未知用量分开，读取超时只保留预留，不得误报零费用。"""
    budget = Budget(tmp_path / "ledger")
    transport = MeteredTransport(budget)
    req = httpx.Request("POST", "https://api.deepseek.com/chat/completions", json={
        "model": "deepseek-flash", "thinking": {"type": "enabled"}, "reasoning_effort": "max",
        "max_tokens": 4096, "messages": ["机密问题"]})
    replies = iter([100, None, "error"])

    def mock(self, request):
        hit = next(replies)
        if hit == "error":
            raise httpx.ReadTimeout("不得泄露错误正文")
        return httpx.Response(200, json={"usage": {"prompt_tokens": 200, "completion_tokens": 40,
                                                    "prompt_cache_hit_tokens": hit}})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", mock)
    recorder = Recorder()
    with observe("turn", "single", root=recorder):
        for _ in range(2):
            transport.handle_request(req)
        with pytest.raises(httpx.ReadTimeout):
            transport.handle_request(req)
    trace = recorder.snapshot()
    stats = aggregate([trace])
    assert stats["calls"] == 3 and stats["unknown_usage"] == 1
    assert stats["input"] == 400 and stats["output"] == 80
    assert stats["micro_cny"] == budget.summary()["settled"] == 1440
    assert stats["reserved"] == budget.summary()["reserved"] == 2_129_920
    assert stats["cache_known_calls"] == 1 and stats["cache_ratio"] == 0.5
    assert stats["error_events"] == {"network_error": 1} and stats["affected_turns"] == 1
    assert "机密" not in trace.model_dump_json() and "泄露" not in trace.model_dump_json()


def test_replay_rejects_edits_and_keeps_failures():
    """损坏树、额外字段、伪造名称和错误账目都必须拒绝。"""
    file = Path(__file__).resolve().parents[1] / "eval/offline_timeline.jsonl"
    traces = [Timeline.model_validate_json(row) for row in file.read_text(encoding="utf8").splitlines()]
    stats = aggregate(traces)
    assert stats["calls"] == 0 and stats["tools"] == 4
    assert stats["turns"] == 3 and stats["status"]["expired"] == 1
    assert stats["error_events"]["expired"] == 2 and stats["affected_turns"] == 1
    assert "approval expired" in traces[-1].tree()
    for mutation in ({"parent": 99}, {"id": 1}, {"start_us": -10}, {"duration_us": 10**12},
                     {"name": "任意原文"}, {"body": "不允许正文"}, {"micro_cny": 42}):
        raw = traces[-1].record()
        raw["events"][1].update(mutation)
        with pytest.raises(ValidationError):
            Timeline.model_validate_json(json.dumps(raw))


def test_nearest_rank_and_unknown_labels():
    """按每轮墙钟而非子调用相加统计 P50 和 P95，模型给出的工具名只保留分类。"""
    traces = []
    for i in range(1, 21):
        recorder = Recorder()
        with observe("turn", "team", root=recorder):
            with observe("tool", "未知工具与敏感信息") as item:
                item.update(attempts=2, state="包含敏感信息的异常")
        row = recorder.snapshot().record()
        row["events"][0].update(start_us=0, duration_us=i * 1000)
        row["events"][1].update(start_us=1, duration_us=20)
        assert "敏感" not in str(row)
        traces.append(Timeline.model_validate(row))
    stats = aggregate(traces)
    assert (stats["p50_ms"], stats["p95_ms"], stats["retries"]) == (10, 19, 20)
    assert stats["cache_ratio"] is None


def test_budget_refusal_is_not_a_paid_call():
    """预算不足发生在 HTTP 发出前，单独计数。"""
    recorder = Recorder()
    with observe("turn", "single", root=recorder):
        with observe("transport", "deepseek") as event:
            event["state"] = "budget_exhausted"
    stats = aggregate([recorder.snapshot()])
    assert stats["blocked_requests"] == 1 and stats["calls"] == stats["micro_cny"] == 0


def test_measured_calls_are_not_counted_twice():
    """真实计量记录必须同时包含委派和核验，金额只从最内层传输汇总。"""
    file = Path(__file__).resolve().parents[1] / "eval/flash_timeline.jsonl"
    traces = [Timeline.model_validate_json(row) for row in file.read_text(encoding="utf8").splitlines()]
    stats = aggregate(traces)
    assert (stats["calls"], stats["input"], stats["output"]) == (14, 20064, 2391)
    assert stats["micro_cny"] == 59256 and stats["reserved"] == 0
    assert stats["cache_ratio"] == pytest.approx(0.727272727)
    for trace in traces[2:]:
        assert {"research", "verifier"} <= {e.name for e in trace.events if e.kind == "role"}
        assert "transport/deepseek" in trace.tree()


@pytest.mark.parametrize("case,attempts,retained", [
    ("connect", 2, 0), ("persistent", 2, 0), ("read", 1, 2_129_920), ("write", 1, 2_129_920),
])
def test_connect_retry_is_pre_send_only(tmp_path, monkeypatch, case, attempts, retained):
    """仅建连失败可再试一次，读写错误不得重新发出请求。"""
    budget = Budget(tmp_path / "ledger")
    transport = MeteredTransport(budget, retry_connect=True)
    request = httpx.Request("POST", "https://api.deepseek.com/chat/completions", json={
        "model": "deepseek-flash", "thinking": {"type": "enabled"},
        "reasoning_effort": "max", "max_tokens": 4096})
    calls = []

    def send(self, req):
        calls.append(req)
        if case == "connect" and len(calls) == 2:
            return httpx.Response(200, json={"usage": {"prompt_tokens": 10, "completion_tokens": 4}})
        exc = {"connect": httpx.ConnectError, "persistent": httpx.ConnectTimeout,
               "read": httpx.ReadTimeout, "write": httpx.WriteError}[case]
        raise exc("模拟故障")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    recorder = Recorder()
    with observe("turn", "single", root=recorder):
        if case == "connect":
            assert transport.handle_request(request).status_code == 200
        else:
            with pytest.raises(httpx.TransportError):
                transport.handle_request(request)
    stats = aggregate([recorder.snapshot()])
    assert stats["calls"] == budget.summary()["requests"] == len(calls) == attempts
    assert stats["connection_retries"] == attempts - 1
    assert stats["reserved"] == budget.summary()["reserved"] == retained
    assert stats["micro_cny"] == budget.summary()["settled"] == (52 if case == "connect" else 0)
