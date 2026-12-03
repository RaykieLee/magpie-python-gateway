from __future__ import annotations

import asyncio
import json
import random
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, AsyncIterator

import litellm
from sqlalchemy.orm import Session

from .crypto import decrypt_secret
from .models import (
    ApiKey,
    GatewayRequest,
    Provider,
    RedactionConfig,
    RedactionRule,
    RequestAttempt,
    RouteGroup,
)
from .redaction import PLACEHOLDER_RE, RedactionEngine, RedactionFailedError, StreamUnredactor

# Silence noisy litellm telemetry/stdout
litellm.telemetry = False
litellm.suppress_debug_info = True


class GatewayHttpError(Exception):
    def __init__(self, status_code: int, message: str, error_type: str = "gateway_error") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.error_type = error_type


class UpstreamError(Exception):
    def __init__(self, status_code: int, message: str, error_type: str, retryable: bool) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.error_type = error_type
        self.retryable = retryable


@dataclass
class RouteCandidate:
    provider_id: int
    provider_slug: str
    provider_name: str
    protocol: str
    base_url: str
    api_key_encrypted: str
    timeout_seconds: float
    extra_config: dict[str, Any]
    model_id: str
    weight: int = 100
    vendor: str = ""


class RateLimiter:
    """In-memory sliding-window RPM rate limiter per API key."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._hits: dict[int, deque[float]] = {}

    def check_and_record(self, key_id: int, limit_rpm: int) -> bool:
        now = time.time()
        cutoff = now - 60.0
        with self._lock:
            q = self._hits.setdefault(key_id, deque())
            while q and q[0] < cutoff:
                q.popleft()
            if len(q) >= limit_rpm:
                return False
            q.append(now)
            return True


class CooldownTracker:
    """Tracks temporary cooldown windows after upstream 429/5xx failures."""

    def __init__(self, default_cooldown_seconds: float = 20.0) -> None:
        self._lock = threading.Lock()
        self._default_seconds = default_cooldown_seconds
        self._until: dict[tuple[int, str], float] = {}

    def mark_failed(self, provider_id: int, model_id: str, seconds: float | None = None) -> None:
        dur = seconds if seconds is not None else self._default_seconds
        with self._lock:
            self._until[(provider_id, model_id)] = time.time() + dur

    def is_in_cooldown(self, provider_id: int, model_id: str) -> bool:
        now = time.time()
        with self._lock:
            exp = self._until.get((provider_id, model_id))
            if exp is None:
                return False
            if exp <= now:
                self._until.pop((provider_id, model_id), None)
                return False
            return True

    def provider_has_cooldown(self, provider_id: int) -> bool:
        now = time.time()
        with self._lock:
            return any(pid == provider_id and exp > now for (pid, _), exp in self._until.items())

    def clear_provider(self, provider_id: int) -> None:
        with self._lock:
            for k in [k for k in self._until if k[0] == provider_id]:
                self._until.pop(k, None)


class RoundRobinState:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[str, int] = {}

    def next_offset(self, group_slug: str, length: int) -> int:
        if length <= 1:
            return 0
        with self._lock:
            idx = self._counters.get(group_slug, 0)
            self._counters[group_slug] = (idx + 1) % length
            return idx


rate_limiter = RateLimiter()
cooldown_tracker = CooldownTracker()
rr_state = RoundRobinState()


def _weighted_order(candidates: list[RouteCandidate]) -> list[RouteCandidate]:
    pool = list(candidates)
    ordered: list[RouteCandidate] = []
    while pool:
        weights = [max(1, c.weight) for c in pool]
        chosen = random.choices(pool, weights=weights, k=1)[0]
        ordered.append(chosen)
        pool.remove(chosen)
    return ordered


def resolve_candidates(
    db: Session,
    requested_model: str,
    api_key: ApiKey | None = None,
) -> tuple[str | None, list[RouteCandidate], bool]:
    """Resolve a requested model name into (resolved_group_slug, ordered_candidates, group_semantic_pii)."""
    allowed_groups = set(api_key.allowed_groups or []) if api_key else set()

    # 1. Try matching an enabled RouteGroup by slug
    group = (
        db.query(RouteGroup)
        .filter(RouteGroup.slug == requested_model, RouteGroup.enabled.is_(True))
        .first()
    )
    if group is not None:
        if allowed_groups and group.slug not in allowed_groups:
            raise GatewayHttpError(
                403,
                f"API key '{api_key.name if api_key else ''}' is not permitted to access route group '{group.slug}'",
                "permission_denied",
            )
        raw_candidates: list[RouteCandidate] = []
        for member in sorted(group.members, key=lambda m: m.position):
            if not member.enabled or not member.provider or not member.provider.enabled:
                continue
            p = member.provider
            raw_candidates.append(
                RouteCandidate(
                    provider_id=p.id,
                    provider_slug=p.slug,
                    provider_name=p.name,
                    protocol=p.protocol,
                    base_url=p.base_url,
                    api_key_encrypted=p.api_key_encrypted,
                    timeout_seconds=p.timeout_seconds,
                    extra_config=p.extra_config or {},
                    model_id=member.model_id,
                    weight=member.weight,
                    vendor=p.vendor or "",
                )
            )
        if not raw_candidates:
            raise GatewayHttpError(
                503,
                f"Route group '{group.slug}' has no enabled upstream candidates",
                "no_candidates",
            )

        if group.strategy == "weighted":
            ordered = _weighted_order(raw_candidates)
        elif group.strategy == "round_robin":
            offset = rr_state.next_offset(group.slug, len(raw_candidates))
            ordered = raw_candidates[offset:] + raw_candidates[:offset]
        else:
            ordered = raw_candidates

        # Deprioritize candidates currently in cooldown, but keep them as last resort
        healthy = [c for c in ordered if not cooldown_tracker.is_in_cooldown(c.provider_id, c.model_id)]
        cooling = [c for c in ordered if cooldown_tracker.is_in_cooldown(c.provider_id, c.model_id)]
        return group.slug, healthy + cooling, bool(group.semantic_pii_enabled)

    # 2. Direct provider_slug/model_id syntax
    if "/" in requested_model:
        slug, model_id = requested_model.split("/", 1)
        if allowed_groups and slug not in allowed_groups and requested_model not in allowed_groups:
            raise GatewayHttpError(
                403,
                f"API key is restricted to groups {sorted(allowed_groups)}; direct access to '{requested_model}' is denied",
                "permission_denied",
            )
        p = db.query(Provider).filter(Provider.slug == slug, Provider.enabled.is_(True)).first()
        if p is None:
            raise GatewayHttpError(404, f"Provider '{slug}' not found or disabled", "model_not_found")
        return None, [
            RouteCandidate(
                provider_id=p.id,
                provider_slug=p.slug,
                provider_name=p.name,
                protocol=p.protocol,
                base_url=p.base_url,
                api_key_encrypted=p.api_key_encrypted,
                timeout_seconds=p.timeout_seconds,
                extra_config=p.extra_config or {},
                model_id=model_id,
                vendor=p.vendor or "",
            )
        ], False

    # 3. Fallback search across enabled providers' model lists
    if allowed_groups:
        raise GatewayHttpError(
            403,
            f"API key is restricted to route groups {sorted(allowed_groups)}",
            "permission_denied",
        )
    providers = db.query(Provider).filter(Provider.enabled.is_(True)).all()
    matches = [
        RouteCandidate(
            provider_id=p.id,
            provider_slug=p.slug,
            provider_name=p.name,
            protocol=p.protocol,
            base_url=p.base_url,
            api_key_encrypted=p.api_key_encrypted,
            timeout_seconds=p.timeout_seconds,
            extra_config=p.extra_config or {},
            model_id=requested_model,
            vendor=p.vendor or "",
        )
        for p in providers
        if requested_model in (p.models or [])
    ]
    if not matches:
        raise GatewayHttpError(404, f"Model or route group '{requested_model}' not found", "model_not_found")
    return None, matches, False


def build_redaction_engine(db: Session) -> tuple[bool, RedactionEngine | None]:
    cfg = db.query(RedactionConfig).filter(RedactionConfig.id == 1).first()
    if not cfg or not cfg.enabled:
        return False, None
    rules = db.query(RedactionRule).filter(RedactionRule.enabled.is_(True)).all()
    rule_dicts = [
        {
            "name": r.name,
            "category": r.category,
            "pattern": r.pattern,
            "placeholder_prefix": r.placeholder_prefix,
            "validator": r.validator or "",
            "enabled": r.enabled,
        }
        for r in rules
    ]
    engine = RedactionEngine(
        rules=rule_dicts,
        hmac_salt=cfg.hmac_salt,
        ttl_seconds=cfg.ttl_seconds,
        fail_closed=cfg.fail_closed,
        semantic_pii_url=cfg.semantic_pii_url or "",
    )
    return True, engine


def _extract_last_user_text(messages: list[dict[str, Any]]) -> str:
    for msg in reversed(messages):
        if msg.get("role") == "user":
            content = msg.get("content", "")
            if isinstance(content, str):
                return content
            if isinstance(content, list):
                return " ".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    return ""


async def _call_mock_non_stream(candidate: RouteCandidate, payload: dict[str, Any]) -> dict[str, Any]:
    extra = candidate.extra_config or {}
    delay_ms = int(extra.get("latency_ms", 45))
    await asyncio.sleep(delay_ms / 1000.0)

    sim_err = extra.get("simulate_error")
    if sim_err:
        code = int(sim_err)
        retryable = code in (401, 403, 408, 429, 500, 502, 503, 504)
        raise UpstreamError(
            status_code=code,
            message=f"Simulated upstream HTTP {code} from {candidate.provider_name}",
            error_type="rate_limit_error" if code == 429 else "upstream_error",
            retryable=retryable,
        )

    messages = payload.get("messages", [])
    user_text = _extract_last_user_text(messages)
    placeholders = PLACEHOLDER_RE.findall(user_text)

    if placeholders:
        ph_summary = ", ".join(dict.fromkeys(placeholders))
        reply = (
            f"[{candidate.provider_name} · {candidate.model_id}] "
            f"Received your request safely. Referenced protected values: {ph_summary}. "
            f"Prompt echo: {user_text}"
        )
    else:
        reply = (
            f"[{candidate.provider_name} · {candidate.model_id}] "
            f"Handled via Magpie Gateway. You said: \"{user_text[:240]}\""
        )

    prompt_tokens = max(8, len(user_text.split()) * 2 + 12)
    completion_tokens = max(12, len(reply.split()) * 2)

    choice: dict[str, Any] = {
        "index": 0,
        "message": {"role": "assistant", "content": reply},
        "finish_reason": "stop",
    }

    # Support OpenAI tool calling in mock provider when tools are provided
    tools = payload.get("tools")
    if isinstance(tools, list) and tools and payload.get("tool_choice") != "none":
        first_tool = tools[0].get("function", {})
        tool_name = first_tool.get("name", "lookup")
        arg_val = placeholders[0] if placeholders else user_text[:60]
        choice = {
            "index": 0,
            "message": {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": f"call_{uuid.uuid4().hex[:12]}",
                        "type": "function",
                        "function": {
                            "name": tool_name,
                            "arguments": json.dumps({"query": arg_val}, ensure_ascii=False),
                        },
                    }
                ],
            },
            "finish_reason": "tool_calls",
        }

    return {
        "id": f"chatcmpl-{uuid.uuid4().hex[:16]}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": candidate.model_id,
        "choices": [choice],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


async def _call_mock_stream(
    candidate: RouteCandidate, payload: dict[str, Any]
) -> AsyncIterator[dict[str, Any]]:
    extra = candidate.extra_config or {}
    delay_ms = int(extra.get("latency_ms", 35))
    await asyncio.sleep(delay_ms / 1000.0)

    sim_err = extra.get("simulate_error")
    if sim_err:
        code = int(sim_err)
        retryable = code in (401, 403, 408, 429, 500, 502, 503, 504)
        raise UpstreamError(
            status_code=code,
            message=f"Simulated upstream HTTP {code} from {candidate.provider_name}",
            error_type="rate_limit_error" if code == 429 else "upstream_error",
            retryable=retryable,
        )

    messages = payload.get("messages", [])
    user_text = _extract_last_user_text(messages)
    placeholders = PLACEHOLDER_RE.findall(user_text)
    if placeholders:
        ph_summary = ", ".join(dict.fromkeys(placeholders))
        full_text = (
            f"[{candidate.provider_name} · {candidate.model_id}] "
            f"Streamed safely with restored values: {ph_summary}."
        )
    else:
        full_text = (
            f"[{candidate.provider_name} · {candidate.model_id}] "
            f"Streamed response via Magpie Gateway for: \"{user_text[:200]}\""
        )

    # Intentionally slice into small chunks (including splitting placeholders across chunk boundaries!)
    chunk_size = 9
    pieces = [full_text[i : i + chunk_size] for i in range(0, len(full_text), chunk_size)]
    cmpl_id = f"chatcmpl-{uuid.uuid4().hex[:16]}"
    created = int(time.time())

    for idx, piece in enumerate(pieces):
        if extra.get("simulate_mid_stream_error") and idx == 2:
            raise UpstreamError(
                status_code=502,
                message="Simulated mid-stream disconnect after first token",
                error_type="mid_stream_error",
                retryable=False,
            )
        yield {
            "id": cmpl_id,
            "object": "chat.completion.chunk",
            "created": created,
            "model": candidate.model_id,
            "choices": [{"index": 0, "delta": {"content": piece}, "finish_reason": None}],
        }
        await asyncio.sleep(0.015)

    prompt_tokens = max(8, len(user_text.split()) * 2 + 12)
    completion_tokens = max(12, len(full_text.split()) * 2)
    yield {
        "id": cmpl_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": candidate.model_id,
        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


_LITELLM_VENDOR_PREFIXES = {
    "anthropic": "anthropic",
    "gemini": "gemini",
    "deepseek": "deepseek",
    "groq": "groq",
    "mistral": "mistral",
    "xai": "xai",
    "cohere": "cohere_chat",
    "perplexity": "perplexity",
    "azure": "azure",
    "bedrock": "bedrock",
    "vertex": "vertex_ai",
    "openrouter": "openrouter",
    "together": "together_ai",
    "fireworks": "fireworks_ai",
    "ollama": "ollama",
}


def _litellm_model_name(candidate: RouteCandidate) -> str:
    if candidate.protocol == "anthropic":
        return candidate.model_id if candidate.model_id.startswith("anthropic/") else f"anthropic/{candidate.model_id}"
    if candidate.protocol == "gemini":
        return candidate.model_id if candidate.model_id.startswith("gemini/") else f"gemini/{candidate.model_id}"
    if candidate.protocol == "litellm_native":
        prefix = _LITELLM_VENDOR_PREFIXES.get(candidate.vendor.lower())
        if prefix and not candidate.model_id.startswith(f"{prefix}/"):
            return f"{prefix}/{candidate.model_id}"
        return candidate.model_id
    # For openai_compatible endpoints, prefix with openai/ so LiteLLM routes cleanly via api_base
    if "/" in candidate.model_id and not candidate.base_url:
        return candidate.model_id
    return f"openai/{candidate.model_id}"


def _classify_litellm_error(exc: Exception) -> UpstreamError:
    status_code = getattr(exc, "status_code", None)
    if not isinstance(status_code, int):
        status_code = 502
    retryable = status_code in (401, 403, 408, 429, 500, 502, 503, 504)
    return UpstreamError(
        status_code=status_code,
        message=str(exc)[:400],
        error_type=type(exc).__name__,
        retryable=retryable,
    )


async def call_upstream_non_stream(candidate: RouteCandidate, payload: dict[str, Any]) -> dict[str, Any]:
    if candidate.protocol == "mock":
        return await _call_mock_non_stream(candidate, payload)

    api_key = decrypt_secret(candidate.api_key_encrypted)
    kwargs: dict[str, Any] = {
        "model": _litellm_model_name(candidate),
        "messages": payload.get("messages", []),
        "api_key": api_key or "dummy",
        "timeout": candidate.timeout_seconds,
        "stream": False,
    }
    if candidate.base_url:
        kwargs["api_base"] = candidate.base_url
    for opt in ("temperature", "max_tokens", "top_p", "tools", "tool_choice", "response_format", "stop"):
        if opt in payload and payload[opt] is not None:
            kwargs[opt] = payload[opt]

    try:
        resp = await litellm.acompletion(**kwargs)
        return resp.model_dump() if hasattr(resp, "model_dump") else dict(resp)
    except Exception as exc:
        raise _classify_litellm_error(exc) from exc


async def call_upstream_stream(
    candidate: RouteCandidate, payload: dict[str, Any]
) -> AsyncIterator[dict[str, Any]]:
    if candidate.protocol == "mock":
        async for chunk in _call_mock_stream(candidate, payload):
            yield chunk
        return

    api_key = decrypt_secret(candidate.api_key_encrypted)
    kwargs: dict[str, Any] = {
        "model": _litellm_model_name(candidate),
        "messages": payload.get("messages", []),
        "api_key": api_key or "dummy",
        "timeout": candidate.timeout_seconds,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if candidate.base_url:
        kwargs["api_base"] = candidate.base_url
    for opt in ("temperature", "max_tokens", "top_p", "tools", "tool_choice", "stop"):
        if opt in payload and payload[opt] is not None:
            kwargs[opt] = payload[opt]

    try:
        stream = await litellm.acompletion(**kwargs)
        async for chunk in stream:
            yield chunk.model_dump() if hasattr(chunk, "model_dump") else dict(chunk)
    except Exception as exc:
        raise _classify_litellm_error(exc) from exc


async def execute_non_stream_chat(
    db: Session,
    payload: dict[str, Any],
    api_key: ApiKey | None,
    session_id: str,
) -> dict[str, Any]:
    """Execute a full non-streaming chat completion with redaction, fallback, and usage ledger."""
    req_id = f"req_{uuid.uuid4().hex[:16]}"
    requested_model = str(payload.get("model", ""))
    started = time.perf_counter()

    scope = f"key:{api_key.id if api_key else 'playground'}:sess:{session_id}"
    masking_enabled, engine = build_redaction_engine(db)

    gw_req = GatewayRequest(
        id=req_id,
        api_key_id=api_key.id if api_key else None,
        api_key_name=api_key.name if api_key else "playground",
        requested_model=requested_model,
        stream=False,
        status="pending",
        http_status=200,
    )
    db.add(gw_req)
    db.commit()

    # 1. Resolve candidates (enforces ACL & determines whether Tier-2 semantic PII is enabled)
    try:
        resolved_group, candidates, group_semantic_pii = resolve_candidates(db, requested_model, api_key)
    except GatewayHttpError as exc:
        gw_req.status = "failed"
        gw_req.http_status = exc.status_code
        gw_req.error_message = exc.message
        gw_req.latency_ms = int((time.perf_counter() - started) * 1000)
        db.commit()
        raise

    gw_req.resolved_group = resolved_group
    db.commit()

    # 2. Layered privacy masking in worker thread (content-hash cache + Tier-1 regex + optional Tier-2 semantic PII)
    use_semantic_pii = group_semantic_pii or bool(api_key and api_key.semantic_pii_enabled)
    redacted_payload = payload
    redaction_matches = []
    redaction_cache_hits = 0
    redaction_cache_misses = 0
    if masking_enabled and engine is not None:
        try:
            res = await asyncio.to_thread(engine.redact_chat_payload, payload, scope, use_semantic_pii)
            redacted_payload = res.payload
            redaction_matches = res.matches
            redaction_cache_hits = res.cache_hits
            redaction_cache_misses = res.cache_misses
            gw_req.redaction_count = res.count
            db.commit()
        except RedactionFailedError as exc:
            gw_req.status = "blocked"
            gw_req.http_status = 422
            gw_req.error_message = str(exc)
            gw_req.latency_ms = int((time.perf_counter() - started) * 1000)
            db.commit()
            raise GatewayHttpError(422, f"Privacy masking blocked request (fail-closed): {exc}", "redaction_error") from exc

    # 3. Try candidates with bounded fallback
    attempts_trace: list[dict[str, Any]] = []
    last_error: UpstreamError | None = None

    for idx, cand in enumerate(candidates, start=1):
        att_start = time.perf_counter()
        try:
            upstream_resp = await call_upstream_non_stream(cand, redacted_payload)
            att_ms = int((time.perf_counter() - att_start) * 1000)

            attempt = RequestAttempt(
                request_id=req_id,
                attempt_index=idx,
                provider_slug=cand.provider_slug,
                provider_name=cand.provider_name,
                model_id=cand.model_id,
                status="succeeded",
                http_status=200,
                latency_ms=att_ms,
            )
            db.add(attempt)
            attempts_trace.append(
                {
                    "attempt_index": idx,
                    "provider_slug": cand.provider_slug,
                    "provider_name": cand.provider_name,
                    "model_id": cand.model_id,
                    "status": "succeeded",
                    "http_status": 200,
                    "latency_ms": att_ms,
                    "error_message": None,
                }
            )

            # Unredact response
            final_resp = (
                engine.unredact_chat_response(upstream_resp, scope)
                if (masking_enabled and engine is not None)
                else upstream_resp
            )

            usage = final_resp.get("usage") or {}
            prompt_t = int(usage.get("prompt_tokens") or 0)
            comp_t = int(usage.get("completion_tokens") or 0)
            total_t = int(usage.get("total_tokens") or (prompt_t + comp_t))

            gw_req.status = "succeeded"
            gw_req.http_status = 200
            gw_req.final_provider_slug = cand.provider_slug
            gw_req.final_model = cand.model_id
            gw_req.prompt_tokens = prompt_t
            gw_req.completion_tokens = comp_t
            gw_req.total_tokens = total_t
            gw_req.latency_ms = int((time.perf_counter() - started) * 1000)

            if api_key is not None:
                api_key.total_requests += 1
                api_key.total_tokens += total_t
                api_key.last_used_at = datetime.now(timezone.utc)

            db.commit()

            return {
                "request_id": req_id,
                "provider_slug": cand.provider_slug,
                "model_id": cand.model_id,
                "resolved_group": resolved_group,
                "redaction_count": gw_req.redaction_count,
                "redaction_cache_hits": redaction_cache_hits,
                "redaction_cache_misses": redaction_cache_misses,
                "semantic_pii_used": use_semantic_pii,
                "redacted_messages": redacted_payload.get("messages", []),
                "redaction_matches": [
                    {
                        "rule_name": m.rule_name,
                        "category": m.category,
                        "placeholder": m.placeholder,
                        "original_preview": m.original_preview,
                        "layer": m.layer,
                    }
                    for m in redaction_matches
                ],
                "attempts": attempts_trace,
                "response": final_resp,
                "latency_ms": gw_req.latency_ms,
            }

        except UpstreamError as err:
            att_ms = int((time.perf_counter() - att_start) * 1000)
            last_error = err
            if err.status_code in (429, 500, 502, 503, 504):
                cooldown_tracker.mark_failed(cand.provider_id, cand.model_id)

            attempt = RequestAttempt(
                request_id=req_id,
                attempt_index=idx,
                provider_slug=cand.provider_slug,
                provider_name=cand.provider_name,
                model_id=cand.model_id,
                status="failed",
                http_status=err.status_code,
                latency_ms=att_ms,
                error_type=err.error_type,
                error_message=err.message,
            )
            db.add(attempt)
            db.commit()

            attempts_trace.append(
                {
                    "attempt_index": idx,
                    "provider_slug": cand.provider_slug,
                    "provider_name": cand.provider_name,
                    "model_id": cand.model_id,
                    "status": "failed",
                    "http_status": err.status_code,
                    "latency_ms": att_ms,
                    "error_message": err.message,
                }
            )
            if not err.retryable:
                break

    gw_req.status = "failed"
    gw_req.http_status = last_error.status_code if last_error else 502
    gw_req.error_message = last_error.message if last_error else "All upstream candidates failed"
    gw_req.latency_ms = int((time.perf_counter() - started) * 1000)
    db.commit()
    raise GatewayHttpError(
        gw_req.http_status,
        gw_req.error_message or "All upstream candidates failed",
        last_error.error_type if last_error else "upstream_failed",
    )


async def prepare_stream_chat(
    db: Session,
    payload: dict[str, Any],
    api_key: ApiKey | None,
    session_id: str,
) -> tuple[dict[str, str], AsyncIterator[str]]:
    """
    Prepare a streaming SSE response with StreamGate (pre-first-token fallback boundary).
    Awaits the FIRST valid chunk before returning headers & stream generator, so pre-content
    failures cleanly fall back to the next candidate; once first chunk is obtained, upstream is locked.
    """
    req_id = f"req_{uuid.uuid4().hex[:16]}"
    requested_model = str(payload.get("model", ""))
    started = time.perf_counter()

    scope = f"key:{api_key.id if api_key else 'playground'}:sess:{session_id}"
    masking_enabled, engine = build_redaction_engine(db)

    gw_req = GatewayRequest(
        id=req_id,
        api_key_id=api_key.id if api_key else None,
        api_key_name=api_key.name if api_key else "playground",
        requested_model=requested_model,
        stream=True,
        status="pending",
        http_status=200,
    )
    db.add(gw_req)
    db.commit()

    try:
        resolved_group, candidates, group_semantic_pii = resolve_candidates(db, requested_model, api_key)
    except GatewayHttpError as exc:
        gw_req.status = "failed"
        gw_req.http_status = exc.status_code
        gw_req.error_message = exc.message
        gw_req.latency_ms = int((time.perf_counter() - started) * 1000)
        db.commit()
        raise

    gw_req.resolved_group = resolved_group
    db.commit()

    use_semantic_pii = group_semantic_pii or bool(api_key and api_key.semantic_pii_enabled)
    redacted_payload = payload
    if masking_enabled and engine is not None:
        try:
            res = await asyncio.to_thread(engine.redact_chat_payload, payload, scope, use_semantic_pii)
            redacted_payload = res.payload
            gw_req.redaction_count = res.count
            db.commit()
        except RedactionFailedError as exc:
            gw_req.status = "blocked"
            gw_req.http_status = 422
            gw_req.error_message = str(exc)
            gw_req.latency_ms = int((time.perf_counter() - started) * 1000)
            db.commit()
            raise GatewayHttpError(422, f"Privacy masking blocked request (fail-closed): {exc}", "redaction_error") from exc

    # StreamGate: probe candidates until we receive the FIRST chunk
    chosen_cand: RouteCandidate | None = None
    chosen_iter: AsyncIterator[dict[str, Any]] | None = None
    first_chunk: dict[str, Any] | None = None
    chosen_attempt_idx = 0
    chosen_att_start = time.perf_counter()
    last_error: UpstreamError | None = None

    for idx, cand in enumerate(candidates, start=1):
        att_start = time.perf_counter()
        stream_iter = call_upstream_stream(cand, redacted_payload)
        try:
            first_chunk = await stream_iter.__anext__()
            chosen_cand = cand
            chosen_iter = stream_iter
            chosen_attempt_idx = idx
            chosen_att_start = att_start
            break
        except StopAsyncIteration:
            last_error = UpstreamError(502, "Upstream returned empty stream", "empty_stream", True)
        except UpstreamError as err:
            last_error = err
            if err.status_code in (429, 500, 502, 503, 504):
                cooldown_tracker.mark_failed(cand.provider_id, cand.model_id)
            db.add(
                RequestAttempt(
                    request_id=req_id,
                    attempt_index=idx,
                    provider_slug=cand.provider_slug,
                    provider_name=cand.provider_name,
                    model_id=cand.model_id,
                    status="failed",
                    http_status=err.status_code,
                    latency_ms=int((time.perf_counter() - att_start) * 1000),
                    error_type=err.error_type,
                    error_message=err.message,
                )
            )
            db.commit()
            if not err.retryable:
                break

    if chosen_cand is None or chosen_iter is None or first_chunk is None:
        gw_req.status = "failed"
        gw_req.http_status = last_error.status_code if last_error else 502
        gw_req.error_message = last_error.message if last_error else "All upstream candidates failed"
        gw_req.latency_ms = int((time.perf_counter() - started) * 1000)
        db.commit()
        raise GatewayHttpError(
            gw_req.http_status,
            gw_req.error_message or "All upstream candidates failed",
            last_error.error_type if last_error else "upstream_failed",
        )

    ttft_ms = int((time.perf_counter() - started) * 1000)
    headers = {
        "X-Magpie-Request-Id": req_id,
        "X-Magpie-Provider": chosen_cand.provider_slug,
        "X-Magpie-Model": chosen_cand.model_id,
        "X-Magpie-Redactions": str(gw_req.redaction_count),
    }

    # Capture IDs so the async generator uses its own fresh DB session on completion
    api_key_id = api_key.id if api_key else None
    cand_ref = chosen_cand

    async def sse_generator() -> AsyncIterator[str]:
        from .database import SessionLocal

        unredactor = StreamUnredactor(engine, scope) if (masking_enabled and engine is not None) else None
        prompt_t = 0
        comp_t = 0
        total_t = 0
        stream_err: str | None = None

        def _process_chunk(chunk: dict[str, Any]) -> str | None:
            nonlocal prompt_t, comp_t, total_t
            usage = chunk.get("usage")
            if isinstance(usage, dict):
                prompt_t = int(usage.get("prompt_tokens") or prompt_t)
                comp_t = int(usage.get("completion_tokens") or comp_t)
                total_t = int(usage.get("total_tokens") or (prompt_t + comp_t))

            choices = chunk.get("choices")
            if unredactor is not None and isinstance(choices, list) and choices:
                delta = choices[0].get("delta")
                if isinstance(delta, dict) and isinstance(delta.get("content"), str):
                    emitted = unredactor.feed(delta["content"])
                    delta["content"] = emitted
            return f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"

        try:
            # Emit held first chunk
            out = _process_chunk(first_chunk)
            if out:
                yield out

            # Locked upstream: NO fallback after first chunk!
            async for chunk in chosen_iter:
                out = _process_chunk(chunk)
                if out:
                    yield out

            # Flush any buffered tail from StreamUnredactor
            if unredactor is not None:
                tail = unredactor.flush()
                if tail:
                    flush_chunk = {
                        "id": first_chunk.get("id", f"chatcmpl-{req_id}"),
                        "object": "chat.completion.chunk",
                        "created": int(time.time()),
                        "model": cand_ref.model_id,
                        "choices": [{"index": 0, "delta": {"content": tail}, "finish_reason": None}],
                    }
                    yield f"data: {json.dumps(flush_chunk, ensure_ascii=False)}\n\n"

            yield "data: [DONE]\n\n"
        except Exception as exc:
            stream_err = str(exc)
            err_payload = {"error": {"message": stream_err, "type": "mid_stream_error"}}
            yield f"data: {json.dumps(err_payload, ensure_ascii=False)}\n\n"
            yield "data: [DONE]\n\n"
        finally:
            total_ms = int((time.perf_counter() - started) * 1000)
            att_ms = int((time.perf_counter() - chosen_att_start) * 1000)
            with SessionLocal() as sdb:
                req_row = sdb.query(GatewayRequest).filter(GatewayRequest.id == req_id).first()
                if req_row:
                    req_row.final_provider_slug = cand_ref.provider_slug
                    req_row.final_model = cand_ref.model_id
                    req_row.prompt_tokens = prompt_t
                    req_row.completion_tokens = comp_t
                    req_row.total_tokens = total_t
                    req_row.latency_ms = total_ms
                    req_row.ttft_ms = ttft_ms
                    if stream_err:
                        req_row.status = "failed"
                        req_row.http_status = 502
                        req_row.error_message = stream_err
                    else:
                        req_row.status = "succeeded"
                        req_row.http_status = 200

                sdb.add(
                    RequestAttempt(
                        request_id=req_id,
                        attempt_index=chosen_attempt_idx,
                        provider_slug=cand_ref.provider_slug,
                        provider_name=cand_ref.provider_name,
                        model_id=cand_ref.model_id,
                        status="failed" if stream_err else "succeeded",
                        http_status=502 if stream_err else 200,
                        latency_ms=att_ms,
                        error_type="mid_stream_error" if stream_err else None,
                        error_message=stream_err,
                    )
                )
                if api_key_id and not stream_err:
                    key_row = sdb.query(ApiKey).filter(ApiKey.id == api_key_id).first()
                    if key_row:
                        key_row.total_requests += 1
                        key_row.total_tokens += total_t
                        key_row.last_used_at = datetime.now(timezone.utc)
                sdb.commit()

    return headers, sse_generator()
