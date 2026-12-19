"""验证中文无空格的 API 和版本，以及无法提供版本时保留原始问题。"""

import asyncio
from types import SimpleNamespace

import pytest

pytest.importorskip("mcp")
from kaiji.support import SupportSession
from kaiji.tools import ToolRegistry


@pytest.mark.parametrize("followup,version", [("我用的是3.11版本", "3.11"), ("我不知道版本，帮我准备工单", None)])
def test_chinese_version_followup_preserves_question(tmp_path, followup, version):
    session = SupportSession(ToolRegistry(), tmp_path/"tickets", tmp_path/"budget")
    calls = []

    def capture(text):
        calls.append(text)
        return SimpleNamespace(successful_tool_results=[], stop_reason=SimpleNamespace(value="completed"),
                               answer="已处理", trace=[])

    session.chat = SimpleNamespace(turn=capture)
    question = "我用sqlite3.connect报错了"
    assert asyncio.run(session.turn(question))["status"] == "needs_version"
    # 模型替身没有给出任何引用，澄清信息应被正确送达，答案仍须拦截。
    assert asyncio.run(session.turn(followup))["status"] == "needs_review"
    assert session.version == version and calls == [f"{question}\n用户补充：{followup}"]
