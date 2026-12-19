"""为串行或并发评测持久预留人民币预算，网络结果不明确时保留整笔预留。"""

import sqlite3
import time
import json
import httpx
from contextlib import closing
from pathlib import Path

from kaiji.timeline import observe

DEFAULT_LEDGER = Path(".cache/engineering-flash.sqlite")
LIMIT_MICRO_CNY = 10_000_000


class BudgetExhausted(RuntimeError):
    """下一次请求的最坏费用超过剩余预算。"""


class Budget:
    """按官方 Flash 高峰未命中价格计上界，单位为百万分之一元。"""

    def __init__(self, path: Path, limit: int = LIMIT_MICRO_CNY):
        if type(limit) is not int or not 0 < limit <= LIMIT_MICRO_CNY:
            raise ValueError("预算必须为不超过十元的正整数微元")
        self.path = path
        self.limit = limit

    def reserve(self, output_limit: int) -> int:
        """在任何网络调用前为完整上下文窗口及指定输出上限持久扣留。"""
        if type(output_limit) is not int or not 1 <= output_limit <= 4096:
            raise ValueError("输出上限超出实验范围")
        amount = 2 * 1_048_576 + 8 * output_limit
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=15)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS calls "
                       "(id INTEGER PRIMARY KEY, upper INTEGER NOT NULL, input INTEGER, output INTEGER)")
            db.execute("BEGIN IMMEDIATE")
            used = db.execute("SELECT coalesce(sum(upper),0) FROM calls").fetchone()[0]
            if used + amount > self.limit:
                raise BudgetExhausted("人民币预算不足以预留本次请求")
            return db.execute("INSERT INTO calls(upper) VALUES (?)", (amount,)).lastrowid

    def summary(self) -> dict[str, int]:
        """按整数微元统计费用上界，区分已结算和未返回用量的请求。"""
        totals = {"requests": 0, "pending": 0, "settled": 0, "reserved": 0}
        if not self.path.exists():
            return totals
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute(
                "SELECT count(*), count(*)-count(input), "
                "coalesce(sum(CASE WHEN input IS NOT NULL THEN upper END),0), "
                "coalesce(sum(CASE WHEN input IS NULL THEN upper END),0) FROM calls"
            ).fetchone()
        return dict(zip(totals, row, strict=True))

    def settle(self, key: int, inputs: int, outputs: int):
        """按服务端用量收窄上界；缺失或非法的用量不会释放预留。"""
        if (type(key) is not int or key < 1 or
                any(type(n) is not int or n < 0 for n in (inputs, outputs))):
            raise ValueError("服务端用量无效")
        amount = 2 * inputs + 8 * outputs
        with closing(sqlite3.connect(self.path)) as db, db:
            changed = db.execute("UPDATE calls SET upper=?,input=?,output=? "
                                 "WHERE id=? AND input IS NULL AND upper>=?",
                                 (amount, inputs, outputs, key, amount)).rowcount
            if changed != 1:
                raise ValueError("用量或预留状态异常")


class MeteredTransport(httpx.BaseTransport):
    """在现有 Provider 的 HTTP 边界预留，同一实验账本覆盖所有角色。"""

    def __init__(self, budget: Budget, *, retry_connect: bool = False):
        if type(retry_connect) is not bool:
            raise TypeError("重连开关必须是布尔值")
        self.retry_connect = retry_connect
        self.budget = budget

    def handle_request(self, request):
        """只计量固定端点的 Flash 文本调用；失败时保持预留。"""
        if request.method != "POST" or str(request.url) != "https://api.deepseek.com/chat/completions":
            raise ValueError("预算账本仅支持 DeepSeek 官方聊天端点")
        body = json.loads(request.content)
        if body.get("model") != "deepseek-flash":
            raise ValueError("模型不在价格表内")
        if (body.get("thinking") != {"type": "enabled"} or body.get("reasoning_effort") != "max"
                or body.get("stream", False) is not False or body.get("n", 1) != 1):
            raise ValueError("只计量 Flash Max 单候选非流式请求")
        # 仅在连接未建立且正文还没有发出时，允许一次独立预留的重连。
        for attempt in (1, 2):
            if attempt == 2:
                time.sleep(0.2)
            with observe("transport", "deepseek") as event:
                event["attempts"] = attempt
                try:
                    return self._send(request, body, event)
                except BudgetExhausted:
                    event["state"] = "budget_exhausted"
                    raise
                except (httpx.ConnectError, httpx.ConnectTimeout):
                    event["state"] = "network_error"
                    if not self.retry_connect or attempt == 2:
                        raise
                except httpx.TransportError:
                    event["state"] = "network_error"
                    raise
        raise AssertionError("重连状态机异常")

    def _send(self, request, body, event):
        """跟踪同一笔预留与结算，避免用并发账本差额估算单次请求。"""
        key = self.budget.reserve(body["max_tokens"])
        event["reserved"] = 2 * 1_048_576 + 8 * body["max_tokens"]
        # Provider 每次决定都会新建和关闭 Client，底层连接按次独立关闭。
        with httpx.HTTPTransport(retries=0) as transport:
            try:
                response = transport.handle_request(request)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                # 未建立连接，没有发出 HTTP 正文。其他读写异常仍保留全部预留。
                self.budget.settle(key, 0, 0)
                event.update(reserved=0, input=0, output=0, micro_cny=0)
                raise
            try:
                data = response.read()
                if response.is_success:
                    try:
                        usage = json.loads(data)["usage"]
                        inputs, outputs = usage["prompt_tokens"], usage["completion_tokens"]
                        self.budget.settle(key, inputs, outputs)
                        event.update(reserved=0, input=inputs, output=outputs, micro_cny=inputs * 2 + outputs * 8)
                        hit = usage.get("prompt_cache_hit_tokens")
                        if type(hit) is int and 0 <= hit <= inputs:
                            event["cache_read"] = hit
                    except (ValueError, TypeError, KeyError, OverflowError) as exc:
                        raise httpx.TransportError("模型用量不完整，保留预留") from exc
                else:
                    event["state"] = "error"
                # read() 已解压；转交解码后的正文时同步更新实体头。
                headers = {k:v for k,v in response.headers.items()
                           if k not in {"content-encoding", "content-length", "transfer-encoding"}}
                return httpx.Response(response.status_code, headers=headers, content=data)
            finally:
                response.close()
