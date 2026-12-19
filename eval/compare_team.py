"""用同一组签名核对题轮换四种策略，逐次保存可公开的回答与调用指标。"""

import argparse
import asyncio
import json
import sys
from pathlib import Path
from time import perf_counter

from kaiji.deepseek_budget import Budget, DEFAULT_LEDGER
from kaiji.support import SupportSession
from kaiji.support_mcp import BUILTIN, open_registry
from kaiji.team import STRATEGIES

QUESTIONS = (
    ("3.11", "sqlite3.connect", "autocommit", "否", "L258-L261"),
    ("3.12", "sqlite3.connect", "autocommit", "是", "L259-L263"),
    ("3.11", "asyncio.create_task", "context", "是", "L233-L233"),
    ("3.12", "asyncio.wait_for", "loop", "否", "L744-L744"),
)


async def compare(path: Path, only: str | None = None):
    """按题轮换先后顺序，每组每题一次，断点恢复保留失败记录。"""
    seen = set()
    rows = []
    if path.exists():
        rows = [json.loads(row) for row in path.read_text(encoding="utf8").splitlines()]
        seen = {(row["case"], row["strategy"]) for row in rows}
    for index, (version, api, param, expected, line) in enumerate(QUESTIONS):
        prompt = (f"Python {version} 的 {api} 签名里是否有 {param} 参数？"
                  "请搜索并回查签名。第一行仅写是或否，不加标点，第二行只给官方原文 URL。")
        for strategy in STRATEGIES[index:] + STRATEGIES[:index]:
            if only and only != f"{index}/{strategy}":
                continue
            if (index, strategy) in seen:
                continue
            async with open_registry(sys.executable, BUILTIN) as registry:
                session = SupportSession(registry, Path(".cache/comparison.sqlite"), DEFAULT_LEDGER,
                                         strategy=strategy)
                before = Budget(DEFAULT_LEDGER).summary()
                started = perf_counter()
                reply = await session.turn(prompt)
                elapsed = perf_counter() - started
                after = Budget(DEFAULT_LEDGER).summary()
                answer = reply.get("answer") or ""
                links = [e["url"] for e in session.evidence.values()
                         if e["url"].endswith("#" + line) and e["url"] in answer]
                lines = answer.strip().splitlines()
                success = (reply["status"] == "completed" and len(lines) == 2
                           and lines[0] == expected and lines[1] in links)
                record = dict(case=index, strategy=strategy, answer=answer, passed=success,
                              status=reply["status"], seconds=round(elapsed, 3),
                              calls=after["requests"] - before["requests"],
                              micro_cny=after["settled"] - before["settled"],
                              reserved=after["reserved"] - before["reserved"],
                              agents=reply.get("agents", []))
                with path.open("a", encoding="utf8") as output:
                    output.write(json.dumps(record, ensure_ascii=False) + "\n")
                print(index, strategy, reply["status"], success, flush=True)
                rows.append(record)
                if record["reserved"] or after["reserved"] + after["settled"] > 7_800_000:
                    raise RuntimeError("本次预留没有释放或余额不足，停止批量运行")
    for strategy in STRATEGIES:
        selected = [r for r in rows if r["strategy"] == strategy]
        print(strategy, {k: sum(r[k] for r in selected) for k in ("passed", "calls", "micro_cny", "seconds")})
    print(Budget(DEFAULT_LEDGER).summary())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-output", type=Path, required=True)
    parser.add_argument("--only", choices=[f"{i}/{s}" for i in range(len(QUESTIONS)) for s in STRATEGIES])
    args = parser.parse_args()
    asyncio.run(compare(args.live_output, args.only))
