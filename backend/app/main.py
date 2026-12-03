from __future__ import annotations

import csv
import io
import re
import time
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from sqlalchemy import desc, func, text
from sqlalchemy.orm import Session, selectinload

from .alerts import alert_manager
from .balance import query_key_balance
from .config import CORS_ORIGINS
from .context_analyzer import compute_health, estimate_headroom_turns, lookup_context_window
from .crypto import encrypt_secret, generate_api_key, hash_api_key, mask_secret
from .database import Base, SessionLocal, engine, get_db
from .models import (
    AlertConfig,
    AlertLog,
    ApiKey,
    GatewayRequest,
    Provider,
    ProviderKey,
    RedactionConfig,
    RedactionRule,
    RouteGroup,
    RouteGroupMember,
)
from .redaction import (
    RedactionEngine,
    RedactionFailedError,
    compute_rules_version,
    redaction_scan_cache,
    redaction_store,
)
from .routing import (
    GatewayHttpError,
    RouteCandidate,
    call_upstream_non_stream,
    cooldown_tracker,
    execute_non_stream_chat,
    prepare_stream_chat,
    rate_limiter,
)
from .schemas import (
    AlertConfigOut,
    AlertConfigUpdate,
    AlertLogOut,
    ApiKeyCreate,
    ApiKeyCreatedOut,
    ApiKeyOut,
    ApiKeyUpdate,
    ContextSessionOut,
    ContextTurnPointOut,
    GatewayRequestOut,
    OverviewStatsOut,
    PlaygroundChatRequest,
    ProviderCreate,
    ProviderKeyCreate,
    ProviderKeyOut,
    ProviderKeyUpdate,
    ProviderOut,
    ProviderUpdate,
    RedactionConfigOut,
    RedactionConfigUpdate,
    RedactionMatchOut,
    RedactionRuleCreate,
    RedactionRuleOut,
    RedactionRuleUpdate,
    RedactionTestRequest,
    RedactionTestResponse,
    RouteGroupCreate,
    RouteGroupMemberOut,
    RouteGroupOut,
    RouteGroupUpdate,
    UsageContextOut,
    UsageFilterOptionsOut,
    UsageRequestsPageOut,
    UsageRequestsSummaryOut,
    UsageSeriesPointOut,
)
from .seed import seed_initial_data


def _ensure_sqlite_columns() -> None:
    """Idempotently add newly introduced columns to an existing SQLite DB."""
    migrations = [
        ("providers", "vendor", "VARCHAR(40) NOT NULL DEFAULT ''"),
        ("providers", "balance_url", "VARCHAR(500) NOT NULL DEFAULT ''"),
        ("providers", "balance_path", "VARCHAR(200) NOT NULL DEFAULT ''"),
        ("providers", "balance_token_encrypted", "TEXT NOT NULL DEFAULT ''"),
        ("providers", "balance_token_masked", "VARCHAR(64) NOT NULL DEFAULT ''"),
        ("providers", "key_routing", "VARCHAR(24) NOT NULL DEFAULT 'order'"),
        ("providers", "sink_on_429", "BOOLEAN NOT NULL DEFAULT 0"),
        ("providers", "low_balance_threshold", "FLOAT"),
        ("provider_keys", "weight", "INTEGER NOT NULL DEFAULT 1"),
        ("provider_keys", "request_count", "INTEGER NOT NULL DEFAULT 0"),
        ("provider_keys", "last_balance_numeric", "FLOAT"),
        ("alert_config", "alert_on_low_balance", "BOOLEAN NOT NULL DEFAULT 1"),
        ("route_groups", "semantic_pii_enabled", "BOOLEAN NOT NULL DEFAULT 0"),
        ("api_keys", "semantic_pii_enabled", "BOOLEAN NOT NULL DEFAULT 0"),
        ("redaction_config", "semantic_pii_url", "VARCHAR(500) NOT NULL DEFAULT ''"),
        ("redaction_rules", "validator", "VARCHAR(40) NOT NULL DEFAULT ''"),
        ("gateway_requests", "session_id", "VARCHAR(120) NOT NULL DEFAULT 'default'"),
        ("gateway_requests", "agent_name", "VARCHAR(80) NOT NULL DEFAULT ''"),
        ("gateway_requests", "cache_read_tokens", "INTEGER NOT NULL DEFAULT 0"),
        ("gateway_requests", "cache_write_tokens", "INTEGER NOT NULL DEFAULT 0"),
        ("gateway_requests", "context_window", "INTEGER NOT NULL DEFAULT 0"),
        ("gateway_requests", "prompt_breakdown", "JSON"),
        ("gateway_requests", "tps", "FLOAT"),
    ]
    with engine.begin() as conn:
        for table, col, ddl in migrations:
            existing = {row[1] for row in conn.execute(text(f"PRAGMA table_info({table})")).fetchall()}
            if existing and col not in existing:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}"))


@asynccontextmanager
async def lifespan(_app: FastAPI):
    Base.metadata.create_all(bind=engine)
    _ensure_sqlite_columns()
    with SessionLocal() as db:
        seed_initial_data(db)
    yield


app = FastAPI(
    title="Magpie Python Gateway",
    version="0.3.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in CORS_ORIGINS if o.strip()] or ["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Magpie-Request-Id", "X-Magpie-Provider", "X-Magpie-Model", "X-Magpie-Redactions"],
)


# --- Helpers ---

def _key_to_out(k: ProviderKey, low_threshold: float | None) -> ProviderKeyOut:
    is_low = (
        low_threshold is not None
        and k.last_balance_numeric is not None
        and k.last_balance_numeric <= low_threshold
    )
    return ProviderKeyOut(
        id=k.id,
        provider_id=k.provider_id,
        label=k.label,
        api_key_masked=k.api_key_masked,
        enabled=k.enabled,
        position=k.position,
        weight=k.weight,
        request_count=k.request_count,
        last_balance=k.last_balance,
        last_balance_numeric=k.last_balance_numeric,
        last_balance_detail=k.last_balance_detail,
        last_balance_error=k.last_balance_error,
        last_balance_at=k.last_balance_at,
        is_low_balance=is_low,
        in_cooldown=cooldown_tracker.key_has_cooldown(k.provider_id, k.id),
        created_at=k.created_at,
    )


def _provider_to_out(p: Provider) -> ProviderOut:
    sorted_keys = sorted(p.keys or [], key=lambda x: (x.position, x.id))
    primary_masked = sorted_keys[0].api_key_masked if sorted_keys else p.api_key_masked
    return ProviderOut(
        id=p.id,
        name=p.name,
        slug=p.slug,
        vendor=p.vendor or "",
        protocol=p.protocol,
        base_url=p.base_url,
        api_key_masked=primary_masked,
        has_api_key=bool(sorted_keys) or bool(p.api_key_encrypted),
        key_routing=p.key_routing or "order",
        sink_on_429=bool(p.sink_on_429),
        balance_url=p.balance_url or "",
        balance_path=p.balance_path or "",
        balance_token_masked=p.balance_token_masked or "",
        has_balance_token=bool(p.balance_token_encrypted),
        low_balance_threshold=p.low_balance_threshold,
        keys=[_key_to_out(k, p.low_balance_threshold) for k in sorted_keys],
        models=list(p.models or []),
        enabled=p.enabled,
        timeout_seconds=p.timeout_seconds,
        extra_config=dict(p.extra_config or {}),
        in_cooldown=cooldown_tracker.provider_has_cooldown(p.id),
        created_at=p.created_at,
        updated_at=p.updated_at,
    )


def _group_to_out(g: RouteGroup) -> RouteGroupOut:
    return RouteGroupOut(
        id=g.id,
        name=g.name,
        slug=g.slug,
        description=g.description,
        strategy=g.strategy,
        enabled=g.enabled,
        semantic_pii_enabled=bool(g.semantic_pii_enabled),
        members=[
            RouteGroupMemberOut(
                id=m.id,
                provider_id=m.provider_id,
                provider_slug=m.provider.slug if m.provider else "",
                provider_name=m.provider.name if m.provider else "",
                model_id=m.model_id,
                weight=m.weight,
                position=m.position,
                enabled=m.enabled,
            )
            for m in sorted(g.members, key=lambda x: x.position)
        ],
        created_at=g.created_at,
        updated_at=g.updated_at,
    )


def _authenticate_gateway_key(
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> ApiKey:
    raw = ""
    if authorization and authorization.lower().startswith("bearer "):
        raw = authorization[7:].strip()
    elif x_api_key:
        raw = x_api_key.strip()

    if not raw:
        raise HTTPException(
            status_code=401,
            detail={"error": {"message": "Missing Authorization Bearer API key", "type": "authentication_error"}},
        )

    key_hash = hash_api_key(raw)
    api_key = db.query(ApiKey).filter(ApiKey.key_hash == key_hash).first()
    if api_key is None or not api_key.enabled:
        raise HTTPException(
            status_code=401,
            detail={"error": {"message": "Invalid or disabled gateway API key", "type": "authentication_error"}},
        )

    if not rate_limiter.check_and_record(api_key.id, api_key.rate_limit_rpm):
        raise HTTPException(
            status_code=429,
            detail={"error": {"message": f"Rate limit exceeded ({api_key.rate_limit_rpm} RPM)", "type": "rate_limit_error"}},
        )
    return api_key


# --- Health ---

@app.get("/health")
def health():
    return {"status": "ok", "service": "magpie-python-gateway", "version": "0.1.0"}


# =============================================================================
# OpenAI-Compatible Gateway Endpoints (/v1/*)
# =============================================================================

@app.get("/v1/models")
def list_v1_models(
    api_key: ApiKey = Depends(_authenticate_gateway_key),
    db: Session = Depends(get_db),
):
    allowed = set(api_key.allowed_groups or [])
    items: list[dict[str, Any]] = []
    now = int(time.time())

    groups = db.query(RouteGroup).filter(RouteGroup.enabled.is_(True)).all()
    for g in groups:
        if allowed and g.slug not in allowed:
            continue
        items.append(
            {
                "id": g.slug,
                "object": "model",
                "created": now,
                "owned_by": f"group:{g.strategy}",
            }
        )

    if not allowed:
        providers = db.query(Provider).filter(Provider.enabled.is_(True)).all()
        for p in providers:
            for m in p.models or []:
                items.append(
                    {
                        "id": f"{p.slug}/{m}",
                        "object": "model",
                        "created": now,
                        "owned_by": p.slug,
                    }
                )

    return {"object": "list", "data": items}


@app.post("/v1/chat/completions")
async def chat_completions(
    request: Request,
    x_session_id: str | None = Header(default=None),
    x_agent_name: str | None = Header(default=None),
    api_key: ApiKey = Depends(_authenticate_gateway_key),
    db: Session = Depends(get_db),
):
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse(
            status_code=400,
            content={"error": {"message": "Invalid JSON request body", "type": "invalid_request_error"}},
        )

    if not isinstance(payload, dict) or not payload.get("model") or not isinstance(payload.get("messages"), list):
        return JSONResponse(
            status_code=400,
            content={"error": {"message": "Fields 'model' and 'messages' are required", "type": "invalid_request_error"}},
        )

    session_id = x_session_id or "default"
    agent_name = (x_agent_name or "").strip()
    is_stream = bool(payload.get("stream", False))

    try:
        if is_stream:
            headers, generator = await prepare_stream_chat(db, payload, api_key, session_id, agent_name)
            return StreamingResponse(
                generator,
                media_type="text/event-stream",
                headers={
                    **headers,
                    "Cache-Control": "no-cache",
                    "Connection": "keep-alive",
                },
            )
        result = await execute_non_stream_chat(db, payload, api_key, session_id, agent_name)
        return JSONResponse(
            status_code=200,
            content=result["response"],
            headers={
                "X-Magpie-Request-Id": result["request_id"],
                "X-Magpie-Provider": result["provider_slug"],
                "X-Magpie-Model": result["model_id"],
                "X-Magpie-Redactions": str(result["redaction_count"]),
            },
        )
    except GatewayHttpError as exc:
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"message": exc.message, "type": exc.error_type}},
        )


# =============================================================================
# Admin Control Plane API (/api/admin/*)
# =============================================================================

@app.get("/api/admin/overview", response_model=OverviewStatsOut)
def get_overview(db: Session = Depends(get_db)):
    providers_total = db.query(func.count(Provider.id)).scalar() or 0
    providers_enabled = db.query(func.count(Provider.id)).filter(Provider.enabled.is_(True)).scalar() or 0
    groups_total = db.query(func.count(RouteGroup.id)).scalar() or 0
    keys_total = db.query(func.count(ApiKey.id)).scalar() or 0
    keys_enabled = db.query(func.count(ApiKey.id)).filter(ApiKey.enabled.is_(True)).scalar() or 0

    requests_total = db.query(func.count(GatewayRequest.id)).scalar() or 0
    requests_succeeded = (
        db.query(func.count(GatewayRequest.id)).filter(GatewayRequest.status == "succeeded").scalar() or 0
    )
    requests_failed = (
        db.query(func.count(GatewayRequest.id)).filter(GatewayRequest.status != "succeeded").scalar() or 0
    )
    total_tokens = db.query(func.coalesce(func.sum(GatewayRequest.total_tokens), 0)).scalar() or 0
    total_redactions = db.query(func.coalesce(func.sum(GatewayRequest.redaction_count), 0)).scalar() or 0
    avg_latency = db.query(func.coalesce(func.avg(GatewayRequest.latency_ms), 0)).scalar() or 0
    cfg = db.query(RedactionConfig).filter(RedactionConfig.id == 1).first()

    return OverviewStatsOut(
        providers_total=providers_total,
        providers_enabled=providers_enabled,
        groups_total=groups_total,
        keys_total=keys_total,
        keys_enabled=keys_enabled,
        requests_total=requests_total,
        requests_succeeded=requests_succeeded,
        requests_failed=requests_failed,
        total_tokens=int(total_tokens),
        total_redactions=int(total_redactions),
        avg_latency_ms=int(avg_latency),
        masking_enabled=bool(cfg.enabled) if cfg else False,
    )


# --- Providers ---

@app.get("/api/admin/providers", response_model=list[ProviderOut])
def list_providers(db: Session = Depends(get_db)):
    rows = db.query(Provider).options(selectinload(Provider.keys)).order_by(Provider.id.asc()).all()
    return [_provider_to_out(p) for p in rows]


@app.post("/api/admin/providers", response_model=ProviderOut, status_code=201)
def create_provider(body: ProviderCreate, db: Session = Depends(get_db)):
    if db.query(Provider).filter(Provider.slug == body.slug).first():
        raise HTTPException(status_code=409, detail=f"Provider slug '{body.slug}' already exists")

    raw_primary = body.api_key.strip()
    raw_bal_token = body.balance_token.strip()
    p = Provider(
        name=body.name,
        slug=body.slug,
        vendor=body.vendor.strip().lower(),
        protocol=body.protocol,
        base_url=body.base_url.strip(),
        api_key_encrypted=encrypt_secret(raw_primary) if raw_primary else "",
        api_key_masked=mask_secret(raw_primary) if raw_primary else "",
        key_routing=body.key_routing,
        sink_on_429=body.sink_on_429,
        balance_url=body.balance_url.strip(),
        balance_path=body.balance_path.strip(),
        balance_token_encrypted=encrypt_secret(raw_bal_token) if raw_bal_token else "",
        balance_token_masked=mask_secret(raw_bal_token) if raw_bal_token else "",
        low_balance_threshold=body.low_balance_threshold,
        models=[m.strip() for m in body.models if m.strip()],
        enabled=body.enabled,
        timeout_seconds=body.timeout_seconds,
        extra_config=body.extra_config,
    )
    db.add(p)
    db.flush()

    if body.keys:
        for idx, k in enumerate(body.keys):
            raw_k = k.api_key.strip()
            if not raw_k:
                continue
            db.add(
                ProviderKey(
                    provider_id=p.id,
                    label=k.label.strip(),
                    api_key_encrypted=encrypt_secret(raw_k),
                    api_key_masked=mask_secret(raw_k),
                    enabled=k.enabled,
                    position=idx,
                    weight=k.weight,
                )
            )
    elif raw_primary:
        db.add(
            ProviderKey(
                provider_id=p.id,
                label="Primary",
                api_key_encrypted=encrypt_secret(raw_primary),
                api_key_masked=mask_secret(raw_primary),
                enabled=True,
                position=0,
                weight=1,
            )
        )

    db.commit()
    p = db.query(Provider).options(selectinload(Provider.keys)).filter(Provider.id == p.id).first()
    return _provider_to_out(p)


@app.put("/api/admin/providers/{provider_id}", response_model=ProviderOut)
def update_provider(provider_id: int, body: ProviderUpdate, db: Session = Depends(get_db)):
    p = db.query(Provider).options(selectinload(Provider.keys)).filter(Provider.id == provider_id).first()
    if not p:
        raise HTTPException(status_code=404, detail="Provider not found")
    if body.name is not None:
        p.name = body.name
    if body.vendor is not None:
        p.vendor = body.vendor.strip().lower()
    if body.protocol is not None:
        p.protocol = body.protocol
    if body.base_url is not None:
        p.base_url = body.base_url.strip()
    if body.api_key is not None and body.api_key.strip():
        raw_k = body.api_key.strip()
        p.api_key_encrypted = encrypt_secret(raw_k)
        p.api_key_masked = mask_secret(raw_k)
        if p.keys:
            first_k = sorted(p.keys, key=lambda x: (x.position, x.id))[0]
            first_k.api_key_encrypted = encrypt_secret(raw_k)
            first_k.api_key_masked = mask_secret(raw_k)
        else:
            db.add(
                ProviderKey(
                    provider_id=p.id,
                    label="Primary",
                    api_key_encrypted=encrypt_secret(raw_k),
                    api_key_masked=mask_secret(raw_k),
                    enabled=True,
                    position=0,
                    weight=1,
                )
            )
    if body.key_routing is not None:
        p.key_routing = body.key_routing
    if body.sink_on_429 is not None:
        p.sink_on_429 = body.sink_on_429
    if body.balance_url is not None:
        p.balance_url = body.balance_url.strip()
    if body.balance_path is not None:
        p.balance_path = body.balance_path.strip()
    if body.balance_token is not None and body.balance_token.strip():
        raw_bt = body.balance_token.strip()
        p.balance_token_encrypted = encrypt_secret(raw_bt)
        p.balance_token_masked = mask_secret(raw_bt)
    if "low_balance_threshold" in body.model_fields_set:
        p.low_balance_threshold = body.low_balance_threshold
    if body.models is not None:
        p.models = [m.strip() for m in body.models if m.strip()]
    if body.enabled is not None:
        p.enabled = body.enabled
    if body.timeout_seconds is not None:
        p.timeout_seconds = body.timeout_seconds
    if body.extra_config is not None:
        p.extra_config = body.extra_config
    cooldown_tracker.clear_provider(p.id)
    db.commit()
    p = db.query(Provider).options(selectinload(Provider.keys)).filter(Provider.id == p.id).first()
    return _provider_to_out(p)


@app.post("/api/admin/providers/{provider_id}/keys", response_model=ProviderKeyOut, status_code=201)
def add_provider_key(provider_id: int, body: ProviderKeyCreate, db: Session = Depends(get_db)):
    p = db.query(Provider).options(selectinload(Provider.keys)).filter(Provider.id == provider_id).first()
    if not p:
        raise HTTPException(status_code=404, detail="Provider not found")
    raw_k = body.api_key.strip()
    next_pos = max((k.position for k in p.keys), default=-1) + 1
    row = ProviderKey(
        provider_id=p.id,
        label=body.label.strip(),
        api_key_encrypted=encrypt_secret(raw_k),
        api_key_masked=mask_secret(raw_k),
        enabled=body.enabled,
        position=next_pos,
        weight=body.weight,
    )
    db.add(row)
    if not p.api_key_encrypted:
        p.api_key_encrypted = row.api_key_encrypted
        p.api_key_masked = row.api_key_masked
    db.commit()
    db.refresh(row)
    return _key_to_out(row, p.low_balance_threshold)


@app.put("/api/admin/providers/{provider_id}/keys/{key_id}", response_model=ProviderKeyOut)
def update_provider_key(provider_id: int, key_id: int, body: ProviderKeyUpdate, db: Session = Depends(get_db)):
    p = db.query(Provider).filter(Provider.id == provider_id).first()
    if not p:
        raise HTTPException(status_code=404, detail="Provider not found")
    row = db.query(ProviderKey).filter(ProviderKey.id == key_id, ProviderKey.provider_id == provider_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="Provider key not found")
    if body.label is not None:
        row.label = body.label.strip()
    # Replace-only: plaintext is never returned, only overwritten when a new non-empty value is submitted
    if body.api_key is not None and body.api_key.strip():
        raw_k = body.api_key.strip()
        row.api_key_encrypted = encrypt_secret(raw_k)
        row.api_key_masked = mask_secret(raw_k)
    if body.enabled is not None:
        row.enabled = body.enabled
    if body.weight is not None:
        row.weight = body.weight
    if body.position is not None:
        row.position = body.position
    cooldown_tracker.clear_provider(provider_id)
    db.commit()
    db.refresh(row)
    return _key_to_out(row, p.low_balance_threshold)


@app.delete("/api/admin/providers/{provider_id}/keys/{key_id}")
def delete_provider_key(provider_id: int, key_id: int, db: Session = Depends(get_db)):
    row = db.query(ProviderKey).filter(ProviderKey.id == key_id, ProviderKey.provider_id == provider_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="Provider key not found")
    db.delete(row)
    db.commit()
    return {"deleted": True}


@app.post("/api/admin/providers/{provider_id}/balance")
async def check_provider_balance(provider_id: int, db: Session = Depends(get_db)):
    p = db.query(Provider).options(selectinload(Provider.keys)).filter(Provider.id == provider_id).first()
    if not p:
        raise HTTPException(status_code=404, detail="Provider not found")
    if not p.keys:
        raise HTTPException(status_code=400, detail="Provider has no API keys configured")

    results = []
    for k in sorted(p.keys, key=lambda x: (x.position, x.id)):
        res = await query_key_balance(p, k)
        results.append(
            {
                "key_id": k.id,
                "label": k.label,
                "masked": k.api_key_masked,
                "ok": res.ok,
                "balance": res.balance,
                "numeric": res.numeric,
                "detail": res.detail,
                "error": res.error,
                "low_balance_triggered": res.low_balance_triggered,
            }
        )
    db.commit()
    return {"provider_id": p.id, "results": results}


@app.post("/api/admin/providers/{provider_id}/keys/{key_id}/balance")
async def check_single_key_balance(provider_id: int, key_id: int, db: Session = Depends(get_db)):
    p = db.query(Provider).filter(Provider.id == provider_id).first()
    if not p:
        raise HTTPException(status_code=404, detail="Provider not found")
    k = db.query(ProviderKey).filter(ProviderKey.id == key_id, ProviderKey.provider_id == provider_id).first()
    if not k:
        raise HTTPException(status_code=404, detail="Provider key not found")
    res = await query_key_balance(p, k)
    db.commit()
    return {
        "key_id": k.id,
        "label": k.label,
        "masked": k.api_key_masked,
        "ok": res.ok,
        "balance": res.balance,
        "numeric": res.numeric,
        "detail": res.detail,
        "error": res.error,
        "low_balance_triggered": res.low_balance_triggered,
    }


@app.delete("/api/admin/providers/{provider_id}")
def delete_provider(provider_id: int, db: Session = Depends(get_db)):
    p = db.query(Provider).filter(Provider.id == provider_id).first()
    if not p:
        raise HTTPException(status_code=404, detail="Provider not found")
    db.delete(p)
    db.commit()
    return {"deleted": True}


@app.post("/api/admin/providers/{provider_id}/test")
async def test_provider(provider_id: int, db: Session = Depends(get_db)):
    p = db.query(Provider).options(selectinload(Provider.keys)).filter(Provider.id == provider_id).first()
    if not p:
        raise HTTPException(status_code=404, detail="Provider not found")
    model_id = p.models[0] if p.models else "gpt-4o-mini"
    enabled_keys = [k for k in sorted(p.keys or [], key=lambda x: (x.position, x.id)) if k.enabled]
    key_enc = enabled_keys[0].api_key_encrypted if enabled_keys else p.api_key_encrypted
    cand = RouteCandidate(
        provider_id=p.id,
        provider_slug=p.slug,
        provider_name=p.name,
        protocol=p.protocol,
        base_url=p.base_url,
        api_key_encrypted=key_enc,
        timeout_seconds=min(15.0, p.timeout_seconds),
        extra_config=p.extra_config or {},
        model_id=model_id,
        vendor=p.vendor or "",
    )
    started = time.perf_counter()
    try:
        resp = await call_upstream_non_stream(
            cand,
            {"model": model_id, "messages": [{"role": "user", "content": "Reply with OK"}], "max_tokens": 16},
        )
        ms = int((time.perf_counter() - started) * 1000)
        cooldown_tracker.clear_provider(p.id)
        content = ""
        if resp.get("choices"):
            content = (resp["choices"][0].get("message") or {}).get("content") or ""
        return {"ok": True, "latency_ms": ms, "model": model_id, "preview": content[:160]}
    except Exception as exc:
        ms = int((time.perf_counter() - started) * 1000)
        return {"ok": False, "latency_ms": ms, "model": model_id, "error": str(exc)[:300]}


# --- Route Groups ---

@app.get("/api/admin/groups", response_model=list[RouteGroupOut])
def list_groups(db: Session = Depends(get_db)):
    groups = (
        db.query(RouteGroup)
        .options(selectinload(RouteGroup.members).selectinload(RouteGroupMember.provider))
        .order_by(RouteGroup.id.asc())
        .all()
    )
    return [_group_to_out(g) for g in groups]


@app.post("/api/admin/groups", response_model=RouteGroupOut, status_code=201)
def create_group(body: RouteGroupCreate, db: Session = Depends(get_db)):
    if db.query(RouteGroup).filter(RouteGroup.slug == body.slug).first():
        raise HTTPException(status_code=409, detail=f"Route group slug '{body.slug}' already exists")
    g = RouteGroup(
        name=body.name,
        slug=body.slug,
        description=body.description,
        strategy=body.strategy,
        enabled=body.enabled,
        semantic_pii_enabled=body.semantic_pii_enabled,
    )
    for idx, m in enumerate(body.members):
        if not db.query(Provider).filter(Provider.id == m.provider_id).first():
            raise HTTPException(status_code=400, detail=f"Provider id {m.provider_id} does not exist")
        g.members.append(
            RouteGroupMember(
                provider_id=m.provider_id,
                model_id=m.model_id,
                weight=m.weight,
                position=m.position if m.position else idx,
                enabled=m.enabled,
            )
        )
    db.add(g)
    db.commit()
    g = (
        db.query(RouteGroup)
        .options(selectinload(RouteGroup.members).selectinload(RouteGroupMember.provider))
        .filter(RouteGroup.id == g.id)
        .first()
    )
    return _group_to_out(g)


@app.put("/api/admin/groups/{group_id}", response_model=RouteGroupOut)
def update_group(group_id: int, body: RouteGroupUpdate, db: Session = Depends(get_db)):
    g = (
        db.query(RouteGroup)
        .options(selectinload(RouteGroup.members).selectinload(RouteGroupMember.provider))
        .filter(RouteGroup.id == group_id)
        .first()
    )
    if not g:
        raise HTTPException(status_code=404, detail="Route group not found")
    if body.name is not None:
        g.name = body.name
    if body.description is not None:
        g.description = body.description
    if body.strategy is not None:
        g.strategy = body.strategy
    if body.enabled is not None:
        g.enabled = body.enabled
    if body.semantic_pii_enabled is not None:
        g.semantic_pii_enabled = body.semantic_pii_enabled
    if body.members is not None:
        g.members.clear()
        db.flush()
        for idx, m in enumerate(body.members):
            if not db.query(Provider).filter(Provider.id == m.provider_id).first():
                raise HTTPException(status_code=400, detail=f"Provider id {m.provider_id} does not exist")
            g.members.append(
                RouteGroupMember(
                    provider_id=m.provider_id,
                    model_id=m.model_id,
                    weight=m.weight,
                    position=idx,
                    enabled=m.enabled,
                )
            )
    db.commit()
    g = (
        db.query(RouteGroup)
        .options(selectinload(RouteGroup.members).selectinload(RouteGroupMember.provider))
        .filter(RouteGroup.id == g.id)
        .first()
    )
    return _group_to_out(g)


@app.delete("/api/admin/groups/{group_id}")
def delete_group(group_id: int, db: Session = Depends(get_db)):
    g = db.query(RouteGroup).filter(RouteGroup.id == group_id).first()
    if not g:
        raise HTTPException(status_code=404, detail="Route group not found")
    db.delete(g)
    db.commit()
    return {"deleted": True}


# --- API Keys ---

@app.get("/api/admin/keys", response_model=list[ApiKeyOut])
def list_api_keys(db: Session = Depends(get_db)):
    return db.query(ApiKey).order_by(ApiKey.id.desc()).all()


@app.post("/api/admin/keys", response_model=ApiKeyCreatedOut, status_code=201)
def create_api_key(body: ApiKeyCreate, db: Session = Depends(get_db)):
    raw_key, prefix, key_hash = generate_api_key()
    row = ApiKey(
        name=body.name,
        key_prefix=prefix,
        key_hash=key_hash,
        enabled=body.enabled,
        allowed_groups=body.allowed_groups,
        rate_limit_rpm=body.rate_limit_rpm,
        semantic_pii_enabled=body.semantic_pii_enabled,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return ApiKeyCreatedOut(
        id=row.id,
        name=row.name,
        key_prefix=row.key_prefix,
        enabled=row.enabled,
        allowed_groups=row.allowed_groups,
        rate_limit_rpm=row.rate_limit_rpm,
        semantic_pii_enabled=bool(row.semantic_pii_enabled),
        total_requests=row.total_requests,
        total_tokens=row.total_tokens,
        last_used_at=row.last_used_at,
        created_at=row.created_at,
        raw_key=raw_key,
    )


@app.put("/api/admin/keys/{key_id}", response_model=ApiKeyOut)
def update_api_key(key_id: int, body: ApiKeyUpdate, db: Session = Depends(get_db)):
    row = db.query(ApiKey).filter(ApiKey.id == key_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="API key not found")
    if body.name is not None:
        row.name = body.name
    if body.allowed_groups is not None:
        row.allowed_groups = body.allowed_groups
    if body.rate_limit_rpm is not None:
        row.rate_limit_rpm = body.rate_limit_rpm
    if body.enabled is not None:
        row.enabled = body.enabled
    if body.semantic_pii_enabled is not None:
        row.semantic_pii_enabled = body.semantic_pii_enabled
    db.commit()
    db.refresh(row)
    return row


@app.delete("/api/admin/keys/{key_id}")
def delete_api_key(key_id: int, db: Session = Depends(get_db)):
    row = db.query(ApiKey).filter(ApiKey.id == key_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="API key not found")
    db.delete(row)
    db.commit()
    return {"deleted": True}


# --- Privacy Masking / Redaction ---

def _build_masking_config_out(db: Session, cfg: RedactionConfig | None) -> RedactionConfigOut:
    rules = db.query(RedactionRule).filter(RedactionRule.enabled.is_(True)).all()
    rule_dicts = [
        {
            "name": r.name,
            "pattern": r.pattern,
            "placeholder_prefix": r.placeholder_prefix,
            "validator": r.validator or "",
            "enabled": r.enabled,
        }
        for r in rules
    ]
    semantic_url = (cfg.semantic_pii_url or "") if cfg else ""
    cstats = redaction_scan_cache.stats()
    return RedactionConfigOut(
        enabled=cfg.enabled if cfg else True,
        fail_closed=cfg.fail_closed if cfg else True,
        ttl_seconds=cfg.ttl_seconds if cfg else 3600,
        semantic_pii_url=semantic_url,
        active_mappings=redaction_store.active_count(),
        cache_hits=cstats["hits"],
        cache_misses=cstats["misses"],
        cache_entries=cstats["entries"],
        rules_version=compute_rules_version(rule_dicts, semantic_url),
    )


@app.get("/api/admin/masking/config", response_model=RedactionConfigOut)
def get_masking_config(db: Session = Depends(get_db)):
    cfg = db.query(RedactionConfig).filter(RedactionConfig.id == 1).first()
    return _build_masking_config_out(db, cfg)


@app.put("/api/admin/masking/config", response_model=RedactionConfigOut)
def update_masking_config(body: RedactionConfigUpdate, db: Session = Depends(get_db)):
    cfg = db.query(RedactionConfig).filter(RedactionConfig.id == 1).first()
    if body.enabled is not None:
        cfg.enabled = body.enabled
    if body.fail_closed is not None:
        cfg.fail_closed = body.fail_closed
    if body.ttl_seconds is not None:
        cfg.ttl_seconds = body.ttl_seconds
    if body.semantic_pii_url is not None:
        cfg.semantic_pii_url = body.semantic_pii_url.strip()
    db.commit()
    db.refresh(cfg)
    return _build_masking_config_out(db, cfg)


@app.post("/api/admin/masking/cache/clear")
def clear_masking_cache():
    redaction_scan_cache.clear()
    return {"cleared": True}


@app.get("/api/admin/masking/rules", response_model=list[RedactionRuleOut])
def list_masking_rules(db: Session = Depends(get_db)):
    return db.query(RedactionRule).order_by(RedactionRule.is_builtin.desc(), RedactionRule.id.asc()).all()


@app.post("/api/admin/masking/rules", response_model=RedactionRuleOut, status_code=201)
def create_masking_rule(body: RedactionRuleCreate, db: Session = Depends(get_db)):
    try:
        re.compile(body.pattern)
    except re.error as exc:
        raise HTTPException(status_code=400, detail=f"Invalid regular expression: {exc}")
    rule = RedactionRule(
        name=body.name,
        category=body.category,
        pattern=body.pattern,
        placeholder_prefix=body.placeholder_prefix.upper(),
        validator=body.validator,
        enabled=body.enabled,
        is_builtin=False,
        description=body.description,
    )
    db.add(rule)
    db.commit()
    db.refresh(rule)
    return rule


@app.put("/api/admin/masking/rules/{rule_id}", response_model=RedactionRuleOut)
def update_masking_rule(rule_id: int, body: RedactionRuleUpdate, db: Session = Depends(get_db)):
    rule = db.query(RedactionRule).filter(RedactionRule.id == rule_id).first()
    if not rule:
        raise HTTPException(status_code=404, detail="Redaction rule not found")
    if body.pattern is not None:
        try:
            re.compile(body.pattern)
        except re.error as exc:
            raise HTTPException(status_code=400, detail=f"Invalid regular expression: {exc}")
        rule.pattern = body.pattern
    if body.name is not None:
        rule.name = body.name
    if body.category is not None:
        rule.category = body.category
    if body.placeholder_prefix is not None:
        rule.placeholder_prefix = body.placeholder_prefix.upper()
    if body.validator is not None:
        rule.validator = body.validator
    if body.enabled is not None:
        rule.enabled = body.enabled
    if body.description is not None:
        rule.description = body.description
    db.commit()
    db.refresh(rule)
    return rule


@app.delete("/api/admin/masking/rules/{rule_id}")
def delete_masking_rule(rule_id: int, db: Session = Depends(get_db)):
    rule = db.query(RedactionRule).filter(RedactionRule.id == rule_id).first()
    if not rule:
        raise HTTPException(status_code=404, detail="Redaction rule not found")
    db.delete(rule)
    db.commit()
    return {"deleted": True}


@app.post("/api/admin/masking/test", response_model=RedactionTestResponse)
def test_masking(body: RedactionTestRequest, db: Session = Depends(get_db)):
    cfg = db.query(RedactionConfig).filter(RedactionConfig.id == 1).first()
    rules = db.query(RedactionRule).filter(RedactionRule.enabled.is_(True)).all()
    try:
        engine = RedactionEngine(
            rules=[
                {
                    "name": r.name,
                    "category": r.category,
                    "pattern": r.pattern,
                    "placeholder_prefix": r.placeholder_prefix,
                    "validator": r.validator or "",
                    "enabled": r.enabled,
                }
                for r in rules
            ],
            hmac_salt=cfg.hmac_salt if cfg else "sandbox-salt",
            ttl_seconds=cfg.ttl_seconds if cfg else 3600,
            fail_closed=cfg.fail_closed if cfg else True,
            semantic_pii_url=(cfg.semantic_pii_url or "") if cfg else "",
        )
        scope = f"sandbox:{body.session_id}"
        redacted, matches, cache_hit = engine.redact_text_with_meta(
            body.text, scope, use_semantic_pii=body.use_semantic_pii
        )
        restored = engine.unredact_text(redacted, scope)
    except RedactionFailedError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    return RedactionTestResponse(
        original=body.text,
        redacted=redacted,
        restored=restored,
        redaction_count=len(matches),
        cache_hit=cache_hit,
        semantic_used=body.use_semantic_pii,
        matches=[
            RedactionMatchOut(
                rule_name=m.rule_name,
                category=m.category,
                placeholder=m.placeholder,
                original_preview=m.original_preview,
                layer=m.layer,
            )
            for m in matches
        ],
    )


# --- Usage Ledger (Requests & Context) ---

def _period_cutoff(period: str) -> datetime | None:
    now = datetime.now(timezone.utc)
    p = (period or "7d").lower()
    if p == "24h":
        return now - timedelta(hours=24)
    if p == "7d":
        return now - timedelta(days=7)
    if p == "30d":
        return now - timedelta(days=30)
    return None


def _filter_requests_rows(
    db: Session,
    period: str = "7d",
    status: str = "all",
    provider: str = "",
    model: str = "",
    api_key: str = "",
    agent: str = "",
    session_id: str = "",
    search: str = "",
) -> tuple[list[GatewayRequest], list[GatewayRequest]]:
    """Return (period_rows, filtered_rows) ordered newest-first."""
    cutoff = _period_cutoff(period)
    q = db.query(GatewayRequest).options(selectinload(GatewayRequest.attempts))
    if cutoff is not None:
        q = q.filter(GatewayRequest.created_at >= cutoff)
    period_rows = q.order_by(desc(GatewayRequest.created_at)).limit(2000).all()

    st = (status or "all").lower()
    prov = (provider or "").strip().lower()
    mod = (model or "").strip().lower()
    key = (api_key or "").strip().lower()
    ag = (agent or "").strip().lower()
    sess = (session_id or "").strip().lower()
    kw = (search or "").strip().lower()

    filtered: list[GatewayRequest] = []
    for r in period_rows:
        if st == "succeeded" and r.status != "succeeded":
            continue
        if st == "failed" and r.status != "failed":
            continue
        if st == "blocked" and r.status != "blocked":
            continue
        if st == "retried" and len(r.attempts or []) <= 1:
            continue
        if prov and (r.final_provider_slug or "").lower() != prov:
            continue
        if mod and mod not in (r.requested_model or "").lower() and mod not in (r.final_model or "").lower():
            continue
        if key and (r.api_key_name or "").lower() != key:
            continue
        if ag and (r.agent_name or r.api_key_name or "").lower() != ag:
            continue
        if sess and (r.session_id or "").lower() != sess:
            continue
        if kw:
            haystack = " ".join(
                [
                    r.id or "",
                    r.requested_model or "",
                    r.final_model or "",
                    r.final_provider_slug or "",
                    r.resolved_group or "",
                    r.api_key_name or "",
                    r.agent_name or "",
                    r.session_id or "",
                    r.error_message or "",
                ]
            ).lower()
            if kw not in haystack:
                continue
        filtered.append(r)
    return period_rows, filtered


@app.get("/api/admin/usage/requests", response_model=UsageRequestsPageOut)
def list_usage_requests(
    period: str = "7d",
    status: str = "all",
    provider: str = "",
    model: str = "",
    api_key: str = "",
    agent: str = "",
    session_id: str = "",
    search: str = "",
    page: int = 1,
    page_size: int = 25,
    db: Session = Depends(get_db),
):
    period_rows, filtered = _filter_requests_rows(
        db,
        period=period,
        status=status,
        provider=provider,
        model=model,
        api_key=api_key,
        agent=agent,
        session_id=session_id,
        search=search,
    )

    page = max(1, page)
    page_size = max(1, min(100, page_size))
    total = len(filtered)
    start = (page - 1) * page_size
    page_items = filtered[start : start + page_size]

    # Summary KPIs over filtered rows
    succeeded = sum(1 for r in filtered if r.status == "succeeded")
    failed = sum(1 for r in filtered if r.status == "failed")
    blocked = sum(1 for r in filtered if r.status == "blocked")
    retried = sum(1 for r in filtered if len(r.attempts or []) > 1)
    prompt_tokens = sum(r.prompt_tokens or 0 for r in filtered)
    completion_tokens = sum(r.completion_tokens or 0 for r in filtered)
    total_tokens = sum(r.total_tokens or 0 for r in filtered)
    cache_read = sum(r.cache_read_tokens or 0 for r in filtered)
    cache_write = sum(r.cache_write_tokens or 0 for r in filtered)
    cache_denom = prompt_tokens + cache_read + cache_write
    cache_hit_rate = round(cache_read / cache_denom, 4) if (cache_denom > 0 and (cache_read > 0 or cache_write > 0)) else None
    total_redactions = sum(r.redaction_count or 0 for r in filtered)
    avg_latency = int(round(sum(r.latency_ms or 0 for r in filtered) / total)) if total > 0 else 0
    ttfts = [r.ttft_ms for r in filtered if r.ttft_ms is not None]
    avg_ttft = int(round(sum(ttfts) / len(ttfts))) if ttfts else None
    tps_vals = [r.tps for r in filtered if r.tps is not None and r.tps > 0]
    avg_tps = round(sum(tps_vals) / len(tps_vals), 1) if tps_vals else None

    # Time series buckets (hour for 24h, day for 7d/30d/all)
    bucket_unit = "hour" if (period or "").lower() == "24h" else "day"
    buckets: dict[str, dict[str, int]] = defaultdict(
        lambda: {"requests": 0, "failed": 0, "prompt_tokens": 0, "completion_tokens": 0, "cache_read_tokens": 0, "total_tokens": 0}
    )
    for r in filtered:
        dt = r.created_at
        if dt is None:
            continue
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        key_str = dt.strftime("%m-%d %H:00") if bucket_unit == "hour" else dt.strftime("%Y-%m-%d")
        b = buckets[key_str]
        b["requests"] += 1
        if r.status != "succeeded":
            b["failed"] += 1
        b["prompt_tokens"] += r.prompt_tokens or 0
        b["completion_tokens"] += r.completion_tokens or 0
        b["cache_read_tokens"] += r.cache_read_tokens or 0
        b["total_tokens"] += r.total_tokens or 0

    series = [
        UsageSeriesPointOut(bucket=k, **v)
        for k, v in sorted(buckets.items(), key=lambda kv: kv[0])
    ]

    # Distinct filter dropdown options from the full period
    providers_set = sorted({r.final_provider_slug for r in period_rows if r.final_provider_slug})
    models_set = sorted({r.requested_model for r in period_rows if r.requested_model})
    keys_set = sorted({r.api_key_name for r in period_rows if r.api_key_name})
    agents_set = sorted({(r.agent_name or r.api_key_name) for r in period_rows if (r.agent_name or r.api_key_name)})

    return UsageRequestsPageOut(
        period=period,
        page=page,
        page_size=page_size,
        total=total,
        items=page_items,
        summary=UsageRequestsSummaryOut(
            total_requests=total,
            succeeded=succeeded,
            failed=failed,
            blocked=blocked,
            retried=retried,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            cache_read_tokens=cache_read,
            cache_write_tokens=cache_write,
            cache_hit_rate=cache_hit_rate,
            total_redactions=total_redactions,
            avg_latency_ms=avg_latency,
            avg_ttft_ms=avg_ttft,
            avg_tps=avg_tps,
        ),
        bucket_unit=bucket_unit,
        series=series,
        filters=UsageFilterOptionsOut(
            providers=providers_set,
            models=models_set,
            api_keys=keys_set,
            agents=agents_set,
        ),
    )


@app.get("/api/admin/usage/requests/export")
def export_usage_requests_csv(
    period: str = "7d",
    status: str = "all",
    provider: str = "",
    model: str = "",
    api_key: str = "",
    agent: str = "",
    session_id: str = "",
    search: str = "",
    db: Session = Depends(get_db),
):
    _, filtered = _filter_requests_rows(
        db,
        period=period,
        status=status,
        provider=provider,
        model=model,
        api_key=api_key,
        agent=agent,
        session_id=session_id,
        search=search,
    )
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "request_id",
            "created_at",
            "status",
            "http_status",
            "api_key",
            "agent",
            "session_id",
            "requested_model",
            "resolved_group",
            "final_provider",
            "final_model",
            "stream",
            "attempts",
            "redactions",
            "prompt_tokens",
            "completion_tokens",
            "total_tokens",
            "cache_read_tokens",
            "cache_write_tokens",
            "context_window",
            "latency_ms",
            "ttft_ms",
            "tps",
            "error_message",
        ]
    )
    for r in filtered:
        writer.writerow(
            [
                r.id,
                r.created_at.isoformat() if r.created_at else "",
                r.status,
                r.http_status,
                r.api_key_name,
                r.agent_name or r.api_key_name,
                r.session_id,
                r.requested_model,
                r.resolved_group or "",
                r.final_provider_slug or "",
                r.final_model or "",
                "true" if r.stream else "false",
                len(r.attempts or []),
                r.redaction_count,
                r.prompt_tokens,
                r.completion_tokens,
                r.total_tokens,
                r.cache_read_tokens,
                r.cache_write_tokens,
                r.context_window,
                r.latency_ms,
                r.ttft_ms if r.ttft_ms is not None else "",
                r.tps if r.tps is not None else "",
                r.error_message or "",
            ]
        )

    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    filename = f"magpie-requests-{period}-{stamp}.csv"
    return Response(
        content=buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/admin/usage/context", response_model=UsageContextOut)
def get_usage_context(
    period: str = "7d",
    search: str = "",
    db: Session = Depends(get_db),
):
    """
    Magpie Usage -> Context analytics: group requests by session, compute turn-by-turn
    context growth sparkline, 7-part prompt breakdown, fill ratio, health status,
    estimated headroom turns, and prompt cache hit rate.
    """
    _, rows = _filter_requests_rows(db, period=period, search=search)

    grouped: dict[tuple[str, str], list[GatewayRequest]] = defaultdict(list)
    for r in rows:
        sess = r.session_id or "default"
        agent = r.agent_name or r.api_key_name or "playground"
        grouped[(sess, agent)].append(r)

    sessions_out: list[ContextSessionOut] = []
    total_cache_read_all = 0
    total_cache_denom_all = 0

    for (sess_id, agent_name), sess_rows in grouped.items():
        # Sort chronologically (oldest -> newest) for sparkline & headroom calculation
        chrono = sorted(sess_rows, key=lambda x: x.created_at or datetime.min.replace(tzinfo=timezone.utc))
        points: list[ContextTurnPointOut] = []
        series_tokens: list[int] = []
        peak_tokens = 0
        peak_fill = 0.0
        sess_cache_read = 0
        sess_cache_write = 0
        sess_prompt_total = 0

        for r in chrono:
            model_used = r.final_model or r.requested_model
            win = r.context_window or lookup_context_window(model_used)
            bd = r.prompt_breakdown if isinstance(r.prompt_breakdown, dict) else None
            p_toks = r.prompt_tokens or (int(bd.get("tokens") or 0) if bd else 0)
            fill = round(p_toks / max(1, win), 4)
            health = compute_health(fill)

            series_tokens.append(p_toks)
            if p_toks > peak_tokens:
                peak_tokens = p_toks
            if fill > peak_fill:
                peak_fill = fill
            sess_cache_read += r.cache_read_tokens or 0
            sess_cache_write += r.cache_write_tokens or 0
            sess_prompt_total += p_toks

            points.append(
                ContextTurnPointOut(
                    request_id=r.id,
                    created_at=r.created_at,
                    prompt_tokens=p_toks,
                    completion_tokens=r.completion_tokens or 0,
                    cache_read_tokens=r.cache_read_tokens or 0,
                    cache_write_tokens=r.cache_write_tokens or 0,
                    context_window=win,
                    fill_ratio=fill,
                    health=health,
                    model=model_used,
                    provider_slug=r.final_provider_slug,
                    status=r.status,
                    latency_ms=r.latency_ms or 0,
                    prompt_breakdown=bd,
                )
            )

        latest = chrono[-1]
        latest_pt = points[-1]
        free_tokens = max(0, latest_pt.context_window - latest_pt.prompt_tokens)
        headroom = estimate_headroom_turns(series_tokens, free_tokens)

        sess_cache_denom = sess_prompt_total + sess_cache_read + sess_cache_write
        sess_cache_rate = (
            round(sess_cache_read / sess_cache_denom, 4)
            if (sess_cache_denom > 0 and (sess_cache_read > 0 or sess_cache_write > 0))
            else None
        )
        if sess_cache_read > 0 or sess_cache_write > 0:
            total_cache_read_all += sess_cache_read
            total_cache_denom_all += sess_cache_denom

        sessions_out.append(
            ContextSessionOut(
                session_id=sess_id,
                agent_name=agent_name,
                api_key_name=latest.api_key_name or "playground",
                latest_request_id=latest.id,
                latest_model=latest_pt.model,
                latest_provider_slug=latest.final_provider_slug,
                request_count=len(chrono),
                latest_prompt_tokens=latest_pt.prompt_tokens,
                peak_prompt_tokens=peak_tokens,
                context_window=latest_pt.context_window,
                fill_ratio=latest_pt.fill_ratio,
                peak_fill_ratio=peak_fill,
                health=latest_pt.health,
                headroom_turns=headroom,
                cache_hit_rate=sess_cache_rate,
                total_cache_read=sess_cache_read,
                total_prompt_tokens=sess_prompt_total,
                last_active_at=latest.created_at,
                latest_breakdown=latest_pt.prompt_breakdown,
                series=points[-60:],  # Keep up to latest 60 turns per session like Magpie
            )
        )

    # Most recently active sessions first
    sessions_out.sort(key=lambda s: s.last_active_at or datetime.min.replace(tzinfo=timezone.utc), reverse=True)

    healthy_n = sum(1 for s in sessions_out if s.health == "healthy")
    filling_n = sum(1 for s in sessions_out if s.health == "filling")
    near_full_n = sum(1 for s in sessions_out if s.health == "near_full")
    avg_fill = round(sum(s.fill_ratio for s in sessions_out) / len(sessions_out), 4) if sessions_out else 0.0
    overall_cache = (
        round(total_cache_read_all / total_cache_denom_all, 4)
        if total_cache_denom_all > 0
        else None
    )

    return UsageContextOut(
        period=period,
        total_sessions=len(sessions_out),
        healthy_sessions=healthy_n,
        filling_sessions=filling_n,
        near_full_sessions=near_full_n,
        avg_fill_ratio=avg_fill,
        overall_cache_hit_rate=overall_cache,
        sessions=sessions_out[:100],
    )


# --- Interactive Playground ---

@app.post("/api/admin/playground/chat")
async def playground_chat(body: PlaygroundChatRequest, db: Session = Depends(get_db)):
    api_key: ApiKey | None = None
    if body.api_key:
        api_key = db.query(ApiKey).filter(ApiKey.key_hash == hash_api_key(body.api_key.strip())).first()
        if api_key is None or not api_key.enabled:
            raise HTTPException(status_code=401, detail="Provided API key is invalid or disabled")

    payload = {
        "model": body.model,
        "messages": [
            {"role": "system", "content": body.system_prompt},
            {"role": "user", "content": body.message},
        ],
        "stream": False,
    }
    try:
        result = await execute_non_stream_chat(db, payload, api_key, body.session_id, body.agent_name)
        return result
    except GatewayHttpError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)


# --- SMTP Email Alerting ---

def _alert_cfg_to_out(cfg: AlertConfig | None) -> AlertConfigOut:
    if cfg is None:
        return AlertConfigOut(
            enabled=False,
            smtp_host="",
            smtp_port=587,
            smtp_username="",
            smtp_password_masked="",
            has_smtp_password=False,
            use_tls=True,
            use_ssl=False,
            from_email="",
            to_emails=[],
            cooldown_minutes=15,
            alert_on_failover=True,
            alert_on_all_failed=True,
            alert_on_low_balance=True,
        )
    return AlertConfigOut(
        enabled=cfg.enabled,
        smtp_host=cfg.smtp_host,
        smtp_port=cfg.smtp_port,
        smtp_username=cfg.smtp_username,
        smtp_password_masked=cfg.smtp_password_masked,
        has_smtp_password=bool(cfg.smtp_password_encrypted),
        use_tls=cfg.use_tls,
        use_ssl=cfg.use_ssl,
        from_email=cfg.from_email,
        to_emails=list(cfg.to_emails or []),
        cooldown_minutes=cfg.cooldown_minutes,
        alert_on_failover=cfg.alert_on_failover,
        alert_on_all_failed=cfg.alert_on_all_failed,
        alert_on_low_balance=cfg.alert_on_low_balance,
    )


@app.get("/api/admin/alerts/config", response_model=AlertConfigOut)
def get_alert_config(db: Session = Depends(get_db)):
    cfg = db.query(AlertConfig).filter(AlertConfig.id == 1).first()
    return _alert_cfg_to_out(cfg)


@app.put("/api/admin/alerts/config", response_model=AlertConfigOut)
def update_alert_config(body: AlertConfigUpdate, db: Session = Depends(get_db)):
    cfg = db.query(AlertConfig).filter(AlertConfig.id == 1).first()
    if cfg is None:
        cfg = AlertConfig(id=1)
        db.add(cfg)
    if body.enabled is not None:
        cfg.enabled = body.enabled
    if body.smtp_host is not None:
        cfg.smtp_host = body.smtp_host.strip()
    if body.smtp_port is not None:
        cfg.smtp_port = body.smtp_port
    if body.smtp_username is not None:
        cfg.smtp_username = body.smtp_username.strip()
    # Replace-only SMTP password: never returned in plaintext
    if body.smtp_password is not None and body.smtp_password.strip():
        raw_pw = body.smtp_password.strip()
        cfg.smtp_password_encrypted = encrypt_secret(raw_pw)
        cfg.smtp_password_masked = mask_secret(raw_pw)
    if body.use_tls is not None:
        cfg.use_tls = body.use_tls
    if body.use_ssl is not None:
        cfg.use_ssl = body.use_ssl
    if body.from_email is not None:
        cfg.from_email = body.from_email.strip()
    if body.to_emails is not None:
        cfg.to_emails = [e.strip() for e in body.to_emails if e.strip()]
    if body.cooldown_minutes is not None:
        cfg.cooldown_minutes = body.cooldown_minutes
    if body.alert_on_failover is not None:
        cfg.alert_on_failover = body.alert_on_failover
    if body.alert_on_all_failed is not None:
        cfg.alert_on_all_failed = body.alert_on_all_failed
    if body.alert_on_low_balance is not None:
        cfg.alert_on_low_balance = body.alert_on_low_balance
    db.commit()
    db.refresh(cfg)
    return _alert_cfg_to_out(cfg)


@app.post("/api/admin/alerts/test")
async def test_alert_email(db: Session = Depends(get_db)):
    return await alert_manager.send_test_email(db)


@app.get("/api/admin/alerts/logs", response_model=list[AlertLogOut])
def list_alert_logs(limit: int = 30, db: Session = Depends(get_db)):
    return db.query(AlertLog).order_by(desc(AlertLog.created_at)).limit(min(limit, 100)).all()
