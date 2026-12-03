from __future__ import annotations

import secrets
from sqlalchemy.orm import Session

from .crypto import encrypt_secret, hash_api_key, mask_secret
from .models import (
    AlertConfig,
    ApiKey,
    Provider,
    ProviderKey,
    RedactionConfig,
    RedactionRule,
    RouteGroup,
    RouteGroupMember,
)

DEMO_API_KEY = "mp_demo_magpie_local_dev_key_2026"

# Ported & adapted from yetone/magpie internal/redact/redact.go + more.go + crypto.go
BUILTIN_RULES = [
    {
        "name": "PEM Private Keys",
        "category": "secret",
        "pattern": r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----[\s\S]+?-----END (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----",
        "placeholder_prefix": "PRIVATE_KEY",
        "validator": "",
        "enabled": True,
        "description": "Masks RSA/EC/Ed25519/PGP PEM private key blocks.",
    },
    {
        "name": "API Keys & Cloud Tokens",
        "category": "secret",
        "pattern": (
            r"\b(?:"
            r"sk-(?:ant-|proj-|or-|svcacct-|admin-)?[A-Za-z0-9_-]{16,}"
            r"|[a-z]{2,4}_sk_[A-Za-z0-9_-]{20,}"
            r"|ark-[A-Za-z0-9][A-Za-z0-9_-]{15,}"
            r"|gh[pousr]_[A-Za-z0-9]{20,}"
            r"|github_pat_[A-Za-z0-9_]{40,}"
            r"|glpat-[A-Za-z0-9_-]{20,}"
            r"|AIza[0-9A-Za-z_-]{35}"
            r"|xox[abposr]-[0-9A-Za-z-]{10,}"
            r"|(?:sk|rk)_live_[0-9A-Za-z]{20,}"
            r"|(?:AKIA|ASIA)[0-9A-Z]{16}"
            r"|hf_[A-Za-z0-9]{30,}"
            r"|gsk_[A-Za-z0-9]{40,}"
            r"|xai-[A-Za-z0-9]{40,}"
            r"|npm_[A-Za-z0-9]{36}"
            r"|pypi-[A-Za-z0-9_-]{50,}"
            r"|dop_v1_[a-f0-9]{64}"
            r"|SG\.[A-Za-z0-9_-]{22}\.[A-Za-z0-9_-]{43}"
            r"|cf(?:ut|at|k|oat)_[A-Za-z0-9_-]{40,}"
            r")\b"
        ),
        "placeholder_prefix": "API_KEY",
        "validator": "",
        "enabled": True,
        "description": "Matches OpenAI/Anthropic/Relay sk-, Volcengine ark-, GitHub/GitLab, AWS AKIA/ASIA, Google AIza, Slack, Stripe, HuggingFace, Cloudflare tokens.",
    },
    {
        "name": "JWT & Bearer Tokens",
        "category": "secret",
        "pattern": r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b",
        "placeholder_prefix": "TOKEN",
        "validator": "",
        "enabled": True,
        "description": "Masks JSON Web Tokens (header.payload.signature).",
    },
    {
        "name": "URL Embedded Passwords",
        "category": "secret",
        "pattern": r"[A-Za-z][A-Za-z0-9+.-]*://[^\s:@/?#\"'<>]*:([^\s@/?#\"'<>]{3,})@",
        "placeholder_prefix": "PASSWORD",
        "validator": "not_placeholder_var",
        "enabled": True,
        "description": "Masks only the password segment inside connection strings like postgres://user:pass@host or redis://:pass@host.",
    },
    {
        "name": "Config / Env Secrets",
        "category": "secret",
        "pattern": r"(?i)(?:^|[^A-Za-z0-9_.-])[A-Za-z0-9_.-]*(?:password|passwd|passphrase|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|credential)[A-Za-z0-9_.-]*(?:\\?[\"'])?[ \t]*[:=][ \t]*(?:\\?[\"'])?([A-Za-z0-9_\-./+=~!@#%^&*]{8,})",
        "placeholder_prefix": "SECRET",
        "validator": "secret_value",
        "enabled": True,
        "description": "Masks values assigned to password/secret/token/api_key fields in .env, YAML, JSON, and configs (preserves key name).",
    },
    {
        "name": "Authorization & Cookie Headers",
        "category": "secret",
        "pattern": r"(?im)^[ \t]*(?:authorization|cookie)[ \t]*:[ \t]*(\S[^\r\n]{7,})",
        "placeholder_prefix": "SECRET",
        "validator": "not_placeholder_var",
        "enabled": True,
        "description": "Masks opaque Bearer tokens and session cookies in HTTP headers.",
    },
    {
        "name": "CJK Passwords & Secrets",
        "category": "secret",
        "pattern": r"(?i)(?:密码|密碼|口令|PIN码|安全码|密钥|秘钥|私钥|令牌|授权码|パスワード|비밀번호)[ \t]*(?:[:：=][ \t]*|[为為是][ \t]*[:：]?[ \t]*)?(?:[\"'\u201c\u300c])?([A-Za-z0-9_\-./+=~!@#%^&*]{4,64})",
        "placeholder_prefix": "PASSWORD",
        "validator": "not_placeholder_var",
        "enabled": True,
        "description": "Masks values following Chinese/Japanese/Korean password or key labels (e.g. 密码：786kih, 密钥为 xxx).",
    },
    {
        "name": "Email Addresses",
        "category": "personal",
        "pattern": r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b",
        "placeholder_prefix": "EMAIL",
        "validator": "",
        "enabled": True,
        "description": "Masks email addresses with deterministic session-scoped placeholders.",
    },
    {
        "name": "Chinese ID Cards (18-digit)",
        "category": "personal",
        "pattern": r"(?<![0-9A-Za-z])[1-9]\d{5}(?:18|19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?![0-9A-Za-z])",
        "placeholder_prefix": "ID_CARD",
        "validator": "chinese_id",
        "enabled": True,
        "description": "Masks 18-digit Chinese Resident ID numbers verified with GB 11643-1999 checksum.",
    },
    {
        "name": "Phone Numbers (CN / Intl)",
        "category": "personal",
        "pattern": r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)|\+\d{1,3}[- ]?\d{3}[- ]?\d{3,4}[- ]?\d{4}",
        "placeholder_prefix": "PHONE",
        "validator": "",
        "enabled": True,
        "description": "Masks Chinese mobile numbers and international phone numbers.",
    },
    {
        "name": "Bank / Credit Card Numbers",
        "category": "personal",
        "pattern": r"(?<!\d)[3-6]\d{3}(?:[ -]?\d{4}){2,3}(?:[ -]?\d{1,3})?(?!\d)",
        "placeholder_prefix": "BANK_CARD",
        "validator": "luhn",
        "enabled": True,
        "description": "Masks 13–19 digit bank/credit card numbers verified with Luhn checksum.",
    },
    {
        "name": "US Social Security Numbers (SSN)",
        "category": "personal",
        "pattern": r"(?<![0-9-])\d{3}-\d{2}-\d{4}(?![0-9-])",
        "placeholder_prefix": "SSN",
        "validator": "",
        "enabled": True,
        "description": "Masks US SSN format (123-45-6789).",
    },
    {
        "name": "Private IPv4 Addresses",
        "category": "network",
        "pattern": r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[0-1])\.\d{1,3}\.\d{1,3})\b",
        "placeholder_prefix": "INTERNAL_IP",
        "validator": "",
        "enabled": True,
        "description": "Masks RFC1918 private network IPv4 addresses.",
    },
    {
        "name": "MAC Addresses",
        "category": "network",
        "pattern": r"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b",
        "placeholder_prefix": "MAC",
        "validator": "",
        "enabled": True,
        "description": "Masks hardware MAC addresses (aa:bb:cc:dd:ee:ff).",
    },
    {
        "name": "Crypto Wallet Addresses (ETH / BTC)",
        "category": "crypto",
        "pattern": r"\b(?:0x[0-9a-fA-F]{40}|bc1[a-z0-9]{25,62})\b",
        "placeholder_prefix": "WALLET",
        "validator": "",
        "enabled": False,
        "description": "Masks Ethereum (0x...) and Bitcoin Bech32 (bc1...) wallet addresses (opt-in to avoid masking code hashes).",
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
                semantic_pii_url="",
            )
        )
        db.commit()

    # 2. Idempotently ensure all Magpie built-in redaction rules exist
    existing_builtin_names = {
        r.name for r in db.query(RedactionRule).filter(RedactionRule.is_builtin.is_(True)).all()
    }
    # Upgrade legacy rule name if present from v0.1
    legacy_secret = (
        db.query(RedactionRule)
        .filter(RedactionRule.name == "API Keys & Bearer Secrets", RedactionRule.is_builtin.is_(True))
        .first()
    )
    if legacy_secret and "API Keys & Cloud Tokens" not in existing_builtin_names:
        target_spec = next(r for r in BUILTIN_RULES if r["name"] == "API Keys & Cloud Tokens")
        legacy_secret.name = target_spec["name"]
        legacy_secret.pattern = target_spec["pattern"]
        legacy_secret.placeholder_prefix = target_spec["placeholder_prefix"]
        legacy_secret.description = target_spec["description"]
        existing_builtin_names.add(target_spec["name"])

    for rule in BUILTIN_RULES:
        if rule["name"] not in existing_builtin_names:
            db.add(
                RedactionRule(
                    name=rule["name"],
                    category=rule["category"],
                    pattern=rule["pattern"],
                    placeholder_prefix=rule["placeholder_prefix"],
                    validator=rule.get("validator", ""),
                    enabled=rule.get("enabled", True),
                    is_builtin=True,
                    description=rule["description"],
                )
            )
    db.commit()

    # 3. Demo Providers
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
            semantic_pii_enabled=False,
            members=[
                RouteGroupMember(provider_id=p_openai.id, model_id="gpt-4o", weight=100, position=0, enabled=True),
                RouteGroupMember(provider_id=p_anthropic.id, model_id="claude-sonnet-4-5", weight=100, position=1, enabled=True),
            ],
        )
        g_failover = RouteGroup(
            name="Failover Demo",
            slug="failover-demo",
            description="Hits 429 on mock-flaky first, then automatically falls back to mock-openai (Tier-2 Semantic PII enabled).",
            strategy="priority",
            enabled=True,
            semantic_pii_enabled=True,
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
            semantic_pii_enabled=False,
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
                semantic_pii_enabled=False,
            )
        )
        db.commit()

    # 6. AlertConfig singleton (SMTP)
    if db.query(AlertConfig).filter(AlertConfig.id == 1).first() is None:
        db.add(AlertConfig(id=1, enabled=False, smtp_port=587, use_tls=True, cooldown_minutes=15))
        db.commit()

    # 7. Ensure every existing Provider has at least one ProviderKey row & *** mask format
    for p in db.query(Provider).all():
        if p.api_key_masked and "••••" in p.api_key_masked:
            p.api_key_masked = p.api_key_masked.replace("••••", "***")
        if len(p.keys) == 0 and p.api_key_encrypted:
            db.add(
                ProviderKey(
                    provider_id=p.id,
                    label="Primary" if p.slug != "mock-flaky" else "Flaky Key",
                    api_key_encrypted=p.api_key_encrypted,
                    api_key_masked=p.api_key_masked or "***",
                    enabled=True,
                    position=0,
                    weight=1,
                )
            )
            # Seed a second key on mock-openai so multi-key routing is ready to demo
            if p.slug == "mock-openai":
                second_raw = "sk-mock-openai-backup-0009"
                db.add(
                    ProviderKey(
                        provider_id=p.id,
                        label="Team Backup",
                        api_key_encrypted=encrypt_secret(second_raw),
                        api_key_masked=mask_secret(second_raw),
                        enabled=True,
                        position=1,
                        weight=1,
                    )
                )
                p.low_balance_threshold = 10.0
            if p.slug == "mock-flaky":
                p.low_balance_threshold = 5.0
    db.commit()
