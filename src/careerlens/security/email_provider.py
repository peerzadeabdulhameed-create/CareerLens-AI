"""Transactional email delivery providers for Password-Reset OTP (Resend primary + SMTP)."""

from __future__ import annotations

import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from typing import TYPE_CHECKING, Protocol

import httpx

from careerlens.security.logging_utils import redact_sensitive_text

if TYPE_CHECKING:
    from careerlens.config import AppSettings

RESEND_EMAILS_ENDPOINT = "https://api.resend.com/emails"


class EmailDeliveryError(Exception):
    """Raised when an email OTP cannot be handed off to the configured mail provider."""


@dataclass(frozen=True, slots=True)
class EmailSendResult:
    """Sanitized result returned after handing off an OTP email."""

    ok: bool
    provider: str
    message_id: str = ""
    error_summary: str = ""


class EmailDeliveryProvider(Protocol):
    """Abstract email sender for CareerLens AI verification codes."""

    def send_password_reset_otp(
        self,
        *,
        to_email: str,
        otp_code: str,
        expires_minutes: int,
    ) -> EmailSendResult:
        """Deliver a single-use 6-digit password reset code safely."""


def _build_otp_email_content(
    *,
    otp_code: str,
    expires_minutes: int,
) -> tuple[str, str, str]:
    subject = "CareerLens AI — Your Password Reset Verification Code"
    text_body = (
        "CareerLens AI Password Reset Verification\n\n"
        f"Your 6-digit verification code is: {otp_code}\n\n"
        f"This code expires in {expires_minutes} minutes and can only be used once.\n"
        "If you did not request a password reset, you can safely ignore this email."
    )
    html_body = (
        "<div style=\"font-family:Inter,Arial,sans-serif;max-width:520px;margin:0 auto;"
        "padding:24px;color:#1e293b;\">"
        "<h2 style=\"margin:0 0 12px;color:#4f46e5;\">CareerLens AI</h2>"
        "<p style=\"margin:0 0 16px;font-size:15px;\">"
        "Use the verification code below to reset your CareerLens AI password:"
        "</p>"
        "<div style=\"font-size:28px;font-weight:700;letter-spacing:6px;padding:14px 20px;"
        "background:#f5f3ff;border:1px solid #ddd6fe;border-radius:10px;text-align:center;"
        "color:#312e81;margin:0 0 16px;\">"
        f"{otp_code}"
        "</div>"
        f"<p style=\"margin:0 0 8px;font-size:13px;color:#475569;\">"
        f"This code expires in <strong>{expires_minutes} minutes</strong> and is single-use."
        "</p>"
        "<p style=\"margin:0;font-size:12px;color:#64748b;\">"
        "If you did not request a password reset, ignore this message; your password stays unchanged."
        "</p>"
        "</div>"
    )
    return subject, text_body, html_body


class DisabledEmailProvider:
    """Fail-closed placeholder provider when email delivery is not configured."""

    def send_password_reset_otp(
        self,
        *,
        to_email: str,
        otp_code: str,
        expires_minutes: int,
    ) -> EmailSendResult:
        raise EmailDeliveryError("Email OTP delivery is disabled or unconfigured.")


class ResendEmailProvider:
    """Primary transactional email delivery using Resend HTTPS REST API over httpx."""

    def __init__(
        self,
        *,
        api_key: str,
        from_address: str,
        from_name: str = "CareerLens AI",
        timeout_seconds: float = 10.0,
        endpoint: str = RESEND_EMAILS_ENDPOINT,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._api_key = api_key.strip()
        self._from_address = from_address.strip()
        self._from_name = from_name.strip() or "CareerLens AI"
        self._timeout = float(timeout_seconds)
        self._endpoint = endpoint
        self._transport = transport

    def send_password_reset_otp(
        self,
        *,
        to_email: str,
        otp_code: str,
        expires_minutes: int,
    ) -> EmailSendResult:
        if not self._api_key or not self._from_address:
            raise EmailDeliveryError("Resend email provider is missing required credentials.")

        subject, text_body, html_body = _build_otp_email_content(
            otp_code=otp_code,
            expires_minutes=expires_minutes,
        )
        sender = (
            f"{self._from_name} <{self._from_address}>"
            if "<" not in self._from_address
            else self._from_address
        )
        payload = {
            "from": sender,
            "to": [to_email.strip()],
            "subject": subject,
            "text": text_body,
            "html": html_body,
        }
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        extra_scrub = (self._api_key, otp_code)
        try:
            with httpx.Client(timeout=self._timeout, transport=self._transport) as client:
                resp = client.post(self._endpoint, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            safe_err = redact_sensitive_text(str(exc), extra_secrets=extra_scrub)
            raise EmailDeliveryError(f"Resend network request failed: {safe_err}") from exc

        if resp.status_code < 200 or resp.status_code >= 300:
            safe_body = redact_sensitive_text(resp.text[:240], extra_secrets=extra_scrub)
            raise EmailDeliveryError(
                f"Resend API rejected email delivery (HTTP {resp.status_code}): {safe_body}"
            )

        msg_id = ""
        try:
            data = resp.json()
            if isinstance(data, dict):
                msg_id = str(data.get("id") or "")
        except ValueError:
            msg_id = ""
        return EmailSendResult(ok=True, provider="resend", message_id=msg_id)


class SmtpEmailProvider:
    """Optional TLS SMTP fallback adapter using Python stdlib smtplib."""

    def __init__(
        self,
        *,
        host: str,
        port: int = 587,
        from_address: str,
        from_name: str = "CareerLens AI",
        username: str | None = None,
        password: str | None = None,
        use_tls: bool = True,
        timeout_seconds: float = 10.0,
    ) -> None:
        self._host = host.strip()
        self._port = int(port)
        self._from_address = from_address.strip()
        self._from_name = from_name.strip() or "CareerLens AI"
        self._username = username.strip() if username else None
        self._password = password
        self._use_tls = bool(use_tls)
        self._timeout = float(timeout_seconds)

    def send_password_reset_otp(
        self,
        *,
        to_email: str,
        otp_code: str,
        expires_minutes: int,
    ) -> EmailSendResult:
        if not self._host or not self._from_address:
            raise EmailDeliveryError("SMTP provider is missing host or sender address.")

        subject, text_body, html_body = _build_otp_email_content(
            otp_code=otp_code,
            expires_minutes=expires_minutes,
        )
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = (
            f"{self._from_name} <{self._from_address}>"
            if "<" not in self._from_address
            else self._from_address
        )
        msg["To"] = to_email.strip()
        msg.set_content(text_body)
        msg.add_alternative(html_body, subtype="html")

        extra_scrub = tuple(s for s in (self._password, otp_code) if s)
        ctx = ssl.create_default_context()
        try:
            if self._port == 465 and not self._use_tls:
                with smtplib.SMTP_SSL(
                    self._host, self._port, timeout=self._timeout, context=ctx
                ) as server:
                    if self._username and self._password:
                        server.login(self._username, self._password)
                    server.send_message(msg)
            else:
                with smtplib.SMTP(self._host, self._port, timeout=self._timeout) as server:
                    server.ehlo()
                    if self._use_tls:
                        server.starttls(context=ctx)
                        server.ehlo()
                    if self._username and self._password:
                        server.login(self._username, self._password)
                    server.send_message(msg)
        except Exception as exc:
            safe_err = redact_sensitive_text(str(exc), extra_secrets=extra_scrub)
            raise EmailDeliveryError(f"SMTP delivery failed: {safe_err}") from exc

        return EmailSendResult(ok=True, provider="smtp")


def build_email_provider(
    settings: AppSettings,
    *,
    http_transport: httpx.BaseTransport | None = None,
) -> EmailDeliveryProvider:
    """Instantiate configured email delivery provider from AppSettings safely."""
    if settings.email_provider == "resend":
        if settings.resend_api_key is None or not settings.email_from_address:
            return DisabledEmailProvider()
        return ResendEmailProvider(
            api_key=settings.resend_api_key.get_secret_value(),
            from_address=settings.email_from_address,
            from_name=settings.email_from_name,
            timeout_seconds=settings.http_timeout_seconds,
            transport=http_transport,
        )
    if settings.email_provider == "smtp":
        if not settings.smtp_host or not settings.email_from_address:
            return DisabledEmailProvider()
        return SmtpEmailProvider(
            host=settings.smtp_host,
            port=settings.smtp_port,
            from_address=settings.email_from_address,
            from_name=settings.email_from_name,
            username=settings.smtp_username,
            password=settings.smtp_password.get_secret_value() if settings.smtp_password else None,
            use_tls=settings.smtp_use_tls,
            timeout_seconds=settings.http_timeout_seconds,
        )
    return DisabledEmailProvider()
