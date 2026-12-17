import datetime
import time
import urllib.parse
from typing import Dict, Optional, Tuple

from .db import (
    _DB_LOCK,
    expire_stale_claims,
    get_all_settings,
    get_conn,
    hash_password,
    make_api_key,
    verify_password,
)
from .ui import esc, money, render_shell


AGENT_NAV = [
    ("Overview", [
        ("/agent", "&#9672;", "Dashboard", False),
        ("/agent/summary", "&#9636;", "30-Day Summary", False),
    ]),
    ("Management", [
        ("/agent/users", "&#9823;", "My Users", False),
        ("/agent/approvals", "&#10003;", "Approvals", False),
        ("/agent/auto-accept", "&#9889;", "Auto Accept", False),
    ]),
    ("Logs", [
        ("/agent/otp", "&#10003;", "Success OTP", False),
        ("/agent/pending", "&#9719;", "Pending Numbers", False),
        ("/agent/expired", "&#10005;", "Failed Numbers", False),
    ]),
    ("Finance", [
        ("/agent/withdraw", "&#8599;", "Withdraw Money", False),
        ("/agent/commission", "&equiv;", "Commission History", False),
    ]),
    ("Account", [
        ("/agent/profile", "&#9673;", "Profile", False),
        ("/logout", "&#9211;", "Log out", True),
    ]),
]


def _agent_shell(user, s: Dict[str, str], title: str, subtitle: str, active: str, content: str) -> str:
    sections = list(AGENT_NAV)
    if user["role"] == "admin":
        sections.insert(0, ("Admin", [("/admin", "&#9881;", "Admin Panel", False)]))
    return render_shell(
        title=title,
        subtitle=subtitle,
        brand_name="Agent Panel",
        brand_logo=s.get("brand_logo", "/assets/mrs-logo.svg"),
        panel_subtitle="Reseller account",
        accent="purple",
        nav_sections=sections,
        active_href=active,
        content_html=content,
        balance_usdt=float(user["balance"]),
        role_badge=user["username"],
        show_dev_cta=False,
    )


def handle_agent(user, path: str, method: str = "GET", form: Optional[Dict[str, str]] = None, query: Optional[Dict[str, list]] = None) -> Tuple[int, Dict[str, str], str]:
    query = query or {}
    msg = (query.get("msg") or [""])[0]
    err = (query.get("err") or [""])[0]

    with _DB_LOCK:
        conn = get_conn()
        try:
            s = get_all_settings(conn)
            expire_stale_claims(conn)
            conn.commit()
            user = conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
            aid = user["id"]
            agent_rate = float(user["agent_rate"])
            quota = int(user["agent_quota"])
            now = int(time.time())
            today_start = int(datetime.datetime.utcfromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
            yest_start = today_start - 86400

            # ── POST ACTIONS ────────────────────────────────────────────────
            if method == "POST" and form is not None:
                action = form.get("action") or ""
                if path == "/agent/users":
                    if action == "create_user":
                        uname = (form.get("username") or "").strip()[:60]
                        uemail = (form.get("email") or "").strip().lower()
                        upass = form.get("password") or ""
                        try:
                            urate = float(form.get("user_rate") or 0)
                        except ValueError:
                            urate = 0.0
                        used = conn.execute("SELECT COUNT(*) FROM users WHERE agent_id = ? AND status != 'rejected'", (aid,)).fetchone()[0]
                        if used >= quota:
                            err = "User quota reached."
                        elif not uname or not uemail or len(upass) < 4:
                            err = "Valid name, email, and password (4+ chars) required."
                        elif urate < 0 or urate > agent_rate + 1e-9:
                            err = f"User rate must be between $0.0000 and ${agent_rate:.4f}."
                        elif conn.execute("SELECT 1 FROM users WHERE LOWER(email)=?", (uemail,)).fetchone():
                            err = "Email already registered."
                        else:
                            conn.execute(
                                """
                                INSERT INTO users (username, email, password_hash, role, status, agent_id, approval_mode, custom_sms_rate, api_key, created_at)
                                VALUES (?, ?, ?, 'user', 'active', ?, 'manual', ?, ?, ?)
                                """,
                                (uname, uemail, hash_password(upass), aid, urate, make_api_key(), now),
                            )
                            conn.commit()
                            return 302, {"Location": "/agent/users?msg=" + urllib.parse.quote("User created.")}, ""

                    elif action == "save_rate":
                        uid = int(form.get("user_id") or 0)
                        try:
                            urate = float(form.get("user_rate") or 0)
                        except ValueError:
                            urate = 0.0
                        if urate < 0 or urate > agent_rate + 1e-9:
                            err = f"Rate cannot exceed your rate (${agent_rate:.4f})."
                        else:
                            conn.execute("UPDATE users SET custom_sms_rate = ? WHERE id = ? AND agent_id = ?", (urate, uid, aid))
                            conn.commit()
                            return 302, {"Location": "/agent/users?msg=" + urllib.parse.quote("User rate updated.")}, ""

                    elif action == "toggle_status":
                        uid = int(form.get("user_id") or 0)
                        row = conn.execute("SELECT status FROM users WHERE id = ? AND agent_id = ?", (uid, aid)).fetchone()
                        if row:
                            nxt = "suspended" if row["status"] == "active" else "active"
                            conn.execute("UPDATE users SET status = ? WHERE id = ?", (nxt, uid))
                            conn.commit()
                        return 302, {"Location": "/agent/users?msg=" + urllib.parse.quote("User status updated.")}, ""

                    elif action == "delete_user":
                        uid = int(form.get("user_id") or 0)
                        conn.execute("DELETE FROM users WHERE id = ? AND agent_id = ?", (uid, aid))
                        conn.commit()
                        return 302, {"Location": "/agent/users?msg=" + urllib.parse.quote("User deleted.")}, ""

                    elif action == "reset_password":
                        uid = int(form.get("user_id") or 0)
                        npw = form.get("new_password") or ""
                        if len(npw) < 4:
                            err = "Password must be at least 4 characters."
                        else:
                            conn.execute("UPDATE users SET password_hash = ? WHERE id = ? AND agent_id = ?", (hash_password(npw), uid, aid))
                            conn.commit()
                            return 302, {"Location": "/agent/users?msg=" + urllib.parse.quote("Password reset.")}, ""

                elif path == "/agent/approvals":
                    uid = int(form.get("user_id") or 0)
                    if action == "approve":
                        try:
                            urate = float(form.get("user_rate") or 0)
                        except ValueError:
                            urate = 0.0
                        if urate < 0 or urate > agent_rate + 1e-9:
                            err = f"Rate must be 0 to ${agent_rate:.4f}."
                        else:
                            conn.execute(
                                "UPDATE users SET status = 'active', custom_sms_rate = ? WHERE id = ? AND agent_id = ?",
                                (urate, uid, aid),
                            )
                            conn.commit()
                            return 302, {"Location": "/agent/approvals?msg=" + urllib.parse.quote("User approved.")}, ""
                    elif action == "reject":
                        conn.execute("UPDATE users SET status = 'rejected' WHERE id = ? AND agent_id = ?", (uid, aid))
                        conn.commit()
                        return 302, {"Location": "/agent/approvals?msg=" + urllib.parse.quote("Registration rejected.")}, ""

                elif path == "/agent/auto-accept":
                    if action == "save_rate":
                        try:
                            ar = float(form.get("auto_accept_rate") or 0)
                        except ValueError:
                            ar = 0.0
                        if ar < 0 or ar > agent_rate + 1e-9:
                            err = f"Auto-accept rate must be 0 to ${agent_rate:.4f}."
                        else:
                            conn.execute("UPDATE users SET auto_accept_rate = ? WHERE id = ?", (ar, aid))
                            conn.commit()
                            return 302, {"Location": "/agent/auto-accept?msg=" + urllib.parse.quote("Auto-accept rate saved.")}, ""
                    elif action == "toggle":
                        nxt = 0 if int(user["auto_accept"]) == 1 else 1
                        conn.execute("UPDATE users SET auto_accept = ? WHERE id = ?", (nxt, aid))
                        conn.commit()
                        return 302, {"Location": "/agent/auto-accept?msg=" + urllib.parse.quote("Auto-accept setting updated.")}, ""

                elif path == "/agent/withdraw":
                    min_aw = float(s.get("agent_min_withdraw", "1.00") or 1.0)
                    fee_r = float(s.get("agent_withdraw_fee_rate", "0.15") or 0.15)
                    try:
                        amt = float(form.get("amount") or 0)
                    except ValueError:
                        amt = 0.0
                    uid_addr = (form.get("binance_uid") or "").strip()
                    if amt < min_aw:
                        err = f"Minimum payout is ${min_aw:.2f}."
                    elif amt > float(user["balance"]) + 1e-9:
                        err = "Insufficient commission balance."
                    elif not uid_addr:
                        err = "Binance UID is required."
                    else:
                        fee_amt = round(amt * fee_r, 4)
                        payout_amt = max(0.0, round(amt - fee_amt, 4))
                        conn.execute("UPDATE users SET balance = ROUND(balance - ?, 6) WHERE id = ?", (amt, aid))
                        conn.execute(
                            """
                            INSERT INTO withdrawals (user_id, account_type, method, address, amount, fee_amount, payout_amount, status, created_at)
                            VALUES (?, 'agent', 'Binance UID', ?, ?, ?, ?, 'pending', ?)
                            """,
                            (aid, uid_addr, amt, fee_amt, payout_amt, now),
                        )
                        conn.execute(
                            "INSERT INTO commission_ledger (agent_id, entry_type, amount, detail, created_at) VALUES (?, 'payout', ?, ?, ?)",
                            (aid, -amt, f"Payout request to Binance UID {uid_addr}", now),
                        )
                        conn.commit()
                        return 302, {"Location": "/agent/withdraw?msg=" + urllib.parse.quote("Payout request submitted.")}, ""

                elif path == "/agent/profile":
                    if action == "edit_profile":
                        fn = (form.get("username") or "").strip()[:60]
                        tg = (form.get("telegram_username") or "").strip()[:60]
                        if fn:
                            conn.execute("UPDATE users SET username = ?, telegram_username = ? WHERE id = ?", (fn, tg, aid))
                            conn.commit()
                            return 302, {"Location": "/agent/profile?msg=" + urllib.parse.quote("Profile saved.")}, ""
                    elif action == "change_password":
                        cp = form.get("current_password") or ""
                        np = form.get("new_password") or ""
                        if not verify_password(cp, user["password_hash"]):
                            err = "Current password incorrect."
                        elif len(np) < 4:
                            err = "New password must be 4+ characters."
                        else:
                            conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(np), aid))
                            conn.commit()
                            return 302, {"Location": "/agent/profile?msg=" + urllib.parse.quote("Password changed.")}, ""

            # ── VIEW RENDERING ──────────────────────────────────────────────
            alerts = ""
            if msg:
                alerts += f'<div class="alert alert-ok">{esc(msg)}</div>'
            if err:
                alerts += f'<div class="alert alert-err">{esc(err)}</div>'

            used_users = conn.execute("SELECT COUNT(*) FROM users WHERE agent_id = ? AND status != 'rejected'", (aid,)).fetchone()[0]
            active_users = conn.execute("SELECT COUNT(*) FROM users WHERE agent_id = ? AND status = 'active'", (aid,)).fetchone()[0]

            if path == "/agent":
                otps_today = conn.execute("SELECT COUNT(*) FROM claims WHERE agent_id = ? AND status = 'success' AND completed_at >= ?", (aid, today_start)).fetchone()[0]
                otps_yest = conn.execute("SELECT COUNT(*) FROM claims WHERE agent_id = ? AND status = 'success' AND completed_at >= ? AND completed_at < ?", (aid, yest_start, today_start)).fetchone()[0]
                otps_total = conn.execute("SELECT COUNT(*) FROM claims WHERE agent_id = ? AND status = 'success'", (aid,)).fetchone()[0]
                comm_today = conn.execute("SELECT COALESCE(SUM(agent_commission),0) FROM claims WHERE agent_id = ? AND status = 'success' AND completed_at >= ?", (aid, today_start)).fetchone()[0]
                comm_yest = conn.execute("SELECT COALESCE(SUM(agent_commission),0) FROM claims WHERE agent_id = ? AND status = 'success' AND completed_at >= ? AND completed_at < ?", (aid, yest_start, today_start)).fetchone()[0]
                waiting_cnt = conn.execute("SELECT COUNT(*) FROM claims WHERE agent_id = ? AND status = 'pending'", (aid,)).fetchone()[0]
                expired_cnt = conn.execute("SELECT COUNT(*) FROM claims WHERE agent_id = ? AND status = 'failed'", (aid,)).fetchone()[0]

                # 7-day commission bars
                days_bars = []
                max_c = 0.0001
                day_vals = []
                for d_off in range(6, -1, -1):
                    d_ts = today_start - d_off * 86400
                    d_end = d_ts + 86400
                    val = float(conn.execute(
                        "SELECT COALESCE(SUM(agent_commission),0) FROM claims WHERE agent_id = ? AND status='success' AND completed_at>=? AND completed_at<?",
                        (aid, d_ts, d_end),
                    ).fetchone()[0])
                    if val > max_c:
                        max_c = val
                    lbl = datetime.datetime.utcfromtimestamp(d_ts).strftime("%d")
                    day_vals.append((lbl, val))
                for lbl, val in day_vals:
                    pct = max(6, int((val / max_c) * 100))
                    days_bars.append(
                        f'<div title="{lbl}: {money(val)}" style="flex:1;display:flex;flex-direction:column;align-items:center;gap:4px;height:100%;justify-content:flex-end;">'
                        f'<div style="width:100%;height:{pct}%;background:linear-gradient(180deg,var(--accent),rgba(var(--accent-rgb),.3));border-radius:5px 5px 0 0;"></div>'
                        f'<span class="mono" style="font-size:11px;color:var(--muted);">{lbl}</span></div>'
                    )

                utc_now = datetime.datetime.fromtimestamp(now, tz=datetime.timezone.utc)
                month_start = int(utc_now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp())
                all_agents = conn.execute("SELECT id FROM users WHERE role = 'agent' AND status = 'active'").fetchall()
                agent_scores = []
                for ag_row in all_agents:
                    ag_comm = float(conn.execute(
                        "SELECT COALESCE(SUM(agent_commission),0) FROM claims WHERE agent_id = ? AND status = 'success' AND completed_at >= ?",
                        (ag_row["id"], month_start),
                    ).fetchone()[0])
                    agent_scores.append((ag_row["id"], ag_comm))
                agent_scores.sort(key=lambda x: (-x[1], x[0]))
                my_rank = next((idx + 1 for idx, item in enumerate(agent_scores) if item[0] == aid), 1)
                total_agents = max(1, len(agent_scores))

                aa_banner = (
                    f'<div class="alert alert-ok" style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:10px;"><span>&#9889; Auto accept is <strong>ON</strong> at {money(user["auto_accept_rate"])} per SMS.</span><a href="/agent/auto-accept" class="btn btn-sm">Manage</a></div>'
                    if int(user["auto_accept"]) == 1
                    else '<div class="alert" style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:10px;"><span>Auto accept is OFF &middot; new sign-ups wait in Approvals.</span><a href="/agent/auto-accept" class="btn btn-sm">Manage</a></div>'
                )

                content = f"""
                {alerts}
                <div class="card">
                  <div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:14px;">
                    <div>
                      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:4px;">
                        <div class="scard-label">My commission balance</div>
                        <span class="badge badge-info">Rank #{my_rank} of {total_agents} this month</span>
                      </div>
                      <div class="scard-value mono" style="font-size:30px;">{money(user['balance'])} <span style="font-size:13px;color:var(--muted);">USDT</span></div>
                      <div class="card-sub">My rate {money(agent_rate)} per OTP &middot; {used_users}/{quota} users used &middot; {max(0, quota - used_users)} slot(s) remaining</div>
                    </div>
                    <div style="display:flex;gap:8px;flex-wrap:wrap;">
                      <a href="/agent/users" class="btn btn-primary">Create user</a>
                      <a href="/agent/withdraw" class="btn">Withdraw</a>
                    </div>
                  </div>
                </div>
                {aa_banner}
                <div class="stats-grid">
                  <div class="scard"><div class="scard-label">My users</div><div class="scard-value">{used_users}</div><div class="scard-sub">{active_users} active</div></div>
                  <div class="scard"><div class="scard-label">OTPs today</div><div class="scard-value">{otps_today}</div><div class="scard-sub">{otps_yest} yesterday &middot; {otps_total} total</div></div>
                  <div class="scard"><div class="scard-label">Commission today</div><div class="scard-value">{money(comm_today)}</div><div class="scard-sub">{money(comm_yest)} yesterday</div></div>
                  <div class="scard"><div class="scard-label">Numbers waiting</div><div class="scard-value">{waiting_cnt}</div><div class="scard-sub">{expired_cnt} expired</div></div>
                </div>
                <div class="grid-2">
                  <div class="card">
                    <div class="card-header"><div><div class="card-title">Commission &mdash; last 7 days</div><div class="card-sub">Your share of each successful OTP (agent rate minus user rate)</div></div></div>
                    <div style="display:flex;align-items:flex-end;gap:8px;height:140px;">{''.join(days_bars)}</div>
                  </div>
                  <div class="card">
                    <div class="card-title" style="margin-bottom:8px;">How the money works</div>
                    <p class="card-sub" style="margin-bottom:10px;">Owner sets your rate ({money(agent_rate)}). You set each user's rate. You keep the difference.</p>
                    <div style="display:flex;flex-direction:column;gap:8px;font-size:13px;">
                      <div>Your rate: <strong class="mono">{money(agent_rate)}</strong> per successful OTP</div>
                      <div>Example: You give a user <strong>$0.0070</strong> &rarr; you keep <strong class="mono" style="color:var(--accent);">${max(0, agent_rate - 0.0070):.4f}</strong></div>
                      <div>Payouts: Withdraw your balance any time; the owner approves it.</div>
                    </div>
                    <div style="display:flex;gap:8px;margin-top:14px;">
                      <a href="/agent/users" class="btn btn-sm btn-primary">Manage users</a>
                      <a href="/agent/otp" class="btn btn-sm">OTP log</a>
                    </div>
                  </div>
                </div>
                """
                return 200, {"Content-Type": "text/html; charset=utf-8"}, _agent_shell(user, s, "Dashboard", "Your reseller overview — users, OTPs and commission.", "/agent", content)

            if path == "/agent/summary":
                since30 = today_start - 29 * 86400
                rows30 = []
                tot_comm = 0.0
                tot_user = 0.0
                tot_otp = 0
                for d_off in range(0, 30):
                    d_ts = today_start - d_off * 86400
                    d_end = d_ts + 86400
                    r = conn.execute(
                        "SELECT COUNT(*) AS cnt, COALESCE(SUM(user_payout),0) AS upay, COALESCE(SUM(agent_commission),0) AS acom FROM claims WHERE agent_id=? AND status='success' AND completed_at>=? AND completed_at<?",
                        (aid, d_ts, d_end),
                    ).fetchone()
                    tot_otp += r["cnt"]
                    tot_user += float(r["upay"])
                    tot_comm += float(r["acom"])
                    rows30.append(
                        f"<tr><td>{datetime.datetime.utcfromtimestamp(d_ts).strftime('%d %b %Y')}</td><td class='mono'>{r['cnt']}</td><td class='mono'>{money(r['upay'])}</td><td class='mono'>{money(r['acom'])}</td></tr>"
                    )
                failed30 = conn.execute("SELECT COUNT(*) FROM claims WHERE agent_id=? AND status='failed' AND created_at>=?", (aid, since30)).fetchone()[0]
                content = f"""
                {alerts}
                <div class="stats-grid">
                  <div class="scard"><div class="scard-label">My commission (30d)</div><div class="scard-value">{money(tot_comm)}</div><div class="scard-sub">USDT earned</div></div>
                  <div class="scard"><div class="scard-label">User payout (30d)</div><div class="scard-value">{money(tot_user)}</div></div>
                  <div class="scard"><div class="scard-label">OTP success</div><div class="scard-value">{tot_otp}</div></div>
                  <div class="scard"><div class="scard-label">Failed numbers</div><div class="scard-value">{failed30}</div></div>
                </div>
                <div class="card">
                  <div class="card-header"><div class="card-title">30-day summary</div><div class="card-sub">user payout vs your commission</div></div>
                  <div class="table-wrap"><table><thead><tr><th>Day</th><th>OTP</th><th>User payout</th><th>My commission</th></tr></thead><tbody>{''.join(rows30)}</tbody></table></div>
                </div>"""
                return 200, {"Content-Type": "text/html; charset=utf-8"}, _agent_shell(user, s, "30-Day Summary", "Totals for the last 30 days, midnight to midnight.", "/agent/summary", content)

            if path == "/agent/users":
                u_rows = conn.execute(
                    "SELECT * FROM users WHERE agent_id = ? AND status != 'rejected' ORDER BY id DESC",
                    (aid,),
                ).fetchall()
                tr_list = []
                for u in u_rows:
                    u_otps = conn.execute("SELECT COUNT(*) FROM claims WHERE user_id = ? AND status='success'", (u["id"],)).fetchone()[0]
                    u_wait = conn.execute("SELECT COUNT(*) FROM claims WHERE user_id = ? AND status='pending'", (u["id"],)).fetchone()[0]
                    u_rate = float(u["custom_sms_rate"]) if u["custom_sms_rate"] is not None else 0.0
                    joined = datetime.datetime.utcfromtimestamp(u["created_at"]).strftime("%d %b %Y")
                    toggle_lbl = "Disable" if u["status"] == "active" else "Enable"
                    tr_list.append(
                        f"<tr><td class='mono'>#{u['id']}</td><td><strong>{esc(u['username'])}</strong><div class='card-sub'>{esc(u['email'])}</div></td>"
                        f"<td><form method='POST' action='/agent/users' style='display:flex;gap:6px;align-items:center;'>"
                        f"<input type='hidden' name='action' value='save_rate'/><input type='hidden' name='user_id' value='{u['id']}'/>"
                        f"<input class='form-input mono' type='number' step='0.0001' min='0' max='{agent_rate:.4f}' name='user_rate' value='{u_rate:.4f}' style='width:105px;padding:5px 8px;'/>"
                        f"<button class='btn btn-sm btn-primary' type='submit'>Save</button></form></td>"
                        f"<td class='mono'>{u_otps} <span class='card-sub'>({u_wait} wait)</span></td>"
                        f"<td class='mono'>{money(u['balance'])}</td>"
                        f"<td><span class='badge badge-{esc(u['status'])}'>{esc(u['status'])}</span> <span class='card-sub'>{esc(u['approval_mode'])}</span></td>"
                        f"<td class='mono'>{joined}</td>"
                        f"<td><div style='display:flex;gap:6px;flex-wrap:wrap;'>"
                        f"<form method='POST' action='/agent/users'><input type='hidden' name='action' value='toggle_status'/><input type='hidden' name='user_id' value='{u['id']}'/><button class='btn btn-sm btn-warn'>{toggle_lbl}</button></form>"
                        f"<form method='POST' action='/agent/users'><input type='hidden' name='action' value='delete_user'/><input type='hidden' name='user_id' value='{u['id']}'/><button class='btn btn-sm btn-danger'>Delete</button></form>"
                        f"<form method='POST' action='/agent/users' style='display:flex;gap:4px;'><input type='hidden' name='action' value='reset_password'/><input type='hidden' name='user_id' value='{u['id']}'/><input class='form-input' type='password' name='new_password' placeholder='New pw' style='width:95px;padding:5px 8px;' required/><button class='btn btn-sm'>Reset</button></form>"
                        f"</div></td></tr>"
                    )
                content = f"""
                {alerts}
                <div class="card">
                  <div class="card-header"><div><div class="card-title">Create a new user</div><div class="card-sub">{used_users} of {quota} slots used &middot; your rate ${agent_rate:.4f}/OTP</div></div></div>
                  <form method="POST" action="/agent/users">
                    <input type="hidden" name="action" value="create_user"/>
                    <div class="form-grid">
                      <div class="form-group"><label class="form-label">Display name</label><input class="form-input" type="text" name="username" required/></div>
                      <div class="form-group"><label class="form-label">Email (login)</label><input class="form-input" type="email" name="email" required/></div>
                      <div class="form-group"><label class="form-label">Password</label><input class="form-input" type="password" name="password" minlength="4" required/></div>
                      <div class="form-group"><label class="form-label">User rate (max ${agent_rate:.4f})</label><input class="form-input mono" type="number" step="0.0001" min="0" max="{agent_rate:.4f}" name="user_rate" value="{min(agent_rate, 0.005):.4f}" required/></div>
                    </div>
                    <button type="submit" class="btn btn-primary">Create user</button>
                  </form>
                </div>
                <div class="card">
                  <div class="card-header"><div class="card-title">My Users</div></div>
                  <div class="table-wrap"><table><thead><tr><th>#</th><th>User</th><th>Rate</th><th>OTPs</th><th>Balance</th><th>Status</th><th>Joined</th><th>Actions</th></tr></thead><tbody>{''.join(tr_list) or "<tr><td colspan='8' style='text-align:center;color:var(--muted);padding:20px;'>No users yet</td></tr>"}</tbody></table></div>
                </div>"""
                return 200, {"Content-Type": "text/html; charset=utf-8"}, _agent_shell(user, s, "My Users", "Create users inside your quota and set what each of them earns per SMS.", "/agent/users", content)

            if path == "/agent/approvals":
                pend = conn.execute("SELECT * FROM users WHERE agent_id = ? AND status = 'pending' ORDER BY id DESC", (aid,)).fetchall()
                p_rows = "".join(
                    f"<tr><td class='mono'>#{u['id']}</td><td>{esc(u['username'])}</td><td>{esc(u['email'])}</td><td class='mono'>{datetime.datetime.utcfromtimestamp(u['created_at']).strftime('%d %b %Y')}</td>"
                    f"<td><div style='display:flex;gap:6px;align-items:center;flex-wrap:wrap;'>"
                    f"<form method='POST' action='/agent/approvals' style='display:flex;gap:6px;align-items:center;'><input type='hidden' name='action' value='approve'/><input type='hidden' name='user_id' value='{u['id']}'/>"
                    f"<input class='form-input mono' type='number' step='0.0001' min='0' max='{agent_rate:.4f}' name='user_rate' value='{min(agent_rate, float(user['auto_accept_rate'])):.4f}' style='width:105px;padding:5px 8px;'/>"
                    f"<button class='btn btn-sm btn-success'>Approve</button></form>"
                    f"<form method='POST' action='/agent/approvals'><input type='hidden' name='action' value='reject'/><input type='hidden' name='user_id' value='{u['id']}'/><button class='btn btn-sm btn-danger'>Reject</button></form>"
                    f"</div></td></tr>"
                    for u in pend
                ) or "<tr><td colspan='5' style='text-align:center;color:var(--muted);padding:22px;'>Nothing to approve right now. New sign-ups that use your agent email land here.</td></tr>"
                content = f"""
                {alerts}
                <div class="stats-grid">
                  <div class="scard"><div class="scard-label">Waiting for you</div><div class="scard-value">{len(pend)}</div></div>
                  <div class="scard"><div class="scard-label">Slots used</div><div class="scard-value">{used_users} / {quota}</div></div>
                  <div class="scard"><div class="scard-label">Your agent email</div><div class="scard-value" style="font-size:15px;">{esc(user['email'])}</div></div>
                  <div class="scard"><div class="scard-label">Agent ID</div><div class="scard-value" style="font-size:15px;">{esc(user['agent_code'] or user['username'])}</div></div>
                </div>
                <div class="card">
                  <div class="card-header"><div class="card-title">Waiting for approval</div><div class="card-sub">Set the per-SMS rate (max ${agent_rate:.4f}) and approve</div></div>
                  <div class="table-wrap"><table><thead><tr><th>#</th><th>Name</th><th>Email</th><th>Registered</th><th>Decision &middot; $/SMS</th></tr></thead><tbody>{p_rows}</tbody></table></div>
                </div>"""
                return 200, {"Content-Type": "text/html; charset=utf-8"}, _agent_shell(user, s, "Approvals", "Accept or reject the accounts that registered with your agent email.", "/agent/approvals", content)

            if path == "/agent/auto-accept":
                aa_on = int(user["auto_accept"]) == 1
                aa_rate = min(float(user["auto_accept_rate"]), agent_rate)
                keep = max(0.0, agent_rate - aa_rate)
                recent_aa = conn.execute(
                    "SELECT * FROM users WHERE agent_id = ? AND approval_mode = 'auto' ORDER BY id DESC LIMIT 10",
                    (aid,),
                ).fetchall()
                aa_rows = "".join(
                    f"<tr><td class='mono'>#{u['id']}</td><td>{esc(u['username'])}</td><td>{esc(u['email'])}</td><td class='mono'>{money(u['custom_sms_rate'])}</td><td class='mono'>{datetime.datetime.utcfromtimestamp(u['created_at']).strftime('%d %b %Y %H:%M')}</td></tr>"
                    for u in recent_aa
                ) or "<tr><td colspan='5' style='text-align:center;color:var(--muted);padding:18px;'>No auto-approved accounts yet.</td></tr>"
                content = f"""
                {alerts}
                <div class="card">
                  <div class="card-header">
                    <div>
                      <div class="card-title">STATUS: <span class="badge {'badge-ok' if aa_on else 'badge-warn'}">{'AUTO ACCEPT ON' if aa_on else 'AUTO ACCEPT OFF'}</span></div>
                      <div class="card-sub">Agent email: {esc(user['email'])} &middot; Code: {esc(user['agent_code'] or user['username'])} &middot; You keep {money(keep)}/OTP</div>
                    </div>
                    <form method="POST" action="/agent/auto-accept">
                      <input type="hidden" name="action" value="toggle"/>
                      <button type="submit" class="btn {'btn-danger' if aa_on else 'btn-primary'}">{'Turn off auto accept' if aa_on else 'Turn on auto accept'}</button>
                    </form>
                  </div>
                  <form method="POST" action="/agent/auto-accept" style="display:flex;gap:10px;align-items:flex-end;flex-wrap:wrap;">
                    <input type="hidden" name="action" value="save_rate"/>
                    <div class="form-group" style="margin:0;flex:1;min-width:220px;">
                      <label class="form-label">User rate per SMS (USDT, max ${agent_rate:.4f})</label>
                      <input class="form-input mono" type="number" step="0.0001" min="0" max="{agent_rate:.4f}" name="auto_accept_rate" value="{aa_rate:.4f}" required/>
                    </div>
                    <button type="submit" class="btn btn-primary">Save new rate</button>
                  </form>
                </div>
                <div class="card">
                  <div class="card-header"><div class="card-title">Recently auto approved</div></div>
                  <div class="table-wrap"><table><thead><tr><th>#</th><th>Name</th><th>Email</th><th>Rate</th><th>Approved</th></tr></thead><tbody>{aa_rows}</tbody></table></div>
                </div>"""
                return 200, {"Content-Type": "text/html; charset=utf-8"}, _agent_shell(user, s, "Auto Accept", "Approve new sign-ups automatically at a rate you choose.", "/agent/auto-accept", content)

            if path == "/agent/otp":
                rows = conn.execute(
                    """
                    SELECT c.*, u.username, u.email FROM claims c
                    JOIN users u ON u.id = c.user_id
                    WHERE c.agent_id = ? AND c.status = 'success' ORDER BY c.id DESC LIMIT 100
                    """,
                    (aid,),
                ).fetchall()
                trs = "".join(
                    f"<tr><td class='mono'>#{r['id']}</td><td><strong>{esc(r['username'])}</strong><div class='card-sub'>{esc(r['email'])}</div></td>"
                    f"<td><span class='badge badge-info'>{esc(r['platform'])}</span></td>"
                    f"<td><button type='button' class='btn btn-sm btn-success mono' onclick=\"copyText('{esc(r['otp_code'])}',this)\">{esc(r['otp_code'])}</button></td>"
                    f"<td class='mono'>{esc(r['phone_number'])}</td><td class='mono'>{money(r['user_payout'])}</td><td class='mono'>{money(r['agent_commission'])}</td>"
                    f"<td class='mono'>{datetime.datetime.utcfromtimestamp(r['completed_at'] or r['created_at']).strftime('%d %b %Y %H:%M')}</td></tr>"
                    for r in rows
                ) or "<tr><td colspan='8' style='text-align:center;color:var(--muted);padding:20px;'>No successful OTPs yet.</td></tr>"
                content = f'<div class="card"><div class="card-title" style="margin-bottom:10px;">Success OTP</div><div class="table-wrap"><table><thead><tr><th>#</th><th>User</th><th>App</th><th>OTP</th><th>Number</th><th>User Paid</th><th>My Comm</th><th>When</th></tr></thead><tbody>{trs}</tbody></table></div></div>'
                return 200, {"Content-Type": "text/html; charset=utf-8"}, _agent_shell(user, s, "Success OTP", "Completed OTPs delivered to your users.", "/agent/otp", content)

            if path == "/agent/pending":
                rows = conn.execute(
                    "SELECT c.*, u.username, u.email FROM claims c JOIN users u ON u.id=c.user_id WHERE c.agent_id=? AND c.status='pending' ORDER BY c.id DESC LIMIT 100",
                    (aid,),
                ).fetchall()
                trs = "".join(
                    f"<tr><td class='mono'>#{r['id']}</td><td class='mono'>{esc(r['phone_number'])}</td><td>{esc(r['platform'])}</td><td>{esc(r['username'])} ({esc(r['email'])})</td>"
                    f"<td class='mono'>{max(0, int(r['expires_at']) - now)}s</td><td class='mono'>{datetime.datetime.utcfromtimestamp(r['created_at']).strftime('%d %b %Y %H:%M')}</td></tr>"
                    for r in rows
                ) or "<tr><td colspan='6' style='text-align:center;color:var(--muted);padding:20px;'>Nothing waiting right now.</td></tr>"
                content = f'<div class="card"><div class="card-title" style="margin-bottom:10px;">Pending numbers ({len(rows)} waiting)</div><div class="table-wrap"><table><thead><tr><th>#</th><th>Number</th><th>App</th><th>User</th><th>Time left</th><th>Requested</th></tr></thead><tbody>{trs}</tbody></table></div></div>'
                return 200, {"Content-Type": "text/html; charset=utf-8"}, _agent_shell(user, s, "Pending Numbers", "Numbers your users are waiting on.", "/agent/pending", content)

            if path == "/agent/expired":
                rows = conn.execute(
                    "SELECT c.*, u.username, u.email FROM claims c JOIN users u ON u.id=c.user_id WHERE c.agent_id=? AND c.status='failed' ORDER BY c.id DESC LIMIT 100",
                    (aid,),
                ).fetchall()
                trs = "".join(
                    f"<tr><td class='mono'>#{r['id']}</td><td class='mono'>{esc(r['phone_number'])}</td><td>{esc(r['platform'])}</td><td>{esc(r['username'])} ({esc(r['email'])})</td><td><span class='badge badge-failed'>Failed</span></td><td class='mono'>{datetime.datetime.utcfromtimestamp(r['created_at']).strftime('%d %b %Y %H:%M')}</td></tr>"
                    for r in rows
                ) or "<tr><td colspan='6' style='text-align:center;color:var(--muted);padding:20px;'>No failed numbers yet.</td></tr>"
                content = f'<div class="card"><div class="card-title" style="margin-bottom:10px;">Failed numbers</div><div class="table-wrap"><table><thead><tr><th>#</th><th>Number</th><th>App</th><th>User</th><th>Status</th><th>Requested</th></tr></thead><tbody>{trs}</tbody></table></div></div>'
                return 200, {"Content-Type": "text/html; charset=utf-8"}, _agent_shell(user, s, "Failed Numbers", "Numbers that expired before an OTP arrived.", "/agent/expired", content)

            if path == "/agent/withdraw":
                min_aw = float(s.get("agent_min_withdraw", "1.00") or 1.0)
                fee_r = float(s.get("agent_withdraw_fee_rate", "0.15") or 0.15)
                payouts = conn.execute(
                    "SELECT * FROM withdrawals WHERE user_id = ? AND account_type = 'agent' ORDER BY id DESC LIMIT 25",
                    (aid,),
                ).fetchall()
                trs = "".join(
                    f"<tr><td class='mono'>#{r['id']}</td><td class='mono'>{money(r['amount'])}</td><td class='mono'>{money(r['fee_amount'])}</td><td class='mono'><strong>{money(r['payout_amount'])}</strong></td><td class='mono'>{esc(r['address'])}</td><td><span class='badge badge-{esc(r['status'])}'>{esc(r['status'])}</span></td><td class='mono'>{datetime.datetime.utcfromtimestamp(r['created_at']).strftime('%d %b %Y %H:%M')}</td></tr>"
                    for r in payouts
                ) or "<tr><td colspan='7' style='text-align:center;color:var(--muted);padding:20px;'>No payout requests yet.</td></tr>"
                content = f"""
                {alerts}
                <div class="grid-2">
                  <div class="card">
                    <div class="scard-label">Available balance</div>
                    <div class="scard-value mono" style="margin:6px 0;">{money(user['balance'])} USDT</div>
                    <p class="card-sub" style="margin-bottom:14px;">Minimum ${min_aw:.2f} &middot; fee {int(fee_r*100)}% per payout. The owner reviews every request; rejected requests return to your balance.</p>
                    <form method="POST" action="/agent/withdraw">
                      <div class="form-group"><label class="form-label">Amount (USDT)</label><input class="form-input mono" type="number" step="0.01" min="{min_aw:.2f}" name="amount" value="{max(min_aw, float(user['balance'])):.2f}" required/></div>
                      <div class="form-group"><label class="form-label">Binance UID</label><input class="form-input mono" type="text" name="binance_uid" required/></div>
                      <button type="submit" class="btn btn-primary">Request payout</button>
                    </form>
                  </div>
                  <div class="card">
                    <div class="card-title" style="margin-bottom:10px;">Recent payouts</div>
                    <div class="table-wrap"><table><thead><tr><th>#</th><th>Amount</th><th>Fee</th><th>You receive</th><th>UID</th><th>Status</th><th>Requested</th></tr></thead><tbody>{trs}</tbody></table></div>
                  </div>
                </div>"""
                return 200, {"Content-Type": "text/html; charset=utf-8"}, _agent_shell(user, s, "Withdraw Money", "Turn your commission into a payout.", "/agent/withdraw", content)

            if path == "/agent/commission":
                rows = conn.execute("SELECT * FROM commission_ledger WHERE agent_id = ? ORDER BY id DESC LIMIT 100", (aid,)).fetchall()
                trs = "".join(
                    f"<tr><td class='mono'>#{r['id']}</td><td><span class='badge badge-info'>{esc(r['entry_type'])}</span></td><td class='mono'>{money(r['amount'])}</td><td>{esc(r['detail'])}</td><td class='mono'>{datetime.datetime.utcfromtimestamp(r['created_at']).strftime('%d %b %Y %H:%M')}</td></tr>"
                    for r in rows
                ) or "<tr><td colspan='5' style='text-align:center;color:var(--muted);padding:20px;'>No commission entries yet.</td></tr>"
                content = f'<div class="card"><div class="card-title" style="margin-bottom:10px;">Commission history</div><div class="table-wrap"><table><thead><tr><th>#</th><th>Type</th><th>Amount</th><th>Detail</th><th>When</th></tr></thead><tbody>{trs}</tbody></table></div></div>'
                return 200, {"Content-Type": "text/html; charset=utf-8"}, _agent_shell(user, s, "Commission History", "Every commission, adjustment and payout on your account.", "/agent/commission", content)

            if path == "/agent/profile":
                content = f"""
                {alerts}
                <div class="grid-2">
                  <div class="card">
                    <div class="card-title" style="margin-bottom:10px;">Account info</div>
                    <div style="display:flex;flex-direction:column;gap:8px;font-size:13px;">
                      <div>Agent ID: <strong class="mono">{esc(user['agent_code'] or user['username'])}</strong></div>
                      <div>Email: <strong>{esc(user['email'])}</strong></div>
                      <div>Commission rate: <strong class="mono">{money(agent_rate)}</strong> per OTP</div>
                      <div>User quota: <strong class="mono">{used_users} / {quota}</strong></div>
                      <div>Balance: <strong class="mono">{money(user['balance'])}</strong></div>
                    </div>
                  </div>
                  <div class="card">
                    <div class="card-title" style="margin-bottom:10px;">Edit profile</div>
                    <form method="POST" action="/agent/profile" style="margin-bottom:16px;">
                      <input type="hidden" name="action" value="edit_profile"/>
                      <div class="form-group"><label class="form-label">Full name</label><input class="form-input" type="text" name="username" value="{esc(user['username'])}" required/></div>
                      <div class="form-group"><label class="form-label">Telegram username</label><input class="form-input" type="text" name="telegram_username" value="{esc(user['telegram_username'])}"/></div>
                      <button type="submit" class="btn btn-primary">Save changes</button>
                    </form>
                    <form method="POST" action="/agent/profile">
                      <input type="hidden" name="action" value="change_password"/>
                      <div class="form-group"><label class="form-label">Current password</label><input class="form-input" type="password" name="current_password" required/></div>
                      <div class="form-group"><label class="form-label">New password</label><input class="form-input" type="password" name="new_password" minlength="4" required/></div>
                      <button type="submit" class="btn">Change password</button>
                    </form>
                  </div>
                </div>"""
                return 200, {"Content-Type": "text/html; charset=utf-8"}, _agent_shell(user, s, "Profile", "Manage your agent account.", "/agent/profile", content)

        finally:
            conn.close()

    return 404, {"Content-Type": "text/plain"}, "Agent page not found"
