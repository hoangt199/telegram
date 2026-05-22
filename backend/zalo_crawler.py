# -*- coding: utf-8 -*-
"""
zalo_crawler.py
Usage:
  python zalo_crawler.py          # run (reuse saved session if exists)
  python zalo_crawler.py --reset  # clear session and login again
"""
import asyncio
import json
import os
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

# ---------- config -----------------------------------------------------------
ROOT        = Path(__file__).parent
SESSION_DIR = ROOT / ".zalo_session_chrome"
OUTPUT_DIR  = ROOT / "output"
ENV_FILE    = ROOT / "../.env"
CHROME_EXE  = r"C:\Program Files\Google\Chrome\Application\chrome.exe"

# Detect Docker / Linux — use bundled Playwright Chromium instead of real Chrome
_IN_DOCKER = sys.platform != "win32" or not Path(CHROME_EXE).exists()

# Must match your installed Chrome version exactly (currently 147)
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/147.0.7727.117 Safari/537.36"
)

# JS injected into EVERY page before any script runs - erases automation fingerprints
STEALTH_INIT_JS = """
Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
Object.defineProperty(navigator, 'plugins', { get: () => [1,2,3,4,5] });
Object.defineProperty(navigator, 'languages', { get: () => ['vi-VN','vi','en-US','en'] });
Object.defineProperty(navigator, 'platform', { get: () => 'Win32' });
window.chrome = { runtime: {}, loadTimes: function(){}, csi: function(){}, app: {} };
Object.defineProperty(navigator, 'permissions', {
  get: () => ({ query: (p) => Promise.resolve({ state: p.name==='notifications'?'denied':'granted' }) })
});
"""

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

ZALO_DOMAINS = ("zalo.me", "zaloapp.com")
CONV_KEYS    = {
    "dName", "name", "lastMsg", "peerId", "convId",
    "un_time", "sender_name", "last_message", "msgId",
}


# ---------- helpers ----------------------------------------------------------

def load_env():
    env = {}
    try:
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    except FileNotFoundError:
        pass
    return env


def save_env_cookies(zpsid, zpw_sek, zi):
    try:
        text = ENV_FILE.read_text(encoding="utf-8")
    except FileNotFoundError:
        text = ""

    def upsert(t, key, val):
        if not val:
            return t
        pat  = rf"^{key}=.*$"
        line = f"{key}={val}"
        return re.sub(pat, line, t, flags=re.MULTILINE) if re.search(pat, t, re.MULTILINE) else t + f"\n{line}"

    text = upsert(text, "ZALO_ZPSID",    zpsid)
    text = upsert(text, "ZALO_ZPW_SEK",  zpw_sek)
    text = upsert(text, "ZALO_ZI_TOKEN", zi)
    ENV_FILE.write_text(text, encoding="utf-8")
    print(f"[ENV] Cookies saved -> {ENV_FILE}")

    # Also update current process env so /jobs and /extract pick up immediately
    import os as _os
    if zpsid:   _os.environ["ZALO_ZPSID"]    = zpsid
    if zpw_sek: _os.environ["ZALO_ZPW_SEK"]  = zpw_sek
    if zi:      _os.environ["ZALO_ZI_TOKEN"] = zi
    print(f"[ENV] os.environ updated (ZALO_ZPSID={zpsid[:12]}...)")


def deep_find(obj, depth=0):
    """Recursively find a list that looks like a conversation list."""
    if depth > 8 or obj is None:
        return []
    if isinstance(obj, list) and obj and isinstance(obj[0], dict):
        if CONV_KEYS & set(obj[0].keys()):
            return obj
    if isinstance(obj, dict):
        for key in ("conversations", "convList", "convs", "data", "items", "list"):
            r = deep_find(obj.get(key), depth + 1)
            if r:
                return r
        for v in obj.values():
            r = deep_find(v, depth + 1)
            if r:
                return r
    return []


def to_iso(raw_ts):
    if raw_ts is None:
        return None
    try:
        ts = float(raw_ts)
        if ts > 1_000_000_000_000:
            ts /= 1000
        return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
    except Exception:
        return None


def normalize(item):
    lm = item.get("last_msg") or item.get("lastMsg") or {}
    if isinstance(lm, str):
        lm = {}
    return {
        "sender_name":  (item.get("dName") or item.get("name") or
                         item.get("sender_name") or "?"),
        "peer_id":      item.get("peerId") or item.get("peer_id"),
        "last_message": (item.get("lastMsg") or item.get("last_message") or
                         lm.get("content") or lm.get("message") or ""),
        "timestamp":    to_iso(item.get("un_time") or item.get("timestamp") or
                                item.get("update_time") or lm.get("ts")),
    }


# ---------- DOM scraper JS ---------------------------------------------------

DOM_JS = """() => {
    const results = [];
    const selectors = [
        '[class*="conv-item"]', '[class*="ConvItem"]',
        '[class*="conversation-item"]', '[class*="chat-item"]',
        '[class*="thread-item"]', '[class*="listItem"]',
        '[data-convid]', 'li[class*="item"]',
    ];
    for (const sel of selectors) {
        const els = document.querySelectorAll(sel);
        if (els.length > 1) {
            els.forEach(el => {
                const nameEl = el.querySelector(
                    '[class*="name"],[class*="Name"],[class*="title"],b,strong');
                const msgEl  = el.querySelector(
                    '[class*="msg"],[class*="preview"],[class*="content"],span:last-child');
                const timeEl = el.querySelector('[class*="time"],time');
                const name   = nameEl ? nameEl.innerText.trim() : '';
                if (name) results.push({
                    sender_name:  name,
                    last_message: msgEl  ? msgEl.innerText.trim() : '',
                    timestamp:    timeEl ? (timeEl.getAttribute('data-ts') || timeEl.innerText) : '',
                    _source: 'dom',
                });
            });
            if (results.length > 0) break;
        }
    }
    return results;
}"""


# ---------- crawler ----------------------------------------------------------

async def crawl(headless=False, reset=False):
    from playwright.async_api import async_playwright

    if reset and SESSION_DIR.exists():
        # Kill any Chrome using this session dir before deleting
        import subprocess, time
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/IM", "chrome.exe", "/T"],
                           capture_output=True)
        else:
            subprocess.run(["pkill", "-f", "chrome"], capture_output=True)
        time.sleep(2)
        try:
            shutil.rmtree(SESSION_DIR)
        except PermissionError:
            if sys.platform == "win32":
                # Force-delete on Windows via cmd
                import subprocess
                subprocess.run(["cmd", "/c", f"rmdir /s /q \"{SESSION_DIR}\""],
                               capture_output=True)
            else:
                import subprocess
                subprocess.run(["rm", "-rf", str(SESSION_DIR)], capture_output=True)
        print("[INFO] Session cleared.")

    SESSION_DIR.mkdir(parents=True, exist_ok=True)
    has_session = (SESSION_DIR / "Default" / "Cookies").exists()
    print(f"[INFO] Session dir     : {SESSION_DIR}")
    print(f"[INFO] Existing session: {has_session}")
    print(f"[INFO] Chrome exe      : {CHROME_EXE}")

    env        = load_env()
    raw_convs  = []
    api_log    = []

    async with async_playwright() as pw:

        # Import stealth — support both v1.x (stealth_async) and v2.x (Stealth class)
        try:
            from playwright_stealth import Stealth as _Stealth
            _stealth_v2 = True
        except ImportError:
            from playwright_stealth import stealth_async as _stealth_async
            _stealth_v2 = False

        # Launch browser — real Chrome on Windows, bundled Chromium inside Docker/Linux
        _COMMON_ARGS = [
            "--disable-blink-features=AutomationControlled",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-popup-blocking",
            "--disable-infobars",
            "--disable-dev-shm-usage",
            "--disable-background-networking",
            "--disable-sync",
            "--metrics-recording-only",
            "--no-sandbox",
            "--disable-breakpad",
            "--disable-client-side-phishing-detection",
            "--disable-hang-monitor",
            "--disable-prompt-on-repost",
            "--password-store=basic",
            "--use-mock-keychain",
        ]
        _COMMON_CTX = dict(
            user_data_dir       = str(SESSION_DIR),
            ignore_default_args = ["--enable-automation", "--enable-blink-features=IdleDetection"],
            user_agent          = (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/147.0.7727.117 Safari/537.36"
            ),
            viewport            = {"width": 1280, "height": 800},
            locale              = "vi-VN",
            timezone_id         = "Asia/Ho_Chi_Minh",
            args                = _COMMON_ARGS,
        )

        if _IN_DOCKER:
            # Docker/Linux: use bundled Playwright Chromium, always headless
            print("[INFO] Docker/Linux detected — using bundled Chromium (headless)")
            ctx = await pw.chromium.launch_persistent_context(
                headless       = True,
                **_COMMON_CTX,
            )
        else:
            # Windows: use real Chrome so Zalo fingerprint check passes
            print(f"[INFO] Windows detected — using real Chrome: {CHROME_EXE}")
            ctx = await pw.chromium.launch_persistent_context(
                headless        = headless,
                executable_path = CHROME_EXE,
                **_COMMON_CTX,
            )

        # Pre-seed .env cookies (helps if session not yet expired)
        zpsid   = env.get("ZALO_ZPSID", "")
        zpw_sek = env.get("ZALO_ZPW_SEK", "")
        zi      = env.get("ZALO_ZI_TOKEN", "")
        if zpsid and zpw_sek:
            seed = []
            for url in ["https://chat.zalo.me/", "https://wpa.chat.zalo.me/",
                        "https://id.zalo.me/",   "https://zalo.me/"]:
                seed += [
                    {"name": "zpsid",   "value": zpsid,   "url": url,
                     "httpOnly": False, "secure": True},
                    {"name": "zpw_sek", "value": zpw_sek, "url": url,
                     "httpOnly": False, "secure": True},
                ]
                if zi:
                    seed.append({"name": "__zi", "value": zi, "url": url,
                                 "httpOnly": False, "secure": True})
            await ctx.add_cookies(seed)
            print(f"[INFO] Pre-seeded {len(seed)} cookies from .env")

        # Intercept all API responses
        async def on_response(resp):
            url = resp.url
            if not any(d in url for d in ZALO_DOMAINS):
                return
            api_log.append(f"[{resp.status}] {url[:150]}")
            try:
                body = await resp.json()
            except Exception:
                return
            found = deep_find(body)
            if found:
                print(f"  [HIT] {len(found)} convs @ {url[:80]}")
                raw_convs.extend(found)

        ctx.on("response", on_response)

        # Inject stealth script into ALL pages via context init script
        await ctx.add_init_script(STEALTH_INIT_JS)

        page = ctx.pages[0] if ctx.pages else await ctx.new_page()

        # Apply stealth — API differs between v1.x (stealth_async) and v2.x (Stealth class)
        if _stealth_v2:
            stealth = _Stealth(
                navigator_languages_override=("vi-VN", "en-US"),
                navigator_platform_override="Win32",
                navigator_user_agent_override=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/147.0.7727.117 Safari/537.36"
                ),
            )
            await stealth.apply_stealth_async(page)
        else:
            await _stealth_async(page)

        # Extra: patch via CDP to hide webdriver property at the lowest level
        try:
            cdp = await ctx.new_cdp_session(page)
            await cdp.send("Page.addScriptToEvaluateOnNewDocument", {
                "source": STEALTH_INIT_JS
            })
            print("[STEALTH] CDP stealth script injected.")
        except Exception as e:
            print(f"[STEALTH] CDP injection failed (non-fatal): {e}")

        # Navigate
        print("\n[STEP 1] Opening chat.zalo.me ...")
        try:
            await page.goto("https://chat.zalo.me/",
                            wait_until="domcontentloaded", timeout=45_000)
        except Exception as e:
            print(f"  [WARN] goto: {e}")

        # Wait for Zalo SPA to finish async auth check
        print("[STEP 1] Waiting 10s for async auth check to complete...")
        await asyncio.sleep(10)

        title       = await page.title()
        current_url = page.url
        print(f"[STEP 1] Title='{title}' | URL={current_url[:80]}")

        need_login = (
            "dang nhap" in title.lower().replace("\u0103", "a").replace("\u0323", "")
            or "\u0111\u0103ng nh\u1eadp" in title.lower()
            or "login"      in title.lower()
            or "id.zalo.me" in current_url
        )

        if need_login:
            print()
            print("=" * 60)
            print("  >> LOGIN REQUIRED")
            print()

            # --- Save QR screenshot so Docker users can see it ---
            qr_path = OUTPUT_DIR / "qr_screenshot.png"
            try:
                await page.screenshot(path=str(qr_path), full_page=False)
                print(f"  [QR] Screenshot saved → {qr_path}")
                print(f"  [QR] View at: GET http://<host>:8000/login/qr")
            except Exception as _e:
                print(f"  [QR] Screenshot failed: {_e}")

            print()
            print("  Steps:")
            print("  1. Open Zalo app on your phone")
            print("  2. Tap QR scan icon")
            if _IN_DOCKER:
                print("  3. Visit http://localhost:8000/login/qr to see the QR image")
                print("     — OR — use POST /login/manual with cookies from Chrome DevTools")
            else:
                print("  3. Scan QR code in the Chrome window")
            print("  4. Confirm login on your phone")
            print()
            print("  Script will continue automatically after login.")
            print("  Waiting up to 5 minutes...")
            print("=" * 60)
            print()

            # Re-screenshot every 10s so QR image stays fresh
            async def _refresh_qr():
                for _ in range(28):   # max 280s
                    await asyncio.sleep(10)
                    try:
                        await page.screenshot(path=str(qr_path), full_page=False)
                    except Exception:
                        break

            import asyncio as _asyncio
            qr_task = _asyncio.ensure_future(_refresh_qr())

            try:
                await page.wait_for_url(
                    re.compile(r"https://chat\.zalo\.me.*"),
                    timeout=300_000   # 5 minutes
                )
                qr_task.cancel()
                print("[OK] Login successful!")
                print("[INFO] Waiting 15s for SPA to fully initialize...")
                await asyncio.sleep(15)
            except Exception as e:
                qr_task.cancel()
                t = await page.title()
                u = page.url
                print(f"[ERROR] Login failed or timed out.")
                print(f"  Current title : '{t}'")
                print(f"  Current URL   : {u}")
                ss = OUTPUT_DIR / "login_error.png"
                await page.screenshot(path=str(ss))
                print(f"  Screenshot    : {ss}")
                await ctx.close()
                return []
        else:
            print("[OK] Session valid. Waiting 15s for conversation list to load...")
            await asyncio.sleep(15)

        # Final state
        title = await page.title()
        url   = page.url
        print(f"\n[STEP 2] Post-login: Title='{title}' | URL={url[:80]}")

        # Save fresh session cookies to .env
        all_cookies  = await ctx.cookies()
        zalo_cookies = {
            c["name"]: c["value"]
            for c in all_cookies
            if "zalo" in c.get("domain", "")
        }
        fresh_zpsid  = zalo_cookies.get("zpsid",   "")
        fresh_zpwsek = zalo_cookies.get("zpw_sek", "")
        fresh_zi     = zalo_cookies.get("__zi",    "")
        if fresh_zpsid:
            save_env_cookies(fresh_zpsid, fresh_zpwsek, fresh_zi)
            print(f"[SESSION] zpsid   = {fresh_zpsid[:50]}...")
            print(f"[SESSION] zpw_sek = {fresh_zpwsek[:50]}...")

        # DOM scraping fallback if API interception found nothing
        if not raw_convs:
            print("\n[STEP 3] API interception empty - trying DOM scrape...")
            try:
                dom_items = await page.evaluate(DOM_JS)
                if dom_items:
                    print(f"  [HIT] {len(dom_items)} items from DOM")
                    raw_convs.extend(dom_items)
                else:
                    print("  No DOM items matched.")
                    ss = OUTPUT_DIR / "screenshot.png"
                    await page.screenshot(path=str(ss))
                    print(f"  Screenshot: {ss}")
            except Exception as e:
                print(f"  [DOM ERROR] {e}")

        # Print API log
        print(f"\n[API LOG] {len(api_log)} Zalo API calls intercepted:")
        for entry in api_log:
            print(f"  {entry}")

        # Output results
        if raw_convs:
            # Deduplicate by peerId/convId
            seen, unique = set(), []
            for c in raw_convs:
                pid = (c.get("peerId") or c.get("convId") or
                       c.get("sender_name") or id(c))
                if pid not in seen:
                    seen.add(pid)
                    unique.append(c)

            normalized = [normalize(c) for c in unique]

            print(f"\n{'=' * 60}")
            print(f"  SUCCESS: {len(normalized)} CONVERSATIONS CRAWLED")
            print(f"{'=' * 60}")
            for item in normalized[:20]:
                ts  = (item["timestamp"] or "")[:19]
                nm  = str(item["sender_name"])[:25]
                msg = str(item["last_message"])[:45]
                print(f"  [{ts}] {nm:25s} | {msg}")

            raw_path  = OUTPUT_DIR / "raw_conversations.json"
            norm_path = OUTPUT_DIR / "conversations.json"
            with open(raw_path,  "w", encoding="utf-8") as f:
                json.dump(unique,      f, ensure_ascii=False, indent=2)
            with open(norm_path, "w", encoding="utf-8") as f:
                json.dump(normalized,  f, ensure_ascii=False, indent=2)
            print(f"\n[SAVED] {raw_path}")
            print(f"[SAVED] {norm_path}")
        else:
            print("\n[FAIL] No conversation data captured.")
            print(f"  Check screenshot: {OUTPUT_DIR / 'screenshot.png'}")

        if not headless:
            print("\n[INFO] Closing browser in 5 seconds...")
            await asyncio.sleep(5)

        await ctx.close()
    return raw_convs


if __name__ == "__main__":
    headless = "--headless" in sys.argv
    reset    = "--reset"    in sys.argv
    asyncio.run(crawl(headless=headless, reset=reset))

