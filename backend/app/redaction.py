from __future__ import annotations

import copy
import json
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from .crypto import decrypt_secret, encrypt_secret, hmac_placeholder_token


PLACEHOLDER_RE = re.compile(r"__MP_[A-Z0-9_]+_[0-9a-f]{10}__")
PLACEHOLDER_PREFIX = "__MP_"
MAX_PLACEHOLDER_LEN = 64


class RedactionFailedError(RuntimeError):
    """Raised when privacy masking fails under fail-closed mode."""


@dataclass
class CompiledRule:
    name: str
    category: str
    placeholder_prefix: str
    regex: re.Pattern[str]


@dataclass
class RedactionMatch:
    rule_name: str
    category: str
    placeholder: str
    original_preview: str


@dataclass
class RedactionResult:
    payload: Any
    count: int = 0
    matches: list[RedactionMatch] = field(default_factory=list)


class RedactionStore:
    """In-memory encrypted placeholder -> original value vault with TTL and capacity cap."""

    def __init__(self, max_entries: int = 20000) -> None:
        self._lock = threading.Lock()
        self._max_entries = max_entries
        # scope -> {placeholder: (encrypted_original, expires_at)}
        self._data: dict[str, dict[str, tuple[str, float]]] = {}

    def put(self, scope: str, placeholder: str, original: str, ttl_seconds: int) -> None:
        now = time.time()
        expires_at = now + max(60, ttl_seconds)
        encrypted = encrypt_secret(original)
        with self._lock:
            self._evict_expired_locked(now)
            bucket = self._data.setdefault(scope, {})
            if len(bucket) >= self._max_entries:
                # Evict oldest 10%
                to_drop = max(1, len(bucket) // 10)
                for k in list(bucket.keys())[:to_drop]:
                    bucket.pop(k, None)
            bucket[placeholder] = (encrypted, expires_at)

    def get(self, scope: str, placeholder: str) -> str | None:
        now = time.time()
        with self._lock:
            bucket = self._data.get(scope)
            if not bucket:
                return None
            entry = bucket.get(placeholder)
            if not entry:
                return None
            encrypted, expires_at = entry
            if expires_at < now:
                bucket.pop(placeholder, None)
                return None
            return decrypt_secret(encrypted)

    def active_count(self) -> int:
        now = time.time()
        with self._lock:
            self._evict_expired_locked(now)
            return sum(len(b) for b in self._data.values())

    def _evict_expired_locked(self, now: float) -> None:
        empty_scopes = []
        for scope, bucket in self._data.items():
            expired = [k for k, (_, exp) in bucket.items() if exp < now]
            for k in expired:
                bucket.pop(k, None)
            if not bucket:
                empty_scopes.append(scope)
        for scope in empty_scopes:
            self._data.pop(scope, None)


# Global singleton vault
redaction_store = RedactionStore()


def _preview_secret(val: str) -> str:
    if len(val) <= 6:
        return "***"
    return f"{val[:2]}***{val[-2:]}"


class RedactionEngine:
    """Structure-aware request redactor and response/stream unredactor."""

    def __init__(
        self,
        rules: list[dict[str, Any]],
        hmac_salt: str,
        ttl_seconds: int = 3600,
        fail_closed: bool = True,
        store: RedactionStore | None = None,
    ) -> None:
        self.hmac_salt = hmac_salt
        self.ttl_seconds = ttl_seconds
        self.fail_closed = fail_closed
        self.store = store or redaction_store
        self.compiled_rules: list[CompiledRule] = []
        for r in rules:
            if not r.get("enabled", True):
                continue
            try:
                compiled = re.compile(r["pattern"])
                self.compiled_rules.append(
                    CompiledRule(
                        name=r["name"],
                        category=r["category"],
                        placeholder_prefix=r.get("placeholder_prefix") or r["category"].upper(),
                        regex=compiled,
                    )
                )
            except re.error as exc:
                if self.fail_closed:
                    raise RedactionFailedError(f"Invalid redaction regex in rule '{r.get('name')}': {exc}") from exc

    def redact_text(self, text: str, scope: str) -> tuple[str, list[RedactionMatch]]:
        if not text or not self.compiled_rules:
            return text, []
        matches: list[RedactionMatch] = []
        current = text

        for rule in self.compiled_rules:
            def _repl(m: re.Match[str], _rule: CompiledRule = rule) -> str:
                original = m.group(0)
                if PLACEHOLDER_RE.fullmatch(original):
                    return original
                placeholder = hmac_placeholder_token(
                    self.hmac_salt,
                    scope,
                    _rule.placeholder_prefix,
                    original,
                )
                self.store.put(scope, placeholder, original, self.ttl_seconds)
                matches.append(
                    RedactionMatch(
                        rule_name=_rule.name,
                        category=_rule.category,
                        placeholder=placeholder,
                        original_preview=_preview_secret(original),
                    )
                )
                return placeholder

            try:
                current = rule.regex.sub(_repl, current)
            except Exception as exc:
                if self.fail_closed:
                    raise RedactionFailedError(f"Redaction execution error in rule '{rule.name}': {exc}") from exc

        return current, matches

    def _redact_json_values(self, obj: Any, scope: str, matches: list[RedactionMatch]) -> Any:
        if isinstance(obj, str):
            redacted, m = self.redact_text(obj, scope)
            matches.extend(m)
            return redacted
        if isinstance(obj, list):
            return [self._redact_json_values(item, scope, matches) for item in obj]
        if isinstance(obj, dict):
            return {k: self._redact_json_values(v, scope, matches) for k, v in obj.items()}
        return obj

    def redact_chat_payload(self, payload: dict[str, Any], scope: str) -> RedactionResult:
        """Redact OpenAI Chat Completions messages & tool call arguments while preserving protocol structure."""
        cloned = copy.deepcopy(payload)
        all_matches: list[RedactionMatch] = []

        messages = cloned.get("messages")
        if isinstance(messages, list):
            for msg in messages:
                if not isinstance(msg, dict):
                    continue
                content = msg.get("content")
                if isinstance(content, str):
                    msg["content"], m = self.redact_text(content, scope)
                    all_matches.extend(m)
                elif isinstance(content, list):
                    for part in content:
                        if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
                            part["text"], m = self.redact_text(part["text"], scope)
                            all_matches.extend(m)

                # Tool calls: parse JSON arguments and redact string values safely
                tool_calls = msg.get("tool_calls")
                if isinstance(tool_calls, list):
                    for tc in tool_calls:
                        fn = tc.get("function") if isinstance(tc, dict) else None
                        if isinstance(fn, dict) and isinstance(fn.get("arguments"), str):
                            raw_args = fn["arguments"]
                            try:
                                parsed = json.loads(raw_args)
                                redacted_obj = self._redact_json_values(parsed, scope, all_matches)
                                fn["arguments"] = json.dumps(redacted_obj, ensure_ascii=False)
                            except json.JSONDecodeError:
                                fn["arguments"], m = self.redact_text(raw_args, scope)
                                all_matches.extend(m)

        return RedactionResult(payload=cloned, count=len(all_matches), matches=all_matches)

    def unredact_text(self, text: str, scope: str) -> str:
        if not text or PLACEHOLDER_PREFIX not in text:
            return text

        def _restore(m: re.Match[str]) -> str:
            token = m.group(0)
            original = self.store.get(scope, token)
            return original if original is not None else token

        return PLACEHOLDER_RE.sub(_restore, text)

    def unredact_chat_response(self, response: dict[str, Any], scope: str) -> dict[str, Any]:
        """Restore placeholders in assistant message content and tool call arguments."""
        cloned = copy.deepcopy(response)
        choices = cloned.get("choices")
        if not isinstance(choices, list):
            return cloned

        for choice in choices:
            if not isinstance(choice, dict):
                continue
            msg = choice.get("message")
            if isinstance(msg, dict):
                if isinstance(msg.get("content"), str):
                    msg["content"] = self.unredact_text(msg["content"], scope)
                tool_calls = msg.get("tool_calls")
                if isinstance(tool_calls, list):
                    for tc in tool_calls:
                        fn = tc.get("function") if isinstance(tc, dict) else None
                        if isinstance(fn, dict) and isinstance(fn.get("arguments"), str):
                            fn["arguments"] = self.unredact_text(fn["arguments"], scope)
        return cloned


class StreamUnredactor:
    """Progressive streaming unredactor that safely handles placeholders split across SSE chunks."""

    def __init__(self, engine: RedactionEngine, scope: str) -> None:
        self.engine = engine
        self.scope = scope
        self._buffer = ""

    def feed(self, chunk: str) -> str:
        if not chunk:
            return ""
        text = self._buffer + chunk
        self._buffer = ""

        # First replace any complete placeholders present in text
        text = self.engine.unredact_text(text, self.scope)

        # Check if the tail could be an incomplete placeholder prefix (e.g. "_", "__", "__MP_EMAIL_a1b")
        hold_idx = self._find_partial_prefix_start(text)
        if hold_idx is not None:
            self._buffer = text[hold_idx:]
            return text[:hold_idx]
        return text

    def flush(self) -> str:
        if not self._buffer:
            return ""
        out = self.engine.unredact_text(self._buffer, self.scope)
        self._buffer = ""
        return out

    @staticmethod
    def _find_partial_prefix_start(text: str) -> int | None:
        # Look for the last occurrence of "__MP_" that is not closed by "__" within MAX_PLACEHOLDER_LEN
        idx = text.rfind(PLACEHOLDER_PREFIX)
        if idx != -1:
            tail = text[idx:]
            if len(tail) <= MAX_PLACEHOLDER_LEN and not PLACEHOLDER_RE.search(tail):
                return idx

        # Also check if text ends with a strict prefix of "__MP_" ("_", "__", "__M", "__MP")
        for prefix_len in range(len(PLACEHOLDER_PREFIX) - 1, 0, -1):
            if text.endswith(PLACEHOLDER_PREFIX[:prefix_len]):
                return len(text) - prefix_len
        return None
