"""在当前工程源码上运行离线回归和工单回放，每次使用独立临时目录。"""

import argparse
import runpy
import sys
from pathlib import Path
from uuid import uuid4


def main() -> int:
    """核对实际导入来源，按可选测试路径执行 pytest 和回放。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tests", nargs="*")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    if root != Path.cwd():
        parser.error("请在工程根目录运行")
    sys.path.insert(0, str(root / "src"))
    import kaiji
    import pytest

    source = Path(kaiji.__file__).resolve()
    print("源码", source, flush=True)
    if source.parent != root / "src/kaiji":
        raise RuntimeError("导入位置不属于本工作区")
    (root / ".cache").mkdir(exist_ok=True)
    temp = f".cache/codex-pytest-{uuid4().hex}"
    result = pytest.main(["--basetemp=" + temp, "-o", "cache_dir=" + temp + "-cache",
                          "-ra", "--tb=short", *args.tests])
    if result == 0 and not args.tests:
        runpy.run_path(str(root / "scripts/replay_support.py"), run_name="__main__")
    return int(result)


if __name__ == "__main__":
    raise SystemExit(main())
