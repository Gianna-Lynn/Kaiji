"""运行固定签名对照的 Flash Max 裁判，默认仅读取封存文件并复算。"""

import argparse
import hashlib
import json
from pathlib import Path

from kaiji.deepseek_budget import Budget, DEFAULT_LEDGER
from kaiji.grading import jobs, report, run_judge


ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "eval"


def read_cases():
    """加载明确的题目和版本，每条只允许绑定一段固定的签名原文。"""
    data = json.loads((BASE / "signature_labels.json").read_text(encoding="utf8"))
    sources = json.loads((ROOT / "src/kaiji/resources/signatures.json").read_text(encoding="utf8"))
    for row in data:
        source, = [s for s in sources if s["version"] == row["version"] and s["title"] == row["api"]]
        row["evidence"] = source
        row["question"] = f"Python {row['version']} {row['api']} {row['question']}"
    return data


def fingerprint(cases):
    """固定题目、原文、参照、提示、模式及评分输出约束，禁止中途换题续跑。"""
    specs = [(k, instruction, schema.model_json_schema())
             for k, instruction, _, schema in jobs(cases[0])]
    return hashlib.sha256(json.dumps([cases, specs], ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def blind(path: Path):
    """导出不含参考标签和模型判决的复核表，候选顺序与题库一致。"""
    items = [{k: c[k] for k in ("id", "question", "evidence", "answers")} | {"preferred": None}
             for c in read_cases()]
    with path.open("x", encoding="utf8") as stream:
        json.dump(items, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def relabel(cases: list[dict], path: Path) -> list[dict]:
    """只接受完整复核表，防止漏题、替换候选、重复或填入布尔值。"""
    items = json.loads(path.read_text(encoding="utf8"))
    refs = {item["id"]: item for item in items}
    if len(items) != len(refs) or set(refs) != {c["id"] for c in cases}:
        raise ValueError("复核表未逐题覆盖")
    for c in cases:
        item = refs[c["id"]]
        if any(item[k] != c[k] for k in ("question", "evidence", "answers")):
            raise ValueError("复核题目或答案顺序已改变")
        if type(item["preferred"]) is not int or item["preferred"] not in (0, 1):
            raise ValueError("每题应填入 0 或 1")
    return [{**c, "preferred": refs[c["id"]]["preferred"]} for c in cases]


def run(path: Path, live=False, labels: Path | None = None):
    """顺序运行。保留失败记录，未收到用量时终止批处理。"""
    cases = read_cases()
    digest = fingerprint(cases)
    rows = [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()] if path.exists() else []
    if any(r.get("digest") != digest for r in rows):
        raise ValueError("题目或评分契约已经变动，请保存到新文件")
    seen = {(r["id"], r["job"]) for r in rows}
    if live:
        budget = Budget(DEFAULT_LEDGER)
        path.parent.mkdir(parents=True, exist_ok=True)
        for case in cases:
            for job, prompt, data, schema in jobs(case):
                if (case["id"], job) in seen:
                    continue
                before = budget.summary()
                result = run_judge(prompt, data, schema, DEFAULT_LEDGER)
                after = budget.summary()
                row = {"digest": digest, "id": case["id"], "job": job, **result,
                       "micro_cny": after["settled"] - before["settled"],
                       "reserved": after["reserved"] - before["reserved"]}
                with path.open("a", encoding="utf8") as stream:
                    stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
                rows.append(row)
                print(case["id"], job, row.get("failure", "ok"), flush=True)
                if row["reserved"] or after["reserved"] + after["settled"] > 7_800_000 or (
                    row.get("failure") in {"missing_key", "budget_exhausted"}
                ):
                    raise RuntimeError("预留未释放、凭证缺失或余额不足，停止实验")
        print(budget.summary())
    print("总费用上界（微元）", sum(r["micro_cny"] + r["reserved"] for r in rows))
    return report(relabel(cases, labels) if labels else cases, rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--live-output", type=Path)
    group.add_argument("--read", type=Path, default=BASE / "signature_judgments.jsonl")
    group.add_argument("--blind", type=Path, help="导出空白复核表")
    parser.add_argument("--labels", type=Path, help="使用独立复核表重新统计，不调用模型")
    args = parser.parse_args()
    if args.labels and (args.live_output or args.blind):
        parser.error("复核表只用于已有判决")
    if args.blind:
        blind(args.blind)
    else:
        print(json.dumps(run(args.live_output or args.read, args.live_output is not None, args.labels), indent=2))
