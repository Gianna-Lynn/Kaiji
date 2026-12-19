"""从已固定文件指纹的 CPython 原文，生成可随包核对的段落摘要。"""

import argparse
import hashlib
import json
from pathlib import Path


RESOURCES = Path(__file__).resolve().parents[1] / "src/kaiji/resources"


def build(snapshots: Path):
    """只读取四个文件的原字节，不调用 Azusa 的索引或检索实现。"""
    targets = set()
    examples = json.loads((RESOURCES / "signatures.json").read_text(encoding="utf8"))
    for item in examples:
        targets.add((item["version"], item["evidence_id"].split(":")[0], item["url"].split("#")[0]))
    ids = set()
    for version, digest, url in sorted(targets):
        raw = (snapshots / digest).read_bytes()
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("CPython 源文件与固定摘要不符")
        lines = raw.decode("utf8").splitlines()
        start = None
        for line, text in enumerate([*lines, ""], 1):
            if text.strip():
                start = start or line
            elif start is not None:
                end = line - 1
                data = [version, f"{digest}:{start}-{end}", f"{url}#L{start}-L{end}",
                        "\n".join(lines[start - 1:end])]
                ids.add(hashlib.sha256(json.dumps(data, ensure_ascii=False).encode()).hexdigest())
                start = None
    if len(targets) != 4 or len(ids) < len(examples):
        raise ValueError("快照集合不完整")
    return sorted(ids)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="文件名为 SHA-256 的 CPython 原文目录")
    parser.add_argument("--write", type=Path, help="只允许新文件，默认与已提交清单逐项比较")
    args = parser.parse_args()
    checks = build(args.source)
    if args.write:
        with args.write.open("x", encoding="utf8") as output:
            json.dump(checks, output, indent=1)
            output.write("\n")
    elif checks != json.loads((RESOURCES / "paragraphs.json").read_text(encoding="utf8")):
        raise SystemExit("段落指纹不一致")
    print("段落数", len(checks))
