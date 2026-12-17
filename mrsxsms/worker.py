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
_LAST_RANGE_SYNC_AT: Dict[int, int] = {}

PANEL_TYPES: List[Tuple[str, str]] = [
    ("Manual Panel", "Manual Panel — Local file stock (no API)"),
    ("API Panel", "API Panel — Generic JSON API (api_url + token)"),
    ("VoltX Panel", "VoltX Panel — GET /getnum · /success-otp · header mauthapi"),
    ("VoltX SMS API", "VoltX SMS API — POST /@public/api/getnum · mauthapi header"),
    ("FastX Panel", "FastX Panel — POST /api/getnum · header X-API-Key"),
    ("Stex Panel", "Stex Panel — VoltX-style JSON API (mauthapi)"),
    ("Auto Captcha Panel", "Auto Captcha Panel — Login form + math captcha + HTML table scrape"),
    ("Nexa Panel", "Nexa Panel — Global listener (sms/latest · console/logs)"),
    ("SL Virtual Number", "SL Virtual Number — POST /api/v1/developer/rent · otp-monitor · header X-API-KEY"),
]

_TYPE_ALIASES: Dict[str, str] = {
    "manual": "Manual Panel",
    "manual panel": "Manual Panel",
    "api": "API Panel",
    "api panel": "API Panel",
    "custom api": "API Panel",
    "voltx": "VoltX Panel",
    "voltx panel": "VoltX Panel",
    "voltx_sms": "VoltX SMS API",
    "voltx sms api": "VoltX SMS API",
    "fastx": "FastX Panel",
    "fastx panel": "FastX Panel",
    "stex": "Stex Panel",
    "stex panel": "Stex Panel",
    "autocaptcha": "Auto Captcha Panel",
    "auto captcha": "Auto Captcha Panel",
    "auto captcha panel": "Auto Captcha Panel",
    "nexa": "Nexa Panel",
    "nexa panel": "Nexa Panel",
    "slvn": "SL Virtual Number",
    "sl virtual number": "SL Virtual Number",
}

_COUNTRY_TO_ISO2: Dict[str, str] = {
    "afghanistan": "AF", "albania": "AL", "algeria": "DZ", "angola": "AO",
    "argentina": "AR", "armenia": "AM", "australia": "AU", "austria": "AT",
    "azerbaijan": "AZ", "bahrain": "BH", "bangladesh": "BD", "belarus": "BY",
    "belgium": "BE", "benin": "BJ", "bolivia": "BO", "bosnia": "BA",
    "botswana": "BW", "brazil": "BR", "bulgaria": "BG", "burkina faso": "BF",
    "burundi": "BI", "cambodia": "KH", "cameroon": "CM", "canada": "CA",
    "central african republic": "CF", "chad": "TD", "chile": "CL", "china": "CN",
    "colombia": "CO", "congo": "CG", "costa rica": "CR", "croatia": "HR",
    "cuba": "CU", "cyprus": "CY", "czech republic": "CZ", "denmark": "DK",
    "dominican republic": "DO", "dr congo": "CD", "ecuador": "EC", "egypt": "EG",
    "el salvador": "SV", "eritrea": "ER", "estonia": "EE", "ethiopia": "ET",
    "finland": "FI", "france": "FR", "gabon": "GA", "gambia": "GM",
    "georgia": "GE", "germany": "DE", "ghana": "GH", "greece": "GR",
    "guatemala": "GT", "guinea": "GN", "haiti": "HT", "honduras": "HN",
    "hong kong": "HK", "hungary": "HU", "india": "IN", "indonesia": "ID",
    "iran": "IR", "iraq": "IQ", "ireland": "IE", "israel": "IL",
    "italy": "IT", "ivory coast": "CI", "jamaica": "JM", "japan": "JP",
    "jordan": "JO", "kazakhstan": "KZ", "kenya": "KE", "kuwait": "KW",
    "kyrgyzstan": "KG", "laos": "LA", "latvia": "LV", "lebanon": "LB",
    "liberia": "LR", "libya": "LY", "lithuania": "LT", "madagascar": "MG",
    "malawi": "MW", "malaysia": "MY", "mali": "ML", "mauritania": "MR",
    "mexico": "MX", "moldova": "MD", "mongolia": "MN", "morocco": "MA",
    "mozambique": "MZ", "myanmar": "MM", "namibia": "NA", "nepal": "NP",
    "netherlands": "NL", "new zealand": "NZ", "nicaragua": "NI", "niger": "NE",
    "nigeria": "NG", "north korea": "KP", "norway": "NO", "oman": "OM",
    "pakistan": "PK", "palestine": "PS", "panama": "PA", "paraguay": "PY",
    "peru": "PE", "philippines": "PH", "poland": "PL", "portugal": "PT",
    "qatar": "QA", "romania": "RO", "russia": "RU", "rwanda": "RW",
    "saudi arabia": "SA", "senegal": "SN", "serbia": "RS", "sierra leone": "SL",
    "singapore": "SG", "slovakia": "SK", "slovenia": "SI", "somalia": "SO",
    "south africa": "ZA", "south korea": "KR", "south sudan": "SS", "spain": "ES",
    "sri lanka": "LK", "sudan": "SD", "sweden": "SE", "switzerland": "CH",
    "syria": "SY", "taiwan": "TW", "tajikistan": "TJ", "tanzania": "TZ",
    "thailand": "TH", "togo": "TG", "tunisia": "TN", "turkey": "TR",
    "turkmenistan": "TM", "uganda": "UG", "ukraine": "UA", "uae": "AE",
    "united arab emirates": "AE", "united kingdom": "GB", "uk": "GB",
    "united states": "US", "usa": "US", "uruguay": "UY", "uzbekistan": "UZ",
    "venezuela": "VE", "vietnam": "VN", "yemen": "YE", "zambia": "ZM", "zimbabwe": "ZW",
}


def canonical_panel_type(raw_type: Any) -> str:
    s = str(raw_type or "").strip()
    if not s:
        return "API Panel"
    low = s.lower()
    if low in _TYPE_ALIASES:
        return _TYPE_ALIASES[low]
    for _val, _label in PANEL_TYPES:
        if _val.lower() == low:
            return _val
    return s


def _country_to_iso2(country: str) -> str:
    c = (country or "").strip()
    if not c:
        return ""
    if re.fullmatch(r"[A-Za-z]{2}", c):
        return c.upper()
    return _COUNTRY_TO_ISO2.get(c.lower(), "")


_PREFIX_TO_COUNTRY: List[Tuple[str, str]] = sorted([
    ("1", "USA / Canada"), ("7", "Russia / Kazakhstan"), ("20", "Egypt"), ("27", "South Africa"),
    ("30", "Greece"), ("31", "Netherlands"), ("32", "Belgium"), ("33", "France"), ("34", "Spain"),
    ("36", "Hungary"), ("39", "Italy"), ("40", "Romania"), ("41", "Switzerland"), ("43", "Austria"),
    ("44", "United Kingdom"), ("45", "Denmark"), ("46", "Sweden"), ("47", "Norway"), ("48", "Poland"),
    ("49", "Germany"), ("51", "Peru"), ("52", "Mexico"), ("53", "Cuba"), ("54", "Argentina"),
    ("55", "Brazil"), ("56", "Chile"), ("57", "Colombia"), ("58", "Venezuela"), ("60", "Malaysia"),
    ("61", "Australia"), ("62", "Indonesia"), ("63", "Philippines"), ("64", "New Zealand"),
    ("65", "Singapore"), ("66", "Thailand"), ("81", "Japan"), ("82", "South Korea"),
    ("84", "Vietnam"), ("86", "China"), ("90", "Turkey"), ("91", "India"), ("92", "Pakistan"),
    ("93", "Afghanistan"), ("94", "Sri Lanka"), ("95", "Myanmar"), ("98", "Iran"),
    ("211", "South Sudan"), ("212", "Morocco"), ("213", "Algeria"), ("216", "Tunisia"),
    ("218", "Libya"), ("220", "Gambia"), ("221", "Senegal"), ("222", "Mauritania"),
    ("223", "Mali"), ("224", "Guinea"), ("225", "Ivory Coast"), ("226", "Burkina Faso"),
    ("227", "Niger"), ("228", "Togo"), ("229", "Benin"), ("231", "Liberia"),
    ("232", "Sierra Leone"), ("233", "Ghana"), ("234", "Nigeria"), ("235", "Chad"),
    ("236", "Central African Republic"), ("237", "Cameroon"), ("240", "Equatorial Guinea"),
    ("241", "Gabon"), ("242", "Congo"), ("243", "DR Congo"), ("244", "Angola"),
    ("249", "Sudan"), ("250", "Rwanda"), ("251", "Ethiopia"), ("252", "Somalia"),
    ("254", "Kenya"), ("255", "Tanzania"), ("256", "Uganda"), ("257", "Burundi"),
    ("258", "Mozambique"), ("260", "Zambia"), ("261", "Madagascar"), ("263", "Zimbabwe"),
    ("264", "Namibia"), ("265", "Malawi"), ("266", "Lesotho"), ("267", "Botswana"),
    ("291", "Eritrea"), ("351", "Portugal"), ("353", "Ireland"), ("358", "Finland"),
    ("359", "Bulgaria"), ("370", "Lithuania"), ("371", "Latvia"), ("372", "Estonia"),
    ("373", "Moldova"), ("374", "Armenia"), ("375", "Belarus"), ("380", "Ukraine"),
    ("381", "Serbia"), ("382", "Montenegro"), ("387", "Bosnia"), ("420", "Czech Republic"),
    ("421", "Slovakia"), ("502", "Guatemala"), ("503", "El Salvador"), ("504", "Honduras"),
    ("505", "Nicaragua"), ("506", "Costa Rica"), ("507", "Panama"), ("508", "Saint Pierre"),
    ("591", "Bolivia"), ("593", "Ecuador"), ("595", "Paraguay"), ("598", "Uruguay"),
    ("679", "Fiji"), ("855", "Cambodia"), ("856", "Laos"), ("880", "Bangladesh"),
    ("886", "Taiwan"), ("960", "Maldives"), ("961", "Lebanon"), ("962", "Jordan"),
    ("963", "Syria"), ("964", "Iraq"), ("965", "Kuwait"), ("966", "Saudi Arabia"),
    ("967", "Yemen"), ("968", "Oman"), ("970", "Palestine"), ("971", "UAE"),
    ("972", "Israel"), ("973", "Bahrain"), ("974", "Qatar"), ("977", "Nepal"),
    ("992", "Tajikistan"), ("993", "Turkmenistan"), ("994", "Azerbaijan"),
    ("995", "Georgia"), ("996", "Kyrgyzstan"), ("998", "Uzbekistan"),
], key=lambda kv: -len(kv[0]))

_COUNTRY_TO_PREFIX: Dict[str, str] = {v.lower(): k for k, v in _PREFIX_TO_COUNTRY}
_COUNTRY_TO_PREFIX.update({"usa": "1", "united states": "1", "canada": "1", "russia": "7", "kazakhstan": "7", "uk": "44"})


def _prefix_to_country(raw_range: str) -> str:
    digits = re.sub(r"[^\d]", "", str(raw_range or ""))
    if not digits:
        return ""
    for pref, cname in _PREFIX_TO_COUNTRY:
        if digits.startswith(pref):
            return cname
    return ""


def _country_to_prefix(country: str) -> str:
    c = (country or "").strip().lower()
    if not c:
        return ""
    return _COUNTRY_TO_PREFIX.get(c, "")


def _clean_base_url(raw_url: str) -> str:
    u = str(raw_url or "").strip().rstrip("/")
    if not u:
        return ""
    # Strip query fragment if full URL was pasted into base_url
    parsed = urllib.parse.urlsplit(u)
    path = parsed.path.rstrip("/")
    for suffix in (
        "/getnum", "/getnumber", "/success-otp-info", "/success-otp", "/live-console",
        "/console", "/liveaccess", "/otp-monitor", "/live-console", "/available-services",
    ):
        if path.lower().endswith(suffix):
            path = path[: -len(suffix)].rstrip("/")
            break
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def _extract_embedded_auth(panel: Dict[str, Any]) -> Tuple[str, str]:
    api_k = str(panel.get("api_key") or "").strip()
    tok = str(panel.get("token") or "").strip()
    if api_k or tok:
        return api_k, tok
    for field in ("full_api_url", "api_url", "base_url", "liveaccess_url"):
        raw = str(panel.get(field) or "").strip()
        if "?" in raw:
            qs = urllib.parse.parse_qs(urllib.parse.urlsplit(raw).query)
            for k in ("api_key", "key", "token"):
                if qs.get(k) and qs[k][0].strip():
                    return qs[k][0].strip(), qs[k][0].strip()
    return "", ""


def _api_panel_root(panel: Dict[str, Any]) -> str:
    for field in ("base_url", "api_url", "full_api_url", "liveaccess_url"):
        raw = str(panel.get(field) or "").strip()
        if raw:
            cleaned = _clean_base_url(raw)
            if cleaned:
                return cleaned
    return ""


def _voltx_api_root(base_url: str, ptype: str) -> str:
    b = _clean_base_url(base_url)
    if not b:
        return ""
    if ptype == "VoltX SMS API":
        if "/@public/api" in b.lower():
            return b
        return f"{b}/@public/api"
    return b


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


def _panel_poll_candidates(panel: Dict[str, Any]) -> List[str]:
    ptype = canonical_panel_type(panel.get("type"))
    if ptype == "Manual Panel":
        return []

    explicit_getmsg = str(panel.get("getmsg_url") or "").strip()
    if explicit_getmsg:
        return [explicit_getmsg]

    if ptype == "Auto Captcha Panel":
        msg_link = str(panel.get("msg_link") or panel.get("base_url") or "").strip()
        return [msg_link] if msg_link else []

    if ptype == "API Panel":
        cands: List[str] = []
        root = _api_panel_root(panel)
        raw_full = str(panel.get("full_api_url") or "").strip()
        raw_api = str(panel.get("api_url") or "").strip()
        raw_traffic = str(panel.get("traffic_url") or "").strip()
        raw_base = str(panel.get("base_url") or "").strip()
        # If explicit traffic/sms/console URL is provided, prefer it; avoid polling /liveaccess as SMS feed
        for val in (raw_traffic, raw_full, raw_api, raw_base):
            if not val:
                continue
            low = urllib.parse.urlsplit(val).path.lower().rstrip("/")
            if low.endswith("/liveaccess") or low.endswith("/getnum") or low.endswith("/getnumber"):
                continue
            if root and low == urllib.parse.urlsplit(root).path.lower().rstrip("/"):
                # Plain root URL -> derive /console & /success-otp before raw root
                for suffix in ("/console", "/success-otp", "/sms"):
                    ep = f"{root}{suffix}"
                    if ep not in cands:
                        cands.append(ep)
            if val not in cands:
                cands.append(val)
        if root:
            for suffix in ("/console", "/success-otp", "/sms"):
                ep = f"{root}{suffix}"
                if ep not in cands:
                    cands.append(ep)
        return cands

    traffic_url = str(panel.get("traffic_url") or "").strip()
    base = _clean_base_url(str(panel.get("base_url") or ""))
    con_mode = int(panel.get("console_feed") if panel.get("console_feed") is not None else 1)

    if ptype == "Nexa Panel":
        b = base or "https://api.nexa-otp.com"
        return [traffic_url] if traffic_url else [f"{b}/api/v1/sms/latest", f"{b}/api/v1/console/logs?limit=20", f"{b}/sms/latest"]

    if not base:
        return [traffic_url] if traffic_url else []

    if ptype in ("VoltX Panel", "VoltX SMS API", "Stex Panel"):
        root = _voltx_api_root(base, ptype)
        console_ep = traffic_url or f"{root}/console"
        otp_ep = f"{root}/success-otp"
        if con_mode == 2:
            return [console_ep, otp_ep]
        return [otp_ep, console_ep]

    if ptype == "FastX Panel":
        return [f"{base}/api/success-otp-info", traffic_url or f"{base}/api/live-console", f"{base}/api/sms", f"{base}/api/console"]

    if ptype == "SL Virtual Number":
        return [f"{base}/api/v1/developer/otp-monitor?limit=100", traffic_url or f"{base}/api/v1/developer/live-console?limit=50", f"{base}/api/v1/developer/otp-monitor"]

    return [base]


def _panel_endpoint(panel: Dict[str, Any]) -> str:
    cands = _panel_poll_candidates(panel)
    return cands[0] if cands else ""


def _panel_getnum_endpoint(panel: Dict[str, Any]) -> str:
    ptype = canonical_panel_type(panel.get("type"))
    if ptype == "Manual Panel":
        return ""
    explicit = str(panel.get("getnum_url") or "").strip()
    if explicit:
        return explicit

    if ptype == "API Panel":
        root = _api_panel_root(panel)
        if root:
            return f"{root}/getnumber"
        return ""

    base = _clean_base_url(str(panel.get("base_url") or ""))
    if base:
        if ptype in ("VoltX Panel", "Stex Panel"):
            return f"{base}/getnum"
        if ptype == "VoltX SMS API":
            return f"{_voltx_api_root(base, ptype)}/getnum"
        if ptype == "FastX Panel":
            return f"{base}/api/getnum"
        if ptype == "Nexa Panel":
            return f"{base}/api/v1/numbers/get"
        if ptype == "SL Virtual Number":
            return f"{base}/api/v1/developer/rent"
        return base

    if ptype == "Nexa Panel":
        return "https://api.nexa-otp.com/api/v1/numbers/get"

    for field in ("liveaccess_url", "full_api_url", "api_url"):
        val = str(panel.get(field) or "").strip()
        if val:
            return val
    return ""


def _panel_liveaccess_endpoint(panel: Dict[str, Any]) -> str:
    ptype = canonical_panel_type(panel.get("type"))
    if ptype == "Manual Panel":
        return ""
    explicit = str(panel.get("liveaccess_url") or "").strip()
    if explicit:
        return explicit
    if ptype == "API Panel":
        full_u = str(panel.get("full_api_url") or "").strip()
        if full_u and "/liveaccess" in full_u.lower():
            return full_u
        root = _api_panel_root(panel)
        return f"{root}/liveaccess" if root else ""
    base = _clean_base_url(str(panel.get("base_url") or ""))
    if not base:
        return ""
    if ptype == "SL Virtual Number":
        return f"{base}/api/v1/developer/available-services"
    if ptype == "VoltX SMS API":
        return f"{_voltx_api_root(base, ptype)}/liveaccess"
    if ptype in ("VoltX Panel", "Stex Panel"):
        return f"{base}/liveaccess"
    if ptype == "FastX Panel":
        return f"{base}/api/liveaccess"
    if ptype == "Nexa Panel":
        return f"{base}/api/v1/liveaccess"
    return f"{base}/liveaccess"


def _get_cookie_jar(panel_id: int) -> http.cookiejar.CookieJar:
    with _COOKIE_LOCK:
        jar = _PANEL_COOKIES.get(panel_id)
        if jar is None:
            jar = http.cookiejar.CookieJar()
            _PANEL_COOKIES[panel_id] = jar
        return jar


def _solve_math_captcha(html_text: str) -> str:
    clean = re.sub(r"<[^>]+>", " ", html_text)
    m = re.search(r"(\d{1,3})\s*([+\-*x×])\s*(\d{1,3})\s*=?\s*\??", clean)
    if not m:
        return ""
    a, op, b = int(m.group(1)), m.group(2), int(m.group(3))
    if op == "+":
        return str(a + b)
    if op == "-":
        return str(a - b)
    if op in ("*", "x", "×"):
        return str(a * b)
    return ""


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
    form_fields: Dict[str, str] = {
        "username": username,
        "email": username,
        "password": password,
    }
    try:
        get_req = urllib.request.Request(login_url, headers={"User-Agent": _BROWSER_UA}, method="GET")
        with opener.open(get_req, timeout=8) as gresp:
            page_html = gresp.read(262144).decode("utf-8", errors="replace")
        ans = _solve_math_captcha(page_html)
        if ans:
            for k in ("captcha", "captcha_answer", "answer", "math", "capt"):
                form_fields[k] = ans
        for hm in re.finditer(r'<input[^>]*type=["\']hidden["\'][^>]*>', page_html, re.I):
            tag = hm.group(0)
            nm = re.search(r'name=["\']([^"\']+)["\']', tag, re.I)
            vl = re.search(r'value=["\']([^"\']*)["\']', tag, re.I)
            if nm and nm.group(1) not in form_fields:
                form_fields[nm.group(1)] = vl.group(1) if vl else ""
    except Exception:
        pass

    payload = urllib.parse.urlencode(form_fields).encode("utf-8")
    req = urllib.request.Request(
        login_url,
        data=payload,
        headers={
            "User-Agent": _BROWSER_UA,
            "Content-Type": "application/x-www-form-urlencoded",
            "Referer": login_url,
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


def _build_panel_headers(
    panel: Optional[Dict[str, Any]],
    extra: Optional[Dict[str, str]] = None,
    include_bearer_key: bool = False,
) -> Dict[str, str]:
    headers = {
        "User-Agent": _BROWSER_UA,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
    }
    if panel:
        ptype = canonical_panel_type(panel.get("type"))
        api_key = str(panel.get("api_key") or "").strip()
        token = str(panel.get("token") or "").strip()
        nexa_key = str(panel.get("nexa_key") or api_key).strip()

        if ptype in ("VoltX Panel", "VoltX SMS API", "Stex Panel"):
            if api_key:
                headers["mauthapi"] = api_key
            elif token:
                headers["mauthapi"] = token
        elif ptype == "SL Virtual Number":
            if api_key:
                headers["X-API-KEY"] = api_key
        elif ptype == "FastX Panel":
            if api_key:
                headers["X-API-Key"] = api_key
        elif ptype == "Nexa Panel":
            if nexa_key:
                headers["X-API-Key"] = nexa_key
        else:
            if api_key:
                headers["X-API-Key"] = api_key
            if token:
                headers["Authorization"] = f"Bearer {token}"
            elif include_bearer_key and api_key:
                headers["Authorization"] = f"Bearer {api_key}"

        if include_bearer_key and api_key and "Authorization" not in headers and ptype not in ("VoltX SMS API",):
            headers["Authorization"] = f"Bearer {api_key}"
    if extra:
        headers.update(extra)
    return headers


def _resolve_api_panel_url(url: str, panel: Dict[str, Any]) -> str:
    api_k, tok = _extract_embedded_auth(panel)
    key_val = api_k or tok
    if "{token}" in url:
        return url.replace("{token}", urllib.parse.quote(tok or api_k))
    if "{api_key}" in url:
        return url.replace("{api_key}", urllib.parse.quote(key_val))
    if "{key}" in url:
        return url.replace("{key}", urllib.parse.quote(key_val))
    if key_val:
        parsed = urllib.parse.urlsplit(url)
        qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        if "token" not in qs and "key" not in qs and "api_key" not in qs:
            if api_k:
                qs["api_key"] = [api_k]
            else:
                qs["token"] = [tok]
            return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urllib.parse.urlencode(qs, doseq=True), parsed.fragment))
    return url


def _append_auth_query(url: str, panel: Dict[str, Any]) -> str:
    parsed = urllib.parse.urlsplit(url)
    qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
    api_key, token = _extract_embedded_auth(panel)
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

    if panel and canonical_panel_type(panel.get("type")) == "Auto Captcha Panel":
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
        ptype = canonical_panel_type(panel.get("type"))
        if panel.get("login_url"):
            _ensure_panel_login(panel, force=True)
            res = _do_req(url, base_headers)
        if not res.get("ok") and res.get("status") in (401, 403) and ptype not in ("VoltX Panel", "VoltX SMS API", "Stex Panel"):
            if panel.get("api_key") or panel.get("token"):
                auth_url = _append_auth_query(url, panel)
                retry_headers = _build_panel_headers(panel, extra=base_headers, include_bearer_key=True)
                res2 = _do_req(auth_url, retry_headers)
                if res2.get("ok"):
                    return res2
                if len(str(res2.get("error") or "")) > len(str(res.get("error") or "")):
                    res = res2
    return res


def _extract_console_records(res: Dict[str, Any]) -> List[Any]:
    data = res.get("data")
    records: List[Any] = []
    if isinstance(data, list):
        records = data
    elif isinstance(data, dict):
        for key in ("hits", "records", "data", "messages", "sms", "otps", "rows", "aaData", "console", "feed", "items", "list", "logs"):
            val = data.get(key)
            if isinstance(val, list):
                records = val
                break
            if isinstance(val, dict):
                for subk in ("hits", "records", "rows", "items", "messages", "sms", "data", "otps"):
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
                joined = " ".join(row).lower()
                if any(h in joined for h in ("phone", "number", "message")) and not re.search(r"\d{6,}", joined):
                    continue
                if len(row) >= 2:
                    records.append(row)
    return records


def _ingest_records(conn, pid: int, panel_row: Dict[str, Any], records: List[Any]) -> Tuple[int, int]:
    num_col = panel_row.get("num_col_name") or "number"
    msg_col = panel_row.get("msg_col_name") or "sms"
    raw_n_idx = int(panel_row.get("num_col_idx") or 0)
    raw_m_idx = int(panel_row.get("msg_col_idx") or 1)
    # Auto Captcha forms often configure 1-based column indices (1, 2) or 0-based (0, 1)
    ptype = canonical_panel_type(panel_row.get("type"))
    num_idx = max(0, raw_n_idx - 1) if (ptype == "Auto Captcha Panel" and raw_n_idx >= 1 and raw_m_idx >= 2) else max(0, raw_n_idx)
    msg_idx = max(0, raw_m_idx - 1) if (ptype == "Auto Captcha Panel" and raw_n_idx >= 1 and raw_m_idx >= 2) else max(0, raw_m_idx)

    max_rec = int(panel_row.get("records") or 50)
    if max_rec <= 0:
        max_rec = 100

    new_cnt = 0
    dup_cnt = 0
    for item in records[:max_rec]:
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
                or item.get("phoneNumber")
                or item.get("phone_number")
                or item.get("msisdn")
                or item.get("num")
                or ""
            ).strip()
            sms_text = str(
                item.get(msg_col)
                or item.get("sms")
                or item.get("message")
                or item.get("text")
                or item.get("full_sms")
                or item.get("body")
                or ""
            ).strip()
            plat = str(item.get("platform") or item.get("service") or item.get("sid") or item.get("serviceName") or item.get("sender") or item.get("cli") or "").strip()
            country = str(item.get("country") or item.get("country_name") or item.get("countryName") or "").strip()
            range_pref = str(item.get("range") or item.get("range_prefix") or item.get("rangePrefix") or "").strip()
            otp = str(item.get("otp") or item.get("otp_code") or item.get("code") or "").strip()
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

    return new_cnt, dup_cnt


def poll_single_panel(panel_row: Dict[str, Any]) -> Dict[str, Any]:
    pid = int(panel_row["id"])
    ptype = canonical_panel_type(panel_row.get("type"))
    if ptype == "Manual Panel":
        return {"ok": True, "fetched": 0, "new": 0, "dup": 0, "duration": 0.0}

    candidates = _panel_poll_candidates(panel_row)
    if not candidates:
        return {"ok": False, "error": "No console/SMS endpoint configured"}

    headers = _build_panel_headers(panel_row)
    con_mode = int(panel_row.get("console_feed") if panel_row.get("console_feed") is not None else 1)

    res: Dict[str, Any] = {"ok": False, "error": "Poll failed"}
    all_records: List[Any] = []
    any_success = False
    total_dur = 0.0

    # For VoltX / Stex when Console+OTP (1), poll /success-otp and /console if needed so both OTPs & console stream
    for idx, ep in enumerate(candidates):
        target_url = _resolve_api_panel_url(ep, panel_row) if ptype == "API Panel" else ep
        r = _http_get_json(target_url, headers=headers, timeout=12, panel=panel_row)
        total_dur += float(r.get("duration") or 0.0)
        if r.get("ok"):
            any_success = True
            res = r
            recs = _extract_console_records(r)
            all_records.extend(recs)
            # For non-VoltX panels or when console_feed != 1, stop on first working endpoint that yields records
            if ptype not in ("VoltX Panel", "VoltX SMS API", "Stex Panel") and recs:
                break
            if ptype in ("VoltX Panel", "VoltX SMS API", "Stex Panel") and con_mode != 1 and recs:
                break
            # If mode == 1 and first endpoint already had many records and no console_ep needed?
            # Still poll the 2nd endpoint (console) if 1st was success-otp and returned 0 records
            if idx == 0 and recs and ptype in ("VoltX Panel", "VoltX SMS API", "Stex Panel") and con_mode == 1 and len(candidates) > 1:
                # Only skip /console if /success-otp already returned records and we want fast poll;
                # actually checking /console when 0 OTP records makes live console mirror smoothly!
                if len(recs) > 0:
                    continue
        else:
            if not any_success:
                res = r

    now = int(time.time())
    if not any_success:
        err_msg = str(res.get("error") or "Poll failed")
        with _DB_LOCK:
            conn = get_conn()
            try:
                conn.execute(
                    "UPDATE panels SET last_poll_at = ?, last_poll_duration = ?, last_error = ? WHERE id = ?",
                    (now, round(total_dur, 3), err_msg[:400], pid),
                )
                conn.commit()
            finally:
                conn.close()
        return res

    fetched = len(all_records)
    with _DB_LOCK:
        conn = get_conn()
        try:
            new_cnt, dup_cnt = _ingest_records(conn, pid, panel_row, all_records)
            conn.execute(
                """
                UPDATE panels
                SET last_poll_at = ?, last_poll_duration = ?, last_records_count = ?,
                    total_fetched = total_fetched + ?, total_new = total_new + ?,
                    total_dup = total_dup + ?, last_error = ''
                WHERE id = ?
                """,
                (now, round(total_dur, 3), fetched, fetched, new_cnt, dup_cnt, pid),
            )
            conn.commit()
        finally:
            conn.close()

    if new_cnt > 0:
        bump_sse_version()

    return {"ok": True, "fetched": fetched, "new": new_cnt, "dup": dup_cnt, "duration": round(total_dur, 3)}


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

    due = [p for p in panels if _panel_poll_candidates(p) and (now - int(p.get("last_poll_at") or 0)) >= min_age]
    if not due:
        return 0
    polled = 0
    with ThreadPoolExecutor(max_workers=min(4, len(due)), thread_name_prefix="mrs-refresh") as pool:
        futs = [pool.submit(poll_single_panel, p) for p in due]
        for f in futs:
            try:
                f.result(timeout=10)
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
    num_keys = (num_col, "number", "phone", "phoneNumber", "phone_number", "msisdn", "tel", "num")
    if isinstance(data, dict):
        for k in num_keys:
            if data.get(k):
                _add(str(data[k]), str(data.get("platform") or data.get("service") or ""), str(data.get("country") or ""), str(data.get("range") or ""))
        for container in ("data", "claim", "result", "rental", "order"):
            sub = data.get(container)
            if isinstance(sub, dict):
                for k in num_keys:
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
            val = ""
            for k in num_keys:
                if it.get(k):
                    val = it[k]
                    break
            if val:
                _add(str(val), str(it.get("platform") or it.get("service") or ""), str(it.get("country") or ""), str(it.get("range") or ""))
        elif isinstance(it, (list, tuple)) and len(it) > num_idx:
            _add(str(it[num_idx]))

    if not out:
        raw_text = str(res.get("raw_text") or "")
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
    ptype = canonical_panel_type(panel_row.get("type"))
    if ptype == "Manual Panel":
        return {"ok": False, "error": f"Panel '{panel_row.get('name')}' is a Manual Panel (local stock only)."}

    raw_url = _panel_getnum_endpoint(panel_row)
    if not raw_url:
        return {"ok": False, "error": f"Panel '{panel_row.get('name')}' has no Base URL / Get-Num endpoint configured."}

    eff_service = (service or str(panel_row.get("slvn_service") or "")).strip()
    eff_country = (country or str(panel_row.get("slvn_country") or "")).strip()
    eff_range = (rng or "").strip()
    if ptype == "FastX Panel" and eff_range.upper().startswith("X/"):
        eff_range = eff_range[2:].strip()
    if not eff_range and eff_country:
        eff_range = _country_to_prefix(eff_country)

    num_col = str(panel_row.get("num_col_name") or "number")
    num_idx = max(0, int(panel_row.get("num_col_idx") or 0))
    headers = _build_panel_headers(panel_row)

    res: Dict[str, Any] = {"ok": False, "error": "Get-Num failed"}
    extracted: List[Dict[str, str]] = []

    if ptype == "SL Virtual Number":
        rent_body: Dict[str, Any] = {}
        if eff_service:
            rent_body["service"] = eff_service
        iso = _country_to_iso2(eff_country)
        if iso:
            rent_body["countryCode"] = iso
        tag_or_prefix = eff_range or str(panel_row.get("slvn_tag") or "").strip()
        if tag_or_prefix:
            if re.search(r"[A-Za-z]", tag_or_prefix):
                rent_body["tag"] = tag_or_prefix
            else:
                rent_body["rangePrefix"] = re.sub(r"[^\d]", "", tag_or_prefix)
        if count > 1:
            rent_body["count"] = count
        post_headers = _build_panel_headers(panel_row, {"Content-Type": "application/json"})
        res = _http_get_json(raw_url, headers=post_headers, timeout=10, method="POST", body_bytes=json.dumps(rent_body).encode("utf-8"), panel=panel_row)
        if res.get("ok"):
            extracted = _extract_numbers_from_response(res, num_col=num_col, num_idx=num_idx)

    elif ptype in ("VoltX Panel", "VoltX SMS API", "Stex Panel"):
        rid_val = eff_range or str(panel_row.get("slvn_tag") or "").strip() or eff_country
        rid_clean = rid_val.rstrip("Xx*") if rid_val else ""
        rid_candidates = [rid_val] + ([rid_clean] if rid_clean and rid_clean != rid_val else [])
        json_hdrs = _build_panel_headers(panel_row, {"Content-Type": "application/json"})
        form_hdrs = _build_panel_headers(panel_row, {"Content-Type": "application/x-www-form-urlencoded"})

        def _voltx_attempts() -> List[Tuple[str, str, Dict[str, str], Optional[bytes]]]:
            tries: List[Tuple[str, str, Dict[str, str], Optional[bytes]]] = []
            for rv in rid_candidates or [""]:
                body_j = json.dumps({"rid": rv} if rv else {"service": eff_service, "country": eff_country}).encode("utf-8")
                body_f = urllib.parse.urlencode({"rid": rv} if rv else {"service": eff_service, "country": eff_country}).encode("utf-8")
                get_u = _format_panel_url(raw_url, panel_row, {"rid": rv, "service": eff_service, "country": eff_country, "range": rv})
                if ptype == "VoltX SMS API":
                    tries.append(("POST", raw_url, form_hdrs, body_f))
                    tries.append(("POST", raw_url, json_hdrs, body_j))
                else:
                    tries.append(("POST", raw_url, json_hdrs, body_j))
                    tries.append(("POST", raw_url, form_hdrs, body_f))
                tries.append(("GET", get_u, headers, None))
            return tries

        for mth, ep_u, hdrs, bbytes in _voltx_attempts():
            r_try = _http_get_json(ep_u, headers=hdrs, timeout=10, method=mth, body_bytes=bbytes, panel=panel_row)
            if not res.get("ok"):
                res = r_try
            if r_try.get("ok"):
                cand_nums = _extract_numbers_from_response(r_try, num_col=num_col, num_idx=num_idx)
                if cand_nums:
                    res = r_try
                    extracted = cand_nums
                    break
                if res.get("status") != 200 or not extracted:
                    res = r_try

    elif ptype in ("FastX Panel", "Nexa Panel"):
        post_body: Dict[str, Any] = {}
        if eff_service:
            post_body["service"] = eff_service
        if eff_country:
            post_body["country"] = eff_country
        if eff_range:
            post_body["range"] = eff_range
        if count > 1:
            post_body["count"] = count
        post_headers = _build_panel_headers(panel_row, {"Content-Type": "application/json"})
        res = _http_get_json(raw_url, headers=post_headers, timeout=10, method="POST", body_bytes=json.dumps(post_body).encode("utf-8"), panel=panel_row)
        if res.get("ok"):
            extracted = _extract_numbers_from_response(res, num_col=num_col, num_idx=num_idx)
        if not extracted and res.get("status") in (200, 400, 404, 405, 422):
            params = {"service": eff_service, "country": eff_country, "range": eff_range, "count": str(max(1, count))}
            get_url = _format_panel_url(raw_url, panel_row, params)
            res2 = _http_get_json(get_url, headers=headers, timeout=10, method="GET", panel=panel_row)
            if res2.get("ok"):
                extracted = _extract_numbers_from_response(res2, num_col=num_col, num_idx=num_idx)
                if extracted:
                    res = res2

    else:
        # API Panel -> supports /getnumber, /getnum, custom template, GET + POST JSON
        root = _api_panel_root(panel_row)
        ep_cands = [raw_url]
        if root and not panel_row.get("getnum_url"):
            for sfx in ("/getnumber", "/getnum"):
                u_sfx = f"{root}{sfx}"
                if u_sfx not in ep_cands:
                    ep_cands.append(u_sfx)

        params = {
            "service": eff_service,
            "country": eff_country,
            "range": eff_range,
            "count": str(max(1, count)),
        }
        post_headers = _build_panel_headers(panel_row, {"Content-Type": "application/json"})
        for ep in ep_cands:
            base_ep = _resolve_api_panel_url(ep, panel_row)
            get_u = _format_panel_url(base_ep, panel_row, params)
            r_get = _http_get_json(get_u, headers=headers, timeout=10, method="GET", panel=panel_row)
            if not res.get("ok"):
                res = r_get
            if r_get.get("ok"):
                extracted = _extract_numbers_from_response(r_get, num_col=num_col, num_idx=num_idx)
                if extracted:
                    res = r_get
                    break
            if r_get.get("status") in (200, 400, 405, 422):
                payload = json.dumps({
                    "service": eff_service,
                    "country": eff_country,
                    "range": eff_range,
                    "prefix": eff_range,
                    "count": max(1, count),
                }).encode("utf-8")
                r_post = _http_get_json(base_ep, headers=post_headers, timeout=10, method="POST", body_bytes=payload, panel=panel_row)
                if r_post.get("ok"):
                    extracted = _extract_numbers_from_response(r_post, num_col=num_col, num_idx=num_idx)
                    if extracted:
                        res = r_post
                        break

    if not res.get("ok"):
        err_msg = str(res.get("error") or "Panel API request failed")
        log_error("panel_getnum", f"[{panel_row.get('name')}] Get-Num failed", err_msg)
        return {"ok": False, "error": f"{panel_row.get('name')}: {err_msg}"}

    if not extracted:
        msg = ""
        if isinstance(res.get("data"), dict):
            msg = str(res["data"].get("error") or res["data"].get("message") or res["data"].get("msg") or "")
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
    ptype = canonical_panel_type(panel_row.get("type"))
    if ptype == "Manual Panel":
        return {"ok": True, "message": "Manual Panel uses local stock (no remote API required)."}
    candidates = _panel_poll_candidates(panel_row)
    la = _panel_liveaccess_endpoint(panel_row)
    if la and la not in candidates:
        candidates.append(la)
    if not candidates:
        return {"ok": False, "message": "Panel has no Base URL / API URL configured."}

    headers = _build_panel_headers(panel_row)
    last_res: Dict[str, Any] = {"ok": False, "error": "Connection failed"}
    for ep in candidates:
        url = _resolve_api_panel_url(ep, panel_row) if ptype == "API Panel" else ep
        res = _http_get_json(url, headers=headers, timeout=8, panel=panel_row)
        if res.get("ok"):
            recs = _extract_console_records(res)
            return {
                "ok": True,
                "message": f"Connected to {url} (HTTP {res.get('status')}) in {res.get('duration')}s · {len(recs)} record(s) readable.",
            }
        last_res = res
    return {"ok": False, "message": f"Connection failed: {last_res.get('error')}"}


def test_otp_pipeline(panel_row: Dict[str, Any]) -> Dict[str, Any]:
    sample_sms = "Your Facebook verification code is 482910"
    otp = extract_otp_from_text(sample_sms)
    plat = detect_platform_from_text(sample_sms)
    return {
        "ok": True,
        "message": f"Pipeline OK · Parsed platform={plat}, otp={otp}, seen_cache={seen_cache_size()} entries.",
    }


def test_panel_getnum(panel_row: Dict[str, Any]) -> Dict[str, Any]:
    ptype = canonical_panel_type(panel_row.get("type"))
    if ptype == "Manual Panel":
        with _DB_LOCK:
            conn = get_conn()
            try:
                cnt = conn.execute(
                    "SELECT COUNT(*) FROM numbers_inventory WHERE panel_id = ? AND status = 'available'",
                    (int(panel_row["id"]),),
                ).fetchone()[0]
            finally:
                conn.close()
        return {"ok": True, "message": f"Local inventory ready ({cnt} available numbers for this panel)."}
    url = _panel_getnum_endpoint(panel_row)
    if not url:
        return {"ok": False, "message": "Set Base URL and API Key first."}
    res = fetch_number_from_panel(panel_row, service=str(panel_row.get("slvn_service") or ""), country=str(panel_row.get("slvn_country") or ""))
    if res.get("ok"):
        sample = res["numbers"][0]["phone_number"]
        return {"ok": True, "message": f"Get-Num API OK in {res.get('duration')}s · Sample number: {sample}"}
    return {"ok": False, "message": f"Get-Num check: {res.get('error')}"}


def sync_panel_ranges(panel_row: Dict[str, Any]) -> Dict[str, Any]:
    pid = int(panel_row["id"])
    ptype = canonical_panel_type(panel_row.get("type"))
    if ptype == "Manual Panel":
        return {"ok": False, "message": "Manual Panel uses local stock — no remote ranges to sync."}

    url = _panel_liveaccess_endpoint(panel_row)
    if not url:
        return {"ok": False, "message": "Set Base URL or LiveAccess URL before syncing ranges."}
    if ptype == "API Panel":
        url = _resolve_api_panel_url(url, panel_row)
    headers = _build_panel_headers(panel_row)
    res = _http_get_json(url, headers=headers, timeout=10, panel=panel_row)
    if not res.get("ok") and not panel_row.get("liveaccess_url"):
        b = _api_panel_root(panel_row) if ptype == "API Panel" else _clean_base_url(str(panel_row.get("base_url") or ""))
        if b:
            alt_url = f"{b}/liveaccess"
            if ptype == "API Panel":
                alt_url = _resolve_api_panel_url(alt_url, panel_row)
            if alt_url != url:
                res2 = _http_get_json(alt_url, headers=headers, timeout=10, panel=panel_row)
                if res2.get("ok"):
                    res = res2
                    url = alt_url
    if not res.get("ok"):
        return {"ok": False, "message": f"Range sync failed ({url}): {res.get('error')}"}

    def _expand_service_entry(sname: str, raw_rname: Any) -> Dict[str, str]:
        if isinstance(raw_rname, dict):
            rng_v = str(raw_rname.get("range") or raw_rname.get("prefix") or raw_rname.get("rangePrefix") or raw_rname.get("tag") or raw_rname.get("name") or "").strip()
            ctry_v = str(raw_rname.get("country") or raw_rname.get("countryName") or raw_rname.get("name") or "").strip()
            if not ctry_v and rng_v:
                ctry_v = _prefix_to_country(rng_v) or rng_v
            return {
                "service": sname,
                "country": ctry_v or "Global",
                "range": rng_v or sname,
                "iso": str(raw_rname.get("iso") or raw_rname.get("countryCode") or "").strip(),
            }
        rtxt = str(raw_rname or "").strip()
        if re.search(r"^\+?\d[\dXx*]{2,}$", rtxt):
            inferred = _prefix_to_country(rtxt)
            return {"service": sname, "country": inferred or rtxt, "range": rtxt, "iso": ""}
        return {"service": sname, "country": rtxt or "Global", "range": _country_to_prefix(rtxt) or rtxt, "iso": ""}

    data = res.get("data")
    items: List[Any] = []
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        svc_containers = [data]
        if isinstance(data.get("data"), dict):
            svc_containers.insert(0, data["data"])

        for cont in svc_containers:
            if isinstance(cont.get("services"), list):
                for sitem in cont["services"]:
                    if isinstance(sitem, dict) and isinstance(sitem.get("ranges"), list):
                        sname = str(sitem.get("sid") or sitem.get("service") or sitem.get("name") or "SMS").strip()
                        for rname in sitem["ranges"]:
                            items.append(_expand_service_entry(sname, rname))
                    else:
                        items.append(sitem)
                if items:
                    break
            elif isinstance(cont.get("services"), dict):
                for sname, svals in cont["services"].items():
                    if isinstance(svals, list):
                        for rname in svals:
                            items.append(_expand_service_entry(sname, rname))
                if items:
                    break

        if not items:
            for cont in svc_containers:
                for k in ("ranges", "data", "items", "aaData", "records", "availableServices"):
                    if isinstance(cont.get(k), list):
                        items = cont[k]
                        break
                if items:
                    break
        if not items:
            for k, v in data.items():
                if k in ("ok", "success", "status", "message", "msg", "error", "raw", "meta") or not isinstance(v, list):
                    continue
                for rname in v:
                    items.append(_expand_service_entry(k, rname))

    now = int(time.time())
    synced = 0
    with _DB_LOCK:
        conn = get_conn()
        try:
            for item in items[:2000]:
                if isinstance(item, dict):
                    svc = str(
                        item.get("service")
                        or item.get("serviceName")
                        or item.get("service_name")
                        or item.get("platform")
                        or item.get("sid")
                        or panel_row.get("slvn_service")
                        or "WhatsApp"
                    ).strip()
                    rng = str(
                        item.get("range")
                        or item.get("range_prefix")
                        or item.get("rangePrefix")
                        or item.get("prefix")
                        or item.get("tag")
                        or ""
                    ).strip()
                    ctry = str(
                        item.get("country")
                        or item.get("countryName")
                        or item.get("country_name")
                        or ""
                    ).strip()
                    if not ctry and rng:
                        ctry = _prefix_to_country(rng) or rng
                    if not ctry:
                        ctry = str(panel_row.get("slvn_country") or "Global").strip()
                    iso = str(item.get("iso") or item.get("countryCode") or item.get("country_iso") or "").strip().upper()[:8]
                elif isinstance(item, (list, tuple)) and len(item) >= 3:
                    svc = str(item[0]).strip() or "WhatsApp"
                    ctry = str(item[1]).strip() or "Global"
                    rng = str(item[2]).strip()
                    iso = str(item[3]).strip().upper()[:8] if len(item) > 3 else ""
                else:
                    continue

                if svc.upper().startswith("ANY"):
                    continue
                if svc and (rng or ctry):
                    conn.execute(
                        "INSERT OR IGNORE INTO panel_services (panel_id, service_name, country_name, country_iso, range_prefix, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                        (pid, svc, ctry, iso, rng or ctry, now),
                    )
                    synced += 1
            conn.commit()
        finally:
            conn.close()

    _LAST_RANGE_SYNC_AT[pid] = now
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
                if _panel_poll_candidates(p) and (now - int(p.get("last_poll_at") or 0)) >= max(2, int(p.get("poll_interval") or default_interval))
            ]
            if due:
                futures = [pool.submit(poll_single_panel, p) for p in due]
                for f in futures:
                    try:
                        f.result(timeout=20)
                    except Exception as exc:
                        log_error("pull_worker", "Panel poll error", str(exc))

            # Auto-sync ranges every 5 minutes for panels with a liveaccess endpoint
            for p in panels:
                pid = int(p["id"])
                if _panel_liveaccess_endpoint(p) and (now - _LAST_RANGE_SYNC_AT.get(pid, 0)) >= 300:
                    _LAST_RANGE_SYNC_AT[pid] = now
                    pool.submit(sync_panel_ranges, p)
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
