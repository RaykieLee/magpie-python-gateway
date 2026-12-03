from __future__ import annotations

import re
import time
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import desc, func, text
from sqlalchemy.orm import Session, selectinload

from .config import CORS_ORIGINS
from .crypto import encrypt_secret, generate_api_key, hash_api_key, mask_secret
from .database import Base, SessionLocal, engine, get_db
from .models import (
    ApiKey,
    GatewayRequest,
    Provider,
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
    ApiKeyCreate,
    ApiKeyCreatedOut,
    ApiKeyOut,
    ApiKeyUpdate,
    GatewayRequestOut,
    OverviewStatsOut,
    PlaygroundChatRequest,
    ProviderCreate,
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
)
from .seed import seed_initial_data


def _ensure_sqlite_columns() -> None:
    """Idempotently add newly introduced columns to an existing SQLite DB."""
    migrations = [
        ("providers", "vendor", "VARCHAR(40) NOT NULL DEFAULT ''"),
        ("route_groups", "semantic_pii_enabled", "BOOLEAN NOT NULL DEFAULT 0"),
        ("api_keys", "semantic_pii_enabled", "BOOLEAN NOT NULL DEFAULT 0"),
        ("redaction_config", "semantic_pii_url", "VARCHAR(500) NOT NULL DEFAULT ''"),
        ("redaction_rules", "validator", "VARCHAR(40) NOT NULL DEFAULT ''"),
    ]
    with engine.begin() as conn:
        for table, col, ddl in migrations:
            existing = {row[1] for row in conn.execute(text(f"PRAGMA table_info({table})")).fetchall()}
            if col not in existing:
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
    version="0.2.0",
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

def _provider_to_out(p: Provider) -> ProviderOut:
    return ProviderOut(
        id=p.id,
        name=p.name,
        slug=p.slug,
        vendor=p.vendor or "",
        protocol=p.protocol,
        base_url=p.base_url,
        api_key_masked=p.api_key_masked,
        has_api_key=bool(p.api_key_encrypted),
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
    is_stream = bool(payload.get("stream", False))

    try:
        if is_stream:
            headers, generator = await prepare_stream_chat(db, payload, api_key, session_id)
            return StreamingResponse(
                generator,
                media_type="text/event-stream",
                headers={
                    **headers,
                    "Cache-Control": "no-cache",
                    "Connection": "keep-alive",
                },
            )
        result = await execute_non_stream_chat(db, payload, api_key, session_id)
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
    rows = db.query(Provider).order_by(Provider.id.asc()).all()
    return [_provider_to_out(p) for p in rows]


@app.post("/api/admin/providers", response_model=ProviderOut, status_code=201)
def create_provider(body: ProviderCreate, db: Session = Depends(get_db)):
    if db.query(Provider).filter(Provider.slug == body.slug).first():
        raise HTTPException(status_code=409, detail=f"Provider slug '{body.slug}' already exists")
    p = Provider(
        name=body.name,
        slug=body.slug,
        vendor=body.vendor.strip().lower(),
        protocol=body.protocol,
        base_url=body.base_url.strip(),
        api_key_encrypted=encrypt_secret(body.api_key.strip()) if body.api_key.strip() else "",
        api_key_masked=mask_secret(body.api_key.strip()) if body.api_key.strip() else "",
        models=[m.strip() for m in body.models if m.strip()],
        enabled=body.enabled,
        timeout_seconds=body.timeout_seconds,
        extra_config=body.extra_config,
    )
    db.add(p)
    db.commit()
    db.refresh(p)
    return _provider_to_out(p)


@app.put("/api/admin/providers/{provider_id}", response_model=ProviderOut)
def update_provider(provider_id: int, body: ProviderUpdate, db: Session = Depends(get_db)):
    p = db.query(Provider).filter(Provider.id == provider_id).first()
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
        p.api_key_encrypted = encrypt_secret(body.api_key.strip())
        p.api_key_masked = mask_secret(body.api_key.strip())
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
    db.refresh(p)
    return _provider_to_out(p)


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
    p = db.query(Provider).filter(Provider.id == provider_id).first()
    if not p:
        raise HTTPException(status_code=404, detail="Provider not found")
    model_id = p.models[0] if p.models else "gpt-4o-mini"
    cand = RouteCandidate(
        provider_id=p.id,
        provider_slug=p.slug,
        provider_name=p.name,
        protocol=p.protocol,
        base_url=p.base_url,
        api_key_encrypted=p.api_key_encrypted,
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


# --- Usage Ledger ---

@app.get("/api/admin/usage/requests", response_model=list[GatewayRequestOut])
def list_usage_requests(limit: int = 50, db: Session = Depends(get_db)):
    rows = (
        db.query(GatewayRequest)
        .options(selectinload(GatewayRequest.attempts))
        .order_by(desc(GatewayRequest.created_at))
        .limit(min(limit, 200))
        .all()
    )
    return rows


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
        result = await execute_non_stream_chat(db, payload, api_key, body.session_id)
        return result
    except GatewayHttpError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message)
