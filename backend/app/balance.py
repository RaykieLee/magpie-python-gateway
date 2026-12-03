from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

import httpx

from .alerts import alert_manager
from .crypto import decrypt_secret
from .models import Provider, ProviderKey


@dataclass
class BalanceQueryResult:
    ok: bool
    balance: str | None = None
    numeric: float | None = None
    detail: str | None = None
    error: str | None = None
    low_balance_triggered: bool = False


def _extract_json_path(data: Any, path: str) -> Any:
    """Extract a value using dot/bracket JSON path like 'data.available_balance' or 'balance_infos.0.total_balance'."""
    cur = data
    cleaned = path.strip().lstrip("$.")
    if not cleaned:
        return cur
    tokens = re.split(r"\.|\[|\]", cleaned)
    for tok in tokens:
        tok = tok.strip().strip("'\"")
        if not tok:
            continue
        if isinstance(cur, list):
            try:
                cur = cur[int(tok)]
            except (ValueError, IndexError):
                return None
        elif isinstance(cur, dict):
            if tok not in cur:
                return None
            cur = cur[tok]
        else:
            return None
    return cur


def _to_float(val: Any) -> float | None:
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, str):
        m = re.search(r"-?\d+(?:\.\d+)?", val.replace(",", ""))
        if m:
            try:
                return float(m.group(0))
            except ValueError:
                return None
    return None


def _currency_symbol(currency: str) -> str:
    c = (currency or "").upper()
    if c in ("CNY", "RMB", "¥"):
        return "¥"
    return "$"


def _resolve_balance_endpoint(provider: Provider) -> tuple[str, str, str]:
    """
    Return (kind, url, json_path) following Magpie's internal/provider/balance.go conventions:
    - Custom provider.balance_url takes precedence (supports {key} placeholder)
    - Otherwise auto-detects known vendor hosts (DeepSeek, Moonshot Kimi, OpenRouter, SiliconFlow, StepFun, Mock)
    """
    if provider.balance_url and provider.balance_url.strip():
        return "custom", provider.balance_url.strip(), (provider.balance_path or "").strip()

    if provider.protocol == "mock" or (provider.base_url or "").startswith("mock://"):
        return "mock", "mock://balance", ""

    host = urlparse(provider.base_url or "").hostname or ""
    host = host.lower()
    vendor = (provider.vendor or "").lower()

    if host == "api.deepseek.com" or vendor == "deepseek":
        return "deepseek", "https://api.deepseek.com/user/balance", ""
    if host == "api.moonshot.cn" or vendor == "moonshot":
        return "moonshot_cn", "https://api.moonshot.cn/v1/users/me/balance", ""
    if host == "api.moonshot.ai":
        return "moonshot_ai", "https://api.moonshot.ai/v1/users/me/balance", ""
    if host == "openrouter.ai" or vendor == "openrouter":
        return "openrouter", "https://openrouter.ai/api/v1/credits", ""
    if host == "api.siliconflow.cn" or vendor == "siliconflow":
        return "siliconflow_cn", "https://api.siliconflow.cn/v1/user/info", ""
    if host == "api.siliconflow.com":
        return "siliconflow_com", "https://api.siliconflow.com/v1/user/info", ""
    if host == "api.stepfun.com":
        return "stepfun_cn", "https://api.stepfun.com/v1/accounts", ""
    if host == "api.stepfun.ai":
        return "stepfun_ai", "https://api.stepfun.ai/v1/accounts", ""

    return "unsupported", "", ""


def _parse_vendor_balance(kind: str, data: Any, custom_path: str) -> BalanceQueryResult:
    if kind == "custom":
        val = _extract_json_path(data, custom_path) if custom_path else None
        if val is None and isinstance(data, dict):
            # Sensible Magpie-style fallback keys for OneAPI/NewAPI relays
            for candidate_path in (
                "data.available_balance",
                "data.total_balance",
                "data.balance",
                "data.quota",
                "total_available",
                "balance",
            ):
                val = _extract_json_path(data, candidate_path)
                if val is not None:
                    break
        num = _to_float(val)
        if num is None:
            return BalanceQueryResult(ok=False, error=f"Could not extract numeric balance from path '{custom_path or 'auto'}'")
        return BalanceQueryResult(ok=True, balance=f"{num:.2f}", numeric=num)

    if kind == "deepseek":
        infos = data.get("balance_infos") if isinstance(data, dict) else None
        if isinstance(infos, list) and infos:
            info = infos[0]
            sym = _currency_symbol(str(info.get("currency", "CNY")))
            total = _to_float(info.get("total_balance"))
            granted = _to_float(info.get("granted_balance"))
            topped = _to_float(info.get("topped_up_balance"))
            if total is not None:
                parts = []
                if granted is not None and granted > 0:
                    parts.append(f"Granted {sym}{granted:.2f}")
                if topped is not None and topped > 0:
                    parts.append(f"Top-up {sym}{topped:.2f}")
                return BalanceQueryResult(
                    ok=True,
                    balance=f"{sym}{total:.2f}",
                    numeric=total,
                    detail=" · ".join(parts) if parts else None,
                )
        return BalanceQueryResult(ok=False, error="Unexpected DeepSeek balance response format")

    if kind in ("moonshot_cn", "moonshot_ai"):
        sym = "¥" if kind == "moonshot_cn" else "$"
        avail = _to_float(_extract_json_path(data, "data.available_balance"))
        if avail is not None:
            voucher = _to_float(_extract_json_path(data, "data.voucher_balance"))
            cash = _to_float(_extract_json_path(data, "data.cash_balance"))
            parts = []
            if voucher is not None and voucher > 0:
                parts.append(f"Voucher {sym}{voucher:.2f}")
            if cash is not None and cash > 0:
                parts.append(f"Cash {sym}{cash:.2f}")
            return BalanceQueryResult(
                ok=True,
                balance=f"{sym}{avail:.2f}",
                numeric=avail,
                detail=" · ".join(parts) if parts else None,
            )
        return BalanceQueryResult(ok=False, error="Unexpected Moonshot balance response")

    if kind == "openrouter":
        total_credits = _to_float(_extract_json_path(data, "data.total_credits"))
        total_usage = _to_float(_extract_json_path(data, "data.total_usage")) or 0.0
        if total_credits is not None:
            left = total_credits - total_usage
            return BalanceQueryResult(
                ok=True,
                balance=f"${left:.2f}",
                numeric=left,
                detail=f"Used ${total_usage:.2f} / ${total_credits:.2f}",
            )
        return BalanceQueryResult(ok=False, error="Unexpected OpenRouter credits response")

    if kind in ("siliconflow_cn", "siliconflow_com"):
        sym = "¥" if kind == "siliconflow_cn" else "$"
        bal = _to_float(_extract_json_path(data, "data.totalBalance")) or _to_float(
            _extract_json_path(data, "data.balance")
        )
        if bal is not None:
            return BalanceQueryResult(ok=True, balance=f"{sym}{bal:.2f}", numeric=bal)
        return BalanceQueryResult(ok=False, error="Unexpected SiliconFlow balance response")

    if kind in ("stepfun_cn", "stepfun_ai"):
        sym = "¥" if kind == "stepfun_cn" else "$"
        bal = _to_float(_extract_json_path(data, "data.balance")) or _to_float(_extract_json_path(data, "balance"))
        if bal is not None:
            return BalanceQueryResult(ok=True, balance=f"{sym}{bal:.2f}", numeric=bal)
        return BalanceQueryResult(ok=False, error="Unexpected StepFun balance response")

    return BalanceQueryResult(ok=False, error="Unsupported balance source")


async def query_key_balance(provider: Provider, key_row: ProviderKey) -> BalanceQueryResult:
    """Query remaining balance for a single provider API key, persist result, and trigger low-balance SMTP alert if needed."""
    kind, url_template, custom_path = _resolve_balance_endpoint(provider)

    if kind == "unsupported":
        err = "Host has no built-in balance API. Configure Balance URL & JSON Path in provider settings."
        key_row.last_balance_error = err
        key_row.last_balance_at = datetime.now(timezone.utc)
        return BalanceQueryResult(ok=False, error=err)

    # Built-in Mock simulation for immediate UI & low-balance alert testing
    if kind == "mock":
        sim_bal = provider.extra_config.get("mock_balance")
        if sim_bal is None:
            # Default: flaky mock shows low balance ($2.50) to make low-balance alert easy to demo!
            sim_bal = 2.50 if provider.extra_config.get("simulate_error") else (48.20 - key_row.position * 12.0)
        num = max(0.0, float(sim_bal))
        res = BalanceQueryResult(
            ok=True,
            balance=f"${num:.2f}",
            numeric=num,
            detail="Simulated mock balance",
        )
    else:
        raw_key = decrypt_secret(key_row.api_key_encrypted)
        bal_token = decrypt_secret(provider.balance_token_encrypted) if provider.balance_token_encrypted else ""
        url = url_template.replace("{key}", raw_key)
        auth_val = bal_token if bal_token else raw_key
        headers = {"Accept": "application/json"}
        if auth_val:
            headers["Authorization"] = auth_val if auth_val.lower().startswith(("bearer ", "basic ")) else f"Bearer {auth_val}"

        try:
            async with httpx.AsyncClient(timeout=12.0) as client:
                resp = await client.get(url, headers=headers)
                if resp.status_code >= 400:
                    res = BalanceQueryResult(
                        ok=False,
                        error=f"HTTP {resp.status_code}: {resp.text[:180]}",
                    )
                else:
                    res = _parse_vendor_balance(kind, resp.json(), custom_path)
        except Exception as exc:
            res = BalanceQueryResult(ok=False, error=str(exc)[:220])

    key_row.last_balance_at = datetime.now(timezone.utc)
    if res.ok:
        key_row.last_balance = res.balance
        key_row.last_balance_numeric = res.numeric
        key_row.last_balance_detail = res.detail
        key_row.last_balance_error = None

        # Low-balance threshold check -> SMTP email alert
        if (
            provider.low_balance_threshold is not None
            and res.numeric is not None
            and res.numeric <= provider.low_balance_threshold
        ):
            res.low_balance_triggered = True
            alert_manager.emit_low_balance(
                provider_name=provider.name,
                provider_slug=provider.slug,
                key_label=key_row.label,
                key_masked=key_row.api_key_masked,
                balance_display=res.balance or f"{res.numeric:.2f}",
                balance_numeric=res.numeric,
                threshold=provider.low_balance_threshold,
            )
    else:
        key_row.last_balance_error = res.error

    return res
