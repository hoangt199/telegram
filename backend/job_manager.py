# -*- coding: utf-8 -*-
"""
job_manager.py
Background job manager for full Zalo data extraction.

Each job:
  - Opens headless Chromium with provided cookies
  - Scrolls the conversation list to trigger Zalo's lazy-loading API
  - Intercepts ALL API responses (captures every conversation batch)
  - Deduplicates by peerId/convId
  - Saves output to  output/<account_id>/conversations.json
"""
from __future__ import annotations

import asyncio
import json
import threading
import uuid
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional

OUTPUT_ROOT = Path(__file__).parent / "output"
JOBS_FILE   = OUTPUT_ROOT / "_jobs.json"

ZALO_DOMAINS = ("zalo.me", "zaloapp.com")

CONV_LIST_PATTERNS = [
    "conversation/getlist", "conv/getlist", "getlistconv",
    "getconvlist", "thread/getlist", "convlist", "getconv",
    "api/conversation", "api/conv",
]

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)

# JS that scrolls the conversation list panel down by one page
SCROLL_CONV_JS = """
(() => {
    const candidates = [
        '[class*="conv-list"]',
        '[class*="ConvList"]',
        '[class*="conversation-list"]',
        '[class*="listContent"]',
        '[class*="sidebar"]',
        '[class*="SideBar"]',
        '[data-testid="conv-list"]',
        '.conv-list',
        '#conv-list',
    ];
    for (const sel of candidates) {
        const el = document.querySelector(sel);
        if (el && el.scrollHeight > el.clientHeight + 50) {
            el.scrollTop += 800;
            return 'scrolled:' + sel;
        }
    }
    // Fallback: find the tallest scrollable side panel
    const els = Array.from(document.querySelectorAll('*')).filter(e =>
        e.scrollHeight > e.clientHeight + 100 &&
        e.offsetWidth  > 80  && e.offsetWidth  < 500 &&
        e.offsetHeight > 300
    );
    if (els.length) {
        els.sort((a, b) => b.scrollHeight - a.scrollHeight);
        els[0].scrollTop += 800;
        return 'scrolled:fallback:' + (els[0].className || els[0].id);
    }
    return 'no-element-found';
})()
"""

# JS to check scroll position (returns true when at bottom)
SCROLL_AT_BOTTOM_JS = """
(() => {
    const candidates = [
        '[class*="conv-list"]', '[class*="ConvList"]',
        '[class*="conversation-list"]', '[class*="listContent"]',
        '[class*="sidebar"]', '[class*="SideBar"]',
    ];
    for (const sel of candidates) {
        const el = document.querySelector(sel);
        if (el && el.scrollHeight > el.clientHeight + 50) {
            return (el.scrollTop + el.clientHeight) >= (el.scrollHeight - 20);
        }
    }
    return false;
})()
"""


# ---------------------------------------------------------------------------

def _now() -> str:
    return datetime.now(tz=timezone.utc).isoformat()


def _deep_find(obj: Any, depth: int = 0) -> List[Dict]:
    """Recursively find a list that looks like Zalo conversation data."""
    CONV_KEYS = {"dName", "name", "lastMsg", "peerId", "convId",
                 "un_time", "sender_name", "last_message", "msgId"}
    if depth > 8 or obj is None:
        return []
    if isinstance(obj, list) and obj and isinstance(obj[0], dict):
        if CONV_KEYS & set(obj[0].keys()):
            return obj
    if isinstance(obj, dict):
        for key in ("conversations", "convList", "convs", "data", "items", "list"):
            r = _deep_find(obj.get(key), depth + 1)
            if r:
                return r
        for v in obj.values():
            r = _deep_find(v, depth + 1)
            if r:
                return r
    return []


def _normalize(item: Dict) -> Dict:
    lm = item.get("last_msg") or item.get("lastMsg") or {}
    if isinstance(lm, str):
        lm = {}
    raw_ts = (item.get("un_time") or item.get("timestamp") or
              item.get("update_time") or lm.get("ts"))
    ts = None
    if raw_ts:
        try:
            t = float(raw_ts)
            if t > 1_000_000_000_000:
                t /= 1000
            ts = datetime.fromtimestamp(t, tz=timezone.utc).isoformat()
        except Exception:
            pass
    return {
        "sender_name":  (item.get("dName") or item.get("name") or
                         item.get("sender_name") or "?"),
        "peer_id":      item.get("peerId") or item.get("peer_id") or item.get("convId"),
        "last_message": (item.get("lastMsg") or item.get("last_message") or
                         lm.get("content") or lm.get("message") or ""),
        "timestamp":    ts,
    }


# ---------------------------------------------------------------------------

class JobStatus(str, Enum):
    QUEUED  = "queued"
    RUNNING = "running"
    DONE    = "done"
    FAILED  = "failed"


class JobManager:
    """Thread-safe in-memory job registry with disk persistence."""

    def __init__(self):
        OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
        self._jobs: Dict[str, Dict] = {}
        self._lock  = threading.Lock()
        self._load()

    # ------------------------------------------------------------------ public

    def create_job(
        self,
        zpsid: str,
        zpw_sek: str,
        zi_token: str = "",
        scroll_rounds: int = 40,
        label: str = "",
    ) -> str:
        """Create and immediately start a background extraction job."""
        job_id   = str(uuid.uuid4())[:12]
        acct_id  = (label.strip() or zpsid[:12]).replace("/", "_").replace(".", "_")
        acct_dir = OUTPUT_ROOT / acct_id

        job: Dict[str, Any] = {
            "job_id":      job_id,
            "account_id":  acct_id,
            "status":      JobStatus.QUEUED,
            "progress":    "Queued — waiting to start",
            "total":       0,
            "output_dir":  str(acct_dir),
            "output_file": None,
            "error":       None,
            "created_at":  _now(),
            "updated_at":  _now(),
        }
        self._set(job_id, job)
        self._persist()

        t = threading.Thread(
            target=self._worker,
            args=(job_id, zpsid, zpw_sek, zi_token, scroll_rounds, acct_dir),
            daemon=True,
        )
        t.start()
        return job_id

    def get(self, job_id: str) -> Optional[Dict]:
        with self._lock:
            j = self._jobs.get(job_id)
            return dict(j) if j else None

    def list_all(self) -> List[Dict]:
        with self._lock:
            return sorted(
                [dict(j) for j in self._jobs.values()],
                key=lambda x: x.get("created_at", ""),
                reverse=True,
            )

    def delete(self, job_id: str) -> bool:
        with self._lock:
            if job_id in self._jobs:
                del self._jobs[job_id]
                self._persist()
                return True
        return False

    # ----------------------------------------------------------------- private

    def _set(self, job_id: str, data: Dict):
        with self._lock:
            self._jobs[job_id] = data

    def _update(self, job_id: str, **kwargs):
        with self._lock:
            if job_id in self._jobs:
                self._jobs[job_id].update(kwargs)
                self._jobs[job_id]["updated_at"] = _now()
        self._persist()

    def _persist(self):
        try:
            with self._lock:
                snapshot = {k: dict(v) for k, v in self._jobs.items()}
            JOBS_FILE.write_text(
                json.dumps(snapshot, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    def _load(self):
        try:
            data = json.loads(JOBS_FILE.read_text(encoding="utf-8"))
            for j in data.values():
                if j.get("status") in (JobStatus.RUNNING, JobStatus.QUEUED):
                    j["status"]  = JobStatus.FAILED
                    j["error"]   = "Server restarted while job was running"
                    j["updated_at"] = _now()
            self._jobs = data
        except Exception:
            pass

    def _worker(
        self,
        job_id: str,
        zpsid: str,
        zpw_sek: str,
        zi_token: str,
        scroll_rounds: int,
        acct_dir: Path,
    ):
        self._update(job_id, status=JobStatus.RUNNING, progress="Launching headless browser…")
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            total = loop.run_until_complete(
                _full_extract(
                    job_id=job_id,
                    manager=self,
                    zpsid=zpsid,
                    zpw_sek=zpw_sek,
                    zi_token=zi_token,
                    scroll_rounds=scroll_rounds,
                    acct_dir=acct_dir,
                )
            )
            out_file = str(acct_dir / "conversations.json")
            self._update(
                job_id,
                status=JobStatus.DONE,
                progress=f"Completed — {total} conversations extracted",
                total=total,
                output_file=out_file,
            )
        except Exception as exc:
            self._update(
                job_id,
                status=JobStatus.FAILED,
                error=str(exc),
                progress=f"Failed: {exc}",
            )
        finally:
            loop.close()


# ---------------------------------------------------------------------------
# Core async extraction (scroll-based, captures all pages)
# ---------------------------------------------------------------------------

async def _full_extract(
    job_id: str,
    manager: JobManager,
    zpsid: str,
    zpw_sek: str,
    zi_token: str,
    scroll_rounds: int,
    acct_dir: Path,
) -> int:
    from playwright.async_api import async_playwright

    acct_dir.mkdir(parents=True, exist_ok=True)

    # keyed by peerId/convId for automatic deduplication
    bucket: Dict[str, Dict] = {}

    def _ingest(items: List[Dict]):
        for item in items:
            key = str(
                item.get("peerId") or item.get("convId") or
                item.get("peer_id") or id(item)
            )
            bucket[key] = _normalize(item)

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=True,
            args=[
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--disable-blink-features=AutomationControlled",
                "--disable-web-security",
                "--lang=vi-VN",
            ],
        )
        context = await browser.new_context(
            user_agent=UA,
            locale="vi-VN",
            timezone_id="Asia/Ho_Chi_Minh",
        )
        page = await context.new_page()

        # ------ inject stealth ------
        await context.add_init_script("""
            Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
            Object.defineProperty(navigator, 'plugins',   { get: () => [1,2,3,4,5] });
            Object.defineProperty(navigator, 'languages', { get: () => ['vi-VN','vi','en-US'] });
            window.chrome = { runtime: {}, loadTimes: function(){}, csi: function(){}, app: {} };
        """)

        # ------ initial navigation to establish domain ------
        try:
            await page.goto("https://chat.zalo.me", wait_until="domcontentloaded", timeout=15000)
        except Exception:
            pass

        # ------ inject cookies ------
        cookies: List[Dict] = []
        for domain in (".zalo.me", "chat.zalo.me", ".chat.zalo.me"):
            cookies.append({"name": "zpsid",   "value": zpsid,   "domain": domain, "path": "/"})
            cookies.append({"name": "zpw_sek", "value": zpw_sek, "domain": domain, "path": "/"})
            if zi_token:
                cookies.append({"name": "__zi", "value": zi_token, "domain": domain, "path": "/"})
        await context.add_cookies(cookies)

        # ------ wire up response interceptor BEFORE reload ------
        async def on_response(resp) -> None:
            url = resp.url
            if not any(d in url for d in ZALO_DOMAINS):
                return
            try:
                body = await resp.json()
            except Exception:
                return
            found = _deep_find(body)
            if found:
                _ingest(found)
                manager._update(
                    job_id,
                    total=len(bucket),
                    progress=f"Intercepted API — {len(bucket)} conversations so far…",
                )

        page.on("response", on_response)

        # ------ reload with injected cookies ------
        manager._update(job_id, progress="Loading chat.zalo.me with session cookies…")
        try:
            await page.reload(wait_until="domcontentloaded", timeout=45000)
        except Exception:
            pass

        # Wait for SPA to boot and fire initial conv-list API call
        manager._update(job_id, progress="Waiting for SPA to boot (15 s)…")
        await asyncio.sleep(15)

        # ------ verify login ------
        title = await page.title()
        if any(kw in title.lower() for kw in ("đăng nhập", "dang nhap", "login", "sign in")):
            await browser.close()
            raise ValueError(
                f"Session cookies are invalid/expired (page title: '{title}'). "
                "Please refresh cookies and create a new job."
            )

        manager._update(
            job_id,
            progress=f"Logged in ('{title}'). Starting scroll — {scroll_rounds} rounds…",
        )

        # ------ scroll loop ------
        prev_count = 0
        stall_rounds = 0

        for i in range(scroll_rounds):
            try:
                scroll_result = await page.evaluate(SCROLL_CONV_JS)
            except Exception:
                scroll_result = "error"

            await asyncio.sleep(1.8)   # let lazy-load API fire

            manager._update(
                job_id,
                progress=(
                    f"Scroll {i+1}/{scroll_rounds} [{scroll_result}] "
                    f"— {len(bucket)} conversations"
                ),
                total=len(bucket),
            )

            # Early exit if we hit the bottom and count hasn't grown
            if len(bucket) == prev_count:
                stall_rounds += 1
                if stall_rounds >= 5:
                    at_bottom = await page.evaluate(SCROLL_AT_BOTTOM_JS)
                    if at_bottom:
                        manager._update(
                            job_id,
                            progress=f"Reached bottom of conversation list after {i+1} scrolls.",
                        )
                        break
            else:
                stall_rounds = 0
            prev_count = len(bucket)

        # ------ DOM scrape fallback ------
        if not bucket:
            manager._update(job_id, progress="API interception empty — trying DOM scrape fallback…")
            DOM_JS = """() => {
                const results = [];
                const selectors = [
                    '[class*="conv-item"]','[class*="ConvItem"]',
                    '[class*="conversation-item"]','[class*="chat-item"]',
                    '[class*="thread-item"]','[data-convid]',
                ];
                for (const sel of selectors) {
                    const els = document.querySelectorAll(sel);
                    if (els.length > 0) {
                        els.forEach(el => {
                            const name = el.querySelector('[class*="name"],[class*="Name"],b,strong')?.innerText?.trim();
                            const msg  = el.querySelector('[class*="msg"],[class*="preview"]')?.innerText?.trim()||'';
                            const ts   = el.querySelector('[class*="time"],time')?.getAttribute('data-ts')||'';
                            if (name) results.push({sender_name:name,last_message:msg,timestamp:ts,_source:'dom'});
                        });
                        if (results.length) break;
                    }
                }
                return results;
            }"""
            try:
                dom_items = await page.evaluate(DOM_JS)
                for item in dom_items:
                    key = item.get("sender_name", str(id(item)))
                    bucket[key] = item
            except Exception:
                pass

        # ------ screenshot for debugging ------
        try:
            await page.screenshot(path=str(acct_dir / "screenshot.png"))
        except Exception:
            pass

        await browser.close()

    # ------ persist results ------
    conversations = list(bucket.values())

    meta = {
        "job_id":               job_id,
        "account_id":           acct_dir.name,
        "extracted_at":         _now(),
        "total_conversations":  len(conversations),
        "scroll_rounds_used":   scroll_rounds,
    }

    (acct_dir / "conversations.json").write_text(
        json.dumps(conversations, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (acct_dir / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    return len(conversations)

