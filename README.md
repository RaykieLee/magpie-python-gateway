# Magpie Python Gateway

A full-stack LLM gateway inspired by [`yetone/magpie`](https://github.com/yetone/magpie) and built on **FastAPI + LiteLLM + SQLite** (backend) and **React + TypeScript + Tailwind CSS + shadcn/ui** (frontend).

## Features Implemented (Phase 1 MVP)

1. **Multi-Provider Management (`/api/admin/providers`)**
   - Supports **OpenAI-compatible** (OpenAI, DeepSeek, OpenRouter, Ollama, custom relays), **Anthropic Messages**, and **Built-in Mock** providers (including simulated 429/503 error modes for failover testing).
   - Upstream API keys are encrypted at rest with **Fernet** (`app/crypto.py`) and never returned in plaintext.
   - Live connection testing (`POST /api/admin/providers/{id}/test`) and automatic cooldown tracking on 429/5xx errors.

2. **Simple Routing Groups & Bounded Failover (`/api/admin/groups`, `/v1/chat/completions`)**
   - Expose virtual model slugs (`default-chat`, `failover-demo`, `balanced-pool`, or custom groups).
   - Strategies: `priority` (ordered failover), `weighted`, and `round_robin`.
   - **StreamGate** first-token fallback boundary: pre-content upstream failures (429/5xx) automatically fall back to the next candidate; once the first SSE content chunk is emitted to the client, upstream is locked.

3. **Gateway API Keys & ACL (`/api/admin/keys`, `/v1/*`)**
   - OpenAI-compatible `/v1/models` and `/v1/chat/completions` (non-streaming, streaming SSE, tool calls).
   - Keys are SHA-256 hashed at rest and shown only once on creation.
   - Per-key sliding-window RPM rate limits and `allowed_groups` ACL enforcement (prevents bypassing group restrictions via direct `provider/model` calls).

4. **Reversible Privacy Masking (`/api/admin/masking/*`)**
   - Built-in detectors for API keys/secrets, emails, phone numbers, and private IPv4 addresses, plus custom regex rules.
   - Deterministic, tenant/session-scoped **HMAC-SHA256 placeholders** (`__MP_EMAIL_<hmac>__`) with an encrypted in-memory TTL vault.
   - Structure-aware JSON walker protects `messages[].content` and `tool_calls[].function.arguments` without corrupting protocol fields.
   - **Fail-closed mode** blocks upstream dispatch if a detector fails.
   - Chunk-boundary-safe `StreamUnredactor` restores placeholders even when split across multiple SSE chunks.

5. **Usage & Attempt Ledger (`/api/admin/usage/requests`)**
   - Records every logical request and every per-provider attempt (including failed 429/5xx failover attempts), latency, TTFT, token usage, and redaction counts.

## Quick Start

### Backend (port 8000)

```bash
cd /home/antigravity/magpie-gateway/backend
.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

Run tests:

```bash
cd /home/antigravity/magpie-gateway/backend
PYTHONPATH=. .venv/bin/pytest -v
```

### Frontend (port 5173)

```bash
cd /home/antigravity/magpie-gateway/frontend
npm run dev
```

Default seeded local dev API key: `mp_demo_magpie_local_dev_key_2026`.
