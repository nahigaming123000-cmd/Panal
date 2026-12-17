import html
from typing import Dict, List, Optional, Tuple


def esc(v: object) -> str:
    return html.escape("" if v is None else str(v), quote=True)


def money(v: object) -> str:
    try:
        return f"${float(v or 0):.4f}"
    except Exception:
        return "$0.0000"


MRS_LOGO_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" fill="none">
  <defs>
    <linearGradient id="mrsG" x1="0" y1="0" x2="64" y2="64" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#ff3d7a"/>
      <stop offset="100%" stop-color="#8b5cf6"/>
    </linearGradient>
  </defs>
  <rect width="64" height="64" rx="16" fill="url(#mrsG)"/>
  <path d="M16 42V22h6.2l9.8 12.6L41.8 22H48v20h-5.6V30.4L33.4 42h-2.8l-9-11.6V42H16z" fill="#fff"/>
</svg>"""


BASE_CSS = r"""
@import url('https://fonts.googleapis.com/css2?family=Manrope:wght@400;500;600;700;800;900&display=swap');
:root {
  --accent: #ff3d7a;
  --accent2: #ff6b9d;
  --accent-rgb: 255,61,122;
  --bg: #09090f;
  --bg2: #0f0f18;
  --card: rgba(255,255,255,0.045);
  --card-solid: #111120;
  --border: rgba(255,255,255,0.085);
  --border-strong: rgba(255,255,255,0.16);
  --text: #f0f0f8;
  --text2: #a0a0b8;
  --muted: #6e6e8a;
  --success: #22c55e;
  --danger: #ef4444;
  --warn: #f59e0b;
  --radius: 16px;
  --radius-sm: 10px;
  --sidebar-w: 256px;
  --header-h: 64px;
  font-family: 'Manrope', system-ui, sans-serif;
}
[data-theme="light"] {
  --bg: #f2f2f8;
  --bg2: #e6e6f0;
  --card: rgba(255,255,255,0.9);
  --card-solid: #ffffff;
  --border: rgba(15,23,42,0.09);
  --border-strong: rgba(15,23,42,0.18);
  --text: #0f0f18;
  --text2: #444460;
  --muted: #72728e;
}
[data-accent="pink"]   { --accent:#ff3d7a; --accent2:#ff6b9d; --accent-rgb:255,61,122; }
[data-accent="purple"] { --accent:#8b5cf6; --accent2:#a78bfa; --accent-rgb:139,92,246; }
[data-accent="cyan"]   { --accent:#06b6d4; --accent2:#22d3ee; --accent-rgb:6,182,212; }
[data-accent="orange"] { --accent:#f97316; --accent2:#fb923c; --accent-rgb:249,115,22; }
[data-accent="green"]  { --accent:#22c55e; --accent2:#4ade80; --accent-rgb:34,197,94; }
[data-accent="yellow"] { --accent:#eab308; --accent2:#facc15; --accent-rgb:234,179,8; }

*, *::before, *::after { box-sizing: border-box; margin: 0; padding: 0; }
html { scroll-behavior: smooth; }
body {
  background: var(--bg);
  color: var(--text);
  font-family: 'Manrope', system-ui, sans-serif;
  min-height: 100vh;
  font-size: 14px;
  line-height: 1.5;
  transition: background .25s, color .25s;
  -webkit-font-smoothing: antialiased;
}
body::before {
  content: '';
  position: fixed;
  inset: 0;
  pointer-events: none;
  z-index: 0;
  background:
    radial-gradient(900px 500px at 10% -10%, rgba(var(--accent-rgb), .14), transparent 60%),
    radial-gradient(800px 500px at 105% 5%, rgba(139, 92, 246, .12), transparent 60%);
}
[data-theme="light"] body::before {
  background:
    radial-gradient(900px 500px at 10% -10%, rgba(var(--accent-rgb), .08), transparent 60%),
    radial-gradient(800px 500px at 105% 5%, rgba(139, 92, 246, .06), transparent 60%);
}
a { color: inherit; text-decoration: none; }
button { font-family: inherit; cursor: pointer; }
.mono, .tabular { font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace; font-variant-numeric: tabular-nums; }

/* Layout */
.app-shell { position: relative; z-index: 1; display: grid; grid-template-columns: var(--sidebar-w) minmax(0, 1fr); min-height: 100vh; }
.sidebar {
  background: rgba(10,10,18,0.82);
  border-right: 1px solid var(--border);
  backdrop-filter: blur(16px);
  position: sticky;
  top: 0;
  height: 100vh;
  display: flex;
  flex-direction: column;
  padding: 16px 12px;
  overflow-y: auto;
  z-index: 40;
}
[data-theme="light"] .sidebar { background: rgba(255,255,255,0.92); }
.sidebar-brand { display: flex; align-items: center; gap: 11px; padding: 6px 8px 18px; }
.brand-icon { width: 38px; height: 38px; border-radius: 11px; overflow: hidden; flex-shrink: 0; background: #fff; padding: 2px; box-shadow: 0 6px 20px rgba(var(--accent-rgb), .28); }
.brand-icon img { width: 100%; height: 100%; object-fit: contain; display: block; border-radius: 9px; }
.brand-name { font-size: 15px; font-weight: 800; letter-spacing: -.01em; line-height: 1.2; }
.brand-sub { font-size: 11px; color: var(--muted); font-weight: 600; }

.sidebar-nav { flex: 1; display: flex; flex-direction: column; gap: 3px; }
.nav-section-label { font-size: 10.5px; font-weight: 800; text-transform: uppercase; letter-spacing: .09em; color: var(--muted); padding: 10px 10px 4px; }
.nav-item {
  display: flex; align-items: center; gap: 10px;
  padding: 9px 12px; border-radius: 11px;
  font-size: 13px; font-weight: 600; color: var(--text2);
  border: 1px solid transparent; transition: all .15s;
}
.nav-item:hover { background: rgba(255,255,255,0.05); color: var(--text); }
[data-theme="light"] .nav-item:hover { background: rgba(15,23,42,0.05); }
.nav-item.active {
  background: rgba(var(--accent-rgb), 0.13);
  color: var(--text);
  border-color: rgba(var(--accent-rgb), 0.28);
  font-weight: 700;
}
.nav-item .nav-ic { width: 16px; text-align: center; font-size: 14px; opacity: .88; flex-shrink: 0; }
.nav-dot { width: 7px; height: 7px; border-radius: 50%; background: var(--accent); margin-left: auto; box-shadow: 0 0 8px var(--accent); }
.nav-item.danger { color: #ef4444; margin-top: 6px; }
.nav-item.danger:hover { background: rgba(239,68,68,.1); }

.sidebar-footer { padding-top: 10px; display: flex; flex-direction: column; gap: 8px; }
.tweaks-btn {
  display: flex; align-items: center; gap: 10px; width: 100%; padding: 10px 12px;
  background: linear-gradient(135deg, rgba(var(--accent-rgb), .14), rgba(var(--accent-rgb), .05));
  border: 1px solid rgba(var(--accent-rgb), .28); border-radius: 12px; text-align: left; color: var(--text);
}
.tweaks-dot { width: 28px; height: 28px; border-radius: 50%; background: linear-gradient(135deg, var(--accent), var(--accent2)); color: #fff; display: flex; align-items: center; justify-content: center; font-weight: 800; font-size: 13px; flex-shrink: 0; }
.dev-cta-card {
  display: block; padding: 11px 12px; border-radius: 12px;
  background: rgba(139,92,246,0.12); border: 1px solid rgba(139,92,246,0.28);
}
.dev-cta-top { display: flex; align-items: center; justify-content: space-between; margin-bottom: 4px; }
.dev-cta-badge { font-size: 10px; font-weight: 800; padding: 2px 7px; border-radius: 6px; background: #8b5cf6; color: #fff; }
.dev-cta-heading { font-size: 12.5px; font-weight: 800; }
.dev-cta-row { display: flex; align-items: center; justify-content: space-between; font-size: 11px; color: var(--text2); margin-top: 2px; }
.dev-cta-view { color: #a78bfa; font-weight: 800; }

/* Main & Header */
.main-area { display: flex; flex-direction: column; min-width: 0; }
.topbar {
  height: var(--header-h);
  padding: 0 24px;
  border-bottom: 1px solid var(--border);
  background: rgba(9,9,15,0.68);
  backdrop-filter: blur(14px);
  position: sticky; top: 0; z-index: 30;
  display: flex; align-items: center; justify-content: space-between; gap: 14px;
}
[data-theme="light"] .topbar { background: rgba(255,255,255,0.82); }
.topbar-left { display: flex; align-items: center; gap: 12px; min-width: 0; }
.topbar-title h2 { font-size: 17px; font-weight: 800; letter-spacing: -.01em; line-height: 1.2; white-space: nowrap; }
.topbar-sub { font-size: 11px; color: var(--muted); display: flex; align-items: center; gap: 6px; }
.topbar-right { display: flex; align-items: center; gap: 10px; flex-shrink: 0; }
.header-balance {
  display: inline-flex; align-items: center; gap: 7px;
  padding: 7px 13px; border-radius: 10px;
  background: rgba(var(--accent-rgb), 0.13);
  border: 1px solid rgba(var(--accent-rgb), 0.3);
  color: var(--accent2); font-weight: 800; font-size: 13px;
  font-family: ui-monospace, monospace; font-variant-numeric: tabular-nums;
}
.role-chip {
  padding: 5px 10px; border-radius: 9px; font-size: 11.5px; font-weight: 700;
  background: var(--card); border: 1px solid var(--border); color: var(--text2);
}
.hamburger-btn {
  display: none; width: 38px; height: 38px; border-radius: 10px;
  background: var(--card); border: 1px solid var(--border); color: var(--text);
  align-items: center; justify-content: center; font-size: 18px;
}

.page-content { padding: 22px 24px 40px; max-width: 1360px; width: 100%; margin: 0 auto; }
.section-head { display: flex; align-items: flex-end; justify-content: space-between; gap: 14px; flex-wrap: wrap; margin-bottom: 18px; }
.section-head h1 { font-size: 22px; font-weight: 800; letter-spacing: -.02em; }
.section-head p { font-size: 13px; color: var(--text2); margin-top: 2px; }

/* Cards & Grids */
.card {
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 18px 20px;
  backdrop-filter: blur(12px);
  margin-bottom: 18px;
}
.card-header { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; margin-bottom: 14px; }
.card-title { font-size: 15px; font-weight: 800; }
.card-sub { font-size: 12px; color: var(--text2); }

.stats-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 14px; margin-bottom: 18px; }
.scard {
  background: var(--card); border: 1px solid var(--border); border-radius: var(--radius);
  padding: 16px 18px; display: flex; flex-direction: column; gap: 4px;
}
.scard-label { font-size: 11.5px; font-weight: 700; color: var(--text2); text-transform: uppercase; letter-spacing: .05em; }
.scard-value { font-size: 24px; font-weight: 800; letter-spacing: -.02em; font-variant-numeric: tabular-nums; }
.scard-sub { font-size: 11.5px; color: var(--muted); }

.grid-2 { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; }
.grid-3 { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 14px; }

/* Forms & Buttons */
.form-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 12px; }
.form-group { display: flex; flex-direction: column; gap: 6px; margin-bottom: 12px; }
.form-label { font-size: 12px; font-weight: 700; color: var(--text2); }
.form-input, .form-select, .form-textarea {
  width: 100%; padding: 10px 12px; border-radius: var(--radius-sm);
  background: rgba(255,255,255,0.045); border: 1px solid var(--border);
  color: var(--text); font-family: inherit; font-size: 13.5px; outline: none; transition: border-color .15s;
}
[data-theme="light"] .form-input, [data-theme="light"] .form-select, [data-theme="light"] .form-textarea {
  background: rgba(15,23,42,0.03);
}
.form-input:focus, .form-select:focus, .form-textarea:focus { border-color: var(--accent); }
.form-select option { background: var(--card-solid); color: var(--text); }

.btn {
  display: inline-flex; align-items: center; justify-content: center; gap: 7px;
  padding: 9px 16px; border-radius: var(--radius-sm); font-size: 13px; font-weight: 700;
  border: 1px solid var(--border); background: rgba(255,255,255,0.06); color: var(--text);
  transition: transform .12s, background .15s, opacity .15s; white-space: nowrap;
}
.btn:hover { background: rgba(255,255,255,0.1); }
.btn:active { transform: translateY(1px); }
.btn-primary { background: linear-gradient(135deg, var(--accent), var(--accent2)); border-color: transparent; color: #fff; box-shadow: 0 4px 16px rgba(var(--accent-rgb), .32); }
.btn-primary:hover { opacity: .94; background: linear-gradient(135deg, var(--accent), var(--accent2)); }
.btn-success { background: rgba(34,197,94,.16); border-color: rgba(34,197,94,.38); color: #4ade80; }
.btn-danger { background: rgba(239,68,68,.15); border-color: rgba(239,68,68,.38); color: #f87171; }
.btn-warn { background: rgba(245,158,11,.15); border-color: rgba(245,158,11,.38); color: #fbbf24; }
.btn-sm { padding: 6px 11px; font-size: 12px; border-radius: 8px; }
[data-theme="light"] .btn-success { color: #15803d; }
[data-theme="light"] .btn-danger { color: #b91c1c; }
[data-theme="light"] .btn-warn { color: #b45309; }

/* Tables */
.table-wrap { overflow-x: auto; border: 1px solid var(--border); border-radius: 12px; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th { text-align: left; padding: 10px 12px; font-size: 11px; font-weight: 800; text-transform: uppercase; letter-spacing: .05em; color: var(--muted); border-bottom: 1px solid var(--border); background: rgba(255,255,255,0.02); white-space: nowrap; }
td { padding: 10px 12px; border-bottom: 1px solid var(--border); vertical-align: middle; }
tr:last-child td { border-bottom: none; }
tr:hover td { background: rgba(255,255,255,0.025); }
[data-theme="light"] tr:hover td { background: rgba(15,23,42,0.025); }

/* Badges & Status */
.badge { display: inline-flex; align-items: center; gap: 5px; padding: 3px 9px; border-radius: 999px; font-size: 11px; font-weight: 800; white-space: nowrap; }
.badge-ok, .badge-success, .badge-active, .badge-accepted { background: rgba(34,197,94,.16); color: #4ade80; border: 1px solid rgba(34,197,94,.32); }
.badge-warn, .badge-pending { background: rgba(245,158,11,.16); color: #fbbf24; border: 1px solid rgba(245,158,11,.32); }
.badge-bad, .badge-failed, .badge-rejected, .badge-banned, .badge-suspended { background: rgba(239,68,68,.16); color: #f87171; border: 1px solid rgba(239,68,68,.32); }
.badge-info { background: rgba(59,130,246,.16); color: #60a5fa; border: 1px solid rgba(59,130,246,.32); }
[data-theme="light"] .badge-ok, [data-theme="light"] .badge-success, [data-theme="light"] .badge-active, [data-theme="light"] .badge-accepted { color: #15803d; }
[data-theme="light"] .badge-warn, [data-theme="light"] .badge-pending { color: #b45309; }
[data-theme="light"] .badge-bad, [data-theme="light"] .badge-failed, [data-theme="light"] .badge-rejected, [data-theme="light"] .badge-banned { color: #b91c1c; }
[data-theme="light"] .badge-info { color: #1d4ed8; }

/* Alerts & Notice */
.alert { padding: 11px 14px; border-radius: 11px; font-size: 13px; font-weight: 600; margin-bottom: 14px; border: 1px solid var(--border); background: var(--card); }
.alert-ok { border-color: rgba(34,197,94,.4); background: rgba(34,197,94,.1); color: #4ade80; }
.alert-err { border-color: rgba(239,68,68,.4); background: rgba(239,68,68,.1); color: #f87171; }
[data-theme="light"] .alert-ok { color: #15803d; }
[data-theme="light"] .alert-err { color: #b91c1c; }

.notice-bar {
  padding: 9px 14px; border-radius: 11px; margin-bottom: 16px;
  background: rgba(var(--accent-rgb), .12); border: 1px solid rgba(var(--accent-rgb), .28);
  display: flex; align-items: center; gap: 10px; font-size: 13px; font-weight: 700; overflow: hidden;
}
.notice-viewport { flex: 1; overflow: hidden; white-space: nowrap; position: relative; }
.notice-track { display: inline-block; padding-left: 100%; animation: mrsNoticeScroll var(--notice-dur, 24s) linear infinite; }
.notice-bar:hover .notice-track { animation-play-state: paused; }
@keyframes mrsNoticeScroll { 0% { transform: translateX(0); } 100% { transform: translateX(-100%); } }

/* Tabs */
.tabs { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 14px; }
.tab-btn {
  padding: 8px 14px; border-radius: 10px; font-size: 12.5px; font-weight: 800;
  background: rgba(255,255,255,0.04); border: 1px solid var(--border); color: var(--text2);
}
.tab-btn.active { background: rgba(var(--accent-rgb), .16); border-color: rgba(var(--accent-rgb), .42); color: var(--text); }

/* Tweaks Drawer & Modals */
.tweaks-backdrop { display: none; position: fixed; inset: 0; background: rgba(0,0,0,.55); z-index: 80; }
.tweaks-backdrop.open { display: block; }
.tweaks-panel {
  position: fixed; right: -320px; top: 0; bottom: 0; width: 300px; z-index: 90;
  background: var(--card-solid); border-left: 1px solid var(--border); padding: 20px;
  transition: right .25s ease; display: flex; flex-direction: column; gap: 16px;
}
.tweaks-panel.open { right: 0; }
.tweaks-grid { display: grid; grid-template-columns: repeat(2, 1fr); gap: 8px; }
.tweaks-option {
  padding: 9px 10px; border-radius: 9px; border: 1px solid var(--border); background: var(--card);
  color: var(--text); font-size: 12.5px; font-weight: 700; text-align: center;
}
.tweaks-option.selected { border-color: var(--accent); background: rgba(var(--accent-rgb), .16); }

.modal-backdrop { position: fixed; inset: 0; background: rgba(0,0,0,.68); backdrop-filter: blur(6px); z-index: 100; display: none; align-items: center; justify-content: center; padding: 18px; }
.modal-backdrop.open { display: flex; }
.modal-box { background: var(--card-solid); border: 1px solid var(--border-strong); border-radius: 18px; max-width: 460px; width: 100%; padding: 22px; }

.toast-container { position: fixed; bottom: 20px; left: 20px; z-index: 120; display: flex; flex-direction: column; gap: 8px; }
.toast { padding: 10px 14px; border-radius: 11px; background: var(--card-solid); border: 1px solid var(--border-strong); font-size: 13px; font-weight: 700; box-shadow: 0 10px 26px rgba(0,0,0,.35); }
.toast.success { border-color: rgba(34,197,94,.45); }
.toast.error { border-color: rgba(239,68,68,.45); }

/* Responsive */
.sidebar-overlay { display: none; position: fixed; inset: 0; background: rgba(0,0,0,.55); z-index: 35; }
@media (max-width: 900px) {
  .app-shell { grid-template-columns: 1fr; }
  .sidebar { position: fixed; left: -270px; top: 0; width: 256px; transition: left .25s ease; }
  .sidebar.open { left: 0; }
  .sidebar-overlay.open { display: block; }
  .hamburger-btn { display: inline-flex; }
  .grid-2, .grid-3 { grid-template-columns: 1fr; }
  .page-content { padding: 16px; }
}
"""


COMMON_JS = r"""
function openTweaks(){
  var p=document.getElementById('tweaksPanel'), b=document.getElementById('tweaksBackdrop');
  if(p) p.classList.add('open');
  if(b) b.classList.add('open');
}
function closeTweaks(){
  var p=document.getElementById('tweaksPanel'), b=document.getElementById('tweaksBackdrop');
  if(p) p.classList.remove('open');
  if(b) b.classList.remove('open');
}
function setTheme(t){
  document.documentElement.setAttribute('data-theme', t);
  try{localStorage.setItem('ap_theme', t);}catch(e){}
  var l=document.getElementById('themeLight'), d=document.getElementById('themeDark');
  if(l) l.classList.toggle('selected', t==='light');
  if(d) d.classList.toggle('selected', t!=='light');
}
function setDensity(d){
  try{localStorage.setItem('ap_density', d);}catch(e){}
  document.documentElement.style.setProperty('--radius', d==='compact'?'11px':'16px');
  var c1=document.getElementById('densityComfy'), c2=document.getElementById('densityCompact');
  if(c1) c1.classList.toggle('selected', d!=='compact');
  if(c2) c2.classList.toggle('selected', d==='compact');
}
function setFont(f){
  document.body.style.fontFamily = f + ", system-ui, sans-serif";
  try{localStorage.setItem('ap_font', f);}catch(e){}
  document.querySelectorAll('.font-option').forEach(function(el){
    el.classList.toggle('selected', el.getAttribute('data-font')===f);
  });
}
function toggleSidebar(){
  var s=document.getElementById('sidebar'), o=document.getElementById('sidebarOverlay');
  if(s) s.classList.toggle('open');
  if(o) o.classList.toggle('open');
}
function showToast(msg, type){
  var c=document.getElementById('toastContainer');
  if(!c) return;
  var t=document.createElement('div');
  t.className='toast '+(type||'info');
  t.textContent=msg;
  c.appendChild(t);
  setTimeout(function(){ t.style.opacity='0'; setTimeout(function(){ t.remove(); }, 250); }, 2800);
}
function copyText(txt, btn){
  if(!navigator.clipboard){
    var ta=document.createElement('textarea'); ta.value=txt; document.body.appendChild(ta); ta.select();
    try{document.execCommand('copy');}catch(e){}
    ta.remove();
    showToast('Copied!', 'success');
    return;
  }
  navigator.clipboard.writeText(String(txt||'')).then(function(){
    if(btn){
      var old=btn.textContent; btn.textContent='Copied!';
      setTimeout(function(){ btn.textContent=old; }, 1400);
    }
    showToast('Copied to clipboard', 'success');
  });
}
(function(){
  try{
    setTheme(localStorage.getItem('ap_theme')||'dark');
    setDensity(localStorage.getItem('ap_density')||'comfortable');
    setFont(localStorage.getItem('ap_font')||'Manrope');
  }catch(e){}
  function tickUtc(){
    var el=document.getElementById('liveClockUtc');
    if(el){
      var d=new Date();
      el.textContent = String(d.getUTCHours()).padStart(2,'0')+':'+String(d.getUTCMinutes()).padStart(2,'0')+':'+String(d.getUTCSeconds()).padStart(2,'0');
    }
  }
  tickUtc();
  setInterval(tickUtc, 1000);
})();
"""


def render_auth_page(
    title: str,
    brand_name: str,
    brand_logo: str,
    body_html: str,
    owner_enabled: bool = True,
    owner_link: str = "https://t.me/",
) -> str:
    owner_btn = ""
    if owner_enabled and owner_link:
        owner_btn = f"""
        <div style="text-align:center;margin-top:16px;">
          <a href="{esc(owner_link)}" target="_blank" rel="noopener"
            style="display:inline-flex;align-items:center;gap:8px;background:linear-gradient(135deg,#8b5cf6,#a78bfa);color:#fff;font-weight:800;padding:12px 22px;border-radius:12px;font-size:13.5px;box-shadow:0 4px 20px rgba(139,92,246,.35);">
            Panel Owner &rarr;
          </a>
        </div>"""

    return f"""<!doctype html>
<html lang="en" data-theme="dark" data-accent="pink">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1"/>
  <title>{esc(title)} — {esc(brand_name)}</title>
  <link rel="icon" href="{esc(brand_logo)}"/>
  <style>
    {BASE_CSS}
    body {{ display:flex; align-items:center; justify-content:center; padding:20px; position:relative; overflow-x:hidden; }}
    .orb {{ position:fixed; border-radius:50%; filter:blur(80px); opacity:.24; pointer-events:none; z-index:0; }}
    .orb1 {{ width:380px; height:380px; background:var(--accent); top:-10%; left:-10%; }}
    .orb2 {{ width:340px; height:340px; background:#8b5cf6; bottom:-10%; right:-10%; }}
    .auth-wrap {{ position:relative; z-index:2; width:100%; max-width:430px; }}
    .auth-brand {{ text-align:center; margin-bottom:20px; }}
    .auth-logo {{ width:54px; height:54px; border-radius:14px; margin:0 auto 10px; background:#fff; padding:4px; overflow:hidden; box-shadow:0 8px 26px rgba(var(--accent-rgb),.32); }}
    .auth-logo img {{ width:100%; height:100%; object-fit:contain; border-radius:10px; }}
    .auth-brand h1 {{ font-size:22px; font-weight:900; letter-spacing:-.02em; }}
    .auth-brand p {{ font-size:12.5px; color:var(--text2); }}
    .theme-fab {{ position:fixed; top:16px; right:16px; z-index:10; width:38px; height:38px; border-radius:10px; background:var(--card); border:1px solid var(--border); color:var(--text); font-size:16px; }}
  </style>
</head>
<body>
  <div class="orb orb1"></div>
  <div class="orb orb2"></div>
  <button class="theme-fab" type="button" onclick="setTheme(document.documentElement.getAttribute('data-theme')==='light'?'dark':'light')" title="Toggle theme">&#9680;</button>
  <div class="auth-wrap">
    <div class="auth-brand">
      <div class="auth-logo"><img src="{esc(brand_logo)}" alt="logo"/></div>
      <h1>{esc(brand_name)}</h1>
      <p>Professional Number Management Platform</p>
    </div>
    <div class="card">{body_html}</div>
    {owner_btn}
  </div>
  <script>{COMMON_JS}</script>
</body>
</html>"""


def render_shell(
    *,
    title: str,
    subtitle: str,
    brand_name: str,
    brand_logo: str,
    panel_subtitle: str,
    accent: str,
    nav_sections: List[Tuple[str, List[Tuple[str, str, str, bool]]]],
    active_href: str,
    content_html: str,
    balance_usdt: Optional[float] = None,
    role_badge: str = "",
    show_dev_cta: bool = False,
    extra_js: str = "",
) -> str:
    nav_html_parts: List[str] = []
    for sec_title, items in nav_sections:
        nav_html_parts.append(f'<div class="nav-section-label">{esc(sec_title)}</div>')
        for href, icon, label, is_danger in items:
            cls = "nav-item"
            if href == active_href:
                cls += " active"
            if is_danger:
                cls += " danger"
            dot = '<span class="nav-dot"></span>' if href == active_href else ""
            nav_html_parts.append(
                f'<a href="{esc(href)}" class="{cls}"><span class="nav-ic">{icon}</span><span>{esc(label)}</span>{dot}</a>'
            )

    dev_cta_html = ""
    if show_dev_cta:
        dev_cta_html = """
        <a href="/dev" class="dev-cta-card">
          <div class="dev-cta-top"><span class="dev-cta-badge">DEV</span><span style="font-size:11px;color:#a78bfa;font-weight:800">&lt;/&gt;</span></div>
          <div class="dev-cta-heading">Are you a developer?</div>
          <div class="dev-cta-row"><span>See the API documentation</span><span class="dev-cta-view">View</span></div>
        </a>"""

    bal_html = ""
    if balance_usdt is not None:
        bal_html = f'<div class="header-balance" id="headerBalanceBox"><span id="headerBalanceVal">{money(balance_usdt)}</span></div>'

    role_html = f'<span class="role-chip">{esc(role_badge)}</span>' if role_badge else ""

    return f"""<!doctype html>
<html lang="en" data-theme="dark" data-accent="{esc(accent)}">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1"/>
  <title>{esc(title)} — {esc(brand_name)}</title>
  <link rel="icon" href="{esc(brand_logo)}"/>
  <style>{BASE_CSS}</style>
</head>
<body>
  <div class="toast-container" id="toastContainer"></div>
  <div class="sidebar-overlay" id="sidebarOverlay" onclick="toggleSidebar()"></div>
  <div class="tweaks-backdrop" id="tweaksBackdrop" onclick="closeTweaks()"></div>

  <div class="tweaks-panel" id="tweaksPanel">
    <div style="display:flex;align-items:center;justify-content:space-between;">
      <strong style="font-size:15px;">Theme &amp; Appearance</strong>
      <button type="button" class="btn btn-sm" onclick="closeTweaks()">Close</button>
    </div>
    <div>
      <div class="form-label" style="margin-bottom:6px;">Theme</div>
      <div class="tweaks-grid">
        <button type="button" id="themeLight" class="tweaks-option" onclick="setTheme('light')">Light</button>
        <button type="button" id="themeDark" class="tweaks-option" onclick="setTheme('dark')">Dark</button>
      </div>
    </div>
    <div>
      <div class="form-label" style="margin-bottom:6px;">Density</div>
      <div class="tweaks-grid">
        <button type="button" id="densityComfy" class="tweaks-option" onclick="setDensity('comfortable')">Comfortable</button>
        <button type="button" id="densityCompact" class="tweaks-option" onclick="setDensity('compact')">Compact</button>
      </div>
    </div>
    <div>
      <div class="form-label" style="margin-bottom:6px;">Font</div>
      <div style="display:flex;flex-direction:column;gap:6px;">
        <button type="button" data-font="Manrope" class="tweaks-option font-option" onclick="setFont('Manrope')">Manrope</button>
        <button type="button" data-font="Inter" class="tweaks-option font-option" onclick="setFont('Inter')">Inter</button>
        <button type="button" data-font="system-ui" class="tweaks-option font-option" onclick="setFont('system-ui')">System UI</button>
      </div>
    </div>
  </div>

  <div class="app-shell">
    <aside class="sidebar" id="sidebar">
      <div class="sidebar-brand">
        <div class="brand-icon"><img src="{esc(brand_logo)}" alt="logo"/></div>
        <div>
          <div class="brand-name">{esc(brand_name)}</div>
          <div class="brand-sub">{esc(panel_subtitle)}</div>
        </div>
      </div>
      <nav class="sidebar-nav">
        {''.join(nav_html_parts)}
      </nav>
      <div class="sidebar-footer">
        <button type="button" class="tweaks-btn" onclick="openTweaks()">
          <div class="tweaks-dot">&#9881;</div>
          <div>
            <div style="font-size:13px;font-weight:800;">Tweaks</div>
            <div style="font-size:10.5px;color:var(--muted);">Theme &amp; Appearance</div>
          </div>
        </button>
        {dev_cta_html}
      </div>
    </aside>

    <div class="main-area">
      <header class="topbar">
        <div class="topbar-left">
          <button type="button" class="hamburger-btn" onclick="toggleSidebar()">&#9776;</button>
          <div class="topbar-title">
            <h2>{esc(title)}</h2>
            <div class="topbar-sub">
              <span class="mono" id="liveClockUtc">--:--:--</span>
              <span>UTC+0</span>
              {f'<span>&middot; {esc(subtitle)}</span>' if subtitle else ''}
            </div>
          </div>
        </div>
        <div class="topbar-right">
          {role_html}
          {bal_html}
          <button type="button" class="btn btn-sm" onclick="setTheme(document.documentElement.getAttribute('data-theme')==='light'?'dark':'light')" title="Toggle Light/Dark">&#9680;</button>
        </div>
      </header>
      <main class="page-content">
        {content_html}
      </main>
    </div>
  </div>

  <script>{COMMON_JS}</script>
  {f'<script>{extra_js}</script>' if extra_js else ''}
</body>
</html>"""
