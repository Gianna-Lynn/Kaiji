"""检查 Flash Max 的工具协议、公开数据边界和并发费用上界。"""

import json
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from kaiji.chat import ChatSession
from kaiji.deepseek_budget import Budget, BudgetExhausted, MeteredTransport
from kaiji.demo import build_registry
from kaiji.models import ProviderErrorCode
from kaiji.providers.openai_compatible import OpenAICompatibleConfig, OpenAICompatibleProvider
from kaiji.runtime import AgentRuntime
from kaiji.tools import ToolExecutor


def flash(transport):
    """使用测试凭据和显式传输层，禁止隐式连接。"""
    tools = build_registry()
    config = OpenAICompatibleConfig(
        api_key_env="KAIJI_FAKE", base_url="https://api.deepseek.com",
        model="deepseek-flash", thinking="enabled", max_tokens=4096,
    )
    return OpenAICompatibleProvider(config, tools, transport=transport)


def test_max_tool_history_is_private_and_scoped(monkeypatch):
    """跨工具和跨用户回合保留协议字段，重置和导出时隔离。"""
    monkeypatch.setenv("KAIJI_FAKE", "dummy")
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        i = len(requests)
        message = {"role": "assistant", "reasoning_content": f"private-test-{i}"}
        if i == 1:
            message["tool_calls"] = [
                {"id": "one", "type": "function",
                 "function": {"name": "calculate_discount", "arguments": '{"percent":25,"price":120}'}}
            ]
        else:
            message["content"] = "90"
        return httpx.Response(200, json={"choices": [{"message": message}]})

    runtime = AgentRuntime(flash(httpx.MockTransport(respond)), ToolExecutor(build_registry()))
    session = ChatSession("demo", runtime)
    result = session.turn("打折")
    assert result.answer == "90"
    assert "private-test" not in result.model_dump_json()
    assert "private-test" not in repr(result)
    assert session.turn("再说一次").answer == "90"
    assert requests[1]["messages"][1]["reasoning_content"] == "private-test-1"
    assert requests[2]["messages"][3]["reasoning_content"] == "private-test-2"
    assert all(body["reasoning_effort"] == "max" and body["thinking"] == {"type": "enabled"}
               and "temperature" not in body for body in requests)
    session.reset()
    session.turn("新问题")
    assert requests[-1]["messages"] == [{"role": "user", "content": "新问题"}]


def test_ledger_parallel_reservations_survive_reopen(tmp_path):
    """并发竞争最后一个名额，未知请求保留，结算只允许一次。"""
    path = tmp_path / "budget.sqlite"

    def reserve(_):
        try:
            return Budget(path, 2_129_920).reserve(4096)
        except BudgetExhausted:
            return None

    with ThreadPoolExecutor(4) as pool:
        ids = list(pool.map(reserve, range(4)))
    assert ids.count(None) == 3
    key, = [value for value in ids if value is not None]
    budget = Budget(path)
    assert budget.summary() == dict(requests=1, pending=1, settled=0, reserved=2_129_920)
    for invalid in (True, -1, "1", 0.1):
        with pytest.raises(ValueError):
            budget.settle(key, invalid, 1)
    assert budget.summary()["pending"] == 1
    budget.settle(key, 100, 50)
    assert budget.summary() == dict(requests=1, pending=0, settled=600, reserved=0)
    with pytest.raises(ValueError):
        budget.settle(key, 1, 1)


def test_no_network_when_over_budget_or_wrong_effort(tmp_path, monkeypatch):
    """预算耗尽应在发送前结构化停止，降档请求也应被拒绝。"""
    monkeypatch.setenv("KAIJI_FAKE", "dummy")
    transport = MeteredTransport(Budget(tmp_path / "budget.sqlite", 1))
    provider = flash(transport)
    result = provider.decide([])
    assert result.failure.code == ProviderErrorCode.REQUEST_BUDGET_EXHAUSTED
    assert not result.failure.retryable
    with pytest.raises(ValueError, match="Max"):
        transport.handle_request(httpx.Request(
            "POST", "https://api.deepseek.com/chat/completions",
            json={"model": "deepseek-flash", "reasoning_effort": "high", "max_tokens": 100},
        ))
    assert transport.budget.summary()["requests"] == 0


@pytest.mark.parametrize("error,retained", [
    (httpx.ConnectError, 0),
    (httpx.ConnectTimeout, 0),
    (httpx.ReadTimeout, 2_129_920),
    (httpx.WriteError, 2_129_920),
])
def test_only_definite_preconnect_failures_release(tmp_path, monkeypatch, error, retained):
    """建立连接前的确定失败释放额度，已进入读写阶段的失败保留额度。"""
    def disconnected(self, request):
        raise error("模拟传输故障")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", disconnected)
    monkeypatch.setenv("KAIJI_FAKE", "dummy")
    budget = Budget(tmp_path / "ledger.sqlite")
    result = flash(MeteredTransport(budget)).decide([])
    assert result.failure is not None
    assert budget.summary()["reserved"] == retained
    assert budget.summary()["settled"] == 0
