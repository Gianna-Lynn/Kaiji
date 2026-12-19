"""检查盲评、留出集隔离、参考标签来源和外部双项评分。"""

import json
import runpy
from pathlib import Path

import pytest
from pydantic import ValidationError

from kaiji.grading import Choice, Grade, jobs, report


EVAL = Path(__file__).resolve().parents[1] / "eval"
judge = runpy.run_path(str(EVAL / "judge_signatures.py"))


def test_blind_and_no_leakage(tmp_path):
    """裁判只看题目及匿名候选。人工复评必须逐题填写，不能用空值或真值代替。"""
    cases = judge["read_cases"]()
    train = {c["api"] for c in cases if c["split"] == "calibration"}
    assert not train & {c["api"] for c in cases if c["split"] == "heldout"}
    for case in cases:
        views = list(jobs(case))
        assert [v[0] for v in views] == ["p0", "p1", "ab", "ba"]
        assert views[2][2]["A"] == views[3][2]["B"] == case["answers"][0]
        assert views[2][2]["B"] == views[3][2]["A"] == case["answers"][1]
        for _, _, payload, _ in views:
            assert not set(payload) & {"id", "split", "preferred"}
    path = tmp_path / "review.json"
    judge["blind"](path)
    items = json.loads(path.read_text(encoding="utf8"))
    assert all(i["preferred"] is None for i in items)
    with pytest.raises(ValueError):
        judge["relabel"](cases, path)
    for item in items:
        item["preferred"] = 0
    path.write_text(json.dumps(items), encoding="utf8")
    assert all(c["preferred"] == 0 for c in judge["relabel"](cases, path))
    items[0]["preferred"] = False
    path.write_text(json.dumps(items), encoding="utf8")
    with pytest.raises(ValueError):
        judge["relabel"](cases, path)


def test_calibration_and_position_flip():
    """交换两个位置仍选 A 要记偏差。留出标签翻转不应影响校准阈值。"""
    cases = [judge["read_cases"]()[0], judge["read_cases"]()[-1]]
    rows = []
    for case in cases:
        for key, score in (("p0", 1), ("p1", 0)):
            rows.append({"id": case["id"], "job": key,
                         "decision": dict(correct=2, grounded=2, relevant=score, reason="依据")})
        for job in ("ab", "ba"):
            rows.append({"id": case["id"], "job": job, "decision": dict(winner="A", reason="依据")})
    stats = report(cases, rows)
    assert stats["threshold"] == 5
    assert stats["heldout"]["position_flip"] == 1 and stats["heldout"]["consistent"] == 0
    assert stats["heldout"]["correct"] == 2
    cases[1]["preferred"] = 1
    changed = report(cases, rows)
    assert changed["threshold"] == 5 and changed["heldout"]["correct"] == 0
    rows[4] = {"id": cases[1]["id"], "job": "p0", "failure": "network_error"}
    rows[7] = {"id": cases[1]["id"], "job": "ba", "failure": "network_error"}
    missing = report(cases, rows)["heldout"]
    assert missing["missing"] == missing["pair_missing"] == 1
    assert missing["correct"] == missing["tn"] == missing["consistent"] == 0
    for incomplete in (rows[1:], [*rows, rows[-1]]):
        with pytest.raises(ValueError):
            report(cases, incomplete)


@pytest.mark.parametrize("bad", [True, 0.1, "2", 3, -1, None])
def test_bad_grades(bad):
    """不能把字符串、浮点、真值、越界值强转成可用的判决。"""
    with pytest.raises(ValidationError):
        Grade(correct=bad, grounded=2, relevant=2, reason="错误")
    with pytest.raises(ValidationError):
        Choice(winner=bad, reason="错误")


def test_archives_are_recomputable():
    """封存文件重算，不使用汇总文本替代每道题的判断。"""
    result = judge["run"](EVAL / "signature_judgments.jsonl")
    assert result["threshold"] == 6 and result["calibration"]["missing"] == 1
    assert result["heldout"]["points"] == result["heldout"]["correct"] == 12
    assert result["heldout"]["double_win"] == result["heldout"]["consistent"] == 6
    external = runpy.run_path(str(EVAL / "external_reference.py"))
    archive = json.loads((EVAL / "external_tau2.json").read_text(encoding="utf8"))
    aggregate = external["summarize"](archive)
    assert sum(r["cases"] for r in aggregate) == 19
    archive["rows"][0]["reward"] = 1 - archive["rows"][0]["reward"]
    with pytest.raises(ValueError):
        external["summarize"](archive)
