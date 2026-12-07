"""记录工作台实际观察到的任务调用边界。"""
import json
import logging
import re
import sqlite3
import subprocess
import urllib.error
import urllib.request
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from datetime import datetime, timezone
from time import monotonic
from urllib.parse import urlsplit
from uuid import uuid4

from . import db

_run_id = ContextVar("trace_run_id", default=None)
_span_id = ContextVar("trace_span_id", default=None)
_response_ids = ContextVar("trace_response_ids", default=None)
_log = logging.getLogger(__name__)


def is_transient_error(error):
    text = str(error or "").strip()
    status = re.match(r"^(?:HTTP[_ ](?:Error )?|ASR_ALIYUN_)([1-5][0-9]{2})\b", text, re.I)
    if status:
        return int(status[1]) in (408, 429, 500, 502, 503, 504)
    low = text.lower()
    return (low.startswith(("network:", "timeouterror", "connectionreseterror", "connectionabortederror"))
            or any(token in low for token in ("timed out", "connection reset", "temporarily unavailable", "视频下载超时")))


@contextmanager
def task(run_id):
    token = _run_id.set(run_id)
    parent = _span_id.set(None)
    try:
        yield
    finally:
        _span_id.reset(parent)
        _run_id.reset(token)


def submit(pool, operation, *args):
    context = copy_context()
    return pool.submit(context.run, operation, *args)


def event(kind, **metadata):
    run_id = _run_id.get()
    if run_id is None:
        return
    if _span_id.get():
        metadata.setdefault("span_id", _span_id.get())
    try:
        db.execute("INSERT INTO task_trace_events(task_run_id,event,metadata,created_at) VALUES(?,?,?,?)",
                   (run_id, kind, json.dumps(metadata, ensure_ascii=False),
                    datetime.now(timezone.utc).isoformat(timespec="milliseconds")))
    except sqlite3.Error:
        _log.warning("任务链路事件写入失败，任务 #%s，事件 %s", run_id, kind)


def safe_model(value):
    return value if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_./:-]{0,95}", value) else None


def _host(url):
    try:
        return urlsplit(url).hostname
    except (TypeError, ValueError):
        return None


def safe_request_id(value):
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", value) else None


def record_response_ids(ids):
    """将适配器从响应正文确认的 ID 绑定到本次 HTTP 调用。"""
    current = _response_ids.get()
    if current is not None:
        for key in ("upstream_request_id", "upstream_task_id"):
            if value := safe_request_id(ids.get(key)):
                current[key] = value


def envelope_ids(payload):
    """读取供应商信封中的显式标识，不读取业务对象的通用 id。"""
    if not isinstance(payload, dict):
        return {}
    meta = payload.get("meta")
    meta = meta if isinstance(meta, dict) else {}
    return {
        "upstream_request_id": (safe_request_id(payload.get("request_id"))
                                or safe_request_id(meta.get("request_id"))
                                or safe_request_id(payload.get("requestId"))),
        "upstream_task_id": (safe_request_id(payload.get("task_id"))
                             or safe_request_id(meta.get("task_id"))
                             or safe_request_id(payload.get("taskId"))),
    }


def _response_meta(response):
    headers = getattr(response, "headers", None)
    request_id = None
    if headers is not None:
        for name in ("x-request-id", "request-id", "x-oneapi-request-id", "x-trace-id"):
            value = headers.get(name, "")
            if request_id := safe_request_id(value):
                break
    status = getattr(response, "status", None) or getattr(response, "code", None)
    return {"http_status": status if type(status) is int else None,
            "upstream_request_id": request_id,
            "upstream_task_id": safe_request_id(headers.get("x-task-id")) if headers is not None else None}


@contextmanager
def http(provider, operation, request, *, timeout, model=None, opener=None, error_ids=None):
    """记录发送、响应头、读取及解析完成，异常继续由原调用方处理。"""
    open_request = opener or urllib.request.urlopen
    if _run_id.get() is None:
        with open_request(request, timeout=timeout) as response:
            yield response
        return
    parent = _span_id.get()
    token = _span_id.set(uuid4().hex[:16])
    body_ids = {}
    response_token = _response_ids.set(body_ids)
    meta = {"provider": provider, "operation": operation, "method": request.get_method(),
            "host": _host(request.full_url), "model": safe_model(model), "parent_span_id": parent}
    start = monotonic()
    response_meta = {}
    received = False
    try:
        event("request_sent", **meta, timeout_seconds=timeout)
        start = monotonic()
        with open_request(request, timeout=timeout) as response:
            received = True
            response_meta = _response_meta(response)
            final_host = _host(response.geturl()) if hasattr(response, "geturl") else None
            if final_host and final_host != meta["host"]:
                response_meta["response_host"] = final_host
            event("response_received", **meta, **response_meta, elapsed_ms=round((monotonic() - start) * 1000))
            yield response
        event("response_processed", **meta, **_with_response_ids(response_meta, body_ids),
              elapsed_ms=round((monotonic() - start) * 1000))
    except Exception as error:
        if isinstance(error, urllib.error.HTTPError):
            response_meta = _response_meta(error)
            event("response_received", **meta, **response_meta, elapsed_ms=round((monotonic() - start) * 1000))
            if error_ids is not None:
                try:
                    error.trace_error_body = error.read(16384)
                    record_response_ids(error_ids(json.loads(error.trace_error_body)))
                except (OSError, ValueError):
                    pass
                finally:
                    error.close()
        reason = getattr(error, "reason", error)
        category = ("http_error" if isinstance(error, urllib.error.HTTPError) else
                    "timeout" if isinstance(reason, TimeoutError) else
                    "invalid_response" if isinstance(error, (ValueError, KeyError)) else "request_error")
        event("request_failed", **meta, **_with_response_ids(response_meta, body_ids), category=category,
              stage="response" if received or response_meta else "request",
              elapsed_ms=round((monotonic() - start) * 1000))
        raise
    finally:
        _response_ids.reset(response_token)
        _span_id.reset(token)


def _with_response_ids(headers, body):
    if not body:
        return headers
    result = {**headers, **body}
    header_id = headers.get("upstream_request_id")
    if body.get("upstream_request_id") and header_id and header_id != body["upstream_request_id"]:
        result["upstream_header_request_id"] = header_id
    return result


def process(provider, operation, command, *, model=None, **kwargs):
    if _run_id.get() is None:
        return subprocess.run(command, **kwargs)
    token = _span_id.set(uuid4().hex[:16])
    meta = {"provider": provider, "operation": operation, "model": safe_model(model),
            "timeout_seconds": kwargs.get("timeout")}
    start = monotonic()
    try:
        event("process_started", **meta)
        start = monotonic()
        result = subprocess.run(command, **kwargs)
        event("process_returned", **meta, exit_code=result.returncode,
              elapsed_ms=round((monotonic() - start) * 1000))
        return result
    except (OSError, subprocess.TimeoutExpired) as error:
        event("process_failed", **meta, elapsed_ms=round((monotonic() - start) * 1000),
              category="timeout" if isinstance(error, subprocess.TimeoutExpired) else "process_error")
        raise
    finally:
        _span_id.reset(token)
