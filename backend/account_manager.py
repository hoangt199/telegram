# -*- coding: utf-8 -*-
from __future__ import annotations
import asyncio, json, os, re, threading, uuid
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional

DATA_ROOT = Path(os.environ.get("DATA_ROOT", "/data"))
ZALO_DOMAINS = ("zalo.me", "zaloapp.com")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
STEALTH_JS = """
Object.defineProperty(navigator,'webdriver',{get:()=>undefined});
Object.defineProperty(navigator,'plugins',{get:()=>[1,2,3,4,5]});
Object.defineProperty(navigator,'languages',{get:()=>['vi-VN','vi','en-US']});
Object.defineProperty(navigator,'platform',{get:()=>'Win32'});
window.chrome={runtime:{},loadTimes:function(){},csi:function(){},app:{}};
"""

SCROLL_ALL_JS = """
(()=>{
  const sels=['[class*="conv-list"]','[class*="ConvList"]','[class*="conversation-list"]',
    '[class*="listContent"]','[class*="sidebar"]','[class*="chatList"]','[data-testid="conv-list"]'];
  let hit=0;
  for(const s of sels){
    for(const el of document.querySelectorAll(s)){
      if(el.scrollHeight>el.clientHeight+50){
        const b=el.scrollTop; el.scrollTop+=900;
        el.dispatchEvent(new Event('scroll',{bubbles:true}));
        if(el.scrollTop!==b) hit++;
      }
    }
  }
  if(!hit){
    const all=[...document.querySelectorAll('*')].filter(e=>
      e.scrollHeight>e.clientHeight+200&&e.offsetWidth>60&&e.offsetWidth<600&&e.offsetHeight>300&&
      getComputedStyle(e).overflowY!=='visible');
    all.sort((a,b)=>b.scrollHeight-a.scrollHeight);
    if(all[0]){all[0].scrollTop+=900;all[0].dispatchEvent(new Event('scroll',{bubbles:true}));hit++;}
  }
  return hit;
})()
"""

EXTRACT_FROM_JS = r"""
(()=>{
  const CK=new Set(['peerId','convId','dName','lastMsg','un_time']);
  function find(o,d=0){
    if(d>7||!o)return null;
    if(Array.isArray(o)&&o.length&&typeof o[0]==='object'&&[...CK].some(k=>k in o[0]))return o;
    if(typeof o==='object'){
      for(const k of ['convList','conversations','convs','data','items','list']){
        const r=find(o[k],d+1);if(r)return r;
      }
      for(const v of Object.values(o)){const r=find(v,d+1);if(r)return r;}
    }
    return null;
  }
  for(const root of [document.getElementById('app'),document.getElementById('root'),
      document.querySelector('[id*="app"]')].filter(Boolean)){
    const key=Object.keys(root).find(k=>k.startsWith('__reactFiber')||k.startsWith('__reactInternalInstance'));
    if(!key)continue;
    let node=root[key];
    for(let i=0;i<300&&node;i++){
      for(const src of[node.memoizedProps,node.memoizedState]){
        if(!src){continue;}
        const store=src.store||(src.element&&src.element.props&&src.element.props.store);
        if(store&&store.getState){const r=find(store.getState());if(r&&r.length>2)return JSON.stringify(r);}
      }
      node=node.return;
    }
  }
  for(const k of['__store','_store','ZaloStore','__convList','__conversations']){
    try{const v=window[k];if(!v)continue;
      const s=typeof v.getState==='function'?v.getState():v;
      const r=find(s);if(r&&r.length>2)return JSON.stringify(r);
    }catch(e){}
  }
  return null;
})()
"""

PAGINATE_JS = """
async (lastId) => {
  const hosts=['https://tt-convers-wpa.chat.zalo.me','https://wpa.chat.zalo.me'];
  const paths=['/api/conversation/getlist','/api/conv/getlist','/api/getlistconv'];
  for(const h of hosts){
    for(const p of paths){
      try{
        const u=h+p+'?zpw_ver=682&zpw_type=30&count=50'+(lastId?'&lastId='+lastId:'');
        const r=await fetch(u,{credentials:'include',headers:{'Accept':'application/json','Referer':'https://chat.zalo.me/'}});
        if(!r.ok)continue;
        const d=await r.json();
        if(d&&(d.data||d.convList||d.conversations))return JSON.stringify(d);
      }catch(e){}
    }
  }
  return null;
}
"""

SYNC_JS = """
(() => {
  // Find buttons with sync text
  const buttons = Array.from(document.querySelectorAll('button, [role="button"], [onclick]'));
  for (const btn of buttons) {
    const text = (btn.textContent || btn.innerText || '').toLowerCase();
    if (text.includes('đồng bộ') || text.includes('sync') || text.includes('đồng bộ tài khoản') || text.includes('sync account')) {
      if (btn.offsetParent !== null) { // visible
        btn.click();
        return true;
      }
    }
  }
  // Also check for common classes or data attributes
  const syncEls = document.querySelectorAll('[class*="sync"], [data-testid*="sync"], [class*="dongbo"], [class*="sync-account"]');
  for (const el of syncEls) {
    if (el.offsetParent !== null && (el.tagName === 'BUTTON' || el.onclick || el.getAttribute('role') === 'button')) {
      el.click();
      return true;
    }
  }
  return false;
})()
"""


# --------------- helpers ---------------------------------------------------

def _now():
    return datetime.now(tz=timezone.utc).isoformat()

def _is_login_page(title, url):
    t = title.lower()
    return any(x in t for x in ("đăng nhập","dang nhap","login","sign in")) or "id.zalo.me" in url

def _deep_find(obj, depth=0):
    KEYS = {"peerId","convId","dName","lastMsg","un_time"}
    if depth > 8 or obj is None:
        return []
    if isinstance(obj, list) and obj and isinstance(obj[0], dict):
        if KEYS & set(obj[0].keys()):
            return obj
    if isinstance(obj, dict):
        for k in ("convList","conversations","convs","data","items","list"):
            r = _deep_find(obj.get(k), depth+1)
            if r: return r
        for v in obj.values():
            r = _deep_find(v, depth+1)
            if r: return r
    return []

def _norm(item):
    lm = item.get("last_msg") or item.get("lastMsg") or {}
    if isinstance(lm, str): lm = {}
    raw = item.get("un_time") or item.get("timestamp") or item.get("update_time") or lm.get("ts")
    ts = None
    if raw:
        try:
            t = float(raw)
            if t > 1e12: t /= 1000
            ts = datetime.fromtimestamp(t, tz=timezone.utc).isoformat()
        except Exception: pass
    return {
        "peer_id":      item.get("peerId") or item.get("peer_id") or item.get("convId"),
        "sender_name":  item.get("dName") or item.get("name") or item.get("sender_name") or "?",
        "last_message": (item.get("lastMsg") or item.get("last_message") or lm.get("content") or ""),
        "timestamp":    ts,
        "type":         item.get("type", 0),
    }


# --------------- enums / exceptions ----------------------------------------

class AccountStatus(str, Enum):
    NO_SESSION = "no_session"
    QR_PENDING = "qr_pending"
    ACTIVE     = "active"
    EXPIRED    = "expired"

class JobStatus(str, Enum):
    QUEUED  = "queued"
    RUNNING = "running"
    DONE    = "done"
    FAILED  = "failed"

class SessionExpiredError(Exception):
    pass


# --------------- AccountManager --------------------------------------------

class AccountManager:
    REG = "_accounts.json"

    def __init__(self):
        DATA_ROOT.mkdir(parents=True, exist_ok=True)
        self._reg: Dict[str, Dict] = {}
        self._lock = threading.Lock()
        self._load_reg()

    # --- CRUD ---

    def create_account(self, name: str, account_id: str = "") -> Dict:
        aid = re.sub(r"[^\w\-]", "_", (account_id.strip() or name.strip() or str(uuid.uuid4())[:8]))
        with self._lock:
            if aid in self._reg:
                return dict(self._reg[aid])
            acc = {"account_id":aid,"name":name or aid,"status":AccountStatus.NO_SESSION,
                   "login_msg":"","created_at":_now(),"updated_at":_now(),"last_sync":None,"total_conversations":0,"qr_generated_at":None}
            self._reg[aid] = acc
            (DATA_ROOT / aid).mkdir(parents=True, exist_ok=True)
        self._save_reg(); return dict(acc)

    def list_accounts(self) -> List[Dict]:
        with self._lock: return [dict(a) for a in self._reg.values()]

    def get_account(self, aid: str) -> Optional[Dict]:
        with self._lock:
            a = self._reg.get(aid); return dict(a) if a else None

    def delete_account(self, aid: str) -> bool:
        with self._lock:
            if aid not in self._reg: return False
            del self._reg[aid]
        self._save_reg(); return True
    
    def reset_session(self, aid: str) -> Dict:
        """Reset session to allow fresh QR login"""
        acc = self.get_account(aid)
        if not acc: raise ValueError(f"Account '{aid}' not found.")
        
        # Delete QR file if exists
        qr_path = self.get_qr_path(aid)
        if qr_path.exists():
            try: qr_path.unlink()
            except Exception: pass
        
        self._upd_acc(aid, status=AccountStatus.NO_SESSION, login_msg="Session reset. Ready for new login.", qr_generated_at=None)
        return {"account_id": aid, "status": "reset", "message": "Session reset successfully."}

    # --- login ---

    def start_login(self, aid: str) -> Dict:
        acc = self.get_account(aid)
        if not acc: raise ValueError(f"Account '{aid}' not found.")
        with self._lock:
            if self._reg[aid]["status"] == AccountStatus.QR_PENDING:
                return {"status":"already_running","message":"Login already in progress."}
        self._upd_acc(aid, status=AccountStatus.QR_PENDING, login_msg="Starting browser…")
        threading.Thread(target=self._login_worker, args=(aid,), daemon=True).start()
        return {"status":"started","message":"Browser started. Poll GET /accounts/{id}/login/status"}

    def get_login_status(self, aid: str) -> Dict:
        acc = self.get_account(aid)
        if not acc: raise ValueError(f"Account '{aid}' not found.")
        
        # Check QR expiration
        qr_expired = False
        qr_remaining = None
        if acc["status"] == AccountStatus.QR_PENDING and acc.get("qr_generated_at"):
            from datetime import datetime, timezone
            qr_dt = datetime.fromisoformat(acc["qr_generated_at"])
            age = (datetime.now(tz=timezone.utc) - qr_dt).total_seconds()
            qr_remaining = max(0, 300 - int(age))  # 5 minutes = 300 seconds
            if age > 300:
                qr_expired = True
                # Auto-reset to NO_SESSION
                self._upd_acc(aid, status=AccountStatus.NO_SESSION, login_msg="QR expired. Please start login again.", qr_generated_at=None)
                acc = self.get_account(aid)  # Refresh account data
        
        result = {
            "account_id": aid,
            "status": acc["status"],
            "message": acc["login_msg"],
            "qr_url": f"/accounts/{aid}/qr" if acc["status"]==AccountStatus.QR_PENDING else None,
        }
        
        if qr_remaining is not None:
            result["qr_remaining_seconds"] = qr_remaining
            result["qr_expired"] = qr_expired
        
        return result

    def get_qr_path(self, aid: str) -> Path:
        return DATA_ROOT / aid / "qr.png"
    
    def quick_regenerate_qr(self, aid: str) -> Dict:
        """Quick QR regeneration without waiting for full login"""
        acc = self.get_account(aid)
        if not acc: raise ValueError(f"Account '{aid}' not found.")
        
        # If already QR_PENDING, just update timestamp
        if acc["status"] == AccountStatus.QR_PENDING:
            self._upd_acc(aid, qr_generated_at=_now())
            return {"status": "qr_ready", "message": "QR regenerated", "qr_url": f"/accounts/{aid}/qr"}
        
        # Start fresh login in background
        self._upd_acc(aid, status=AccountStatus.QR_PENDING, login_msg="Starting browser…")
        threading.Thread(target=self._quick_qr_worker, args=(aid,), daemon=True).start()
        return {"status": "started", "message": "QR generation started", "qr_url": f"/accounts/{aid}/qr"}
    
    def _quick_qr_worker(self, aid: str):
        """Quick QR generation without waiting for login"""
        loop = asyncio.new_event_loop(); asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._quick_qr_async(aid))
        except Exception as e:
            self._upd_acc(aid, login_msg=f"QR generation failed: {e}")
        finally: loop.close()
    
    async def _quick_qr_async(self, aid: str):
        """Generate QR quickly with short timeout"""
        from playwright.async_api import async_playwright
        sess = DATA_ROOT / aid / "session"; sess.mkdir(parents=True, exist_ok=True)
        qr = DATA_ROOT / aid / "qr.png"
        
        try:
            async with async_playwright() as pw:
                self._upd_acc(aid, login_msg="Launching browser…")
                ctx = await pw.chromium.launch_persistent_context(
                    user_data_dir=str(sess), headless=True,
                    args=["--no-sandbox","--disable-dev-shm-usage","--disable-blink-features=AutomationControlled"],
                    user_agent=UA, viewport={"width":1280,"height":800}, locale="vi-VN", timezone_id="Asia/Ho_Chi_Minh")
                await ctx.add_init_script(STEALTH_JS)
                page = ctx.pages[0] if ctx.pages else await ctx.new_page()
                
                self._upd_acc(aid, login_msg="Opening chat.zalo.me…")
                try: 
                    await page.goto("https://chat.zalo.me/", wait_until="domcontentloaded", timeout=15000)
                except Exception: 
                    self._upd_acc(aid, login_msg="Page load timeout, continuing…")
                
                # Wait longer for page to render (8-10 seconds)
                self._upd_acc(aid, login_msg="Waiting for page to render…")
                await asyncio.sleep(8)
                
                title, url = await page.title(), page.url
                self._upd_acc(aid, login_msg=f"Page title: {title[:50]}…")
                
                # If on QR/login page, screenshot immediately
                if _is_login_page(title, url):
                    self._upd_acc(aid, login_msg="Taking QR screenshot…")
                    try: 
                        await page.screenshot(path=str(qr), full_page=True)
                        # Verify screenshot was created
                        if qr.exists():
                            self._upd_acc(aid, 
                                        status=AccountStatus.QR_PENDING,
                                        login_msg=f"QR ready — /accounts/{aid}/qr", 
                                        qr_generated_at=_now())
                        else:
                            self._upd_acc(aid, login_msg="QR screenshot failed: file not created")
                    except Exception as e: 
                        self._upd_acc(aid, login_msg=f"Screenshot error: {str(e)[:100]}")
                else:
                    # Already logged in
                    self._upd_acc(aid, status=AccountStatus.ACTIVE, login_msg="Already logged in", qr_generated_at=None)
                
                await ctx.close()
        except Exception as e:
            self._upd_acc(aid, login_msg=f"QR generation error: {str(e)[:80]}")

    # --- jobs ---

    def create_job(self, aid: str, scroll_rounds: int = 60) -> str:
        acc = self.get_account(aid)
        if not acc: raise ValueError(f"Account '{aid}' not found.")
        if acc["status"] == AccountStatus.NO_SESSION:
            raise ValueError("No session — please login first.")
        if acc["status"] == AccountStatus.EXPIRED:
            raise SessionExpiredError("Session expired — please login again.")
        if acc["status"] == AccountStatus.QR_PENDING:
            raise ValueError("Login in progress — wait for QR scan.")
        jid = str(uuid.uuid4())[:12]
        job = {"job_id":jid,"account_id":aid,"status":JobStatus.QUEUED,"progress":"Queued",
               "total":0,"output_file":str(DATA_ROOT/aid/"conversations.json"),
               "error":None,"created_at":_now(),"updated_at":_now()}
        self._save_job(aid, jid, job)
        threading.Thread(target=self._job_worker, args=(aid,jid,scroll_rounds), daemon=True).start()
        return jid

    def get_job(self, aid: str, jid: str) -> Optional[Dict]:
        return self._load_jobs(aid).get(jid)

    def list_jobs(self, aid: str) -> List[Dict]:
        jobs = self._load_jobs(aid)
        return sorted(jobs.values(), key=lambda j: j.get("created_at",""), reverse=True)

    def list_all_jobs(self) -> List[Dict]:
        all_jobs = []
        with self._lock: accounts = list(self._reg.keys())
        for a in accounts: all_jobs.extend(self.list_jobs(a))
        return sorted(all_jobs, key=lambda j: j.get("created_at",""), reverse=True)

    # --- private registry ---

    def _upd_acc(self, aid: str, **kw):
        with self._lock:
            if aid in self._reg:
                self._reg[aid].update(kw); self._reg[aid]["updated_at"] = _now()
        self._save_reg()

    def _save_reg(self):
        try:
            with self._lock: snap = {k: dict(v) for k,v in self._reg.items()}
            (DATA_ROOT/self.REG).write_text(json.dumps(snap,ensure_ascii=False,indent=2),encoding="utf-8")
        except Exception: pass

    def _load_reg(self):
        try:
            data = json.loads((DATA_ROOT/self.REG).read_text(encoding="utf-8"))
            for a in data.values():
                if a.get("status") == AccountStatus.QR_PENDING:
                    a["status"] = AccountStatus.NO_SESSION
                    a["login_msg"] = "Server restarted. Please login again."
            self._reg = data
        except Exception: pass

    def _load_jobs(self, aid: str) -> Dict:
        try: return json.loads((DATA_ROOT/aid/"_jobs.json").read_text(encoding="utf-8"))
        except Exception: return {}

    def _save_job(self, aid: str, jid: str, job: Dict):
        jobs = self._load_jobs(aid); jobs[jid] = job
        try: (DATA_ROOT/aid/"_jobs.json").write_text(json.dumps(jobs,ensure_ascii=False,indent=2),encoding="utf-8")
        except Exception: pass

    def _upd_job(self, aid: str, jid: str, **kw):
        jobs = self._load_jobs(aid)
        if jid in jobs:
            jobs[jid].update(kw); jobs[jid]["updated_at"] = _now()
        try: (DATA_ROOT/aid/"_jobs.json").write_text(json.dumps(jobs,ensure_ascii=False,indent=2),encoding="utf-8")
        except Exception: pass

    # --- login worker ---

    def _login_worker(self, aid: str):
        loop = asyncio.new_event_loop(); asyncio.set_event_loop(loop)
        try:
            r = loop.run_until_complete(self._login_async(aid))
            if r == "success":
                self._upd_acc(aid, status=AccountStatus.ACTIVE, login_msg="Login successful.", qr_generated_at=None)
            else:
                self._upd_acc(aid, status=AccountStatus.NO_SESSION, login_msg=f"Login failed: {r}", qr_generated_at=None)
        except Exception as e:
            self._upd_acc(aid, status=AccountStatus.NO_SESSION, login_msg=f"Error: {e}", qr_generated_at=None)
        finally: loop.close()

    async def _login_async(self, aid: str) -> str:
        from playwright.async_api import async_playwright
        sess = DATA_ROOT / aid / "session"; sess.mkdir(parents=True, exist_ok=True)
        qr   = DATA_ROOT / aid / "qr.png"
        async with async_playwright() as pw:
            ctx = await pw.chromium.launch_persistent_context(
                user_data_dir=str(sess), headless=True,
                args=["--no-sandbox","--disable-dev-shm-usage","--disable-blink-features=AutomationControlled"],
                user_agent=UA, viewport={"width":1280,"height":800}, locale="vi-VN", timezone_id="Asia/Ho_Chi_Minh")
            await ctx.add_init_script(STEALTH_JS)
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            self._upd_acc(aid, login_msg="Opening chat.zalo.me…")
            try: await page.goto("https://chat.zalo.me/", wait_until="domcontentloaded", timeout=30000)
            except Exception: pass
            await asyncio.sleep(10)
            title, url = await page.title(), page.url
            if _is_login_page(title, url):
                self._upd_acc(aid, login_msg=f"QR ready — /accounts/{aid}/qr", qr_generated_at=_now())
                try: 
                    await page.screenshot(path=str(qr), full_page=True)
                    # Verify screenshot was created
                    if not qr.exists():
                        self._upd_acc(aid, login_msg="Warning: QR file not created")
                except Exception as e: 
                    self._upd_acc(aid, login_msg=f"Screenshot error: {e}")
                async def _ref():
                    for _ in range(29):
                        await asyncio.sleep(10)
                        try: await page.screenshot(path=str(qr))
                        except Exception: break
                t = asyncio.ensure_future(_ref())
                try:
                    await page.wait_for_url(lambda u: "chat.zalo.me" in u and "id.zalo.me" not in u, timeout=300_000)
                    t.cancel(); await asyncio.sleep(8)
                except Exception:
                    t.cancel(); await ctx.close()
                    return "QR timeout (5 min)"
            title, url = await page.title(), page.url
            if _is_login_page(title, url):
                await ctx.close(); return f"Still on login page: '{title}'"
            await ctx.close(); return "success"

    # --- job worker ---

    def _job_worker(self, aid: str, jid: str, scroll_rounds: int):
        self._upd_job(aid, jid, status=JobStatus.RUNNING, progress="Launching browser…")
        loop = asyncio.new_event_loop(); asyncio.set_event_loop(loop)
        try:
            total = loop.run_until_complete(self._extract(aid, jid, scroll_rounds))
            self._upd_job(aid, jid, status=JobStatus.DONE, progress=f"Done — {total} conversations", total=total)
            self._upd_acc(aid, last_sync=_now(), total_conversations=total)
        except SessionExpiredError:
            self._upd_job(aid, jid, status=JobStatus.FAILED, progress="Session expired", error="Session expired")
            self._upd_acc(aid, status=AccountStatus.EXPIRED, login_msg="Session expired. Login again.")
        except Exception as e:
            self._upd_job(aid, jid, status=JobStatus.FAILED, progress=f"Failed: {e}", error=str(e))
        finally: loop.close()

    async def _extract(self, aid: str, jid: str, scroll_rounds: int) -> int:
        from playwright.async_api import async_playwright
        sess = DATA_ROOT / aid / "session"
        if not sess.exists(): raise SessionExpiredError("No session dir.")
        acct_dir = DATA_ROOT / aid
        bucket: Dict[str, Dict] = {}

        def _ingest(items) -> int:
            n = 0
            for item in (items or []):
                if not isinstance(item, dict): continue
                k = item.get("peerId") or item.get("convId") or item.get("peer_id")
                if not k: continue
                if str(k) not in bucket: n += 1
                bucket[str(k)] = _norm(item)
            return n

        def _ingest_raw(obj) -> int:
            return _ingest(_deep_find(obj))

        async with async_playwright() as pw:
            ctx = await pw.chromium.launch_persistent_context(
                user_data_dir=str(sess), headless=True,
                args=["--no-sandbox","--disable-dev-shm-usage","--disable-blink-features=AutomationControlled"],
                user_agent=UA, viewport={"width":1280,"height":900}, locale="vi-VN", timezone_id="Asia/Ho_Chi_Minh")
            await ctx.add_init_script(STEALTH_JS)

            async def on_resp(resp):
                if not any(d in resp.url for d in ZALO_DOMAINS): return
                try:
                    body = await resp.json()
                    if _ingest_raw(body):
                        self._upd_job(aid, jid, total=len(bucket), progress=f"[API] {len(bucket)} convs…")
                except Exception: pass
            ctx.on("response", on_resp)

            def on_ws(ws):
                def on_frame(payload):
                    try:
                        txt = payload.get("text","") if isinstance(payload,dict) else str(payload)
                        if txt: _ingest_raw(json.loads(txt))
                    except Exception: pass
                ws.on("framereceived", on_frame)
            ctx.on("websocket", on_ws)

            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            self._upd_job(aid, jid, progress="Loading chat.zalo.me…")
            try: await page.goto("https://chat.zalo.me/", wait_until="domcontentloaded", timeout=30000)
            except Exception: pass
            self._upd_job(aid, jid, progress="Waiting 20s for SPA…")
            await asyncio.sleep(20)

            if _is_login_page(await page.title(), page.url):
                await ctx.close(); raise SessionExpiredError("Session expired.")

            # Sync step
            self._upd_job(aid, jid, progress="Checking for sync…")
            try:
                synced = await page.evaluate(SYNC_JS)
                if synced:
                    self._upd_job(aid, jid, progress="Sync clicked, waiting 15s…")
                    await asyncio.sleep(15)
                else:
                    self._upd_job(aid, jid, progress="No sync needed")
            except Exception: pass

            # JS store extraction
            try:
                raw = await page.evaluate(EXTRACT_FROM_JS)
                if raw:
                    items = json.loads(raw) if isinstance(raw, str) else raw
                    n = _ingest(items) if isinstance(items, list) else 0
                    if n: self._upd_job(aid, jid, total=len(bucket), progress=f"[JS store] +{n} → {len(bucket)}")
            except Exception: pass

            # Scroll loop
            self._upd_job(aid, jid, progress=f"Scrolling {scroll_rounds} rounds…", total=len(bucket))
            prev, stall = len(bucket), 0
            for i in range(scroll_rounds):
                try: await page.evaluate(SCROLL_ALL_JS)
                except Exception: pass
                try: await page.mouse.wheel(200, 400, delta_y=900)
                except Exception: pass
                await asyncio.sleep(2.0)
                if i % 5 == 0:
                    try:
                        raw = await page.evaluate(EXTRACT_FROM_JS)
                        if raw:
                            items = json.loads(raw) if isinstance(raw, str) else raw
                            if isinstance(items, list): _ingest(items)
                    except Exception: pass
                self._upd_job(aid, jid, progress=f"Scroll {i+1}/{scroll_rounds} — {len(bucket)} convs", total=len(bucket))
                if len(bucket) == prev:
                    stall += 1
                    if stall >= 6:
                        try:
                            if await page.evaluate("(()=>{const el=document.querySelector('[class*=\"conv-list\"],[class*=\"listContent\"]');return el?(el.scrollTop+el.clientHeight>=el.scrollHeight-30):false;})()"):
                                self._upd_job(aid, jid, progress=f"End of list after {i+1} scrolls."); break
                        except Exception: pass
                else: stall = 0
                prev = len(bucket)

            # API pagination
            self._upd_job(aid, jid, progress=f"Paginating… ({len(bucket)} so far)")
            last_id = 0
            for pg in range(1, 31):
                try:
                    raw = await page.evaluate(PAGINATE_JS, last_id)
                    if not raw: break
                    data = json.loads(raw) if isinstance(raw, str) else raw
                    found = _deep_find(data)
                    if not found: break
                    n = _ingest(found)
                    self._upd_job(aid, jid, total=len(bucket), progress=f"Page {pg} +{n} → {len(bucket)}")
                    if n == 0: break
                    last_item = found[-1]
                    new_last = last_item.get("un_time") or last_item.get("update_time") or 0
                    if not new_last or new_last == last_id: break
                    last_id = new_last; await asyncio.sleep(0.5)
                except Exception: break

            try: await page.screenshot(path=str(acct_dir/"last_screenshot.png"))
            except Exception: pass
            await ctx.close()

        convs = list(bucket.values())
        (acct_dir/"conversations.json").write_text(json.dumps(convs, ensure_ascii=False, indent=2), encoding="utf-8")
        (acct_dir/"meta.json").write_text(json.dumps({
            "account_id": aid, "job_id": jid, "extracted_at": _now(),
            "total_conversations": len(convs), "scroll_rounds": scroll_rounds,
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        return len(convs)

