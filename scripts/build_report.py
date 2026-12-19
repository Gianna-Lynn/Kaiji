"""从已归档的逐题数据生成只读网页摘要，默认检查页面是否与记录一致。"""

import argparse
import json
import runpy
from pathlib import Path

from kaiji.grading import report

ROOT = Path(__file__).resolve().parents[1]
EVAL = ROOT / "eval"


def rows(name):
    """只读封存的逐题记录，拒绝空样本。"""
    items = [json.loads(line) for line in (EVAL / name).read_text(encoding="utf8").splitlines()]
    if not items:
        raise ValueError("空实验")
    return items


def build():
    """不执行付费请求。复用裁判汇总函数，从底层用量和结果重新算表。"""
    cards = []
    team = rows("team_flash_max.jsonl")
    if len(team) != 16 or any(type(r["passed"]) is not bool for r in team):
        raise ValueError("四组策略必须各含四道题及布尔判定")
    teams = []
    for strategy, label in (("single", "单 Agent"), ("planned", "规则规划"),
                            ("self", "回答自检"), ("team", "多 Agent")):
        selected = [r for r in team if r["strategy"] == strategy]
        if sorted(r["case"] for r in selected) != [0, 1, 2, 3]:
            raise ValueError("缺少同题对照")
        teams.append([label, f"{sum(r['passed'] for r in selected)}/4", sum(r["calls"] for r in selected),
                      f"{sum(r['seconds'] for r in selected):.2f} s"])
    cards.append(dict(title="多一个核验员值得吗？", cols=["策略", "首轮通过", "请求", "总耗时"], rows=teams,
                      note="四道固定签名题，答案与链接都要匹配。自检组有一次传输失败，复跑通过，首轮仍保留失败。样本较小。",
                      source="team_flash_max.jsonl", cmd="查看 docs/updates/M05.md"))
    context = rows("context_flash_max.jsonl")
    failures = sum(r["failure"] is not None for r in context)
    modes = []
    for mode, label in (("full", "完整历史"), ("window", "滑动窗口"), ("summary", "仅摘要"), ("hybrid", "混合")):
        selected = [r for r in context if r["mode"] == mode and r["failure"] is None]
        if sorted(r["case"] for r in selected) != [0, 1, 2, 3]:
            raise ValueError("缺少上下文对照")
        modes.append([label, sum(r["input_tokens"] for r in selected), f"{sum(r['correct'] for r in selected)}/16"])
    cards.append(dict(title="压缩后还记得什么？", cols=["上下文策略", "输入 tokens", "答对字段"], rows=modes,
                      note=f"四段各 20 轮的合成历史。保留 {failures} 次失败，按补跑后 16 条成功返回统计末轮输入和答对字段。不能推断所有对话的节省比例。",
                      source="context_flash_max.jsonl", cmd="查看 docs/updates/M02.md"))
    judge = runpy.run_path(str(EVAL / "judge_signatures.py"))
    cases = judge["read_cases"]()
    judgments = rows("signature_judgments.jsonl")
    digest = judge["fingerprint"](cases)
    if any(r.get("digest") != digest for r in judgments):
        raise ValueError("裁判记录与题库或评分契约不一致")
    scores = report(cases, judgments)
    grades = []
    for split, label in (("calibration", "校准组"), ("heldout", "留出组")):
        s = scores[split]
        grades.append([label, f"{s['correct']}/{s['points']}", s["missing"], f"{s['double_win']}/{s['pairs']}"])
    cards.append(dict(title="模型裁判会偏爱第一个答案吗？", cols=["题组", "单条一致", "缺测", "换序均对"], rows=grades,
                      note="按 API 分成两组，参考标签依据原文编写，尚无人类独立复标。这里衡量的是裁判和标签的一致性。",
                      source="signature_judgments.jsonl", cmd="python eval/judge_signatures.py"))
    flow = rows("flow_scoped.jsonl")
    stages = {"clarify": "追问", "old": "查 3.11", "new": "查 3.12", "no_write": "拒绝空确认", "draft": "草稿",
              "recover": "恢复", "commit": "确认", "repeat": "重复确认"}
    if [r["case"] for r in flow] != list(stages) or any(type(r["passed"]) is not bool for r in flow):
        raise ValueError("工单记录必须按顺序覆盖八步并逐步给出布尔判定")
    cards.append(dict(title="确认两次会建几张单？", cols=["步骤", "通过", "已写入工单"],
                      rows=[[stages[r["case"]], "是" if r["passed"] else "否", r["tickets"]] for r in flow],
                      note="第三轮 Flash Max 实测，每个动作后都读取 SQLite。前两轮有建连失败与引用被拦截，见 M9 更新记录。",
                      source="flow_scoped.jsonl", cmd="python eval/check_support_flow.py flow-new.jsonl"))
    return cards


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    path = ROOT / "src/kaiji/web_static/evaluations.json"
    result = build()
    if args.write:
        path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    if json.loads(path.read_text(encoding="utf8")) != result:
        raise SystemExit("评测卡片过期，请核实实验后加 --write 重建")
    print("已核对", len(result), "组实验")
