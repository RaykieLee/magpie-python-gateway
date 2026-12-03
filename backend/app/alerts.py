from __future__ import annotations

import asyncio
import smtplib
import ssl
import threading
import time
from email.message import EmailMessage

from sqlalchemy.orm import Session

from .crypto import decrypt_secret
from .database import SessionLocal
from .models import AlertConfig, AlertLog


def _send_smtp_sync(
    host: str,
    port: int,
    username: str,
    password: str,
    use_tls: bool,
    use_ssl: bool,
    from_email: str,
    to_emails: list[str],
    subject: str,
    body: str,
) -> None:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = from_email or username
    msg["To"] = ", ".join(to_emails)
    msg.set_content(body)

    context = ssl.create_default_context()
    if use_ssl:
        with smtplib.SMTP_SSL(host, port, timeout=15, context=context) as server:
            if username:
                server.login(username, password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=15) as server:
            server.ehlo()
            if use_tls:
                server.starttls(context=context)
                server.ehlo()
            if username:
                server.login(username, password)
            server.send_message(msg)


class AlertManager:
    """Async SMTP email alert dispatcher with anti-storm deduplication cooldown."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last_sent: dict[str, float] = {}

    def _should_send(self, dedup_key: str, cooldown_minutes: int) -> bool:
        now = time.time()
        window = max(60, cooldown_minutes * 60)
        with self._lock:
            last = self._last_sent.get(dedup_key)
            if last is not None and (now - last) < window:
                return False
            self._last_sent[dedup_key] = now
            return True

    async def _dispatch(
        self,
        event_type: str,
        severity: str,
        dedup_key: str,
        subject: str,
        body: str,
        force: bool = False,
    ) -> dict[str, object]:
        with SessionLocal() as db:
            cfg = db.query(AlertConfig).filter(AlertConfig.id == 1).first()
            if cfg is None:
                return {"ok": False, "skipped": True, "error": "SMTP alert config not initialized"}
            if not force:
                if not cfg.enabled:
                    return {"ok": False, "skipped": True, "error": "Alerting disabled"}
                if event_type == "failover" and not cfg.alert_on_failover:
                    return {"ok": False, "skipped": True, "error": "Failover alert disabled"}
                if event_type == "all_failed" and not cfg.alert_on_all_failed:
                    return {"ok": False, "skipped": True, "error": "All-failed alert disabled"}
                if event_type == "low_balance" and not cfg.alert_on_low_balance:
                    return {"ok": False, "skipped": True, "error": "Low-balance alert disabled"}
                if not self._should_send(dedup_key, cfg.cooldown_minutes):
                    return {"ok": False, "skipped": True, "error": "Deduplicated within cooldown window"}

            recipients = [e.strip() for e in (cfg.to_emails or []) if e and e.strip()]
            if not cfg.smtp_host or not recipients:
                err_msg = "SMTP host or recipients not configured"
                if force:
                    db.add(
                        AlertLog(
                            event_type=event_type,
                            severity=severity,
                            subject=subject,
                            message=body,
                            recipients=recipients,
                            status="failed",
                            error_message=err_msg,
                        )
                    )
                    db.commit()
                return {"ok": False, "error": err_msg}

            password = decrypt_secret(cfg.smtp_password_encrypted)
            smtp_host = cfg.smtp_host
            smtp_port = cfg.smtp_port
            smtp_user = cfg.smtp_username
            use_tls = cfg.use_tls
            use_ssl = cfg.use_ssl
            from_email = cfg.from_email or cfg.smtp_username

        status = "sent"
        err_text: str | None = None
        try:
            await asyncio.to_thread(
                _send_smtp_sync,
                smtp_host,
                smtp_port,
                smtp_user,
                password,
                use_tls,
                use_ssl,
                from_email,
                recipients,
                subject,
                body,
            )
        except Exception as exc:
            status = "failed"
            err_text = str(exc)[:400]

        with SessionLocal() as db:
            db.add(
                AlertLog(
                    event_type=event_type,
                    severity=severity,
                    subject=subject,
                    message=body,
                    recipients=recipients,
                    status=status,
                    error_message=err_text,
                )
            )
            db.commit()

        return {"ok": status == "sent", "status": status, "error": err_text}

    def fire_background(
        self,
        event_type: str,
        severity: str,
        dedup_key: str,
        subject: str,
        body: str,
    ) -> None:
        """Schedule alert delivery asynchronously without blocking the gateway request."""
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self._dispatch(event_type, severity, dedup_key, subject, body, force=False))
        except RuntimeError:
            # No running event loop (e.g. sync context)
            pass

    def emit_failover(
        self,
        route_name: str,
        failed_provider: str,
        failed_model: str,
        http_status: int,
        error_msg: str,
        fallback_provider: str,
        fallback_model: str,
        request_id: str,
    ) -> None:
        dedup = f"failover:{failed_provider}:{failed_model}:{http_status}"
        subject = f"[Magpie Gateway][Warning] Failover triggered: {failed_provider}/{failed_model} (HTTP {http_status})"
        body = (
            f"Magpie Gateway automatically failed over a request.\n\n"
            f"- Request ID: {request_id}\n"
            f"- Route / Model: {route_name}\n"
            f"- Failed Upstream: {failed_provider}/{failed_model} (HTTP {http_status})\n"
            f"- Error: {error_msg}\n"
            f"- Switched To: {fallback_provider}/{fallback_model}\n"
        )
        self.fire_background("failover", "warning", dedup, subject, body)

    def emit_all_failed(
        self,
        route_name: str,
        http_status: int,
        error_msg: str,
        attempts_count: int,
        request_id: str,
    ) -> None:
        dedup = f"all_failed:{route_name}:{http_status}"
        subject = f"[Magpie Gateway][Critical] All candidates failed for '{route_name}' (HTTP {http_status})"
        body = (
            f"All upstream candidates failed for route '{route_name}'.\n\n"
            f"- Request ID: {request_id}\n"
            f"- Attempts Tried: {attempts_count}\n"
            f"- Last Status: HTTP {http_status}\n"
            f"- Last Error: {error_msg}\n"
        )
        self.fire_background("all_failed", "critical", dedup, subject, body)

    def emit_low_balance(
        self,
        provider_name: str,
        provider_slug: str,
        key_label: str,
        key_masked: str,
        balance_display: str,
        balance_numeric: float,
        threshold: float,
    ) -> None:
        dedup = f"low_balance:{provider_slug}:{key_masked}"
        who = f"{key_label} ({key_masked})" if key_label else key_masked
        subject = f"[Magpie Gateway][Low Balance] {provider_name} · {who} remaining {balance_display}"
        body = (
            f"Provider API key balance dropped below your configured alert threshold.\n\n"
            f"- Provider: {provider_name} ({provider_slug})\n"
            f"- API Key: {who}\n"
            f"- Current Balance: {balance_display} (numeric: {balance_numeric:.2f})\n"
            f"- Alert Threshold: {threshold:.2f}\n"
        )
        self.fire_background("low_balance", "warning", dedup, subject, body)

    async def send_test_email(self, db: Session) -> dict[str, object]:
        cfg = db.query(AlertConfig).filter(AlertConfig.id == 1).first()
        if cfg is None or not cfg.smtp_host or not (cfg.to_emails or []):
            return {"ok": False, "error": "Please save SMTP host and at least one recipient email first."}
        return await self._dispatch(
            event_type="test",
            severity="info",
            dedup_key="test",
            subject="[Magpie Gateway] SMTP Alert Test Email",
            body="This is a test email from Magpie Python Gateway confirming your SMTP alerting configuration works.",
            force=True,
        )


alert_manager = AlertManager()
