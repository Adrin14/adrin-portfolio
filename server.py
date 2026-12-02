"""Static portfolio server and secure contact form SMTP endpoint."""

from email.message import EmailMessage
from functools import partial
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import smtplib
import threading
import time
from urllib.parse import unquote, urlsplit


BASE_DIR = Path(__file__).resolve().parent
MAX_BODY_BYTES = 32768
EMAIL_REGEX = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]{2,}$")
RATE_WINDOW_SECONDS = 600
RATE_MAX_REQUESTS = 5

_rate_lock = threading.Lock()
_rate_buckets: dict[str, list[float]] = {}


def load_dotenv(env_path: Path) -> None:
    """Load key=value pairs from .env without overriding existing env vars."""
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, val)


def is_blocked_path(request_path: str) -> bool:
    """Prevent exposing backend code or dotfile configuration over HTTP."""
    clean = unquote(urlsplit(request_path).path)
    segments = [seg for seg in clean.split("/") if seg]
    for seg in segments:
        if seg == ".." or seg.startswith("."):
            return True
    if segments and segments[0] in {"server.py", "__pycache__", "api"}:
        return True
    return False


def check_rate_limit(client_ip: str) -> bool:
    """Enforce a per-IP sliding window limit unless explicitly disabled for tests."""
    if os.environ.get("DISABLE_RATE_LIMIT") == "1":
        return True
    now = time.monotonic()
    cutoff = now - RATE_WINDOW_SECONDS
    with _rate_lock:
        recent = [ts for ts in _rate_buckets.get(client_ip, []) if ts > cutoff]
        if len(recent) >= RATE_MAX_REQUESTS:
            _rate_buckets[client_ip] = recent
            return False
        recent.append(now)
        _rate_buckets[client_ip] = recent
        return True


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
    """Read SMTP settings from environment variables and verify required credentials."""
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
    """Send the EmailMessage via SSL, STARTTLS, or local loopback SMTP."""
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


class PortfolioHandler(SimpleHTTPRequestHandler):
    """Serve static portfolio pages securely and handle POST /api/contact."""

    def send_json(self, status: int, body: dict[str, object]) -> None:
        encoded = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(encoded)

    def send_head(self):  # type: ignore[override]
        clean_path = urlsplit(self.path).path
        if clean_path in {"/projects", "/projects/"}:
            self.send_response(HTTPStatus.MOVED_PERMANENTLY)
            self.send_header("Location", "/projects.html")
            self.end_headers()
            return None
        if is_blocked_path(self.path):
            self.send_error(HTTPStatus.NOT_FOUND, "File not found")
            return None
        return super().send_head()

    def do_POST(self) -> None:
        route = urlsplit(self.path).path.rstrip("/")
        if route != "/api/contact":
            self.send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Not found."})
            return

        client_ip = self.client_address[0] if self.client_address else "unknown"
        if not check_rate_limit(client_ip):
            self.send_json(HTTPStatus.TOO_MANY_REQUESTS, {"ok": False, "error": "Too many requests. Please wait and try again."})
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self.send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid Content-Length."})
            return

        if length <= 0 or length > MAX_BODY_BYTES:
            status = HTTPStatus.REQUEST_ENTITY_TOO_LARGE if length > MAX_BODY_BYTES else HTTPStatus.BAD_REQUEST
            self.send_json(status, {"ok": False, "error": "Invalid request size."})
            return

        raw_body = self.rfile.read(length)
        try:
            parsed = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self.send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid JSON body."})
            return

        data, err = validate_contact_payload(parsed)
        if err or data is None:
            self.send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": err or "Validation failed."})
            return

        configured, cfg = smtp_is_configured()
        if not configured:
            self.send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"ok": False, "error": "Email service is not configured."})
            return

        msg = build_contact_email(data, cfg["user"], cfg["to_email"])
        try:
            deliver_email(msg, cfg)
        except Exception as exc:  # pragma: no cover - runtime SMTP failure
            self.log_error("SMTP delivery failed: %s", type(exc).__name__)
            self.send_json(HTTPStatus.BAD_GATEWAY, {"ok": False, "error": "Unable to deliver message."})
            return

        self.send_json(HTTPStatus.OK, {"ok": True})


def run() -> None:
    """Load environment configuration and start the threaded HTTP server."""
    load_dotenv(BASE_DIR / ".env")
    host = os.environ.get("HOST", "127.0.0.1").strip() or "127.0.0.1"
    port = int(os.environ.get("PORT", "5173"))
    handler = partial(PortfolioHandler, directory=str(BASE_DIR))
    server = ThreadingHTTPServer((host, port), handler)
    print(f"Serving portfolio and /api/contact on http://{host}:{port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    run()
