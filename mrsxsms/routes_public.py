import hmac
import json
import re
import time
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

from .auth import sign_session
from .config import CONFIG
from .db import (
    _DB_LOCK,
    bump_sse_version,
    detect_platform_from_text,
    expire_stale_claims,
    extract_otp_from_text,
    get_all_settings,
    get_conn,
    get_setting,
    has_any_admin,
    hash_password,
    make_api_key,
    normalize_phone,
    record_sms_and_match,
    verify_password,
)
from .ui import esc, money, render_auth_page
from .worker import _panel_getnum_endpoint, _panel_liveaccess_endpoint, fetch_number_from_panel, sync_panel_ranges


def handle_login_get(msg: str = "", err: str = "") -> Tuple[int, Dict[str, str], str]:
    conn = get_conn()
    try:
        s = get_all_settings(conn)
        needs_setup = not has_any_admin(conn)
    finally:
        conn.close()

    setup_banner = ""
    if needs_setup:
        setup_banner = """
        <div class="alert alert-ok" style="margin-bottom:14px;">
          <strong>First-Run Setup:</strong> No admin account exists yet.
          <a href="/setup" style="text-decoration:underline;font-weight:800;margin-left:6px;">Claim Admin Account &rarr;</a>
        </div>"""

    msg_html = f'<div class="alert alert-ok">{esc(msg)}</div>' if msg else ""
    err_html = f'<div class="alert alert-err">{esc(err)}</div>' if err else ""

    body = f"""
    <div style="font-size:19px;font-weight:800;margin-bottom:4px;">Welcome Back &#10084;</div>
    <div style="font-size:13px;color:var(--text2);margin-bottom:16px;">Sign in to manage your numbers</div>
    {setup_banner}{msg_html}{err_html}
    <form method="POST" action="/login">
      <div class="form-group">
        <label class="form-label">Email Address</label>
        <input class="form-input" type="email" name="email" placeholder="name@example.com" required autocomplete="email"/>
      </div>
      <div class="form-group">
        <label class="form-label">Password</label>
        <div style="position:relative;">
          <input class="form-input" type="password" name="password" id="passInput" placeholder="••••••••" required autocomplete="current-password" style="padding-right:42px;"/>
          <button type="button" onclick="var i=document.getElementById('passInput');i.type=i.type==='password'?'text':'password';"
            style="position:absolute;right:10px;top:50%;transform:translateY(-50%);background:none;border:none;color:var(--muted);font-size:12px;font-weight:700;">Show</button>
        </div>
      </div>
      <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:16px;">
        <label style="display:flex;align-items:center;gap:7px;font-size:12.5px;color:var(--text2);cursor:pointer;">
          <input type="checkbox" name="remember" value="1"/> Remember me
        </label>
      </div>
      <button type="submit" class="btn btn-primary" style="width:100%;padding:12px;">Sign In &rarr;</button>
    </form>
    <div style="text-align:center;margin-top:16px;color:var(--muted);font-size:13px;">
      New here? <a href="/register" style="color:var(--accent);font-weight:800;">Create an account</a>
    </div>
    """
    html_out = render_auth_page(
        "Sign In",
        s.get("brand_name", "MRS X SMS"),
        s.get("brand_logo", "/assets/mrs-logo.svg"),
        body,
        owner_enabled=s.get("owner_enabled", "1") == "1",
        owner_link=s.get("owner_link", "https://t.me/"),
    )
    return 200, {"Content-Type": "text/html; charset=utf-8"}, html_out


def handle_login_post(form: Dict[str, str], is_https: bool) -> Tuple[int, Dict[str, str], str]:
    email = (form.get("email") or "").strip().lower()
    password = form.get("password") or ""
    remember = form.get("remember") == "1"

    conn = get_conn()
    try:
        user = conn.execute("SELECT * FROM users WHERE LOWER(email) = ?", (email,)).fetchone()
        if not user or not verify_password(password, user["password_hash"]):
            return handle_login_get(err="Invalid email or password.")
        if user["status"] == "pending":
            return handle_login_get(err="Your account is waiting for agent approval.")
        if user["status"] in ("rejected", "suspended", "banned"):
            return handle_login_get(err=f"Your account is {user['status']}.")
    finally:
        conn.close()

    max_age = 86400 * 30 if remember else 86400 * 7
    token = sign_session({"uid": user["id"], "role": user["role"]}, max_age=max_age)
    cookie_flags = f"mrs_session={token}; Path=/; HttpOnly; Max-Age={max_age}"
    if is_https or CONFIG.session_cookie_secure:
        cookie_flags += "; Secure; SameSite=None; Partitioned"
    else:
        cookie_flags += "; SameSite=Lax"

    target = "/agent" if user["role"] == "agent" else "/dashboard"
    return 302, {"Location": target, "Set-Cookie": cookie_flags}, ""


def handle_setup_get(err: str = "") -> Tuple[int, Dict[str, str], str]:
    conn = get_conn()
    try:
        if has_any_admin(conn):
            return 302, {"Location": "/login"}, ""
        s = get_all_settings(conn)
    finally:
        conn.close()

    err_html = f'<div class="alert alert-err">{esc(err)}</div>' if err else ""
    body = f"""
    <div style="font-size:19px;font-weight:800;margin-bottom:4px;">Claim Admin Account</div>
    <div style="font-size:13px;color:var(--text2);margin-bottom:16px;">Create the initial owner/admin account for this installation.</div>
    {err_html}
    <form method="POST" action="/setup">
      <div class="form-group">
        <label class="form-label">Admin Name</label>
        <input class="form-input" type="text" name="username" value="Admin" required/>
      </div>
      <div class="form-group">
        <label class="form-label">Admin Email</label>
        <input class="form-input" type="email" name="email" value="{esc(CONFIG.admin_email)}" placeholder="admin@example.com" required/>
      </div>
      <div class="form-group">
        <label class="form-label">Admin Password</label>
        <input class="form-input" type="password" name="password" minlength="6" required/>
      </div>
      <button type="submit" class="btn btn-primary" style="width:100%;padding:12px;">Create Admin Account &rarr;</button>
    </form>
    """
    return 200, {"Content-Type": "text/html; charset=utf-8"}, render_auth_page(
        "Admin Setup",
        s.get("brand_name", "MRS X SMS"),
        s.get("brand_logo", "/assets/mrs-logo.svg"),
        body,
    )


def handle_setup_post(form: Dict[str, str]) -> Tuple[int, Dict[str, str], str]:
    username = (form.get("username") or "Admin").strip()[:60]
    email = (form.get("email") or "").strip().lower()
    password = form.get("password") or ""
    if not email or len(password) < 6:
        return handle_setup_get("Valid email and password (6+ chars) required.")

    with _DB_LOCK:
        conn = get_conn()
        try:
            if has_any_admin(conn):
                return 302, {"Location": "/login?msg=" + urllib.parse.quote("Admin already configured.")}, ""
            now = int(time.time())
            conn.execute(
                """
                INSERT INTO users (username, email, password_hash, role, status, api_enabled, api_key, created_at)
                VALUES (?, ?, ?, 'admin', 'active', 1, ?, ?)
                """,
                (username, email, hash_password(password), make_api_key(), now),
            )
            conn.commit()
        finally:
            conn.close()
    return 302, {"Location": "/login?msg=" + urllib.parse.quote("Admin account created. Please sign in.")}, ""


def handle_register_get(msg: str = "", err: str = "") -> Tuple[int, Dict[str, str], str]:
    conn = get_conn()
    try:
        s = get_all_settings(conn)
    finally:
        conn.close()

    msg_html = f'<div class="alert alert-ok">{esc(msg)}</div>' if msg else ""
    err_html = f'<div class="alert alert-err">{esc(err)}</div>' if err else ""
    body = f"""
    <div style="font-size:19px;font-weight:800;margin-bottom:4px;">Create your account</div>
    <div style="font-size:13px;color:var(--text2);margin-bottom:16px;">Register with an agent email/code or direct sign-up</div>
    {msg_html}{err_html}
    <form method="POST" action="/register">
      <div class="form-group">
        <label class="form-label">Display Name</label>
        <input class="form-input" type="text" name="username" placeholder="Your name" required/>
      </div>
      <div class="form-group">
        <label class="form-label">Email Address</label>
        <input class="form-input" type="email" name="email" placeholder="name@example.com" required/>
      </div>
      <div class="form-group">
        <label class="form-label">Password</label>
        <input class="form-input" type="password" name="password" minlength="4" placeholder="••••••••" required/>
      </div>
      <div class="form-group">
        <label class="form-label">Agent Email or Code (Optional)</label>
        <input class="form-input" type="text" name="agent_ref" placeholder="agent@gmail.com or agent code"/>
      </div>
      <button type="submit" class="btn btn-primary" style="width:100%;padding:12px;">Create Account &rarr;</button>
    </form>
    <div style="text-align:center;margin-top:16px;color:var(--muted);font-size:13px;">
      Already have an account? <a href="/login" style="color:var(--accent);font-weight:800;">Sign In</a>
    </div>
    """
    return 200, {"Content-Type": "text/html; charset=utf-8"}, render_auth_page(
        "Create account",
        s.get("brand_name", "MRS X SMS"),
        s.get("brand_logo", "/assets/mrs-logo.svg"),
        body,
        owner_enabled=s.get("owner_enabled", "1") == "1",
        owner_link=s.get("owner_link", "https://t.me/"),
    )


def handle_register_post(form: Dict[str, str]) -> Tuple[int, Dict[str, str], str]:
    username = (form.get("username") or "").strip()[:60]
    email = (form.get("email") or "").strip().lower()
    password = form.get("password") or ""
    agent_ref = (form.get("agent_ref") or "").strip().lower()

    if not username or not email or len(password) < 4:
        return handle_register_get(err="Please fill in display name, email, and password (4+ chars).")

    now = int(time.time())
    with _DB_LOCK:
        conn = get_conn()
        try:
            exists = conn.execute("SELECT id FROM users WHERE LOWER(email) = ?", (email,)).fetchone()
            if exists:
                return handle_register_get(err="An account with this email already exists.")

            agent_id = None
            status = "active"
            approval_mode = "direct"
            custom_rate = None

            if agent_ref:
                ag = conn.execute(
                    "SELECT * FROM users WHERE role = 'agent' AND status = 'active' AND (LOWER(email) = ? OR LOWER(agent_code) = ?)",
                    (agent_ref, agent_ref),
                ).fetchone()
                if not ag:
                    return handle_register_get(err="Agent email or code not found.")
                used_slots = conn.execute(
                    "SELECT COUNT(*) FROM users WHERE agent_id = ? AND status != 'rejected'",
                    (ag["id"],),
                ).fetchone()[0]
                if used_slots >= int(ag["agent_quota"]):
                    return handle_register_get(err="This agent has reached their maximum user quota.")
                agent_id = ag["id"]
                if int(ag["auto_accept"]) == 1:
                    status = "active"
                    approval_mode = "auto"
                    custom_rate = min(float(ag["auto_accept_rate"]), float(ag["agent_rate"]))
                else:
                    status = "pending"
                    approval_mode = "manual"
            else:
                # Apply refer reward or start balance
                pass

            start_bal = float(CONFIG.start_balance_usdt)
            conn.execute(
                """
                INSERT INTO users
                (username, email, password_hash, role, status, agent_id, approval_mode, balance, custom_sms_rate, api_enabled, api_key, created_at)
                VALUES (?, ?, ?, 'user', ?, ?, ?, ?, ?, 0, ?, ?)
                """,
                (username, email, hash_password(password), status, agent_id, approval_mode, start_bal, custom_rate, make_api_key(), now),
            )
            conn.commit()
        finally:
            conn.close()

    if status == "pending":
        return 302, {"Location": "/login?msg=" + urllib.parse.quote("Account registered! Waiting for agent approval.")}, ""
    return 302, {"Location": "/login?msg=" + urllib.parse.quote("Account created! You can sign in now.")}, ""


def handle_ingest_webhook(headers: Dict[str, str], body_bytes: bytes) -> Tuple[int, Dict[str, str], str]:
    provided_key = (headers.get("x-ingest-key") or "").strip()
    conn = get_conn()
    try:
        expected_key = get_setting("ingest_key", "", conn)
    finally:
        conn.close()

    if not expected_key or not provided_key or not hmac.compare_digest(provided_key, expected_key):
        return 401, {"Content-Type": "application/json"}, json.dumps({"ok": False, "error": "Invalid X-Ingest-Key"})

    try:
        payload = json.loads(body_bytes.decode("utf-8") or "{}")
    except Exception:
        return 400, {"Content-Type": "application/json"}, json.dumps({"ok": False, "error": "Invalid JSON body"})

    number = str(payload.get("number") or payload.get("phone") or "").strip()
    sms_text = str(payload.get("sms") or payload.get("message") or payload.get("text") or "").strip()
    otp = str(payload.get("otp") or payload.get("code") or "").strip()
    platform = str(payload.get("platform") or payload.get("service") or "").strip()
    country = str(payload.get("country") or "").strip()
    country_iso = str(payload.get("country_iso") or "").strip()
    message_id = str(payload.get("message_id") or "").strip() or None

    if not number and not sms_text:
        return 400, {"Content-Type": "application/json"}, json.dumps({"ok": False, "error": "number or sms required"})

    with _DB_LOCK:
        conn = get_conn()
        try:
            res = record_sms_and_match(
                conn,
                phone_number=number,
                otp_code=otp or extract_otp_from_text(sms_text),
                platform=platform or detect_platform_from_text(sms_text),
                sms_text=sms_text,
                country=country,
                country_iso=country_iso,
                message_id=message_id,
                source="ingest",
            )
            conn.commit()
        finally:
            conn.close()

    return 200, {"Content-Type": "application/json"}, json.dumps(res)


def _api_v1_auth(headers: Dict[str, str]):
    key = (headers.get("x-api-key") or "").strip()
    if not key:
        auth_h = (headers.get("authorization") or "").strip()
        if auth_h.lower().startswith("bearer "):
            key = auth_h[7:].strip()
    if not key:
        return None, "Missing X-API-Key or Bearer token"
    conn = get_conn()
    try:
        user = conn.execute("SELECT * FROM users WHERE api_key = ?", (key,)).fetchone()
        if not user:
            return None, "Invalid API key"
        if user["status"] != "active":
            return None, f"Account is {user['status']}"
        if int(user["api_enabled"]) != 1 and user["role"] != "admin":
            msg = get_setting("api_disabled_msg", "API access is disabled.", conn)
            return None, msg
        return user, ""
    finally:
        conn.close()


def _v1_reply(ok: bool, code: int, message: str, data: Any = None) -> Tuple[int, Dict[str, str], str]:
    body = {
        "success": ok,
        "code": code,
        "message": message,
        "data": data if data is not None else {},
        "meta": {
            "api": "MRS X SMS Console Access API",
            "version": "v1",
            "server_time": int(time.time()),
        },
    }
    return code, {"Content-Type": "application/json"}, json.dumps(body)


def handle_api_v1(method: str, subpath: str, headers: Dict[str, str], query: Dict[str, List[str]], body_bytes: bytes) -> Tuple[int, Dict[str, str], str]:
    user, err = _api_v1_auth(headers)
    if not user:
        return _v1_reply(False, 401, err, {"reason": "unauthorized"})

    body: Dict[str, Any] = {}
    if body_bytes:
        try:
            body = json.loads(body_bytes.decode("utf-8"))
        except Exception:
            body = {}

    if subpath == "/api/v1/services":
        conn = get_conn()
        try:
            rows = conn.execute(
                """
                SELECT service_name, country_name, range_prefix
                FROM panel_services
                ORDER BY service_name, country_name
                """
            ).fetchall()
            grouped: Dict[str, Dict[str, Any]] = {}
            for r in rows:
                sid = r["service_name"]
                if sid not in grouped:
                    grouped[sid] = {"sid": sid, "ranges": set(), "countries": set()}
                grouped[sid]["ranges"].add(r["country_name"])
                grouped[sid]["countries"].add(r["range_prefix"])
            services = [
                {"sid": v["sid"], "ranges": sorted(v["ranges"]), "prefixes": sorted(v["countries"])}
                for v in grouped.values()
            ]
        finally:
            conn.close()
        return _v1_reply(True, 200, "Services fetched.", {"services": services})

    if subpath == "/api/v1/wallet":
        conn = get_conn()
        try:
            otps = conn.execute(
                "SELECT COUNT(*) FROM claims WHERE user_id = ? AND status = 'success'",
                (user["id"],),
            ).fetchone()[0]
        finally:
            conn.close()
        return _v1_reply(True, 200, "Wallet fetched.", {
            "balance": round(float(user["balance"]), 4),
            "total_otps": otps,
            "email": user["email"],
        })

    if subpath == "/api/v1/console":
        since = int((query.get("since") or ["0"])[0] or 0)
        conn = get_conn()
        try:
            rows = conn.execute(
                """
                SELECT id, platform, country, country_iso, range_prefix, phone_number, otp_code, sms_text, created_at
                FROM sms_feed WHERE id > ? ORDER BY id DESC LIMIT 50
                """,
                (since,),
            ).fetchall()
        finally:
            conn.close()
        return _v1_reply(True, 200, "Console feed.", {"items": [dict(r) for r in rows]})

    if subpath == "/api/v1/getnum":
        service = str(body.get("service") or (query.get("service") or [""])[0]).strip()
        country = str(body.get("country") or (query.get("country") or [""])[0]).strip()
        rng = str(body.get("range") or (query.get("range") or [""])[0]).strip()
        return allocate_number_for_user(user, service=service, country=country, rng=rng, v1=True)

    if subpath == "/api/v1/wait_otp":
        claim_id = int(body.get("claim_id") or (query.get("claim_id") or ["0"])[0] or 0)
        timeout = min(30, max(1, int(body.get("timeout") or (query.get("timeout") or ["15"])[0] or 15)))
        deadline = time.time() + timeout
        while time.time() < deadline:
            conn = get_conn()
            try:
                expire_stale_claims(conn)
                conn.commit()
                c = conn.execute("SELECT * FROM claims WHERE id = ? AND user_id = ?", (claim_id, user["id"])).fetchone()
                if not c:
                    return _v1_reply(False, 404, "Claim not found.")
                if c["status"] == "success":
                    return _v1_reply(True, 200, "OTP received.", dict(c))
                if c["status"] == "failed":
                    return _v1_reply(False, 408, "Claim expired.", dict(c))
            finally:
                conn.close()
            time.sleep(1.0)
        return _v1_reply(True, 202, "Still waiting for OTP.", {"claim_id": claim_id, "status": "pending"})

    if subpath == "/api/v1/cancel":
        claim_id = int(body.get("claim_id") or 0)
        with _DB_LOCK:
            conn = get_conn()
            try:
                cur = conn.execute(
                    "UPDATE claims SET status = 'failed' WHERE id = ? AND user_id = ? AND status = 'pending'",
                    (claim_id, user["id"]),
                )
                conn.commit()
            finally:
                conn.close()
        return _v1_reply(True, 200, "Claim cancelled." if cur.rowcount else "No pending claim updated.", {"claim_id": claim_id})

    return _v1_reply(False, 404, "Unknown API v1 endpoint.")


def allocate_number_for_user(
    user,
    service: str = "",
    country: str = "",
    rng: str = "",
    national: bool = False,
    remove_plus: bool = False,
    v1: bool = False,
) -> Tuple[int, Dict[str, str], str]:
    now = int(time.time())
    candidate_panels: List[Dict[str, Any]] = []
    with _DB_LOCK:
        conn = get_conn()
        try:
            cooldown = int(float(get_setting("cooldown", "2", conn)))
            last_claim = conn.execute(
                "SELECT created_at FROM claims WHERE user_id = ? ORDER BY created_at DESC LIMIT 1",
                (user["id"],),
            ).fetchone()
            if last_claim and (now - int(last_claim["created_at"])) < cooldown:
                msg = f"Please wait {cooldown}s between number requests."
                if v1:
                    return _v1_reply(False, 429, msg, {"reason": "cooldown"})
                return 429, {"Content-Type": "application/json"}, json.dumps({"ok": False, "error": msg})

            num_req = max(1, min(10, int(float(get_setting("num_req", "1", conn)))))
            num_share = max(1, int(float(get_setting("num_share", "1", conn))))
            timeout_min = max(1, int(float(get_setting("claim_timeout_min", "20", conn))))
            expires_at = now + timeout_min * 60

            where = ["status = 'available'"]
            params: List[Any] = []
            if service:
                where.append("LOWER(platform) = LOWER(?)")
                params.append(service)
            if country:
                where.append("LOWER(country) = LOWER(?)")
                params.append(country)
            if rng:
                clean_rng = re.sub(r"[^\d+]", "", rng)
                digits = clean_rng.lstrip("+")
                where.append("(REPLACE(phone_number, '+', '') LIKE ? OR REPLACE(range_prefix, '+', '') LIKE ?)")
                params.extend([digits + "%", digits + "%"])

            rows = [
                dict(r)
                for r in conn.execute(
                    f"SELECT * FROM numbers_inventory WHERE {' AND '.join(where)} ORDER BY id ASC LIMIT ?",
                    (*params, num_req),
                ).fetchall()
            ]

            if len(rows) < num_req:
                # Find active connected panels to fetch live numbers from
                all_on = [dict(p) for p in conn.execute("SELECT * FROM panels WHERE status = 'on' ORDER BY id ASC").fetchall()]
                svc_where = []
                svc_params: List[Any] = []
                if service:
                    svc_where.append("LOWER(service_name) = LOWER(?)")
                    svc_params.append(service)
                if country:
                    svc_where.append("LOWER(country_name) = LOWER(?)")
                    svc_params.append(country)
                if rng:
                    if re.search(r"[A-Za-z]", rng):
                        svc_where.append("LOWER(range_prefix) LIKE LOWER(?)")
                        svc_params.append(rng.strip() + "%")
                    else:
                        digits = re.sub(r"[^\d+]", "", rng).lstrip("+")
                        svc_where.append("REPLACE(range_prefix, '+', '') LIKE ?")
                        svc_params.append(digits + "%")
                matched_pids: List[int] = []
                matched_rng_by_panel: Dict[int, str] = {}
                if svc_where:
                    for sr in conn.execute(
                        f"SELECT panel_id, range_prefix FROM panel_services WHERE {' AND '.join(svc_where)} ORDER BY id ASC",
                        svc_params,
                    ).fetchall():
                        pid = int(sr["panel_id"])
                        if pid not in matched_rng_by_panel:
                            matched_pids.append(pid)
                            matched_rng_by_panel[pid] = str(sr["range_prefix"] or "")
                seen_p = set()
                for pid in matched_pids:
                    for p in all_on:
                        if p["id"] == pid and _panel_getnum_endpoint(p) and p["id"] not in seen_p:
                            candidate_panels.append(p)
                            seen_p.add(p["id"])
                for p in all_on:
                    if _panel_getnum_endpoint(p) and p["id"] not in seen_p:
                        candidate_panels.append(p)
                        seen_p.add(p["id"])
        finally:
            conn.close()

    # Fetch missing numbers from connected external panels OUTSIDE _DB_LOCK
    remote_errors: List[str] = []
    fetched_inv_items: List[Dict[str, Any]] = []
    needed = max(0, num_req - len(rows))
    if needed > 0 and candidate_panels:
        for panel in candidate_panels:
            pid = int(panel["id"])
            eff_rng = rng or matched_rng_by_panel.get(pid, "")
            if not eff_rng and _panel_liveaccess_endpoint(panel):
                conn_chk = get_conn()
                try:
                    has_svcs = conn_chk.execute("SELECT 1 FROM panel_services WHERE panel_id = ? LIMIT 1", (pid,)).fetchone()
                finally:
                    conn_chk.close()
                if not has_svcs:
                    try:
                        sync_panel_ranges(panel)
                        conn_chk2 = get_conn()
                        try:
                            q_parts = ["panel_id = ?"]
                            q_args: List[Any] = [pid]
                            if service:
                                q_parts.append("LOWER(service_name) = LOWER(?)")
                                q_args.append(service)
                            if country:
                                q_parts.append("LOWER(country_name) = LOWER(?)")
                                q_args.append(country)
                            sr2 = conn_chk2.execute(
                                f"SELECT range_prefix FROM panel_services WHERE {' AND '.join(q_parts)} ORDER BY id ASC LIMIT 1",
                                q_args,
                            ).fetchone()
                            if sr2 and sr2["range_prefix"]:
                                eff_rng = str(sr2["range_prefix"])
                        finally:
                            conn_chk2.close()
                    except Exception:
                        pass
            res = fetch_number_from_panel(panel, service=service, country=country, rng=eff_rng, count=needed)
            if res.get("ok"):
                for item in res.get("numbers") or []:
                    fetched_inv_items.append({
                        "panel_id": panel["id"],
                        "platform": service or item.get("platform") or panel.get("slvn_service") or "SMS",
                        "country": country or item.get("country") or panel.get("slvn_country") or "",
                        "country_iso": "",
                        "range_prefix": eff_rng or item.get("range_prefix") or item["phone_number"][:6],
                        "phone_number": item["phone_number"],
                    })
                    if len(fetched_inv_items) >= needed:
                        break
                if len(fetched_inv_items) >= needed:
                    break
            elif res.get("error"):
                remote_errors.append(str(res["error"]))

    with _DB_LOCK:
        conn = get_conn()
        try:
            for item in fetched_inv_items:
                cur_inv = conn.execute(
                    """
                    INSERT INTO numbers_inventory
                    (panel_id, platform, country, country_iso, range_prefix, phone_number, status, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, 'available', ?)
                    """,
                    (
                        item["panel_id"], item["platform"], item["country"], item["country_iso"],
                        item["range_prefix"], item["phone_number"], now,
                    ),
                )
                rows.append({
                    "id": cur_inv.lastrowid,
                    "panel_id": item["panel_id"],
                    "platform": item["platform"],
                    "country": item["country"],
                    "country_iso": item["country_iso"],
                    "range_prefix": item["range_prefix"],
                    "phone_number": item["phone_number"],
                })

            if not rows:
                reason = "out_of_stock"
                total_inv = conn.execute("SELECT COUNT(*) FROM numbers_inventory").fetchone()[0]
                total_panels = conn.execute("SELECT COUNT(*) FROM panels WHERE status = 'on'").fetchone()[0]
                if total_inv == 0 and total_panels == 0:
                    reason = "nothing_configured"
                if remote_errors:
                    msg = f"Panel API did not return a number: {remote_errors[0]}"
                else:
                    msg = "No available numbers match this range/service right now. Connect a panel Get-Num API or add stock in Admin."
                if v1:
                    return _v1_reply(False, 404, msg, {"reason": reason, "next_step": "Check /api/v1/services"})
                return 200, {"Content-Type": "application/json"}, json.dumps({"ok": False, "error": msg, "reason": reason})

            created_claims = []
            for r in rows[:num_req]:
                active_shares = conn.execute(
                    "SELECT COUNT(*) FROM claims WHERE phone_number = ? AND status = 'pending'",
                    (r["phone_number"],),
                ).fetchone()[0]
                if active_shares + 1 >= num_share:
                    conn.execute("UPDATE numbers_inventory SET status = 'allocated' WHERE id = ?", (r["id"],))

                cur = conn.execute(
                    """
                    INSERT INTO claims
                    (user_id, agent_id, panel_id, platform, country, country_iso, range_prefix, phone_number, status, expires_at, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                    """,
                    (
                        user["id"], user["agent_id"], r["panel_id"], r["platform"],
                        r["country"], r["country_iso"], r["range_prefix"], r["phone_number"],
                        expires_at, now,
                    ),
                )
                disp_num = r["phone_number"]
                if remove_plus:
                    disp_num = disp_num.lstrip("+")
                elif national and disp_num.startswith("+"):
                    disp_num = "0" + disp_num[3:] if len(disp_num) > 5 else disp_num.lstrip("+")

                created_claims.append({
                    "id": cur.lastrowid,
                    "phone_number": disp_num,
                    "raw_number": r["phone_number"],
                    "platform": r["platform"],
                    "country": r["country"],
                    "country_iso": r["country_iso"],
                    "range_prefix": r["range_prefix"],
                    "status": "pending",
                    "expires_at": expires_at,
                })
            conn.commit()
            bump_sse_version()
        finally:
            conn.close()

    if v1:
        return _v1_reply(True, 200, "Number claimed.", {"claims": created_claims, "claim": created_claims[0]})
    return 200, {"Content-Type": "application/json"}, json.dumps({"ok": True, "claims": created_claims, "claim": created_claims[0]})
