"""固定四组 20 轮会话，比较消息投影、早期事实保留和可选的 Flash Max 实测。"""

import argparse
import json
from pathlib import Path

from kaiji.context import ContextBuilder, ContextPolicy
from kaiji.deepseek_budget import Budget, DEFAULT_LEDGER, MeteredTransport
from kaiji.models import Message
from kaiji.providers.openai_compatible import OpenAICompatibleConfig, OpenAICompatibleProvider
from kaiji.tools import ToolRegistry

MODES = ("full", "window", "summary", "hybrid")
CASES = [
    ("3.11", "禁止升级", "TypeError", "case-a"),
    ("3.12", "可以升级", "ValueError", "case-b"),
    ("3.12", "禁止升级", "TypeError", "case-c"),
    ("3.11", "可以升级", "ValueError", "case-d"),
]


def scenario(version, limit, error, tag):
    """早期三条条件、末轮自由标记和相同的干扰上下文。"""
    history = []
    for index in range(20):
        question = "补充检查记录，依赖包均已核对。" * 6
        if index == 0:
            question = f"使用 Python {version}，{limit}，遇到 {error}，请记录。"
        if index == 19:
            question = f"本次标记 {tag}。"
        history.extend([Message(role="user", content=question), Message(role="assistant", content="已记录。")])
    return history, [Message(role="user", content=(
        "依次回答我使用的 Python 版本、升级限制原文、报错类型和本次标记，"
        "以竖线分隔。缺失项用 ?，不要猜测，不要输出解释。"))]


def compare(live: Path | None, resume: bool = False):
    """轮换顺序，逐项落盘匿名评分，保留失败行，复跑时使用新输出文件。"""
    model = None
    if live:
        model = OpenAICompatibleProvider(
            OpenAICompatibleConfig(base_url="https://api.deepseek.com", model="deepseek-flash",
                                   api_key_env="DEEPSEEK_API_KEY", thinking="enabled",
                                   timeout_seconds=120, max_tokens=2048),
            ToolRegistry(), transport=MeteredTransport(Budget(DEFAULT_LEDGER)))
    rows = []
    previous = {}
    if live and resume:
        for line in live.read_text(encoding="utf8").splitlines():
            row = json.loads(line)
            previous[row["case"], row["mode"]] = row
    elif live:
        live.touch(exist_ok=False)
    for index, case in enumerate(CASES):
        history, current = scenario(*case)
        for mode in MODES[index:] + MODES[:index]:
            policy = ContextPolicy(mode=mode, budget=32_000 if mode == "full" else 2400)
            builder = ContextBuilder(policy)
            selected = builder.build(history, current)
            text = "\n".join(item.content for item in selected)
            row = {"case": index, "mode": mode, "bytes_estimate": builder.stats[-1].after,
                   "available": sum(field in text for field in case)}
            saved = previous.get((index, mode))
            if saved:
                if any(saved[key] != value for key, value in row.items()):
                    raise ValueError("历史配置不匹配")
                if saved["failure"] is None:
                    rows.append(saved)
                    continue
            if model:
                reply = model.decide(selected)
                answer = reply.action.final_answer if reply.action else None
                fields = [part.strip() for part in (answer or "").split("|")]
                row.update(input_tokens=reply.metadata.usage.input_tokens, output_tokens=reply.metadata.usage.output_tokens,
                           correct=sum(a == b for a, b in zip(fields, case)) if len(fields) == 4 else 0,
                           failure=reply.failure.code if reply.failure else None)
                with live.open("a", encoding="utf8") as stream:
                    stream.write(json.dumps(row) + "\n")
                if reply.failure:
                    raise RuntimeError(reply.failure.code)
            rows.append(row)
    for mode in MODES:
        group = [row for row in rows if row["mode"] == mode]
        print(mode, {k: sum(row[k] for row in group) for k in group[0] if k not in ("mode", "case", "failure")})
    if live:
        print("账本（微元）", Budget(DEFAULT_LEDGER).summary())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-output", type=Path)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    compare(args.live_output, args.resume)
