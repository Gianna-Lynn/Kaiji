"""启动本机 Python 报错排查台，只开放演示所需的页面和同源 WebSocket。"""

from __future__ import annotations

import argparse
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from kaiji.deepseek_budget import DEFAULT_LEDGER
from kaiji.support_mcp import BUILTIN
from kaiji.support_web import STATIC, mount_support


def create_desk(database: Path = Path(".cache/web-tickets.sqlite"), server=BUILTIN,
                ledger: Path = DEFAULT_LEDGER) -> FastAPI:
    """允许测试和容器替换数据路径。传入空服务关闭实时推理。"""
    app = FastAPI(title="Kaiji · Python 报错排查", docs_url=None, redoc_url=None, openapi_url=None)
    mount_support(app, server, database, ledger)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/")
    async def home():
        """使用统一入口发放本机身份 Cookie。"""
        return RedirectResponse("/support")

    @app.get("/health/live")
    async def health():
        """存活检查不会启动 MCP 或发出计费请求。"""
        return {"status": "ok"}

    return app


def create_offline_desk() -> FastAPI:
    """容器默认只开放离线入口和录制回放，即使误传密钥也不会启用模型。"""
    return create_desk(server=None)


def main():
    """本机只监听回环地址。容器由编排配置显式控制端口映射。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--offline-only", action="store_true", help="即使配置了环境密钥也禁用实时模式")
    parser.add_argument("--support-server", default=BUILTIN, help="实时模式使用的受信任本机 MCP 地址或路径")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("端口超出范围")
    app = create_desk(server=None if args.offline_only else args.support_server)
    uvicorn.run(app, host="127.0.0.1", port=args.port, ws_max_size=32768)


if __name__ == "__main__":
    main()
