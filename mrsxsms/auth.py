import base64
import hashlib
import hmac
import ipaddress
import json
import secrets
import socket
import time
import urllib.parse
from typing import Any, Dict, Optional, Tuple

from .config import CONFIG
from .db import get_conn


def _b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64d(s: str) -> bytes:
    pad = "=" * (-len(s) % 4)
    return base64.urlsafe_b64decode(s + pad)


def sign_session(payload: Dict[str, Any], max_age: int = 86400 * 14) -> str:
    body = dict(payload)
    body["exp"] = int(time.time()) + max_age
    raw = json.dumps(body, separators=(",", ":"), sort_keys=True).encode("utf-8")
    b64 = _b64e(raw)
    sig = hmac.new(CONFIG.secret_key.encode("utf-8"), b64.encode("ascii"), hashlib.sha256).digest()
    return f"{b64}.{_b64e(sig)}"


def verify_session(token: str) -> Optional[Dict[str, Any]]:
    if not token or "." not in token:
        return None
    try:
        b64, sig_b64 = token.split(".", 1)
        expected = hmac.new(CONFIG.secret_key.encode("utf-8"), b64.encode("ascii"), hashlib.sha256).digest()
        if not hmac.compare_digest(_b64d(sig_b64), expected):
            return None
        data = json.loads(_b64d(b64).decode("utf-8"))
        if int(data.get("exp", 0)) < int(time.time()):
            return None
        return data
    except Exception:
        return None


def make_csrf_token(session_sid: str) -> str:
    nonce = secrets.token_hex(8)
    msg = f"{session_sid}:{nonce}".encode("utf-8")
    sig = hmac.new(CONFIG.secret_key.encode("utf-8"), msg, hashlib.sha256).hexdigest()[:24]
    return f"{nonce}.{sig}"


def verify_csrf_token(token: str, session_sid: str) -> bool:
    if not token or "." not in token:
        return False
    try:
        nonce, sig = token.split(".", 1)
        msg = f"{session_sid}:{nonce}".encode("utf-8")
        expected = hmac.new(CONFIG.secret_key.encode("utf-8"), msg, hashlib.sha256).hexdigest()[:24]
        return hmac.compare_digest(sig, expected)
    except Exception:
        return False


def is_safe_external_url(url: str) -> Tuple[bool, str]:
    if not url or not url.strip():
        return False, "Empty URL"
    try:
        parsed = urllib.parse.urlparse(url.strip())
    except Exception:
        return False, "Malformed URL"
    if parsed.scheme not in ("http", "https"):
        return False, "Only http/https URLs are allowed"
    host = (parsed.hostname or "").strip().lower()
    if not host or host in ("localhost", "localhost.localdomain"):
        return False, "Localhost targets are not allowed"
    try:
        infos = socket.getaddrinfo(host, None)
        for info in infos:
            ip_str = info[4][0]
            ip_obj = ipaddress.ip_address(ip_str)
            if (
                ip_obj.is_private
                or ip_obj.is_loopback
                or ip_obj.is_link_local
                or ip_obj.is_multicast
                or ip_obj.is_reserved
            ):
                return False, f"Blocked private/internal IP: {ip_str}"
    except socket.gaierror:
        # Unresolvable external host will naturally fail on request
        pass
    return True, ""


def resolve_client_proto(headers: Dict[str, str]) -> str:
    if CONFIG.trusted_proxy_hops > 0:
        proto = headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
        if proto in ("http", "https"):
            return proto
    return "https" if CONFIG.session_cookie_secure else "http"


def get_current_user(cookies: Dict[str, str]):
    raw = cookies.get("mrs_session", "")
    data = verify_session(raw)
    if not data or not data.get("uid"):
        return None
    conn = get_conn()
    try:
        user = conn.execute("SELECT * FROM users WHERE id = ?", (int(data["uid"]),)).fetchone()
        if not user or user["status"] != "active":
            return None
        return user
    finally:
        conn.close()
