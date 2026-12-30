"""Synchronous, loopback-only mirror of approved personal preferences."""

import http.client
import json
import math
import re
import time
from .settings import api_port

BANK_ID = "personal-preferences-dsh"
BANK_NAME = "DSH 个人偏好"
_PATH = f"/v1/default/banks/{BANK_ID}"
_TAG = "dsh-personal-preference"
_SOURCE = "dsh-personal-prefs-v1"
_METADATA = {"source": _SOURCE, "harness": "dsh"}
_MISSION = f"仅保存 DSH 个人偏好及其适用范围，仅在 DSH 项目间共享。[{_SOURCE}]"
_CREATE = {
    "retain_mission": _MISSION,
    "retain_extraction_mode": "chunks",  # Exactly one raw world fact per short document. No extraction LLM.
    "retain_chunk_size": 3000,
    "enable_observations": False,
}
_SETTINGS = {
    **_CREATE,
    "retain_chunking": "fixed",
    "enable_auto_consolidation": False,
    # The manager uses loopback HTTP. No shared bank-scoped MCP tools are needed.
    "mcp_enabled_tools": [],
}
_BANK_MISSING = f"Bank '{BANK_ID}' not found"
_DOC_MISSING = "Document not found"


class BankError(RuntimeError):
    """Safe to display without including any server payload or preference text."""


def _check(ok, message="偏好库返回的数据异常，未能确认同步结果"):
    if not ok:
        raise BankError(message)


def _doc_id(item_id):
    _check(isinstance(item_id, str) and re.fullmatch(r"[0-9a-f]{32}", item_id), "偏好编号无效")
    return "pref-" + item_id


def _document(item):
    _check(isinstance(item, dict) and item.get("status") == "active", "仅可同步已启用的偏好")
    doc_id = _doc_id(item.get("id"))
    scope, text = item.get("scope"), item.get("text")
    _check(all(isinstance(s, str) and s.strip() for s in (scope, text)), "偏好内容和适用范围不能为空")
    content = f"【{scope.strip()}】{text.strip()}"
    _check(len(content) <= _CREATE["retain_chunk_size"] and "\x00" not in content, "偏好内容过长或含无效字符")
    return doc_id, content


def _owned(doc, doc_id):
    _check(isinstance(doc, dict) and doc.get("id") == doc_id and doc.get("bank_id") == BANK_ID)
    _check(doc.get("tags") == [_TAG] and doc.get("document_metadata") == _METADATA,
           "该编号的文档不属于 DSH 个人偏好，已停止操作")
    _check(type(doc.get("memory_unit_count")) is int and doc["memory_unit_count"] >= 0)


class _Client:
    def __init__(self, timeout, retries):
        _check(type(timeout) in (int, float) and math.isfinite(timeout) and timeout > 0, "超时设置无效")
        _check(type(retries) is int and retries >= 0, "重试次数无效")
        self.timeout, self.retries = timeout, retries

    def request(self, method, suffix, payload=None, *, missing=None):
        # A direct connection bypasses environment proxies and never follows redirects.
        body = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        for attempt in range(self.retries + 1):
            conn = http.client.HTTPConnection("127.0.0.1", api_port(), timeout=self.timeout)
            connected = False
            try:
                conn.connect()
                connected = True
                conn.request(method, _PATH + suffix, body, {"Content-Type": "application/json"})
                response = conn.getresponse()
                status = response.status
                raw = response.read(2_000_001)
                _check(len(raw) <= 2_000_000, "偏好库响应过大")
                if status not in (200, 404):
                    raise BankError(f"本机偏好库请求失败（HTTP {status}）")
                data = json.loads(raw)
                _check(isinstance(data, dict))
                if status == 404 and missing is not None and data.get("detail") == missing:
                    return None
                _check(status == 200, "偏好库或接口不存在")
                return data
            except (ValueError, RecursionError):
                raise BankError("偏好库返回了无效数据") from None
            except (OSError, http.client.HTTPException):
                # Never replay a mutation after an ambiguous transport failure.
                if (connected and method != "GET") or attempt == self.retries:
                    raise BankError("本机偏好库连接失败或超时，同步结果尚未确认") from None
            finally:
                conn.close()
            time.sleep(min(0.1 * (attempt + 1), 1.0))

    @staticmethod
    def _config(state):
        _check(state.get("bank_id") == BANK_ID, "偏好库标识不一致")
        cfg, overrides = state.get("config"), state.get("overrides")
        _check(isinstance(cfg, dict) and isinstance(overrides, dict))
        _check(overrides.get("retain_mission") == _MISSION and cfg.get("retain_mission") == _MISSION,
               "同名库缺少偏好管理器标记，已停止操作")
        _check(not cfg.get("retain_default_strategy"), "偏好库存在额外的默认提取策略")
        return cfg

    def ready(self, *, create=False):
        state = self.request("GET", "/config", missing=_BANK_MISSING)
        if state is None:
            if not create:
                return False
            profile = self.request("PUT", "", {"name": BANK_NAME, **_CREATE})
            _check(profile.get("bank_id") == BANK_ID and profile.get("name") == BANK_NAME)
            state = self.request("GET", "/config")
        cfg = self._config(state)
        updates = {k: v for k, v in _SETTINGS.items() if cfg.get(k) != v}
        # An inherited empty list can change with server defaults. Pin it on this bank.
        if state["overrides"].get("mcp_enabled_tools") != []:
            updates["mcp_enabled_tools"] = []
        if updates and create:
            self._config(self.request("PATCH", "/config", {"updates": updates}))
            state = self.request("GET", "/config")
            cfg = self._config(state)
        _check(state["overrides"].get("mcp_enabled_tools") == []
               and all(cfg.get(k) == v for k, v in _SETTINGS.items()), "偏好库配置未生效，请检查同步设置")
        return True

    def read_doc(self, doc_id):
        doc = self.request("GET", f"/documents/{doc_id}", missing=_DOC_MISSING)
        if doc is not None:
            _owned(doc, doc_id)
        return doc

    def units(self, doc_id):
        page = self.request("GET", f"/memories/list?document_id={doc_id}&limit=2")
        rows = page.get("items")
        _check(isinstance(rows, list) and type(page.get("total")) is int and page["total"] == len(rows))
        _check(all(isinstance(r, dict) and r.get("document_id") == doc_id for r in rows))
        return rows

    def matches(self, doc, doc_id, content):
        if doc is None or doc["memory_unit_count"] != 1 or doc.get("original_text") not in (None, content):
            return False
        rows = self.units(doc_id)
        return (len(rows) == 1 and rows[0].get("text") == content and rows[0].get("fact_type") == "world"
                and rows[0].get("state") == "valid" and rows[0].get("tags") == [_TAG])


def ensure(*, timeout=30.0, retries=1) -> bool:
    """Initialize the dedicated bank or validate its ownership and settings."""
    return _Client(timeout, retries).ready(create=True)


def verify(item, *, timeout=30.0, retries=1) -> bool:
    """Read back the document and actual fact without creating or changing anything."""
    doc_id, content = _document(item)
    client = _Client(timeout, retries)
    return client.ready() and client.matches(client.read_doc(doc_id), doc_id, content)


def upsert(item, *, timeout=30.0, retries=1) -> bool:
    doc_id, content = _document(item)
    client = _Client(timeout, retries)
    client.ready(create=True)
    if client.matches(client.read_doc(doc_id), doc_id, content):
        return True
    row = {"document_id": doc_id, "content": content, "update_mode": "replace", "timestamp": "unset",
           "tags": [_TAG], "metadata": _METADATA}
    result = client.request("POST", "/memories", {"async": False, "items": [row]})
    _check(result.get("bank_id") == BANK_ID and result.get("success") is True and result.get("async") is False
           and type(result.get("items_count")) is int and result["items_count"] == 1, "偏好写入回执异常")
    _check(client.matches(client.read_doc(doc_id), doc_id, content), "偏好原文与已保存的记忆不一致")
    return True


def remove(item_id, *, timeout=30.0, retries=1) -> bool:
    """Delete precisely one managed document. An already absent record is safe to retry."""
    doc_id = _doc_id(item_id)
    client = _Client(timeout, retries)
    if not client.ready():
        return True
    doc = client.read_doc(doc_id)
    if doc is not None:
        result = client.request("DELETE", f"/documents/{doc_id}")
        _check(result.get("success") is True and result.get("document_id") == doc_id
               and type(result.get("memory_units_deleted")) is int
               and result["memory_units_deleted"] == doc["memory_unit_count"], "偏好删除回执异常")
        _check(client.read_doc(doc_id) is None, "偏好文档仍存在")
    _check(not client.units(doc_id), "偏好记忆仍存在")
    return True


def list_ids(*, timeout=30.0, retries=1) -> set[str]:
    """List managed preference IDs only, with no bank creation or text search."""
    client = _Client(timeout, retries)
    ids = set()
    if not client.ready():
        return ids
    while True:
        page = client.request("GET", f"/documents?tags={_TAG}&tags_match=all_strict&time_field=created_at"
                                     f"&limit=100&offset={len(ids)}")
        rows, total = page.get("items"), page.get("total")
        _check(isinstance(rows, list) and type(total) is int and page.get("offset") == len(ids))
        _check(len(ids) + len(rows) <= total and (rows or len(ids) == total))
        for doc in rows:
            _check(isinstance(doc, dict) and isinstance(doc.get("id"), str))
            item_id = doc["id"].removeprefix("pref-")
            _owned(doc, _doc_id(item_id))
            _check(item_id not in ids, "同步期间偏好列表有变动，请重试")
            ids.add(item_id)
        if len(ids) == total:
            return ids
