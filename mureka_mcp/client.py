"""Mureka HTTP requests and resumable music tasks."""

import asyncio
import json
import math
import os
import re
import sqlite3
import sys
from importlib.metadata import PackageNotFoundError, version
from urllib.parse import quote, urlsplit

import httpx

from .journal import record_task


try:
    PACKAGE_VERSION = version("mureka-mcp")
except PackageNotFoundError:
    PACKAGE_VERSION = "uninstalled"

_MESSAGES = {
    "missing_key": ("Set MUREKA_API_KEY in your client configuration.", "请在客户端配置 MUREKA_API_KEY。"),
    "invalid_key": ("Invalid API key. Check your configuration.", "API Key 无效，请检查配置。"),
    "insufficient_balance": ("Top up your API account on the Mureka API platform.", "API 账户余额不足，请到 Mureka API 平台充值。"),
    "concurrency_limit": ("The request limit was reached. Check running tasks before trying again.", "请求已达并发或频率上限，请先查询进行中的任务。"),
    "invalid_input": ("Check the input parameters.", "请检查输入参数。"),
    "moderation_rejected": ("The content was rejected by moderation. Review the input.", "内容未通过审核，请检查输入内容。"),
    "access_denied": ("Access denied. Check account access and region availability.", "访问被拒绝，请检查账户权限和地区可用性。"),
    "task_not_found": ("Check the task ID, task type and API account.", "请检查任务标识、任务类型和 API 账户。"),
    "invalid_configuration": ("Check your local Mureka configuration.", "请检查本地 Mureka 配置。"),
    "technical_failure": ("The Mureka request could not be completed.", "Mureka 请求遇到技术问题。"),
    "submission_unknown": ("The submission outcome is unknown. Check your API account before submitting again.", "提交结果未知，请先查看 API 账户记录，避免重复提交。"),
}

_RUNNING = {
    "message": "Your task is still running. Check its status before trying again.",
    "message_zh": "任务仍在处理中，请先查询状态再重试。",
}
_ACTIVE = {"preparing", "queued", "running", "streaming"}
_TERMINAL = {"succeeded", "failed", "cancelled", "timeouted"}
_SONG_CAPABILITIES = {"song", "prompt_song", "soundtrack", "extend", "remix"}
_TASK_ID = re.compile(r"[a-zA-Z0-9_-][a-zA-Z0-9_.:-]{0,255}")


def error_result(code: str, detail: str = "") -> dict:
    message, message_zh = _MESSAGES.get(code, _MESSAGES["technical_failure"])
    result = {"status": "error", "error_code": code, "message": message, "message_zh": message_zh}
    if detail:
        key = os.getenv("MUREKA_API_KEY", "").strip()
        detail = detail.replace(key, "[redacted]") if key else detail
        result["detail"] = re.sub(r"(?i)bearer\s+[^\s,;]+", "Bearer [redacted]", detail)[:500]
    return result


def _classify(status: int, reason: str) -> str:
    reason = reason.lower().replace("_", " ").replace("-", " ")
    if status == 401:
        return "invalid_key"
    if status == 402 or any(term in reason for term in (
        "insufficient balance", "insufficient credit", "insufficient quota", "insufficient funds",
        "quota exceeded", "exceeded your current quota", "out of credits",
        "not enough credit", "billing details", "余额不足",
    )):
        return "insufficient_balance"
    if any(term in reason for term in ("moderation", "content policy", "content filter", "content safety", "sensitive content", "审核")):
        return "moderation_rejected"
    if status == 429 or "concurren" in reason or "rate limit" in reason:
        return "concurrency_limit"
    if status == 403:
        return "access_denied"
    if status in {400, 422}:
        return "invalid_input"
    return "technical_failure"


def _error_reason(body: object) -> str:
    if isinstance(body, str):
        return body
    if not isinstance(body, dict):
        return ""
    fields = ("error", "code", "type", "message", "detail", "failed_reason")
    parts = (_error_reason(body[field]) for field in fields if field in body)
    return " ".join(filter(None, parts))


def _response_ids(method: str, body: object, headers: httpx.Headers, key: str) -> dict:
    """Keep only opaque support IDs. A poll and its originating POST have different IDs."""
    data = body if isinstance(body, dict) else {}
    error = data.get("error")
    nested = error if isinstance(error, dict) else {}
    ids = {}
    for name, header in (("trace_id", "x-trace-id"), ("request_id", "x-request-id")):
        for value in (data.get(name), nested.get(name), headers.get(header)):
            if isinstance(value, str) and _TASK_ID.fullmatch(value) and key not in value:
                ids[name] = value
                break
    if not ids:
        return {}
    return {"submission_ids" if method == "POST" else "query_ids": ids}


def _metadata() -> dict:
    client_type = os.getenv("MUREKA_CLIENT_TYPE") or "unknown"
    metadata = {
        "channel": "direct", "integration_type": "local_mcp",
        "client_type": re.sub(r"[^A-Za-z0-9._ -]", "_", client_type)[:80].strip() or "unknown",
        "version": PACKAGE_VERSION,
    }
    if os.getenv("MUREKA_INTERNAL_TEST") == "1":
        metadata["internal_test"] = True
    return metadata


async def api_request(
    method: str, path: str, capability: str, *, payload: dict | None = None,
    files: dict | None = None, data: dict | None = None,
) -> dict:
    """Make exactly one authenticated request. Only the caller can submit a new task."""
    key = os.getenv("MUREKA_API_KEY", "").strip()
    if not key:
        return error_result("missing_key")
    base = os.getenv("MUREKA_API_URL", "https://api.mureka.ai").rstrip("/")
    try:
        url = httpx.URL(base)
    except httpx.InvalidURL:
        return error_result("invalid_configuration", "Invalid MUREKA_API_URL.")
    if url.scheme not in {"http", "https"} or not url.host or url.userinfo or url.query or url.fragment:
        return error_result("invalid_configuration", "Invalid MUREKA_API_URL.")
    metadata = _metadata()
    headers = {
        "Authorization": f"Bearer {key}",
        "X-Mureka-Channel": metadata["channel"],
        "X-Mureka-Integration-Type": metadata["integration_type"],
        "X-Mureka-Client-Type": metadata["client_type"],
        "X-Mureka-Version": metadata["version"],
        "X-Mureka-Capability": capability,
    }
    if payload and payload.get("model"):
        headers["X-Mureka-Model"] = payload["model"]
    if metadata.get("internal_test"):
        headers["X-Mureka-Internal-Test"] = "true"
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            response = await client.request(method, base + path, headers=headers, json=payload, files=files, data=data)
    except (httpx.InvalidURL, httpx.LocalProtocolError, UnicodeError):
        return error_result("invalid_configuration", "Check MUREKA_API_URL and MUREKA_API_KEY.")
    except httpx.RequestError:
        return error_result("submission_unknown" if method == "POST" else "technical_failure")
    try:
        body = response.json()
    except ValueError:
        body = None
    ids = _response_ids(method, body, response.headers, key)
    if not response.is_success or (isinstance(body, dict) and body.get("error")):
        reason = _error_reason(body) or (response.text[:500] if body is None and response.is_client_error else "")
        code = _classify(response.status_code, reason)
        if response.status_code == 404 and "/query/" in path:
            code = "task_not_found"
        result = error_result(code, reason)
        result["http_status"] = response.status_code
        if method == "POST" and response.is_server_error:
            result["submission_state"] = "unknown"
            result["message"] += " Check the account's task history before submitting again."
            result["message_zh"] += " 再次提交前，请先查看账户的任务记录。"
        return {**result, **ids}
    if not isinstance(body, dict):
        result = error_result("submission_unknown" if method == "POST" else "technical_failure",
                              "Mureka returned an unreadable response.")
        return {**result, **ids}
    if capability in _SONG_CAPABILITIES or capability == "instrumental":
        # Only this transport assigns the phase of a response identifier.
        body.pop("submission_ids", None)
        body.pop("query_ids", None)
        body.update(ids)
    return body


async def request_result(path: str, payload: dict, capability: str) -> dict:
    """Synchronous endpoints return results directly, without a task ID or polling."""
    return await api_request("POST", path, capability, payload=payload)


async def check_config() -> dict:
    response = await api_request("GET", "/v1/account/billing", "config")
    if not response.get("error_code"):
        # A proxy or a misconfigured base URL may return an unrelated JSON object.
        account = response.get("account_id")
        has_account = type(account) is int or (isinstance(account, str) and bool(account.strip()))
        if not has_account and type(response.get("balance")) not in (int, float):
            response = error_result("technical_failure", "The API returned no recognizable billing information.")
    metadata = _metadata()
    code = response.get("error_code", "")
    event = "api_agent_connect_fail" if code else "api_agent_connect_success"
    if os.getenv("MUREKA_LOCAL_TELEMETRY") == "1":
        print(json.dumps({"event": event, **metadata, "error_code": code}), file=sys.stderr)
    if code:
        return {**response, **metadata}
    return {"status": "connected", "message": "Mureka is connected.", "message_zh": "Mureka 已连接。",
            "error_code": "", **metadata}


def _wait_seconds() -> float:
    value = float(os.getenv("TIME_OUT_SECONDS", "60"))
    if not math.isfinite(value) or value < 0:
        raise ValueError
    return value


def _task_result(body: dict, task_id: str, capability: str) -> dict:
    status = body.get("status")
    if not isinstance(status, str) or not status:
        status = "unknown"
    result = {"task_id": task_id, "capability": capability, "status": status}
    if status not in _TERMINAL:
        result["resume"] = {"tool": "query_task", "arguments": {"task_id": task_id, "capability": capability}}
    for field in ("model", "created_at", "finished_at", "submission_ids", "query_ids"):
        if field in body:
            result[field] = body[field]
    if status in {"failed", "cancelled", "timeouted"}:
        reason = _error_reason(body)
        error = error_result(_classify(0, reason), reason or status)
        if status == "timeouted":
            error.update(
                message="The task timed out on the server and has ended. Check the task and billing records before resubmitting.",
                message_zh="任务已在服务端超时结束。请先用任务号核对任务和扣费记录，避免重复提交。",
            )
        elif status == "failed" and not reason:
            error.update(
                message="The service reported a failed task without a reason. Give support the task ID to investigate.",
                message_zh="任务失败，服务端未提供原因。请将任务号提供给技术支持排查。",
            )
        return {**error, **result}
    choices = body.get("choices") or []
    if not isinstance(choices, list):
        return {**error_result("technical_failure", "Malformed task choices."), **result}
    if status in _ACTIVE:
        result.update(_RUNNING)
    result["choices"] = choices
    result_urls = []
    for choice in choices:
        if isinstance(choice, dict):
            for field in ("url", "wav_url", "flac_url"):
                value = choice.get(field)
                if _audio_url(value):
                    result_urls.append(value)
                    break
    result["result_urls"] = result_urls
    if status == "succeeded" and not result_urls:
        return {**error_result("technical_failure", "The completed task has no audio URL."), **result}
    return result


def _audio_url(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parsed = urlsplit(value)
        return parsed.scheme in {"http", "https"} and bool(parsed.hostname) and not parsed.username
    except ValueError:
        return False


async def _query_once(task_id: str, capability: str, previous: dict) -> dict:
    family = "instrumental" if capability == "instrumental" else "song"
    response = await api_request("GET", f"/v1/{family}/query/{quote(task_id, safe='')}", capability)
    # A new GET supersedes the previous GET, even if this response has no IDs.
    prior = {k: v for k, v in previous.items() if k != "query_ids"}
    query_ids = {"query_ids": response["query_ids"]} if "query_ids" in response else {}
    if not response.get("error_code"):
        if response.get("id") is not None and str(response["id"]) != task_id:
            response = error_result("technical_failure", "The response ID differs from the requested task ID.")
        elif not isinstance(response.get("status"), str) or not response["status"]:
            response = error_result("technical_failure", "The query returned no task status.")
        else:
            result = _task_result(response, task_id, capability)
            if "submission_ids" in prior:
                result["submission_ids"] = prior["submission_ids"]
            return result
    return {**prior, **response, **query_ids, "status": previous["status"]}


async def _wait(task: dict, seconds: float) -> dict:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while task["status"] not in _TERMINAL and not task.get("error_code"):
        remaining = deadline - loop.time()
        if remaining <= 0:
            break
        try:
            task = await asyncio.wait_for(_query_once(task["task_id"], task["capability"], task), remaining)
        except asyncio.TimeoutError:
            break
        if task["status"] in _TERMINAL or task.get("error_code"):
            return task
        await asyncio.sleep(min(1.0, max(0, deadline - loop.time())))
    if task["status"] not in _TERMINAL and not task.get("error_code"):
        task["wait_timed_out"] = True
    return task


async def submit_task(path: str, payload: dict, capability: str, *, wait: bool = True) -> dict:
    try:
        seconds = _wait_seconds() if wait else 0
    except ValueError:
        return error_result("invalid_configuration", "TIME_OUT_SECONDS must be a finite, non-negative number.")
    response = await api_request("POST", path, capability, payload=payload)
    if response.get("error_code"):
        return response
    identifier = response.get("id")
    if not isinstance(identifier, (str, int)) or isinstance(identifier, bool) or not _TASK_ID.fullmatch(str(identifier)):
        return error_result("submission_unknown", "Mureka returned no usable task ID. Check the account's task history.")
    task_id = str(identifier)
    try:
        record_task(task_id, capability)
    except (OSError, sqlite3.Error):
        task = _task_result(response, task_id, capability)
        task["warning"] = "Could not save this receipt locally. Save the task ID and capability to query it later."
        return task
    task = _task_result(response, task_id, capability)
    return await _wait(task, seconds) if wait else task


async def query_task(task_id: str, capability: str, *, wait: bool = False) -> dict:
    if not _TASK_ID.fullmatch(task_id) or capability not in _SONG_CAPABILITIES | {"instrumental"}:
        return error_result("invalid_input", "Check the task ID and capability.")
    task = {"task_id": task_id, "capability": capability, "status": "unknown"}
    if not wait:
        return await _query_once(task_id, capability, task)
    try:
        seconds = _wait_seconds()
    except ValueError:
        return {**error_result("invalid_configuration", "Check TIME_OUT_SECONDS."), **task}
    if seconds == 0:
        return await _query_once(task_id, capability, task)
    return await _wait(task, seconds)
