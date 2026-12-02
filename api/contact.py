"""Vercel Python Serverless Function for secure portfolio contact delivery."""

from __future__ import annotations

from email.headerregistry import Address
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler
import json
import os
import re
import smtplib
import socket
import ssl
import sys


MAX_BODY_BYTES = 32768
SMTP_TIMEOUT_SECONDS = 8
EMAIL_REGEX = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]{2,}$")


def _clean_env(name: str, default: str = "") -> str:
    """Read an environment variable and strip whitespace and matching quotes."""
    raw = os.environ.get(name)
    if raw is None:
        return default
    val = raw.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in {'"', "'"}:
        val = val[1:-1].strip()
    return val


def validate_contact_payload(payload: object) -> tuple[dict[str, str] | None, str | None]:
    """Validate required fields, formatting, lengths, and CRLF header safety."""
    if not isinstance(payload, dict):
        return None, "Invalid request payload."

    name = str(payload.get("name", "")).strip()
    sender_email = str(payload.get("email", "")).strip()
    subject = str(payload.get("subject", "")).strip()
    message = str(payload.get("message", "")).strip()

    for single_line in (name, sender_email, subject):
        if "\r" in single_line or "\n" in single_line:
            return None, "Invalid line breaks in header fields."

    if not name or not sender_email or not message:
        return None, "Please complete all required fields."
    if not EMAIL_REGEX.match(sender_email):
        return None, "Please enter a valid email address."
    if len(name) > 120 or len(sender_email) > 254 or len(subject) > 200 or len(message) > 5000:
        return None, "One or more fields exceed the allowed length."

    return {
        "name": name,
        "email": sender_email,
        "subject": subject,
        "message": message,
    }, None


def build_contact_email(data: dict[str, str], smtp_user: str, to_email: str) -> EmailMessage:
    """Construct an RFC 5322 email with Reply-To set to the recruiter's address."""
    msg = EmailMessage()
    msg["From"] = Address(display_name=f"{data['name']} via Portfolio", addr_spec=smtp_user)
    msg["To"] = Address(addr_spec=to_email)
    msg["Reply-To"] = Address(display_name=data["name"], addr_spec=data["email"])
    msg["Subject"] = data["subject"] or f"Portfolio Inquiry from {data['name']}"

    body = (
        f"Name: {data['name']}\n"
        f"Email: {data['email']}\n"
        f"Subject: {data['subject'] or '(No subject)'}\n\n"
        f"Message:\n{data['message']}\n"
    )
    msg.set_content(body, charset="utf-8")
    return msg


def smtp_is_configured() -> tuple[bool, dict[str, str], list[str]]:
    """Read and sanitize SMTP settings from environment variables without exposing secrets."""
    host = _clean_env("SMTP_HOST", "smtp.gmail.com") or "smtp.gmail.com"
    port = _clean_env("SMTP_PORT", "465") or "465"
    security = (_clean_env("SMTP_SECURITY", "ssl") or "ssl").lower()
    user = _clean_env("SMTP_USER", "")
    password = "".join(_clean_env("SMTP_APP_PASSWORD", "").split())
    to_email = _clean_env("CONTACT_TO_EMAIL", "adrindalmeda14@gmail.com") or "adrindalmeda14@gmail.com"

    cfg = {
        "host": host,
        "port": port,
        "security": security,
        "user": user,
        "password": password,
        "to_email": to_email,
    }

    missing_or_invalid: list[str] = []
    if not port.isdigit() or not (1 <= int(port) <= 65535):
        missing_or_invalid.append("SMTP_PORT")
    if security not in {"ssl", "starttls", "none"}:
        missing_or_invalid.append("SMTP_SECURITY")
    if not user or not EMAIL_REGEX.match(user):
        missing_or_invalid.append("SMTP_USER")
    if not to_email or not EMAIL_REGEX.match(to_email):
        missing_or_invalid.append("CONTACT_TO_EMAIL")

    if security == "none":
        if host not in {"127.0.0.1", "localhost"}:
            missing_or_invalid.append("SMTP_HOST")
    else:
        if not password or password.startswith("your-"):
            missing_or_invalid.append("SMTP_APP_PASSWORD")

    return len(missing_or_invalid) == 0, cfg, missing_or_invalid


def _send_once(
    msg: EmailMessage,
    host: str,
    port: int,
    security: str,
    user: str,
    password: str,
    to_email: str,
) -> None:
    """Open a single SMTP session, authenticate when required, and transmit the message."""
    context = ssl.create_default_context()
    if security == "ssl":
        with smtplib.SMTP_SSL(host, port, timeout=SMTP_TIMEOUT_SECONDS, context=context) as server:
            server.ehlo()
            server.login(user, password)
            server.send_message(msg, from_addr=user, to_addrs=[to_email])
    elif security == "starttls":
        with smtplib.SMTP(host, port, timeout=SMTP_TIMEOUT_SECONDS) as server:
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()
            server.login(user, password)
            server.send_message(msg, from_addr=user, to_addrs=[to_email])
    elif security == "none" and host in {"127.0.0.1", "localhost"}:
        with smtplib.SMTP(host, port, timeout=SMTP_TIMEOUT_SECONDS) as server:
            server.send_message(msg, from_addr=user, to_addrs=[to_email])
    else:
        raise ValueError("Unsupported SMTP_SECURITY mode")


def deliver_email(msg: EmailMessage, cfg: dict[str, str]) -> None:
    """Deliver email with automatic Gmail 465 SSL -> 587 STARTTLS transport fallback."""
    port = int(cfg["port"])
    host = cfg["host"]
    security = cfg["security"]
    user = cfg["user"]
    password = cfg["password"]
    to_email = cfg["to_email"]

    try:
        _send_once(msg, host, port, security, user, password, to_email)
    except smtplib.SMTPResponseException:
        raise
    except (
        TimeoutError,
        socket.timeout,
        ssl.SSLError,
        smtplib.SMTPConnectError,
        smtplib.SMTPServerDisconnected,
        OSError,
    ) as exc:
        if host == "smtp.gmail.com" and security == "ssl" and port == 465:
            print(
                f"[contact] retry=starttls_587 reason={type(exc).__name__} primary=smtp.gmail.com:465",
                file=sys.stderr,
                flush=True,
            )
            _send_once(msg, host, 587, "starttls", user, password, to_email)
        else:
            raise


def classify_delivery_error(exc: Exception, cfg: dict[str, str]) -> tuple[str, str]:
    """Map an SMTP delivery exception to a safe diagnostic category and secret-free log line."""
    exc_type = type(exc).__name__
    host = cfg.get("host", "")
    port = cfg.get("port", "")
    security = cfg.get("security", "")

    if isinstance(exc, smtplib.SMTPAuthenticationError):
        category = "smtp_auth_failed"
        detail = f"smtp_code={exc.smtp_code} pass_len={len(cfg.get('password', ''))}"
    elif isinstance(exc, smtplib.SMTPResponseException):
        category = "smtp_rejected"
        detail = f"smtp_code={exc.smtp_code} exc_type={exc_type}"
    elif isinstance(exc, ssl.SSLError):
        category = "tls_error"
        detail = f"exc_type={exc_type} reason={getattr(exc, 'reason', 'unknown')}"
    elif isinstance(exc, (TimeoutError, socket.timeout)):
        category = "smtp_timeout"
        detail = f"exc_type={exc_type} timeout_s={SMTP_TIMEOUT_SECONDS}"
    elif isinstance(exc, socket.gaierror):
        category = "dns_error"
        detail = f"exc_type={exc_type} errno={getattr(exc, 'errno', 'unknown')}"
    elif isinstance(exc, (smtplib.SMTPConnectError, smtplib.SMTPServerDisconnected, OSError)):
        category = "connection_error"
        detail = f"exc_type={exc_type} errno={getattr(exc, 'errno', 'unknown')}"
    elif isinstance(exc, ValueError):
        category = "config_error"
        detail = f"exc_type={exc_type}"
    else:
        category = "delivery_error"
        detail = f"exc_type={exc_type}"

    log_line = (
        f"[contact] delivery_failed category={category} "
        f"host={host} port={port} security={security} {detail}"
    )
    return category, log_line


class handler(BaseHTTPRequestHandler):
    """Vercel serverless HTTP entrypoint for POST /api/contact."""

    def _send_json(self, status: int, body: dict[str, object]) -> None:
        encoded = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(encoded)

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self.send_header("Allow", "POST, OPTIONS")
        self.end_headers()

    def do_GET(self) -> None:
        self._send_json(405, {"ok": False, "error": "Method not allowed."})

    def do_POST(self) -> None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json(400, {"ok": False, "error": "Invalid Content-Length."})
            return

        if length <= 0 or length > MAX_BODY_BYTES:
            self._send_json(413 if length > MAX_BODY_BYTES else 400, {"ok": False, "error": "Invalid request size."})
            return

        try:
            parsed = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(400, {"ok": False, "error": "Invalid JSON body."})
            return

        data, err = validate_contact_payload(parsed)
        if err or data is None:
            self._send_json(400, {"ok": False, "error": err or "Validation failed."})
            return

        configured, cfg, missing_or_invalid = smtp_is_configured()
        if not configured:
            print(
                f"[contact] config_error missing_or_invalid={','.join(missing_or_invalid)}",
                file=sys.stderr,
                flush=True,
            )
            self._send_json(
                503,
                {"ok": False, "error": "Email service is not configured.", "code": "config_missing"},
            )
            return

        msg = build_contact_email(data, cfg["user"], cfg["to_email"])
        try:
            deliver_email(msg, cfg)
        except Exception as exc:
            category, log_line = classify_delivery_error(exc, cfg)
            print(log_line, file=sys.stderr, flush=True)
            self._send_json(502, {"ok": False, "error": "Unable to deliver message.", "code": category})
            return

        self._send_json(200, {"ok": True})
