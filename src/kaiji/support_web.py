"""为每条网页连接隔离 MCP 会话和待确认草稿。"""
import asyncio
from contextlib import suppress
from threading import Event
import os
import re
import secrets
import sys
from pathlib import Path
from uuid import uuid4
import json
from urllib.parse import urlsplit

from fastapi import Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse

from kaiji.approvals import Approvals
from kaiji.memory import MemoryStore
from kaiji.support_tickets import TicketDraft, submit_ticket

STATIC = Path(__file__).with_name("web_static")


async def replay(socket, database):
    """逐步回放封存答复，确认后写入独立演示库。"""
    record = json.loads((STATIC / "support-record.json").read_text(encoding="utf8"))
    steps = record["steps"]
    key = uuid4().hex
    draft = None
    for step in steps:
        await socket.send_json({"prompt": step["input"]})
        if await socket.receive_text() != "next":
            await socket.close(code=1008)
            return
        await socket.send_json(step)
        if "draft" in step:
            draft = TicketDraft.model_validate(step["draft"])
    while True:
        command = await socket.receive_text()
        if command == "/confirm" and draft:
            ticket = submit_ticket(database, key, draft, confirmed=True)
            await socket.send_json({"status": "created", "ticket_id": ticket})
        elif command == "/reject":
            draft = None
            await socket.send_json({"status": "rejected"})
        else:
            await socket.send_json({"status": "no_draft"})


async def live_conversation(socket, registry, database, ledger, *, memory=None, strategy="single", approvals=None,
                            offline=False):
    """按步推送进度。运行期间只接受取消，断开时等当前工具释放资源。"""
    from kaiji.support import SupportSession

    loop = asyncio.get_running_loop()
    cancel = Event()

    def progress(event):
        """在执行器线程与网页之间施加背压，断开后停止后续动作。"""
        if cancel.is_set():
            return
        sent = asyncio.run_coroutine_threadsafe(socket.send_json({"progress": event}), loop)
        try:
            sent.result(timeout=5)
        except Exception:
            sent.cancel()
            cancel.set()

    session = SupportSession(registry, database, ledger, progress=progress, cancel=cancel, memory=memory,
                             strategy=strategy, approvals=approvals, offline=offline)
    hello = {"ready": True}
    if memory is not None:
        hello["profile"] = {item.key: item.value for item in memory.items() if item.key in {"version", "os", "upgrade"}}
    await socket.send_json(hello)
    incoming = asyncio.create_task(socket.receive_text())
    work = None
    try:
        while True:
            message = await incoming
            if not message.strip() or len(message) > 4000:
                await socket.close(code=1008)
                return
            incoming = asyncio.create_task(socket.receive_text())
            if message == "/cancel":
                continue
            cancel.clear()
            work = asyncio.create_task(session.turn(message))
            while not work.done():
                await asyncio.wait((work, incoming), return_when=asyncio.FIRST_COMPLETED)
                if incoming.done():
                    if incoming.result() != "/cancel":
                        await socket.close(code=1008)
                        return
                    cancel.set()
                    incoming = asyncio.create_task(socket.receive_text())
            reply = work.result()
            reply.pop("trace", None)
            if getattr(session, "last_timeline", None):
                from kaiji.timeline import aggregate
                reply["timeline"] = session.last_timeline.record()
                reply["metrics"] = aggregate([session.last_timeline])
            ids = reply.get("draft", {}).get("evidence_ids", [])
            if "sources" not in reply:
                reply["sources"] = [e for key, e in session.evidence.items()
                                    if key in ids or e["url"] in (reply.get("answer") or "")]
            await socket.send_json(reply)
    finally:
        cancel.set()
        incoming.cancel()
        with suppress(asyncio.CancelledError, WebSocketDisconnect):
            await incoming
        if work is not None and not work.done():
            await work


def same_local_origin(socket: WebSocket) -> bool:
    """浏览器只允许本机同源升级。拒绝用户名、缺省来源、跨端口和畸形地址。"""
    try:
        origin = urlsplit(socket.headers.get("origin", ""))
        expected = "https" if socket.url.scheme == "wss" else "http"
        return (origin.scheme == expected and origin.netloc == socket.headers.get("host")
                and origin.hostname in {"127.0.0.1", "localhost", "::1"}
                and not origin.path and not origin.query and not origin.fragment
                and origin.username is None and origin.password is None
                and (origin.port is None or 1 <= origin.port <= 65535))
    except ValueError:
        return False


def mount_support(app, server, database, ledger):
    """挂载本机网页及互相隔离的离线、实时和历史回放会话。"""
    @app.get("/api/support/config", include_in_schema=False)
    async def capabilities():
        """只说明是否启用实时功能，绝不向浏览器传递密钥及服务路径。"""
        return {"live": bool(server and os.getenv("DEEPSEEK_API_KEY"))}

    @app.get("/support", include_in_schema=False)
    def page(request: Request):
        """为本机浏览器分配随机、仅 HTTP 可读的资料标识。"""
        response = FileResponse(STATIC / "support.html", headers={
            "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
            "Content-Security-Policy": "default-src 'self'; style-src 'self'; "
                                       "object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        })
        if not re.fullmatch(r"[a-f0-9]{64}", request.cookies.get("kaiji_profile", "")):
            response.set_cookie("kaiji_profile", secrets.token_hex(32), httponly=True,
                                samesite="strict", max_age=30 * 86400)
        return response

    @app.websocket("/api/support/{mode}")
    async def conversation(socket: WebSocket, mode: str):
        owner = socket.cookies.get("kaiji_profile", "")
        if not same_local_origin(socket) or not re.fullmatch(r"[a-f0-9]{64}", owner):
            await socket.close(code=1008)
            return
        await socket.accept()
        database.parent.mkdir(parents=True, exist_ok=True)
        try:
            if mode == "replay":
                await replay(socket, database.with_name("replay-" + database.name))
            elif mode == "offline" or (mode == "live" and server and os.getenv("DEEPSEEK_API_KEY")):
                from kaiji.support_mcp import BUILTIN, open_registry
                from kaiji.team import STRATEGIES
                strategy = socket.query_params.get("strategy", "single")
                offline = mode == "offline"
                if strategy not in STRATEGIES or (offline and strategy != "single"):
                    await socket.close(code=1008)
                    return
                # 离线模式永远用随包样本，不继承实时的自定义服务、账本行为或工单。
                path = database.with_name("offline-" + database.name) if offline else database
                name = "offline-memory.sqlite" if offline else "web-memory.sqlite"
                async with open_registry(sys.executable, BUILTIN if offline else server) as registry:
                    memory = MemoryStore(path.with_name(name), owner)
                    approvals = Approvals(path, owner, "web")
                    await live_conversation(socket, registry, path, ledger, memory=memory,
                                            strategy=strategy, approvals=approvals, offline=offline)
            else:
                await socket.send_json({"error": "实时模式需要配置文档服务和 DeepSeek 密钥。"})
                await socket.close()
        except* WebSocketDisconnect:
            # MCP 任务组可能用异常组包装正常断开。
            pass
