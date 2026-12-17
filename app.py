import http.cookies
import json
import os
import signal
import sys
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn
from typing import Dict, List, Tuple

from mrsxsms.auth import get_current_user, resolve_client_proto
from mrsxsms.config import CONFIG
from mrsxsms.db import get_all_settings, get_conn, get_sse_version, init_db
from mrsxsms.routes_admin import handle_admin
from mrsxsms.routes_agent import handle_agent
from mrsxsms.routes_public import (
    handle_api_v1,
    handle_ingest_webhook,
    handle_login_get,
    handle_login_post,
    handle_register_get,
    handle_register_post,
    handle_setup_get,
    handle_setup_post,
)
from mrsxsms.routes_user import (
    handle_console,
    handle_dashboard,
    handle_dev,
    handle_getnum,
    handle_payment,
    handle_profile,
    handle_user_api,
)
from mrsxsms.ui import MRS_LOGO_SVG
from mrsxsms.worker import start_pull_worker


class PooledHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address, RequestHandlerClass, max_workers: int):
        self._pool = ThreadPoolExecutor(max_workers=max(4, max_workers), thread_name_prefix="mrs-web")
        super().__init__(server_address, RequestHandlerClass)

    def process_request(self, request, client_address):
        self._pool.submit(self.process_request_thread, request, client_address)


class MRSHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        # Quiet clean access logging
        pass

    def _headers_dict(self) -> Dict[str, str]:
        return {k.lower(): v for k, v in self.headers.items()}

    def _cookies_dict(self) -> Dict[str, str]:
        raw = self.headers.get("Cookie", "")
        if not raw:
            return {}
        c = http.cookies.SimpleCookie()
        try:
            c.load(raw)
        except Exception:
            return {}
        return {k: v.value for k, v in c.items()}

    def _read_body(self) -> bytes:
        cl = int(self.headers.get("Content-Length") or 0)
        max_bytes = max(10 * 1024 * 1024, CONFIG.backup_max_upload_mb * 1024 * 1024)
        if cl <= 0:
            return b""
        if cl > max_bytes:
            return b""
        return self.rfile.read(cl)

    def _parse_form(self, body: bytes) -> Tuple[Dict[str, str], Dict[str, Tuple[str, str, bytes]]]:
        ctype = (self.headers.get("Content-Type") or "").strip()
        ctype_low = ctype.lower()
        if "multipart/form-data" in ctype_low:
            from email.parser import BytesParser
            from email.policy import default as email_default

            raw_msg = f"Content-Type: {ctype}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8") + body
            msg = BytesParser(policy=email_default).parsebytes(raw_msg)
            fields: Dict[str, str] = {}
            files: Dict[str, Tuple[str, str, bytes]] = {}
            if msg.is_multipart():
                for part in msg.iter_parts():
                    name = part.get_param("name", header="content-disposition")
                    if not name:
                        continue
                    filename = part.get_filename()
                    payload = part.get_payload(decode=True) or b""
                    if filename:
                        files[name] = (filename, part.get_content_type(), payload)
                    else:
                        fields[name] = payload.decode("utf-8", errors="replace")
            return fields, files
        if "application/x-www-form-urlencoded" in ctype_low or not ctype_low:
            parsed = urllib.parse.parse_qs(body.decode("utf-8", errors="replace"), keep_blank_values=True)
            return {k: v[0] for k, v in parsed.items()}, {}
        if "application/json" in ctype_low:
            try:
                data = json.loads(body.decode("utf-8") or "{}")
                return {str(k): str(v) for k, v in data.items()}, {}
            except Exception:
                return {}, {}
        return {}, {}

    def _send(self, status: int, headers: Dict[str, str], body: str | bytes) -> None:
        raw = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        has_len = False
        for k, v in headers.items():
            if k.lower() == "content-length":
                has_len = True
            self.send_header(k, v)
        if not has_len:
            self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if raw and self.command != "HEAD":
            self.wfile.write(raw)

    def _handle_sse(self) -> None:
        user = get_current_user(self._cookies_dict())
        if not user:
            self._send(401, {"Content-Type": "text/plain"}, "Unauthorized")
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        last_v = get_sse_version()
        try:
            self.wfile.write(f"data: {json.dumps({'v': last_v})}\n\n".encode("utf-8"))
            self.wfile.flush()
            for _ in range(30):
                time.sleep(1.0)
                cur_v = get_sse_version()
                if cur_v != last_v:
                    last_v = cur_v
                    self.wfile.write(f"data: {json.dumps({'v': cur_v})}\n\n".encode("utf-8"))
                    self.wfile.flush()
        except Exception:
            pass

    def _dispatch(self, method: str) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path or "/"
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        headers = self._headers_dict()
        cookies = self._cookies_dict()

        if path == "/api/numbers_stream.php":
            self._handle_sse()
            return

        # Static assets & manifest
        if path in ("/assets/mrs-logo.svg", "/assets/mrs-logo.png"):
            self._send(200, {"Content-Type": "image/svg+xml"}, MRS_LOGO_SVG)
            return

        if path == "/manifest":
            conn = get_conn()
            try:
                s = get_all_settings(conn)
            finally:
                conn.close()
            manifest = {
                "name": s.get("brand_name", "MRS X SMS"),
                "short_name": s.get("brand_name", "MRS X SMS"),
                "start_url": "/dashboard",
                "display": "standalone",
                "background_color": "#09090f",
                "theme_color": "#09090f",
            }
            self._send(200, {"Content-Type": "application/json"}, json.dumps(manifest))
            return

        if path == "/health":
            self._send(200, {"Content-Type": "application/json"}, json.dumps({"ok": True}))
            return

        body_bytes = self._read_body() if method in ("POST", "PUT", "PATCH") else b""

        # Webhook & API v1 (key-authenticated)
        if path == "/api/ingest" and method == "POST":
            st, hdrs, out = handle_ingest_webhook(headers, body_bytes)
            self._send(st, hdrs, out)
            return

        if path.startswith("/api/v1/"):
            st, hdrs, out = handle_api_v1(method, path, headers, query, body_bytes)
            self._send(st, hdrs, out)
            return

        # Auth routes
        if path in ("/", "/index"):
            user = get_current_user(cookies)
            if not user:
                self._send(302, {"Location": "/login"}, "")
            elif user["role"] == "agent":
                self._send(302, {"Location": "/agent"}, "")
            else:
                self._send(302, {"Location": "/dashboard"}, "")
            return

        if path == "/login":
            if method == "POST":
                is_https = resolve_client_proto(headers) == "https"
                form_fields, _ = self._parse_form(body_bytes)
                st, hdrs, out = handle_login_post(form_fields, is_https)
                self._send(st, hdrs, out)
            else:
                st, hdrs, out = handle_login_get(
                    msg=(query.get("msg") or [""])[0],
                    err=(query.get("err") or [""])[0],
                )
                self._send(st, hdrs, out)
            return

        if path == "/setup":
            if method == "POST":
                form_fields, _ = self._parse_form(body_bytes)
                st, hdrs, out = handle_setup_post(form_fields)
                self._send(st, hdrs, out)
            else:
                st, hdrs, out = handle_setup_get(err=(query.get("err") or [""])[0])
                self._send(st, hdrs, out)
            return

        if path == "/register":
            if method == "POST":
                form_fields, _ = self._parse_form(body_bytes)
                st, hdrs, out = handle_register_post(form_fields)
                self._send(st, hdrs, out)
            else:
                st, hdrs, out = handle_register_get(
                    msg=(query.get("msg") or [""])[0],
                    err=(query.get("err") or [""])[0],
                )
                self._send(st, hdrs, out)
            return

        if path == "/logout":
            is_https = resolve_client_proto(headers) == "https"
            flags = "mrs_session=; Path=/; HttpOnly; Max-Age=0"
            if is_https or CONFIG.session_cookie_secure:
                flags += "; Secure; SameSite=None; Partitioned"
            else:
                flags += "; SameSite=Lax"
            self._send(302, {"Location": "/login", "Set-Cookie": flags}, "")
            return

        # Protected routes
        user = get_current_user(cookies)
        if not user:
            if path.startswith("/api/"):
                self._send(401, {"Content-Type": "application/json"}, json.dumps({"ok": False, "error": "Unauthorized"}))
            else:
                self._send(302, {"Location": "/login?msg=" + urllib.parse.quote("Please sign in first.")}, "")
            return

        # User APIs
        if path.startswith("/api/"):
            st, hdrs, out = handle_user_api(user, path, query, body_bytes)
            self._send(st, hdrs, out)
            return

        # Dev file download
        if path.startswith("/dev/files/"):
            try:
                fid = int(path.rsplit("/", 1)[-1])
            except ValueError:
                self._send(404, {"Content-Type": "text/plain"}, "Not found")
                return
            conn = get_conn()
            try:
                f = conn.execute("SELECT * FROM dev_files WHERE id = ?", (fid,)).fetchone()
            finally:
                conn.close()
            if not f:
                self._send(404, {"Content-Type": "text/plain"}, "File not found")
                return
            self._send(
                200,
                {
                    "Content-Type": "text/plain; charset=utf-8",
                    "Content-Disposition": f'attachment; filename="{f["filename"]}"',
                },
                f["content"],
            )
            return

        # User Panel pages
        if path == "/dashboard":
            st, hdrs, out = handle_dashboard(user)
            self._send(st, hdrs, out)
            return
        if path == "/getnum":
            st, hdrs, out = handle_getnum(user)
            self._send(st, hdrs, out)
            return
        if path == "/console":
            st, hdrs, out = handle_console(user)
            self._send(st, hdrs, out)
            return
        if path == "/payment":
            form_fields, _ = self._parse_form(body_bytes) if method == "POST" else ({}, {})
            st, hdrs, out = handle_payment(
                user,
                method=method,
                form=form_fields if method == "POST" else None,
                msg=(query.get("msg") or [""])[0],
                err=(query.get("err") or [""])[0],
            )
            self._send(st, hdrs, out)
            return
        if path == "/profile":
            form_fields, _ = self._parse_form(body_bytes) if method == "POST" else ({}, {})
            st, hdrs, out = handle_profile(
                user,
                method=method,
                form=form_fields if method == "POST" else None,
                msg=(query.get("msg") or [""])[0],
                err=(query.get("err") or [""])[0],
            )
            self._send(st, hdrs, out)
            return
        if path == "/dev":
            st, hdrs, out = handle_dev(user)
            self._send(st, hdrs, out)
            return

        # Agent Panel pages
        if path == "/agent" or path.startswith("/agent/"):
            if user["role"] not in ("agent", "admin"):
                self._send(302, {"Location": "/dashboard"}, "")
                return
            form_fields, _ = self._parse_form(body_bytes) if method == "POST" else ({}, {})
            st, hdrs, out = handle_agent(
                user,
                path,
                method=method,
                form=form_fields if method == "POST" else None,
                query=query,
            )
            self._send(st, hdrs, out)
            return

        # Admin Panel pages
        if path == "/admin" or path.startswith("/admin/"):
            if user["role"] != "admin":
                self._send(302, {"Location": "/dashboard"}, "")
                return
            form_fields, form_files = self._parse_form(body_bytes) if method == "POST" else ({}, {})
            st, hdrs, out = handle_admin(
                user,
                path,
                method=method,
                form=form_fields if method == "POST" else None,
                query=query,
                headers=headers,
                raw_body=body_bytes,
                files=form_files,
            )
            self._send(st, hdrs, out)
            return

        self._send(404, {"Content-Type": "text/plain"}, "Page not found")

    def _safe_dispatch(self, method: str) -> None:
        try:
            self._dispatch(method)
        except Exception as exc:
            import traceback
            traceback.print_exc()
            try:
                self._send(500, {"Content-Type": "text/plain; charset=utf-8", "Connection": "close"}, f"Internal Server Error: {exc}")
            except Exception:
                pass

    def do_GET(self):
        self._safe_dispatch("GET")

    def do_POST(self):
        self._safe_dispatch("POST")

    def do_HEAD(self):
        self._safe_dispatch("HEAD")


def main() -> None:
    init_db()
    start_pull_worker()
    server = PooledHTTPServer((CONFIG.host, CONFIG.port), MRSHandler, max_workers=CONFIG.web_threads)

    def _shutdown(*_args):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)
    print(f"MRS X SMS Python server listening on http://{CONFIG.host}:{CONFIG.port} (threads={CONFIG.web_threads}, pull_worker={CONFIG.pull_worker}, pull_workers={CONFIG.pull_workers})", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
