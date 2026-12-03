from __future__ import annotations

import secrets
from sqlalchemy.orm import Session

from .crypto import encrypt_secret, hash_api_key, mask_secret
from .models import (
    ApiKey,
    Provider,
    RedactionConfig,
    RedactionRule,
    RouteGroup,
    RouteGroupMember,
)

DEMO_API_KEY = "mp_demo_magpie_local_dev_key_2026"

BUILTIN_RULES = [
    {
        "name": "API Keys & Bearer Secrets",
        "category": "secret",
        "pattern": r"\b(?:sk-[A-Za-z0-9_-]{16,}|AKIA[0-9A-Z]{16}|ghp_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9-]{12,})\b",
        "placeholder_prefix": "SECRET",
        "description": "Matches OpenAI/Anthropic sk- keys, AWS AKIA keys, GitHub PATs, and Slack tokens.",
    },
    {
        "name": "Email Addresses",
        "category": "email",
        "pattern": r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b",
        "placeholder_prefix": "EMAIL",
        "description": "Masks email addresses with deterministic session-scoped placeholders.",
    },
    {
        "name": "Phone Numbers (CN / Intl)",
        "category": "phone",
        "pattern": r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)|\+\d{1,3}[- ]?\d{3}[- ]?\d{3,4}[- ]?\d{4}",
        "placeholder_prefix": "PHONE",
        "description": "Masks Chinese mobile numbers and international phone numbers.",
    },
    {
        "name": "Private IPv4 Addresses",
        "category": "ip",
        "pattern": r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[0-1])\.\d{1,3}\.\d{1,3})\b",
        "placeholder_prefix": "INTERNAL_IP",
        "description": "Masks RFC1918 private network IPv4 addresses.",
    },
]


def seed_initial_data(db: Session) -> None:
    # 1. RedactionConfig singleton
    cfg = db.query(RedactionConfig).filter(RedactionConfig.id == 1).first()
    if cfg is None:
        db.add(
            RedactionConfig(
                id=1,
                enabled=True,
                fail_closed=True,
                ttl_seconds=3600,
                hmac_salt=secrets.token_hex(32),
            )
        )
        db.commit()

    # 2. Built-in redaction rules
    if db.query(RedactionRule).count() == 0:
        for rule in BUILTIN_RULES:
            db.add(
                RedactionRule(
                    name=rule["name"],
                    category=rule["category"],
                    pattern=rule["pattern"],
                    placeholder_prefix=rule["placeholder_prefix"],
                    enabled=True,
                    is_builtin=True,
                    description=rule["description"],
                )
            )
        db.commit()

    # 3. Demo Providers (ready to test multi-provider & failover immediately without external keys)
    if db.query(Provider).count() == 0:
        p_openai = Provider(
            name="Mock OpenAI (Primary)",
            slug="mock-openai",
            protocol="mock",
            base_url="mock://openai.local/v1",
            api_key_encrypted=encrypt_secret("sk-mock-openai-primary-0001"),
            api_key_masked=mask_secret("sk-mock-openai-primary-0001"),
            models=["gpt-4o", "gpt-4o-mini"],
            enabled=True,
            timeout_seconds=30.0,
            extra_config={"latency_ms": 40},
        )
        p_anthropic = Provider(
            name="Mock Anthropic (Backup)",
            slug="mock-anthropic",
            protocol="mock",
            base_url="mock://anthropic.local/v1",
            api_key_encrypted=encrypt_secret("sk-ant-mock-backup-0002"),
            api_key_masked=mask_secret("sk-ant-mock-backup-0002"),
            models=["claude-sonnet-4-5", "claude-haiku-4-5"],
            enabled=True,
            timeout_seconds=30.0,
            extra_config={"latency_ms": 55},
        )
        p_flaky = Provider(
            name="Mock Flaky (429 Failover Demo)",
            slug="mock-flaky",
            protocol="mock",
            base_url="mock://flaky.local/v1",
            api_key_encrypted=encrypt_secret("sk-mock-flaky-demo-0003"),
            api_key_masked=mask_secret("sk-mock-flaky-demo-0003"),
            models=["gpt-4o"],
            enabled=True,
            timeout_seconds=15.0,
            extra_config={"latency_ms": 25, "simulate_error": 429},
        )
        db.add_all([p_openai, p_anthropic, p_flaky])
        db.commit()
        db.refresh(p_openai)
        db.refresh(p_anthropic)
        db.refresh(p_flaky)

        # 4. Demo Route Groups
        g_default = RouteGroup(
            name="Default Chat",
            slug="default-chat",
            description="Primary OpenAI with automatic fallback to Anthropic.",
            strategy="priority",
            enabled=True,
            members=[
                RouteGroupMember(provider_id=p_openai.id, model_id="gpt-4o", weight=100, position=0, enabled=True),
                RouteGroupMember(provider_id=p_anthropic.id, model_id="claude-sonnet-4-5", weight=100, position=1, enabled=True),
            ],
        )
        g_failover = RouteGroup(
            name="Failover Demo",
            slug="failover-demo",
            description="Hits 429 on mock-flaky first, then automatically falls back to mock-openai.",
            strategy="priority",
            enabled=True,
            members=[
                RouteGroupMember(provider_id=p_flaky.id, model_id="gpt-4o", weight=100, position=0, enabled=True),
                RouteGroupMember(provider_id=p_openai.id, model_id="gpt-4o", weight=100, position=1, enabled=True),
                RouteGroupMember(provider_id=p_anthropic.id, model_id="claude-sonnet-4-5", weight=100, position=2, enabled=True),
            ],
        )
        g_balanced = RouteGroup(
            name="Balanced Pool",
            slug="balanced-pool",
            description="Round-robin across fast models from multiple providers.",
            strategy="round_robin",
            enabled=True,
            members=[
                RouteGroupMember(provider_id=p_openai.id, model_id="gpt-4o-mini", weight=60, position=0, enabled=True),
                RouteGroupMember(provider_id=p_anthropic.id, model_id="claude-haiku-4-5", weight=40, position=1, enabled=True),
            ],
        )
        db.add_all([g_default, g_failover, g_balanced])
        db.commit()

    # 5. Demo Gateway API Key
    if db.query(ApiKey).count() == 0:
        db.add(
            ApiKey(
                name="Local Dev Key",
                key_prefix=DEMO_API_KEY[:11],
                key_hash=hash_api_key(DEMO_API_KEY),
                enabled=True,
                allowed_groups=[],
                rate_limit_rpm=120,
            )
        )
        db.commit()
