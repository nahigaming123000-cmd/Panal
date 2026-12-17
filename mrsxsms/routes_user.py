import datetime
import json
import re
import time
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

from .db import (
    _DB_LOCK,
    effective_user_rate,
    expire_stale_claims,
    get_all_settings,
    get_conn,
    get_setting,
    get_sse_version,
    hash_password,
    verify_password,
)
from .routes_public import allocate_number_for_user
from .ui import esc, money, render_shell
from .worker import _panel_liveaccess_endpoint, poll_active_panels_now, sync_panel_ranges


USER_NAV = [
    ("Dialer Panel", [
        ("/dashboard", "&#9635;", "Dashboard", False),
        ("/getnum", "#", "Get Number", False),
        ("/console", "&gt;_", "Console", False),
    ]),
    ("Account", [
        ("/payment", "&#128179;", "Payment", False),
        ("/profile", "&#9786;", "Profile", False),
        ("/logout", "&#9211;", "Logout", True),
    ]),
]


def _user_shell(user, s: Dict[str, str], title: str, active: str, content: str, extra_js: str = "") -> str:
    extra_sections = list(USER_NAV)
    if user["role"] == "admin":
        extra_sections.insert(0, ("Admin", [("/admin", "&#9881;", "Admin Panel", False)]))
    return render_shell(
        title=title,
        subtitle=s.get("brand_name", "MRS X SMS"),
        brand_name=s.get("brand_name", "MRS X SMS"),
        brand_logo=s.get("brand_logo", "/assets/mrs-logo.svg"),
        panel_subtitle="Number Management",
        accent="green",
        nav_sections=extra_sections,
        active_href=active,
        content_html=content,
        balance_usdt=float(user["balance"]),
        role_badge=user["username"],
        show_dev_cta=True,
        extra_js=extra_js,
    )


def handle_dashboard(user) -> Tuple[int, Dict[str, str], str]:
    conn = get_conn()
    try:
        s = get_all_settings(conn)
    finally:
        conn.close()

    notice_html = ""
    if s.get("notice_enabled") == "1" and s.get("notice_text"):
        try:
            spd = max(6, min(120, int(float(s.get("notice_speed", "24") or 24))))
        except ValueError:
            spd = 24
        notice_html = f"""
        <div class="notice-bar">
          <span class="badge badge-info">Notice</span>
          <div class="notice-viewport"><div class="notice-track" style="--notice-dur:{spd}s;">{esc(s['notice_text'])}</div></div>
        </div>"""

    popup_html = ""
    if s.get("popup_enabled") == "1" and s.get("popup_title"):
        popup_html = f"""
        <div class="modal-backdrop" id="welcomeModal">
          <div class="modal-box">
            <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:8px;">
              <h3 style="font-size:18px;font-weight:800;">{esc(s.get('popup_title'))}</h3>
              <button type="button" class="btn btn-sm" onclick="closeWelcome()">Close</button>
            </div>
            <p style="font-size:13.5px;color:var(--text2);margin-bottom:16px;">{esc(s.get('popup_message'))}</p>
            <div style="display:flex;gap:10px;justify-content:flex-end;">
              <button type="button" class="btn" onclick="closeWelcome()">Close</button>
              <a href="{esc(s.get('popup_link') or '#')}" target="_blank" rel="noopener" class="btn btn-primary">{esc(s.get('popup_button') or 'Join Channel')}</a>
            </div>
          </div>
        </div>"""

    content = f"""
    {notice_html}
    {popup_html}
    <div class="section-head">
      <div>
        <h1>Welcome back, {esc(user['username'])} &#10084;</h1>
        <p>Live earnings, SMS throughput, and top performing services</p>
      </div>
      <a href="/getnum" class="btn btn-primary"># Get Number</a>
    </div>

    <div class="stats-grid">
      <div class="scard">
        <div class="scard-label">Today Revenue</div>
        <div class="scard-value" id="statTodayRev">$0.0000</div>
        <div class="scard-sub" id="statTodayRevSub">0 SMS received today</div>
      </div>
      <div class="scard">
        <div class="scard-label">Today SMS</div>
        <div class="scard-value" id="statTodaySms">0</div>
        <div class="scard-sub">Since midnight today &middot; live</div>
      </div>
      <div class="scard">
        <div class="scard-label">Yesterday Revenue</div>
        <div class="scard-value" id="statYestRev">$0.0000</div>
        <div class="scard-sub" id="statYestRevSub">0 SMS received yesterday</div>
      </div>
      <div class="scard">
        <div class="scard-label">Yesterday SMS</div>
        <div class="scard-value" id="statYestSms">0</div>
        <div class="scard-sub">Full day yesterday</div>
      </div>
    </div>

    <div class="grid-2">
      <div class="card">
        <div class="card-header">
          <div>
            <div class="card-title">Hourly Traffic</div>
            <div class="card-sub">Today's SMS activity since midnight &mdash; live</div>
          </div>
          <span class="badge badge-ok">Live</span>
        </div>
        <div id="hourlyChart" style="display:flex;align-items:flex-end;gap:4px;height:170px;padding-top:16px;"></div>
      </div>
      <div class="card">
        <div class="card-header">
          <div>
            <div class="card-title">Your Top Performers</div>
            <div class="card-sub">Platforms ranked by delivered OTPs</div>
          </div>
        </div>
        <div id="topPerformers"><div style="padding:28px;text-align:center;color:var(--muted);">No received SMS yet</div></div>
      </div>
    </div>
    """

    js = r"""
    function closeWelcome(){
      var m=document.getElementById('welcomeModal');
      if(m) m.classList.remove('open');
      try{ sessionStorage.setItem('mrs_welcome_seen','1'); }catch(e){}
    }
    (function(){
      var m=document.getElementById('welcomeModal');
      try{
        if(m && !sessionStorage.getItem('mrs_welcome_seen')) m.classList.add('open');
      }catch(e){}
    })();
    function money(v){ return '$' + Number(v||0).toFixed(4); }
    function renderHourly(buckets){
      var host=document.getElementById('hourlyChart');
      if(!host) return;
      var max=1;
      buckets.forEach(function(b){ if(b.count>max) max=b.count; });
      host.innerHTML = buckets.map(function(b){
        var pct=Math.max(4, Math.round((b.count/max)*100));
        return '<div title="'+b.hour+':00 — '+b.count+' SMS" style="flex:1;display:flex;flex-direction:column;align-items:center;gap:4px;height:100%;justify-content:flex-end;">'
          + '<div style="width:100%;height:'+pct+'%;background:linear-gradient(180deg,var(--accent),rgba(var(--accent-rgb),.3));border-radius:4px 4px 0 0;min-height:4px;"></div>'
          + '<span style="font-size:9px;color:var(--muted);">'+(b.hour%4===0?b.hour:'')+'</span>'
          + '</div>';
      }).join('');
    }
    function renderPerformers(rows){
      var host=document.getElementById('topPerformers');
      if(!host) return;
      if(!rows || !rows.length){
        host.innerHTML='<div style="padding:28px;text-align:center;color:var(--muted);">No received SMS yet</div>';
        return;
      }
      host.innerHTML = rows.map(function(r, i){
        return '<div style="display:flex;align-items:center;justify-content:space-between;padding:9px 10px;border-bottom:1px solid var(--border);">'
          + '<div style="display:flex;align-items:center;gap:10px;"><span class="badge badge-info">#'+(i+1)+'</span><strong>'+r.platform+'</strong></div>'
          + '<div style="display:flex;align-items:center;gap:14px;"><span style="color:var(--muted);font-size:12px;">'+r.received+' OTPs</span><span class="mono" style="color:var(--accent);font-weight:800;">'+money(r.revenue)+'</span></div>'
          + '</div>';
      }).join('');
    }
    async function refreshDashboard(){
      try{
        var r = await fetch('/api/dashboard_stats.php', {cache:'no-store'});
        var d = await r.json();
        if(!d.ok) return;
        document.getElementById('statTodayRev').textContent = money(d.today_revenue);
        document.getElementById('statTodayRevSub').textContent = d.today_received + ' SMS received today';
        document.getElementById('statTodaySms').textContent = d.today_received;
        document.getElementById('statYestRev').textContent = money(d.yesterday_revenue);
        document.getElementById('statYestRevSub').textContent = d.yesterday_received + ' SMS received yesterday';
        document.getElementById('statYestSms').textContent = d.yesterday_received;
        var hb=document.getElementById('headerBalanceVal');
        if(hb) hb.textContent = money(d.balance);
        renderHourly(d.hourly||[]);
        renderPerformers(d.top_performers||[]);
      }catch(e){}
    }
    refreshDashboard();
    setInterval(refreshDashboard, 2500);
    """
    return 200, {"Content-Type": "text/html; charset=utf-8"}, _user_shell(user, s, "Dashboard", "/dashboard", content, js)


def handle_getnum(user) -> Tuple[int, Dict[str, str], str]:
    conn = get_conn()
    try:
        s = get_all_settings(conn)
    finally:
        conn.close()

    last_range = esc(user["last_range"] or "")
    content = f"""
    <div class="section-head">
      <div>
        <h1># Get Number</h1>
        <p>Allocate numbers &amp; watch live OTPs &mdash; real-time auto-update</p>
      </div>
      <div style="display:flex;align-items:center;gap:8px;">
        <span class="badge badge-ok" id="sseBadge">Live</span>
        <button type="button" class="btn btn-sm" onclick="manualRefresh()">Refresh</button>
        <span class="badge badge-warn"><span id="waitingCount">0</span>&nbsp;waiting</span>
      </div>
    </div>

    <div class="card">
      <div class="tabs">
        <button type="button" id="tab-range" class="tab-btn" onclick="switchRngTab('range')">RANGE</button>
        <button type="button" id="tab-access" class="tab-btn active" onclick="switchRngTab('access')">ACCESS</button>
      </div>

      <div id="rng-panel-range" style="display:none;">
        <div class="form-label" style="margin-bottom:6px;">Enter Number Range</div>
        <div style="display:flex;gap:10px;flex-wrap:wrap;margin-bottom:12px;">
          <input type="text" id="rangeInput" class="form-input mono" value="{last_range}" placeholder="e.g. 88017 or +22899" style="flex:1;min-width:200px;"/>
          <button type="button" id="allocBtn" class="btn btn-primary" onclick="allocateNumberRange()">Get Number</button>
        </div>
        <div style="display:flex;gap:16px;flex-wrap:wrap;">
          <label style="display:flex;align-items:center;gap:6px;font-size:13px;color:var(--text2);cursor:pointer;">
            <input type="checkbox" id="natRange" onchange="onFormatChange(this)"/> National Format
          </label>
          <label style="display:flex;align-items:center;gap:6px;font-size:13px;color:var(--text2);cursor:pointer;">
            <input type="checkbox" id="remPlusRange" onchange="onFormatChange(this)"/> Remove (+)
          </label>
        </div>
      </div>

      <div id="rng-panel-access">
        <div class="grid-2" style="margin-bottom:12px;">
          <div>
            <div class="form-label" style="margin-bottom:6px;">SERVICE</div>
            <select id="accessServiceSelect" class="form-select" onchange="onAccessServiceChange()">
              <option value="">Loading services...</option>
            </select>
          </div>
          <div>
            <div class="form-label" style="margin-bottom:6px;">COUNTRY</div>
            <select id="accessCountrySelect" class="form-select" onchange="onAccessCountryChange()">
              <option value="">&mdash; Select a service first &mdash;</option>
            </select>
          </div>
        </div>
        <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;">
          <div style="display:flex;gap:16px;flex-wrap:wrap;">
            <label style="display:flex;align-items:center;gap:6px;font-size:13px;color:var(--text2);cursor:pointer;">
              <input type="checkbox" id="natAccess" onchange="onFormatChange(this)"/> National Format
            </label>
            <label style="display:flex;align-items:center;gap:6px;font-size:13px;color:var(--text2);cursor:pointer;">
              <input type="checkbox" id="remPlusAccess" onchange="onFormatChange(this)"/> Remove (+)
            </label>
          </div>
          <button type="button" id="access-get-btn" class="btn btn-primary" onclick="allocateNumberAccess()">Get Number</button>
        </div>
      </div>
    </div>

    <div class="card">
      <div class="card-header">
        <div class="card-title">Allocated</div>
        <button type="button" class="btn btn-sm" onclick="manualRefresh()">Refresh</button>
      </div>
      <div class="tabs" style="margin-bottom:12px;">
        <button type="button" class="tab-btn active" id="pill-all" onclick="setStatusFilter('', this)">All Show</button>
        <button type="button" class="tab-btn" id="pill-success" onclick="setStatusFilter('success', this)"><span id="cntSuccess">0</span> success</button>
        <button type="button" class="tab-btn" id="pill-failed" onclick="setStatusFilter('failed', this)"><span id="cntFailed">0</span> failed</button>
        <button type="button" class="tab-btn" id="pill-pending" onclick="setStatusFilter('pending', this)"><span id="cntPending">0</span> pending</button>
      </div>
      <div id="numBody" style="display:flex;flex-direction:column;gap:8px;"></div>
      <div style="display:flex;align-items:center;justify-content:space-between;margin-top:14px;">
        <button type="button" class="btn btn-sm" id="pgPrevLink" onclick="pgNav(-1)">Prev</button>
        <span style="font-size:12.5px;color:var(--text2);" id="pgLabel">Page 1 of 1</span>
        <button type="button" class="btn btn-sm" id="pgNextLink" onclick="pgNav(1)">Next</button>
      </div>
    </div>
    """

    js = r"""
    var _accessServices = [];
    var _curPage = 1;
    var _totalPages = 1;
    var _curStatus = '';
    var _rowsCache = [];

    function escH(s){ var d=document.createElement('div'); d.textContent=String(s||''); return d.innerHTML; }
    function switchRngTab(name){
      var rp=document.getElementById('rng-panel-range'), ap=document.getElementById('rng-panel-access');
      var tr=document.getElementById('tab-range'), ta=document.getElementById('tab-access');
      if(name==='range'){
        rp.style.display='block'; ap.style.display='none';
        tr.classList.add('active'); ta.classList.remove('active');
      }else{
        rp.style.display='none'; ap.style.display='block';
        ta.classList.add('active'); tr.classList.remove('active');
      }
    }
    function onFormatChange(el){
      var nr=document.getElementById('natRange'), na=document.getElementById('natAccess');
      var rr=document.getElementById('remPlusRange'), ra=document.getElementById('remPlusAccess');
      if(el===nr) na.checked=nr.checked;
      else if(el===na) nr.checked=na.checked;
      if(el===rr) ra.checked=rr.checked;
      else if(el===ra) rr.checked=ra.checked;
      var nat = nr.checked;
      var rem = rr.checked;
      try{ localStorage.setItem('mrs_nat', nat?'1':'0'); localStorage.setItem('mrs_remplus', rem?'1':'0'); }catch(e){}
      renderNumbers(_rowsCache);
    }
    (function(){
      try{
        var nat = localStorage.getItem('mrs_nat')==='1';
        var rem = localStorage.getItem('mrs_remplus')==='1';
        document.getElementById('natRange').checked = document.getElementById('natAccess').checked = nat;
        document.getElementById('remPlusRange').checked = document.getElementById('remPlusAccess').checked = rem;
      }catch(e){}
    })();
    function formatNumDisplay(raw){
      var nat = document.getElementById('natRange').checked;
      var rem = document.getElementById('remPlusRange').checked;
      var s = String(raw||'');
      if(rem) s = s.replace(/^\+/, '');
      else if(nat && s.startsWith('+') && s.length > 5) s = '0' + s.slice(3);
      return s;
    }
    async function loadAccessServices(){
      try{
        var r = await fetch('/api/liveaccess.php?ts=' + Date.now());
        var d = await r.json();
        _accessServices = d.services || [];
        var sel = document.getElementById('accessServiceSelect');
        if(!_accessServices.length){
          sel.innerHTML = '<option value="">No services configured yet (use RANGE or add in Admin)</option>';
          return;
        }
        sel.innerHTML = '<option value="">— Select Service —</option>' + _accessServices.map(function(s){
          return '<option value="'+escH(s.sid)+'">'+escH(s.sid)+'</option>';
        }).join('');
        var savedSvc = localStorage.getItem('aes_getnum_service') || '';
        var savedCountry = localStorage.getItem('aes_getnum_country') || '';
        if(savedSvc && _accessServices.some(function(x){return x.sid===savedSvc;})){
          sel.value = savedSvc;
          onAccessServiceChange(savedCountry);
        }
      }catch(e){}
    }
    function onAccessServiceChange(restoreCountry){
      var sid = document.getElementById('accessServiceSelect').value;
      try{ localStorage.setItem('aes_getnum_service', sid); }catch(e){}
      var csel = document.getElementById('accessCountrySelect');
      var svc = _accessServices.find(function(x){ return x.sid === sid; });
      if(!svc){
        csel.innerHTML = '<option value="">— Select a service first —</option>';
        return;
      }
      csel.innerHTML = '<option value="">— All Countries —</option>' + (svc.ranges||[]).map(function(c){
        return '<option value="'+escH(c)+'">'+escH(c)+'</option>';
      }).join('');
      if(restoreCountry && (svc.ranges||[]).includes(restoreCountry)) csel.value = restoreCountry;
    }
    function onAccessCountryChange(){
      var c = document.getElementById('accessCountrySelect').value;
      try{ localStorage.setItem('aes_getnum_country', c); }catch(e){}
    }
    async function allocateNumberRange(){
      var rng = document.getElementById('rangeInput').value.trim();
      var nat = document.getElementById('natRange').checked;
      var rem = document.getElementById('remPlusRange').checked;
      await fetch('/api/save_last_range.php', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({range:rng}) });
      var r = await fetch('/api/getnum.php', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({mode:'range', range:rng, national:nat, remove_plus:rem}) });
      var d = await r.json();
      if(!d.ok){ showToast(d.error || 'Could not allocate number', 'error'); return; }
      showToast('Number allocated: ' + d.claim.phone_number, 'success');
      fetchNumbers();
    }
    async function allocateNumberAccess(){
      var svc = document.getElementById('accessServiceSelect').value;
      var ctry = document.getElementById('accessCountrySelect').value;
      var nat = document.getElementById('natAccess').checked;
      var rem = document.getElementById('remPlusAccess').checked;
      var r = await fetch('/api/getnum.php', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({mode:'access', service:svc, country:ctry, national:nat, remove_plus:rem}) });
      var d = await r.json();
      if(!d.ok){ showToast(d.error || 'Could not allocate number', 'error'); return; }
      showToast('Number allocated: ' + d.claim.phone_number, 'success');
      fetchNumbers();
    }
    function setStatusFilter(st, el){
      _curStatus = st;
      _curPage = 1;
      document.querySelectorAll('#pill-all,#pill-success,#pill-failed,#pill-pending').forEach(function(b){ b.classList.remove('active'); });
      if(el) el.classList.add('active');
      fetchNumbers();
    }
    function pgNav(delta){
      var next = _curPage + delta;
      if(next < 1 || next > _totalPages) return;
      _curPage = next;
      fetchNumbers();
    }
    function renderNumbers(rows){
      var host = document.getElementById('numBody');
      if(!rows || !rows.length){
        host.innerHTML = '<div style="padding:26px;text-align:center;color:var(--muted);">No numbers allocated yet. Choose a Range or Service above and click Get Number.</div>';
        return;
      }
      var now = Math.floor(Date.now()/1000);
      host.innerHTML = rows.map(function(n){
        var disp = formatNumDisplay(n.phone_number);
        var stClass = n.status==='success'?'badge-success':(n.status==='failed'?'badge-failed':'badge-pending');
        var left = Math.max(0, Number(n.expires_at||0) - now);
        var mm = String(Math.floor(left/60)).padStart(2,'0'), ss = String(left%60).padStart(2,'0');
        var timerTxt = n.status==='pending' ? ('<span class="mono" style="font-size:11px;color:var(--warn);">'+mm+':'+ss+' left</span>') : '';
        var otpHtml = n.otp_code
          ? '<button type="button" class="btn btn-sm btn-success mono" onclick="copyText(\''+escH(n.otp_code)+'\',this)">OTP: '+escH(n.otp_code)+'</button>'
          : '<span style="font-size:12px;color:var(--muted);">Waiting SMS...</span>';
        var smsHtml = n.sms_text
          ? '<button type="button" class="btn btn-sm" onclick="copyText(\''+escH(n.sms_text)+'\',this)">Copy SMS</button>'
          : '';
        return '<div style="display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;padding:11px 14px;border-radius:12px;border:1px solid var(--border);background:rgba(255,255,255,.025);">'
          + '<div style="display:flex;flex-direction:column;gap:4px;">'
          + '<div style="display:flex;align-items:center;gap:8px;"><button type="button" class="btn btn-sm mono" onclick="copyText(\''+escH(disp)+'\',this)">'+escH(disp)+'</button><span class="badge '+stClass+'">'+escH(n.status)+'</span>'+timerTxt+'</div>'
          + '<div style="font-size:11.5px;color:var(--text2);">'+escH(n.platform||'SMS')+(n.country?' &middot; '+escH(n.country):'')+(n.range_prefix?' &middot; '+escH(n.range_prefix):'')+'</div>'
          + '</div>'
          + '<div style="display:flex;align-items:center;gap:8px;">'+otpHtml+smsHtml+'</div>'
          + '</div>';
      }).join('');
    }
    async function fetchNumbers(){
      try{
        var r = await fetch('/api/numbers_list.php?page='+_curPage+'&status='+encodeURIComponent(_curStatus), {cache:'no-store'});
        var d = await r.json();
        if(!d.ok) return;
        _rowsCache = d.numbers || [];
        _totalPages = Math.max(1, d.total_pages || 1);
        document.getElementById('cntSuccess').textContent = d.totals.success || 0;
        document.getElementById('cntFailed').textContent = d.totals.failed || 0;
        document.getElementById('cntPending').textContent = d.totals.pending || 0;
        document.getElementById('waitingCount').textContent = d.totals.pending || 0;
        document.getElementById('pgLabel').textContent = 'Page ' + _curPage + ' of ' + _totalPages;
        renderNumbers(_rowsCache);
        var hb=document.getElementById('headerBalanceVal');
        if(hb && d.balance !== undefined) hb.textContent = '$' + Number(d.balance).toFixed(4);
      }catch(e){}
    }
    function manualRefresh(){ fetchNumbers(); showToast('Refreshed', 'info'); }
    function initSSE(){
      if(typeof EventSource === 'undefined') return;
      var es = new EventSource('/api/numbers_stream.php');
      es.onmessage = function(){ fetchNumbers(); };
      es.onerror = function(){ document.getElementById('sseBadge').textContent='Polling'; };
    }
    loadAccessServices();
    fetchNumbers();
    initSSE();
    setInterval(fetchNumbers, 4000);
    setInterval(function(){ renderNumbers(_rowsCache); }, 1000);
    """
    return 200, {"Content-Type": "text/html; charset=utf-8"}, _user_shell(user, s, "Get Number", "/getnum", content, js)


def handle_console(user) -> Tuple[int, Dict[str, str], str]:
    conn = get_conn()
    try:
        s = get_all_settings(conn)
    finally:
        conn.close()

    hours = s.get("stats_reset_hours", "24")
    content = f"""
    <div class="section-head">
      <div>
        <h1>Live Console</h1>
        <p>Live stream mirrored directly from connected panels. Claim a number from any active range via Panel API.</p>
      </div>
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
        <span class="badge badge-ok">LIVE</span>
        <span class="role-chip mono" id="nextPollTxt">Next: 5s</span>
        <button type="button" class="btn btn-sm btn-primary" onclick="pollNow(true)">Refresh</button>
      </div>
    </div>

    <div class="card">
      <div class="card-header" style="margin-bottom:10px;">
        <div>
          <div class="card-title">Connected Panels &amp; Quick Get Number (API)</div>
          <div class="card-sub" id="livePanelsBar">Checking connected panels...</div>
        </div>
        <a href="/getnum" class="btn btn-sm">Open Get Number &rarr;</a>
      </div>
      <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
        <input type="text" id="conServiceInput" class="form-input" placeholder="Platform / Service (e.g. WhatsApp)" style="flex:1;min-width:170px;"/>
        <input type="text" id="conRangeInput" class="form-input mono" placeholder="Range / Prefix (e.g. +88017)" style="flex:1;min-width:170px;"/>
        <button type="button" class="btn btn-primary" id="conGetNumBtn" onclick="consoleGetNum()">Get Number</button>
      </div>
      <div id="conAllocResult" style="margin-top:10px;display:none;"></div>
    </div>

    <div class="grid-2">
      <div class="card">
        <div class="card-header">
          <div>
            <div class="card-title">Traffic Overview</div>
            <div class="card-sub">{esc(hours)}h cycle &middot; <span id="ovTotal">0</span> OTPs Delivered</div>
          </div>
        </div>
        <div id="trafficBars" style="display:flex;align-items:flex-end;gap:4px;height:140px;padding-top:10px;"></div>
      </div>
      <div class="card">
        <div class="card-header">
          <div>
            <div class="card-title">Network Distribution</div>
            <div class="card-sub">Platform performance &middot; <span id="netTotal">0</span> total</div>
          </div>
        </div>
        <div id="netDist" style="display:flex;flex-direction:column;gap:8px;"></div>
      </div>
    </div>

    <div class="card">
      <div class="card-header">
        <div class="card-title">Live Stream</div>
        <div class="tabs" style="margin:0;">
          <button type="button" class="tab-btn active" onclick="filterLogs('all', this)">Total: <span id="fAll">0</span></button>
          <button type="button" class="tab-btn" onclick="filterLogs('whatsapp', this)">WhatsApp: <span id="fWa">0</span></button>
          <button type="button" class="tab-btn" onclick="filterLogs('facebook', this)">Facebook: <span id="fFb">0</span></button>
          <button type="button" class="tab-btn" onclick="filterLogs('other', this)">Other: <span id="fOther">0</span></button>
        </div>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr><th>Panel / Platform</th><th>Range / Number</th><th>OTP / Message</th><th>Time</th><th>Get Num</th></tr>
          </thead>
          <tbody id="consoleTbody">
            <tr><td colspan="5" style="text-align:center;color:var(--muted);padding:24px;">Waiting for live console events from connected panels...</td></tr>
          </tbody>
        </table>
      </div>
    </div>
    """

    js = r"""
    var _allRows = [];
    var _filter = 'all';
    var _countdown = 5;
    function escH(s){ var d=document.createElement('div'); d.textContent=String(s||''); return d.innerHTML; }
    function filterLogs(mode, btn){
      _filter = mode;
      if(btn){
        btn.parentElement.querySelectorAll('.tab-btn').forEach(function(b){ b.classList.remove('active'); });
        btn.classList.add('active');
      }
      renderConsole();
    }
    async function consoleGetNum(svcArg, rngArg){
      var svc = svcArg !== undefined ? svcArg : document.getElementById('conServiceInput').value.trim();
      var rng = rngArg !== undefined ? rngArg : document.getElementById('conRangeInput').value.trim();
      if(svcArg !== undefined) document.getElementById('conServiceInput').value = svcArg;
      if(rngArg !== undefined) document.getElementById('conRangeInput').value = rngArg;
      var btn = document.getElementById('conGetNumBtn');
      if(btn){ btn.disabled = true; btn.textContent = 'Requesting...'; }
      try{
        var r = await fetch('/api/getnum.php', {
          method:'POST',
          headers:{'Content-Type':'application/json'},
          body:JSON.stringify({mode: rng?'range':'access', service: svc, range: rng})
        });
        var d = await r.json();
        var box = document.getElementById('conAllocResult');
        box.style.display = 'block';
        if(!d.ok){
          box.innerHTML = '<div class="alert alert-err" style="margin:0;">'+escH(d.error || 'Could not fetch number from panel API')+'</div>';
          showToast(d.error || 'Could not fetch number', 'error');
        }else{
          var num = d.claim.phone_number;
          box.innerHTML = '<div class="alert alert-ok" style="margin:0;display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;">'
            + '<span>Number received via Panel API: <strong class="mono">'+escH(num)+'</strong> ('+escH(d.claim.platform||'SMS')+')</span>'
            + '<div style="display:flex;gap:8px;"><button type="button" class="btn btn-sm" onclick="copyText(\''+escH(num)+'\',this)">Copy Number</button>'
            + '<a href="/getnum" class="btn btn-sm btn-primary">Track OTP in Get Number &rarr;</a></div></div>';
          showToast('Number allocated: ' + num, 'success');
        }
      }catch(e){
        showToast('Request failed', 'error');
      }finally{
        if(btn){ btn.disabled = false; btn.textContent = 'Get Number'; }
      }
    }
    function renderPanelsBar(panels){
      var bar = document.getElementById('livePanelsBar');
      if(!bar) return;
      if(!panels || !panels.length){
        bar.innerHTML = 'No active external panels streaming yet. Admin can connect one in Panel Management.';
        return;
      }
      bar.innerHTML = panels.map(function(p){
        var stCls = p.last_error ? 'badge-warn' : 'badge-ok';
        var info = p.last_error ? p.last_error : (p.total_new + ' new SMS');
        return '<span class="badge '+stCls+'" style="margin-right:6px;">'+escH(p.name)+' &middot; '+escH(info)+'</span>';
      }).join('');
    }
    function renderConsole(){
      var wa=0, fb=0, ot=0;
      var platMap = {};
      _allRows.forEach(function(r){
        var p = (r.platform||'Other').toLowerCase();
        if(p.includes('whatsapp')) wa++;
        else if(p.includes('facebook')) fb++;
        else ot++;
        var k = r.platform || 'Other';
        platMap[k] = (platMap[k]||0) + 1;
      });
      document.getElementById('ovTotal').textContent = _allRows.length;
      document.getElementById('netTotal').textContent = _allRows.length;
      document.getElementById('fAll').textContent = _allRows.length;
      document.getElementById('fWa').textContent = wa;
      document.getElementById('fFb').textContent = fb;
      document.getElementById('fOther').textContent = ot;

      var nd = document.getElementById('netDist');
      var entries = Object.entries(platMap).sort(function(a,b){ return b[1]-a[1]; });
      nd.innerHTML = entries.length ? entries.map(function(e){
        var pct = Math.round((e[1]/Math.max(1,_allRows.length))*100);
        return '<div><div style="display:flex;justify-content:space-between;font-size:12px;margin-bottom:3px;"><strong>'+escH(e[0])+'</strong><span>'+e[1]+' ('+pct+'%)</span></div>'
          + '<div style="height:6px;border-radius:4px;background:rgba(255,255,255,.08);overflow:hidden;"><div style="height:100%;width:'+pct+'%;background:var(--accent);"></div></div></div>';
      }).join('') : '<div style="color:var(--muted);font-size:12px;">No traffic yet</div>';

      var filtered = _allRows.filter(function(r){
        var p = (r.platform||'').toLowerCase();
        if(_filter==='whatsapp') return p.includes('whatsapp');
        if(_filter==='facebook') return p.includes('facebook');
        if(_filter==='other') return !p.includes('whatsapp') && !p.includes('facebook');
        return true;
      });
      var tb = document.getElementById('consoleTbody');
      if(!filtered.length){
        tb.innerHTML = '<tr><td colspan="5" style="text-align:center;color:var(--muted);padding:24px;">No matching events</td></tr>';
        return;
      }
      tb.innerHTML = filtered.slice(0, 60).map(function(r){
        var panelChip = r.panel_name ? '<div style="font-size:11px;color:var(--muted);margin-top:2px;">'+escH(r.panel_name)+'</div>' : '';
        var numBtn = '<button type="button" class="btn btn-sm mono" onclick="copyText(\''+escH(r.range_prefix||r.display_number)+'\',this)">'+escH(r.display_number)+'</button>'
          + (r.range_prefix ? '<div style="font-size:11px;color:var(--muted);margin-top:2px;" class="mono">'+escH(r.range_prefix)+'</div>' : '');
        var otpPart = r.is_owner && r.otp_code
          ? '<button type="button" class="btn btn-sm btn-success mono" onclick="copyText(\''+escH(r.otp_code)+'\',this)">'+escH(r.otp_code)+'</button> '
          : '';
        var getBtn = '<button type="button" class="btn btn-sm btn-primary" onclick="consoleGetNum(\''+escH(r.platform||'')+'\',\''+escH(r.range_prefix||'')+'\')">Get #</button>';
        return '<tr>'
          + '<td><span class="badge badge-info">'+escH(r.platform||'Other')+'</span>'+panelChip+'</td>'
          + '<td>'+numBtn+'</td>'
          + '<td>'+otpPart+'<span style="color:var(--text2);font-size:12.5px;">'+escH(r.display_sms)+'</span></td>'
          + '<td class="mono" style="font-size:11.5px;color:var(--muted);">'+escH(r.time_str)+'</td>'
          + '<td>'+getBtn+'</td>'
          + '</tr>';
      }).join('');
    }
    async function pollNow(force){
      _countdown = 5;
      try{
        var url = '/api/console_update.php?since=0' + (force ? '&refresh=1' : '');
        var r = await fetch(url, {cache:'no-store'});
        var d = await r.json();
        if(d.ok){
          _allRows = d.rows || [];
          renderPanelsBar(d.panels || []);
          renderConsole();
          var bars = document.getElementById('trafficBars');
          var bkt = d.hourly || [];
          var max = 1;
          bkt.forEach(function(b){ if(b.count>max) max=b.count; });
          bars.innerHTML = bkt.map(function(b){
            var pct = Math.max(5, Math.round((b.count/max)*100));
            return '<div title="'+b.hour+':00 — '+b.count+'" style="flex:1;height:100%;display:flex;align-items:flex-end;"><div style="width:100%;height:'+pct+'%;background:var(--accent);border-radius:3px 3px 0 0;opacity:.85;"></div></div>';
          }).join('');
        }
      }catch(e){}
    }
    pollNow(true);
    setInterval(function(){
      _countdown--;
      if(_countdown <= 0){ pollNow(false); }
      document.getElementById('nextPollTxt').textContent = 'Next: ' + _countdown + 's';
    }, 1000);
    """
    return 200, {"Content-Type": "text/html; charset=utf-8"}, _user_shell(user, s, "Live Console", "/console", content, js)


def handle_payment(user, method: str = "GET", form: Optional[Dict[str, str]] = None, msg: str = "", err: str = "") -> Tuple[int, Dict[str, str], str]:
    with _DB_LOCK:
        conn = get_conn()
        try:
            s = get_all_settings(conn)
            min_w = float(s.get("min_withdraw", "30") or 30.0)
            fee_rate = float(s.get("withdraw_fee_per_usdt", "0.15") or 0.15)
            withdraw_on = s.get("withdraw_on", "1") == "1"
            bal = float(user["balance"])

            if method == "POST" and form is not None:
                if not withdraw_on:
                    err = "Withdrawals are currently paused by admin."
                elif not user["withdraw_pin_hash"]:
                    err = "Security PIN not set! Please set your Withdrawal Security PIN in Profile first."
                else:
                    pin = (form.get("pin") or "").strip()
                    addr = (form.get("address") or "").strip()
                    w_method = (form.get("method") or "Binance UID").strip()
                    try:
                        amt = float(form.get("amount") or 0)
                    except ValueError:
                        amt = 0.0

                    if not verify_password(pin, user["withdraw_pin_hash"]):
                        err = "Invalid Withdrawal Security PIN."
                    elif not re.match(r"^[0-9A-Za-z._-]{4,40}$", addr):
                        err = "Please enter a valid Binance UID / address."
                    elif amt < min_w:
                        err = f"Minimum withdrawal is ${min_w:.2f}."
                    elif amt > bal + 1e-9:
                        err = "Insufficient available balance."
                    elif abs((amt * 2) - round(amt * 2)) > 1e-6:
                        err = "Amount must be in steps of $0.50."
                    else:
                        fee_amt = round(amt * fee_rate, 4)
                        payout_amt = max(0.0, round(amt - fee_amt, 4))
                        now = int(time.time())
                        conn.execute(
                            "UPDATE users SET balance = ROUND(balance - ?, 6) WHERE id = ?",
                            (amt, user["id"]),
                        )
                        conn.execute(
                            """
                            INSERT INTO withdrawals
                            (user_id, account_type, method, address, amount, fee_amount, payout_amount, status, created_at)
                            VALUES (?, 'user', ?, ?, ?, ?, ?, 'pending', ?)
                            """,
                            (user["id"], w_method, addr, amt, fee_amt, payout_amt, now),
                        )
                        conn.commit()
                        return 302, {"Location": "/payment?msg=" + urllib.parse.quote("Withdrawal request submitted.")}, ""

            rows = conn.execute(
                "SELECT * FROM withdrawals WHERE user_id = ? AND account_type = 'user' ORDER BY created_at DESC LIMIT 30",
                (user["id"],),
            ).fetchall()
            pending_row = conn.execute(
                "SELECT * FROM withdrawals WHERE user_id = ? AND account_type = 'user' AND status = 'pending' LIMIT 1",
                (user["id"],),
            ).fetchone()
        finally:
            conn.close()

    msg_html = f'<div class="alert alert-ok">{esc(msg)}</div>' if msg else ""
    err_html = f'<div class="alert alert-err">{esc(err)}</div>' if err else ""
    pin_warn = ""
    if not user["withdraw_pin_hash"]:
        pin_warn = '<div class="alert alert-err">Security PIN not set! You must set a Withdrawal Security PIN in your <a href="/profile" style="text-decoration:underline;font-weight:800;">Profile page</a> before you can withdraw.</div>'

    pending_box = ""
    if pending_row:
        pending_box = f'<div class="alert alert-ok">Pending withdrawal: {money(pending_row["amount"])} &middot; fee {money(pending_row["fee_amount"])} &middot; payout {money(pending_row["payout_amount"])} &middot; Waiting for admin review</div>'

    hist_rows = "".join(
        f"<tr><td>{esc(r['method'])}</td><td class='mono'>{esc(r['address'])}</td><td class='mono'>{money(r['amount'])} &rarr; <strong>{money(r['payout_amount'])}</strong></td><td><span class='badge badge-{esc(r['status'])}'>{esc(r['status'])}</span></td><td class='mono'>{datetime.datetime.utcfromtimestamp(r['created_at']).strftime('%d %b %Y %H:%M')}</td></tr>"
        for r in rows
    ) or "<tr><td colspan='5' style='text-align:center;color:var(--muted);padding:20px;'>No withdrawals yet</td></tr>"

    content = f"""
    <div class="section-head">
      <div>
        <h1>Payment</h1>
        <p>Withdraw your earnings in USDT</p>
      </div>
    </div>
    {msg_html}{err_html}{pin_warn}{pending_box}

    <div class="card">
      <div class="card-header">
        <div>
          <div class="card-title">Available Balance</div>
          <div class="scard-value mono" style="margin-top:4px;">{money(bal)}</div>
          <div class="card-sub">Minimum withdraw: ${min_w:.2f} &middot; Fee: ${fee_rate:.2f} per $1.00 USDT &middot; Steps of $0.50</div>
        </div>
      </div>

      <form method="POST" action="/payment" style="margin-top:12px;">
        <div class="form-grid">
          <div class="form-group">
            <label class="form-label">Payment Method</label>
            <select class="form-select" name="method">
              <option value="Binance UID">Binance UID (Min ${min_w:.2f})</option>
            </select>
          </div>
          <div class="form-group">
            <label class="form-label">Binance UID / Address</label>
            <input class="form-input mono" type="text" name="address" placeholder="Enter your Binance User ID" required/>
          </div>
          <div class="form-group">
            <label class="form-label">Amount (USDT)</label>
            <input class="form-input mono" type="number" id="wAmount" name="amount" min="{min_w:.2f}" step="0.50" value="{max(min_w, bal):.2f}" oninput="calcFee()" required/>
          </div>
          <div class="form-group">
            <label class="form-label">Withdrawal Security PIN</label>
            <input class="form-input mono" type="password" name="pin" placeholder="4-8 digit PIN" required/>
          </div>
        </div>
        <div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:12px;margin-top:6px;">
          <div class="card-sub mono" id="feeEstimate">Estimated net payout: $0.0000</div>
          <button type="submit" class="btn btn-primary">Submit Withdrawal</button>
        </div>
      </form>
    </div>

    <div class="card">
      <div class="card-header"><div class="card-title">Withdrawal History</div></div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Method</th><th>Address</th><th>Requested / Payout</th><th>Status</th><th>Date</th></tr></thead>
          <tbody>{hist_rows}</tbody>
        </table>
      </div>
    </div>
    """

    js = f"""
    function calcFee(){{
      var amt = parseFloat(document.getElementById('wAmount').value || 0);
      var fee = amt * {fee_rate:.4f};
      var net = Math.max(0, amt - fee);
      document.getElementById('feeEstimate').textContent = 'Estimated fee: $' + fee.toFixed(4) + ' · Net payout: $' + net.toFixed(4);
    }}
    calcFee();
    """
    return 200, {"Content-Type": "text/html; charset=utf-8"}, _user_shell(user, s, "Payment", "/payment", content, js)


def handle_profile(user, method: str = "GET", form: Optional[Dict[str, str]] = None, msg: str = "", err: str = "") -> Tuple[int, Dict[str, str], str]:
    with _DB_LOCK:
        conn = get_conn()
        try:
            s = get_all_settings(conn)
            if method == "POST" and form is not None:
                action = form.get("action") or ""
                if action == "edit_username":
                    uname = (form.get("username") or "").strip()[:60]
                    if uname:
                        conn.execute("UPDATE users SET username = ? WHERE id = ?", (uname, user["id"]))
                        conn.commit()
                        return 302, {"Location": "/profile?msg=" + urllib.parse.quote("Username updated.")}, ""
                    err = "Username cannot be empty."
                elif action == "set_pin":
                    cur_pw = form.get("current_password") or ""
                    p1 = (form.get("new_pin") or "").strip()
                    p2 = (form.get("confirm_pin") or "").strip()
                    if user["withdraw_pin_hash"]:
                        err = "PIN is already set and cannot be changed."
                    elif not verify_password(cur_pw, user["password_hash"]):
                        err = "Current password is incorrect."
                    elif not re.match(r"^\d{4,8}$", p1) or p1 != p2:
                        err = "PIN must be 4-8 digits and match confirmation."
                    else:
                        conn.execute("UPDATE users SET withdraw_pin_hash = ? WHERE id = ?", (hash_password(p1), user["id"]))
                        conn.commit()
                        return 302, {"Location": "/profile?msg=" + urllib.parse.quote("Withdrawal Security PIN set.")}, ""
                elif action == "change_password":
                    old_p = form.get("old_pass") or ""
                    new_p = form.get("new_pass") or ""
                    con_p = form.get("con_pass") or ""
                    if not verify_password(old_p, user["password_hash"]):
                        err = "Current password is incorrect."
                    elif len(new_p) < 4 or new_p != con_p:
                        err = "New password must be 4+ chars and match."
                    else:
                        conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(new_p), user["id"]))
                        conn.commit()
                        return 302, {"Location": "/profile?msg=" + urllib.parse.quote("Password updated.")}, ""

            user = conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
            stats = conn.execute(
                "SELECT COUNT(*) AS cnt, COALESCE(SUM(user_payout),0) AS earned FROM claims WHERE user_id = ? AND status = 'success'",
                (user["id"],),
            ).fetchone()
            agent = None
            if user["agent_id"]:
                agent = conn.execute("SELECT username, email FROM users WHERE id = ?", (user["agent_id"],)).fetchone()
            rate = effective_user_rate(conn, user)
        finally:
            conn.close()

    msg_html = f'<div class="alert alert-ok">{esc(msg)}</div>' if msg else ""
    err_html = f'<div class="alert alert-err">{esc(err)}</div>' if err else ""
    joined = datetime.datetime.utcfromtimestamp(user["created_at"]).strftime("%b %d, %Y")
    pin_status = '<span class="badge badge-ok">PIN Set</span>' if user["withdraw_pin_hash"] else '<span class="badge badge-warn">Not Set</span>'
    api_block = (
        f'<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;"><code class="mono" style="font-size:12px;">{esc(user["api_key"])}</code><button type="button" class="btn btn-sm" onclick="copyText(\'{esc(user["api_key"])}\',this)">Copy Key</button></div>'
        if int(user["api_enabled"]) == 1
        else f'<span style="color:var(--text2);font-size:12.5px;">API access disabled. Contact admin ({esc(s.get("api_support_contact", "@admin"))}) to enable it.</span>'
    )

    pin_form = (
        '<div class="alert alert-ok">Withdrawal Security PIN is active. Contact Owner if you ever forget it.</div>'
        if user["withdraw_pin_hash"]
        else """
        <form method="POST" action="/profile">
          <input type="hidden" name="action" value="set_pin"/>
          <div class="form-group"><label class="form-label">Current Account Password *</label><input class="form-input" type="password" name="current_password" required/></div>
          <div class="form-group"><label class="form-label">Set Security PIN (4-8 digits) *</label><input class="form-input mono" type="password" name="new_pin" pattern="[0-9]{4,8}" required/></div>
          <div class="form-group"><label class="form-label">Confirm Security PIN *</label><input class="form-input mono" type="password" name="confirm_pin" pattern="[0-9]{4,8}" required/></div>
          <button type="submit" class="btn btn-primary">Set Security PIN (can only be set once)</button>
        </form>"""
    )

    content = f"""
    <div class="section-head">
      <div>
        <h1>{esc(user['username'])}</h1>
        <p>{esc(user['email'])} &middot; Member Since: {esc(joined)}</p>
      </div>
      {pin_status}
    </div>
    {msg_html}{err_html}

    <div class="stats-grid">
      <div class="scard"><div class="scard-label">Lifetime OTP</div><div class="scard-value">{stats['cnt']}</div></div>
      <div class="scard"><div class="scard-label">Lifetime Earning</div><div class="scard-value">{money(stats['earned'])}</div></div>
      <div class="scard"><div class="scard-label">Reward per SMS</div><div class="scard-value">${rate:.4f}</div></div>
      <div class="scard"><div class="scard-label">Account Owner</div><div class="scard-value" style="font-size:16px;">{esc(agent['username'] if agent else 'Direct')}</div><div class="scard-sub">{esc(agent['email'] if agent else 'Platform Owner')}</div></div>
    </div>

    <div class="card">
      <div class="tabs">
        <button type="button" class="tab-btn active" onclick="switchPTab('info', this)">Info</button>
        <button type="button" class="tab-btn" onclick="switchPTab('password', this)">Password</button>
        <button type="button" class="tab-btn" onclick="switchPTab('secpin', this)">Security PIN</button>
      </div>

      <div id="ptab-info">
        <div class="grid-2">
          <div>
            <div class="card-title" style="margin-bottom:10px;">Account Information</div>
            <div style="display:flex;flex-direction:column;gap:8px;font-size:13px;">
              <div>User ID: <strong class="mono">#{user['id']}</strong></div>
              <div>Email: <strong>{esc(user['email'])}</strong></div>
              <div>Balance: <strong class="mono">{money(user['balance'])}</strong></div>
              <div>API Key: {api_block}</div>
            </div>
          </div>
          <div>
            <div class="card-title" style="margin-bottom:10px;">Edit Username</div>
            <form method="POST" action="/profile">
              <input type="hidden" name="action" value="edit_username"/>
              <div class="form-group"><label class="form-label">Display Name</label><input class="form-input" type="text" name="username" value="{esc(user['username'])}" required/></div>
              <button type="submit" class="btn btn-primary">Update Profile</button>
            </form>
          </div>
        </div>
      </div>

      <div id="ptab-password" style="display:none;max-width:420px;">
        <div class="card-title" style="margin-bottom:10px;">Change Password</div>
        <form method="POST" action="/profile">
          <input type="hidden" name="action" value="change_password"/>
          <div class="form-group"><label class="form-label">Current Password</label><input class="form-input" type="password" name="old_pass" required/></div>
          <div class="form-group"><label class="form-label">New Password</label><input class="form-input" type="password" name="new_pass" minlength="4" required/></div>
          <div class="form-group"><label class="form-label">Confirm New Password</label><input class="form-input" type="password" name="con_pass" minlength="4" required/></div>
          <button type="submit" class="btn btn-primary">Update Password</button>
        </form>
      </div>

      <div id="ptab-secpin" style="display:none;max-width:460px;">
        <div class="card-title" style="margin-bottom:6px;">Withdrawal Security PIN</div>
        <p class="card-sub" style="margin-bottom:12px;">The Withdrawal Security PIN is a secret 4-8 digit code required for every withdrawal. PIN cannot be changed once set.</p>
        {pin_form}
      </div>
    </div>
    """

    js = r"""
    function switchPTab(name, btn){
      ['info','password','secpin'].forEach(function(t){
        document.getElementById('ptab-'+t).style.display = (t===name?'block':'none');
      });
      btn.parentElement.querySelectorAll('.tab-btn').forEach(function(b){ b.classList.remove('active'); });
      btn.classList.add('active');
    }
    """
    return 200, {"Content-Type": "text/html; charset=utf-8"}, _user_shell(user, s, "Profile", "/profile", content, js)


def handle_dev(user) -> Tuple[int, Dict[str, str], str]:
    conn = get_conn()
    try:
        s = get_all_settings(conn)
        files = conn.execute("SELECT id, title, filename, description FROM dev_files ORDER BY id DESC").fetchall()
    finally:
        conn.close()

    key_status = (
        f'<div class="alert alert-ok">API Access Enabled &middot; Your Key: <code class="mono">{esc(user["api_key"])}</code> <button type="button" class="btn btn-sm" onclick="copyText(\'{esc(user["api_key"])}\',this)">Copy</button></div>'
        if int(user["api_enabled"]) == 1 or user["role"] == "admin"
        else f'<div class="alert alert-err">{esc(s.get("api_disabled_msg"))} ({esc(s.get("api_support_contact"))})</div>'
    )

    files_html = "".join(
        f'<div style="display:flex;align-items:center;justify-content:space-between;padding:10px 0;border-bottom:1px solid var(--border);"><div><strong>{esc(f["title"])}</strong><div class="card-sub">{esc(f["filename"])} &middot; {esc(f["description"])}</div></div><a href="/dev/files/{f["id"]}" class="btn btn-sm btn-primary">Download</a></div>'
        for f in files
    ) or '<div class="card-sub">No files uploaded by admin yet.</div>'

    content = f"""
    <div class="section-head">
      <div>
        <h1>Console Access API &middot; v1</h1>
        <p>One base path, one JSON envelope, one key for bots and automation scripts</p>
      </div>
    </div>
    {key_status}

    <div class="card">
      <div class="card-title" style="margin-bottom:8px;">Authentication</div>
      <pre class="mono" style="font-size:12.5px;padding:12px;border-radius:10px;background:rgba(0,0,0,.25);overflow-x:auto;">X-API-Key: YOUR_PERSONAL_API_KEY
# or
Authorization: Bearer YOUR_PERSONAL_API_KEY</pre>
    </div>

    <div class="card">
      <div class="card-title" style="margin-bottom:10px;">Endpoints</div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Method &amp; Path</th><th>Purpose</th></tr></thead>
          <tbody>
            <tr><td class="mono">GET /api/v1/services</td><td>List available services, countries, and prefixes</td></tr>
            <tr><td class="mono">POST /api/v1/getnum</td><td>Claim a number (<code>service</code>, <code>country</code>, or <code>range</code>)</td></tr>
            <tr><td class="mono">GET /api/v1/wait_otp?claim_id=ID&amp;timeout=15</td><td>Long-poll for OTP in one request</td></tr>
            <tr><td class="mono">POST /api/v1/cancel</td><td>Cancel a pending claim</td></tr>
            <tr><td class="mono">GET /api/v1/console?since=0</td><td>Fetch live console SMS feed</td></tr>
            <tr><td class="mono">GET /api/v1/wallet</td><td>Check current balance and total OTPs</td></tr>
          </tbody>
        </table>
      </div>
    </div>

    <div class="card">
      <div class="card-title" style="margin-bottom:8px;">Files &amp; Tools from the Admin</div>
      {files_html}
    </div>
    """
    return 200, {"Content-Type": "text/html; charset=utf-8"}, _user_shell(user, s, "Developer API", "/dev", content)


# ── User JSON / SSE Endpoints ─────────────────────────────────────────────────

def handle_user_api(user, path: str, query: Dict[str, List[str]], body_bytes: bytes) -> Tuple[int, Dict[str, str], str]:
    if path == "/api/get_balance.php":
        return 200, {"Content-Type": "application/json"}, json.dumps({"ok": True, "balance": round(float(user["balance"]), 4)})

    if path == "/api/dashboard_stats.php":
        now = int(time.time())
        utc_today = datetime.datetime.utcfromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
        today_start = int(utc_today.timestamp())
        yest_start = today_start - 86400
        conn = get_conn()
        try:
            t_row = conn.execute(
                "SELECT COUNT(*) AS cnt, COALESCE(SUM(user_payout),0) AS rev FROM claims WHERE user_id = ? AND status = 'success' AND completed_at >= ?",
                (user["id"], today_start),
            ).fetchone()
            y_row = conn.execute(
                "SELECT COUNT(*) AS cnt, COALESCE(SUM(user_payout),0) AS rev FROM claims WHERE user_id = ? AND status = 'success' AND completed_at >= ? AND completed_at < ?",
                (user["id"], yest_start, today_start),
            ).fetchone()
            perf = conn.execute(
                "SELECT platform, COUNT(*) AS received, COALESCE(SUM(user_payout),0) AS revenue FROM claims WHERE user_id = ? AND status = 'success' GROUP BY platform ORDER BY received DESC LIMIT 6",
                (user["id"],),
            ).fetchall()
            hourly_rows = conn.execute(
                "SELECT completed_at FROM claims WHERE user_id = ? AND status = 'success' AND completed_at >= ?",
                (user["id"], today_start),
            ).fetchall()
        finally:
            conn.close()

        buckets = {h: 0 for h in range(24)}
        for hr in hourly_rows:
            h = datetime.datetime.utcfromtimestamp(int(hr["completed_at"])).hour
            buckets[h] += 1

        return 200, {"Content-Type": "application/json"}, json.dumps({
            "ok": True,
            "balance": round(float(user["balance"]), 4),
            "today_received": t_row["cnt"],
            "today_revenue": round(float(t_row["rev"]), 4),
            "yesterday_received": y_row["cnt"],
            "yesterday_revenue": round(float(y_row["rev"]), 4),
            "top_performers": [dict(r) for r in perf],
            "hourly": [{"hour": h, "count": buckets[h]} for h in range(24)],
        })

    if path == "/api/liveaccess.php":
        # Auto-sync active panels that have liveaccess/base URL and no local services yet
        conn = get_conn()
        try:
            panels_need_sync = [
                dict(p)
                for p in conn.execute(
                    """
                    SELECT * FROM panels
                    WHERE status = 'on'
                    AND id NOT IN (SELECT DISTINCT panel_id FROM panel_services)
                    """
                ).fetchall()
                if _panel_liveaccess_endpoint(dict(p))
            ]
        finally:
            conn.close()
        for p in panels_need_sync:
            try:
                sync_panel_ranges(p)
            except Exception:
                pass

        conn = get_conn()
        try:
            rows = conn.execute(
                "SELECT service_name, country_name FROM panel_services ORDER BY service_name, country_name"
            ).fetchall()
            grouped: Dict[str, List[str]] = {}
            for r in rows:
                grouped.setdefault(r["service_name"], [])
                if r["country_name"] not in grouped[r["service_name"]]:
                    grouped[r["service_name"]].append(r["country_name"])
            inv_rows = conn.execute(
                "SELECT DISTINCT platform, country FROM numbers_inventory WHERE status = 'available'"
            ).fetchall()
            for r in inv_rows:
                grouped.setdefault(r["platform"], [])
                if r["country"] and r["country"] not in grouped[r["platform"]]:
                    grouped[r["platform"]].append(r["country"])
            on_panels = conn.execute("SELECT slvn_service, slvn_country FROM panels WHERE status = 'on'").fetchall()
            for p in on_panels:
                if p["slvn_service"]:
                    grouped.setdefault(p["slvn_service"], [])
                    if p["slvn_country"] and p["slvn_country"] not in grouped[p["slvn_service"]]:
                        grouped[p["slvn_service"]].append(p["slvn_country"])
            if not grouped and on_panels:
                for pl in conn.execute("SELECT name FROM platforms WHERE status = 'active' ORDER BY name").fetchall():
                    grouped.setdefault(pl["name"], ["Global"])
            services = [{"sid": k, "ranges": sorted(v)} for k, v in sorted(grouped.items())]
        finally:
            conn.close()
        return 200, {"Content-Type": "application/json"}, json.dumps({"ok": True, "services": services})

    if path == "/api/save_last_range.php":
        try:
            data = json.loads(body_bytes.decode("utf-8") or "{}")
        except Exception:
            data = {}
        rng = str(data.get("range") or "")[:40]
        with _DB_LOCK:
            conn = get_conn()
            try:
                conn.execute("UPDATE users SET last_range = ? WHERE id = ?", (rng, user["id"]))
                conn.commit()
            finally:
                conn.close()
        return 200, {"Content-Type": "application/json"}, json.dumps({"ok": True})

    if path == "/api/getnum.php":
        try:
            data = json.loads(body_bytes.decode("utf-8") or "{}")
        except Exception:
            data = {}
        return allocate_number_for_user(
            user,
            service=str(data.get("service") or ""),
            country=str(data.get("country") or ""),
            rng=str(data.get("range") or ""),
            national=bool(data.get("national")),
            remove_plus=bool(data.get("remove_plus")),
            v1=False,
        )

    if path == "/api/numbers_list.php":
        page = max(1, int((query.get("page") or ["1"])[0] or 1))
        status_f = (query.get("status") or [""])[0].strip().lower()
        per_page = 15
        with _DB_LOCK:
            conn = get_conn()
            try:
                expire_stale_claims(conn)
                conn.commit()
                totals_rows = conn.execute(
                    "SELECT status, COUNT(*) AS c FROM claims WHERE user_id = ? GROUP BY status",
                    (user["id"],),
                ).fetchall()
                totals = {"success": 0, "failed": 0, "pending": 0}
                for r in totals_rows:
                    totals[r["status"]] = r["c"]

                where = ["user_id = ?"]
                params: List[Any] = [user["id"]]
                if status_f in ("success", "failed", "pending"):
                    where.append("status = ?")
                    params.append(status_f)

                total_cnt = conn.execute(f"SELECT COUNT(*) FROM claims WHERE {' AND '.join(where)}", params).fetchone()[0]
                total_pages = max(1, (total_cnt + per_page - 1) // per_page)
                offset = (page - 1) * per_page
                rows = conn.execute(
                    f"SELECT * FROM claims WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT ? OFFSET ?",
                    (*params, per_page, offset),
                ).fetchall()
            finally:
                conn.close()
        return 200, {"Content-Type": "application/json"}, json.dumps({
            "ok": True,
            "numbers": [dict(r) for r in rows],
            "totals": totals,
            "page": page,
            "total_pages": total_pages,
            "balance": round(float(user["balance"]), 4),
        })

    if path == "/api/numbers_watch.php":
        return 200, {"Content-Type": "application/json"}, json.dumps({"ok": True, "version": get_sse_version()})

    if path == "/api/console_update.php":
        refresh = (query.get("refresh") or ["0"])[0] == "1"
        try:
            poll_active_panels_now(min_age=2 if refresh else 5)
        except Exception:
            pass

        now = int(time.time())
        conn = get_conn()
        try:
            hours = int(float(get_setting("stats_reset_hours", "24", conn)))
            since_ts = now - hours * 3600
            rows = conn.execute(
                """
                SELECT f.*, p.name AS panel_name, p.console_feed AS panel_console_feed
                FROM sms_feed f
                LEFT JOIN panels p ON p.id = f.panel_id
                WHERE f.created_at >= ?
                  AND (f.panel_id IS NULL OR p.console_feed IN (1, 2))
                ORDER BY f.id DESC LIMIT 100
                """,
                (since_ts,),
            ).fetchall()
            active_panels = conn.execute(
                "SELECT id, name, type, total_new, last_error, last_poll_at FROM panels WHERE status = 'on' AND console_feed IN (1, 2) ORDER BY id ASC"
            ).fetchall()
        finally:
            conn.close()

        buckets = {h: 0 for h in range(24)}
        out_rows = []
        for r in rows:
            dt = datetime.datetime.utcfromtimestamp(int(r["created_at"]))
            buckets[dt.hour] += 1
            is_owner = (r["matched_user_id"] == user["id"]) or (user["role"] == "admin")
            num = r["phone_number"]
            sms = r["sms_text"]
            otp = r["otp_code"]
            if is_owner:
                disp_num = num
                disp_sms = sms
            else:
                disp_num = (num[:5] + "****" + num[-2:]) if len(num) > 7 else "****"
                disp_sms = sms.replace(otp, "****") if otp else sms
            out_rows.append({
                "id": r["id"],
                "panel_name": r["panel_name"] or ("Manual / Ingest" if r["source"] != "panel" else "Panel"),
                "platform": r["platform"],
                "range_prefix": r["range_prefix"],
                "display_number": disp_num,
                "display_sms": disp_sms,
                "otp_code": otp if is_owner else "",
                "is_owner": is_owner,
                "time_str": dt.strftime("%H:%M:%S"),
            })
        return 200, {"Content-Type": "application/json"}, json.dumps({
            "ok": True,
            "rows": out_rows,
            "panels": [dict(p) for p in active_panels],
            "hourly": [{"hour": h, "count": buckets[h]} for h in range(24)],
        })

    return 404, {"Content-Type": "application/json"}, json.dumps({"ok": False, "error": "Unknown endpoint"})
