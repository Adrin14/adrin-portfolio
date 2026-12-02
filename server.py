"""Static portfolio server and secure contact form SMTP endpoint."""

from __future__ import annotations

from functools import partial
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import threading
import time
from urllib.parse import unquote, urlsplit

from api.contact import (
    MAX_BODY_BYTES,
    build_contact_email,
    classify_delivery_error,
    deliver_email,
    smtp_is_configured,
    validate_contact_payload,
)


BASE_DIR = Path(__file__).resolve().parent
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

        configured, cfg, missing_or_invalid = smtp_is_configured()
        if not configured:
            print(
                f"[contact] config_error missing_or_invalid={','.join(missing_or_invalid)}",
                file=sys.stderr,
                flush=True,
            )
            self.send_json(
                HTTPStatus.SERVICE_UNAVAILABLE,
                {"ok": False, "error": "Email service is not configured.", "code": "config_missing"},
            )
            return

        msg = build_contact_email(data, cfg["user"], cfg["to_email"])
        try:
            deliver_email(msg, cfg)
        except Exception as exc:  # pragma: no cover - runtime SMTP failure
            category, log_line = classify_delivery_error(exc, cfg)
            print(log_line, file=sys.stderr, flush=True)
            self.send_json(HTTPStatus.BAD_GATEWAY, {"ok": False, "error": "Unable to deliver message.", "code": category})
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
