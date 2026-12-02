"""Vercel Python Serverless Function for secure portfolio contact delivery via Resend."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler
import json
import os
import re
import socket
import ssl
import sys
import urllib.error
import urllib.request


MAX_BODY_BYTES = 32768
HTTPS_TIMEOUT_SECONDS = 10
RESEND_API_URL = "https://api.resend.com/emails"
DEFAULT_FROM_EMAIL = "Portfolio Contact <onboarding@resend.dev>"
DEFAULT_TO_EMAIL = "adrindalmeda14@gmail.com"
EMAIL_REGEX = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]{2,}$")


class ResendDeliveryError(Exception):
    """Represents a Resend delivery failure with a secret-safe category."""

    def __init__(self, category: str, status_code: int | None = None, detail: str = "") -> None:
        super().__init__(category)
        self.category = category
        self.status_code = status_code
        self.detail = detail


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


def resend_is_configured() -> tuple[bool, dict[str, str], list[str]]:
    """Read and validate Resend API settings from environment variables."""
    api_key = "".join(_clean_env("RESEND_API_KEY", "").split())
    from_email = _clean_env("RESEND_FROM_EMAIL", DEFAULT_FROM_EMAIL) or DEFAULT_FROM_EMAIL
    to_email = _clean_env("CONTACT_TO_EMAIL", DEFAULT_TO_EMAIL) or DEFAULT_TO_EMAIL

    cfg = {
        "api_key": api_key,
        "from_email": from_email,
        "to_email": to_email,
    }

    missing_or_invalid: list[str] = []
    if not api_key or api_key.startswith("your-"):
        missing_or_invalid.append("RESEND_API_KEY")
    if "\r" in from_email or "\n" in from_email or not from_email:
        missing_or_invalid.append("RESEND_FROM_EMAIL")
    if "\r" in to_email or "\n" in to_email or not to_email or not EMAIL_REGEX.match(to_email):
        missing_or_invalid.append("CONTACT_TO_EMAIL")

    return len(missing_or_invalid) == 0, cfg, missing_or_invalid


def build_resend_payload(data: dict[str, str], cfg: dict[str, str]) -> dict[str, object]:
    """Construct the JSON payload for Resend POST /emails with Reply-To preserved."""
    subject = data["subject"] or f"Portfolio Inquiry from {data['name']}"
    body = (
        f"Name: {data['name']}\n"
        f"Email: {data['email']}\n"
        f"Subject: {data['subject'] or '(No subject)'}\n\n"
        f"Message:\n{data['message']}\n"
    )
    return {
        "from": cfg["from_email"],
        "to": [cfg["to_email"]],
        "reply_to": data["email"],
        "subject": subject,
        "text": body,
    }


def _extract_safe_error_name(exc: urllib.error.HTTPError) -> str:
    """Extract only Resend's short alphanumeric error identifier, never secrets or body text."""
    try:
        raw = exc.read(2048).decode("utf-8", errors="ignore")
        parsed = json.loads(raw)
        if isinstance(parsed, dict) and parsed.get("name"):
            cleaned = re.sub(r"[^A-Za-z0-9_-]", "", str(parsed["name"]))[:48]
            if cleaned:
                return cleaned
    except Exception:
        pass
    return "http_error"


def deliver_via_resend(payload: dict[str, object], cfg: dict[str, str]) -> str:
    """Send the contact email over HTTPS to Resend and require a message ID back."""
    headers = {
        "Authorization": f"Bearer {cfg['api_key']}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "adrin-portfolio-contact/1.0",
    }
    req = urllib.request.Request(
        RESEND_API_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )

    try:
        with urllib.request.urlopen(
            req,
            timeout=HTTPS_TIMEOUT_SECONDS,
            context=ssl.create_default_context(),
        ) as resp:
            status = getattr(resp, "status", None) or resp.getcode()
            raw_body = resp.read(4096).decode("utf-8", errors="ignore")
    except urllib.error.HTTPError as exc:
        safe_name = _extract_safe_error_name(exc)
        if exc.code in (401, 403):
            raise ResendDeliveryError("resend_auth_failed", exc.code, safe_name) from exc
        if exc.code == 429:
            raise ResendDeliveryError("resend_rate_limited", exc.code, safe_name) from exc
        if 400 <= exc.code < 500:
            raise ResendDeliveryError("resend_bad_request", exc.code, safe_name) from exc
        raise ResendDeliveryError("resend_server_error", exc.code, safe_name) from exc
    except (TimeoutError, socket.timeout) as exc:
        raise ResendDeliveryError("resend_timeout", None, "timeout") from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (TimeoutError, socket.timeout)):
            raise ResendDeliveryError("resend_timeout", None, "timeout") from exc
        raise ResendDeliveryError("resend_connection_error", None, type(exc.reason).__name__) from exc
    except (ssl.SSLError, OSError) as exc:
        raise ResendDeliveryError("resend_connection_error", None, type(exc).__name__) from exc

    try:
        parsed = json.loads(raw_body)
    except (ValueError, TypeError) as exc:
        raise ResendDeliveryError("resend_server_error", status, "invalid_json") from exc

    msg_id = parsed.get("id") if isinstance(parsed, dict) else None
    if 200 <= int(status) < 300 and isinstance(msg_id, str) and msg_id.strip():
        return msg_id.strip()

    raise ResendDeliveryError("resend_server_error", int(status), "missing_id")


def classify_delivery_error(exc: Exception) -> tuple[str, str]:
    """Return a secret-free diagnostic category and stderr log line."""
    if isinstance(exc, ResendDeliveryError):
        status_label = str(exc.status_code) if exc.status_code is not None else "none"
        log_line = (
            f"[contact] delivery_failed category={exc.category} "
            f"http_status={status_label} detail={exc.detail}"
        )
        return exc.category, log_line

    exc_type = type(exc).__name__
    return (
        "resend_server_error",
        f"[contact] delivery_failed category=resend_server_error exc_type={exc_type}",
    )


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
            self._send_json(
                413 if length > MAX_BODY_BYTES else 400,
                {"ok": False, "error": "Invalid request size."},
            )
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

        configured, cfg, missing_or_invalid = resend_is_configured()
        if not configured:
            print(
                f"[contact] config_error missing_or_invalid={','.join(missing_or_invalid)}",
                file=sys.stderr,
                flush=True,
            )
            self._send_json(
                503,
                {"ok": False, "error": "Unable to deliver message.", "code": "config_error"},
            )
            return

        payload = build_resend_payload(data, cfg)
        try:
            deliver_via_resend(payload, cfg)
        except Exception as exc:
            category, log_line = classify_delivery_error(exc)
            print(log_line, file=sys.stderr, flush=True)
            self._send_json(
                502,
                {"ok": False, "error": "Unable to deliver message.", "code": category},
            )
            return

        self._send_json(200, {"ok": True})
