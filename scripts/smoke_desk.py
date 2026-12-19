"""在指定的本机测试实例上运行离线查证、断线恢复、重复确认，会新建一张演示工单。"""

from __future__ import annotations

import argparse
import inspect
import json
from urllib.parse import urlsplit

import httpx
from websockets.sync.client import connect


def check(condition: bool, reason: str) -> None:
    """在优化模式运行时仍然保留验证。"""
    if not condition:
        raise RuntimeError(reason)


def request(ws, message: str, expected: str) -> dict:
    """逐帧消费进度并检查终态，限制等待时长和消息数。"""
    ws.send(message)
    for _ in range(48):
        data = json.loads(ws.recv(timeout=20))
        if "progress" in data:
            continue
        check(data.get("status") == expected, f"预期 {expected}，实际 {data.get('status')}")
        check(data["metrics"]["calls"] == 0, "离线会话出现了模型请求")
        return data
    raise RuntimeError("未收到终态")


def run(base: str) -> None:
    """只允许回环地址。使用全新 Cookie，避免改变原有浏览器身份的记录。"""
    url = urlsplit(base)
    check(url.scheme == "http" and url.port is not None and base == f"http://127.0.0.1:{url.port}",
          "仅支持 http://127.0.0.1:端口")
    with httpx.Client(base_url=base, trust_env=False, timeout=10) as client:
        check(client.get("/health/live").raise_for_status().json() == {"status": "ok"}, "存活检查失败")
        page = client.get("/", follow_redirects=True).raise_for_status()
        check("Python 报错排查" in page.text and page.url.path == "/support", "首页未就绪")
        check(client.get("/api/support/config").raise_for_status().json() == {"live": False}, "需要离线实例")
        for asset in ("answer.js", "support.js", "support.css", "rail.svg", "mark.svg", "evaluations.json", "support-record.json"):
            check(bool(client.get("/static/" + asset).raise_for_status().content), f"资源为空 {asset}")
        owner = client.cookies["kaiji_profile"]
    endpoint = "ws://" + url.netloc + "/api/support/offline"
    kwargs = {"proxy": None} if "proxy" in inspect.signature(connect).parameters else {}

    def start():
        """只向同一实例发送临时演示 Cookie。"""
        return connect(endpoint, additional_headers={"Cookie": "kaiji_profile=" + owner}, origin=base,
                       open_timeout=12, close_timeout=5, **kwargs)

    with start() as ws:
        check(json.loads(ws.recv(timeout=20)) == {"ready": True, "profile": {}}, "初始化失败")
        request(ws, "sqlite3.connect(':memory:', autocommit=True) 报 TypeError", "needs_version")
        old = request(ws, "3.11", "completed")
        check("autocommit 未列出" in old["answer"] and old["metrics"]["tools"] == 2, "单版本回查失败")
        result = request(ws, "对比 3.11 和 3.12", "completed")
        check(result["metrics"]["tools"] == 4 and
              {s["version"] for s in result["sources"]} == {"3.11.0", "3.12.0"}, "跨版本证据不完整")
        draft = request(ws, "请为上一个问题准备工单", "awaiting_confirmation")
        check(len(draft["draft"]["evidence_ids"]) == 2, "工单缺少查证结果")
    with start() as ws:
        check(json.loads(ws.recv(timeout=20))["ready"], "重连失败")
        request(ws, "/confirm", "stale_draft")
        restored = request(ws, "/resume", "awaiting_confirmation")
        check(restored["draft"] == draft["draft"], "重连丢失草稿")
        ticket = request(ws, "/confirm", "created")["ticket_id"]
        check(request(ws, "/confirm", "created")["ticket_id"] == ticket, "重复确认返回不同编号")
        print(f"离线页面、MCP、双版本、断线恢复、重复确认通过，本机演示工单 #{ticket}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", help="本机专用测试地址，不带末尾斜杠")
    run(parser.parse_args().base)
