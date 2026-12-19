"""为每条网页连接隔离 MCP 会话和待确认草稿。"""
import os
import sys
from pathlib import Path
from uuid import uuid4
import json
from urllib.parse import urlsplit

from fastapi import WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse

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


def mount_support(app, server, database, ledger):
    """挂载本地网页与实时、回放两种会话入口。"""
    @app.get("/support", include_in_schema=False)
    def page():
        return FileResponse(STATIC / "support.html")

    @app.websocket("/api/support/{mode}")
    async def conversation(socket: WebSocket, mode: str):
        origin = urlsplit(socket.headers.get("origin", ""))
        if origin.netloc != socket.headers.get("host") or origin.hostname not in {"127.0.0.1", "localhost", "::1"}:
            await socket.close(code=1008)
            return
        await socket.accept()
        database.parent.mkdir(parents=True, exist_ok=True)
        try:
            if mode == "replay":
                await replay(socket, database.with_name("replay-" + database.name))
            elif mode == "live" and server and os.getenv("DEEPSEEK_API_KEY"):
                from kaiji.support import SupportSession
                from kaiji.support_mcp import open_registry
                async with open_registry(sys.executable, server) as registry:
                    session = SupportSession(registry, database, ledger)
                    await socket.send_json({"ready": True})
                    while True:
                        message = await socket.receive_text()
                        if not message.strip() or len(message) > 4000:
                            await socket.close(code=1008)
                            return
                        reply = await session.turn(message)
                        reply.pop("trace", None)
                        ids = reply.get("draft", {}).get("evidence_ids", [])
                        reply["sources"] = [e for key,e in session.evidence.items()
                                            if key in ids or e["url"] in (reply.get("answer") or "")]
                        await socket.send_json(reply)
            else:
                await socket.send_json({"error": "实时模式需要配置文档服务和 DeepSeek 密钥。"})
                await socket.close()
        except* WebSocketDisconnect:
            # MCP 任务组可能用异常组包装正常断开。
            pass
