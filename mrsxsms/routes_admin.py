import base64
import datetime
import json
import re
import threading
import time
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

from .config import CONFIG
from .db import (
    _DB_LOCK,
    detect_platform_from_text,
    expire_stale_claims,
    extract_otp_from_text,
    get_all_settings,
    get_conn,
    hash_password,
    make_api_key,
    make_ingest_key,
    normalize_phone,
    record_sms_and_match,
    set_setting,
)
from .ui import esc, money, render_shell
from .worker import (
    PANEL_TYPES,
    _panel_liveaccess_endpoint,
    canonical_panel_type,
    poll_single_panel,
    seen_cache_size,
    sync_panel_ranges,
    test_otp_pipeline,
    test_panel_connection,
    test_panel_getnum,
)


ADMIN_NAV = [
    ("Overview", [
        ("/admin", "&#9672;", "Dashboard", False),
    ]),
    ("Management", [
        ("/admin#numbers", "&#9638;", "Numbers & Stock", False),
        ("/admin/agents", "&#9965;", "Agents & Commissions", False),
        ("/admin/users", "&#9823;", "User Management", False),
        ("/admin/withdrawals", "&#8599;", "Withdrawals", False),
    ]),
    ("Messages", [
        ("/admin/feed", "&#9993;", "SMS Feed", False),
    ]),
    ("Integrations", [
        ("/admin/panels", "&#9881;", "Panel Management", False),
        ("/admin/api", "&#128273;", "API Management", False),
        ("/admin/test", "&#9879;", "Test Lab", False),
    ]),
    ("Website & System", [
        ("/admin#website", "&#9673;", "Website Settings", False),
        ("/admin/settings", "&#9881;", "System Settings", False),
        ("/admin/errors", "&#9888;", "Error Log", False),
        ("/admin/backup", "&#128190;", "Backup & Import", False),
    ]),
    ("Switch View", [
        ("/agent", "&rarr;", "Agent Panel", False),
        ("/dashboard", "&larr;", "User Panel", False),
        ("/logout", "&#9211;", "Logout", True),
    ]),
]


def _admin_shell(user, s: Dict[str, str], title: str, subtitle: str, active: str, content: str) -> str:
    return render_shell(
        title=title,
        subtitle=subtitle,
        brand_name=s.get("brand_name", "MRS X SMS"),
        brand_logo=s.get("brand_logo", "/assets/mrs-logo.svg"),
        panel_subtitle="Admin Console",
        accent="pink",
        nav_sections=ADMIN_NAV,
        active_href=active,
        content_html=content,
        balance_usdt=None,
        role_badge=user["email"],
        show_dev_cta=False,
    )


def _base_url(headers: Dict[str, str]) -> str:
    host = headers.get("host") or "localhost:8080"
    proto = headers.get("x-forwarded-proto", "http").split(",")[0].strip() or "http"
    return f"{proto}://{host}"


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        return int(float(str(val).strip()))
    except Exception:
        return default


def handle_admin(
    user,
    path: str,
    method: str = "GET",
    form: Optional[Dict[str, str]] = None,
    query: Optional[Dict[str, list]] = None,
    headers: Optional[Dict[str, str]] = None,
    raw_body: bytes = b"",
    files: Optional[Dict[str, Tuple[str, str, bytes]]] = None,
) -> Tuple[int, Dict[str, str], str]:
    query = query or {}
    headers = headers or {}
    files = files or {}
    msg = (query.get("msg") or [""])[0]
    err = (query.get("err") or [""])[0]
    now = int(time.time())

    # Backup Download
    if path == "/admin/backup/download":
        conn = get_conn()
        try:
            payload = {
                "exported_at": now,
                "settings": [dict(r) for r in conn.execute("SELECT * FROM settings").fetchall()],
                "country_rates": [dict(r) for r in conn.execute("SELECT * FROM country_rates").fetchall()],
                "platforms": [dict(r) for r in conn.execute("SELECT * FROM platforms").fetchall()],
                "panels": [dict(r) for r in conn.execute("SELECT * FROM panels").fetchall()],
                "panel_services": [dict(r) for r in conn.execute("SELECT * FROM panel_services").fetchall()],
                "numbers_inventory": [dict(r) for r in conn.execute("SELECT * FROM numbers_inventory").fetchall()],
                "users": [dict(r) for r in conn.execute("SELECT * FROM users").fetchall()],
                "claims": [dict(r) for r in conn.execute("SELECT * FROM claims").fetchall()],
                "sms_feed": [dict(r) for r in conn.execute("SELECT * FROM sms_feed").fetchall()],
                "withdrawals": [dict(r) for r in conn.execute("SELECT * FROM withdrawals").fetchall()],
                "commission_ledger": [dict(r) for r in conn.execute("SELECT * FROM commission_ledger").fetchall()],
                "dev_files": [dict(r) for r in conn.execute("SELECT * FROM dev_files").fetchall()],
            }
        finally:
            conn.close()
        return 200, {
            "Content-Type": "application/json",
            "Content-Disposition": f'attachment; filename="mrsxsms_backup_{now}.json"',
        }, json.dumps(payload, indent=2)

    with _DB_LOCK:
        conn = get_conn()
        try:
            s = get_all_settings(conn)
            expire_stale_claims(conn)
            conn.commit()

            # ── POST HANDLERS ───────────────────────────────────────────────
            if method == "POST" and form is not None:
                action = form.get("action") or ""

                if path == "/admin":
                    if action == "add_platform":
                        pname = (form.get("platform_name") or "").strip()[:50]
                        if pname:
                            conn.execute("INSERT OR IGNORE INTO platforms (name, status, created_at) VALUES (?, 'active', ?)", (pname, now))
                            conn.commit()
                            return 302, {"Location": "/admin?msg=" + urllib.parse.quote("Platform added.") + "#numbers"}, ""
                    elif action == "toggle_platform":
                        pid = int(form.get("platform_id") or 0)
                        row = conn.execute("SELECT status FROM platforms WHERE id=?", (pid,)).fetchone()
                        if row:
                            conn.execute("UPDATE platforms SET status=? WHERE id=?", ("paused" if row["status"] == "active" else "active", pid))
                            conn.commit()
                        return 302, {"Location": "/admin?msg=" + urllib.parse.quote("Platform updated.") + "#numbers"}, ""
                    elif action == "delete_platform":
                        pid = int(form.get("platform_id") or 0)
                        conn.execute("DELETE FROM platforms WHERE id=?", (pid,))
                        conn.commit()
                        return 302, {"Location": "/admin?msg=" + urllib.parse.quote("Platform deleted.") + "#numbers"}, ""
                    elif action == "add_numbers":
                        plat = (form.get("platform") or "WhatsApp").strip()
                        ctry = (form.get("country") or "Global").strip()
                        rng = (form.get("range_prefix") or "").strip()
                        raw_nums = form.get("numbers_bulk") or ""
                        added = 0
                        for line in re.split(r"[\r\n,;]+", raw_nums):
                            num = normalize_phone(line)
                            if len(num) >= 6:
                                pref = rng or num[:6]
                                conn.execute(
                                    "INSERT INTO numbers_inventory (platform, country, range_prefix, phone_number, status, created_at) VALUES (?, ?, ?, ?, 'available', ?)",
                                    (plat, ctry, pref, num, now),
                                )
                                added += 1
                        conn.commit()
                        return 302, {"Location": "/admin?msg=" + urllib.parse.quote(f"Added {added} numbers to stock.") + "#numbers"}, ""
                    elif action == "add_sms":
                        num = form.get("sms_number") or ""
                        otp = form.get("sms_otp") or ""
                        plat = form.get("sms_platform") or ""
                        txt = form.get("sms_text") or ""
                        res = record_sms_and_match(conn, num, otp_code=otp, platform=plat, sms_text=txt, source="manual")
                        conn.commit()
                        note = "Matched active claim & credited!" if res.get("matched") else "Added to Console SMS feed."
                        return 302, {"Location": "/admin?msg=" + urllib.parse.quote(note)}, ""
                    elif action == "regen_ingest_key":
                        set_setting("ingest_key", make_ingest_key(), conn)
                        conn.commit()
                        return 302, {"Location": "/admin?msg=" + urllib.parse.quote("New Ingest Key generated.")}, ""
                    elif action == "save_withdrawal_settings":
                        set_setting("min_withdraw", str(float(form.get("minimum_withdraw") or 30)), conn)
                        set_setting("withdraw_fee_per_usdt", str(float(form.get("withdraw_fee_per_usdt") or 0.15)), conn)
                        set_setting("admin_whatsapp", (form.get("admin_whatsapp") or "").strip(), conn)
                        conn.commit()
                        return 302, {"Location": "/admin?msg=" + urllib.parse.quote("Withdrawal settings saved.")}, ""
                    elif action == "save_website_settings":
                        set_setting("brand_name", (form.get("brand_name") or "MRS X SMS").strip(), conn)
                        set_setting("popup_title", (form.get("popup_title") or "").strip(), conn)
                        set_setting("popup_message", (form.get("popup_message") or "").strip(), conn)
                        set_setting("popup_button", (form.get("popup_button") or "").strip(), conn)
                        set_setting("popup_link", (form.get("popup_link") or "").strip(), conn)
                        set_setting("popup_enabled", "1" if form.get("popup_enabled") == "1" else "0", conn)
                        set_setting("notice_text", (form.get("notice_text") or "").strip(), conn)
                        set_setting("notice_enabled", "1" if form.get("notice_enabled") == "1" else "0", conn)
                        try:
                            spd = max(6, min(120, int(float(form.get("notice_speed") or 24))))
                        except ValueError:
                            spd = 24
                        set_setting("notice_speed", str(spd), conn)
                        set_setting("owner_link", (form.get("owner_link") or "").strip(), conn)
                        set_setting("owner_enabled", "1" if form.get("owner_enabled") == "1" else "0", conn)

                        if form.get("clear_brand_logo") == "1":
                            set_setting("brand_logo", "/assets/mrs-logo.svg", conn)
                        elif "brand_logo_file" in files and files["brand_logo_file"][2]:
                            _fname, ctype, raw_logo = files["brand_logo_file"]
                            if len(raw_logo) > 1024 * 1024:
                                err = "Logo file too large (max 1 MB)."
                            else:
                                mime = None
                                if raw_logo.startswith(b"\x89PNG\r\n\x1a\n"):
                                    mime = "image/png"
                                elif raw_logo.startswith(b"\xff\xd8\xff"):
                                    mime = "image/jpeg"
                                elif raw_logo.startswith(b"GIF87a") or raw_logo.startswith(b"GIF89a"):
                                    mime = "image/gif"
                                elif raw_logo[:4] == b"RIFF" and raw_logo[8:12] == b"WEBP":
                                    mime = "image/webp"
                                elif ctype in ("image/png", "image/jpeg", "image/webp", "image/gif"):
                                    mime = ctype
                                if mime:
                                    b64 = base64.b64encode(raw_logo).decode("ascii")
                                    set_setting("brand_logo", f"data:{mime};base64,{b64}", conn)
                                else:
                                    err = "Logo must be PNG, JPEG, WebP, or GIF."

                        if not err:
                            conn.commit()
                            return 302, {"Location": "/admin?msg=" + urllib.parse.quote("Website settings saved.") + "#website"}, ""
                    elif action == "create_user":
                        uname = (form.get("new_username") or "").strip()
                        uemail = (form.get("new_email") or "").strip().lower()
                        upw = form.get("new_password") or ""
                        ubal = float(form.get("new_balance") or 0)
                        if uname and uemail and len(upw) >= 4:
                            if not conn.execute("SELECT 1 FROM users WHERE LOWER(email)=?", (uemail,)).fetchone():
                                conn.execute(
                                    "INSERT INTO users (username, email, password_hash, role, status, balance, api_key, created_at) VALUES (?, ?, ?, 'user', 'active', ?, ?, ?)",
                                    (uname, uemail, hash_password(upw), ubal, make_api_key(), now),
                                )
                                conn.commit()
                                return 302, {"Location": "/admin?msg=" + urllib.parse.quote("User created.") + "#users"}, ""
                            err = "Email already exists."
                        else:
                            err = "Name, email and password (4+ chars) required."
                    elif action == "quick_suspend":
                        uid = int(form.get("user_id") or 0)
                        r = conn.execute("SELECT status FROM users WHERE id=?", (uid,)).fetchone()
                        if r and uid != user["id"]:
                            conn.execute("UPDATE users SET status=? WHERE id=?", ("banned" if r["status"] == "active" else "active", uid))
                            conn.commit()
                        return 302, {"Location": "/admin?msg=" + urllib.parse.quote("User status updated.") + "#users"}, ""
                    elif action == "quick_balance":
                        uid = int(form.get("user_id") or 0)
                        amt = abs(float(form.get("amount") or 0))
                        op = form.get("operation") or "add"
                        if op == "sub":
                            conn.execute("UPDATE users SET balance = MAX(0, ROUND(balance - ?, 6)) WHERE id=?", (amt, uid))
                        else:
                            conn.execute("UPDATE users SET balance = ROUND(balance + ?, 6) WHERE id=?", (amt, uid))
                        conn.commit()
                        return 302, {"Location": "/admin?msg=" + urllib.parse.quote("User balance updated.") + "#users"}, ""

                elif path == "/admin/withdrawals":
                    wid = int(form.get("withdrawal_id") or 0)
                    w = conn.execute("SELECT * FROM withdrawals WHERE id = ? AND status = 'pending'", (wid,)).fetchone()
                    if w:
                        if action == "accept":
                            conn.execute("UPDATE withdrawals SET status = 'accepted', processed_at = ? WHERE id = ?", (now, wid))
                            conn.commit()
                            return 302, {"Location": "/admin/withdrawals?msg=" + urllib.parse.quote("Withdrawal marked as paid.")}, ""
                        elif action == "reject":
                            conn.execute("UPDATE withdrawals SET status = 'rejected', processed_at = ? WHERE id = ?", (now, wid))
                            conn.execute("UPDATE users SET balance = ROUND(balance + ?, 6) WHERE id = ?", (float(w["amount"]), w["user_id"]))
                            if w["account_type"] == "agent":
                                conn.execute(
                                    "INSERT INTO commission_ledger (agent_id, entry_type, amount, detail, created_at) VALUES (?, 'refund', ?, ?, ?)",
                                    (w["user_id"], float(w["amount"]), f"Rejected payout #{wid} refunded", now),
                                )
                            conn.commit()
                            return 302, {"Location": "/admin/withdrawals?msg=" + urllib.parse.quote("Withdrawal rejected and balance returned.")}, ""

                elif path == "/admin/agents":
                    if action == "create_agent":
                        aname = (form.get("username") or "").strip()[:60]
                        aemail = (form.get("email") or "").strip().lower()
                        apass = form.get("password") or ""
                        arate = float(form.get("agent_rate") or 0.01)
                        aquota = int(form.get("agent_quota") or 50)
                        acode = (form.get("agent_code") or aname).strip()[:30]
                        if not aname or not aemail or len(apass) < 4:
                            err = "Name, email, and password required."
                        elif conn.execute("SELECT 1 FROM users WHERE LOWER(email)=?", (aemail,)).fetchone():
                            err = "Email already exists."
                        else:
                            conn.execute(
                                """
                                INSERT INTO users (username, email, password_hash, role, status, agent_rate, agent_quota, agent_code, api_key, created_at)
                                VALUES (?, ?, ?, 'agent', 'active', ?, ?, ?, ?, ?)
                                """,
                                (aname, aemail, hash_password(apass), arate, aquota, acode, make_api_key(), now),
                            )
                            conn.commit()
                            return 302, {"Location": "/admin/agents?msg=" + urllib.parse.quote("Agent created.")}, ""
                    elif action == "update_agent":
                        aid = int(form.get("agent_id") or 0)
                        arate = float(form.get("agent_rate") or 0.01)
                        aquota = int(form.get("agent_quota") or 50)
                        conn.execute("UPDATE users SET agent_rate=?, agent_quota=? WHERE id=? AND role='agent'", (arate, aquota, aid))
                        conn.commit()
                        return 302, {"Location": "/admin/agents?msg=" + urllib.parse.quote("Agent updated.")}, ""
                    elif action == "toggle_agent":
                        aid = int(form.get("agent_id") or 0)
                        r = conn.execute("SELECT status FROM users WHERE id=? AND role='agent'", (aid,)).fetchone()
                        if r:
                            conn.execute("UPDATE users SET status=? WHERE id=?", ("suspended" if r["status"] == "active" else "active", aid))
                            conn.commit()
                        return 302, {"Location": "/admin/agents?msg=" + urllib.parse.quote("Agent status updated.")}, ""

                elif path == "/admin/users":
                    uid = int(form.get("user_id") or 0)
                    if action == "toggle_ban":
                        r = conn.execute("SELECT status FROM users WHERE id=?", (uid,)).fetchone()
                        if r and uid != user["id"]:
                            conn.execute("UPDATE users SET status=? WHERE id=?", ("banned" if r["status"] == "active" else "active", uid))
                            conn.commit()
                        return 302, {"Location": "/admin/users?msg=" + urllib.parse.quote("Account status updated.")}, ""
                    elif action == "toggle_api":
                        r = conn.execute("SELECT api_enabled FROM users WHERE id=?", (uid,)).fetchone()
                        if r:
                            conn.execute("UPDATE users SET api_enabled=? WHERE id=?", (0 if int(r["api_enabled"]) == 1 else 1, uid))
                            conn.commit()
                        return 302, {"Location": "/admin/users?msg=" + urllib.parse.quote("API access updated.")}, ""
                    elif action == "adjust_balance":
                        amt = abs(float(form.get("amount") or 0))
                        op = form.get("operation") or "add"
                        if op == "sub":
                            conn.execute("UPDATE users SET balance = MAX(0, ROUND(balance - ?, 6)) WHERE id=?", (amt, uid))
                        else:
                            conn.execute("UPDATE users SET balance = ROUND(balance + ?, 6) WHERE id=?", (amt, uid))
                        conn.commit()
                        return 302, {"Location": "/admin/users?msg=" + urllib.parse.quote("Balance adjusted.")}, ""
                    elif action == "save_rate":
                        rate_val = max(0.0, float(form.get("rate") or 0))
                        conn.execute("UPDATE users SET custom_sms_rate = ? WHERE id=?", (rate_val, uid))
                        conn.commit()
                        return 302, {"Location": "/admin/users?msg=" + urllib.parse.quote("Custom rate saved.")}, ""
                    elif action == "default_rate":
                        conn.execute("UPDATE users SET custom_sms_rate = NULL WHERE id=?", (uid,))
                        conn.commit()
                        return 302, {"Location": "/admin/users?msg=" + urllib.parse.quote("Restored default rate.")}, ""
                    elif action == "delete_user":
                        if uid != user["id"]:
                            conn.execute("DELETE FROM users WHERE id=?", (uid,))
                            conn.commit()
                        return 302, {"Location": "/admin/users?msg=" + urllib.parse.quote("User deleted.")}, ""

                elif path == "/admin/panels":
                    if action == "add_panel":
                        ptype = canonical_panel_type(form.get("type") or "VoltX Panel")
                        raw_status = (form.get("status") or "on").strip().lower()
                        p_status = "on" if raw_status == "on" else "paused"
                        con_mode = _safe_int(form.get("console_feed"), 1)
                        if con_mode not in (0, 1, 2):
                            con_mode = 1
                        poll_sec = max(0, _safe_int(form.get("poll_interval"), 0))
                        base_u = (form.get("base_url") or "").strip()
                        api_u = (form.get("api_url") or "").strip()
                        full_u = (form.get("full_api_url") or "").strip()
                        if ptype == "Nexa Panel" and not base_u:
                            base_u = (form.get("nexa_base_url") or "").strip()
                        if ptype == "API Panel" and not api_u and base_u:
                            api_u = base_u
                        if ptype == "API Panel" and not base_u and api_u:
                            base_u = api_u
                        api_k = (form.get("api_key") or "").strip()
                        tok_v = (form.get("token") or "").strip()
                        nexa_k = (form.get("nexa_key") or "").strip()
                        if ptype == "Nexa Panel" and nexa_k and not api_k:
                            api_k = nexa_k
                        if not api_k and tok_v:
                            api_k = tok_v
                        if not api_k:
                            for raw_u in (full_u, api_u, base_u):
                                if "?" in raw_u:
                                    qs = urllib.parse.parse_qs(urllib.parse.urlsplit(raw_u).query)
                                    for qk in ("api_key", "key", "token"):
                                        if qs.get(qk) and qs[qk][0].strip():
                                            api_k = qs[qk][0].strip()
                                            break
                                if api_k:
                                    break
                        rec_lim = max(0, _safe_int(form.get("records"), 50)) or 50

                        cur = conn.execute(
                            """
                            INSERT INTO panels
                            (name, type, status, console_feed, poll_interval, base_url, api_key, token,
                             api_url, liveaccess_url, login_url, username, password, nexa_key, full_api_url,
                             getnum_url, getmsg_url, msg_link, traffic_url,
                             slvn_tag, slvn_service, slvn_country,
                             num_col_name, msg_col_name, records, created_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                (form.get("name") or "New Panel").strip(),
                                ptype,
                                p_status,
                                con_mode,
                                poll_sec,
                                base_u,
                                api_k,
                                tok_v,
                                api_u,
                                (form.get("liveaccess_url") or "").strip(),
                                (form.get("login_url") or "").strip(),
                                (form.get("username") or "").strip(),
                                (form.get("password") or "").strip(),
                                nexa_k,
                                full_u,
                                (form.get("getnum_url") or "").strip(),
                                (form.get("getmsg_url") or "").strip(),
                                (form.get("msg_link") or "").strip(),
                                (form.get("traffic_url") or "").strip(),
                                (form.get("slvn_tag") or "").strip(),
                                (form.get("slvn_service") or "").strip(),
                                (form.get("slvn_country") or "").strip(),
                                (form.get("num_col_name") or "number").strip(),
                                (form.get("msg_col_name") or "sms").strip(),
                                rec_lim,
                                now,
                            ),
                        )
                        new_pid = cur.lastrowid
                        conn.commit()
                        new_p = conn.execute("SELECT * FROM panels WHERE id=?", (new_pid,)).fetchone()
                        if new_p:
                            pdict = dict(new_p)
                            if p_status == "on":
                                threading.Thread(target=poll_single_panel, args=(pdict,), daemon=True).start()
                                if _panel_liveaccess_endpoint(pdict):
                                    threading.Thread(target=sync_panel_ranges, args=(pdict,), daemon=True).start()
                        return 302, {"Location": "/admin/panels?msg=" + urllib.parse.quote("Panel added and live console sync started.")}, ""
                    elif action == "toggle_panel":
                        pid = _safe_int(form.get("panel_id"), 0)
                        r = conn.execute("SELECT status FROM panels WHERE id=?", (pid,)).fetchone()
                        if r:
                            conn.execute("UPDATE panels SET status=? WHERE id=?", ("paused" if r["status"] == "on" else "on", pid))
                            conn.commit()
                        return 302, {"Location": "/admin/panels?msg=" + urllib.parse.quote("Panel toggled.")}, ""
                    elif action == "delete_panel":
                        pid = _safe_int(form.get("panel_id"), 0)
                        conn.execute("DELETE FROM panels WHERE id=?", (pid,))
                        conn.commit()
                        return 302, {"Location": "/admin/panels?msg=" + urllib.parse.quote("Panel deleted.")}, ""
                    elif action in ("poll_now", "test_panel"):
                        pid = _safe_int(form.get("panel_id"), 0)
                        p = conn.execute("SELECT * FROM panels WHERE id=?", (pid,)).fetchone()
                        if p:
                            res = poll_single_panel(dict(p))
                            note = f"Polled {p['name']}: {res.get('fetched',0)} fetched, {res.get('new',0)} new" if res.get("ok") else f"Poll error: {res.get('error')}"
                            return 302, {"Location": "/admin/panels?msg=" + urllib.parse.quote(note)}, ""

                elif path.startswith("/admin/panels/"):
                    pid = _safe_int(path.rsplit("/", 1)[-1], 0)
                    existing_p = conn.execute("SELECT * FROM panels WHERE id=?", (pid,)).fetchone()
                    if not existing_p:
                        return 302, {"Location": "/admin/panels?err=Panel+not+found"}, ""
                    if action == "save_panel":
                        ptype = canonical_panel_type(form.get("type") or existing_p["type"])
                        raw_status = (form.get("status") or "on").strip().lower()
                        p_status = "on" if raw_status == "on" else "paused"
                        con_mode = _safe_int(form.get("console_feed"), 1)
                        if con_mode not in (0, 1, 2):
                            con_mode = 1
                        poll_sec = max(0, _safe_int(form.get("poll_interval"), 0))
                        # Keep existing secrets if blank
                        new_api_key = (form.get("api_key") or "").strip() or existing_p["api_key"]
                        new_password = (form.get("password") or "").strip() or existing_p["password"]
                        new_nexa_key = (form.get("nexa_key") or "").strip() or existing_p["nexa_key"]
                        new_token = (form.get("token") or "").strip() or existing_p["token"]
                        if not new_api_key and new_token:
                            new_api_key = new_token
                        new_base_u = (form.get("base_url") or "").strip()
                        new_api_u = (form.get("api_url") or "").strip()
                        if ptype == "API Panel" and not new_base_u and new_api_u:
                            new_base_u = new_api_u
                        if ptype == "API Panel" and not new_api_u and new_base_u:
                            new_api_u = new_base_u
                        rec_lim = max(0, _safe_int(form.get("records"), int(existing_p["records"] or 50))) or 50
                        conn.execute(
                            """
                            UPDATE panels SET name=?, type=?, status=?, poll_interval=?, console_feed=?,
                            base_url=?, api_key=?, liveaccess_url=?, login_url=?, msg_link=?, username=?, password=?,
                            nexa_key=?, api_url=?, token=?, full_api_url=?, getnum_url=?, getmsg_url=?, traffic_url=?,
                            slvn_tag=?, slvn_service=?, slvn_country=?, records=?,
                            num_col_name=?, num_col_idx=?, msg_col_name=?, msg_col_idx=?
                            WHERE id=?
                            """,
                            (
                                (form.get("name") or existing_p["name"]).strip(),
                                ptype,
                                p_status,
                                poll_sec,
                                con_mode,
                                new_base_u,
                                new_api_key,
                                (form.get("liveaccess_url") or "").strip(),
                                (form.get("login_url") or "").strip(),
                                (form.get("msg_link") or "").strip(),
                                (form.get("username") or "").strip(),
                                new_password,
                                new_nexa_key,
                                new_api_u,
                                new_token,
                                (form.get("full_api_url") or "").strip(),
                                (form.get("getnum_url") or "").strip(),
                                (form.get("getmsg_url") or "").strip(),
                                (form.get("traffic_url") or "").strip(),
                                (form.get("slvn_tag") or "").strip(),
                                (form.get("slvn_service") or "").strip(),
                                (form.get("slvn_country") or "").strip(),
                                rec_lim,
                                (form.get("num_col_name") or "number").strip(),
                                _safe_int(form.get("num_col_idx"), 0),
                                (form.get("msg_col_name") or "sms").strip(),
                                _safe_int(form.get("msg_col_idx"), 1),
                                pid,
                            ),
                        )
                        conn.commit()
                        return 302, {"Location": f"/admin/panels/{pid}?msg=" + urllib.parse.quote("Panel updated.")}, ""
                    elif action == "add_service":
                        svc = (form.get("service") or "").strip()
                        ctry = (form.get("country") or "Global").strip()
                        rng = (form.get("range") or "").strip()
                        if svc:
                            conn.execute(
                                "INSERT OR IGNORE INTO panel_services (panel_id, service_name, country_name, range_prefix, created_at) VALUES (?, ?, ?, ?, ?)",
                                (pid, svc, ctry, rng, now),
                            )
                            conn.commit()
                        return 302, {"Location": f"/admin/panels/{pid}?msg=" + urllib.parse.quote("Service tree entry added.")}, ""
                    elif action == "delete_service_row":
                        sid = _safe_int(form.get("service_row_id"), 0)
                        conn.execute("DELETE FROM panel_services WHERE id=? AND panel_id=?", (sid, pid))
                        conn.commit()
                        return 302, {"Location": f"/admin/panels/{pid}?msg=" + urllib.parse.quote("Service entry removed.")}, ""
                    elif action == "sync_ranges":
                        res = sync_panel_ranges(dict(existing_p))
                        return 302, {"Location": f"/admin/panels/{pid}?msg=" + urllib.parse.quote(res["message"])}, ""
                    elif action in ("test_conn", "test_panel", "test_pipeline", "test_getnum"):
                        res = (
                            test_panel_connection(dict(existing_p)) if action in ("test_conn", "test_panel")
                            else test_otp_pipeline(dict(existing_p)) if action == "test_pipeline"
                            else test_panel_getnum(dict(existing_p))
                        )
                        return 302, {"Location": f"/admin/panels/{pid}?msg=" + urllib.parse.quote(res["message"])}, ""

                elif path == "/admin/test":
                    pid = int(form.get("panel_id") or 0)
                    p = conn.execute("SELECT * FROM panels WHERE id=?", (pid,)).fetchone()
                    if p:
                        res = (
                            test_panel_connection(dict(p)) if action == "test_conn"
                            else test_otp_pipeline(dict(p)) if action == "test_pipeline"
                            else test_panel_getnum(dict(p))
                        )
                        return 302, {"Location": "/admin/test?msg=" + urllib.parse.quote(f"[{p['name']}] {res['message']}")}, ""

                elif path == "/admin/api":
                    if action == "save_api_contact":
                        set_setting("api_disabled_msg", (form.get("api_disabled_msg") or "").strip(), conn)
                        set_setting("api_support_contact", (form.get("api_support_contact") or "").strip(), conn)
                        conn.commit()
                        return 302, {"Location": "/admin/api?msg=" + urllib.parse.quote("API settings saved.")}, ""
                    elif action == "toggle_user_api":
                        uid = int(form.get("user_id") or 0)
                        r = conn.execute("SELECT api_enabled FROM users WHERE id=?", (uid,)).fetchone()
                        if r:
                            conn.execute("UPDATE users SET api_enabled=? WHERE id=?", (0 if int(r["api_enabled"]) == 1 else 1, uid))
                            conn.commit()
                        return 302, {"Location": "/admin/api?msg=" + urllib.parse.quote("User API access updated.")}, ""
                    elif action == "rotate_user_key":
                        uid = int(form.get("user_id") or 0)
                        conn.execute("UPDATE users SET api_key=? WHERE id=?", (make_api_key(), uid))
                        conn.commit()
                        return 302, {"Location": "/admin/api?msg=" + urllib.parse.quote("User API key rotated.")}, ""
                    elif action == "add_dev_file":
                        title = (form.get("title") or "").strip()
                        fname = (form.get("filename") or "bot.py").strip()
                        desc = (form.get("description") or "").strip()
                        content_txt = form.get("content") or ""
                        if title and content_txt:
                            conn.execute(
                                "INSERT INTO dev_files (title, filename, description, content, created_at) VALUES (?, ?, ?, ?, ?)",
                                (title, fname, desc, content_txt, now),
                            )
                            conn.commit()
                            return 302, {"Location": "/admin/api?msg=" + urllib.parse.quote("Developer file added.")}, ""
                    elif action == "delete_dev_file":
                        fid = int(form.get("file_id") or 0)
                        conn.execute("DELETE FROM dev_files WHERE id=?", (fid,))
                        conn.commit()
                        return 302, {"Location": "/admin/api?msg=" + urllib.parse.quote("File removed.")}, ""

                elif path == "/admin/settings":
                    if action == "save_all":
                        for k in (
                            "otp_reward", "refer_reward", "min_withdraw", "num_req", "num_share",
                            "cooldown", "pull_interval", "claim_timeout_min", "claim_keep_last",
                            "claim_hide_min", "stats_reset_hours", "w_methods", "support_link",
                        ):
                            if k in form:
                                set_setting(k, (form.get(k) or "").strip(), conn)
                        set_setting("withdraw_on", "1" if form.get("withdraw_on") == "1" else "0", conn)
                        conn.commit()
                        return 302, {"Location": "/admin/settings?msg=" + urllib.parse.quote("All settings saved.")}, ""
                    elif action == "add_country_rate":
                        cn = (form.get("country_name") or "").strip()
                        cc = (form.get("country_code") or "").strip().upper()
                        rw = max(0.0, float(form.get("reward_usdt") or 0))
                        if cn:
                            conn.execute(
                                "INSERT INTO country_rates (country_name, country_code, reward_usdt) VALUES (?, ?, ?) ON CONFLICT(country_name) DO UPDATE SET country_code=excluded.country_code, reward_usdt=excluded.reward_usdt",
                                (cn, cc, rw),
                            )
                            conn.commit()
                        return 302, {"Location": "/admin/settings?msg=" + urllib.parse.quote("Country rate saved.")}, ""
                    elif action == "delete_country_rate":
                        cid = int(form.get("country_rate_id") or 0)
                        conn.execute("DELETE FROM country_rates WHERE id=?", (cid,))
                        conn.commit()
                        return 302, {"Location": "/admin/settings?msg=" + urllib.parse.quote("Country rate removed.")}, ""
                    elif action == "reset_all":
                        if (form.get("confirm_text") or "").strip() == "RESET":
                            for tbl in ("claims", "sms_feed", "withdrawals", "commission_ledger", "numbers_inventory", "error_logs"):
                                conn.execute(f"DELETE FROM {tbl}")
                            if form.get("keep_panels") != "1":
                                conn.execute("DELETE FROM panel_services")
                                conn.execute("DELETE FROM panels")
                            conn.execute("UPDATE users SET balance = 0 WHERE role != 'admin'")
                            conn.commit()
                            return 302, {"Location": "/admin/settings?msg=" + urllib.parse.quote("System data reset completed.")}, ""
                        err = "Type RESET in the confirmation box to proceed."

                elif path == "/admin/errors":
                    if action == "clear_errors":
                        conn.execute("DELETE FROM error_logs")
                        conn.commit()
                        return 302, {"Location": "/admin/errors?msg=" + urllib.parse.quote("Error log cleared.")}, ""

                elif path == "/admin/backup":
                    if action == "restore_json":
                        max_bytes = CONFIG.backup_max_upload_mb * 1024 * 1024
                        raw_bytes = b""
                        if "backup_file" in files and files["backup_file"][2]:
                            raw_bytes = files["backup_file"][2]
                        else:
                            raw_bytes = (form.get("backup_json") or "").encode("utf-8")
                        if not raw_bytes.strip():
                            err = "Please upload a backup .json file or paste backup JSON."
                        elif len(raw_bytes) > max_bytes:
                            err = f"Backup exceeds {CONFIG.backup_max_upload_mb} MB limit."
                        else:
                            try:
                                data = json.loads(raw_bytes.decode("utf-8"))
                                for st in data.get("settings", []):
                                    set_setting(st["key"], st["value"], conn)
                                for p in data.get("platforms", []):
                                    conn.execute("INSERT OR IGNORE INTO platforms (name, status, created_at) VALUES (?, ?, ?)", (p["name"], p.get("status", "active"), p.get("created_at", now)))
                                for cr in data.get("country_rates", []):
                                    conn.execute(
                                        "INSERT INTO country_rates (country_name, country_code, reward_usdt) VALUES (?, ?, ?) ON CONFLICT(country_name) DO UPDATE SET country_code=excluded.country_code, reward_usdt=excluded.reward_usdt",
                                        (cr["country_name"], cr.get("country_code", ""), float(cr.get("reward_usdt", 0))),
                                    )
                                for pn in data.get("panels", []):
                                    conn.execute(
                                        """
                                        INSERT OR IGNORE INTO panels
                                        (id, name, type, status, console_feed, poll_interval, base_url, api_key, liveaccess_url,
                                         login_url, username, password, token, full_api_url, getnum_url, getmsg_url, traffic_url,
                                         slvn_tag, slvn_service, slvn_country, records, num_col_name, num_col_idx, msg_col_name, msg_col_idx, created_at)
                                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                        """,
                                        (
                                            pn.get("id"), pn.get("name", "Panel"), pn.get("type", "api"), pn.get("status", "on"),
                                            int(pn.get("console_feed", 1)), int(pn.get("poll_interval", 5)),
                                            pn.get("base_url", ""), pn.get("api_key", ""), pn.get("liveaccess_url", ""),
                                            pn.get("login_url", ""), pn.get("username", ""), pn.get("password", ""),
                                            pn.get("token", ""), pn.get("full_api_url", ""), pn.get("getnum_url", ""),
                                            pn.get("getmsg_url", ""), pn.get("traffic_url", ""), pn.get("slvn_tag", ""),
                                            pn.get("slvn_service", ""), pn.get("slvn_country", ""), int(pn.get("records", 50)),
                                            pn.get("num_col_name", "number"), int(pn.get("num_col_idx", 0)),
                                            pn.get("msg_col_name", "sms"), int(pn.get("msg_col_idx", 1)),
                                            int(pn.get("created_at", now)),
                                        ),
                                    )
                                for ps in data.get("panel_services", []):
                                    conn.execute(
                                        "INSERT OR IGNORE INTO panel_services (panel_id, service_name, country_name, country_iso, range_prefix, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                                        (ps["panel_id"], ps["service_name"], ps["country_name"], ps.get("country_iso", ""), ps["range_prefix"], int(ps.get("created_at", now))),
                                    )
                                conn.commit()
                                return 302, {"Location": "/admin/backup?msg=" + urllib.parse.quote("Backup restored.")}, ""
                            except Exception as exc:
                                err = f"Invalid backup JSON: {exc}"

            # ── RENDER ADMIN VIEWS ──────────────────────────────────────────
            alerts = ""
            if msg:
                alerts += f'<div class="alert alert-ok">{esc(msg)}</div>'
            if err:
                alerts += f'<div class="alert alert-err">{esc(err)}</div>'

            if path == "/admin":
                plat_cnt = conn.execute("SELECT COUNT(*) FROM platforms").fetchone()[0]
                num_total = conn.execute("SELECT COUNT(*) FROM numbers_inventory").fetchone()[0]
                num_avail = conn.execute("SELECT COUNT(*) FROM numbers_inventory WHERE status='available'").fetchone()[0]
                claims_pend = conn.execute("SELECT COUNT(*) FROM claims WHERE status='pending'").fetchone()[0]
                claims_ok = conn.execute("SELECT COUNT(*) FROM claims WHERE status='success'").fetchone()[0]
                user_cnt = conn.execute("SELECT COUNT(*) FROM users WHERE role='user'").fetchone()[0]
                w_pend_cnt = conn.execute("SELECT COUNT(*) FROM withdrawals WHERE status='pending'").fetchone()[0]

                plats = conn.execute("SELECT * FROM platforms ORDER BY id DESC").fetchall()
                plat_rows = "".join(
                    f"<tr><td><strong>{esc(p['name'])}</strong></td><td><span class='badge badge-{'ok' if p['status']=='active' else 'warn'}'>{esc(p['status'])}</span></td>"
                    f"<td><div style='display:flex;gap:6px;'>"
                    f"<form method='POST' action='/admin'><input type='hidden' name='action' value='toggle_platform'/><input type='hidden' name='platform_id' value='{p['id']}'/><button class='btn btn-sm'>Toggle</button></form>"
                    f"<form method='POST' action='/admin'><input type='hidden' name='action' value='delete_platform'/><input type='hidden' name='platform_id' value='{p['id']}'/><button class='btn btn-sm btn-danger'>Delete</button></form>"
                    f"</div></td></tr>"
                    for p in plats
                ) or "<tr><td colspan='3' style='color:var(--muted);'>No platform added yet.</td></tr>"

                pend_w = conn.execute(
                    "SELECT w.*, u.username, u.email FROM withdrawals w JOIN users u ON u.id=w.user_id WHERE w.status='pending' ORDER BY w.id DESC LIMIT 10"
                ).fetchall()
                pw_rows = "".join(
                    f"<tr><td class='mono'>#{w['id']}</td><td>{esc(w['username'])} ({esc(w['account_type'])})</td><td class='mono'>{esc(w['address'])}</td><td class='mono'>{money(w['amount'])} / {money(w['payout_amount'])}</td>"
                    f"<td><a href='/admin/withdrawals' class='btn btn-sm btn-primary'>Review</a></td></tr>"
                    for w in pend_w
                ) or "<tr><td colspan='5' style='color:var(--muted);text-align:center;padding:16px;'>No pending withdrawal requests.</td></tr>"

                base_u = _base_url(headers)
                ingest_key = s.get("ingest_key", "")
                plat_opts = "".join(f"<option value='{esc(p['name'])}'>{esc(p['name'])}</option>" for p in plats)

                recent_users = conn.execute("SELECT id, username, email, role, status, balance, created_at FROM users ORDER BY id DESC LIMIT 10").fetchall()
                ru_rows = "".join(
                    f"<tr><td><strong>{esc(u['username'])}</strong><div class='card-sub'>{esc(u['email'])} &middot; {esc(u['role'])}</div></td>"
                    f"<td><span class='badge badge-{esc(u['status'])}'>{esc(u['status'])}</span></td>"
                    f"<td class='mono'><strong>{money(u['balance'])}</strong></td>"
                    f"<td><div style='display:flex;gap:5px;flex-wrap:wrap;align-items:center;'>"
                    f"<form method='POST' action='/admin' style='display:flex;gap:4px;'>"
                    f"<input type='hidden' name='action' value='quick_balance'/><input type='hidden' name='user_id' value='{u['id']}'/>"
                    f"<input class='form-input mono' type='number' step='0.01' name='amount' value='1.00' style='width:68px;padding:4px 6px;'/>"
                    f"<button class='btn btn-sm btn-success' name='operation' value='add'>+ Add</button>"
                    f"<button class='btn btn-sm btn-danger' name='operation' value='sub'>- Sub</button></form>"
                    f"<form method='POST' action='/admin'><input type='hidden' name='action' value='quick_suspend'/><input type='hidden' name='user_id' value='{u['id']}'/>"
                    f"<button class='btn btn-sm btn-warn'>{'Suspend' if u['status']=='active' else 'Activate'}</button></form>"
                    f"</div></td></tr>"
                    for u in recent_users
                ) or "<tr><td colspan='4' style='color:var(--muted);'>No users yet.</td></tr>"

                recent_claims = conn.execute(
                    "SELECT c.*, u.username FROM claims c LEFT JOIN users u ON u.id=c.user_id ORDER BY c.id DESC LIMIT 10"
                ).fetchall()
                rc_rows = "".join(
                    f"<tr><td class='mono'>#{c['id']}</td><td>{esc(c['username'] or '-')}</td><td>{esc(c['platform'])}</td>"
                    f"<td class='mono'>{esc(c['phone_number'])}</td><td class='mono'><strong>{esc(c['otp_code'] or 'Waiting')}</strong></td>"
                    f"<td><span class='badge badge-{esc(c['status'])}'>{esc(c['status'])}</span></td></tr>"
                    for c in recent_claims
                ) or "<tr><td colspan='6' style='color:var(--muted);'>No claims yet.</td></tr>"

                content = f"""
                {alerts}
                <div class="stats-grid">
                  <div class="scard"><div class="scard-label">Platforms</div><div class="scard-value">{plat_cnt}</div></div>
                  <div class="scard"><div class="scard-label">Numbers</div><div class="scard-value">{num_total}</div><div class="scard-sub">{num_avail} available</div></div>
                  <div class="scard"><div class="scard-label">Claims</div><div class="scard-value">{claims_pend}</div><div class="scard-sub">{claims_ok} received</div></div>
                  <div class="scard"><div class="scard-label">Users</div><div class="scard-value">{user_cnt}</div><div class="scard-sub">registered accounts</div></div>
                  <div class="scard"><div class="scard-label">Withdrawals</div><div class="scard-value">{w_pend_cnt}</div><div class="scard-sub">waiting review</div></div>
                </div>

                <div style="display:flex;gap:10px;flex-wrap:wrap;margin-bottom:18px;">
                  <a href="#numbers" class="btn btn-primary">+ Add Number</a>
                  <a href="/admin/withdrawals" class="btn">Withdraw ({w_pend_cnt})</a>
                  <a href="#website" class="btn">Website Settings</a>
                  <a href="#users" class="btn">Users &amp; Claims</a>
                </div>

                <div class="card" id="numbers">
                  <div class="card-header"><div><div class="card-title">Add Number Management</div><div class="card-sub">Platform, country, and number inventory</div></div></div>
                  <div class="grid-2">
                    <div>
                      <form method="POST" action="/admin" style="display:flex;gap:8px;margin-bottom:12px;">
                        <input type="hidden" name="action" value="add_platform"/>
                        <input class="form-input" type="text" name="platform_name" placeholder="Platform name (e.g. WhatsApp)" required/>
                        <button type="submit" class="btn btn-primary">Add Platform</button>
                      </form>
                      <div class="table-wrap"><table><thead><tr><th>Platform</th><th>Status</th><th>Action</th></tr></thead><tbody>{plat_rows}</tbody></table></div>
                    </div>
                    <form method="POST" action="/admin">
                      <input type="hidden" name="action" value="add_numbers"/>
                      <div class="form-grid">
                        <div class="form-group"><label class="form-label">Platform</label><select class="form-select" name="platform">{plat_opts or '<option>WhatsApp</option>'}</select></div>
                        <div class="form-group"><label class="form-label">Country</label><input class="form-input" type="text" name="country" value="Bangladesh" required/></div>
                        <div class="form-group"><label class="form-label">Range Prefix</label><input class="form-input mono" type="text" name="range_prefix" placeholder="+88017"/></div>
                      </div>
                      <div class="form-group"><label class="form-label">Numbers (one per line)</label><textarea class="form-textarea mono" name="numbers_bulk" rows="4" placeholder="+8801700000001&#10;+8801700000002" required></textarea></div>
                      <button type="submit" class="btn btn-primary">Add Numbers to Stock</button>
                    </form>
                  </div>
                </div>

                <div class="grid-2">
                  <div class="card">
                    <div class="card-header"><div><div class="card-title">Add SMS / OTP (Manual Entry)</div><div class="card-sub">Matches active user claim or logs to Console feed</div></div></div>
                    <form method="POST" action="/admin">
                      <input type="hidden" name="action" value="add_sms"/>
                      <div class="form-grid">
                        <div class="form-group"><label class="form-label">Number</label><input class="form-input mono" type="text" name="sms_number" placeholder="+8801..." required/></div>
                        <div class="form-group"><label class="form-label">OTP</label><input class="form-input mono" type="text" name="sms_otp" placeholder="123456"/></div>
                        <div class="form-group"><label class="form-label">Platform / Service</label><input class="form-input" type="text" name="sms_platform" placeholder="Facebook"/></div>
                      </div>
                      <div class="form-group"><label class="form-label">SMS Text (optional)</label><input class="form-input" type="text" name="sms_text" placeholder="Your Facebook code is 123456"/></div>
                      <button type="submit" class="btn btn-primary">Add SMS / OTP</button>
                    </form>
                  </div>

                  <div class="card">
                    <div class="card-header"><div><div class="card-title">Ingest Webhook</div><div class="card-sub">External SMS source</div></div></div>
                    <div style="font-size:12.5px;display:flex;flex-direction:column;gap:8px;margin-bottom:12px;">
                      <div>Endpoint: <code class="mono">POST {esc(base_u)}/api/ingest</code></div>
                      <div>Header: <code class="mono">X-Ingest-Key: {esc(ingest_key)}</code></div>
                      <pre class="mono" style="font-size:11.5px;padding:10px;border-radius:9px;background:rgba(0,0,0,.25);overflow-x:auto;">{{"sms":"Your Facebook code is 123456","number":"+8801XXXXXXXXX"}}</pre>
                    </div>
                    <form method="POST" action="/admin"><input type="hidden" name="action" value="regen_ingest_key"/><button type="submit" class="btn btn-warn">Generate New Key</button></form>
                  </div>
                </div>

                <div class="grid-2">
                  <div class="card">
                    <div class="card-title" style="margin-bottom:10px;">Withdrawal &amp; Contact Settings</div>
                    <form method="POST" action="/admin">
                      <input type="hidden" name="action" value="save_withdrawal_settings"/>
                      <div class="form-grid">
                        <div class="form-group"><label class="form-label">Minimum Withdraw (USDT)</label><input class="form-input mono" type="number" step="0.01" name="minimum_withdraw" value="{esc(s.get('min_withdraw'))}"/></div>
                        <div class="form-group"><label class="form-label">Fee per $1 USDT</label><input class="form-input mono" type="number" step="0.01" name="withdraw_fee_per_usdt" value="{esc(s.get('withdraw_fee_per_usdt'))}"/></div>
                        <div class="form-group"><label class="form-label">WhatsApp</label><input class="form-input" type="text" name="admin_whatsapp" value="{esc(s.get('admin_whatsapp'))}"/></div>
                      </div>
                      <button type="submit" class="btn btn-primary">Save Withdrawal Settings</button>
                    </form>
                  </div>
                  <div class="card">
                    <div class="card-header"><div class="card-title">Pending Withdrawal Requests</div><a href="/admin/withdrawals" class="btn btn-sm">Full queue &rarr;</a></div>
                    <div class="table-wrap"><table><thead><tr><th>ID</th><th>User</th><th>Binance UID</th><th>Req / Payout</th><th>Action</th></tr></thead><tbody>{pw_rows}</tbody></table></div>
                  </div>
                </div>

                <div class="card" id="website">
                  <div class="card-header"><div><div class="card-title">Website Settings</div><div class="card-sub">Brand identity, logo upload, welcome popup, notice marquee, and Panel Owner button</div></div></div>
                  <form method="POST" action="/admin" enctype="multipart/form-data">
                    <input type="hidden" name="action" value="save_website_settings"/>
                    <div class="form-grid">
                      <div class="form-group"><label class="form-label">Site name</label><input class="form-input" type="text" name="brand_name" value="{esc(s.get('brand_name'))}"/></div>
                      <div class="form-group"><label class="form-label">Upload Brand Logo (PNG/JPG/WebP/GIF, max 1 MB)</label><input class="form-input" type="file" name="brand_logo_file" accept="image/png,image/jpeg,image/webp,image/gif"/></div>
                      <div class="form-group"><label class="form-label">Popup Title</label><input class="form-input" type="text" name="popup_title" value="{esc(s.get('popup_title'))}"/></div>
                      <div class="form-group"><label class="form-label">Popup Message</label><input class="form-input" type="text" name="popup_message" value="{esc(s.get('popup_message'))}"/></div>
                      <div class="form-group"><label class="form-label">Popup Button</label><input class="form-input" type="text" name="popup_button" value="{esc(s.get('popup_button'))}"/></div>
                      <div class="form-group"><label class="form-label">Popup Link</label><input class="form-input" type="text" name="popup_link" value="{esc(s.get('popup_link'))}"/></div>
                      <div class="form-group"><label class="form-label">Dashboard Notice</label><input class="form-input" type="text" name="notice_text" value="{esc(s.get('notice_text'))}"/></div>
                      <div class="form-group"><label class="form-label">Notice Scroll Speed (sec)</label><input class="form-input mono" type="number" min="6" max="120" name="notice_speed" value="{esc(s.get('notice_speed', '24'))}"/></div>
                      <div class="form-group"><label class="form-label">Panel Owner Link</label><input class="form-input" type="text" name="owner_link" value="{esc(s.get('owner_link'))}"/></div>
                    </div>
                    <div style="display:flex;gap:16px;flex-wrap:wrap;align-items:center;margin-bottom:12px;">
                      <label style="display:flex;align-items:center;gap:6px;font-size:13px;"><input type="checkbox" name="popup_enabled" value="1" {'checked' if s.get('popup_enabled')=='1' else ''}/> Popup Enabled</label>
                      <label style="display:flex;align-items:center;gap:6px;font-size:13px;"><input type="checkbox" name="notice_enabled" value="1" {'checked' if s.get('notice_enabled')=='1' else ''}/> Notice Enabled</label>
                      <label style="display:flex;align-items:center;gap:6px;font-size:13px;"><input type="checkbox" name="owner_enabled" value="1" {'checked' if s.get('owner_enabled')=='1' else ''}/> Panel Owner Button Enabled</label>
                      <label style="display:flex;align-items:center;gap:6px;font-size:13px;"><input type="checkbox" name="clear_brand_logo" value="1"/> Reset Logo to Default</label>
                    </div>
                    <button type="submit" class="btn btn-primary">Save Website Settings</button>
                  </form>
                </div>

                <div class="card" id="users">
                  <div class="card-header"><div class="card-title">Create User</div><a href="/admin/users" class="btn btn-sm">All Users &rarr;</a></div>
                  <form method="POST" action="/admin">
                    <input type="hidden" name="action" value="create_user"/>
                    <div class="form-grid">
                      <div class="form-group"><label class="form-label">Username</label><input class="form-input" type="text" name="new_username" required/></div>
                      <div class="form-group"><label class="form-label">Email</label><input class="form-input" type="email" name="new_email" required/></div>
                      <div class="form-group"><label class="form-label">Password</label><input class="form-input" type="password" name="new_password" minlength="4" required/></div>
                      <div class="form-group"><label class="form-label">Initial Balance</label><input class="form-input mono" type="number" step="0.01" name="new_balance" value="0"/></div>
                    </div>
                    <button type="submit" class="btn btn-primary">Create User</button>
                  </form>
                </div>

                <div class="grid-2">
                  <div class="card">
                    <div class="card-header"><div class="card-title">Users &mdash; Quick Actions</div><a href="/admin/users" class="btn btn-sm">Full list &rarr;</a></div>
                    <div class="table-wrap"><table><thead><tr><th>User</th><th>Status</th><th>Balance</th><th>Action</th></tr></thead><tbody>{ru_rows}</tbody></table></div>
                  </div>
                  <div class="card">
                    <div class="card-header"><div class="card-title">Recent Claims</div><a href="/admin/feed" class="btn btn-sm">SMS Feed &rarr;</a></div>
                    <div class="table-wrap"><table><thead><tr><th>#</th><th>User</th><th>Platform</th><th>Number</th><th>OTP</th><th>Status</th></tr></thead><tbody>{rc_rows}</tbody></table></div>
                  </div>
                </div>
                """
                return 200, {"Content-Type": "text/html; charset=utf-8"}, _admin_shell(user, s, "Dashboard", f"Signed in as {user['email']} · numbers, users, money and payouts in one place", "/admin", content)

            if path == "/admin/withdrawals":
                u_pend = conn.execute("SELECT w.*, u.username, u.email FROM withdrawals w JOIN users u ON u.id=w.user_id WHERE w.status='pending' AND w.account_type='user' ORDER BY w.id DESC").fetchall()
                a_pend = conn.execute("SELECT w.*, u.username, u.email FROM withdrawals w JOIN users u ON u.id=w.user_id WHERE w.status='pending' AND w.account_type='agent' ORDER BY w.id DESC").fetchall()
                proc = conn.execute("SELECT w.*, u.username FROM withdrawals w JOIN users u ON u.id=w.user_id WHERE w.status!='pending' ORDER BY w.processed_at DESC LIMIT 30").fetchall()

                def _w_rows(items):
                    if not items:
                        return "<tr><td colspan='5' style='text-align:center;color:var(--muted);padding:18px;'>Nothing waiting.</td></tr>"
                    return "".join(
                        f"<tr><td class='mono'>#{r['id']}</td><td><strong>{esc(r['username'])}</strong><div class='card-sub'>{esc(r['email'])} &middot; {esc(r['address'])}</div></td>"
                        f"<td class='mono'>{money(r['amount'])} &rarr; <strong>{money(r['payout_amount'])}</strong></td>"
                        f"<td class='mono'>{datetime.datetime.utcfromtimestamp(r['created_at']).strftime('%d %b %Y %H:%M')}</td>"
                        f"<td><div style='display:flex;gap:6px;'>"
                        f"<form method='POST' action='/admin/withdrawals'><input type='hidden' name='action' value='accept'/><input type='hidden' name='withdrawal_id' value='{r['id']}'/><button class='btn btn-sm btn-success'>Accept</button></form>"
                        f"<form method='POST' action='/admin/withdrawals'><input type='hidden' name='action' value='reject'/><input type='hidden' name='withdrawal_id' value='{r['id']}'/><button class='btn btn-sm btn-danger'>Reject</button></form>"
                        f"</div></td></tr>"
                        for r in items
                    )

                proc_rows = "".join(
                    f"<tr><td><span class='badge badge-{esc(r['status'])}'>{esc(r['status'])}</span></td><td>{esc(r['account_type'])}</td><td class='mono'>#{r['id']}</td><td>{esc(r['username'])}</td><td class='mono'>{money(r['payout_amount'])}</td><td class='mono'>{datetime.datetime.utcfromtimestamp(r['processed_at'] or r['created_at']).strftime('%d %b %Y %H:%M')}</td></tr>"
                    for r in proc
                ) or "<tr><td colspan='6' style='text-align:center;color:var(--muted);padding:18px;'>Nothing processed yet.</td></tr>"

                content = f"""
                {alerts}
                <div class="grid-2">
                  <div class="card"><div class="card-title" style="margin-bottom:10px;">User withdrawals ({len(u_pend)})</div><div class="table-wrap"><table><thead><tr><th>#</th><th>User</th><th>Amount</th><th>Requested</th><th>Decision</th></tr></thead><tbody>{_w_rows(u_pend)}</tbody></table></div></div>
                  <div class="card"><div class="card-title" style="margin-bottom:10px;">Agent payouts ({len(a_pend)})</div><div class="table-wrap"><table><thead><tr><th>#</th><th>Agent</th><th>Amount</th><th>Requested</th><th>Decision</th></tr></thead><tbody>{_w_rows(a_pend)}</tbody></table></div></div>
                </div>
                <div class="card"><div class="card-title" style="margin-bottom:10px;">Recently processed</div><div class="table-wrap"><table><thead><tr><th>Status</th><th>Type</th><th>#</th><th>Account</th><th>Payout</th><th>Processed</th></tr></thead><tbody>{proc_rows}</tbody></table></div></div>"""
                return 200, {"Content-Type": "text/html; charset=utf-8"}, _admin_shell(user, s, "Withdrawals", "Every user withdrawal and agent payout request, in one queue.", "/admin/withdrawals", content)

            if path == "/admin/agents":
                agents = conn.execute("SELECT * FROM users WHERE role='agent' ORDER BY id DESC").fetchall()
                since30 = now - 30 * 86400
                global_rate = float(s.get("otp_reward", "0.1000") or 0.1)
                lb_rows = []
                ag_rows = []
                for a in agents:
                    u_cnt = conn.execute("SELECT COUNT(*) FROM users WHERE agent_id=? AND status!='rejected'", (a["id"],)).fetchone()[0]
                    st = conn.execute("SELECT COUNT(*) AS cnt, COALESCE(SUM(user_payout),0) AS up, COALESCE(SUM(agent_commission),0) AS ac FROM claims WHERE agent_id=? AND status='success' AND completed_at>=?", (a["id"], since30)).fetchone()
                    your_cost = float(st["up"]) + float(st["ac"])
                    saved = max(0.0, st["cnt"] * global_rate - your_cost)
                    lb_rows.append(
                        f"<tr><td><strong>{esc(a['username'])}</strong></td><td class='mono'>{st['cnt']}</td><td class='mono'>{u_cnt}</td>"
                        f"<td class='mono'>{money(st['up'])}</td><td class='mono'>{money(st['ac'])}</td><td class='mono'>{money(your_cost)}</td>"
                        f"<td class='mono' style='color:var(--success);'>+{money(saved)}</td></tr>"
                    )
                    ag_rows.append(
                        f"<tr><td class='mono'>#{a['id']}</td><td><strong>{esc(a['username'])}</strong><div class='card-sub'>{esc(a['email'])} &middot; code: {esc(a['agent_code'])}</div></td>"
                        f"<td class='mono'>{money(a['balance'])}</td><td><span class='badge badge-{esc(a['status'])}'>{esc(a['status'])}</span></td>"
                        f"<td><form method='POST' action='/admin/agents' style='display:flex;gap:6px;align-items:center;flex-wrap:wrap;'>"
                        f"<input type='hidden' name='action' value='update_agent'/><input type='hidden' name='agent_id' value='{a['id']}'/>"
                        f"<input class='form-input mono' type='number' step='0.0001' name='agent_rate' value='{float(a['agent_rate']):.4f}' style='width:95px;padding:5px 8px;'/>"
                        f"<input class='form-input mono' type='number' name='agent_quota' value='{int(a['agent_quota'])}' style='width:75px;padding:5px 8px;'/>"
                        f"<button class='btn btn-sm btn-primary'>Save</button></form></td>"
                        f"<td><form method='POST' action='/admin/agents'><input type='hidden' name='action' value='toggle_agent'/><input type='hidden' name='agent_id' value='{a['id']}'/><button class='btn btn-sm btn-warn'>{'Suspend' if a['status']=='active' else 'Activate'}</button></form></td></tr>"
                    )
                content = f"""
                {alerts}
                <div class="card">
                  <div class="card-title" style="margin-bottom:10px;">Create a new agent</div>
                  <form method="POST" action="/admin/agents">
                    <input type="hidden" name="action" value="create_agent"/>
                    <div class="form-grid">
                      <div class="form-group"><label class="form-label">Agent Name</label><input class="form-input" type="text" name="username" required/></div>
                      <div class="form-group"><label class="form-label">Agent Email</label><input class="form-input" type="email" name="email" required/></div>
                      <div class="form-group"><label class="form-label">Password</label><input class="form-input" type="password" name="password" minlength="4" required/></div>
                      <div class="form-group"><label class="form-label">Commission Rate ($/OTP)</label><input class="form-input mono" type="number" step="0.0001" name="agent_rate" value="0.0100" required/></div>
                      <div class="form-group"><label class="form-label">User Quota</label><input class="form-input mono" type="number" name="agent_quota" value="50" required/></div>
                      <div class="form-group"><label class="form-label">Agent Code</label><input class="form-input" type="text" name="agent_code" placeholder="e.g. arman"/></div>
                    </div>
                    <button type="submit" class="btn btn-primary">Create Agent</button>
                  </form>
                </div>
                <div class="card"><div class="card-title" style="margin-bottom:10px;">Agent leaderboard (30 days)</div><div class="table-wrap"><table><thead><tr><th>Agent</th><th>OTPs (30d)</th><th>Users</th><th>To users</th><th>To agent</th><th>Your cost</th><th>Saved vs direct</th></tr></thead><tbody>{''.join(lb_rows) or "<tr><td colspan='7' style='color:var(--muted);'>No agents yet.</td></tr>"}</tbody></table></div></div>
                <div class="card"><div class="card-title" style="margin-bottom:10px;">Agent accounts</div><div class="table-wrap"><table><thead><tr><th>#</th><th>Agent</th><th>Balance</th><th>Status</th><th>Rate &amp; Quota</th><th>Action</th></tr></thead><tbody>{''.join(ag_rows) or "<tr><td colspan='6' style='color:var(--muted);'>No agents yet.</td></tr>"}</tbody></table></div></div>"""
                return 200, {"Content-Type": "text/html; charset=utf-8"}, _admin_shell(user, s, "Agents & Commissions", "Create agent accounts, set their commission rate and quota, and pay out their earnings.", "/admin/agents", content)

            if path == "/admin/users":
                users_list = conn.execute("SELECT * FROM users ORDER BY id DESC").fetchall()
                u_rows = []
                for u in users_list:
                    ag_name = "-"
                    if u["agent_id"]:
                        ag = conn.execute("SELECT username FROM users WHERE id=?", (u["agent_id"],)).fetchone()
                        if ag:
                            ag_name = ag["username"]
                    otps = conn.execute("SELECT COUNT(*) FROM claims WHERE user_id=? AND status='success'", (u["id"],)).fetchone()[0]
                    rx = conn.execute("SELECT COUNT(*) FROM sms_feed WHERE matched_user_id=?", (u["id"],)).fetchone()[0]
                    rate_val = f"{float(u['custom_sms_rate']):.4f}" if u["custom_sms_rate"] is not None else ""
                    u_rows.append(
                        f"<tr><td><strong>{esc(u['username'])}</strong><div class='card-sub'>{esc(u['email'])} &middot; {esc(u['role'])}</div></td>"
                        f"<td>{esc(ag_name)}</td><td class='mono'>{rx} / {otps}</td>"
                        f"<td><span class='badge badge-{esc(u['status'])}'>{esc(u['status'])}</span><form method='POST' action='/admin/users' style='margin-top:4px;'><input type='hidden' name='action' value='toggle_ban'/><input type='hidden' name='user_id' value='{u['id']}'/><button class='btn btn-sm'>{'Ban' if u['status']=='active' else 'Activate'}</button></form></td>"
                        f"<td><span class='badge {'badge-ok' if int(u['api_enabled'])==1 else 'badge-warn'}'>{'ON' if int(u['api_enabled'])==1 else 'OFF'}</span><form method='POST' action='/admin/users' style='margin-top:4px;'><input type='hidden' name='action' value='toggle_api'/><input type='hidden' name='user_id' value='{u['id']}'/><button class='btn btn-sm'>{'Turn off' if int(u['api_enabled'])==1 else 'Turn on'}</button></form></td>"
                        f"<td class='mono'><strong>{money(u['balance'])}</strong></td>"
                        f"<td><form method='POST' action='/admin/users' style='display:flex;gap:4px;'><input type='hidden' name='action' value='adjust_balance'/><input type='hidden' name='user_id' value='{u['id']}'/><input class='form-input mono' type='number' step='0.01' name='amount' value='1.00' style='width:75px;padding:4px 6px;'/><button class='btn btn-sm btn-success' name='operation' value='add'>+ Add</button><button class='btn btn-sm btn-danger' name='operation' value='sub'>- Sub</button></form></td>"
                        f"<td><div style='display:flex;gap:4px;flex-wrap:wrap;'><form method='POST' action='/admin/users' style='display:flex;gap:4px;'><input type='hidden' name='action' value='save_rate'/><input type='hidden' name='user_id' value='{u['id']}'/><input class='form-input mono' type='number' step='0.0001' name='rate' value='{esc(rate_val)}' placeholder='default' style='width:85px;padding:4px 6px;'/><button class='btn btn-sm btn-primary'>Save</button></form><form method='POST' action='/admin/users'><input type='hidden' name='action' value='default_rate'/><input type='hidden' name='user_id' value='{u['id']}'/><button class='btn btn-sm'>Default</button></form></div></td>"
                        f"<td><form method='POST' action='/admin/users'><input type='hidden' name='action' value='delete_user'/><input type='hidden' name='user_id' value='{u['id']}'/><button class='btn btn-sm btn-danger'>Delete</button></form></td></tr>"
                    )
                content = f"""
                {alerts}
                <div class="card"><div class="card-title" style="margin-bottom:10px;">User Management ({len(users_list)} accounts)</div>
                <div class="table-wrap"><table><thead><tr><th>User</th><th>Agent</th><th>SMS / OTPs</th><th>Account</th><th>API Key</th><th>Balance</th><th>Adjust Balance</th><th>Reward per SMS</th><th>Delete</th></tr></thead><tbody>{''.join(u_rows)}</tbody></table></div></div>"""
                return 200, {"Content-Type": "text/html; charset=utf-8"}, _admin_shell(user, s, "User Management", "Review and manage every user account.", "/admin/users", content)

            if path == "/admin/feed":
                feeds = conn.execute("SELECT * FROM sms_feed ORDER BY id DESC LIMIT 120").fetchall()
                trs = "".join(
                    f"<tr><td class='mono'>#{f['id']}</td><td><span class='badge badge-info'>{esc(f['platform'])}</span></td><td class='mono'>{esc(f['phone_number'])}</td>"
                    f"<td class='mono'><strong>{esc(f['otp_code'])}</strong></td><td>{esc(f['sms_text'])}</td><td>{esc(f['source'])}</td>"
                    f"<td class='mono'>{datetime.datetime.utcfromtimestamp(f['created_at']).strftime('%d %b %Y %H:%M:%S')}</td></tr>"
                    for f in feeds
                ) or "<tr><td colspan='7' style='text-align:center;color:var(--muted);padding:20px;'>No SMS received yet.</td></tr>"
                content = f'<div class="card"><div class="card-title" style="margin-bottom:10px;">&#9993; SMS Feed</div><div class="table-wrap"><table><thead><tr><th>#</th><th>Platform</th><th>Number</th><th>OTP</th><th>SMS Text</th><th>Source</th><th>Time</th></tr></thead><tbody>{trs}</tbody></table></div></div>'
                return 200, {"Content-Type": "text/html; charset=utf-8"}, _admin_shell(user, s, "SMS Feed", "All inbound SMS and OTP events.", "/admin/feed", content)

            if path == "/admin/panels":
                panels = conn.execute("SELECT * FROM panels ORDER BY id DESC").fetchall()
                on_cnt = sum(1 for p in panels if p["status"] == "on")
                p_rows_list = []
                for p in panels:
                    canon_t = canonical_panel_type(p["type"])
                    con_val = int(p["console_feed"] if p["console_feed"] is not None else 1)
                    con_label = "Console ON" if con_val == 1 else ("Console Only" if con_val == 2 else "Console OFF")
                    ep_disp = str(p["base_url"] or p["api_url"] or p["msg_link"] or p["getmsg_url"] or "-")
                    if len(ep_disp) > 42:
                        ep_disp = ep_disp[:39] + "..."
                    ago_s = f"{max(0, now - int(p['last_poll_at']))}s ago" if p["last_poll_at"] else "never"
                    dur_s = f"{float(p['last_poll_duration'] or 0):.2f}s"
                    err_part = f" &middot; <span style='color:#f87171;'>{esc(p['last_error'])}</span>" if p["last_error"] else ""
                    p_rows_list.append(
                        f"<tr>"
                        f"<td><strong>{esc(p['name'])}</strong><div class='card-sub mono'>#{p['id']} &middot; {'Thread LIVE' if p['status']=='on' else 'PAUSED'}</div></td>"
                        f"<td><span class='badge badge-info'>{esc(canon_t)}</span><div class='card-sub'>{con_label}</div></td>"
                        f"<td class='mono' style='font-size:12px;'>{esc(ep_disp)}</td>"
                        f"<td><span class='badge {'badge-ok' if p['status']=='on' else 'badge-warn'}'>{'ON' if p['status']=='on' else 'OFF'}</span></td>"
                        f"<td style='font-size:12px;color:var(--text2);'>{ago_s} &middot; {dur_s}<div class='card-sub'>{p['last_records_count']} record(s)</div></td>"
                        f"<td class='mono' style='font-size:12px;'>{p['total_fetched']} fetched &middot; <strong>{p['total_new']} new</strong> &middot; {p['total_dup']} dup{err_part}</td>"
                        f"<td><div style='display:flex;gap:6px;flex-wrap:wrap;'>"
                        f"<a href='/admin/panels/{p['id']}' class='btn btn-sm'>Configure</a>"
                        f"<form method='POST' action='/admin/panels'><input type='hidden' name='action' value='poll_now'/><input type='hidden' name='panel_id' value='{p['id']}'/><button class='btn btn-sm btn-success'>Test</button></form>"
                        f"<form method='POST' action='/admin/panels'><input type='hidden' name='action' value='toggle_panel'/><input type='hidden' name='panel_id' value='{p['id']}'/><button class='btn btn-sm btn-warn'>{'Pause' if p['status']=='on' else 'Resume'}</button></form>"
                        f"<form method='POST' action='/admin/panels' onsubmit=\"return confirm('Delete panel {esc(p['name'])}?')\"><input type='hidden' name='action' value='delete_panel'/><input type='hidden' name='panel_id' value='{p['id']}'/><button class='btn btn-sm btn-danger'>Delete</button></form>"
                        f"</div></td></tr>"
                    )
                p_rows = "".join(p_rows_list) or "<tr><td colspan='7' style='text-align:center;color:var(--muted);padding:20px;'>No panels connected yet.</td></tr>"
                type_opts = "".join(
                    f'<option value="{esc(val)}" {"selected" if val=="VoltX Panel" else ""}>{esc(lbl)}</option>'
                    for val, lbl in PANEL_TYPES
                )
                content = f"""
                {alerts}
                <div class="stats-grid">
                  <div class="scard"><div class="scard-label">Total panels</div><div class="scard-value">{len(panels)}</div></div>
                  <div class="scard"><div class="scard-label">Switched ON</div><div class="scard-value">{on_cnt}</div></div>
                  <div class="scard"><div class="scard-label">Pull worker</div><div class="scard-value">{'RUNNING' if CONFIG.pull_worker else 'OFF'}</div><div class="scard-sub">{CONFIG.pull_workers} worker threads</div></div>
                  <div class="scard"><div class="scard-label">OTP seen cache</div><div class="scard-value">{seen_cache_size()}</div></div>
                </div>
                <div class="card">
                  <div class="card-title" style="margin-bottom:10px;">Connected panels</div>
                  <div class="table-wrap"><table><thead><tr><th>Panel</th><th>Type</th><th>Endpoint</th><th>Status</th><th>Last poll</th><th>Traffic</th><th>Actions</th></tr></thead><tbody>{p_rows}</tbody></table></div>
                </div>
                <div class="card">
                  <div class="card-header" style="margin-bottom:10px;">
                    <div>
                      <div class="card-title">Add a panel</div>
                      <div class="card-sub">Select Panel Type and enter Base URL + API key. Endpoints, headers (mauthapi / X-API-KEY), and range sync configure automatically.</div>
                    </div>
                  </div>
                  <form method="POST" action="/admin/panels">
                    <input type="hidden" name="action" value="add_panel"/>
                    <div class="grid-2">
                      <div>
                        <div class="form-group">
                          <label class="form-label">Panel name <span style="color:var(--accent);">*</span></label>
                          <input class="form-input" type="text" name="name" placeholder="e.g. Voltx, SLVN" required maxlength="60"/>
                        </div>
                        <div class="form-group">
                          <label class="form-label">Panel type</label>
                          <select class="form-select" name="type" id="panelType">{type_opts}</select>
                        </div>
                        <div id="typeGuide" style="border:1px solid var(--border);border-radius:12px;padding:11px 13px;font-size:12px;line-height:1.65;background:rgba(255,255,255,.035);margin-bottom:13px;"></div>
                        <div class="form-group">
                          <label class="form-label">Status</label>
                          <select class="form-select" name="status">
                            <option value="on" selected>ON &mdash; actively polled</option>
                            <option value="paused">OFF &mdash; paused</option>
                          </select>
                        </div>
                      </div>
                      <div>
                        <div class="form-group" data-for="api">
                          <label class="form-label">Base URL <span style="color:var(--accent);">*</span></label>
                          <input class="form-input mono" type="url" name="base_url" placeholder="https://panel.example.com" data-req="api"/>
                        </div>
                        <div class="form-group" data-for="api">
                          <label class="form-label">API key / token <span style="color:var(--accent);">*</span></label>
                          <input class="form-input mono" type="password" name="api_key" autocomplete="new-password" placeholder="Enter API key (stored server-side)" data-req="api"/>
                        </div>
                        <div class="form-group" data-for="api">
                          <label class="form-label">Live Access URL <span class="card-sub">(optional &mdash; auto range sync)</span></label>
                          <input class="form-input mono" type="text" name="liveaccess_url" placeholder="blank = {{base_url}}/liveaccess"/>
                          <small class="card-sub">Automatically imports service + country + range from /liveaccess (VoltX / Stex / SLVN)</small>
                        </div>

                        <div class="form-group" data-for="captcha" style="display:none;">
                          <label class="form-label">Login URL <span style="color:var(--accent);">*</span></label>
                          <input class="form-input mono" type="url" name="login_url" placeholder="https://panel.example.com/login" data-req="captcha"/>
                        </div>
                        <div class="form-group" data-for="captcha" style="display:none;">
                          <label class="form-label">CDR / message page URL <span style="color:var(--accent);">*</span></label>
                          <input class="form-input mono" type="url" name="msg_link" placeholder="https://panel.example.com/cdr.php" data-req="captcha"/>
                        </div>
                        <div class="form-group" data-for="captcha" style="display:none;">
                          <label class="form-label">Login username / password</label>
                          <div style="display:flex;gap:8px;">
                            <input class="form-input" type="text" name="username" placeholder="username"/>
                            <input class="form-input" type="password" name="password" placeholder="password"/>
                          </div>
                        </div>

                        <div class="form-group" data-for="nexa" style="display:none;">
                          <label class="form-label">Nexa API key <span style="color:var(--accent);">*</span></label>
                          <input class="form-input mono" type="password" name="nexa_key" placeholder="X-API-Key" data-req="nexa"/>
                        </div>
                        <div class="form-group" data-for="nexa" style="display:none;">
                          <label class="form-label">Nexa Base URL <span class="card-sub">(optional)</span></label>
                          <input class="form-input mono" type="url" name="nexa_base_url" placeholder="https://api.nexa-otp.com"/>
                        </div>

                        <div class="form-group" data-for="slvn" style="display:none;">
                          <label class="form-label">Default batch tag <span class="card-sub">(optional)</span></label>
                          <input class="form-input mono" type="text" name="slvn_tag" placeholder="SLVN-ETH-3"/>
                        </div>
                        <div class="form-group" data-for="slvn" style="display:none;">
                          <label class="form-label">Default service <span class="card-sub">(optional)</span></label>
                          <input class="form-input" type="text" name="slvn_service" placeholder="Facebook"/>
                        </div>
                        <div class="form-group" data-for="slvn" style="display:none;">
                          <label class="form-label">Default country <span class="card-sub">(optional)</span></label>
                          <input class="form-input" type="text" name="slvn_country" placeholder="Ethiopia or ET"/>
                        </div>

                        <div class="form-group" data-for="apipanel" style="display:none;">
                          <label class="form-label">API URL (SMS list endpoint) <span style="color:var(--accent);">*</span></label>
                          <input class="form-input mono" type="text" name="api_url" placeholder="https://site.com/api/getSms?token={{token}}" data-req="apipanel"/>
                        </div>
                        <div class="form-group" data-for="apipanel" style="display:none;">
                          <label class="form-label">API Token / Key <span class="card-sub">(optional)</span></label>
                          <input class="form-input mono" type="text" name="token" placeholder="Leave blank if token is already in API URL"/>
                        </div>
                        <div class="form-group" data-for="apipanel" style="display:none;">
                          <label class="form-label">Full API URL <span class="card-sub">(optional)</span></label>
                          <input class="form-input mono" type="text" name="full_api_url" placeholder="https://site.com/api?key=xxx&amp;start=0"/>
                        </div>
                        <div class="form-group" data-for="apipanel" style="display:none;">
                          <label class="form-label">Records limit <span class="card-sub">(optional)</span></label>
                          <input class="form-input mono" type="number" min="0" value="50" name="records"/>
                        </div>

                        <div class="form-group" data-for="console">
                          <label class="form-label">Panel console feed</label>
                          <select class="form-select" name="console_feed" id="panelConsoleMode">
                            <option value="1" selected>ON &mdash; OTP + panel console both (auto OTP dedupe)</option>
                            <option value="2">Console Only &mdash; stream panel console SMS to website /console</option>
                            <option value="0">OFF &mdash; do not mirror panel console SMS</option>
                          </select>
                        </div>
                      </div>
                    </div>
                    <details style="margin-top:6px;border:1px solid var(--border);border-radius:11px;padding:10px 14px;background:rgba(255,255,255,.02);">
                      <summary style="cursor:pointer;font-size:12.5px;font-weight:700;color:var(--text2);">Advanced &mdash; custom endpoints (optional)</summary>
                      <div class="grid-2" style="margin-top:12px;">
                        <div>
                          <div class="form-group"><label class="form-label">getnum URL</label><input class="form-input mono" name="getnum_url" placeholder="auto from Base URL &amp; Type"/></div>
                          <div class="form-group"><label class="form-label">getmsg / OTP URL</label><input class="form-input mono" name="getmsg_url" placeholder="auto from Base URL &amp; Type"/></div>
                        </div>
                        <div>
                          <div class="form-group"><label class="form-label">traffic / console URL</label><input class="form-input mono" name="traffic_url" placeholder="auto: {{base_url}}/console"/></div>
                          <div class="form-group"><label class="form-label">Poll interval override (sec, 0 = global default)</label><input class="form-input mono" type="number" min="0" max="300" name="poll_interval" value="0"/></div>
                        </div>
                      </div>
                    </details>
                    <div style="margin-top:14px;">
                      <button type="submit" class="btn btn-primary" style="width:100%;">Add panel</button>
                    </div>
                  </form>
                </div>""" + r"""
                <script>
                (function(){
                  var GUIDE = {
                    "Manual Panel": {
                      tagline: "Local number stock uploaded manually (no API)",
                      needs: [],
                      tip: "Use Dashboard -> Numbers & Stock to upload numbers for this panel."
                    },
                    "VoltX Panel": {
                      tagline: "VoltX-style JSON API (mauthapi header)",
                      needs: [["Base URL", "Panel root URL — e.g. https://api.2oo9.cloud/<id>/<name>/@public/api"], ["API key", "VoltX API key (sent as mauthapi header)"]],
                      tip: "POST /getnum {" + '"rid"' + "} · GET /success-otp · GET /console · GET /liveaccess."
                    },
                    "VoltX SMS API": {
                      tagline: "VoltX public SMS API (@public/api routes, mauthapi header)",
                      needs: [["Base URL", "Provider API root — e.g. https://api.2oo9.cloud/<id>/<name>"], ["API key", "Stored server-side and sent as the mauthapi request header"]],
                      tip: "POST /@public/api/getnum (rid=...) · GET /@public/api/success-otp · /console · /liveaccess."
                    },
                    "FastX Panel": {
                      tagline: "FastX API (X-API-Key header)",
                      needs: [["Base URL", "e.g. https://api.fastx-otp.com"], ["API key", "FastX panel API key (X-API-Key header)"]],
                      tip: "POST /api/getnum · GET /api/success-otp-info · GET /api/live-console (X/ stripped automatically)."
                    },
                    "Stex Panel": {
                      tagline: "Stex API (VoltX-compatible, mauthapi header)",
                      needs: [["Base URL", "e.g. https://api.2oo9.cloud/<token>/@public/api"], ["API key", "Stex panel API key"]],
                      tip: "POST /getnum {" + '"rid"' + "} · GET /success-otp · GET /console."
                    },
                    "API Panel": {
                      tagline: "Generic JSON / AX / Custom API (Base/API URL + Key)",
                      needs: [["API URL", "Base API root (e.g. https://axnumberserver.shop/number/api) or SMS endpoint"], ["API Token / Key", "Sent automatically as ?api_key= / ?token= / X-API-Key"]],
                      tip: "Auto-discovers /console, /liveaccess, and /getnumber or uses your custom URL."
                    },
                    "Auto Captcha Panel": {
                      tagline: "Login + math captcha solver + HTML table scrape",
                      needs: [["Login URL", "e.g. https://panel.com/login.php"], ["CDR / message page URL", "Page containing SMS table after login"]],
                      tip: "Adjust column names/indices in Configure -> Advanced if needed."
                    },
                    "Nexa Panel": {
                      tagline: "Nexa global listener (api/v1/sms/latest + console/logs)",
                      needs: [["Nexa API key", "X-API-Key from Nexa dashboard"]],
                      tip: "POST /api/v1/numbers/get · GET /api/v1/sms/latest · GET /api/v1/console/logs?limit=20."
                    },
                    "SL Virtual Number": {
                      tagline: "SL Virtual Number developer API (X-API-KEY header)",
                      needs: [["Base URL", "https://slvirtualnumber.com"], ["API key", "SLVN developer key (X-API-KEY header)"]],
                      tip: "POST /api/v1/developer/rent · /otp-monitor?limit=100 · /live-console?limit=50 · /available-services."
                    }
                  };
                  var sel = document.getElementById('panelType');
                  var conSel = document.getElementById('panelConsoleMode');
                  var box = document.getElementById('typeGuide');
                  function sync(){
                    var t = sel.value;
                    var cap = (t === 'Auto Captcha Panel');
                    var nex = (t === 'Nexa Panel');
                    var api = (t === 'API Panel');
                    var slvn = (t === 'SL Virtual Number');
                    var man = (t === 'Manual Panel');
                    var conOnly = conSel && conSel.value === '2';
                    document.querySelectorAll('[data-for="api"]').forEach(function(e){ e.style.display = (cap||nex||api||man) ? 'none' : 'block'; });
                    document.querySelectorAll('[data-for="console"]').forEach(function(e){ e.style.display = (man||cap) ? 'none' : 'block'; });
                    document.querySelectorAll('[data-for="captcha"]').forEach(function(e){ e.style.display = cap ? 'block' : 'none'; });
                    document.querySelectorAll('[data-for="nexa"]').forEach(function(e){ e.style.display = nex ? 'block' : 'none'; });
                    document.querySelectorAll('[data-for="apipanel"]').forEach(function(e){ e.style.display = api ? 'block' : 'none'; });
                    document.querySelectorAll('[data-for="slvn"]').forEach(function(e){ e.style.display = slvn ? 'block' : 'none'; });
                    document.querySelectorAll('[data-req]').forEach(function(inp){
                      var need = inp.dataset.req;
                      var active = (need==='api' && !cap && !nex && !api && !man) || (need==='captcha' && cap) || (need==='nexa' && nex) || (need==='apipanel' && api);
                      if(conOnly && inp.name === 'api_key' && (t==='VoltX Panel'||t==='VoltX SMS API'||t==='FastX Panel'||t==='Stex Panel')){ active = false; }
                      inp.required = !!active;
                    });
                    var g = GUIDE[t] || {};
                    var needs = (g.needs || []).map(function(n){ return '<b>'+n[0]+'</b> &mdash; '+n[1]; }).join('<br>');
                    box.innerHTML = '<b style="color:var(--accent);">'+t+'</b> &middot; '+(g.tagline||'')
                      + (needs ? '<div style="margin-top:6px;color:var(--text2);">Required:<br>'+needs+'</div>' : '<div style="margin-top:6px;color:var(--text2);">No API credentials required.</div>')
                      + (g.tip ? '<div style="margin-top:6px;color:var(--muted);">Tip: '+g.tip+'</div>' : '');
                  }
                  sel.addEventListener('change', sync);
                  if(conSel) conSel.addEventListener('change', sync);
                  sync();
                })();
                </script>"""
                return 200, {"Content-Type": "text/html; charset=utf-8"}, _admin_shell(user, s, "Panel Management", "VoltX, FastX, Stex, API, Auto Captcha, Nexa & SL Virtual Number.", "/admin/panels", content)

            if path.startswith("/admin/panels/"):
                pid = _safe_int(path.rsplit("/", 1)[-1], 0)
                p = conn.execute("SELECT * FROM panels WHERE id=?", (pid,)).fetchone()
                if not p:
                    return 302, {"Location": "/admin/panels?err=Panel+not+found"}, ""
                cur_type = canonical_panel_type(p["type"])
                cur_con = int(p["console_feed"] if p["console_feed"] is not None else 1)
                svcs = conn.execute("SELECT * FROM panel_services WHERE panel_id=? ORDER BY service_name, country_name", (pid,)).fetchall()
                svc_rows = "".join(
                    f"<tr><td><strong>{esc(sv['service_name'])}</strong></td><td>{esc(sv['country_name'])}</td><td class='mono'>{esc(sv['range_prefix'])}</td>"
                    f"<td><form method='POST' action='/admin/panels/{pid}'><input type='hidden' name='action' value='delete_service_row'/><input type='hidden' name='service_row_id' value='{sv['id']}'/><button class='btn btn-sm btn-danger'>Remove</button></form></td></tr>"
                    for sv in svcs
                ) or "<tr><td colspan='4' style='color:var(--muted);'>No service/country/range configured yet. Click Sync ranges above or add manually below.</td></tr>"

                type_opts_cfg = "".join(
                    f'<option value="{esc(val)}" {"selected" if val==cur_type else ""}>{esc(lbl)}</option>'
                    for val, lbl in PANEL_TYPES
                )
                has_cred = bool(p["base_url"] or p["api_url"] or p["login_url"] or p["nexa_key"] or cur_type == "Manual Panel")
                has_svc = len(svcs) > 0
                has_test_pass = (int(p["total_fetched"] or 0) > 0) or (not p["last_error"] and bool(p["last_poll_at"]))
                is_on = (p["status"] == "on")
                steps_done = sum([1 if has_cred else 0, 1 if has_svc else 0, 1 if has_svc else 0, 1 if has_svc else 0, 1 if has_test_pass else 0, 1 if is_on else 0])
                pct_done = int(round((steps_done / 6.0) * 100))

                def _chk(label: str, done: bool) -> str:
                    b = "<span class='badge badge-ok'>DONE</span>" if done else "<span class='badge badge-warn'>PENDING</span>"
                    return f"<div style='display:flex;justify-content:space-between;align-items:center;padding:8px 12px;border-bottom:1px solid var(--border);'><span>{label}</span>{b}</div>"

                content = f"""
                {alerts}
                <div class="card">
                  <div class="card-header">
                    <div>
                      <div class="card-title">{esc(p['name'])} (#{pid})</div>
                      <div class="card-sub">{esc(cur_type)} &middot; <span class="mono">{esc(p['base_url'] or p['api_url'] or p['login_url'] or 'Local')}</span></div>
                    </div>
                    <div style="display:flex;gap:8px;flex-wrap:wrap;">
                      <form method="POST" action="/admin/panels/{pid}"><input type="hidden" name="action" value="test_conn"/><button class="btn btn-sm btn-success">Test Connection</button></form>
                      <form method="POST" action="/admin/panels/{pid}"><input type="hidden" name="action" value="test_getnum"/><button class="btn btn-sm">Get-Num Test</button></form>
                      <form method="POST" action="/admin/panels/{pid}"><input type="hidden" name="action" value="sync_ranges"/><button class="btn btn-sm btn-primary">Sync ranges</button></form>
                      <a href="/admin/feed" class="btn btn-sm">SMS Feed</a>
                      <a href="/admin/panels" class="btn btn-sm">&larr; Back</a>
                    </div>
                  </div>
                  <form method="POST" action="/admin/panels/{pid}">
                    <input type="hidden" name="action" value="save_panel"/>
                    <div class="grid-2">
                      <div>
                        <div class="form-group"><label class="form-label">Panel name</label><input class="form-input" name="name" value="{esc(p['name'])}" required maxlength="60"/></div>
                        <div class="form-group"><label class="form-label">Type</label><select class="form-select" name="type" id="cfgPanelType">{type_opts_cfg}</select></div>
                        <div class="form-group"><label class="form-label">Status</label><select class="form-select" name="status"><option value="on" {'selected' if p['status']=='on' else ''}>ON</option><option value="paused" {'selected' if p['status']!='on' else ''}>OFF</option></select></div>
                        <div class="form-group"><label class="form-label">Poll interval (sec, 0 = global default)</label><input class="form-input mono" type="number" min="0" max="300" name="poll_interval" value="{int(p['poll_interval'] or 0)}"/></div>
                        <div class="form-group"><label class="form-label">Panel console feed</label>
                          <select class="form-select" name="console_feed">
                            <option value="1" {'selected' if cur_con==1 else ''}>ON &mdash; OTP + panel console both (auto OTP dedupe)</option>
                            <option value="2" {'selected' if cur_con==2 else ''}>Console Only &mdash; stream panel console SMS to website /console</option>
                            <option value="0" {'selected' if cur_con==0 else ''}>OFF &mdash; do not mirror panel console SMS</option>
                          </select>
                        </div>
                      </div>
                      <div>
                        <div data-cfg="api">
                          <div class="form-group"><label class="form-label">Base URL</label><input class="form-input mono" name="base_url" value="{esc(p['base_url'])}"/></div>
                          <div class="form-group"><label class="form-label">API key / token</label><input class="form-input mono" type="password" autocomplete="new-password" name="api_key" value="" placeholder="{'Saved key is hidden; leave blank to retain' if p['api_key'] else 'Enter API key'}"/></div>
                          <div class="form-group"><label class="form-label">Live Access URL <span class="card-sub">(auto range sync)</span></label><input class="form-input mono" name="liveaccess_url" value="{esc(p['liveaccess_url'])}" placeholder="blank = {{base_url}}/liveaccess"/></div>
                        </div>
                        <div data-cfg="captcha" style="display:none;">
                          <div class="form-group"><label class="form-label">Login URL</label><input class="form-input mono" name="login_url" value="{esc(p['login_url'])}"/></div>
                          <div class="form-group"><label class="form-label">CDR / message page URL</label><input class="form-input mono" name="msg_link" value="{esc(p['msg_link'])}"/></div>
                          <div class="grid-2">
                            <div class="form-group"><label class="form-label">Username</label><input class="form-input" name="username" value="{esc(p['username'])}"/></div>
                            <div class="form-group"><label class="form-label">Password</label><input class="form-input" type="password" name="password" value="" placeholder="{'Saved password hidden; leave blank to retain' if p['password'] else 'password'}"/></div>
                          </div>
                        </div>
                        <div data-cfg="nexa" style="display:none;">
                          <div class="form-group"><label class="form-label">Nexa API key</label><input class="form-input mono" type="password" name="nexa_key" value="" placeholder="{'Saved key hidden; leave blank to retain' if p['nexa_key'] else 'X-API-Key'}"/></div>
                        </div>
                        <div data-cfg="slvn" style="display:none;">
                          <div class="form-group"><label class="form-label">Default batch tag <span class="card-sub">(optional)</span></label><input class="form-input mono" name="slvn_tag" value="{esc(p['slvn_tag'])}" placeholder="SLVN-ETH-3"/></div>
                          <div class="form-group"><label class="form-label">Default service <span class="card-sub">(optional)</span></label><input class="form-input" name="slvn_service" value="{esc(p['slvn_service'])}" placeholder="Facebook"/></div>
                          <div class="form-group"><label class="form-label">Default country <span class="card-sub">(optional)</span></label><input class="form-input" name="slvn_country" value="{esc(p['slvn_country'])}" placeholder="Ethiopia or ET"/></div>
                        </div>
                        <div data-cfg="apipanel" style="display:none;">
                          <div class="form-group"><label class="form-label">API URL</label><input class="form-input mono" name="api_url" value="{esc(p['api_url'])}" placeholder="https://site.com/api/getSms?token={{token}}"/></div>
                          <div class="form-group"><label class="form-label">API Token / Key</label><input class="form-input mono" type="password" name="token" value="" placeholder="{'Saved token hidden; leave blank to retain' if p['token'] else 'optional'}"/></div>
                          <div class="form-group"><label class="form-label">Full API URL</label><input class="form-input mono" name="full_api_url" value="{esc(p['full_api_url'])}"/></div>
                        </div>
                      </div>
                    </div>
                    <details style="margin-top:6px;border:1px solid var(--border);border-radius:11px;padding:10px 14px;background:rgba(255,255,255,.02);">
                      <summary style="cursor:pointer;font-size:12.5px;font-weight:700;color:var(--text2);">Advanced &mdash; endpoints, table columns, per-panel overrides</summary>
                      <div class="grid-2" style="margin-top:12px;">
                        <div>
                          <div class="form-group"><label class="form-label">getnum URL</label><input class="form-input mono" name="getnum_url" value="{esc(p['getnum_url'])}" placeholder="auto from type"/></div>
                          <div class="form-group"><label class="form-label">getmsg URL</label><input class="form-input mono" name="getmsg_url" value="{esc(p['getmsg_url'])}" placeholder="auto from type"/></div>
                          <div class="form-group"><label class="form-label">traffic URL</label><input class="form-input mono" name="traffic_url" value="{esc(p['traffic_url'])}" placeholder="auto from type"/></div>
                          <div class="form-group"><label class="form-label">Records Limit</label><input class="form-input mono" type="number" name="records" value="{int(p['records'] or 50)}"/></div>
                        </div>
                        <div>
                          <div class="form-group"><label class="form-label">Number column name</label><input class="form-input" name="num_col_name" value="{esc(p['num_col_name'])}"/></div>
                          <div class="form-group"><label class="form-label">Number column index</label><input class="form-input mono" type="number" name="num_col_idx" value="{int(p['num_col_idx'] or 0)}"/></div>
                          <div class="form-group"><label class="form-label">Message column name</label><input class="form-input" name="msg_col_name" value="{esc(p['msg_col_name'])}"/></div>
                          <div class="form-group"><label class="form-label">Message column index</label><input class="form-input mono" type="number" name="msg_col_idx" value="{int(p['msg_col_idx'] or 1)}"/></div>
                        </div>
                      </div>
                    </details>
                    <div style="margin-top:14px;display:flex;gap:8px;">
                      <button type="submit" class="btn btn-primary">Save changes</button>
                      <a href="/admin/panels" class="btn">Cancel</a>
                    </div>
                  </form>
                </div>

                <div class="card">
                  <div class="card-header">
                    <div><div class="card-title">Setup checklist</div><div class="card-sub">{steps_done}/6 steps done &middot; {pct_done}%</div></div>
                    <div style="min-width:160px;height:8px;border-radius:99px;background:rgba(255,255,255,.08);overflow:hidden;">
                      <div style="height:100%;width:{pct_done}%;background:linear-gradient(90deg,var(--accent),#22c55e);"></div>
                    </div>
                  </div>
                  <div style="border:1px solid var(--border);border-radius:12px;overflow:hidden;">
                    {_chk("1. Credential / Base URL set", has_cred)}
                    {_chk("2. Services configured", has_svc)}
                    {_chk("3. Countries configured", has_svc)}
                    {_chk("4. Ranges configured", has_svc)}
                    {_chk("5. Poll / Test passing", has_test_pass)}
                    {_chk("6. Panel ON + pull worker", is_on)}
                  </div>
                </div>

                <div class="card">
                  <div class="card-title" style="margin-bottom:10px;">Service &rarr; Country &rarr; Range Tree ({len(svcs)})</div>
                  <form method="POST" action="/admin/panels/{pid}" style="margin-bottom:14px;">
                    <input type="hidden" name="action" value="add_service"/>
                    <div class="form-grid">
                      <div class="form-group"><label class="form-label">Service</label><input class="form-input" name="service" placeholder="WhatsApp" required/></div>
                      <div class="form-group"><label class="form-label">Country</label><input class="form-input" name="country" placeholder="Bangladesh" required/></div>
                      <div class="form-group"><label class="form-label">Range Prefix / Tag</label><input class="form-input mono" name="range" placeholder="+88017 or SLVN-ETH-3" required/></div>
                    </div>
                    <button type="submit" class="btn btn-primary">+ Add service / range</button>
                  </form>
                  <div class="table-wrap"><table><thead><tr><th>Service</th><th>Country</th><th>Range</th><th>Action</th></tr></thead><tbody>{svc_rows}</tbody></table></div>
                </div>""" + r"""
                <script>
                (function(){
                  var sel = document.getElementById('cfgPanelType');
                  function syncCfg(){
                    var t = sel.value;
                    var cap = (t==='Auto Captcha Panel'), nex = (t==='Nexa Panel'), api = (t==='API Panel'), slvn = (t==='SL Virtual Number'), man = (t==='Manual Panel');
                    document.querySelectorAll('[data-cfg="api"]').forEach(function(e){ e.style.display = (cap||nex||api||man) ? 'none' : 'block'; });
                    document.querySelectorAll('[data-cfg="captcha"]').forEach(function(e){ e.style.display = cap ? 'block' : 'none'; });
                    document.querySelectorAll('[data-cfg="nexa"]').forEach(function(e){ e.style.display = nex ? 'block' : 'none'; });
                    document.querySelectorAll('[data-cfg="slvn"]').forEach(function(e){ e.style.display = slvn ? 'block' : 'none'; });
                    document.querySelectorAll('[data-cfg="apipanel"]').forEach(function(e){ e.style.display = api ? 'block' : 'none'; });
                  }
                  sel.addEventListener('change', syncCfg);
                  syncCfg();
                })();
                </script>"""
                return 200, {"Content-Type": "text/html; charset=utf-8"}, _admin_shell(user, s, f"Configure {p['name']}", "Panel settings & service tree", "/admin/panels", content)

            if path == "/admin/api":
                users_api = conn.execute("SELECT id, username, email, api_enabled, api_key FROM users ORDER BY id DESC").fetchall()
                dev_files = conn.execute("SELECT * FROM dev_files ORDER BY id DESC").fetchall()
                u_trs = "".join(
                    f"<tr><td>{esc(u['username'])} ({esc(u['email'])})</td><td><span class='badge {'badge-ok' if int(u['api_enabled'])==1 else 'badge-warn'}'>{'ON' if int(u['api_enabled'])==1 else 'OFF'}</span></td>"
                    f"<td class='mono' style='font-size:11.5px;'>{esc(u['api_key'])}</td>"
                    f"<td><div style='display:flex;gap:6px;'>"
                    f"<form method='POST' action='/admin/api'><input type='hidden' name='action' value='toggle_user_api'/><input type='hidden' name='user_id' value='{u['id']}'/><button class='btn btn-sm'>{'Turn off' if int(u['api_enabled'])==1 else 'Turn on'}</button></form>"
                    f"<form method='POST' action='/admin/api'><input type='hidden' name='action' value='rotate_user_key'/><input type='hidden' name='user_id' value='{u['id']}'/><button class='btn btn-sm btn-warn'>Rotate key</button></form>"
                    f"</div></td></tr>"
                    for u in users_api
                )
                f_trs = "".join(
                    f"<tr><td><strong>{esc(f['title'])}</strong></td><td class='mono'>{esc(f['filename'])}</td><td>{esc(f['description'])}</td>"
                    f"<td><form method='POST' action='/admin/api'><input type='hidden' name='action' value='delete_dev_file'/><input type='hidden' name='file_id' value='{f['id']}'/><button class='btn btn-sm btn-danger'>Delete</button></form></td></tr>"
                    for f in dev_files
                ) or "<tr><td colspan='4' style='color:var(--muted);'>No files uploaded yet.</td></tr>"
                content = f"""
                {alerts}
                <div class="card">
                  <div class="card-title" style="margin-bottom:10px;">API Contact &amp; Disabled Message</div>
                  <form method="POST" action="/admin/api">
                    <input type="hidden" name="action" value="save_api_contact"/>
                    <div class="form-grid">
                      <div class="form-group"><label class="form-label">Disabled API access message</label><input class="form-input" name="api_disabled_msg" value="{esc(s.get('api_disabled_msg'))}"/></div>
                      <div class="form-group"><label class="form-label">Telegram admin contact</label><input class="form-input" name="api_support_contact" value="{esc(s.get('api_support_contact'))}"/></div>
                    </div>
                    <button type="submit" class="btn btn-primary">Save contact</button>
                  </form>
                </div>
                <div class="card"><div class="card-title" style="margin-bottom:10px;">User API access</div><div class="table-wrap"><table><thead><tr><th>User</th><th>Status</th><th>Key</th><th>Action</th></tr></thead><tbody>{u_trs}</tbody></table></div></div>
                <div class="card">
                  <div class="card-title" style="margin-bottom:10px;">Console API page files (/dev)</div>
                  <form method="POST" action="/admin/api" style="margin-bottom:14px;">
                    <input type="hidden" name="action" value="add_dev_file"/>
                    <div class="form-grid">
                      <div class="form-group"><label class="form-label">Title</label><input class="form-input" name="title" required/></div>
                      <div class="form-group"><label class="form-label">Filename</label><input class="form-input" name="filename" value="telegram_bot.py" required/></div>
                      <div class="form-group"><label class="form-label">Description</label><input class="form-input" name="description"/></div>
                    </div>
                    <div class="form-group"><label class="form-label">File Content</label><textarea class="form-textarea mono" name="content" rows="4" required></textarea></div>
                    <button type="submit" class="btn btn-primary">Add file for users</button>
                  </form>
                  <div class="table-wrap"><table><thead><tr><th>Title</th><th>Filename</th><th>Description</th><th>Action</th></tr></thead><tbody>{f_trs}</tbody></table></div>
                </div>"""
                return 200, {"Content-Type": "text/html; charset=utf-8"}, _admin_shell(user, s, "API Management", "Manage user API access, ingest key, and developer files.", "/admin/api", content)

            if path == "/admin/test":
                panels = conn.execute("SELECT * FROM panels ORDER BY id DESC").fetchall()
                cards = "".join(
                    f"""<div class="card"><div class="card-header"><div><div class="card-title">{esc(p['name'])}</div><div class="card-sub">{esc(p['type'])} &middot; {esc(p['status']).upper()}</div></div>
                    <div style="display:flex;gap:8px;flex-wrap:wrap;">
                      <form method="POST" action="/admin/test"><input type="hidden" name="action" value="test_conn"/><input type="hidden" name="panel_id" value="{p['id']}"/><button class="btn btn-sm">Test Connection</button></form>
                      <form method="POST" action="/admin/test"><input type="hidden" name="action" value="test_pipeline"/><input type="hidden" name="panel_id" value="{p['id']}"/><button class="btn btn-sm">OTP Pipeline Test</button></form>
                      <form method="POST" action="/admin/test"><input type="hidden" name="action" value="test_getnum"/><input type="hidden" name="panel_id" value="{p['id']}"/><button class="btn btn-sm btn-primary">Get-Num Test</button></form>
                    </div></div></div>"""
                    for p in panels
                ) or '<div class="card">No panels configured yet. Add a panel in <a href="/admin/panels" style="color:var(--accent);">Panel Management</a>.</div>'
                return 200, {"Content-Type": "text/html; charset=utf-8"}, _admin_shell(user, s, "Test Lab", "Run connection, OTP pipeline, and Get-Num checks.", "/admin/test", alerts + cards)

            if path == "/admin/settings":
                crates = conn.execute("SELECT * FROM country_rates ORDER BY country_name").fetchall()
                cr_rows = "".join(
                    f"<tr><td>{esc(c['country_name'])}</td><td class='mono'>{esc(c['country_code'])}</td><td class='mono'>${float(c['reward_usdt']):.4f}</td>"
                    f"<td><form method='POST' action='/admin/settings'><input type='hidden' name='action' value='delete_country_rate'/><input type='hidden' name='country_rate_id' value='{c['id']}'/><button class='btn btn-sm btn-danger'>Remove</button></form></td></tr>"
                    for c in crates
                ) or "<tr><td colspan='4' style='color:var(--muted);'>No country-specific overrides yet.</td></tr>"

                content = f"""
                {alerts}
                <div class="card">
                  <div class="card-title" style="margin-bottom:12px;">Money, Limits &amp; Claim Routing</div>
                  <form method="POST" action="/admin/settings">
                    <input type="hidden" name="action" value="save_all"/>
                    <div class="form-grid">
                      <div class="form-group"><label class="form-label">OTP reward (USDT)</label><input class="form-input mono" name="otp_reward" value="{esc(s.get('otp_reward'))}"/></div>
                      <div class="form-group"><label class="form-label">Refer reward (USDT)</label><input class="form-input mono" name="refer_reward" value="{esc(s.get('refer_reward'))}"/></div>
                      <div class="form-group"><label class="form-label">Min withdrawal (USDT)</label><input class="form-input mono" name="min_withdraw" value="{esc(s.get('min_withdraw'))}"/></div>
                      <div class="form-group"><label class="form-label">Numbers per request</label><input class="form-input mono" name="num_req" value="{esc(s.get('num_req'))}"/></div>
                      <div class="form-group"><label class="form-label">Users per number</label><input class="form-input mono" name="num_share" value="{esc(s.get('num_share'))}"/></div>
                      <div class="form-group"><label class="form-label">Cooldown (seconds)</label><input class="form-input mono" name="cooldown" value="{esc(s.get('cooldown'))}"/></div>
                      <div class="form-group"><label class="form-label">Panel poll interval (s)</label><input class="form-input mono" name="pull_interval" value="{esc(s.get('pull_interval'))}"/></div>
                      <div class="form-group"><label class="form-label">Claim life (minutes)</label><input class="form-input mono" name="claim_timeout_min" value="{esc(s.get('claim_timeout_min'))}"/></div>
                      <div class="form-group"><label class="form-label">Traffic reset (hours)</label><input class="form-input mono" name="stats_reset_hours" value="{esc(s.get('stats_reset_hours'))}"/></div>
                    </div>
                    <label style="display:flex;align-items:center;gap:6px;font-size:13px;margin-bottom:12px;"><input type="checkbox" name="withdraw_on" value="1" {'checked' if s.get('withdraw_on')=='1' else ''}/> Withdrawals Enabled</label>
                    <button type="submit" class="btn btn-primary">Save all settings</button>
                  </form>
                </div>

                <div class="card">
                  <div class="card-title" style="margin-bottom:10px;">Country-wise OTP reward</div>
                  <form method="POST" action="/admin/settings" style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px;">
                    <input type="hidden" name="action" value="add_country_rate"/>
                    <input class="form-input" name="country_name" placeholder="Country name" style="flex:1;min-width:150px;" required/>
                    <input class="form-input mono" name="country_code" placeholder="ISO (BD)" style="width:90px;"/>
                    <input class="form-input mono" type="number" step="0.0001" name="reward_usdt" placeholder="0.0500" style="width:120px;" required/>
                    <button type="submit" class="btn btn-primary">Save country rate</button>
                  </form>
                  <div class="table-wrap"><table><thead><tr><th>Country</th><th>ISO</th><th>Reward</th><th>Action</th></tr></thead><tbody>{cr_rows}</tbody></table></div>
                </div>

                <div class="card">
                  <div class="card-title" style="color:var(--danger);margin-bottom:8px;">Danger zone &mdash; Reset all data</div>
                  <form method="POST" action="/admin/settings" style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;">
                    <input type="hidden" name="action" value="reset_all"/>
                    <input class="form-input mono" name="confirm_text" placeholder="Type RESET to confirm" style="width:200px;" required/>
                    <label style="display:flex;align-items:center;gap:6px;font-size:13px;"><input type="checkbox" name="keep_panels" value="1" checked/> Keep panels</label>
                    <button type="submit" class="btn btn-danger">Reset everything</button>
                  </form>
                </div>"""
                return 200, {"Content-Type": "text/html; charset=utf-8"}, _admin_shell(user, s, "Settings", "Rewards, limits, claim routing & country-wise rates.", "/admin/settings", content)

            if path == "/admin/errors":
                errs = conn.execute("SELECT * FROM error_logs ORDER BY id DESC LIMIT 100").fetchall()
                trs = "".join(
                    f"<tr><td class='mono'>#{e['id']}</td><td><span class='badge badge-bad'>{esc(e['source'])}</span></td><td>{esc(e['message'])}</td><td class='card-sub'>{esc(e['detail'])}</td><td class='mono'>{datetime.datetime.utcfromtimestamp(e['created_at']).strftime('%d %b %Y %H:%M:%S')}</td></tr>"
                    for e in errs
                ) or "<tr><td colspan='5' style='text-align:center;color:var(--muted);padding:20px;'>No recent errors.</td></tr>"
                content = f"""
                {alerts}
                <div class="card">
                  <div class="card-header"><div class="card-title">Recent errors</div><form method="POST" action="/admin/errors"><input type="hidden" name="action" value="clear_errors"/><button class="btn btn-sm btn-danger">Clear errors</button></form></div>
                  <div class="table-wrap"><table><thead><tr><th>#</th><th>Source</th><th>Message</th><th>Detail</th><th>Time</th></tr></thead><tbody>{trs}</tbody></table></div>
                </div>"""
                return 200, {"Content-Type": "text/html; charset=utf-8"}, _admin_shell(user, s, "Error Log", "System and panel polling errors.", "/admin/errors", content)

            if path == "/admin/backup":
                content = f"""
                {alerts}
                <div class="grid-2">
                  <div class="card">
                    <div class="card-title" style="margin-bottom:8px;">Download a full backup</div>
                    <p class="card-sub" style="margin-bottom:14px;">Export all settings, users, panels, claims, SMS feed, and withdrawals as JSON.</p>
                    <a href="/admin/backup/download" class="btn btn-primary">Download Backup JSON</a>
                  </div>
                  <div class="card">
                    <div class="card-title" style="margin-bottom:8px;">Restore a backup</div>
                    <p class="card-sub" style="margin-bottom:10px;">Upload a .json backup file or paste JSON below (Max {CONFIG.backup_max_upload_mb} MB)</p>
                    <form method="POST" action="/admin/backup" enctype="multipart/form-data">
                      <input type="hidden" name="action" value="restore_json"/>
                      <div class="form-group"><label class="form-label">Backup File (.json)</label><input class="form-input" type="file" name="backup_file" accept=".json,application/json"/></div>
                      <div class="form-group"><label class="form-label">Or Paste Backup JSON</label><textarea class="form-textarea mono" name="backup_json" rows="4" placeholder="Paste backup JSON here..."></textarea></div>
                      <button type="submit" class="btn btn-warn">Restore Backup</button>
                    </form>
                  </div>
                </div>"""
                return 200, {"Content-Type": "text/html; charset=utf-8"}, _admin_shell(user, s, "Backup & Import", "Export or restore platform state.", "/admin/backup", content)

        finally:
            conn.close()

    return 404, {"Content-Type": "text/plain"}, "Admin page not found"
