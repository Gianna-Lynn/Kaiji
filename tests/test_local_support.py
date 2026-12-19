"""离线通过实际 MCP 验证业务回归的分母、失效检测和密钥隔离。"""

import asyncio
import runpy
from pathlib import Path

import pytest

pytest.importorskip("mcp")

from kaiji.support import SupportSession
from kaiji.tools import ToolRegistry


def test_system_cases(tmp_path, monkeypatch):
    """校验独立期望，修改一个观测必须打破全绿。"""
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    bench = runpy.run_path(str(Path(__file__).resolve().parents[1] / "eval/support_bench.py"))
    rows = asyncio.run(bench["run"](tmp_path / "bench.sqlite"))
    summary = bench["summarize"](rows)
    assert summary["total"] == 115 and not summary["failed"]
    assert summary["counts"]["signature"] == 34
    rows[0]["observed"] = ["completed", 1]
    assert bench["summarize"](rows)["failed"] == [rows[0]["id"]]


def test_reject_offline_model_mix(tmp_path):
    """不能在用户选了离线后触发自检、委派或付费裁判。"""
    for config in ({"strategy": "self"}, {"strategy": "team"}, {"review": "verifier"}):
        with pytest.raises(ValueError):
            SupportSession(ToolRegistry(), tmp_path / "db", tmp_path / "ledger", offline=True, **config)
