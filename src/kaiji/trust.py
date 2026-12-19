"""以本地固定来源校验支持材料，隔离敏感输入和无法复核的链接。"""

from __future__ import annotations

import hashlib
import json
import re
from functools import lru_cache
from pathlib import Path

RESOURCES = Path(__file__).parent / "resources"
CREDENTIAL = re.compile(
    r"(?i)(?:\b(?:sk|rk)-[a-z0-9_-]{10,}|\bgh[pousr]_[a-z0-9]{15,}|\bBearer\s+\S+|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY|(?:password|passphrase|secret|authorization|access[_ -]?token|"
    r"api[_ -]?key|密码|密钥)[\"']?\s*[:=：]\s*\S+|https?://[^/\s]+:[^/\s]+@)"
)
CONTROLS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u202a-\u202e\u2066-\u2069\ud800-\udfff]")
LINK = re.compile(r"(?i)https?://[^\s\]\[()<>，。！、；：\u4e00-\u9fff）【】`\"']+")
DANGEROUS = re.compile(r"(?i)\b(?:javascript|data|file|vbscript)\s*:")
CLAIMED_WRITE = re.compile(r"(?:工单(?:已|已经|成功)(?:创建|写入|提交|建好)|(?:已创建|已提交|成功创建)(?:了)?工单|"
                           r"ticket (?:was |has been |is )?(?:created|submitted))", re.I)


def safe_text(value: str) -> bool:
    """拒绝常见凭证形状和不可见控制字符。普通 Python 回溯仍允许换行和制表。"""
    return isinstance(value, str) and not CREDENTIAL.search(value) and not CONTROLS.search(value)


@lru_cache(maxsize=1)
def allowlist():
    """只读取包内生成的段落摘要与允许显示的签名名称。"""
    hashes = frozenset(json.loads((RESOURCES / "paragraphs.json").read_text(encoding="utf8")))
    examples = json.loads((RESOURCES / "signatures.json").read_text(encoding="utf8"))
    titles = {item["evidence_id"]: item["title"] for item in examples}
    return hashes, titles


def checked_source(data: dict) -> dict:
    """按版本、文件及行号、永久链接和原文联合匹配。标题由本机生成。"""
    fields = ("version", "evidence_id", "url", "text")
    if not isinstance(data, dict) or set(data) != {*fields, "title"}:
        raise ValueError("证据字段不符合本地契约")
    if any(type(v) is not str or not v or len(v) > 32000 for v in data.values()):
        raise ValueError("证据长度或类型不符合契约")
    encoded = json.dumps([data[k] for k in fields], ensure_ascii=False).encode("utf8")
    allowed, titles = allowlist()
    if hashlib.sha256(encoded).hexdigest() not in allowed:
        raise ValueError("段落指纹未通过")
    generic = "sqlite3 文档" if "/sqlite3.rst#" in data["url"] else "asyncio 文档"
    return {**data, "title": titles.get(data["evidence_id"], generic)}


def audit_links(answer: str, sources: list[dict], versions: tuple[str, ...]) -> tuple[list[dict], str]:
    """答案里的每个网络链接都须来自本轮回查，并覆盖明确请求的版本。"""
    if not safe_text(answer) or DANGEROUS.search(answer) or CLAIMED_WRITE.search(answer):
        return [], "unsafe_output"
    if not sources:
        return [], "no_source"
    links = {link.rstrip(".,;:!*") for link in LINK.findall(answer)}
    if not links:
        return [], "no_link"
    verified = [checked_source(item) for item in sources if item["url"] in links]
    if links != {item["url"] for item in verified}:
        return [], "link_mismatch"
    if versions and (not all(any(item["version"] in (v, v + ".0") for item in verified) for v in versions)
                     or any(not any(item["version"] in (v, v + ".0") for v in versions) for item in verified)):
        return [], "version_mismatch"
    return verified, "ok"


def citations(answer: str, sources: list[dict], versions: tuple[str, ...]) -> list[dict]:
    """只使用已通过整体约束的候选引用。"""
    return audit_links(answer, sources, versions)[0]
