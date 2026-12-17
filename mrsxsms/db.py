import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from .config import CONFIG

_DB_LOCK = threading.RLock()
_SSE_LOCK = threading.Lock()
_SSE_VERSION = 1


def bump_sse_version() -> int:
    global _SSE_VERSION
    with _SSE_LOCK:
        _SSE_VERSION += 1
        return _SSE_VERSION


def get_sse_version() -> int:
    with _SSE_LOCK:
        return _SSE_VERSION


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(CONFIG.db_path, timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=15000")
    return conn


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    if not stored_hash or not password:
        return False
    parts = stored_hash.split("$")
    if len(parts) != 3 or parts[0] != "scrypt":
        return False
    try:
        salt = bytes.fromhex(parts[1])
        expected = bytes.fromhex(parts[2])
        dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
        return hmac.compare_digest(dk, expected)
    except Exception:
        return False


def make_ingest_key() -> str:
    return "ik_" + secrets.token_urlsafe(32)


def make_api_key() -> str:
    return "mrs_" + secrets.token_urlsafe(28)


def normalize_phone(num: str) -> str:
    cleaned = re.sub(r"[^\d+]", "", str(num or "").strip())
    if not cleaned:
        return ""
    if not cleaned.startswith("+"):
        cleaned = "+" + cleaned
    return cleaned


def extract_otp_from_text(text: str) -> str:
    if not text:
        return ""
    m = re.search(r"\b(\d{3}[-\s]?\d{3}|\d{4,8})\b", text)
    if m:
        return re.sub(r"[-\s]", "", m.group(1))
    return ""


def detect_platform_from_text(text: str, fallback: str = "Other") -> str:
    t = (text or "").lower()
    for kw, label in [
        ("whatsapp", "WhatsApp"),
        ("facebook", "Facebook"),
        ("fb-", "Facebook"),
        ("imo", "IMO"),
        ("telegram", "Telegram"),
        ("instagram", "Instagram"),
        ("tiktok", "TikTok"),
        ("google", "Google"),
        ("discord", "Discord"),
        ("snapchat", "Snapchat"),
        ("apple", "Apple"),
    ]:
        if kw in t:
            return label
    return fallback


DEFAULT_SETTINGS: Dict[str, str] = {
    "brand_name": "MRS X SMS",
    "brand_logo": "/assets/mrs-logo.svg",
    "popup_enabled": "1",
    "popup_title": "Welcome to MRS X SMS",
    "popup_message": "নতুন OTP পাওয়ার সাথে সাথে এখানে দেখা যাবে.",
    "popup_button": "Join Channel",
    "popup_link": "https://t.me/",
    "notice_enabled": "1",
    "notice_text": "প্যানেলে কাজ না করলে, একাউন্ট Delete করে দেওয়া হবে ✅",
    "notice_speed": "24",
    "owner_enabled": "1",
    "owner_link": "https://t.me/",
    "otp_reward": "0.1000",
    "refer_reward": "0.2000",
    "min_withdraw": "30.0000",
    "withdraw_on": "1",
    "withdraw_fee_per_usdt": "0.1500",
    "agent_min_withdraw": "1.0000",
    "agent_withdraw_fee_rate": "0.1500",
    "admin_whatsapp": "+8801000000000",
    "w_methods": "Binance UID",
    "support_link": "https://t.me/",
    "num_req": "1",
    "num_share": "1",
    "cooldown": "2",
    "pull_interval": "5",
    "claim_timeout_min": "20",
    "claim_keep_last": "0",
    "claim_hide_min": "0",
    "stats_reset_hours": "24",
    "api_disabled_msg": "API access is disabled. Contact the admin on Telegram to enable it.",
    "api_support_contact": "@admin",
}


def init_db() -> None:
    db_dir = os.path.dirname(os.path.abspath(CONFIG.db_path))
    if db_dir and not os.path.exists(db_dir):
        os.makedirs(db_dir, exist_ok=True)

    with _DB_LOCK:
        conn = get_conn()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL,
                    email TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'user',
                    status TEXT NOT NULL DEFAULT 'active',
                    agent_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
                    approval_mode TEXT NOT NULL DEFAULT 'direct',
                    balance REAL NOT NULL DEFAULT 0.0,
                    custom_sms_rate REAL,
                    agent_rate REAL NOT NULL DEFAULT 0.0100,
                    agent_quota INTEGER NOT NULL DEFAULT 50,
                    agent_code TEXT UNIQUE,
                    telegram_username TEXT NOT NULL DEFAULT '',
                    auto_accept INTEGER NOT NULL DEFAULT 0,
                    auto_accept_rate REAL NOT NULL DEFAULT 0.0045,
                    api_enabled INTEGER NOT NULL DEFAULT 0,
                    api_key TEXT UNIQUE,
                    withdraw_pin_hash TEXT,
                    last_range TEXT NOT NULL DEFAULT '',
                    created_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS country_rates (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    country_name TEXT NOT NULL UNIQUE,
                    country_code TEXT NOT NULL DEFAULT '',
                    reward_usdt REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS platforms (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS panels (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    type TEXT NOT NULL DEFAULT 'api',
                    status TEXT NOT NULL DEFAULT 'on',
                    console_feed INTEGER NOT NULL DEFAULT 1,
                    poll_interval INTEGER NOT NULL DEFAULT 5,
                    base_url TEXT NOT NULL DEFAULT '',
                    api_key TEXT NOT NULL DEFAULT '',
                    liveaccess_url TEXT NOT NULL DEFAULT '',
                    login_url TEXT NOT NULL DEFAULT '',
                    msg_link TEXT NOT NULL DEFAULT '',
                    username TEXT NOT NULL DEFAULT '',
                    password TEXT NOT NULL DEFAULT '',
                    nexa_key TEXT NOT NULL DEFAULT '',
                    slvn_tag TEXT NOT NULL DEFAULT '',
                    slvn_service TEXT NOT NULL DEFAULT '',
                    slvn_country TEXT NOT NULL DEFAULT '',
                    api_url TEXT NOT NULL DEFAULT '',
                    token TEXT NOT NULL DEFAULT '',
                    full_api_url TEXT NOT NULL DEFAULT '',
                    records INTEGER NOT NULL DEFAULT 50,
                    getnum_url TEXT NOT NULL DEFAULT '',
                    getmsg_url TEXT NOT NULL DEFAULT '',
                    traffic_url TEXT NOT NULL DEFAULT '',
                    num_col_name TEXT NOT NULL DEFAULT 'number',
                    num_col_idx INTEGER NOT NULL DEFAULT 0,
                    msg_col_name TEXT NOT NULL DEFAULT 'sms',
                    msg_col_idx INTEGER NOT NULL DEFAULT 1,
                    last_poll_at INTEGER NOT NULL DEFAULT 0,
                    last_poll_duration REAL NOT NULL DEFAULT 0.0,
                    last_records_count INTEGER NOT NULL DEFAULT 0,
                    total_fetched INTEGER NOT NULL DEFAULT 0,
                    total_new INTEGER NOT NULL DEFAULT 0,
                    total_dup INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT NOT NULL DEFAULT '',
                    created_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS panel_services (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    panel_id INTEGER NOT NULL REFERENCES panels(id) ON DELETE CASCADE,
                    service_name TEXT NOT NULL,
                    country_name TEXT NOT NULL,
                    country_iso TEXT NOT NULL DEFAULT '',
                    range_prefix TEXT NOT NULL,
                    created_at INTEGER NOT NULL,
                    UNIQUE(panel_id, service_name, country_name, range_prefix)
                );

                CREATE TABLE IF NOT EXISTS numbers_inventory (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    panel_id INTEGER REFERENCES panels(id) ON DELETE CASCADE,
                    platform TEXT NOT NULL,
                    country TEXT NOT NULL DEFAULT '',
                    country_iso TEXT NOT NULL DEFAULT '',
                    range_prefix TEXT NOT NULL,
                    phone_number TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'available',
                    created_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS claims (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    agent_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
                    panel_id INTEGER REFERENCES panels(id) ON DELETE SET NULL,
                    platform TEXT NOT NULL DEFAULT 'SMS',
                    country TEXT NOT NULL DEFAULT '',
                    country_iso TEXT NOT NULL DEFAULT '',
                    range_prefix TEXT NOT NULL DEFAULT '',
                    phone_number TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    otp_code TEXT NOT NULL DEFAULT '',
                    sms_text TEXT NOT NULL DEFAULT '',
                    user_payout REAL NOT NULL DEFAULT 0.0,
                    agent_commission REAL NOT NULL DEFAULT 0.0,
                    expires_at INTEGER NOT NULL,
                    created_at INTEGER NOT NULL,
                    completed_at INTEGER
                );

                CREATE TABLE IF NOT EXISTS sms_feed (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    panel_id INTEGER REFERENCES panels(id) ON DELETE SET NULL,
                    claim_id INTEGER REFERENCES claims(id) ON DELETE SET NULL,
                    matched_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
                    platform TEXT NOT NULL DEFAULT 'Other',
                    country TEXT NOT NULL DEFAULT '',
                    country_iso TEXT NOT NULL DEFAULT '',
                    range_prefix TEXT NOT NULL DEFAULT '',
                    phone_number TEXT NOT NULL,
                    otp_code TEXT NOT NULL DEFAULT '',
                    sms_text TEXT NOT NULL DEFAULT '',
                    message_id TEXT UNIQUE,
                    source TEXT NOT NULL DEFAULT 'manual',
                    created_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS withdrawals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    account_type TEXT NOT NULL DEFAULT 'user',
                    method TEXT NOT NULL DEFAULT 'Binance UID',
                    address TEXT NOT NULL,
                    amount REAL NOT NULL,
                    fee_amount REAL NOT NULL DEFAULT 0.0,
                    payout_amount REAL NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at INTEGER NOT NULL,
                    processed_at INTEGER
                );

                CREATE TABLE IF NOT EXISTS commission_ledger (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    agent_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    claim_id INTEGER REFERENCES claims(id) ON DELETE SET NULL,
                    entry_type TEXT NOT NULL DEFAULT 'commission',
                    amount REAL NOT NULL,
                    detail TEXT NOT NULL DEFAULT '',
                    created_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS dev_files (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL,
                    created_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS error_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT NOT NULL,
                    message TEXT NOT NULL,
                    detail TEXT NOT NULL DEFAULT '',
                    created_at INTEGER NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_claims_user ON claims(user_id, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_claims_phone_status ON claims(phone_number, status);
                CREATE INDEX IF NOT EXISTS idx_sms_feed_created ON sms_feed(created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_inv_status ON numbers_inventory(status, platform, range_prefix);
                """
            )

            now = int(time.time())
            for k, v in DEFAULT_SETTINGS.items():
                conn.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (k, v))

            # Sync or initialize ingest_key
            existing_ingest = conn.execute("SELECT value FROM settings WHERE key='ingest_key'").fetchone()
            if CONFIG.ingest_key:
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES ('ingest_key', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (CONFIG.ingest_key,),
                )
            elif not existing_ingest or not existing_ingest["value"]:
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES ('ingest_key', ?) ON CONFLICT(key) DO NOTHING",
                    (make_ingest_key(),),
                )

            # Bootstrap Admin from environment variables if provided
            if CONFIG.admin_email and CONFIG.admin_password:
                existing_admin = conn.execute("SELECT id FROM users WHERE email = ?", (CONFIG.admin_email,)).fetchone()
                pw_hash = hash_password(CONFIG.admin_password)
                if existing_admin:
                    conn.execute(
                        "UPDATE users SET password_hash = ?, role = 'admin', status = 'active' WHERE id = ?",
                        (pw_hash, existing_admin["id"]),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO users (username, email, password_hash, role, status, api_enabled, api_key, created_at)
                        VALUES (?, ?, ?, 'admin', 'active', 1, ?, ?)
                        """,
                        ("Admin", CONFIG.admin_email, pw_hash, make_api_key(), now),
                    )

            # Seed initial platforms & sample panel stock only if DB has zero platforms
            plat_count = conn.execute("SELECT COUNT(*) FROM platforms").fetchone()[0]
            if plat_count == 0:
                for p_name in ["WhatsApp", "Facebook", "IMO", "Google", "Telegram"]:
                    conn.execute(
                        "INSERT OR IGNORE INTO platforms (name, status, created_at) VALUES (?, 'active', ?)",
                        (p_name, now),
                    )

            conn.commit()
        finally:
            conn.close()


def get_all_settings(conn: Optional[sqlite3.Connection] = None) -> Dict[str, str]:
    close_after = False
    if conn is None:
        conn = get_conn()
        close_after = True
    try:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
        out = dict(DEFAULT_SETTINGS)
        for r in rows:
            out[r["key"]] = r["value"]
        return out
    finally:
        if close_after:
            conn.close()


def get_setting(key: str, default: str = "", conn: Optional[sqlite3.Connection] = None) -> str:
    close_after = False
    if conn is None:
        conn = get_conn()
        close_after = True
    try:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        if row is not None:
            return row["value"]
        return DEFAULT_SETTINGS.get(key, default)
    finally:
        if close_after:
            conn.close()


def set_setting(key: str, value: str, conn: Optional[sqlite3.Connection] = None) -> None:
    close_after = False
    if conn is None:
        conn = get_conn()
        close_after = True
    try:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )
        if close_after:
            conn.commit()
    finally:
        if close_after:
            conn.close()


def log_error(source: str, message: str, detail: str = "") -> None:
    try:
        with _DB_LOCK:
            conn = get_conn()
            try:
                conn.execute(
                    "INSERT INTO error_logs (source, message, detail, created_at) VALUES (?, ?, ?, ?)",
                    (source[:80], message[:500], detail[:2000], int(time.time())),
                )
                conn.commit()
            finally:
                conn.close()
    except Exception:
        pass


def expire_stale_claims(conn: sqlite3.Connection) -> int:
    now = int(time.time())
    cur = conn.execute(
        "UPDATE claims SET status = 'failed' WHERE status = 'pending' AND expires_at <= ?",
        (now,),
    )
    return cur.rowcount or 0


def effective_user_rate(conn: sqlite3.Connection, user_row: sqlite3.Row, country: str = "") -> float:
    if user_row["custom_sms_rate"] is not None:
        return max(0.0, float(user_row["custom_sms_rate"]))
    if country:
        cr = conn.execute(
            "SELECT reward_usdt FROM country_rates WHERE LOWER(country_name) = LOWER(?)",
            (country.strip(),),
        ).fetchone()
        if cr is not None:
            return max(0.0, float(cr["reward_usdt"]))
    return max(0.0, float(get_setting("otp_reward", "0.1000", conn)))


def record_sms_and_match(
    conn: sqlite3.Connection,
    phone_number: str,
    otp_code: str = "",
    platform: str = "",
    sms_text: str = "",
    country: str = "",
    country_iso: str = "",
    message_id: Optional[str] = None,
    source: str = "manual",
    panel_id: Optional[int] = None,
) -> Dict[str, Any]:
    now = int(time.time())
    norm_num = normalize_phone(phone_number)
    if not norm_num:
        return {"ok": False, "duplicate": False, "matched": False, "error": "Invalid phone number"}

    if message_id:
        dup = conn.execute("SELECT id FROM sms_feed WHERE message_id = ?", (message_id,)).fetchone()
        if dup:
            return {"ok": True, "duplicate": True, "matched": False, "feed_id": dup["id"]}

    otp = otp_code.strip() or extract_otp_from_text(sms_text)
    plat = platform.strip() or detect_platform_from_text(sms_text, "Other")
    body = sms_text.strip() or (f"Your {plat} verification code is {otp}" if otp else f"{plat} notification")

    expire_stale_claims(conn)

    # Find oldest active pending claim matching phone number (or suffix match without +)
    digits = re.sub(r"\D", "", norm_num)
    claim = conn.execute(
        """
        SELECT * FROM claims
        WHERE status = 'pending' AND (phone_number = ? OR REPLACE(phone_number, '+', '') = ?)
        ORDER BY created_at ASC LIMIT 1
        """,
        (norm_num, digits),
    ).fetchone()

    matched_user_id = None
    claim_id = None
    user_payout = 0.0
    agent_commission = 0.0

    if claim:
        claim_id = claim["id"]
        matched_user_id = claim["user_id"]
        user_row = conn.execute("SELECT * FROM users WHERE id = ?", (matched_user_id,)).fetchone()
        claim_country = country or claim["country"]
        claim_plat = plat if plat != "Other" else claim["platform"]
        plat = claim_plat
        country = claim_country
        country_iso = country_iso or claim["country_iso"]

        if user_row:
            user_payout = effective_user_rate(conn, user_row, claim_country)
            if user_row["agent_id"]:
                agent_row = conn.execute("SELECT * FROM users WHERE id = ?", (user_row["agent_id"],)).fetchone()
                if agent_row:
                    agent_rate = max(0.0, float(agent_row["agent_rate"]))
                    # Cap user payout at agent_rate if user is under an agent
                    if user_row["custom_sms_rate"] is None:
                        user_payout = min(user_payout, agent_rate)
                    agent_commission = max(0.0, round(agent_rate - user_payout, 6))

            conn.execute(
                "UPDATE users SET balance = ROUND(balance + ?, 6) WHERE id = ?",
                (user_payout, user_row["id"]),
            )
            if user_row["agent_id"] and agent_commission > 0:
                conn.execute(
                    "UPDATE users SET balance = ROUND(balance + ?, 6) WHERE id = ?",
                    (agent_commission, user_row["agent_id"]),
                )
                conn.execute(
                    """
                    INSERT INTO commission_ledger (agent_id, claim_id, entry_type, amount, detail, created_at)
                    VALUES (?, ?, 'commission', ?, ?, ?)
                    """,
                    (
                        user_row["agent_id"],
                        claim_id,
                        agent_commission,
                        f"OTP #{claim_id} · rate ${float(agent_row['agent_rate']):.4f} − user ${user_payout:.4f}",
                        now,
                    ),
                )

        conn.execute(
            """
            UPDATE claims
            SET status = 'success', otp_code = ?, sms_text = ?, platform = ?,
                user_payout = ?, agent_commission = ?, completed_at = ?
            WHERE id = ?
            """,
            (otp, body, plat, user_payout, agent_commission, now, claim_id),
        )

    range_prefix = claim["range_prefix"] if claim else (norm_num[:7] if len(norm_num) >= 7 else norm_num)
    cur = conn.execute(
        """
        INSERT INTO sms_feed
        (panel_id, claim_id, matched_user_id, platform, country, country_iso, range_prefix,
         phone_number, otp_code, sms_text, message_id, source, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (panel_id, claim_id, matched_user_id, plat, country, country_iso, range_prefix,
         norm_num, otp, body, message_id, source, now),
    )
    bump_sse_version()
    return {
        "ok": True,
        "duplicate": False,
        "matched": bool(claim_id),
        "claim_id": claim_id,
        "feed_id": cur.lastrowid,
        "otp": otp,
        "platform": plat,
        "user_payout": user_payout,
        "agent_commission": agent_commission,
    }


def has_any_admin(conn: Optional[sqlite3.Connection] = None) -> bool:
    close_after = False
    if conn is None:
        conn = get_conn()
        close_after = True
    try:
        row = conn.execute("SELECT 1 FROM users WHERE role = 'admin' LIMIT 1").fetchone()
        return row is not None
    finally:
        if close_after:
            conn.close()


def parse_backup_json(raw_bytes: bytes) -> Dict[str, Any]:
    return json.loads(raw_bytes.decode("utf-8"))
