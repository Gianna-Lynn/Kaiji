"""对照新会话与已保存环境，复核用户隔离、覆盖、过期和真实版本回查。"""

import argparse
import asyncio
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from kaiji.deepseek_budget import DEFAULT_LEDGER, Budget
from kaiji.memory import MemoryStore


def offline(path):
    """读取新连接中的精确字段，覆盖两种版本和三组用户。"""
    now = [1]
    checks = []
    for i in range(6):
        owner = f"sample-{i}"
        version, other = ("3.11", "3.12") if i % 2 else ("3.12", "3.11")
        profile = MemoryStore(path, owner, clock=lambda: now[0])
        profile.save("version", version)
        reopened = MemoryStore(path, owner, clock=lambda: now[0])
        checks.append(reopened.recall("sqlite3") == {"version": version})
        checks.append(reopened.recall("使用 " + other) == {})
        checks.append(not MemoryStore(path, "guest").items())
        profile.save("version", other, ttl_days=1)
        checks.append(reopened.recall("sqlite3") == {"version": other})
        now[0] += 86400
        checks.append(not reopened.items())
        profile.save("version", version)
        profile.forget("version")
        checks.append(not reopened.items())
    print("字段与生命周期检查", sum(checks), "/", len(checks))
    assert all(checks)


async def live(path, server):
    """同一公开问题使用全新会话，核对需要追问与按记忆查证两条路径。"""
    from kaiji.support import SupportSession
    from kaiji.support_mcp import open_registry

    async def turn(owner, question):
        async with open_registry(sys.executable, server) as tools:
            session = SupportSession(tools, path.parent / "tickets.sqlite", DEFAULT_LEDGER,
                                     memory=MemoryStore(path, owner))
            return await session.turn(question)

    prompt = "sqlite3.connect 是否接受 autocommit 参数？请仅按我保存的 Python 版本查官方签名并链接原文。"
    await turn("demo", "/remember version 3.11")
    assert (await turn("guest", prompt))["status"] == "needs_version"
    result = await turn("demo", prompt)
    print(result["status"], result.get("memory_keys"), result["answer"])
    print("账本（微元）", Budget(DEFAULT_LEDGER).summary())
    assert result["status"] == "completed" and result["memory_keys"] == ["version"]
    assert "L258-L261" in result["answer"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-server", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "memory.sqlite"
        offline(path)
        if args.live_server:
            asyncio.run(live(path, args.live_server))
