from __future__ import annotations

import json
import os
import tempfile

# Use an isolated temp data directory for tests
_tmp_dir = tempfile.mkdtemp(prefix="magpie_gw_test_")
os.environ["MAGPIE_DATA_DIR"] = _tmp_dir

from fastapi.testclient import TestClient

from app.main import app
from app.seed import DEMO_API_KEY


def test_health_and_seed():
    with TestClient(app) as client:
        res = client.get("/health")
        assert res.status_code == 200
        assert res.json()["status"] == "ok"

        providers = client.get("/api/admin/providers").json()
        assert len(providers) >= 3
        # Ensure plaintext API keys are NEVER exposed
        for p in providers:
            assert "api_key_encrypted" not in p
            assert "sk-mock-openai-primary-0001" not in json.dumps(p)
            assert p["api_key_masked"]


def test_api_key_auth_and_acl():
    with TestClient(app) as client:
        # Missing key -> 401
        r = client.get("/v1/models")
        assert r.status_code == 401

        # Valid demo key -> 200
        r = client.get("/v1/models", headers={"Authorization": f"Bearer {DEMO_API_KEY}"})
        assert r.status_code == 200
        ids = [m["id"] for m in r.json()["data"]]
        assert "default-chat" in ids
        assert "failover-demo" in ids

        # Create a restricted key allowed ONLY on 'default-chat'
        created = client.post(
            "/api/admin/keys",
            json={"name": "Restricted Key", "allowed_groups": ["default-chat"], "rate_limit_rpm": 30},
        )
        assert created.status_code == 201
        raw_key = created.json()["raw_key"]

        # Allowed group works
        ok = client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {raw_key}"},
            json={"model": "default-chat", "messages": [{"role": "user", "content": "Hello"}]},
        )
        assert ok.status_code == 200

        # Disallowed group -> 403
        denied_group = client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {raw_key}"},
            json={"model": "failover-demo", "messages": [{"role": "user", "content": "Hello"}]},
        )
        assert denied_group.status_code == 403

        # Direct provider bypass -> 403
        denied_direct = client.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {raw_key}"},
            json={"model": "mock-anthropic/claude-sonnet-4-5", "messages": [{"role": "user", "content": "Hello"}]},
        )
        assert denied_direct.status_code == 403


def test_failover_and_redaction_roundtrip():
    with TestClient(app) as client:
        secret_email = "alice.secret@example.com"
        secret_key = "sk-live-secret9999888877776666"
        res = client.post(
            "/api/admin/playground/chat",
            json={
                "model": "failover-demo",
                "message": f"Contact {secret_email} with key {secret_key}",
                "session_id": "test-sess-1",
            },
        )
        assert res.status_code == 200
        data = res.json()

        # Verify failover: attempt 1 failed on mock-flaky (429), attempt 2 succeeded on mock-openai
        assert len(data["attempts"]) == 2
        assert data["attempts"][0]["provider_slug"] == "mock-flaky"
        assert data["attempts"][0]["http_status"] == 429
        assert data["attempts"][1]["provider_slug"] == "mock-openai"
        assert data["attempts"][1]["status"] == "succeeded"

        # Verify upstream redacted payload does NOT contain plaintext secrets
        upstream_str = json.dumps(data["redacted_messages"])
        assert secret_email not in upstream_str
        assert secret_key not in upstream_str
        assert "__MP_EMAIL_" in upstream_str
        assert ("__MP_API_KEY_" in upstream_str) or ("__MP_SECRET_" in upstream_str)

        # Verify client response restored both secrets seamlessly!
        reply_content = data["response"]["choices"][0]["message"]["content"]
        assert secret_email in reply_content
        assert secret_key in reply_content


def test_streaming_sse_split_placeholder_restoration():
    with TestClient(app) as client:
        email = "bob.stream@corp.io"
        with client.stream(
            "POST",
            "/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {DEMO_API_KEY}",
                "X-Session-Id": "sse-sess-1",
            },
            json={
                "model": "default-chat",
                "stream": True,
                "messages": [{"role": "user", "content": f"Please email {email} right now"}],
            },
        ) as resp:
            assert resp.status_code == 200
            assert resp.headers.get("x-magpie-redactions") == "1"
            assembled = []
            for line in resp.iter_lines():
                if not line or not line.startswith("data: "):
                    continue
                payload = line[6:]
                if payload == "[DONE]":
                    break
                chunk = json.loads(payload)
                delta = chunk["choices"][0].get("delta") or {}
                if delta.get("content"):
                    assembled.append(delta["content"])

        full_text = "".join(assembled)
        assert email in full_text
        assert "__MP_EMAIL_" not in full_text


def test_tool_calls_redaction_and_restoration():
    with TestClient(app) as client:
        email = "tool.user@example.org"
        resp = client.post(
            "/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {DEMO_API_KEY}",
                "X-Session-Id": "tool-sess-1",
            },
            json={
                "model": "default-chat",
                "messages": [{"role": "user", "content": f"Lookup {email}"}],
                "tools": [
                    {
                        "type": "function",
                        "function": {
                            "name": "lookup_user",
                            "parameters": {"type": "object", "properties": {"query": {"type": "string"}}},
                        },
                    }
                ],
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        tc = body["choices"][0]["message"]["tool_calls"][0]
        args = json.loads(tc["function"]["arguments"])
        assert args["query"] == email


def test_magpie_rules_and_validators():
    with TestClient(app) as client:
        # Clear cache first
        client.post("/api/admin/masking/cache/clear")

        sample = (
            "DB: postgres://admin:S3cr3tPass99@db.local:5432/app "
            "密码：hunter2026 "
            "合法身份证 11010519491231002X 非法身份证 110105194912310021"
        )
        res = client.post("/api/admin/masking/test", json={"text": sample, "use_semantic_pii": False})
        assert res.status_code == 200
        body = res.json()
        assert body["cache_hit"] is False
        # Capture-group preservation: scheme/user/host preserved, password masked
        assert "postgres://admin:__MP_PASSWORD_" in body["redacted"]
        assert "@db.local:5432/app" in body["redacted"]
        assert "S3cr3tPass99" not in body["redacted"]
        # CJK password masked while label preserved
        assert "密码：__MP_PASSWORD_" in body["redacted"]
        assert "hunter2026" not in body["redacted"]
        # GB 11643-1999 checksum validator: valid ID masked, invalid ID untouched
        assert "11010519491231002X" not in body["redacted"]
        assert "110105194912310021" in body["redacted"]
        # Exact restoration
        assert body["restored"] == sample

        # Second identical call hits the content-hash cache!
        res2 = client.post("/api/admin/masking/test", json={"text": sample, "use_semantic_pii": False})
        assert res2.status_code == 200
        assert res2.json()["cache_hit"] is True
        assert res2.json()["restored"] == sample


def test_layered_tier2_semantic_pii_per_group():
    with TestClient(app) as client:
        client.post("/api/admin/masking/cache/clear")
        text = "客户姓名：张三，联系邮箱 zhangsan@acme.io，住址：北京市朝阳区建国路88号"

        # default-chat has semantic_pii_enabled=False -> only Tier-1 email masked
        r1 = client.post(
            "/api/admin/playground/chat",
            json={"model": "default-chat", "message": text, "session_id": "layer-s1"},
        )
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["semantic_pii_used"] is False
        up1 = json.dumps(d1["redacted_messages"], ensure_ascii=False)
        assert "zhangsan@acme.io" not in up1
        assert "张三" in up1

        # failover-demo has semantic_pii_enabled=True -> Tier-1 email + Tier-2 name & address masked!
        r2 = client.post(
            "/api/admin/playground/chat",
            json={"model": "failover-demo", "message": text, "session_id": "layer-s2"},
        )
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["semantic_pii_used"] is True
        up2 = json.dumps(d2["redacted_messages"], ensure_ascii=False)
        assert "zhangsan@acme.io" not in up2
        assert "张三" not in up2
        assert "北京市朝阳区建国路88号" not in up2
        assert "__MP_PERSON_" in up2
        assert "__MP_ADDRESS_" in up2
        # Client reply restores everything cleanly
        reply = d2["response"]["choices"][0]["message"]["content"]
        assert "张三" in reply
        assert "zhangsan@acme.io" in reply
