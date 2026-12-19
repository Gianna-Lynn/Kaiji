"""离线查看脱敏时间线的开销和失败路径。"""

import argparse
import json
from pathlib import Path

from kaiji.timeline import NORMAL, Timeline, aggregate


def main():
    """从已导出的 JSONL 文件读取指标，并按失败或指定编号展示时间线。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument("--failed", action="store_true")
    parser.add_argument("--trace-id")
    args = parser.parse_args()
    traces = [Timeline.model_validate_json(line) for line in args.file.read_text(encoding="utf8").splitlines()]
    print(json.dumps(aggregate(traces), ensure_ascii=False, indent=2))
    if args.trace_id and args.trace_id not in {t.trace_id for t in traces}:
        parser.error("找不到该次运行")
    for trace in traces:
        if trace.trace_id == args.trace_id or (args.failed and any(e.state not in NORMAL for e in trace.events)):
            print(trace.tree())


if __name__ == "__main__":
    main()
