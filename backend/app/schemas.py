from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from pydantic import BaseModel, Field


# --- Providers ---

class ProviderCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    slug: str = Field(..., min_length=1, max_length=80, pattern=r"^[a-z0-9][a-z0-9_-]*$")
    vendor: str = ""
    protocol: Literal["openai_compatible", "anthropic", "gemini", "litellm_native", "mock"] = "openai_compatible"
    base_url: str = ""
    api_key: str = ""
    models: list[str] = Field(default_factory=list)
    enabled: bool = True
    timeout_seconds: float = Field(default=30.0, ge=1.0, le=300.0)
    extra_config: dict[str, Any] = Field(default_factory=dict)


class ProviderUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    vendor: str | None = None
    protocol: Literal["openai_compatible", "anthropic", "gemini", "litellm_native", "mock"] | None = None
    base_url: str | None = None
    api_key: str | None = None
    models: list[str] | None = None
    enabled: bool | None = None
    timeout_seconds: float | None = Field(default=None, ge=1.0, le=300.0)
    extra_config: dict[str, Any] | None = None


class ProviderOut(BaseModel):
    id: int
    name: str
    slug: str
    vendor: str = ""
    protocol: str
    base_url: str
    api_key_masked: str
    has_api_key: bool
    models: list[str]
    enabled: bool
    timeout_seconds: float
    extra_config: dict[str, Any]
    in_cooldown: bool = False
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


# --- Route Groups ---

class RouteGroupMemberIn(BaseModel):
    provider_id: int
    model_id: str = Field(..., min_length=1, max_length=160)
    weight: int = Field(default=100, ge=1, le=1000)
    position: int = Field(default=0, ge=0)
    enabled: bool = True


class RouteGroupMemberOut(BaseModel):
    id: int
    provider_id: int
    provider_slug: str = ""
    provider_name: str = ""
    model_id: str
    weight: int
    position: int
    enabled: bool


class RouteGroupCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    slug: str = Field(..., min_length=1, max_length=80, pattern=r"^[a-z0-9][a-z0-9_-]*$")
    description: str = ""
    strategy: Literal["priority", "weighted", "round_robin"] = "priority"
    enabled: bool = True
    semantic_pii_enabled: bool = False
    members: list[RouteGroupMemberIn] = Field(default_factory=list)


class RouteGroupUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = None
    strategy: Literal["priority", "weighted", "round_robin"] | None = None
    enabled: bool | None = None
    semantic_pii_enabled: bool | None = None
    members: list[RouteGroupMemberIn] | None = None


class RouteGroupOut(BaseModel):
    id: int
    name: str
    slug: str
    description: str
    strategy: str
    enabled: bool
    semantic_pii_enabled: bool = False
    members: list[RouteGroupMemberOut]
    created_at: datetime
    updated_at: datetime


# --- API Keys ---

class ApiKeyCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    allowed_groups: list[str] = Field(default_factory=list)
    rate_limit_rpm: int = Field(default=60, ge=1, le=100000)
    enabled: bool = True
    semantic_pii_enabled: bool = False


class ApiKeyUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    allowed_groups: list[str] | None = None
    rate_limit_rpm: int | None = Field(default=None, ge=1, le=100000)
    enabled: bool | None = None
    semantic_pii_enabled: bool | None = None


class ApiKeyOut(BaseModel):
    id: int
    name: str
    key_prefix: str
    enabled: bool
    allowed_groups: list[str]
    rate_limit_rpm: int
    semantic_pii_enabled: bool = False
    total_requests: int
    total_tokens: int
    last_used_at: datetime | None
    created_at: datetime

    model_config = {"from_attributes": True}


class ApiKeyCreatedOut(ApiKeyOut):
    raw_key: str


# --- Redaction / Masking ---

class RedactionConfigUpdate(BaseModel):
    enabled: bool | None = None
    fail_closed: bool | None = None
    ttl_seconds: int | None = Field(default=None, ge=60, le=86400)
    semantic_pii_url: str | None = None


class RedactionConfigOut(BaseModel):
    enabled: bool
    fail_closed: bool
    ttl_seconds: int
    semantic_pii_url: str = ""
    active_mappings: int = 0
    cache_hits: int = 0
    cache_misses: int = 0
    cache_entries: int = 0
    rules_version: str = ""


class RedactionRuleCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    category: Literal["secret", "personal", "network", "crypto", "email", "phone", "ip", "custom"] = "custom"
    pattern: str = Field(..., min_length=1)
    placeholder_prefix: str = Field(default="CUSTOM", min_length=1, max_length=40)
    validator: str = ""
    enabled: bool = True
    description: str = ""


class RedactionRuleUpdate(BaseModel):
    name: str | None = None
    category: Literal["secret", "personal", "network", "crypto", "email", "phone", "ip", "custom"] | None = None
    pattern: str | None = None
    placeholder_prefix: str | None = None
    validator: str | None = None
    enabled: bool | None = None
    description: str | None = None


class RedactionRuleOut(BaseModel):
    id: int
    name: str
    category: str
    pattern: str
    placeholder_prefix: str
    validator: str = ""
    enabled: bool
    is_builtin: bool
    description: str

    model_config = {"from_attributes": True}


class RedactionTestRequest(BaseModel):
    text: str
    session_id: str = "sandbox-session"
    use_semantic_pii: bool = False


class RedactionMatchOut(BaseModel):
    rule_name: str
    category: str
    placeholder: str
    original_preview: str
    layer: str = "tier1_regex"


class RedactionTestResponse(BaseModel):
    original: str
    redacted: str
    restored: str
    redaction_count: int
    cache_hit: bool = False
    semantic_used: bool = False
    matches: list[RedactionMatchOut]


# --- Usage & Logs ---

class RequestAttemptOut(BaseModel):
    id: int
    attempt_index: int
    provider_slug: str
    provider_name: str
    model_id: str
    status: str
    http_status: int
    latency_ms: int
    error_type: str | None
    error_message: str | None
    created_at: datetime

    model_config = {"from_attributes": True}


class GatewayRequestOut(BaseModel):
    id: str
    api_key_name: str
    requested_model: str
    resolved_group: str | None
    final_provider_slug: str | None
    final_model: str | None
    stream: bool
    status: str
    http_status: int
    redaction_count: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    latency_ms: int
    ttft_ms: int | None
    error_message: str | None
    created_at: datetime
    attempts: list[RequestAttemptOut] = Field(default_factory=list)

    model_config = {"from_attributes": True}


class OverviewStatsOut(BaseModel):
    providers_total: int
    providers_enabled: int
    groups_total: int
    keys_total: int
    keys_enabled: int
    requests_total: int
    requests_succeeded: int
    requests_failed: int
    total_tokens: int
    total_redactions: int
    avg_latency_ms: int
    masking_enabled: bool


# --- Playground ---

class PlaygroundChatRequest(BaseModel):
    model: str
    message: str
    system_prompt: str = "You are a helpful assistant."
    session_id: str = "playground-session"
    stream: bool = False
    api_key: str | None = None
