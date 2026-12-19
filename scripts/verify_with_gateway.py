"""用指定 Azusa 仓库启动本地 BM25 网关，验收后停止这个子进程。"""

import argparse
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def main():
    """启动官方仓库入口，仅读取公开的小型样本。环境设置只传给本次验收子进程。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("azusa", type=Path)
    parser.add_argument("--azusa-python", default=sys.executable)
    parser.add_argument("--all", action="store_true", help="同时跑工程离线测试和回放")
    args = parser.parse_args()
    rag = args.azusa.resolve(strict=True) / "rag"
    fixture = rag / "tests/fixtures/kaiji_gateway_embedding.jsonl"
    cmd = [args.azusa_python, "-B", "-X", "utf8", str(rag / "run_kaiji_gateway.py"),
           "--host", "127.0.0.1", "--port", "0", "--embedding-path", str(fixture)]
    with subprocess.Popen(cmd, cwd=rag, stdout=subprocess.PIPE, text=True, encoding="utf8") as gateway:
        with ThreadPoolExecutor(max_workers=1) as worker:
            try:
                line = worker.submit(gateway.stdout.readline).result(timeout=60)
                found = re.search(r"http://127\.0\.0\.1:[0-9]+", line)
                if not found:
                    raise RuntimeError("网关没有报告有效的本机地址")
                print("网关已启动", found[0], flush=True)
                verify = [sys.executable, "-B", "-X", "utf8", "scripts/verify_engineering.py"]
                if not args.all:
                    verify.append("tests/test_azusa_live_integration.py")
                return subprocess.call(verify, env={**os.environ, "AZUSA_GATEWAY_URL": found[0]}, timeout=400)
            finally:
                if gateway.poll() is None:
                    gateway.terminate()
                gateway.wait(timeout=15)


if __name__ == "__main__":
    raise SystemExit(main())
