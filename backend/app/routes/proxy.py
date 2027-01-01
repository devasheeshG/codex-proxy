# Path: app/routes/proxy.py
# Description: Authenticated Responses API relay with priority-ordered, quota-aware account failover.

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from math import ceil
from typing import Dict, List, Literal, Mapping, Optional, Set, Tuple
from urllib.parse import urlencode

import anyio
import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from fastapi.responses import Response, StreamingResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from app import config
from app.logger import get_logger
from app.model_catalog import configured_model_ids
from app.routes.me import build_pool_status
from app.utils import (
    account_limiter,
    chat_completions,
    egress,
    events,
    notifications,
    openai_fallbacks,
    provider_health,
    provider_types,
    request_context,
    request_policy,
    rotation,
    security,
    usage,
    warmup,
)
from app.utils.fallback_model_policy import user_allows_fallback
from app.utils.models.api import AccountStatus, ProviderHealth
from app.utils.postgres import AccountDb, ApiKeyDb, OpenAIFallbackDb, ProxyEventDb, UserDb, get_db, get_db_cm

logger = get_logger()
settings = config.get_settings()
router = APIRouter(tags=["Proxy"])

_STRIP_REQUEST_HEADERS = {
    "host",
    "content-length",
    "authorization",
    "x-api-key",
    "chatgpt-account-id",
    "connection",
    "keep-alive",
    "transfer-encoding",
    "te",
    "trailer",
    "upgrade",
    "proxy-authorization",
    "proxy-authenticate",
    "accept-encoding",
}
_STRIP_RESPONSE_HEADERS = {
    "content-length",
    "content-encoding",
    "transfer-encoding",
    "connection",
    "keep-alive",
    "set-cookie",
}

# Provider quota headers describe the one account that was attempted.  They
# must not leak that account's private window into a pooled response; they are
# replaced below with the same aggregate values exposed by GET /me/usage.
_POOL_QUOTA_RESPONSE_HEADERS = {
    "x-codex-primary-used-percent",
    "x-codex-primary-reset-at",
    "x-codex-secondary-used-percent",
    "x-codex-secondary-reset-at",
    "x-codex-rate-limit-reached-type",
    "x-codex-rate-limit-reset-credits-available",
}


def _pool_quota_response_headers(db: Session, headers: Mapping[str, str]) -> Dict[str, str]:
    """Rewrite provider quota headers to match the shared-pool /me/usage snapshot."""
    response_headers = {key: value for key, value in headers.items() if key.lower() not in _POOL_QUOTA_RESPONSE_HEADERS}
    pool = build_pool_status(db)
    if pool is None:
        return response_headers

    five_hour = pool.five_hour
    if five_hour.used_pct is not None:
        response_headers["x-codex-primary-used-percent"] = f"{five_hour.used_pct * 100:.6f}".rstrip("0").rstrip(".")
    if five_hour.next_reset_at is not None:
        response_headers["x-codex-primary-reset-at"] = str(int(five_hour.next_reset_at.timestamp()))

    weekly = pool.weekly
    if weekly.used_pct is not None:
        response_headers["x-codex-secondary-used-percent"] = f"{weekly.used_pct * 100:.6f}".rstrip("0").rstrip(".")
    if weekly.next_reset_at is not None:
        response_headers["x-codex-secondary-reset-at"] = str(int(weekly.next_reset_at.timestamp()))
    return response_headers


ResponseOperation = Literal["create", "compact"]
_RESPONSE_OPERATIONS: Dict[str, ResponseOperation] = {
    "/responses": "create",
    "/responses/compact": "compact",
}
_SEARCH_PATH = "/alpha/search"
_UPSTREAM_PATHS = {*_RESPONSE_OPERATIONS, _SEARCH_PATH}


def _recover_exhausted_accounts_with_cached_credits(db: Session, model: Optional[str] = None) -> Optional[uuid.UUID]:
    return rotation.recover_exhausted_pool(db, model=model)


def _upstream_headers(
    incoming: Mapping[str, str],
    access_token: str,
    account,
) -> Dict[str, str]:
    headers = {key: value for key, value in incoming.items() if key.lower() not in _STRIP_REQUEST_HEADERS}
    headers["Authorization"] = f"Bearer {access_token}"
    headers["ChatGPT-Account-Id"] = account.chatgpt_account_id
    headers["User-Agent"] = incoming.get("user-agent") or config.CODEX_USER_AGENT
    if account.chatgpt_account_is_fedramp:
        headers["X-OpenAI-Fedramp"] = "true"
    return headers


def _upstream_url(request: Request, upstream_path: str) -> str:
    if upstream_path not in _UPSTREAM_PATHS:
        raise HTTPException(status_code=404, detail="Unsupported proxy path")
    url = f"{config.UPSTREAM_CODEX_BASE_URL.rstrip('/')}{upstream_path}"
    if request.url.query:
        url = f"{url}?{request.url.query}"
    return url


def _model_catalog_url(request: Request) -> Tuple[str, bool]:
    """Add Codex's required version while retaining raw CLI catalog behavior."""
    params = list(request.query_params.multi_items())
    client_supplied_version = any(key == "client_version" for key, _ in params)
    if not client_supplied_version:
        params.append(("client_version", settings.CODEX_CLIENT_VERSION))
    query = urlencode(params, doseq=True)
    return f"{config.UPSTREAM_CODEX_BASE_URL}/models?{query}", client_supplied_version


def _openai_model_catalog(body: object) -> Optional[dict]:
    """Translate Codex's model catalog into the OpenAI Models list schema."""
    if not isinstance(body, Mapping) or not isinstance(body.get("models"), list):
        return None
    models = []
    for raw_model in body["models"]:
        if not isinstance(raw_model, Mapping):
            continue
        model_id = raw_model.get("id") or raw_model.get("slug")
        if not isinstance(model_id, str) or not model_id:
            continue
        created = raw_model.get("created")
        models.append(
            {
                "id": model_id,
                "object": "model",
                "created": created if isinstance(created, int) else 0,
                "owned_by": raw_model.get("owned_by") or "openai",
            }
        )
    return {"object": "list", "data": models}


def _catalog_models(body: object) -> Optional[List[Dict]]:
    if not isinstance(body, Mapping) or not isinstance(body.get("models"), list):
        return None
    return [dict(model) for model in body["models"] if isinstance(model, Mapping)]


def _filter_model_catalog(catalog: Dict, allowed_models: Optional[List[str]]) -> Dict:
    """Hide models outside the authenticated user's allowlist from discovery."""
    if allowed_models is None:
        return catalog
    allowed = set(allowed_models)
    filtered = dict(catalog)
    filtered["models"] = [
        model for model in (_catalog_models(catalog) or []) if str(model.get("slug") or model.get("id") or "").strip().lower() in allowed
    ]
    return filtered


async def _is_upstream_internal_auth_failure(candidate: httpx.Response) -> bool:
    """Recognize the observed upstream service-key 401 without trusting headers alone."""
    if candidate.status_code != 401:
        return False
    if not candidate.headers.get("x-codex-plan-type"):
        return False
    # A plan header is not proof that the client's OAuth token was accepted.
    # Require the observed service-key prefix in the error body as well.
    body = (await candidate.aread()).decode(errors="replace").lower()
    return "sk-svcac" in body


async def _is_model_unavailable(candidate: httpx.Response) -> bool:
    """Recognize account-specific model-access failures without masking malformed client requests."""
    if candidate.status_code not in {400, 403, 404}:
        return False
    # Reading a response body consumes it; the bytes are retained by httpx
    # after ``aread`` so the quota branch can parse the same 429 payload.
    body = (await candidate.aread()).decode(errors="replace").lower()
    model_failure = any(term in body for term in ("not supported", "unsupported", "not available", "no access", "does not exist"))
    return "model" in body and model_failure


async def _is_capacity_unavailable(candidate: httpx.Response) -> bool:
    """Recognize explicit model-capacity responses that may be retried on another account.

    Rate-limit responses deliberately are not capacity responses.  They must
    reach the quota branch below so provider headers and ``Retry-After`` are
    persisted correctly.
    """
    if getattr(candidate, "_proxy_capacity_error", False) or candidate.extensions.get("proxy_capacity_error", False):
        return True
    if candidate.status_code not in {400, 403, 404, 409, 429, 500, 502, 503, 529}:
        return False
    body = (await candidate.aread()).decode(errors="replace").lower()
    clear_phrase = any(
        phrase in body
        for phrase in (
            "at capacity",
            "try a different model",
            "service exhausted",
            "temporarily overloaded",
        )
    )
    return clear_phrase or ("capacity" in body and "model" in body) or ("overloaded" in body and "model" in body)


class _PrefetchedResponse:
    """Small response proxy that replays bytes consumed while checking an SSE error prefix."""

    def __init__(
        self,
        response: httpx.Response,
        prefix: bytes,
        iterator,
        capacity_error: bool,
        pre_output_failure: bool = False,
        pending_read: asyncio.Task | None = None,
    ) -> None:
        self._response = response
        self._prefix = prefix
        self._iterator = iterator
        self._capacity_error = capacity_error
        self._pre_output_failure = pre_output_failure
        self._body: Optional[bytes] = None
        self._pending_read = pending_read

    @property
    def _proxy_capacity_error(self) -> bool:
        return self._capacity_error

    @property
    def _proxy_pre_output_failure(self) -> bool:
        return self._pre_output_failure

    def __getattr__(self, name):
        return getattr(self._response, name)

    async def aclose(self) -> None:
        with anyio.CancelScope(shield=True):
            try:
                if self._pending_read is not None:
                    task, self._pending_read = self._pending_read, None
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
            finally:
                await self._response.aclose()

    async def _remaining_bytes(self):
        if self._pending_read is not None:
            task, self._pending_read = self._pending_read, None
            try:
                yield await task
            except StopAsyncIteration:
                return
        async for chunk in self._iterator:
            yield chunk

    async def aread(self) -> bytes:
        if self._body is None:
            self._body = self._prefix + b"".join([chunk async for chunk in self._remaining_bytes()])
            self._prefix = b""
        return self._body

    async def aiter_bytes(self):
        if self._body is not None:
            if self._body:
                yield self._body
            return
        if self._prefix:
            prefix, self._prefix = self._prefix, b""
            yield prefix
        async for chunk in self._remaining_bytes():
            yield chunk


_CAPACITY_PHRASES = (
    "at capacity",
    "try a different model",
    "service exhausted",
    "temporarily overloaded",
)

_OUTPUT_EVENT_TYPES = frozenset(
    {
        "response.output_text.delta",
        "response.content_part.delta",
        "response.function_call_arguments.delta",
        "response.reasoning_summary_text.delta",
        "response.reasoning_text.delta",
        "response.custom_tool_call_input.delta",
        "response.output_item.done",
    }
)
_SSE_PREFETCH_SECONDS = 5.0
_SSE_KEEPALIVE_SECONDS = 10.0
# Yielded by a stream to drop what has been held back, just before it sends the failure.
_DROP_HELD_OUTPUT = object()
# Codex CLI only resets its idle timeout on a real event, not on an SSE comment.
_RESPONSES_HEARTBEAT = b'event: response.in_progress\ndata: {"type":"response.in_progress"}\n\n'
_CHAT_HEARTBEAT = b": proxy waiting for the input count\n\n"


def _sse_event(frame: bytes) -> tuple[str, dict]:
    event_type = ""
    data = []
    for line in frame.splitlines():
        if line.startswith(b"event:"):
            event_type = line[6:].strip().decode(errors="replace")
        elif line.startswith(b"data:"):
            data.append(line[5:].lstrip())
    try:
        payload = json.loads(b"\n".join(data))
    except (ValueError, UnicodeDecodeError):
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    return payload.get("type") or event_type, payload


def _is_provider_error_frame(frame: bytes) -> bool:
    kind, payload = _sse_event(frame)
    response = payload.get("response")
    return kind in {"error", "response.failed"} or (isinstance(response, dict) and response.get("status") == "failed")


def _classify_sse_prefix(raw: bytes) -> tuple[bool, bool, bool]:
    """Classify complete protocol frames, never strings in echoed history.

    Return (capacity failure, other pre-output failure, output/terminal seen).
    A failure after output belongs to the client; replaying would duplicate it.
    """
    has_output = False
    for frame in re.split(rb"\r?\n\r?\n", raw)[:-1]:
        kind, payload = _sse_event(frame)
        if kind in _OUTPUT_EVENT_TYPES or kind in {"response.completed", "response.incomplete"}:
            has_output = True
        if _is_provider_error_frame(frame) and not has_output:
            response = payload.get("response")
            error = payload.get("error") or (response.get("error") if isinstance(response, dict) else None)
            error = error if isinstance(error, dict) else {}
            message = str(error.get("message") or payload.get("message") or "").lower()
            capacity = any(phrase in message for phrase in _CAPACITY_PHRASES)
            return capacity, not capacity, False
    return False, False, has_output


def _sanitize_sse_payload(raw: bytes) -> bytes:
    """Preserve provider terminal events and usage, including actual failures."""
    return raw


class _PreOutputProviderFailure(RuntimeError):
    """An upstream failure arrived before any model output was committed."""


async def _iter_sanitized_sse(response: httpx.Response):
    """Relay complete frames unchanged, with comments during upstream silence.

    Pre-output failures are handled by account selection. After committing a
    stream, forward the real outcome rather than fabricating successful output.
    """
    iterator = response.aiter_bytes().__aiter__()
    buffer = bytearray()
    pending = None
    output_started = False
    terminal_seen = False
    prefix = bytearray()
    try:
        while True:
            if pending is None:
                pending = asyncio.create_task(iterator.__anext__())
            done, _ = await asyncio.wait({pending}, timeout=_SSE_KEEPALIVE_SECONDS)
            if not done:
                yield b": proxy keepalive\n\n"
                continue
            task, pending = pending, None
            try:
                buffer.extend(task.result())
            except StopAsyncIteration:
                break
            except httpx.TransportError as exc:
                # A provider can close the chunked response before it emits
                # any model output. Treat that like a pre-output error frame
                # so the account failover loop can keep the client stream
                # alive. Once output has started, replaying another account
                # would duplicate content, so preserve the transport error.
                if not output_started:
                    raise _PreOutputProviderFailure(f"upstream transport: {exc}") from exc
                raise
            while match := re.search(rb"\r?\n\r?\n", buffer):
                end = match.end()
                frame = bytes(buffer[:end])
                del buffer[:end]
                kind, _payload = _sse_event(frame)
                if _is_provider_error_frame(frame) and not output_started:
                    raise _PreOutputProviderFailure(kind or "provider failure")
                if kind in _OUTPUT_EVENT_TYPES:
                    output_started = True
                terminal_seen = kind in {"response.completed", "response.failed", "response.incomplete"}
                if not output_started and not terminal_seen:
                    prefix.extend(frame)
                    if len(prefix) > 1024 * 1024:
                        raise _PreOutputProviderFailure("pre-output metadata limit exceeded")
                    continue
                if prefix:
                    yield bytes(prefix)
                    prefix.clear()
                yield frame
                if terminal_seen:
                    return
        if buffer:
            kind, _payload = _sse_event(bytes(buffer))
            if _is_provider_error_frame(bytes(buffer)) and not output_started:
                raise _PreOutputProviderFailure(kind or "provider failure")
            terminal_seen = kind in {"response.completed", "response.failed", "response.incomplete"}
            if output_started or terminal_seen:
                if prefix:
                    yield bytes(prefix)
                yield bytes(buffer) + b"\n\n"
        if not terminal_seen:
            if not output_started:
                raise _PreOutputProviderFailure("upstream EOF before model output")
            raise httpx.RemoteProtocolError("Upstream stream ended before a terminal response event")
    finally:
        if pending is not None:
            with anyio.CancelScope(shield=True):
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)


async def _prepare_candidate(candidate: httpx.Response):
    """Bound error prefetch without buffering headerless SSE to completion.

    Keep a timed-out read alive for the stream consumer. Missing Content-Type
    is sniffed from the same iterator; JSON is buffered only by JSON callers.
    """
    if candidate.status_code != 200:
        return candidate
    content_type = candidate.headers.get("content-type", "").lower()
    iterator = candidate.aiter_bytes().__aiter__()
    prefix = bytearray()
    deadline = asyncio.get_running_loop().time() + _SSE_PREFETCH_SECONDS
    pending = None
    try:
        while len(prefix) < 64 * 1024:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                break
            pending = asyncio.create_task(iterator.__anext__())
            done, _ = await asyncio.wait({pending}, timeout=remaining)
            if not done:
                break
            task, pending = pending, None
            try:
                prefix.extend(task.result())
            except StopAsyncIteration:
                break
            stripped = prefix.lstrip()
            if "text/event-stream" not in content_type:
                if stripped.startswith((b"event:", b"data:", b":")):
                    content_type = "text/event-stream"
                    candidate.headers["content-type"] = content_type
                elif stripped and not any(mark.startswith(stripped) for mark in (b"event:", b"data:", b":")):
                    # Non-SSE JSON must retain its native wire format.
                    return _PrefetchedResponse(candidate, bytes(prefix), iterator, False)
            if "text/event-stream" in content_type:
                capacity, failure, output = _classify_sse_prefix(bytes(prefix))
                if capacity or failure or output:
                    return _PrefetchedResponse(candidate, bytes(prefix), iterator, capacity, failure)
        return _PrefetchedResponse(candidate, bytes(prefix), iterator, False, pending_read=pending)
    except BaseException:
        with anyio.CancelScope(shield=True):
            if pending is not None:
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
            await candidate.aclose()
        raise


async def _is_empty_upstream_404(candidate: httpx.Response) -> bool:
    """Recognize the account-scoped empty 404 observed from the Codex backend."""
    if candidate.status_code != 404:
        return False
    return not (await candidate.aread()).strip()


def _emit_event(
    request: Request,
    event_type: str,
    *,
    user_id=None,
    api_key_id=None,
    account_id=None,
    fallback_provider_id=None,
    status_code=None,
    message=None,
    metadata=None,
) -> None:
    """Persist a timeline event without allowing observability failures to affect routing."""
    request_id = getattr(request.state, "proxy_event_request_id", None)
    if request_id:
        context = getattr(request.state, "proxy_event_context", {})
        merged_metadata = {**context, **(metadata or {})}
        run_context = getattr(request.state, "codex_run_context", {})
        events.record_event(
            event_type,
            request_id,
            codex_session_id=run_context.get("codex_session_id"),
            codex_thread_id=run_context.get("codex_thread_id"),
            codex_turn_id=run_context.get("codex_turn_id"),
            codex_root_turn_id=run_context.get("codex_root_turn_id"),
            user_id=user_id,
            api_key_id=api_key_id,
            account_id=account_id,
            fallback_provider_id=fallback_provider_id,
            status_code=status_code,
            message=message,
            metadata=merged_metadata,
        )


async def _hold_until_counted(frames, heartbeat: bytes):
    """Keep a stream back until its input count is known, so an over-long request yields no output."""
    held: list[bytes] = []
    sent_at = time.monotonic()
    try:
        async for frame in frames:
            if frame is _DROP_HELD_OUTPUT:
                held.clear()
                continue
            silent = frame.startswith(b":")
            if not silent:
                held.append(frame)
            if silent or time.monotonic() - sent_at >= _SSE_KEEPALIVE_SECONDS:
                yield heartbeat
                sent_at = time.monotonic()
        for frame in held:
            yield frame
    finally:
        await frames.aclose()


def _terminal_failure_frame(request_id: str, accumulator: usage.StreamUsageAccumulator, code: str, message: str) -> bytes:
    response_id = accumulator.response_id or f"resp_proxy_{request_id.removeprefix('req_')}"
    payload = {
        "type": "response.failed",
        "response": {"id": response_id, "status": "failed", "error": {"code": code, "message": message}},
    }
    return ("event: response.failed\ndata: " + json.dumps(payload, separators=(",", ":")) + "\n\n").encode()


def _emit_stream_outcome(request, accumulator, finished, user_id, api_key_id, account_id, fallback_id, status_code, *, pool_exhausted=False):
    terminal = accumulator.terminal_response or {}
    # The client may close immediately after the terminal event; transport
    # EOF is not required once protocol completion has been observed.
    succeeded = terminal.get("status") == "completed" or (
        "response.completed" in accumulator.event_types and not accumulator.event_types.intersection({"response.failed", "response.incomplete"})
    )
    event_type = (
        "response.completed" if succeeded else ("response.failed" if terminal or "error" in accumulator.event_types else "response.interrupted")
    )
    metadata = {"request_outcome": "succeeded" if succeeded else "failed", "pool_exhausted": pool_exhausted}
    _emit_event(
        request,
        event_type,
        user_id=user_id,
        api_key_id=api_key_id,
        account_id=account_id,
        fallback_provider_id=fallback_id,
        status_code=status_code,
        metadata=metadata,
    )


def _upstream_diagnostics(candidate: httpx.Response, *, stream_started: bool = False, terminal_event: str | None = None) -> dict:
    """Return non-sensitive upstream facts for incident correlation."""
    headers = {key.lower(): value for key, value in candidate.headers.items()}
    target = candidate.extensions.get("proxy_egress_target")
    return {
        "upstream_status": candidate.status_code,
        "provider_request_id": headers.get("x-request-id") or headers.get("request-id") or headers.get("anthropic-request-id"),
        "retry_after": headers.get("retry-after") or headers.get("x-ratelimit-reset"),
        "egress_target_id": getattr(target, "id", None),
        "egress_public_ip": getattr(target, "public_ip", None),
        "stream_started": stream_started,
        "stream_terminal_event": terminal_event,
    }


def _record_usage_safe(
    user_id: uuid.UUID,
    api_key_id: Optional[uuid.UUID],
    account_id: Optional[uuid.UUID],
    usage_obj: usage.Usage,
    status_code: Optional[int],
    request_id: Optional[str],
    fallback_provider_id: Optional[uuid.UUID] = None,
    codex_run_context: Optional[Mapping[str, str]] = None,
    duration_ms: Optional[float] = None,
    *,
    stream_first_token_ms: Optional[float] = None,
) -> None:
    try:
        with get_db_cm() as db:
            usage.record_usage(
                db,
                user_id,
                api_key_id,
                account_id,
                usage_obj,
                status_code,
                request_id,
                fallback_provider_id,
                (codex_run_context or {}).get("codex_session_id"),
                (codex_run_context or {}).get("codex_thread_id"),
                (codex_run_context or {}).get("codex_turn_id"),
                (codex_run_context or {}).get("codex_root_turn_id"),
                duration_ms,
                stream_first_token_ms=stream_first_token_ms,
            )
    except Exception:  # noqa: BLE001
        logger.exception("Failed to record proxied token usage")


def _set_archive_metadata(request: Request, **fields: object) -> None:
    """Attach non-sensitive request metadata for request-scoped diagnostics."""
    metadata = getattr(request.state, "archive_metadata", None)
    if isinstance(metadata, dict):
        metadata.update({key: value for key, value in fields.items() if value is not None})


def _request_duration_ms(request: Request) -> Optional[float]:
    started = getattr(request.state, "proxy_started_at", None)
    if not isinstance(started, (int, float)):
        return None
    return round(max(0.0, (time.perf_counter() - started) * 1000.0), 3)


def _extract_codex_run_context(body: object) -> dict[str, str]:
    """Extract native Codex correlation IDs without inspecting prompt content."""
    if not isinstance(body, Mapping):
        return {}
    client_metadata = body.get("client_metadata")
    if not isinstance(client_metadata, Mapping):
        return {}

    def clean(value: object) -> Optional[str]:
        if not isinstance(value, str):
            return None
        value = value.strip()
        return value[:128] if value else None

    result: dict[str, str] = {}
    for source, target in (
        ("session_id", "codex_session_id"),
        ("thread_id", "codex_thread_id"),
        ("turn_id", "codex_turn_id"),
    ):
        value = clean(client_metadata.get(source))
        if value:
            result[target] = value

    turn_metadata = client_metadata.get("x-codex-turn-metadata")
    if isinstance(turn_metadata, str):
        try:
            turn_metadata = json.loads(turn_metadata)
        except (TypeError, ValueError, json.JSONDecodeError):
            turn_metadata = None
    if isinstance(turn_metadata, Mapping):
        root_turn_id = clean(turn_metadata.get("root_turn_id"))
        if root_turn_id:
            result["codex_root_turn_id"] = root_turn_id
        for source, target in (("session_id", "codex_session_id"), ("thread_id", "codex_thread_id"), ("turn_id", "codex_turn_id")):
            value = clean(turn_metadata.get(source))
            if value and target not in result:
                result[target] = value
    return result


def _archive_usage(request: Request, usage_obj: usage.Usage) -> None:
    _set_archive_metadata(
        request,
        usage={
            "model": usage_obj.model,
            "input_tokens": usage_obj.input_tokens,
            "output_tokens": usage_obj.output_tokens,
            "cached_input_tokens": usage_obj.cached_input_tokens,
            "cache_write_tokens": usage_obj.cache_write_tokens,
            "reasoning_level": usage_obj.reasoning_level,
            "request_mode": usage_obj.request_mode,
        },
    )


def _openai_error_response(
    message: str,
    status_code: int,
    *,
    error_type: str,
    param: Optional[str] = None,
    code: Optional[str] = None,
    background: Optional[BackgroundTasks] = None,
) -> Response:
    return Response(
        content=json.dumps(
            {
                "error": {
                    "message": message,
                    "type": error_type,
                    "param": param,
                    "code": code,
                }
            },
            separators=(",", ":"),
        ),
        status_code=status_code,
        media_type="application/json",
        background=background,
    )


def _enforce_client_limits(db: Session, key: ApiKeyDb, user: Optional[UserDb]) -> None:
    now = datetime.now(timezone.utc)
    window_start = now - timedelta(seconds=60)

    user_windows = (
        (
            ("minute", 60, user.rate_limit_per_minute, "user_rate_limit"),
            ("hour", 3600, user.rate_limit_per_hour, "user_hourly_rate_limit"),
            ("day", 86400, user.rate_limit_per_day, "user_daily_rate_limit"),
        )
        if user is not None
        else ()
    )
    if any(limit and limit > 0 for _, _, limit, _ in user_windows):
        db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"), {"lock_key": f"user-rate:{user.id}"})
        for label, seconds, limit, event_type in user_windows:
            if not limit or limit <= 0:
                continue
            recent = db.query(ProxyEventDb).filter(
                ProxyEventDb.user_id == user.id,
                ProxyEventDb.event_type == "request.reserved",
                ProxyEventDb.created_at >= now - timedelta(seconds=seconds),
            )
            count = recent.count()
            if count >= limit:
                first_expiring = recent.order_by(ProxyEventDb.created_at.asc()).offset(count - limit).first()
                remaining = (first_expiring.created_at + timedelta(seconds=seconds) - now).total_seconds() if first_expiring else seconds
                retry_after = max(1, ceil(remaining))
                notifications.enqueue_client_limit(
                    db,
                    event_type,
                    user_name=user.name,
                    limit=limit,
                    dedupe_key=f"{user.id}:{label}",
                    dashboard_url=settings.FRONTEND_ORIGIN,
                )
                db.commit()
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail=f"User {label} rate limit exceeded; slow down.",
                    headers={"Retry-After": str(retry_after)},
                )
    if user is not None and user.monthly_token_budget and user.monthly_token_budget > 0:
        if usage.monthly_token_usage(db, user.id) >= user.monthly_token_budget:
            notifications.enqueue_client_limit(
                db,
                "user_monthly_budget",
                user_name=user.name,
                limit=user.monthly_token_budget,
                dedupe_key=f"{user.id}:{now:%Y-%m}",
                dashboard_url=settings.FRONTEND_ORIGIN,
            )
            db.commit()
            raise HTTPException(status_code=403, detail="User monthly token budget exhausted.")
    if user is not None and user.lifetime_token_budget and user.lifetime_token_budget > 0:
        if usage.total_token_usage(db, user.id) >= user.lifetime_token_budget:
            raise HTTPException(status_code=403, detail="User lifetime token budget exhausted.")
    if user is not None and user.monthly_spend_budget_usd and user.monthly_spend_budget_usd > 0:
        if usage.spend_usage(db, user_id=user.id, month_to_date=True) >= user.monthly_spend_budget_usd:
            raise HTTPException(status_code=403, detail="User monthly spend budget exhausted.")
    if user is not None and user.lifetime_spend_budget_usd and user.lifetime_spend_budget_usd > 0:
        if usage.spend_usage(db, user_id=user.id) >= user.lifetime_spend_budget_usd:
            raise HTTPException(status_code=403, detail="User lifetime spend budget exhausted.")

    rate_limit = key.rate_limit_per_minute if key.rate_limit_per_minute is not None else settings.DEFAULT_KEY_RATE_LIMIT_PER_MINUTE
    if rate_limit and rate_limit > 0:
        db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"), {"lock_key": f"key-rate:{key.id}"})
        count = (
            db.query(ProxyEventDb)
            .filter(
                ProxyEventDb.api_key_id == key.id,
                ProxyEventDb.event_type == "request.reserved",
                ProxyEventDb.created_at >= window_start,
            )
            .count()
        )
        if count >= rate_limit:
            notifications.enqueue_client_limit(
                db,
                "api_key_rate_limit",
                user_name=user.name if user is not None else "Unknown user",
                key_label=key.label,
                key_prefix=key.key_prefix,
                limit=rate_limit,
                dedupe_key=str(key.id),
                dashboard_url=settings.FRONTEND_ORIGIN,
            )
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="API key rate limit exceeded; slow down.",
                headers={"Retry-After": "60"},
            )

    # Reserve this request in the same transaction as the advisory locks. A
    # second concurrent request therefore observes the reservation instead of
    # racing against a usage row that is only written after streaming ends.
    db.add(
        ProxyEventDb(
            id=uuid.uuid4(),
            request_id=f"reservation_{uuid.uuid4().hex}",
            user_id=user.id if user is not None else None,
            api_key_id=key.id,
            event_type="request.reserved",
            metadata_json=json.dumps({"scope": "client_rate_limit"}, separators=(",", ":")),
        )
    )
    db.flush()
    if key.monthly_token_budget and key.monthly_token_budget > 0:
        if usage.monthly_token_usage_for_key(db, key.id) >= key.monthly_token_budget:
            notifications.enqueue_client_limit(
                db,
                "api_key_monthly_budget",
                user_name=user.name if user is not None else "Unknown user",
                key_label=key.label,
                key_prefix=key.key_prefix,
                limit=key.monthly_token_budget,
                dedupe_key=f"{key.id}:{now:%Y-%m}",
                dashboard_url=settings.FRONTEND_ORIGIN,
            )
            db.commit()
            raise HTTPException(status_code=403, detail="API key monthly token budget exhausted.")


def _enforce_request_policy(
    user: UserDb,
    request_mode: request_policy.RequestMode,
    reasoning_level: Optional[str],
    model: object,
) -> None:
    _enforce_model_policy(user, model)
    model_id = model.strip().lower() if isinstance(model, str) else ""
    allowed_modes = request_policy.decode_choices(
        user.allowed_request_modes_json,
        request_policy.ALL_REQUEST_MODES,
    )
    if request_mode not in allowed_modes:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"{request_mode.capitalize()} request mode is not allowed for this user.",
        )
    model_modes = json.loads(user.model_request_modes_json or "{}")
    if model_id in model_modes and request_mode not in model_modes[model_id]:
        raise HTTPException(status_code=403, detail=f"{request_mode.capitalize()} request mode is not allowed for model '{model_id}'.")

    allowed_levels = request_policy.decode_choices(
        user.allowed_reasoning_levels_json,
        request_policy.ALL_REASONING_LEVELS,
    )
    if reasoning_level is None:
        if set(allowed_levels) != set(request_policy.ALL_REASONING_LEVELS):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=("This user has restricted thinking levels; the request must explicitly set reasoning.effort to an allowed value."),
            )
    elif reasoning_level not in allowed_levels:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Thinking level '{reasoning_level}' is not allowed for this user.",
        )
    model_levels = json.loads(user.model_reasoning_levels_json or "{}")
    if model_id in model_levels:
        if reasoning_level is None or reasoning_level not in model_levels[model_id]:
            raise HTTPException(status_code=403, detail=f"Thinking level is not allowed for model '{model_id}'.")


def _is_compaction(request: Request, upstream_path: str, run_context: Mapping[str, str], body: bytes) -> bool:
    """Whether this request only summarises history so the client can continue."""
    if upstream_path == "/responses/compact":
        return True
    metadata = request.headers.get("x-codex-turn-metadata")
    try:
        client_metadata = json.loads(body).get("client_metadata")
        if isinstance(client_metadata, Mapping):
            metadata = client_metadata.get("x-codex-turn-metadata") or metadata
        return json.loads(metadata).get("request_kind") == "compaction"
    except (AttributeError, TypeError, ValueError):
        return False


def _input_limit_message(limit: int, used: int) -> str:
    return (
        f"This model's maximum context length is {limit} tokens for this user, but the request used {used} input tokens. "
        "Reduce the length of the input (context_length_exceeded)."
    )


def _reject_over_limit(request: Request, key: ApiKeyDb, limit: int, used: int, account_id, fallback_id) -> str:
    """Record that an answered request is being failed for its size, and say why."""
    message = _input_limit_message(limit, used)
    _emit_event(
        request,
        "request.rejected",
        user_id=key.user_id,
        api_key_id=key.id,
        account_id=account_id,
        fallback_provider_id=fallback_id,
        status_code=status.HTTP_400_BAD_REQUEST,
        message=message,
        metadata={"max_input_tokens": limit, "input_tokens": used},
    )
    return message


def _enforce_model_policy(user: UserDb, model: object) -> None:
    """Apply the per-user model allowlist to every model-aware proxy operation."""
    allowed_models = request_policy.decode_models(user.allowed_models_json)
    if not isinstance(model, str) or not model.strip():
        if allowed_models is None and model is None:
            return
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This user has restricted models; the request must explicitly set an allowed model.",
        )
    normalized_model = model.strip().lower()
    configured = set(configured_model_ids())
    if normalized_model not in configured:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Unknown or disabled model '{model}'.")
    effective_model = _override_model(user, model)
    if not isinstance(effective_model, str) or effective_model.strip().lower() not in configured:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Invalid model redirect for '{model}'.")
    if allowed_models is not None and normalized_model not in allowed_models:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Model '{model}' is not allowed for this user.",
        )


def _override_model(user: UserDb, model: object) -> object:
    """Resolve a user-scoped requested model alias to its upstream model ID."""
    if not isinstance(model, str) or not model.strip():
        return model
    overrides = request_policy.decode_model_overrides(user.model_overrides_json)
    return overrides.get(model.strip().lower(), model)


def _restore_requested_model_in_error(
    raw: bytes,
    status_code: int,
    requested_model: object,
    effective_model: object,
) -> bytes:
    """Keep a per-user upstream override private in client-visible errors."""
    if status_code < 400 or not isinstance(requested_model, str) or not isinstance(effective_model, str):
        return raw
    if not requested_model or requested_model == effective_model:
        return raw
    return re.sub(
        re.escape(effective_model).encode(),
        lambda _match: requested_model.encode(),
        raw,
        flags=re.IGNORECASE,
    )


def _rewrite_client_model_fields(payload: object, requested_model: object) -> None:
    """Make successful client-visible model fields match the user's request.

    Usage capture happens before this rewrite, so internal accounting retains
    the provider-reported model while API clients see their requested alias.
    """
    if not isinstance(requested_model, str) or not requested_model.strip():
        return
    if not isinstance(payload, dict):
        return

    if isinstance(payload.get("model"), str):
        payload["model"] = requested_model
    for envelope in ("response", "message"):
        nested = payload.get(envelope)
        if isinstance(nested, dict) and isinstance(nested.get("model"), str):
            nested["model"] = requested_model


def _restore_requested_model_in_success_json(raw: bytes, status_code: int, requested_model: object) -> bytes:
    if status_code >= 400 or not isinstance(requested_model, str) or not requested_model.strip():
        return raw
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
        return raw
    if not isinstance(payload, dict):
        return raw
    _rewrite_client_model_fields(payload, requested_model)
    return json.dumps(payload, separators=(",", ":")).encode()


def _restore_requested_model_in_sse_frame(frame: bytes, requested_model: object) -> bytes:
    if not isinstance(requested_model, str) or not requested_model.strip():
        return frame
    output = bytearray()
    for line in frame.splitlines(keepends=True):
        if not line.startswith(b"data:"):
            output.extend(line)
            continue
        content = line.rstrip(b"\r\n")
        newline = line[len(content) :]
        payload = content[len(b"data:") :].strip()
        if not payload or payload == b"[DONE]":
            output.extend(line)
            continue
        try:
            value = json.loads(payload)
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
            output.extend(line)
            continue
        _rewrite_client_model_fields(value, requested_model)
        output.extend(b"data: " + json.dumps(value, separators=(",", ":")).encode() + newline)
    return bytes(output)


async def _send_candidate(
    connection: egress.EgressConnection,
    request: Request,
    body: bytes,
    upstream_url: str,
    access_token: str,
    account,
) -> httpx.Response:
    lease = account_limiter.try_acquire(
        account.id,
        settings.concurrency_limit_for(getattr(request.state, "proxy_model", None), getattr(account, "tier", None)),
        getattr(request.state, "user_priority", 1),
    )
    headers = _upstream_headers(request.headers, access_token, account)
    upstream_request = connection.client.build_request(
        request.method,
        upstream_url,
        headers=headers,
        content=body,
    )
    try:
        candidate = await _prepare_candidate(await connection.client.send(upstream_request, stream=True))
    except BaseException:
        with anyio.CancelScope(shield=True):
            try:
                lease.release()
            finally:
                await connection.aclose()
        raise
    original_aclose = candidate.aclose

    async def close_with_lease():
        with anyio.CancelScope(shield=True):
            try:
                await original_aclose()
            finally:
                try:
                    lease.release()
                finally:
                    await connection.aclose()

    candidate.aclose = close_with_lease
    candidate.extensions["proxy_egress_target"] = connection.target
    return candidate


def _fallback_headers(incoming: Mapping[str, str], provider: OpenAIFallbackDb) -> Dict[str, str]:
    headers = {key: value for key, value in incoming.items() if key.lower() not in _STRIP_REQUEST_HEADERS}
    return provider_types.request_headers(provider.provider_type, headers, openai_fallbacks.api_key(provider))


def _billed(usage_obj: usage.Usage, response: httpx.Response) -> usage.Usage:
    """Price and report a renamed model under the client's name, so spend caps still see it."""
    model = response.extensions.get("proxy_billing_model")
    if model:
        usage_obj.model = model
    return usage_obj


async def _send_fallback_candidate(
    connection: egress.EgressConnection,
    request: Request,
    body: bytes,
    upstream_path: str,
    provider: OpenAIFallbackDb,
) -> httpx.Response:
    lease = account_limiter.try_acquire(
        provider.id,
        settings.FALLBACK_MAX_CONCURRENT_REQUESTS,
        getattr(request.state, "user_priority", 1),
    )
    url = openai_fallbacks.endpoint(provider, upstream_path)
    if request.url.query:
        url = f"{url}?{request.url.query}"
    content, billing_model = provider_types.adapt_body(
        provider.provider_type, body, openai_fallbacks.model_map(provider), inline_instructions=upstream_path == "/responses"
    )
    headers = _fallback_headers(request.headers, provider)

    async def send(payload: bytes) -> httpx.Response:
        upstream_request = connection.client.build_request(request.method, url, headers=headers, content=payload)
        return await _prepare_candidate(await connection.client.send(upstream_request, stream=True))

    try:
        candidate = await send(content)
        if candidate.status_code == 400:
            error = (await candidate.aread()).decode(errors="replace")
            retry = provider_types.without_foreign_reasoning(content, error)
            if retry is not None:
                await candidate.aclose()
                candidate = await send(retry)
    except BaseException:
        with anyio.CancelScope(shield=True):
            try:
                lease.release()
            finally:
                await connection.aclose()
        raise
    original_aclose = candidate.aclose

    async def close_with_lease():
        with anyio.CancelScope(shield=True):
            try:
                await original_aclose()
            finally:
                try:
                    lease.release()
                finally:
                    await connection.aclose()

    candidate.aclose = close_with_lease
    candidate.extensions["proxy_egress_target"] = connection.target
    candidate.extensions["proxy_billing_model"] = billing_model
    return candidate


async def _send_account_candidate(
    db: Session,
    connection_request: Request,
    body: bytes,
    upstream_url: str,
    account,
    *,
    force_refresh: bool = False,
) -> httpx.Response:
    """Open one account request through that account's configured egress target."""
    connection = egress.get_pool().acquire(
        account.egress_target_id,
        priority=getattr(connection_request.state, "user_priority", 1),
    )
    try:
        access_token = rotation.ensure_fresh_token(
            db,
            account,
            force_refresh=force_refresh,
            egress_target=connection.target,
        )
        db.commit()
        return await _send_candidate(
            connection,
            connection_request,
            body,
            upstream_url,
            access_token,
            account,
        )
    except Exception:
        await connection.aclose()
        raise


async def _send_fallback_with_egress(
    connection_request: Request,
    body: bytes,
    upstream_path: str,
    provider: OpenAIFallbackDb,
) -> httpx.Response:
    """Send a pay-as-you-go fallback through its configured target."""
    connection = egress.get_pool().acquire(
        provider.egress_target_id,
        priority=getattr(connection_request.state, "user_priority", 1),
        grant_host=openai_fallbacks.host(provider),
    )
    try:
        return await _send_fallback_candidate(
            connection,
            connection_request,
            body,
            upstream_path,
            provider,
        )
    except Exception:
        await connection.aclose()
        raise


def _fallback_retry_after(response: httpx.Response, default: int = 60) -> int:
    raw = response.headers.get("retry-after")
    try:
        return max(1, int(float(raw))) if raw is not None else default
    except (TypeError, ValueError):
        return default


@router.get("/models")
async def proxy_models(
    request: Request,
    key: ApiKeyDb = Depends(security.authenticate_user),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    """Return the fixed supported catalog without probing pooled accounts.

    This endpoint is called frequently by Codex clients. It previously walked
    every account and fetched its provider catalog synchronously, turning a
    harmless discovery request into 5-8 seconds of upstream work. Model
    discovery is now a local, deterministic operation; quota/catalog refreshes
    remain separate administrative/background concerns.
    """
    from app.model_catalog import codex_catalog

    user = db.query(UserDb).filter(UserDb.id == key.user_id).first()
    if user is None:
        raise HTTPException(status_code=401, detail="API key owner no longer exists")
    request.state.user_priority = user.priority

    _, client_supplied_version = _model_catalog_url(request)
    catalog = _filter_model_catalog(
        codex_catalog(max_input_tokens=user.max_input_tokens),
        request_policy.decode_models(user.allowed_models_json),
    )
    response_body = catalog if client_supplied_version else _openai_model_catalog(catalog)
    return Response(
        content=json.dumps(response_body, separators=(",", ":")).encode(),
        status_code=200,
        media_type="application/json",
    )


@router.post(_SEARCH_PATH)
async def proxy_search(
    request: Request,
    background_tasks: BackgroundTasks,
    key: ApiKeyDb = Depends(security.authenticate_user),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> Response:
    """Relay Codex's standalone web-search JSON protocol through the account pool."""
    request.state.proxy_event_request_id = request_context.get_request_context().get("request_id") or f"req_{uuid.uuid4().hex}"
    request.state.proxy_started_at = time.perf_counter()
    body = await request.body()
    try:
        parsed_request = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return _openai_error_response(
            "The request body must be valid JSON.",
            status.HTTP_400_BAD_REQUEST,
            error_type="invalid_request_error",
            code="invalid_json",
        )
    if not isinstance(parsed_request, dict):
        return _openai_error_response(
            "The request body must be a JSON object.",
            status.HTTP_400_BAD_REQUEST,
            error_type="invalid_request_error",
            code="invalid_request_body",
        )

    user = db.query(UserDb).filter(UserDb.id == key.user_id).first()
    if user is None:
        raise HTTPException(status_code=401, detail="API key owner no longer exists")
    request.state.user_priority = user.priority
    _set_archive_metadata(
        request,
        user_id=user.id,
        api_key_id=key.id,
        operation="search",
        client_protocol="codex_search",
    )
    _enforce_client_limits(db, key, user)

    requested_model = parsed_request.get("model")
    request_model = _override_model(user, requested_model)
    _enforce_model_policy(user, requested_model)
    if request_model != requested_model:
        parsed_request["model"] = request_model
        body = json.dumps(parsed_request, separators=(",", ":")).encode()

    run_metadata = {
        "session_id": parsed_request.get("id"),
        "x-codex-turn-metadata": request.headers.get("x-codex-turn-metadata"),
    }
    codex_run_context = _extract_codex_run_context({"client_metadata": run_metadata})
    request.state.codex_run_context = codex_run_context
    request.state.proxy_model = request_model
    request.state.proxy_event_context = {
        "model": request_model,
        "requested_model": requested_model,
        "user_priority": user.priority,
        "operation": "web_search",
        **codex_run_context,
    }
    _emit_event(
        request,
        "request.received",
        user_id=user.id,
        api_key_id=key.id,
        metadata={"path": request.url.path, "method": request.method},
    )
    _set_archive_metadata(
        request,
        requested_model=requested_model,
        upstream_model=request_model,
    )

    upstream_url = _upstream_url(request, _SEARCH_PATH)
    _recover_exhausted_accounts_with_cached_credits(db, model=str(request_model) if request_model else None)
    excluded: Set[uuid.UUID] = set()
    max_attempts = db.query(AccountDb).count()
    pool_wait_deadline = asyncio.get_running_loop().time() + max(0, settings.POOL_WAIT_TIMEOUT_SECONDS)
    pool_wait_slots = (
        max(
            0,
            int(settings.POOL_WAIT_TIMEOUT_SECONDS / max(settings.POOL_WAIT_POLL_INTERVAL_SECONDS, 0.1)),
        )
        + 1
    )
    model_rejected = False

    for _ in range(max_attempts + pool_wait_slots):
        account = rotation.select_account(
            db,
            user,
            excluded,
            model=str(request_model) if request_model else None,
        )
        if account is None:
            recovered_id = _recover_exhausted_accounts_with_cached_credits(db, model=str(request_model) if request_model else None)
            if recovered_id is not None:
                excluded.discard(recovered_id)
                account = rotation.select_account(db, user, excluded, model=str(request_model) if request_model else None)
        if account is None:
            now_monotonic = asyncio.get_running_loop().time()
            recoverable = (
                db.query(AccountDb)
                .filter(
                    AccountDb.status != AccountStatus.DISABLED,
                    AccountDb.provider_health != ProviderHealth.REAUTH_REQUIRED,
                )
                .count()
                > 0
            )
            if not recoverable or now_monotonic >= pool_wait_deadline:
                break
            await asyncio.sleep(
                min(
                    settings.POOL_WAIT_POLL_INTERVAL_SECONDS,
                    pool_wait_deadline - now_monotonic,
                )
            )
            db.expire_all()
            excluded.clear()
            continue
        if not account.chatgpt_account_id:
            excluded.add(account.id)
            continue

        _emit_event(
            request,
            "account.attempt",
            user_id=user.id,
            api_key_id=key.id,
            account_id=account.id,
            metadata={"priority": account.priority},
        )
        try:
            candidate = await _send_account_candidate(
                db,
                request,
                body,
                upstream_url,
                account,
            )
            if candidate.status_code == 401:
                is_internal = await _is_upstream_internal_auth_failure(candidate)
                await candidate.aclose()
                if is_internal:
                    logger.warning(
                        "Pooled account %s received upstream-internal 401 on search; treating as transient",
                        account.label,
                    )
                    transient_seconds = max(1, min(settings.TRANSIENT_UPSTREAM_COOLDOWN_SECONDS, account.cooldown_seconds))
                    rotation.mark_cooldown(db, account, transient_seconds)
                    _emit_event(
                        request,
                        "account.transient_error",
                        user_id=user.id,
                        api_key_id=key.id,
                        account_id=account.id,
                        status_code=401,
                        message="Upstream-internal 401 on search: Codex gateway accepted the token but its backend key was rejected",
                        metadata={"failure_class": "upstream_internal_auth"},
                    )
                    db.commit()
                    excluded.add(account.id)
                    continue
                candidate = await _send_account_candidate(
                    db,
                    request,
                    body,
                    upstream_url,
                    account,
                    force_refresh=True,
                )
                if candidate.status_code == 401:
                    is_internal_retry = await _is_upstream_internal_auth_failure(candidate)
                    await candidate.aclose()
                    if is_internal_retry:
                        logger.warning(
                            "Pooled account %s received upstream-internal 401 on search after force-refresh; treating as transient",
                            account.label,
                        )
                        transient_seconds = max(1, min(settings.TRANSIENT_UPSTREAM_COOLDOWN_SECONDS, account.cooldown_seconds))
                        rotation.mark_cooldown(db, account, transient_seconds)
                        _emit_event(
                            request,
                            "account.transient_error",
                            user_id=user.id,
                            api_key_id=key.id,
                            account_id=account.id,
                            status_code=401,
                            message="Upstream-internal 401 on search after force-refresh; treating as transient",
                            metadata={"failure_class": "upstream_internal_auth"},
                        )
                        db.commit()
                        excluded.add(account.id)
                        continue
                    provider_health.persist_failure(
                        db,
                        account.id,
                        provider_health.reauthentication_error(),
                    )
                    excluded.add(account.id)
                    continue
        except (account_limiter.AccountBusy, egress.EgressUnavailable) as exc:
            _emit_event(
                request,
                "account.busy",
                user_id=user.id,
                api_key_id=key.id,
                account_id=account.id,
                message=str(exc),
            )
            excluded.add(account.id)
            continue
        except Exception:  # noqa: BLE001
            logger.exception(
                "Pooled account %s failed before receiving a search response",
                account.label,
            )
            _emit_event(
                request,
                "account.error",
                user_id=user.id,
                api_key_id=key.id,
                account_id=account.id,
                message="Search request failed before an upstream response",
            )
            excluded.add(account.id)
            continue

        if await _is_capacity_unavailable(candidate):
            diagnostics = _upstream_diagnostics(candidate)
            await candidate.aclose()
            rotation.mark_cooldown(db, account, account.cooldown_seconds)
            _emit_event(
                request,
                "account.capacity",
                user_id=user.id,
                api_key_id=key.id,
                account_id=account.id,
                status_code=candidate.status_code,
                message="Provider reported search capacity exhaustion",
                metadata={**diagnostics, "failure_class": "model_capacity"},
            )
            _emit_event(
                request,
                "account.cooldown",
                user_id=user.id,
                api_key_id=key.id,
                account_id=account.id,
                message=f"Cooling down for {account.cooldown_seconds}s",
            )
            db.commit()
            excluded.add(account.id)
            model_rejected = bool(request_model) or model_rejected
            continue

        if candidate.extensions.get("proxy_pre_output_failure", False) or candidate.status_code >= 500:
            diagnostics = _upstream_diagnostics(candidate)
            await candidate.aclose()
            transient_seconds = max(
                1,
                min(
                    settings.TRANSIENT_UPSTREAM_COOLDOWN_SECONDS,
                    account.cooldown_seconds,
                ),
            )
            rotation.mark_cooldown(db, account, transient_seconds)
            _emit_event(
                request,
                "account.transient_error",
                user_id=user.id,
                api_key_id=key.id,
                account_id=account.id,
                status_code=candidate.status_code,
                message="Provider returned a retryable search failure.",
                metadata={**diagnostics, "failure_class": "transient_upstream"},
            )
            db.commit()
            excluded.add(account.id)
            continue

        rate_limit_body = await candidate.aread() if candidate.status_code == 429 else b""
        reached_type = rotation.update_quota_from_headers(account, candidate.headers)
        body_reached_type, body_reset_at = rotation.apply_rate_limit_body(
            account,
            rate_limit_body,
        )
        reached_type = body_reached_type or reached_type
        quota_failure = candidate.status_code == 429 or reached_type in rotation.HARD_LIMIT_REACHED_TYPES
        if account.auto_limit_reset_enabled and (account.weekly_used_pct or 0) >= 1.0:
            recovered_id = _recover_exhausted_accounts_with_cached_credits(db, model=str(request_model) if request_model else None)
            redeemed = recovered_id == account.id
            if redeemed and quota_failure:
                await candidate.aclose()
                candidate = await _send_account_candidate(
                    db,
                    request,
                    body,
                    upstream_url,
                    account,
                )
                reached_type = rotation.update_quota_from_headers(
                    account,
                    candidate.headers,
                )

        provider_health.mark_response(account, candidate)
        hard_limit = candidate.status_code == 429 or reached_type in rotation.HARD_LIMIT_REACHED_TYPES
        if hard_limit:
            notifications.enqueue_account_hard_limit(
                db,
                account,
                settings.FRONTEND_ORIGIN,
            )
        else:
            notifications.enqueue_account_threshold(
                db,
                account,
                settings.FRONTEND_ORIGIN,
            )
        db.commit()

        if hard_limit:
            retry_after = rotation.parse_retry_after(
                candidate.headers,
                account.cooldown_seconds,
            )
            if body_reset_at is not None:
                retry_after = max(
                    1,
                    int((body_reset_at - datetime.now(timezone.utc)).total_seconds()),
                )
            diagnostics = _upstream_diagnostics(candidate)
            await candidate.aclose()
            rotation.mark_cooldown(db, account, retry_after)
            _emit_event(
                request,
                "account.rate_limited",
                user_id=user.id,
                api_key_id=key.id,
                account_id=account.id,
                status_code=429,
                message=f"Cooling down for {retry_after}s",
                metadata={
                    **diagnostics,
                    "failure_class": "account_quota",
                    "provider_reset_at": body_reset_at,
                },
            )
            db.commit()
            excluded.add(account.id)
            continue

        if request_model and await _is_model_unavailable(candidate):
            await candidate.aclose()
            excluded.add(account.id)
            model_rejected = True
            continue
        if await _is_empty_upstream_404(candidate):
            failed_account_id = account.id
            retry_after = rotation.parse_retry_after(
                candidate.headers,
                account.cooldown_seconds,
            )
            await candidate.aclose()
            provider_health.persist_failure(
                db,
                failed_account_id,
                RuntimeError("Upstream returned an empty search 404 response"),
                context="upstream_search_empty_404",
            )
            failed_account = db.get(AccountDb, failed_account_id)
            if failed_account is not None:
                rotation.mark_cooldown(db, failed_account, retry_after)
            db.commit()
            excluded.add(failed_account_id)
            continue

        response_headers = _pool_quota_response_headers(
            db,
            {header: value for header, value in candidate.headers.items() if header.lower() not in _STRIP_RESPONSE_HEADERS},
        )
        content_type = candidate.headers.get("content-type", "application/json").split(";", 1)[0].strip()
        response_headers = {header: value for header, value in response_headers.items() if header.lower() != "content-type"}
        raw = await candidate.aread()
        response_status = candidate.status_code
        upstream_request_id = candidate.headers.get("x-request-id") or candidate.headers.get("request-id")
        await candidate.aclose()
        raw = _restore_requested_model_in_error(
            raw,
            response_status,
            requested_model,
            request_model,
        )
        raw = _restore_requested_model_in_success_json(raw, response_status, requested_model)
        _emit_event(
            request,
            "account.response_received",
            user_id=user.id,
            api_key_id=key.id,
            account_id=account.id,
            status_code=response_status,
        )
        _emit_event(
            request,
            "response.returned",
            user_id=user.id,
            api_key_id=key.id,
            account_id=account.id,
            status_code=response_status,
            metadata={"upstream_request_id": upstream_request_id},
        )
        if response_status < 400:
            background_tasks.add_task(warmup.warm_pool_if_needed)
        return Response(
            content=raw,
            status_code=response_status,
            headers=response_headers,
            media_type=content_type,
            background=background_tasks,
        )

    _emit_event(
        request,
        "request.exhausted",
        user_id=user.id,
        api_key_id=key.id,
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        message="No subscription account could serve the web-search request",
    )
    notifications.enqueue_capacity_exhausted(
        db, settings.FRONTEND_ORIGIN, model=str(request_model) if request_model else None, request_id=request.state.proxy_event_request_id
    )
    known_model = bool(request_model) and any(
        rotation.supports_model(account, str(request_model)) is True
        for account in db.query(AccountDb).filter(AccountDb.status != AccountStatus.DISABLED).all()
    )
    if request_model and (model_rejected or known_model):
        client_model = requested_model if isinstance(requested_model, str) else request_model
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(f"Model '{client_model}' is temporarily unavailable for web search across the pooled accounts."),
            headers={"Retry-After": "30"},
        )
    db.commit()
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail=("All pooled Codex accounts are exhausted, unavailable, or rate-limited for web search."),
        headers={"Retry-After": "30"},
    )


@router.post("/responses")
@router.post("/responses/compact")
@router.post("/chat/completions")
async def proxy_responses(
    request: Request,
    background_tasks: BackgroundTasks,
    key: ApiKeyDb = Depends(security.authenticate_user),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
):
    """Relay Responses or translate Chat Completions through a pooled ChatGPT account."""
    # Keep one stable ID across every account attempt. Middleware's ID is also
    # returned to the client, but this local fallback keeps events correlated
    # in tests and deployments where archive middleware is disabled.
    request.state.proxy_event_request_id = request_context.get_request_context().get("request_id") or f"req_{uuid.uuid4().hex}"
    request.state.proxy_started_at = time.perf_counter()
    client_prefix = f"{config.API_PREFIX}/v1"
    requested_path = request.url.path.removeprefix(client_prefix)
    is_chat_completion = requested_path == "/chat/completions"
    upstream_path = "/responses" if is_chat_completion else requested_path
    operation = _RESPONSE_OPERATIONS.get(upstream_path)
    if operation is None:
        raise HTTPException(status_code=404, detail="Unsupported proxy path")

    # Streaming finalizers can run after the request-scoped ORM session has
    # committed or closed.  Capture scalar identifiers now so disconnect
    body = await request.body()
    fallback_body = body
    upstream_url = _upstream_url(request, upstream_path)
    user = db.query(UserDb).filter(UserDb.id == key.user_id).first()
    if user is None:
        raise HTTPException(status_code=401, detail="API key owner no longer exists")
    request.state.user_priority = user.priority
    _set_archive_metadata(
        request,
        user_id=user.id,
        api_key_id=key.id,
        operation=operation,
        client_protocol="chat_completions" if is_chat_completion else "responses",
    )
    _enforce_client_limits(db, key, user)

    request_model = None
    requested_model = None
    request_reasoning = None
    request_mode: request_policy.RequestMode = "standard"
    convert_stream_to_response = False
    client_requested_stream = False
    chat_metadata: Optional[chat_completions.ChatRequestMetadata] = None
    codex_run_context: dict[str, str] = {}
    try:
        parsed_request = json.loads(body)
        if is_chat_completion:
            try:
                parsed_request, chat_metadata = chat_completions.request_to_responses(parsed_request)
            except chat_completions.ChatCompletionTranslationError as exc:
                return _openai_error_response(
                    exc.message,
                    status.HTTP_400_BAD_REQUEST,
                    error_type="invalid_request_error",
                    param=exc.param,
                    code=exc.code,
                )
            client_requested_stream = chat_metadata.stream
            convert_stream_to_response = not chat_metadata.stream
        if isinstance(parsed_request, dict):
            codex_run_context = _extract_codex_run_context(parsed_request)
            request_changed = is_chat_completion
            requested_model = parsed_request.get("model")
            request_model = _override_model(user, requested_model)
            if request_model != requested_model:
                parsed_request["model"] = request_model
                request_changed = True
            if operation == "create":
                request_reasoning = usage.reasoning_level_from_request(parsed_request)
                if request_reasoning is None:
                    default_effort = "medium" if str(request_model).lower() in {"gpt-6.2-astra", "gpt-6.2-sol", "gpt-6.3-astra"} else "none"
                    reasoning = parsed_request.get("reasoning")
                    if reasoning is None:
                        parsed_request["reasoning"] = {"effort": default_effort}
                        request_reasoning = default_effort
                        request_changed = True
                    elif isinstance(reasoning, Mapping):
                        parsed_request["reasoning"] = {**reasoning, "effort": default_effort}
                        request_reasoning = default_effort
                        request_changed = True
                request_mode = request_policy.request_mode_from_request(parsed_request)
                # ChatGPT subscription inference never supports server-side response
                # storage, while OpenAI-compatible SDKs commonly omit this field.
                if "store" not in parsed_request:
                    parsed_request["store"] = False
                    request_changed = True
                stream_value = parsed_request.get("stream")
                if not is_chat_completion:
                    client_requested_stream = stream_value is True
                if "stream" not in parsed_request or stream_value is False:
                    parsed_request["stream"] = True
                    request_changed = True
                    convert_stream_to_response = True
                # Preserve a public Responses-compatible body before applying
                # ChatGPT-subscription-only compatibility transformations.
                fallback_body = json.dumps(parsed_request, separators=(",", ":")).encode()
                # The public Responses API accepts this client-side bound, but the
                # ChatGPT Codex backend rejects the field instead of ignoring it.
                if "max_output_tokens" in parsed_request:
                    parsed_request.pop("max_output_tokens")
                    request_changed = True
                # The public Responses API accepts a plain string, while the Codex
                # subscription backend requires the equivalent message-list form.
                if isinstance(parsed_request.get("input"), str):
                    parsed_request["input"] = [
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "input_text",
                                    "text": parsed_request["input"],
                                }
                            ],
                        }
                    ]
                    request_changed = True
            if request_changed:
                body = json.dumps(parsed_request, separators=(",", ":")).encode()
                if operation != "create":
                    fallback_body = body
    except (json.JSONDecodeError, UnicodeDecodeError):
        if is_chat_completion:
            return _openai_error_response(
                "The request body must be valid JSON.",
                status.HTTP_400_BAD_REQUEST,
                error_type="invalid_request_error",
                code="invalid_json",
            )

    if operation == "create":
        _enforce_request_policy(user, request_mode, request_reasoning, requested_model)
    else:
        _enforce_model_policy(user, requested_model)
    request.state.proxy_event_context = {
        "model": request_model,
        "requested_model": requested_model,
        "thinking_level": request_reasoning,
        "user_priority": user.priority,
        **codex_run_context,
    }
    request.state.codex_run_context = codex_run_context
    request.state.proxy_model = request_model
    _emit_event(request, "request.received", user_id=user.id, api_key_id=key.id, metadata={"path": request.url.path, "method": request.method})
    _set_archive_metadata(
        request,
        requested_model=requested_model,
        upstream_model=request_model,
        reasoning_level=request_reasoning,
        request_mode=request_mode,
    )
    input_limit = user.max_input_tokens
    # Codex retries an over-long compaction after dropping a single history item,
    # every retry billed in full. A compaction is what brings the session back
    # under the limit, so it is let through.
    if not is_chat_completion and _is_compaction(request, upstream_path, codex_run_context, body):
        input_limit = None

    # Exhausted accounts are excluded by normal selection. Recover one only
    # when no remaining account can serve this model.
    _recover_exhausted_accounts_with_cached_credits(db, model=str(request_model) if request_model else None)

    excluded: Set[uuid.UUID] = set()
    response: Optional[httpx.Response] = None
    chosen_id: Optional[uuid.UUID] = None
    chosen_fallback_id: Optional[uuid.UUID] = None

    pool_wait_deadline = None
    model_rejected = False
    pool_model = str(request_model) if request_model else None

    def start_pool_wait() -> None:
        nonlocal pool_wait_deadline
        if pool_wait_deadline is None:
            pool_wait_deadline = asyncio.get_running_loop().time() + max(0, settings.POOL_WAIT_TIMEOUT_SECONDS)

    def pool_retry_delay() -> float:
        if pool_wait_deadline is None:
            return 0
        remaining = pool_wait_deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            return 0
        candidates = db.query(AccountDb).filter(
            AccountDb.status != AccountStatus.DISABLED,
            AccountDb.provider_health != ProviderHealth.REAUTH_REQUIRED,
            AccountDb.chatgpt_account_id.is_not(None),
        )
        if not any(pool_model is None or rotation.supports_model(account, pool_model) is not False for account in candidates):
            return 0
        return min(max(0.01, settings.POOL_WAIT_POLL_INTERVAL_SECONDS), remaining)

    while True:
        account = rotation.select_account(db, user, excluded, model=pool_model)
        if account is None:
            recovered_id = _recover_exhausted_accounts_with_cached_credits(db, model=pool_model)
            if recovered_id is not None:
                excluded.discard(recovered_id)
                account = rotation.select_account(db, user, excluded, model=pool_model)
        if account is None:
            start_pool_wait()
            delay = pool_retry_delay()
            if not delay:
                break
            if await request.is_disconnected():
                raise HTTPException(status_code=499, detail="Client disconnected while waiting for pool capacity.")
            # Commit the request reservation and release the connection while waiting.
            db.commit()
            await asyncio.sleep(delay)
            if await request.is_disconnected():
                raise HTTPException(status_code=499, detail="Client disconnected while waiting for pool capacity.")
            excluded.clear()
            continue
        if not account.chatgpt_account_id:
            excluded.add(account.id)
            continue

        _emit_event(request, "account.attempt", user_id=user.id, api_key_id=key.id, account_id=account.id, metadata={"priority": account.priority})

        try:
            candidate = await _send_account_candidate(db, request, body, upstream_url, account)

            # A token can be revoked before its JWT expiry. Refresh once and
            # retry this account before failing over.
            if candidate.status_code == 401:
                # Check BEFORE closing whether the 401 is the Codex backend's
                # own internal service-key failure, not our OAuth token.
                is_internal = await _is_upstream_internal_auth_failure(candidate)
                await candidate.aclose()
                if is_internal:
                    start_pool_wait()
                    logger.warning(
                        "Pooled account %s received an upstream-internal 401 (Codex gateway authenticated the token "
                        "but its own backend key was rejected); treating as transient",
                        account.label,
                    )
                    transient_seconds = max(1, min(settings.TRANSIENT_UPSTREAM_COOLDOWN_SECONDS, account.cooldown_seconds))
                    rotation.mark_cooldown(db, account, transient_seconds)
                    _emit_event(
                        request,
                        "account.transient_error",
                        user_id=user.id,
                        api_key_id=key.id,
                        account_id=account.id,
                        status_code=401,
                        message="Upstream-internal 401: Codex gateway accepted the token but its backend key was rejected",
                        metadata={"failure_class": "upstream_internal_auth"},
                    )
                    db.commit()
                    excluded.add(account.id)
                    continue
                candidate = await _send_account_candidate(
                    db,
                    request,
                    body,
                    upstream_url,
                    account,
                    force_refresh=True,
                )
                if candidate.status_code == 401:
                    is_internal_retry = await _is_upstream_internal_auth_failure(candidate)
                    await candidate.aclose()
                    if is_internal_retry:
                        start_pool_wait()
                        logger.warning(
                            "Pooled account %s received upstream-internal 401 after force-refresh; treating as transient",
                            account.label,
                        )
                        transient_seconds = max(1, min(settings.TRANSIENT_UPSTREAM_COOLDOWN_SECONDS, account.cooldown_seconds))
                        rotation.mark_cooldown(db, account, transient_seconds)
                        _emit_event(
                            request,
                            "account.transient_error",
                            user_id=user.id,
                            api_key_id=key.id,
                            account_id=account.id,
                            status_code=401,
                            message="Upstream-internal 401 after force-refresh; treating as transient",
                            metadata={"failure_class": "upstream_internal_auth"},
                        )
                        db.commit()
                        excluded.add(account.id)
                        continue
                    provider_health.persist_failure(db, account.id, provider_health.reauthentication_error())
                    excluded.add(account.id)
                    continue
        except (account_limiter.AccountBusy, egress.EgressUnavailable) as exc:
            start_pool_wait()
            logger.info("Pooled account %s cannot acquire request capacity: %s", account.label, exc)
            _emit_event(
                request,
                "account.busy",
                user_id=user.id,
                api_key_id=key.id,
                account_id=account.id,
                message=str(exc),
            )
            excluded.add(account.id)
            continue
        except Exception:  # noqa: BLE001
            start_pool_wait()
            logger.exception("Pooled account %s failed before receiving a response", account.label)
            _emit_event(
                request,
                "account.error",
                user_id=user.id,
                api_key_id=key.id,
                account_id=account.id,
                message="Upstream request failed before a response",
            )
            excluded.add(account.id)
            continue

        if await _is_capacity_unavailable(candidate):
            start_pool_wait()
            _emit_event(
                request,
                "account.capacity",
                user_id=user.id,
                api_key_id=key.id,
                account_id=account.id,
                status_code=candidate.status_code,
                message="Provider reported model capacity",
                metadata={**_upstream_diagnostics(candidate), "failure_class": "model_capacity"},
            )
            await candidate.aclose()
            rotation.mark_cooldown(db, account, account.cooldown_seconds)
            _emit_event(
                request,
                "account.cooldown",
                user_id=user.id,
                api_key_id=key.id,
                account_id=account.id,
                message=f"Cooling down for {account.cooldown_seconds}s",
            )
            logger.warning(
                "Pooled account %s received explicit model-capacity response; cooling down and failing over",
                account.label,
            )
            db.commit()
            excluded.add(account.id)
            model_rejected = bool(request_model) or model_rejected
            continue

        # A generic pre-output failure (for example ``server_is_overloaded``)
        # is retryable, but it is not evidence that the account's quota is
        # exhausted. Never pass a 200/SSE error frame through to the client.
        if (
            getattr(candidate, "_proxy_pre_output_failure", False)
            or candidate.extensions.get("proxy_pre_output_failure", False)
            or candidate.status_code >= 500
        ):
            start_pool_wait()
            await candidate.aclose()
            transient_seconds = max(1, min(settings.TRANSIENT_UPSTREAM_COOLDOWN_SECONDS, account.cooldown_seconds))
            rotation.mark_cooldown(db, account, transient_seconds)
            _emit_event(
                request,
                "account.transient_error",
                user_id=user.id,
                api_key_id=key.id,
                account_id=account.id,
                status_code=candidate.status_code,
                message="Provider returned a retryable pre-output failure; account quota was not marked exhausted.",
                metadata={**_upstream_diagnostics(candidate), "failure_class": "transient_upstream"},
            )
            excluded.add(account.id)
            continue

        rate_limit_body = await candidate.aread() if candidate.status_code == 429 else b""
        reached_type = rotation.update_quota_from_headers(account, candidate.headers)
        body_reached_type, body_reset_at = rotation.apply_rate_limit_body(account, rate_limit_body)
        reached_type = body_reached_type or reached_type
        quota_failure = candidate.status_code == 429 or reached_type in rotation.HARD_LIMIT_REACHED_TYPES
        if account.auto_limit_reset_enabled and (account.weekly_used_pct or 0) >= 1.0:
            recovered_id = _recover_exhausted_accounts_with_cached_credits(db, model=str(request_model) if request_model else None)
            redeemed = recovered_id == account.id
            if redeemed and quota_failure:
                await candidate.aclose()
                candidate = await _send_account_candidate(db, request, body, upstream_url, account)
                reached_type = rotation.update_quota_from_headers(account, candidate.headers)
        provider_health.mark_response(account, candidate)
        hard_limit = candidate.status_code == 429 or reached_type in rotation.HARD_LIMIT_REACHED_TYPES
        if hard_limit:
            notifications.enqueue_account_hard_limit(db, account, settings.FRONTEND_ORIGIN)
        else:
            notifications.enqueue_account_threshold(db, account, settings.FRONTEND_ORIGIN)
        db.commit()
        if hard_limit:
            retry_after = rotation.parse_retry_after(
                candidate.headers,
                account.cooldown_seconds,
            )
            if body_reset_at is not None:
                retry_after = max(1, int((body_reset_at - datetime.now(timezone.utc)).total_seconds()))
            await candidate.aclose()
            rotation.mark_cooldown(db, account, retry_after)
            _emit_event(
                request,
                "account.rate_limited",
                user_id=user.id,
                api_key_id=key.id,
                account_id=account.id,
                status_code=429,
                message=f"Cooling down for {retry_after}s",
                metadata={**_upstream_diagnostics(candidate), "failure_class": "account_quota", "provider_reset_at": body_reset_at},
            )
            excluded.add(account.id)
            continue
        if request_model and await _is_model_unavailable(candidate):
            await candidate.aclose()
            excluded.add(account.id)
            model_rejected = True
            continue
        # An empty-body 404 typically means the
        # account's session or subscription is broken at the infrastructure
        # level, not that the client sent a bad request.  Fail over to the
        # next pooled account instead of forwarding the opaque error. Park it
        # briefly so a new client request does not immediately select it again.
        if await _is_empty_upstream_404(candidate):
            failed_account_id = account.id
            retry_after = rotation.parse_retry_after(candidate.headers, account.cooldown_seconds)
            await candidate.aclose()
            logger.warning(
                "Pooled account %s returned empty 404; cooling down for %ss and failing over",
                account.label,
                retry_after,
            )
            provider_health.persist_failure(
                db,
                failed_account_id,
                RuntimeError("Upstream returned an empty 404 response"),
                context="upstream_empty_404",
            )
            failed_account = db.get(AccountDb, failed_account_id)
            if failed_account is not None:
                rotation.mark_cooldown(db, failed_account, retry_after)
            excluded.add(failed_account_id)
            continue

        if candidate.status_code < 400:
            background_tasks.add_task(warmup.warm_pool_if_needed)
        response = candidate
        chosen_id = account.id
        _emit_event(
            request,
            "account.response_received",
            user_id=user.id,
            api_key_id=key.id,
            account_id=account.id,
            status_code=candidate.status_code,
        )
        break

    # Pay-as-you-go credentials are true fallbacks: they are considered only
    # after every eligible ChatGPT subscription account has failed or exhausted.
    # A busy or rate-limited provider is waited for, as pooled accounts are.
    excluded_fallbacks: Set[uuid.UUID] = set()
    rejected_fallbacks: Set[uuid.UUID] = set()
    busy_fallbacks: Set[uuid.UUID] = set()
    fallback_attempts = db.query(OpenAIFallbackDb).count() if user_allows_fallback(user, request_model) else 0
    fallback_deadline = None
    fallback_model = str(request_model) if request_model else None
    while response is None and fallback_attempts:
        excluded_fallbacks = set(rejected_fallbacks)
        for _ in range(fallback_attempts):
            if response is not None:
                break
            fallback = openai_fallbacks.select_provider(
                db,
                excluded_fallbacks,
                model=str(request_model) if request_model else None,
            )
            if fallback is None:
                break
            if await request.is_disconnected():
                raise HTTPException(status_code=499, detail="Client disconnected before API fallback.")
            if fallback.id not in busy_fallbacks:
                _emit_event(request, "fallback.attempt", user_id=user.id, api_key_id=key.id, fallback_provider_id=fallback.id)
            try:
                candidate = await _send_fallback_with_egress(
                    request,
                    fallback_body,
                    upstream_path,
                    fallback,
                )
            except account_limiter.AccountBusy:
                logger.info("Fallback provider %s is at its in-flight request ceiling; trying the next provider", fallback.label)
                excluded_fallbacks.add(fallback.id)
                if fallback.id not in busy_fallbacks:
                    busy_fallbacks.add(fallback.id)
                    _emit_event(
                        request,
                        "fallback.busy",
                        user_id=user.id,
                        api_key_id=key.id,
                        fallback_provider_id=fallback.id,
                        message="Per-provider concurrency ceiling reached",
                    )
                continue
            except Exception as exc:  # noqa: BLE001
                logger.exception("Fallback provider %s failed before receiving a response", fallback.label)
                openai_fallbacks.mark_cooldown(fallback, 60, f"Request failed: {exc}")
                db.commit()
                excluded_fallbacks.add(fallback.id)
                _emit_event(request, "fallback.error", user_id=user.id, api_key_id=key.id, fallback_provider_id=fallback.id, message=str(exc))
                continue

            if await _is_capacity_unavailable(candidate):
                _emit_event(
                    request,
                    "fallback.capacity",
                    user_id=user.id,
                    api_key_id=key.id,
                    fallback_provider_id=fallback.id,
                    status_code=candidate.status_code,
                    message="Provider reported model capacity",
                )
                await candidate.aclose()
                openai_fallbacks.mark_cooldown(fallback, 60, "Upstream reported model capacity.")
                logger.warning(
                    "Fallback provider %s received explicit model-capacity response; cooling down and failing over",
                    fallback.label,
                )
                db.commit()
                excluded_fallbacks.add(fallback.id)
                model_rejected = bool(request_model) or model_rejected
                continue

            # Match subscription routing: an HTTP 200 SSE error is not a usable
            # response and must never be forwarded to an SDK as a fatal provider
            # event. It receives a short transient circuit, not a quota cooldown.
            if getattr(candidate, "_proxy_pre_output_failure", False) or candidate.extensions.get("proxy_pre_output_failure", False):
                failure_status = candidate.status_code
                await candidate.aclose()
                openai_fallbacks.mark_cooldown(
                    fallback,
                    max(1, settings.TRANSIENT_UPSTREAM_COOLDOWN_SECONDS),
                    "Transient pre-output provider failure.",
                )
                db.commit()
                excluded_fallbacks.add(fallback.id)
                _emit_event(
                    request,
                    "fallback.transient_error",
                    user_id=user.id,
                    api_key_id=key.id,
                    fallback_provider_id=fallback.id,
                    status_code=failure_status,
                    message="Fallback emitted a retryable pre-output failure; it was suppressed.",
                    metadata={"failure_class": "transient_upstream"},
                )
                continue

            if candidate.status_code in {400, 401, 404}:
                error = (await candidate.aread()).decode(errors="replace")
                unknown = provider_types.is_unknown_model(candidate.status_code, error)
                denied = candidate.status_code == 401 and provider_types.is_permission_denial(error)
                if unknown or denied:
                    await candidate.aclose()
                    excluded_fallbacks.add(fallback.id)
                    rejected_fallbacks.add(fallback.id)
                    model_rejected = True
                    _emit_event(
                        request,
                        "fallback.error",
                        user_id=user.id,
                        api_key_id=key.id,
                        fallback_provider_id=fallback.id,
                        status_code=candidate.status_code,
                        message="Provider does not offer or permit this model",
                    )
                    continue
            if candidate.status_code == 401:
                await candidate.aclose()
                openai_fallbacks.mark_invalid(
                    fallback,
                    f"Credential rejected with HTTP {candidate.status_code}.",
                )
                db.commit()
                excluded_fallbacks.add(fallback.id)
                continue
            if candidate.status_code == 429 or candidate.status_code >= 500:
                retry_after = _fallback_retry_after(candidate)
                if candidate.status_code == 429:
                    retry_after = max(retry_after, rotation.parse_retry_after_body(await candidate.aread(), retry_after))
                status_code = candidate.status_code
                await candidate.aclose()
                openai_fallbacks.mark_cooldown(
                    fallback,
                    retry_after,
                    f"Upstream returned HTTP {status_code}.",
                )
                db.commit()
                excluded_fallbacks.add(fallback.id)
                continue
            if request_model and await _is_model_unavailable(candidate):
                await candidate.aclose()
                excluded_fallbacks.add(fallback.id)
                rejected_fallbacks.add(fallback.id)
                model_rejected = True
                continue
            if candidate.status_code == 403:
                await candidate.aclose()
                openai_fallbacks.mark_cooldown(
                    fallback,
                    60,
                    "Upstream denied this request with HTTP 403.",
                )
                db.commit()
                excluded_fallbacks.add(fallback.id)
                rejected_fallbacks.add(fallback.id)
                continue
            if await _is_empty_upstream_404(candidate):
                await candidate.aclose()
                openai_fallbacks.mark_cooldown(fallback, 60, "Upstream returned an empty HTTP 404.")
                db.commit()
                excluded_fallbacks.add(fallback.id)
                continue

            if candidate.is_success:
                openai_fallbacks.mark_healthy(fallback)
                db.commit()
            response = candidate
            chosen_fallback_id = fallback.id
            _emit_event(
                request,
                "fallback.response_received",
                user_id=user.id,
                api_key_id=key.id,
                fallback_provider_id=fallback.id,
                status_code=candidate.status_code,
            )
            break
        if response is not None:
            break
        now = asyncio.get_running_loop().time()
        first_wait = fallback_deadline is None
        if first_wait:
            fallback_deadline = now + max(0, settings.POOL_WAIT_TIMEOUT_SECONDS)
        remaining = fallback_deadline - now
        if remaining <= 0 or not openai_fallbacks.worth_waiting(db, fallback_model, rejected_fallbacks, remaining):
            break
        if first_wait:
            _emit_event(request, "fallback.waiting", user_id=user.id, api_key_id=key.id, message="Waiting for an API fallback")
        # Release the connection while waiting.
        db.commit()
        await asyncio.sleep(min(max(0.01, settings.POOL_WAIT_POLL_INTERVAL_SECONDS), remaining))
        if await request.is_disconnected():
            raise HTTPException(status_code=499, detail="Client disconnected while waiting for an API fallback.")

    if response is None:
        _emit_event(
            request,
            "request.exhausted",
            user_id=user.id,
            api_key_id=key.id,
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            message="No subscription account or API fallback could serve the request",
        )
        notifications.enqueue_capacity_exhausted(
            db, settings.FRONTEND_ORIGIN, model=str(request_model) if request_model else None, request_id=request.state.proxy_event_request_id
        )
        known_model = bool(request_model) and any(
            rotation.supports_model(account, str(request_model)) is True
            for account in db.query(AccountDb).filter(AccountDb.status != AccountStatus.DISABLED).all()
        )
        if request_model and (model_rejected or known_model):
            client_model = requested_model if isinstance(requested_model, str) else request_model
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Model '{client_model}' is temporarily unavailable across the pooled accounts.",
                headers={"Retry-After": "30"},
            )
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="All pooled Codex accounts and configured API fallbacks are exhausted, unavailable, or rate-limited.",
            headers={"Retry-After": "30"},
        )

    response_headers = _pool_quota_response_headers(
        db,
        {key: value for key, value in response.headers.items() if key.lower() not in _STRIP_RESPONSE_HEADERS},
    )
    upstream_request_id = response.headers.get("x-request-id") or response.headers.get("request-id")
    content_type = response.headers.get("content-type", "")
    response_status = response.status_code
    if "text/event-stream" not in content_type:
        _emit_event(
            request,
            "response.returned",
            user_id=user.id,
            api_key_id=key.id,
            account_id=chosen_id,
            fallback_provider_id=chosen_fallback_id,
            status_code=response_status,
            metadata={"request_outcome": "failed" if response_status >= 400 else "succeeded"},
        )
    _set_archive_metadata(
        request,
        upstream_request_id=upstream_request_id,
        account_id=chosen_id,
        fallback_provider_id=chosen_fallback_id,
    )
    # Usage and operational events must share the proxy correlation ID. Using
    # the provider's request ID here previously made model/token/cost enrichment
    # impossible because no event row carried that unrelated upstream value.
    request_id = request.state.proxy_event_request_id
    run_context = getattr(request.state, "codex_run_context", {})

    if convert_stream_to_response and response_status < 400:
        raw = await response.aread()
        await response.aclose()
        if "text/event-stream" in content_type or raw.lstrip().startswith((b"event:", b"data:")):
            raw = _sanitize_sse_payload(raw)
        accumulator = usage.StreamUsageAccumulator(
            fallback_model=request_model,
            reasoning_level=request_reasoning,
            request_mode=request_mode,
        )
        accumulator.feed(raw)
        parsed_usage = accumulator.result()
        terminal_response = accumulator.terminal_response
        if terminal_response is None:
            try:
                direct_response = json.loads(raw)
            except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
                direct_response = None
            if isinstance(direct_response, Mapping):
                terminal_response = dict(direct_response)
                parsed_usage = usage.usage_from_json(
                    direct_response,
                    fallback_model=request_model,
                    reasoning_level=request_reasoning,
                    request_mode=request_mode,
                )
        if terminal_response is not None and accumulator.terminal_response is None:
            accumulator.terminal_response = {
                **terminal_response,
                "status": terminal_response.get("status") or ("failed" if terminal_response.get("error") else "completed"),
            }
        _emit_stream_outcome(request, accumulator, True, key.user_id, key.id, chosen_id, chosen_fallback_id, response_status)
        parsed_usage = _billed(parsed_usage, response)
        _record_usage_safe(
            key.user_id,
            key.id,
            chosen_id,
            parsed_usage,
            response_status,
            request_id,
            chosen_fallback_id,
            run_context,
            _request_duration_ms(request),
        )
        _archive_usage(request, parsed_usage)
        if terminal_response is None:
            logger.error(
                "Codex stream ended without a terminal response; event_types=%s",
                sorted(accumulator.event_types),
            )
            return Response(
                content=json.dumps(
                    {
                        "error": {
                            "message": "Codex upstream ended without a terminal Responses API event.",
                            "type": "proxy_error",
                        }
                    },
                    separators=(",", ":"),
                ),
                status_code=status.HTTP_502_BAD_GATEWAY,
                media_type="application/json",
                background=background_tasks,
            )
        if input_limit and parsed_usage.input_tokens > input_limit:
            return _openai_error_response(
                _reject_over_limit(request, key, input_limit, parsed_usage.input_tokens, chosen_id, chosen_fallback_id),
                status.HTTP_400_BAD_REQUEST,
                error_type="invalid_request_error",
                param="messages" if is_chat_completion else "input",
                code="context_length_exceeded",
                background=background_tasks,
            )
        _rewrite_client_model_fields(terminal_response, requested_model)
        response_headers = {header: value for header, value in response_headers.items() if header.lower() != "content-type"}
        response_body: object = terminal_response
        if is_chat_completion and chat_metadata is not None:
            try:
                response_body = chat_completions.response_to_chat_completion(terminal_response, chat_metadata)
            except chat_completions.ChatCompletionTranslationError as exc:
                return _openai_error_response(
                    exc.message,
                    status.HTTP_502_BAD_GATEWAY,
                    error_type="upstream_error",
                    code="response_translation_failed",
                    background=background_tasks,
                )
        return Response(
            content=json.dumps(response_body, separators=(",", ":")),
            status_code=response_status,
            headers=response_headers,
            media_type="application/json",
            background=background_tasks,
        )

    if is_chat_completion and client_requested_stream and response_status < 400 and chat_metadata is not None:
        translator = chat_completions.ChatCompletionStreamTranslator(
            requested_model if isinstance(requested_model, str) else request_model,
            chat_metadata,
        )

        async def chat_stream_body():
            stream_started_at = time.perf_counter()
            accumulator = usage.StreamUsageAccumulator(
                fallback_model=request_model,
                reasoning_level=request_reasoning,
                request_mode=request_mode,
                started_at=stream_started_at,
            )
            finished = False
            rejected_for = None
            try:
                async for chunk in _iter_sanitized_sse(response):
                    accumulator.feed(chunk)
                    # Usage arrives with the final event; fail the request in its place.
                    if input_limit and accumulator.usage.input_tokens > input_limit:
                        rejected_for = accumulator.usage.input_tokens
                        message = _input_limit_message(input_limit, rejected_for)
                        yield _DROP_HELD_OUTPUT
                        for translated in translator.feed(_terminal_failure_frame(request_id, accumulator, "context_length_exceeded", message)):
                            yield translated
                        break
                    client_chunk = _restore_requested_model_in_sse_frame(chunk, requested_model)
                    for translated in translator.feed(client_chunk):
                        yield translated
                for translated in translator.finish():
                    yield translated
                finished = True
            finally:
                accumulator.result()
                _emit_stream_outcome(request, accumulator, finished, key.user_id, key.id, chosen_id, chosen_fallback_id, response_status)
                if rejected_for:
                    _reject_over_limit(request, key, input_limit, rejected_for, chosen_id, chosen_fallback_id)
                # Persist observed usage before asynchronous transport cleanup.
                try:
                    captured = _billed(accumulator.result(), response)
                    _record_usage_safe(
                        key.user_id,
                        key.id,
                        chosen_id,
                        captured,
                        response_status,
                        request_id,
                        chosen_fallback_id,
                        run_context,
                        _request_duration_ms(request),
                        stream_first_token_ms=accumulator.first_token_ms,
                    )
                    _archive_usage(request, captured)
                except Exception:  # noqa: BLE001
                    logger.exception("Failed to finalize usage in chat stream")
                finally:
                    with anyio.CancelScope(shield=True):
                        await response.aclose()

        response_headers = {header: value for header, value in response_headers.items() if header.lower() != "content-type"}
        return StreamingResponse(
            _hold_until_counted(chat_stream_body(), _CHAT_HEARTBEAT) if input_limit else chat_stream_body(),
            status_code=response_status,
            headers=response_headers,
            media_type="text/event-stream",
            background=background_tasks,
        )

    if "text/event-stream" not in content_type and not (client_requested_stream and response_status < 400):
        raw = await response.aread()
        await response.aclose()
        raw = _restore_requested_model_in_error(raw, response_status, requested_model, request_model)
        parsed_usage = usage.Usage(
            model=request_model,
            reasoning_level=request_reasoning,
            request_mode=request_mode,
        )
        try:
            parsed_usage = usage.usage_from_json(
                json.loads(raw),
                fallback_model=request_model,
                reasoning_level=request_reasoning,
                request_mode=request_mode,
            )
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
            accumulator = usage.StreamUsageAccumulator(
                fallback_model=request_model,
                reasoning_level=request_reasoning,
                request_mode=request_mode,
            )
            accumulator.feed(raw)
            parsed_usage = accumulator.result()
        if parsed_usage.input_tokens == 0 and parsed_usage.output_tokens == 0:
            logger.warning(
                "No token usage found in non-SSE Codex response; content_type=%s bytes=%d",
                content_type,
                len(raw),
            )
        parsed_usage = _billed(parsed_usage, response)
        _record_usage_safe(
            key.user_id,
            key.id,
            chosen_id,
            parsed_usage,
            response_status,
            request_id,
            chosen_fallback_id,
            run_context,
            _request_duration_ms(request),
        )
        _archive_usage(request, parsed_usage)
        raw = _restore_requested_model_in_success_json(raw, response_status, requested_model)
        return Response(
            content=raw,
            status_code=response_status,
            headers=response_headers,
            media_type=content_type or "application/json",
            background=background_tasks,
        )

    async def stream_body():
        nonlocal response, chosen_id, chosen_fallback_id, fallback_deadline
        stream_started_at = time.perf_counter()
        accumulator = usage.StreamUsageAccumulator(
            fallback_model=request_model,
            reasoning_level=request_reasoning,
            request_mode=request_mode,
            started_at=stream_started_at,
        )
        finished = False
        pool_exhausted = False
        rejected_for = None
        active_response = response
        active_account = chosen_id
        try:
            while True:
                try:
                    async for chunk in _iter_sanitized_sse(active_response):
                        accumulator.feed(chunk)
                        # Usage arrives with the final event; fail the request in its place.
                        if input_limit and accumulator.usage.input_tokens > input_limit:
                            rejected_for = accumulator.usage.input_tokens
                            message = _input_limit_message(input_limit, rejected_for)
                            yield _DROP_HELD_OUTPUT
                            yield _terminal_failure_frame(request_id, accumulator, "context_length_exceeded", message)
                            break
                        yield _restore_requested_model_in_sse_frame(chunk, requested_model)
                    finished = True
                    break
                except _PreOutputProviderFailure as exc:
                    # The provider rejected this account before any model
                    # output was committed. Keep the client stream alive and
                    # move to the next eligible account instead of surfacing
                    # a mid-turn response.failed event.
                    start_pool_wait()
                    await active_response.aclose()
                    if active_account is not None:
                        excluded.add(active_account)
                    _emit_event(
                        request,
                        "account.transient_error",
                        user_id=key.user_id,
                        api_key_id=key.id,
                        account_id=active_account,
                        message=f"Pre-output provider failure; retrying another account: {exc}",
                        metadata={"failure_class": "pre_output_provider_failure"},
                    )
                    if active_account is not None:
                        failed_account = db.get(AccountDb, active_account)
                        if failed_account is not None:
                            rotation.mark_cooldown(db, failed_account, max(1, settings.TRANSIENT_UPSTREAM_COOLDOWN_SECONDS))
                    else:
                        if chosen_fallback_id is not None:
                            excluded_fallbacks.add(chosen_fallback_id)
                    recovered = False
                    while True:
                        if await request.is_disconnected():
                            return
                        db.expire_all()
                        next_account = rotation.select_account(db, user, excluded, model=pool_model)
                        next_fallback = None
                        if next_account is None:
                            delay = pool_retry_delay()
                            if delay:
                                # Keep the downstream stream alive while slots and
                                # cooldowns recover, even with a paid fallback ready.
                                db.commit()
                                yield b": proxy waiting for capacity\n\n"
                                await asyncio.sleep(delay)
                                excluded.clear()
                                continue
                            if user_allows_fallback(user, request_model):
                                next_fallback = openai_fallbacks.select_provider(db, excluded_fallbacks, model=pool_model)
                        if next_account is None and next_fallback is None:
                            if not user_allows_fallback(user, request_model):
                                break
                            now = asyncio.get_running_loop().time()
                            if fallback_deadline is None:
                                fallback_deadline = now + max(0, settings.POOL_WAIT_TIMEOUT_SECONDS)
                            remaining = fallback_deadline - now
                            if remaining <= 0 or not openai_fallbacks.worth_waiting(db, pool_model, rejected_fallbacks, remaining):
                                break
                            db.commit()
                            yield b": proxy waiting for capacity\n\n"
                            await asyncio.sleep(min(max(0.01, settings.POOL_WAIT_POLL_INTERVAL_SECONDS), remaining))
                            excluded_fallbacks.clear()
                            excluded_fallbacks.update(rejected_fallbacks)
                            continue
                        candidate = None
                        try:
                            if next_account is not None:
                                excluded.add(next_account.id)
                                _emit_event(
                                    request,
                                    "account.attempt",
                                    user_id=key.user_id,
                                    api_key_id=key.id,
                                    account_id=next_account.id,
                                    metadata={"retry_after_pre_output_failure": True},
                                )
                                candidate = await _send_account_candidate(db, request, body, upstream_url, next_account)
                                if candidate.status_code == 401:
                                    await candidate.aclose()
                                    candidate = await _send_account_candidate(db, request, body, upstream_url, next_account, force_refresh=True)
                            else:
                                excluded_fallbacks.add(next_fallback.id)
                                _emit_event(
                                    request, "fallback.attempt", user_id=key.user_id, api_key_id=key.id, fallback_provider_id=next_fallback.id
                                )
                                candidate = await _send_fallback_with_egress(request, fallback_body, upstream_path, next_fallback)
                            # Never mistake an HTTP error body for a successful SSE stream.
                            if candidate.status_code >= 400:
                                if next_account is not None and candidate.status_code == 429:
                                    raw_error = await candidate.aread()
                                    rotation.update_quota_from_headers(next_account, candidate.headers)
                                    rotation.apply_rate_limit_body(next_account, raw_error)
                                    rotation.mark_cooldown(
                                        db, next_account, rotation.parse_retry_after(candidate.headers, next_account.cooldown_seconds)
                                    )
                                elif next_account is not None:
                                    rotation.mark_cooldown(db, next_account, max(1, settings.TRANSIENT_UPSTREAM_COOLDOWN_SECONDS))
                                else:
                                    if candidate.status_code < 500 and candidate.status_code != 429:
                                        rejected_fallbacks.add(next_fallback.id)
                                    openai_fallbacks.mark_cooldown(
                                        next_fallback, max(1, settings.TRANSIENT_UPSTREAM_COOLDOWN_SECONDS), "Retry response rejected before output"
                                    )
                                    db.commit()
                                await candidate.aclose()
                                continue
                            active_response = candidate
                            active_account = next_account.id if next_account is not None else None
                            response = candidate
                            chosen_id = active_account
                            chosen_fallback_id = next_fallback.id if next_fallback is not None else None
                            accumulator = usage.StreamUsageAccumulator(
                                fallback_model=request_model,
                                reasoning_level=request_reasoning,
                                request_mode=request_mode,
                                started_at=stream_started_at,
                            )
                            _set_archive_metadata(request, account_id=chosen_id, fallback_provider_id=chosen_fallback_id)
                            recovered = True
                            break
                        except (account_limiter.AccountBusy, egress.EgressUnavailable):
                            if candidate is not None:
                                await candidate.aclose()
                            continue
                        except (httpx.TransportError, provider_health.ProviderReauthenticationRequired) as retry_error:
                            if candidate is not None:
                                await candidate.aclose()
                            _emit_event(
                                request,
                                "account.error" if next_account is not None else "fallback.error",
                                user_id=key.user_id,
                                api_key_id=key.id,
                                account_id=next_account.id if next_account is not None else None,
                                fallback_provider_id=next_fallback.id if next_fallback is not None else None,
                                message=f"Retry failed before output: {type(retry_error).__name__}",
                            )
                            continue
                    if not recovered:
                        pool_exhausted = True
                        failure = _terminal_failure_frame(
                            request.state.proxy_event_request_id or "req_unknown",
                            accumulator,
                            "capacity_exhausted",
                            "All eligible accounts and permitted fallbacks failed before output; retry the request.",
                        )
                        accumulator.feed(failure)
                        yield failure
                        break
                except httpx.TransportError:
                    # Output may already contain tool calls. Do not replay it or invent
                    # response.completed; send an explicit, observable failure instead.
                    failure = _terminal_failure_frame(
                        request.state.proxy_event_request_id or "req_unknown",
                        accumulator,
                        "upstream_stream_incomplete",
                        "The upstream stream disconnected after output began.",
                    )
                    accumulator.feed(failure)
                    yield failure
                    break
        finally:
            accumulator.result()
            _emit_stream_outcome(
                request, accumulator, finished, key.user_id, key.id, chosen_id, chosen_fallback_id, response_status, pool_exhausted=pool_exhausted
            )
            if rejected_for:
                _reject_over_limit(request, key, input_limit, rejected_for, chosen_id, chosen_fallback_id)
            # Persist observed usage before asynchronous transport cleanup.
            try:
                captured_usage = _billed(accumulator.result(), response)
                if captured_usage.input_tokens == 0 and captured_usage.output_tokens == 0:
                    logger.warning(
                        "No token usage found in Codex stream; event_types=%s usage_keys=%s",
                        sorted(accumulator.event_types),
                        sorted(accumulator.usage_keys),
                    )
                _record_usage_safe(
                    key.user_id,
                    key.id,
                    chosen_id,
                    captured_usage,
                    response_status,
                    request_id,
                    chosen_fallback_id,
                    run_context,
                    _request_duration_ms(request),
                    stream_first_token_ms=accumulator.first_token_ms,
                )
                _archive_usage(request, captured_usage)
            except Exception:  # noqa: BLE001
                logger.exception("Failed to finalize usage in stream")
            finally:
                with anyio.CancelScope(shield=True):
                    await active_response.aclose()

    response_headers = {header: value for header, value in response_headers.items() if header.lower() != "content-type"}
    return StreamingResponse(
        _hold_until_counted(stream_body(), _RESPONSES_HEARTBEAT) if input_limit else stream_body(),
        status_code=response_status,
        headers=response_headers,
        media_type="text/event-stream",
        background=background_tasks,
    )
