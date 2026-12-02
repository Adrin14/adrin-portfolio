"""Vercel Python Serverless Function for secure portfolio contact delivery."""

from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler
import json
import os
import re
import smtplib


MAX_BODY_BYTES = 32768
EMAIL_REGEX = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]{2,}$")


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
    sender_display = data["name"].replace('"', "'")
    msg["From"] = f'"{sender_display} via Portfolio" <{smtp_user}>'
    msg["To"] = to_email
    msg["Reply-To"] = f'"{sender_display}" <{data["email"]}>'
    msg["Subject"] = data["subject"] or f"Portfolio Inquiry from {data['name']}"

    body = (
        f"Name: {data['name']}\n"
        f"Email: {data['email']}\n"
        f"Subject: {data['subject'] or '(No subject)'}\n\n"
        f"Message:\n{data['message']}\n"
    )
    msg.set_content(body, charset="utf-8")
    return msg


def smtp_is_configured() -> tuple[bool, dict[str, str]]:
    """Read SMTP settings from Vercel environment variables and validate completeness."""
    host = os.environ.get("SMTP_HOST", "smtp.gmail.com").strip() or "smtp.gmail.com"
    port = os.environ.get("SMTP_PORT", "465").strip() or "465"
    security = os.environ.get("SMTP_SECURITY", "ssl").strip().lower() or "ssl"
    user = os.environ.get("SMTP_USER", "").strip()
    password = os.environ.get("SMTP_APP_PASSWORD", "").strip()
    to_email = os.environ.get("CONTACT_TO_EMAIL", "adrindalmeda14@gmail.com").strip() or "adrindalmeda14@gmail.com"

    cfg = {
        "host": host,
        "port": port,
        "security": security,
        "user": user,
        "password": password,
        "to_email": to_email,
    }
    if security == "none":
        if host not in {"127.0.0.1", "localhost"} or not user:
            return False, cfg
        return True, cfg

    if not user or not password or password.startswith("your-"):
        return False, cfg
    return True, cfg


def deliver_email(msg: EmailMessage, cfg: dict[str, str]) -> None:
    """Deliver email via SMTP SSL, STARTTLS, or local loopback SMTP."""
    port = int(cfg["port"])
    host = cfg["host"]
    security = cfg["security"]

    if security == "ssl":
        with smtplib.SMTP_SSL(host, port, timeout=15) as server:
            server.login(cfg["user"], cfg["password"])
            server.send_message(msg)
    elif security == "starttls":
        with smtplib.SMTP(host, port, timeout=15) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(cfg["user"], cfg["password"])
            server.send_message(msg)
    elif security == "none" and host in {"127.0.0.1", "localhost"}:
        with smtplib.SMTP(host, port, timeout=15) as server:
            server.send_message(msg)
    else:
        raise ValueError(f"Unsupported SMTP_SECURITY mode: {security}")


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

        configured, cfg = smtp_is_configured()
        if not configured:
            self._send_json(503, {"ok": False, "error": "Email service is not configured."})
            return

        msg = build_contact_email(data, cfg["user"], cfg["to_email"])
        try:
            deliver_email(msg, cfg)
        except Exception:
            self._send_json(502, {"ok": False, "error": "Unable to deliver message."})
            return

        self._send_json(200, {"ok": True})
