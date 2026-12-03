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

from .alerts import alert_manager
from .context_analyzer import analyze_prompt_context, extract_cache_tokens, lookup_context_window
from .crypto import decrypt_secret
from .models import (
    ApiKey,
    GatewayRequest,
    Provider,
    ProviderKey,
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
    key_id: int | None = None
    key_label: str = ""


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
    """Tracks temporary per-key cooldown windows and Magpie-style Sink-on-429 demotion."""

    def __init__(self, default_cooldown_seconds: float = 20.0) -> None:
        self._lock = threading.Lock()
        self._default_seconds = default_cooldown_seconds
        self._until: dict[tuple[int, int, str], float] = {}
        # provider_id -> set of key_ids recently rate-limited (sunk to back of order)
        self._sunk: dict[int, list[int]] = {}

    def mark_failed(
        self,
        provider_id: int,
        model_id: str,
        key_id: int | None = None,
        status_code: int = 500,
        sink_on_429: bool = False,
        seconds: float | None = None,
    ) -> None:
        dur = seconds if seconds is not None else self._default_seconds
        kid = key_id or 0
        with self._lock:
            self._until[(provider_id, kid, model_id)] = time.time() + dur
            if sink_on_429 and status_code == 429 and kid > 0:
                sunk_list = self._sunk.setdefault(provider_id, [])
                if kid in sunk_list:
                    sunk_list.remove(kid)
                sunk_list.append(kid)

    def is_in_cooldown(self, provider_id: int, model_id: str, key_id: int | None = None) -> bool:
        now = time.time()
        kid = key_id or 0
        with self._lock:
            exp = self._until.get((provider_id, kid, model_id))
            if exp is None:
                return False
            if exp <= now:
                self._until.pop((provider_id, kid, model_id), None)
                return False
            return True

    def sink_rank(self, provider_id: int, key_id: int | None) -> int:
        if not key_id:
            return 0
        with self._lock:
            sunk_list = self._sunk.get(provider_id) or []
            if key_id not in sunk_list:
                return 0
            return sunk_list.index(key_id) + 1

    def provider_has_cooldown(self, provider_id: int) -> bool:
        now = time.time()
        with self._lock:
            return any(pid == provider_id and exp > now for (pid, _, _), exp in self._until.items())

    def key_has_cooldown(self, provider_id: int, key_id: int) -> bool:
        now = time.time()
        with self._lock:
            return any(
                pid == provider_id and kid == key_id and exp > now for (pid, kid, _), exp in self._until.items()
            )

    def clear_provider(self, provider_id: int) -> None:
        with self._lock:
            for k in [k for k in self._until if k[0] == provider_id]:
                self._until.pop(k, None)
            self._sunk.pop(provider_id, None)


class RoundRobinState:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[str, int] = {}

    def next_offset(self, scope_key: str, length: int) -> int:
        if length <= 1:
            return 0
        with self._lock:
            idx = self._counters.get(scope_key, 0)
            self._counters[scope_key] = (idx + 1) % length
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


def _expand_provider_keys(p: Provider, model_id: str, member_weight: int = 100) -> list[RouteCandidate]:
    """
    Expand a provider into ordered per-key candidates using Magpie's key_routing modes:
      - 'order': in saved position order (failover on error)
      - 'rotate': round-robin across enabled keys
      - 'weighted': weighted random by each key's weight
      - 'least_used': lowest request_count first
    Respects sink_on_429 (demotes recently 429'd keys to the back for non-rotate modes) and per-key cooldown.
    """
    enabled_keys = [k for k in sorted(p.keys or [], key=lambda x: (x.position, x.id)) if k.enabled]
    if not enabled_keys:
        # Fallback to legacy single api_key_encrypted on Provider
        return [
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
                weight=member_weight,
                vendor=p.vendor or "",
            )
        ]

    mode = (p.key_routing or "order").lower()
    if mode == "rotate":
        offset = rr_state.next_offset(f"provider_key:{p.id}", len(enabled_keys))
        ordered_keys = enabled_keys[offset:] + enabled_keys[:offset]
    elif mode == "least_used":
        ordered_keys = sorted(enabled_keys, key=lambda k: (k.request_count, k.position, k.id))
    elif mode == "weighted":
        pool = list(enabled_keys)
        ordered_keys = []
        while pool:
            ws = [max(1, k.weight) for k in pool]
            chosen = random.choices(pool, weights=ws, k=1)[0]
            ordered_keys.append(chosen)
            pool.remove(chosen)
    else:
        ordered_keys = enabled_keys

    # Apply Magpie's Sink-on-429 for non-rotate modes
    if p.sink_on_429 and mode != "rotate":
        ordered_keys = sorted(ordered_keys, key=lambda k: cooldown_tracker.sink_rank(p.id, k.id))

    candidates = [
        RouteCandidate(
            provider_id=p.id,
            provider_slug=p.slug,
            provider_name=f"{p.name} ({k.label})" if k.label else p.name,
            protocol=p.protocol,
            base_url=p.base_url,
            api_key_encrypted=k.api_key_encrypted,
            timeout_seconds=p.timeout_seconds,
            extra_config=p.extra_config or {},
            model_id=model_id,
            weight=member_weight,
            vendor=p.vendor or "",
            key_id=k.id,
            key_label=k.label,
        )
        for k in ordered_keys
    ]
    healthy = [c for c in candidates if not cooldown_tracker.is_in_cooldown(c.provider_id, c.model_id, c.key_id)]
    cooling = [c for c in candidates if cooldown_tracker.is_in_cooldown(c.provider_id, c.model_id, c.key_id)]
    return healthy + cooling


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
        enabled_members = [
            m for m in sorted(group.members, key=lambda m: m.position)
            if m.enabled and m.provider and m.provider.enabled
        ]
        if not enabled_members:
            raise GatewayHttpError(
                503,
                f"Route group '{group.slug}' has no enabled upstream candidates",
                "no_candidates",
            )

        # Order group members first by group strategy
        if group.strategy == "weighted":
            pool = list(enabled_members)
            ordered_members = []
            while pool:
                ws = [max(1, m.weight) for m in pool]
                chosen = random.choices(pool, weights=ws, k=1)[0]
                ordered_members.append(chosen)
                pool.remove(chosen)
        elif group.strategy == "round_robin":
            offset = rr_state.next_offset(group.slug, len(enabled_members))
            ordered_members = enabled_members[offset:] + enabled_members[:offset]
        else:
            ordered_members = enabled_members

        # Expand each member's provider into its ordered multi-key candidates
        expanded: list[RouteCandidate] = []
        for m in ordered_members:
            expanded.extend(_expand_provider_keys(m.provider, m.model_id, m.weight))

        healthy = [c for c in expanded if not cooldown_tracker.is_in_cooldown(c.provider_id, c.model_id, c.key_id)]
        cooling = [c for c in expanded if cooldown_tracker.is_in_cooldown(c.provider_id, c.model_id, c.key_id)]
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
        return None, _expand_provider_keys(p, model_id), False

    # 3. Fallback search across enabled providers' model lists
    if allowed_groups:
        raise GatewayHttpError(
            403,
            f"API key is restricted to route groups {sorted(allowed_groups)}",
            "permission_denied",
        )
    providers = db.query(Provider).filter(Provider.enabled.is_(True)).all()
    matches: list[RouteCandidate] = []
    for p in providers:
        if requested_model in (p.models or []):
            matches.extend(_expand_provider_keys(p, requested_model))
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
    agent_name: str = "",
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
        session_id=session_id or "default",
        agent_name=(agent_name or (api_key.name if api_key else "playground"))[:80],
        requested_model=requested_model,
        context_window=lookup_context_window(requested_model),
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

    # Analyze prompt context on redacted_payload so raw secrets are never persisted
    initial_breakdown = analyze_prompt_context(redacted_payload, requested_model)
    gw_req.prompt_breakdown = initial_breakdown
    gw_req.context_window = int(initial_breakdown.get("window") or gw_req.context_window)
    db.commit()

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
            cache_read, cache_write = extract_cache_tokens(usage)
            latency_ms = int((time.perf_counter() - started) * 1000)
            tps = round(comp_t / (latency_ms / 1000.0), 1) if (comp_t > 0 and latency_ms > 0) else None

            # Calibrate 7-part breakdown against final served model window & actual prompt_tokens
            final_breakdown = analyze_prompt_context(
                redacted_payload,
                cand.model_id,
                actual_prompt_tokens=prompt_t if prompt_t > 0 else None,
            )

            gw_req.status = "succeeded"
            gw_req.http_status = 200
            gw_req.final_provider_slug = cand.provider_slug
            gw_req.final_model = cand.model_id
            gw_req.prompt_tokens = prompt_t or int(final_breakdown.get("tokens") or 0)
            gw_req.completion_tokens = comp_t
            gw_req.total_tokens = total_t or (gw_req.prompt_tokens + comp_t)
            gw_req.cache_read_tokens = cache_read
            gw_req.cache_write_tokens = cache_write
            gw_req.context_window = int(final_breakdown.get("window") or lookup_context_window(cand.model_id))
            gw_req.prompt_breakdown = final_breakdown
            gw_req.latency_ms = latency_ms
            gw_req.tps = tps

            if api_key is not None:
                api_key.total_requests += 1
                api_key.total_tokens += gw_req.total_tokens
                api_key.last_used_at = datetime.now(timezone.utc)

            if cand.key_id is not None:
                pkey = db.query(ProviderKey).filter(ProviderKey.id == cand.key_id).first()
                if pkey is not None:
                    pkey.request_count += 1

            db.commit()

            # Emit async SMTP warning if failover occurred
            if idx > 1 and attempts_trace:
                first_fail = attempts_trace[0]
                alert_manager.emit_failover(
                    route_name=resolved_group or requested_model,
                    failed_provider=first_fail["provider_name"],
                    failed_model=first_fail["model_id"],
                    http_status=int(first_fail["http_status"]),
                    error_msg=str(first_fail.get("error_message") or ""),
                    fallback_provider=cand.provider_name,
                    fallback_model=cand.model_id,
                    request_id=req_id,
                )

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
            if err.status_code in (401, 402, 429, 500, 502, 503, 504):
                p_row = db.query(Provider).filter(Provider.id == cand.provider_id).first()
                cooldown_tracker.mark_failed(
                    cand.provider_id,
                    cand.model_id,
                    key_id=cand.key_id,
                    status_code=err.status_code,
                    sink_on_429=bool(p_row.sink_on_429) if p_row else False,
                )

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
    alert_manager.emit_all_failed(
        route_name=resolved_group or requested_model,
        http_status=gw_req.http_status,
        error_msg=gw_req.error_message or "All upstream candidates failed",
        attempts_count=len(attempts_trace),
        request_id=req_id,
    )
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
    agent_name: str = "",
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
        session_id=session_id or "default",
        agent_name=(agent_name or (api_key.name if api_key else "playground"))[:80],
        requested_model=requested_model,
        context_window=lookup_context_window(requested_model),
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

    initial_breakdown = analyze_prompt_context(redacted_payload, requested_model)
    gw_req.prompt_breakdown = initial_breakdown
    gw_req.context_window = int(initial_breakdown.get("window") or gw_req.context_window)
    db.commit()

    # StreamGate: probe candidates until we receive the FIRST chunk
    chosen_cand: RouteCandidate | None = None
    chosen_iter: AsyncIterator[dict[str, Any]] | None = None
    first_chunk: dict[str, Any] | None = None
    chosen_attempt_idx = 0
    chosen_att_start = time.perf_counter()
    last_error: UpstreamError | None = None
    first_fail_info: dict[str, Any] | None = None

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
            if first_fail_info is None:
                first_fail_info = {
                    "provider_name": cand.provider_name,
                    "model_id": cand.model_id,
                    "http_status": err.status_code,
                    "error_message": err.message,
                }
            if err.status_code in (401, 402, 429, 500, 502, 503, 504):
                p_row = db.query(Provider).filter(Provider.id == cand.provider_id).first()
                cooldown_tracker.mark_failed(
                    cand.provider_id,
                    cand.model_id,
                    key_id=cand.key_id,
                    status_code=err.status_code,
                    sink_on_429=bool(p_row.sink_on_429) if p_row else False,
                )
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
        alert_manager.emit_all_failed(
            route_name=resolved_group or requested_model,
            http_status=gw_req.http_status,
            error_msg=gw_req.error_message or "All upstream candidates failed",
            attempts_count=len(candidates),
            request_id=req_id,
        )
        raise GatewayHttpError(
            gw_req.http_status,
            gw_req.error_message or "All upstream candidates failed",
            last_error.error_type if last_error else "upstream_failed",
        )

    if chosen_cand.key_id is not None:
        pkey = db.query(ProviderKey).filter(ProviderKey.id == chosen_cand.key_id).first()
        if pkey is not None:
            pkey.request_count += 1
            db.commit()

    if chosen_attempt_idx > 1 and first_fail_info is not None:
        alert_manager.emit_failover(
            route_name=resolved_group or requested_model,
            failed_provider=first_fail_info["provider_name"],
            failed_model=first_fail_info["model_id"],
            http_status=int(first_fail_info["http_status"]),
            error_msg=str(first_fail_info["error_message"]),
            fallback_provider=chosen_cand.provider_name,
            fallback_model=chosen_cand.model_id,
            request_id=req_id,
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
    redacted_payload_ref = redacted_payload

    async def sse_generator() -> AsyncIterator[str]:
        from .database import SessionLocal

        unredactor = StreamUnredactor(engine, scope) if (masking_enabled and engine is not None) else None
        prompt_t = 0
        comp_t = 0
        total_t = 0
        cache_read = 0
        cache_write = 0
        stream_err: str | None = None

        def _process_chunk(chunk: dict[str, Any]) -> str | None:
            nonlocal prompt_t, comp_t, total_t, cache_read, cache_write
            usage = chunk.get("usage")
            if isinstance(usage, dict):
                prompt_t = int(usage.get("prompt_tokens") or prompt_t)
                comp_t = int(usage.get("completion_tokens") or comp_t)
                total_t = int(usage.get("total_tokens") or (prompt_t + comp_t))
                cr, cw = extract_cache_tokens(usage)
                cache_read = max(cache_read, cr)
                cache_write = max(cache_write, cw)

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
            gen_ms = max(1, total_ms - ttft_ms)
            tps = round(comp_t / (gen_ms / 1000.0), 1) if comp_t > 0 else None
            final_breakdown = analyze_prompt_context(
                redacted_payload_ref,
                cand_ref.model_id,
                actual_prompt_tokens=prompt_t if prompt_t > 0 else None,
            )
            eff_prompt = prompt_t or int(final_breakdown.get("tokens") or 0)
            eff_total = total_t or (eff_prompt + comp_t)
            with SessionLocal() as sdb:
                req_row = sdb.query(GatewayRequest).filter(GatewayRequest.id == req_id).first()
                if req_row:
                    req_row.final_provider_slug = cand_ref.provider_slug
                    req_row.final_model = cand_ref.model_id
                    req_row.prompt_tokens = eff_prompt
                    req_row.completion_tokens = comp_t
                    req_row.total_tokens = eff_total
                    req_row.cache_read_tokens = cache_read
                    req_row.cache_write_tokens = cache_write
                    req_row.context_window = int(final_breakdown.get("window") or lookup_context_window(cand_ref.model_id))
                    req_row.prompt_breakdown = final_breakdown
                    req_row.latency_ms = total_ms
                    req_row.ttft_ms = ttft_ms
                    req_row.tps = tps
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
                        key_row.total_tokens += eff_total
                        key_row.last_used_at = datetime.now(timezone.utc)
                sdb.commit()

    return headers, sse_generator()
