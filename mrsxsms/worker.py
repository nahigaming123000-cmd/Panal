import hashlib
import http.cookiejar
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Tuple

from .auth import is_safe_external_url
from .config import CONFIG
from .db import (
    _DB_LOCK,
    bump_sse_version,
    detect_platform_from_text,
    expire_stale_claims,
    extract_otp_from_text,
    get_conn,
    get_setting,
    log_error,
    normalize_phone,
    record_sms_and_match,
)

_WORKER_STARTED = False
_STOP_EVENT = threading.Event()
_SEEN_LOCK = threading.Lock()
_SEEN_CACHE: Dict[str, int] = {}
_COOKIE_LOCK = threading.Lock()
_PANEL_COOKIES: Dict[int, http.cookiejar.CookieJar] = {}
_PANEL_LOGIN_AT: Dict[int, int] = {}
_MANUAL_POLL_LOCK = threading.Lock()
_LAST_MANUAL_POLL_AT = 0


class _HTMLTableParser(HTMLParser):
    """Lightweight stdlib parser for external panels whose console returns HTML tables."""

    def __init__(self) -> None:
        super().__init__()
        self.rows: List[List[str]] = []
        self._in_tr = False
        self._in_cell = False
        self._cur_row: List[str] = []
        self._cur_cell: List[str] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        if t == "tr":
            self._in_tr = True
            self._cur_row = []
        elif t in ("td", "th") and self._in_tr:
            self._in_cell = True
            self._cur_cell = []

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            self._cur_cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("td", "th") and self._in_cell:
            self._in_cell = False
            txt = re.sub(r"\s+", " ", "".join(self._cur_cell)).strip()
            self._cur_row.append(txt)
        elif t == "tr" and self._in_tr:
            self._in_tr = False
            if any(self._cur_row):
                self.rows.append(self._cur_row)


def seen_cache_size() -> int:
    with _SEEN_LOCK:
        return len(_SEEN_CACHE)


def _mark_seen(panel_id: int, fingerprint: str) -> bool:
    key = f"{panel_id}:{fingerprint}"
    with _SEEN_LOCK:
        if key in _SEEN_CACHE:
            return False
        if len(_SEEN_CACHE) > 50000:
            for k in list(_SEEN_CACHE.keys())[:12500]:
                _SEEN_CACHE.pop(k, None)
        _SEEN_CACHE[key] = int(time.time())
        return True


def _panel_endpoint(panel: Dict[str, Any]) -> str:
    for field in ("getmsg_url", "msg_link", "full_api_url", "api_url", "traffic_url", "base_url"):
        val = str(panel.get(field) or "").strip()
        if val:
            return val
    return ""


def _panel_getnum_endpoint(panel: Dict[str, Any]) -> str:
    for field in ("getnum_url", "liveaccess_url", "full_api_url", "api_url", "base_url"):
        val = str(panel.get(field) or "").strip()
        if val:
            return val
    return ""


def _get_cookie_jar(panel_id: int) -> http.cookiejar.CookieJar:
    with _COOKIE_LOCK:
        jar = _PANEL_COOKIES.get(panel_id)
        if jar is None:
            jar = http.cookiejar.CookieJar()
            _PANEL_COOKIES[panel_id] = jar
        return jar


def _ensure_panel_login(panel: Dict[str, Any], force: bool = False) -> None:
    login_url = str(panel.get("login_url") or "").strip()
    username = str(panel.get("username") or "").strip()
    password = str(panel.get("password") or "").strip()
    pid = int(panel.get("id") or 0)
    if not login_url or not username or not password or pid <= 0:
        return
    safe, _err = is_safe_external_url(login_url)
    if not safe:
        return

    now = int(time.time())
    with _COOKIE_LOCK:
        last_at = _PANEL_LOGIN_AT.get(pid, 0)
        if not force and (now - last_at) < 1200:
            return
        _PANEL_LOGIN_AT[pid] = now

    jar = _get_cookie_jar(pid)
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    payload = urllib.parse.urlencode({"username": username, "email": username, "password": password}).encode("utf-8")
    req = urllib.request.Request(
        login_url,
        data=payload,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            "Content-Type": "application/x-www-form-urlencoded",
        },
        method="POST",
    )
    try:
        with opener.open(req, timeout=8) as resp:
            resp.read(65536)
    except Exception:
        pass


_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _build_panel_headers(panel: Optional[Dict[str, Any]], extra: Optional[Dict[str, str]] = None, include_bearer_key: bool = False) -> Dict[str, str]:
    headers = {
        "User-Agent": _BROWSER_UA,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
    }
    if panel:
        if panel.get("api_key"):
            headers["X-API-Key"] = str(panel["api_key"])
        if panel.get("token"):
            headers["Authorization"] = f"Bearer {panel['token']}"
        elif include_bearer_key and panel.get("api_key"):
            headers["Authorization"] = f"Bearer {panel['api_key']}"
    if extra:
        headers.update(extra)
    return headers


def _append_auth_query(url: str, panel: Dict[str, Any]) -> str:
    parsed = urllib.parse.urlsplit(url)
    qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
    api_key = str(panel.get("api_key") or "").strip()
    token = str(panel.get("token") or "").strip()
    if api_key:
        if "api_key" not in qs:
            qs["api_key"] = [api_key]
        if "key" not in qs:
            qs["key"] = [api_key]
    if token and "token" not in qs:
        qs["token"] = [token]
    elif api_key and "token" not in qs:
        qs["token"] = [api_key]
    new_query = urllib.parse.urlencode(qs, doseq=True)
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, new_query, parsed.fragment))


def _format_http_error(code: int, raw_body: str) -> str:
    txt = (raw_body or "").strip()
    if not txt:
        return f"HTTP {code}"
    try:
        j = json.loads(txt)
        if isinstance(j, dict):
            detail = j.get("error") or j.get("message") or j.get("msg") or j.get("detail")
            if detail:
                return f"HTTP {code} ({str(detail)[:180]})"
    except Exception:
        pass
    low = txt.lower()
    if "cloudflare" in low or "just a moment" in low or "attention required" in low:
        return f"HTTP {code} (Cloudflare/WAF blocked server IP or headers)"
    clean = re.sub(r"<[^>]+>", " ", txt)
    clean = re.sub(r"\s+", " ", clean).strip()[:160]
    return f"HTTP {code} ({clean})" if clean else f"HTTP {code}"


def _http_get_json(
    url: str,
    headers: Optional[Dict[str, str]] = None,
    timeout: int = 8,
    method: str = "GET",
    body_bytes: Optional[bytes] = None,
    panel: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    safe, err = is_safe_external_url(url)
    if not safe:
        return {"ok": False, "error": err}

    if panel:
        _ensure_panel_login(panel, force=False)

    def _do_req(target_url: str, req_headers: Dict[str, str]) -> Dict[str, Any]:
        req = urllib.request.Request(
            target_url,
            data=body_bytes,
            headers=req_headers,
            method=method,
        )
        t0 = time.time()
        try:
            if panel and int(panel.get("id") or 0) > 0:
                jar = _get_cookie_jar(int(panel["id"]))
                opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
                resp_ctx = opener.open(req, timeout=timeout)
            else:
                resp_ctx = urllib.request.urlopen(req, timeout=timeout)

            with resp_ctx as resp:
                raw = resp.read(2 * 1024 * 1024)
                dt = round(time.time() - t0, 3)
                text = raw.decode("utf-8", errors="replace")
                try:
                    data = json.loads(text)
                except Exception:
                    data = {"raw": text[:4000]}
                return {"ok": True, "status": resp.status, "duration": dt, "data": data, "raw_text": text}
        except urllib.error.HTTPError as e:
            err_raw = ""
            try:
                err_raw = e.read(4096).decode("utf-8", errors="replace")
            except Exception:
                pass
            return {
                "ok": False,
                "status": e.code,
                "duration": round(time.time() - t0, 3),
                "error": _format_http_error(e.code, err_raw),
                "raw_text": err_raw,
            }
        except Exception as e:
            return {"ok": False, "duration": round(time.time() - t0, 3), "error": str(e)}

    base_headers = headers or _build_panel_headers(panel)
    res = _do_req(url, base_headers)
    if not res.get("ok") and res.get("status") in (401, 403) and panel:
        if panel.get("login_url"):
            _ensure_panel_login(panel, force=True)
            res = _do_req(url, base_headers)
        if not res.get("ok") and res.get("status") in (401, 403) and (panel.get("api_key") or panel.get("token")):
            auth_url = _append_auth_query(url, panel)
            retry_headers = _build_panel_headers(panel, extra=base_headers, include_bearer_key=True)
            res2 = _do_req(auth_url, retry_headers)
            if res2.get("ok"):
                return res2
            # Preserve the more descriptive error message if retry also failed
            if len(str(res2.get("error") or "")) > len(str(res.get("error") or "")):
                res = res2
    return res


def _extract_console_records(res: Dict[str, Any]) -> List[Any]:
    data = res.get("data")
    records: List[Any] = []
    if isinstance(data, list):
        records = data
    elif isinstance(data, dict):
        for key in ("records", "data", "messages", "sms", "rows", "aaData", "console", "feed", "items", "list"):
            val = data.get(key)
            if isinstance(val, list):
                records = val
                break
            if isinstance(val, dict):
                for subk in ("records", "rows", "items", "messages", "sms", "data"):
                    if isinstance(val.get(subk), list):
                        records = val[subk]
                        break
                if records:
                    break

    if not records:
        raw_text = str(res.get("raw_text") or "")
        if "<tr" in raw_text.lower():
            parser = _HTMLTableParser()
            try:
                parser.feed(raw_text)
            except Exception:
                pass
            for row in parser.rows:
                # Skip obvious table headers
                joined = " ".join(row).lower()
                if any(h in joined for h in ("phone", "number", "message")) and not re.search(r"\d{6,}", joined):
                    continue
                if len(row) >= 2:
                    records.append(row)
    return records


def poll_single_panel(panel_row: Dict[str, Any]) -> Dict[str, Any]:
    pid = int(panel_row["id"])
    endpoint = _panel_endpoint(panel_row)
    if not endpoint:
        return {"ok": False, "error": "No console/SMS endpoint configured"}

    headers = _build_panel_headers(panel_row)
    res = _http_get_json(endpoint, headers=headers, timeout=8, panel=panel_row)
    now = int(time.time())

    if not res.get("ok"):
        err_msg = str(res.get("error") or "Poll failed")
        with _DB_LOCK:
            conn = get_conn()
            try:
                conn.execute(
                    "UPDATE panels SET last_poll_at = ?, last_poll_duration = ?, last_error = ? WHERE id = ?",
                    (now, float(res.get("duration") or 0.0), err_msg[:400], pid),
                )
                conn.commit()
            finally:
                conn.close()
        return res

    records = _extract_console_records(res)
    num_col = panel_row.get("num_col_name") or "number"
    msg_col = panel_row.get("msg_col_name") or "sms"
    num_idx = int(panel_row.get("num_col_idx") or 0)
    msg_idx = int(panel_row.get("msg_col_idx") or 1)

    fetched = len(records)
    new_cnt = 0
    dup_cnt = 0

    with _DB_LOCK:
        conn = get_conn()
        try:
            for item in records[: max(1, int(panel_row.get("records") or 50))]:
                number = ""
                sms_text = ""
                plat = ""
                country = ""
                range_pref = ""
                otp = ""
                msg_id = None
                if isinstance(item, dict):
                    number = str(
                        item.get(num_col)
                        or item.get("number")
                        or item.get("phone")
                        or item.get("phone_number")
                        or item.get("msisdn")
                        or ""
                    ).strip()
                    sms_text = str(
                        item.get(msg_col)
                        or item.get("sms")
                        or item.get("message")
                        or item.get("text")
                        or item.get("full_sms")
                        or ""
                    ).strip()
                    plat = str(item.get("platform") or item.get("service") or item.get("sender") or "").strip()
                    country = str(item.get("country") or item.get("country_name") or "").strip()
                    range_pref = str(item.get("range") or item.get("range_prefix") or "").strip()
                    otp = str(item.get("otp") or item.get("code") or "").strip()
                    if item.get("id") or item.get("message_id"):
                        msg_id = f"p{pid}_{item.get('message_id') or item.get('id')}"
                elif isinstance(item, (list, tuple)):
                    if len(item) > num_idx:
                        number = str(item[num_idx]).strip()
                    if len(item) > msg_idx:
                        sms_text = str(item[msg_idx]).strip()
                    if not number or not re.search(r"\d{5,}", number):
                        for cell in item:
                            if re.search(r"\+?\d{6,15}", str(cell)):
                                number = str(cell).strip()
                                break
                    if not sms_text or sms_text == number:
                        candidates = [str(c).strip() for c in item if str(c).strip() != number]
                        if candidates:
                            sms_text = max(candidates, key=len)

                if not number and not sms_text:
                    continue
                fp = msg_id or hashlib.sha256(f"{number}|{sms_text}".encode("utf-8")).hexdigest()[:24]
                if not _mark_seen(pid, fp):
                    dup_cnt += 1
                    continue

                out = record_sms_and_match(
                    conn,
                    phone_number=number,
                    otp_code=otp or extract_otp_from_text(sms_text),
                    platform=plat or detect_platform_from_text(sms_text),
                    sms_text=sms_text,
                    country=country,
                    message_id=fp,
                    source="panel",
                    panel_id=pid,
                )
                if out.get("duplicate"):
                    dup_cnt += 1
                elif out.get("ok"):
                    if range_pref and out.get("feed_id"):
                        conn.execute("UPDATE sms_feed SET range_prefix = ? WHERE id = ?", (range_pref, out["feed_id"]))
                    new_cnt += 1

            conn.execute(
                """
                UPDATE panels
                SET last_poll_at = ?, last_poll_duration = ?, last_records_count = ?,
                    total_fetched = total_fetched + ?, total_new = total_new + ?,
                    total_dup = total_dup + ?, last_error = ''
                WHERE id = ?
                """,
                (now, float(res.get("duration") or 0.0), fetched, fetched, new_cnt, dup_cnt, pid),
            )
            conn.commit()
        finally:
            conn.close()

    if new_cnt > 0:
        bump_sse_version()

    return {"ok": True, "fetched": fetched, "new": new_cnt, "dup": dup_cnt, "duration": res.get("duration")}


def poll_active_panels_now(min_age: int = 2) -> int:
    global _LAST_MANUAL_POLL_AT
    now = int(time.time())
    with _MANUAL_POLL_LOCK:
        if (now - _LAST_MANUAL_POLL_AT) < min_age:
            return 0
        _LAST_MANUAL_POLL_AT = now

    conn = get_conn()
    try:
        panels = [dict(r) for r in conn.execute("SELECT * FROM panels WHERE status = 'on'").fetchall()]
    finally:
        conn.close()

    due = [p for p in panels if _panel_endpoint(p) and (now - int(p.get("last_poll_at") or 0)) >= min_age]
    if not due:
        return 0
    polled = 0
    with ThreadPoolExecutor(max_workers=min(4, len(due)), thread_name_prefix="mrs-refresh") as pool:
        futs = [pool.submit(poll_single_panel, p) for p in due]
        for f in futs:
            try:
                f.result(timeout=8)
                polled += 1
            except Exception:
                pass
    return polled


def _format_panel_url(template_url: str, panel: Dict[str, Any], params: Dict[str, str]) -> str:
    url = template_url.strip()
    repls = {
        "{service}": urllib.parse.quote(params.get("service", "")),
        "{country}": urllib.parse.quote(params.get("country", "")),
        "{range}": urllib.parse.quote(params.get("range", "")),
        "{prefix}": urllib.parse.quote(params.get("range", "")),
        "{count}": urllib.parse.quote(params.get("count", "1")),
        "{records}": urllib.parse.quote(params.get("count", "1")),
        "{api_key}": urllib.parse.quote(str(panel.get("api_key") or "")),
        "{key}": urllib.parse.quote(str(panel.get("api_key") or "")),
        "{token}": urllib.parse.quote(str(panel.get("token") or "")),
        "{tag}": urllib.parse.quote(str(panel.get("slvn_tag") or "")),
    }
    had_placeholder = any(ph in url for ph in repls)
    for ph, val in repls.items():
        url = url.replace(ph, val)

    if not had_placeholder:
        parsed = urllib.parse.urlsplit(url)
        qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        for k in ("service", "country", "range"):
            if params.get(k) and k not in qs:
                qs[k] = [params[k]]
        if panel.get("slvn_tag") and "tag" not in qs:
            qs["tag"] = [str(panel["slvn_tag"])]
        new_query = urllib.parse.urlencode(qs, doseq=True)
        url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, new_query, parsed.fragment))
    return url


def _extract_numbers_from_response(res: Dict[str, Any], num_col: str = "number", num_idx: int = 0) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    seen = set()

    def _add(num_val: str, plat: str = "", ctry: str = "", rng: str = "") -> None:
        norm = normalize_phone(num_val)
        digits = norm.lstrip("+")
        if len(digits) < 6 or len(digits) > 16:
            return
        if norm not in seen:
            seen.add(norm)
            out.append({"phone_number": norm, "platform": plat, "country": ctry, "range_prefix": rng})

    data = res.get("data")
    items: List[Any] = []
    if isinstance(data, dict):
        for k in (num_col, "number", "phone", "phone_number", "msisdn", "tel", "num"):
            if data.get(k):
                _add(str(data[k]), str(data.get("platform") or data.get("service") or ""), str(data.get("country") or ""), str(data.get("range") or ""))
        for container in ("data", "claim", "result"):
            sub = data.get(container)
            if isinstance(sub, dict):
                for k in (num_col, "number", "phone", "phone_number", "msisdn", "tel", "num"):
                    if sub.get(k):
                        _add(str(sub[k]), str(sub.get("platform") or sub.get("service") or ""), str(sub.get("country") or ""), str(sub.get("range") or ""))
        for list_k in ("numbers", "claims", "data", "items", "rows", "aaData", "records", "list"):
            if isinstance(data.get(list_k), list):
                items.extend(data[list_k])
    elif isinstance(data, list):
        items = data

    for it in items:
        if isinstance(it, str):
            _add(it)
        elif isinstance(it, dict):
            val = it.get(num_col) or it.get("number") or it.get("phone") or it.get("phone_number") or it.get("msisdn") or it.get("tel") or ""
            if val:
                _add(str(val), str(it.get("platform") or it.get("service") or ""), str(it.get("country") or ""), str(it.get("range") or ""))
        elif isinstance(it, (list, tuple)) and len(it) > num_idx:
            _add(str(it[num_idx]))

    if not out:
        raw_text = str(res.get("raw_text") or "")
        # Look for clear standalone phone tokens in plain text or CSV/pipe output
        if raw_text and not raw_text.lstrip().startswith("<"):
            for m in re.findall(r"(?:\+?\d[\d\s-]{6,15}\d)", raw_text):
                _add(m)
                if len(out) >= 10:
                    break
    return out


def fetch_number_from_panel(
    panel_row: Dict[str, Any],
    service: str = "",
    country: str = "",
    rng: str = "",
    count: int = 1,
) -> Dict[str, Any]:
    raw_url = _panel_getnum_endpoint(panel_row)
    if not raw_url:
        return {"ok": False, "error": f"Panel '{panel_row.get('name')}' has no Get-Num API URL configured."}

    params = {
        "service": service or str(panel_row.get("slvn_service") or ""),
        "country": country or str(panel_row.get("slvn_country") or ""),
        "range": rng,
        "count": str(max(1, count)),
    }
    url = _format_panel_url(raw_url, panel_row, params)
    headers = _build_panel_headers(panel_row, {"Accept": "application/json, text/plain, */*"})

    res = _http_get_json(url, headers=headers, timeout=8, method="GET", panel=panel_row)
    num_col = str(panel_row.get("num_col_name") or "number")
    num_idx = int(panel_row.get("num_col_idx") or 0)

    extracted = _extract_numbers_from_response(res, num_col=num_col, num_idx=num_idx) if res.get("ok") else []

    # Fallback to POST JSON only when endpoint signals method/payload mismatch (not auth/WAF failure unless POST succeeds)
    if not extracted and (res.get("status") in (400, 404, 405, 422)):
        post_headers = _build_panel_headers(panel_row, {"Content-Type": "application/json", "Accept": "application/json"})
        payload = json.dumps({
            "service": params["service"],
            "country": params["country"],
            "range": rng,
            "prefix": rng,
            "count": max(1, count),
            "tag": panel_row.get("slvn_tag") or "",
        }).encode("utf-8")
        res2 = _http_get_json(raw_url, headers=post_headers, timeout=8, method="POST", body_bytes=payload, panel=panel_row)
        if res2.get("ok"):
            extracted = _extract_numbers_from_response(res2, num_col=num_col, num_idx=num_idx)
            if extracted:
                res = res2

    if not res.get("ok"):
        err_msg = str(res.get("error") or "Panel API request failed")
        log_error("panel_getnum", f"[{panel_row.get('name')}] Get-Num failed", err_msg)
        return {"ok": False, "error": f"{panel_row.get('name')}: {err_msg}"}

    if not extracted:
        msg = ""
        if isinstance(res.get("data"), dict):
            msg = str(res["data"].get("error") or res["data"].get("message") or "")
        return {
            "ok": False,
            "error": msg or f"Panel '{panel_row.get('name')}' returned HTTP {res.get('status')} with no phone number.",
        }

    return {
        "ok": True,
        "numbers": extracted[: max(1, count)],
        "panel_id": int(panel_row["id"]),
        "panel_name": str(panel_row.get("name") or ""),
        "duration": res.get("duration"),
    }


def test_panel_connection(panel_row: Dict[str, Any]) -> Dict[str, Any]:
    endpoint = _panel_endpoint(panel_row) or str(panel_row.get("liveaccess_url") or "").strip()
    if not endpoint:
        return {"ok": False, "message": "Panel has no API/base URL configured."}
    headers = _build_panel_headers(panel_row)
    res = _http_get_json(endpoint, headers=headers, timeout=6, panel=panel_row)
    if res.get("ok"):
        recs = _extract_console_records(res)
        return {
            "ok": True,
            "message": f"Connected (HTTP {res.get('status')}) in {res.get('duration')}s · {len(recs)} console record(s) readable.",
        }
    return {"ok": False, "message": f"Connection failed: {res.get('error')}"}


def test_otp_pipeline(panel_row: Dict[str, Any]) -> Dict[str, Any]:
    sample_sms = "Your Facebook verification code is 482910"
    otp = extract_otp_from_text(sample_sms)
    plat = detect_platform_from_text(sample_sms)
    return {
        "ok": True,
        "message": f"Pipeline OK · Parsed platform={plat}, otp={otp}, seen_cache={seen_cache_size()} entries.",
    }


def test_panel_getnum(panel_row: Dict[str, Any]) -> Dict[str, Any]:
    url = _panel_getnum_endpoint(panel_row)
    if not url:
        with _DB_LOCK:
            conn = get_conn()
            try:
                cnt = conn.execute(
                    "SELECT COUNT(*) FROM numbers_inventory WHERE panel_id = ? AND status = 'available'",
                    (int(panel_row["id"]),),
                ).fetchone()[0]
            finally:
                conn.close()
        return {"ok": True, "message": f"Local inventory ready ({cnt} available numbers for this panel). Configure Get-Num URL for live API pull."}
    res = fetch_number_from_panel(panel_row, service=str(panel_row.get("slvn_service") or ""), country=str(panel_row.get("slvn_country") or ""))
    if res.get("ok"):
        sample = res["numbers"][0]["phone_number"]
        return {"ok": True, "message": f"Get-Num API OK in {res.get('duration')}s · Sample number: {sample}"}
    return {"ok": False, "message": f"Get-Num check: {res.get('error')}"}


def sync_panel_ranges(panel_row: Dict[str, Any]) -> Dict[str, Any]:
    pid = int(panel_row["id"])
    url = str(panel_row.get("liveaccess_url") or panel_row.get("getnum_url") or panel_row.get("base_url") or "").strip()
    if not url:
        return {"ok": False, "message": "Set a LiveAccess URL or Get-Num URL before syncing ranges."}
    headers = _build_panel_headers(panel_row)
    res = _http_get_json(url, headers=headers, timeout=8, panel=panel_row)
    if not res.get("ok"):
        return {"ok": False, "message": f"Range sync failed: {res.get('error')}"}

    data = res.get("data")
    items: List[Any] = []
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        if isinstance(data.get("services"), list):
            for sitem in data["services"]:
                if isinstance(sitem, dict) and isinstance(sitem.get("ranges"), list):
                    sname = str(sitem.get("sid") or sitem.get("service") or sitem.get("name") or "SMS").strip()
                    for rname in sitem["ranges"]:
                        if isinstance(rname, dict):
                            items.append({
                                "service": sname,
                                "country": rname.get("country") or rname.get("name") or rname.get("range") or "Global",
                                "range": rname.get("range") or rname.get("prefix") or rname.get("name") or sname,
                            })
                        else:
                            items.append({"service": sname, "country": str(rname), "range": str(rname)})
                else:
                    items.append(sitem)
        if not items:
            for k in ("ranges", "data", "items", "aaData", "records"):
                if isinstance(data.get(k), list):
                    items = data[k]
                    break

    now = int(time.time())
    synced = 0
    with _DB_LOCK:
        conn = get_conn()
        try:
            for item in items[:500]:
                if isinstance(item, dict):
                    svc = str(item.get("service") or item.get("service_name") or item.get("platform") or panel_row.get("slvn_service") or "WhatsApp").strip()
                    ctry = str(item.get("country") or item.get("country_name") or panel_row.get("slvn_country") or "Global").strip()
                    rng = str(item.get("range") or item.get("range_prefix") or item.get("prefix") or "").strip()
                    iso = str(item.get("iso") or item.get("country_iso") or "").strip().upper()[:8]
                elif isinstance(item, (list, tuple)) and len(item) >= 3:
                    svc = str(item[0]).strip() or "WhatsApp"
                    ctry = str(item[1]).strip() or "Global"
                    rng = str(item[2]).strip()
                    iso = str(item[3]).strip().upper()[:8] if len(item) > 3 else ""
                else:
                    continue
                if svc and rng:
                    conn.execute(
                        "INSERT OR IGNORE INTO panel_services (panel_id, service_name, country_name, country_iso, range_prefix, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                        (pid, svc, ctry, iso, rng, now),
                    )
                    synced += 1
            conn.commit()
        finally:
            conn.close()

    return {"ok": True, "message": f"Synced {synced} range entries from {url}."}


def _worker_loop() -> None:
    pool = ThreadPoolExecutor(max_workers=max(1, CONFIG.pull_workers), thread_name_prefix="mrs-pull")
    while not _STOP_EVENT.is_set():
        try:
            now = int(time.time())
            with _DB_LOCK:
                conn = get_conn()
                try:
                    expired = expire_stale_claims(conn)
                    if expired:
                        conn.commit()
                        bump_sse_version()
                    default_interval = int(float(get_setting("pull_interval", "5", conn)))
                    panels = [
                        dict(r)
                        for r in conn.execute("SELECT * FROM panels WHERE status = 'on'").fetchall()
                    ]
                finally:
                    conn.close()

            due = [
                p for p in panels
                if _panel_endpoint(p) and (now - int(p.get("last_poll_at") or 0)) >= max(2, int(p.get("poll_interval") or default_interval))
            ]
            if due:
                futures = [pool.submit(poll_single_panel, p) for p in due]
                for f in futures:
                    try:
                        f.result(timeout=12)
                    except Exception as exc:
                        log_error("pull_worker", "Panel poll error", str(exc))
        except Exception as exc:
            log_error("pull_worker", "Worker loop error", str(exc))

        _STOP_EVENT.wait(2.0)


def start_pull_worker() -> None:
    global _WORKER_STARTED
    if _WORKER_STARTED or not CONFIG.pull_worker:
        return
    _WORKER_STARTED = True
    t = threading.Thread(target=_worker_loop, name="mrs-pull-coordinator", daemon=True)
    t.start()
