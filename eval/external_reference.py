"""离线审计先前 τ² retail 记录，只保留量化结果与指纹，不分发对话或任务数据。"""

import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path


HERE = Path(__file__).resolve().parent
SOURCE = "b5ddab02bc925898fdeb4151ddddca78b7fe7c46"
UPSTREAM = "17e07b1da2bbc0cadfddeea36412686e0604127b"
BATCHES = {
    "retail": (("kaiji", "official"), range(5)),
    "replan": (("kaiji-replan",), range(5)),
    "holdout": (("kaiji", "kaiji-replan"), range(5, 7)),
}


def extract() -> dict:
    """需要本地历史对象。只读指定提交中的文件，禁止读取未提交数据。"""
    result = {"source": SOURCE, "upstream": UPSTREAM, "artifact_sha256": {}, "rows": []}
    for batch in BATCHES:
        name = f"eval/tau2_{batch}_results.json"
        data = subprocess.check_output(["git", "show", f"{SOURCE}:{name}"], cwd=HERE.parent)
        result["artifact_sha256"][name] = hashlib.sha256(data).hexdigest()
        for item in json.loads(data):
            if item["model"] != item["judge"] or item["model"] != "openai/deepseek-flash":
                raise ValueError("历史模型标识与预期不符")
            row = {k: item[k] for k in ("agent", "task_id", "reward", "breakdown",
                                         "request_count", "usage", "raw_sha256")}
            result["rows"].append({"batch": batch, **row})
    return result


def summarize(archive: dict) -> list:
    """核对每条的官方双项得分、逐题覆盖与重复后聚合。"""
    if archive["source"] != SOURCE or archive["upstream"] != UPSTREAM:
        raise ValueError("基准来源错误")
    rows = archive["rows"]
    expected = {(batch, agent, str(task)) for batch, (agents, tasks) in BATCHES.items()
                for agent in agents for task in tasks}
    actual = {(r["batch"], r["agent"], r["task_id"]) for r in rows}
    if expected != actual or len(rows) != len(actual):
        raise ValueError("外部对照任务重复或缺失")
    for row in rows:
        db, nl = row["breakdown"]["DB"], row["breakdown"]["NL_ASSERTION"]
        if db not in (0, 1) or nl not in (0, 1) or row["reward"] != db * nl:
            raise ValueError("双项评分不一致")
        if not re.fullmatch("[a-f0-9]{64}", row["raw_sha256"]):
            raise ValueError("缺少原件指纹")
    result = []
    for batch, agent in sorted({(b, a) for b, a, _ in expected}):
        group = [r for r in rows if (r["batch"], r["agent"]) == (batch, agent)]
        result.append({"batch": batch, "agent": agent, "cases": len(group),
                       "won": int(sum(g["reward"] for g in group)),
                       "calls": sum(g["request_count"] for g in group)})
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--extract", type=Path, help="从历史 Git 对象提取到新路径")
    args = parser.parse_args()
    if args.extract:
        archive = extract()
        result = summarize(archive)
        with args.extract.open("x", encoding="utf8") as output:
            json.dump(archive, output, ensure_ascii=False, indent=2)
            output.write("\n")
    else:
        result = summarize(json.loads((HERE / "external_tau2.json").read_text(encoding="utf8")))
    for row in result:
        print(row)
