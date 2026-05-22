from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from playwright.async_api import async_playwright, Response


class ZaloExtractorError(Exception):
    pass

class ZaloAuthError(ZaloExtractorError):
    pass

class ZaloAPIError(ZaloExtractorError):
    pass


ZALO_CHAT_URL = "https://chat.zalo.me"
ZALO_DOMAINS  = [".chat.zalo.me", "wpa.zalo.me", "chat.zalo.me"]

CONV_LIST_PATTERNS = [
    "conversation/getlist", "conv/getlist", "getlistconv",
    "getconvlist", "thread/getlist", "convlist", "getconv",
]
CONV_DATA_KEYS = {"conversations", "convList", "convs", "msgList"}


class ZaloExtractor:
    """
    Forensics extractor: injects session cookies into headless Chromium,
    loads chat.zalo.me, then tries three methods to extract conversation data:
      1. Intercept HTTP/XHR API responses
      2. Evaluate JavaScript to read Redux / window state
      3. Scrape the conversation list DOM
    """

    _UA = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    )

    # ------------------------------------------------------------------ public

    def fetch_conversations(
        self,
        zpsid: str,
        zpw_sek: str,
        zi_token: str = "",
        limit: int = 50,
        timeout: int = 45,
    ) -> List[Dict[str, Any]]:
        return asyncio.run(
            self._fetch_async(zpsid, zpw_sek, zi_token, limit, timeout)
        )

    def capture_all_urls(
        self,
        zpsid: str,
        zpw_sek: str,
        zi_token: str = "",
        timeout: int = 40,
    ) -> List[Dict[str, Any]]:
        return asyncio.run(self._debug_urls_async(zpsid, zpw_sek, zi_token, timeout))

    # ----------------------------------------------------------------- private

    @staticmethod
    def _build_cookies(zpsid: str, zpw_sek: str, zi_token: str) -> List[Dict[str, Any]]:
        base = [
            # Set for all zalo.me subdomains
            {"name": "zpsid",   "value": zpsid,   "domain": ".zalo.me",      "path": "/"},
            {"name": "zpw_sek", "value": zpw_sek, "domain": ".zalo.me",      "path": "/"},
            # Also set specifically for chat.zalo.me
            {"name": "zpsid",   "value": zpsid,   "domain": "chat.zalo.me",  "path": "/"},
            {"name": "zpw_sek", "value": zpw_sek, "domain": "chat.zalo.me",  "path": "/"},
        ]
        if zi_token:
            base += [
                {"name": "__zi", "value": zi_token, "domain": ".zalo.me",     "path": "/"},
                {"name": "__zi", "value": zi_token, "domain": "chat.zalo.me", "path": "/"},
            ]
        return base

    async def _launch(self, pw):
        return await pw.chromium.launch(
            headless=True,
            args=[
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--disable-blink-features=AutomationControlled",
                "--disable-web-security",
            ],
        )

    async def _fetch_async(
        self,
        zpsid: str,
        zpw_sek: str,
        zi_token: str,
        limit: int,
        timeout: int,
    ) -> List[Dict[str, Any]]:
        if not zpsid or not zpw_sek:
            raise ValueError("zpsid and zpw_sek are required.")

        captured: List[Dict[str, Any]] = []
        seen_urls: List[str] = []

        async with async_playwright() as pw:
            browser = await self._launch(pw)
            context = await browser.new_context(user_agent=self._UA)
            page = await context.new_page()

            # Step 1: navigate to chat.zalo.me to establish domain context
            try:
                await page.goto(ZALO_CHAT_URL, wait_until="domcontentloaded", timeout=15000)
            except Exception:
                pass

            # Step 2: inject cookies via document.cookie (works across same-origin)
            await self._inject_cookies_via_js(page, zpsid, zpw_sek, zi_token)

            # Step 3: also set via Playwright context for subdomains
            await context.add_cookies(self._build_cookies(zpsid, zpw_sek, zi_token))

            # Step 4: wire up response interceptor BEFORE reload
            async def on_response(response: Response) -> None:
                url = response.url
                if not any(d in url for d in ZALO_DOMAINS):
                    return
                seen_urls.append(f"{response.status} {url}")
                is_conv = any(p in url for p in CONV_LIST_PATTERNS)
                try:
                    body = await response.json()
                except Exception:
                    return
                if not is_conv:
                    data = body.get("data", {}) if isinstance(body, dict) else {}
                    if not any(k in data for k in CONV_DATA_KEYS):
                        return
                items = self._extract_items(body)
                if items:
                    captured.extend(items)

            page.on("response", on_response)

            # Step 5: reload so Zalo SPA reads the injected cookies
            try:
                await page.reload(wait_until="domcontentloaded", timeout=timeout * 1000)
            except Exception:
                pass

            await asyncio.sleep(10)

            # Step 6: JS state extraction fallback
            if not captured:
                captured.extend(await self._extract_from_js(page))

            # Step 7: DOM scraping fallback
            if not captured:
                captured.extend(await self._scrape_dom(page))

            page_title = await page.title()
            try:
                await page.screenshot(path="/tmp/zalo_debug.png")
            except Exception:
                pass

            await browser.close()

        if not captured:
            raise ZaloAPIError(
                f"No conversation data found (page: '{page_title}').\n"
                f"Intercepted {len(seen_urls)} Zalo API calls:\n" +
                "\n".join(seen_urls[:20]) +
                "\n\nIf page title still shows 'Đăng nhập', the session cookies are expired.\n"
                "Please refresh cookies from your browser (DevTools → Application → Cookies)."
            )

        return [self._normalize_item(i) for i in captured[:limit]]

    @staticmethod
    async def _inject_cookies_via_js(page, zpsid: str, zpw_sek: str, zi_token: str) -> None:
        """Inject cookies into browser via document.cookie — bypasses context isolation issues."""
        cookies = [
            f"zpsid={zpsid}; path=/; domain=.zalo.me",
            f"zpw_sek={zpw_sek}; path=/; domain=.zalo.me",
        ]
        if zi_token:
            cookies.append(f"__zi={zi_token}; path=/; domain=.zalo.me")

        script = "; ".join([f"document.cookie = '{c}'" for c in cookies])
        try:
            await page.evaluate(script)
        except Exception:
            pass

    async def _extract_from_js(self, page) -> List[Dict[str, Any]]:
        """Try to pull conversation data from JS window/Redux state."""
        candidates = [
            # Common React/Redux patterns
            "window.__REDUX_STATE__",
            "window.__INITIAL_STATE__",
            "window.__APP_STATE__",
            # Zalo-specific guesses
            "window.ZaloData",
            "window.convStore",
            # Try accessing React fiber root
            """(() => {
                try {
                    const roots = document.querySelectorAll('[data-reactroot], #app, #root, .app');
                    for (const el of roots) {
                        const key = Object.keys(el).find(k => k.startsWith('__reactFiber') || k.startsWith('__reactInternalInstance'));
                        if (key) {
                            const fiber = el[key];
                            let node = fiber;
                            for (let i = 0; i < 50 && node; i++) {
                                if (node.memoizedState && node.memoizedState.element) {
                                    const store = node.memoizedProps && node.memoizedProps.store;
                                    if (store) return JSON.stringify(store.getState());
                                }
                                node = node.return;
                            }
                        }
                    }
                } catch(e) {}
                return null;
            })()""",
        ]

        for expr in candidates:
            try:
                result = await page.evaluate(expr)
                if not result:
                    continue
                if isinstance(result, str):
                    try:
                        result = json.loads(result)
                    except Exception:
                        continue
                items = self._deep_find_conversations(result)
                if items:
                    return items
            except Exception:
                continue
        return []

    def _deep_find_conversations(self, obj: Any, depth: int = 0) -> List[Dict[str, Any]]:
        """Recursively search for a list that looks like conversations."""
        if depth > 6 or obj is None:
            return []
        if isinstance(obj, list) and len(obj) > 0:
            sample = obj[0]
            if isinstance(sample, dict) and any(
                k in sample for k in ("dName", "name", "sender_name", "lastMsg", "last_message", "peerId")
            ):
                return obj
        if isinstance(obj, dict):
            for key in ("conversations", "convList", "convs", "data", "items", "list"):
                val = obj.get(key)
                if val:
                    result = self._deep_find_conversations(val, depth + 1)
                    if result:
                        return result
            for val in obj.values():
                if isinstance(val, (dict, list)):
                    result = self._deep_find_conversations(val, depth + 1)
                    if result:
                        return result
        return []

    async def _scrape_dom(self, page) -> List[Dict[str, Any]]:
        """Last resort: scrape visible conversation items from DOM."""
        try:
            items = await page.evaluate("""() => {
                const results = [];
                // Try common class patterns for conversation rows
                const selectors = [
                    '[class*="conv-item"]', '[class*="conversation-item"]',
                    '[class*="ConvItem"]', '[class*="chat-item"]',
                    '[class*="thread-item"]', '[data-convid]',
                ];
                for (const sel of selectors) {
                    const els = document.querySelectorAll(sel);
                    if (els.length > 0) {
                        els.forEach(el => {
                            results.push({
                                sender_name: el.querySelector('[class*="name"]')?.innerText || el.getAttribute('data-name') || '',
                                last_message: el.querySelector('[class*="msg"], [class*="preview"]')?.innerText || '',
                                timestamp: el.querySelector('[class*="time"]')?.getAttribute('data-ts') || '',
                            });
                        });
                        break;
                    }
                }
                return results;
            }""")
            return [i for i in items if i.get("sender_name")]
        except Exception:
            return []

    async def _debug_urls_async(
        self,
        zpsid: str,
        zpw_sek: str,
        zi_token: str,
        timeout: int,
    ) -> List[Dict[str, Any]]:
        seen: List[Dict[str, Any]] = []

        async with async_playwright() as pw:
            browser = await self._launch(pw)
            context = await browser.new_context(user_agent=self._UA)
            page = await context.new_page()

            # Initial load to establish domain
            try:
                await page.goto(ZALO_CHAT_URL, wait_until="domcontentloaded", timeout=15000)
            except Exception:
                pass

            # Inject cookies then reload
            await self._inject_cookies_via_js(page, zpsid, zpw_sek, zi_token)
            await context.add_cookies(self._build_cookies(zpsid, zpw_sek, zi_token))

            async def on_resp(r: Response) -> None:
                if any(d in r.url for d in ZALO_DOMAINS):
                    seen.append({"status": r.status, "url": r.url})

            page.on("response", on_resp)

            try:
                await page.reload(wait_until="domcontentloaded", timeout=timeout * 1000)
            except Exception:
                pass

            await asyncio.sleep(8)
            title = await page.title()

            # Also capture cookie state for diagnostics
            current_cookies = await context.cookies()
            zalo_cookies = [c for c in current_cookies if "zalo" in c.get("domain", "")]

            await browser.close()

        return {
            "page_title": title,
            "total": len(seen),
            "active_zalo_cookies": [{"name": c["name"], "domain": c["domain"]} for c in zalo_cookies],
            "urls": seen,
        }

    # --------------------------------------------------------- data processing

    def _extract_items(self, payload: Any) -> List[Dict[str, Any]]:
        if isinstance(payload, list):
            return [i for i in payload if isinstance(i, dict)]
        if not isinstance(payload, dict):
            return []
        code = payload.get("error_code", payload.get("code", 0))
        if code not in (0, "0", None):
            msg = payload.get("error_message") or payload.get("error_msg") or str(code)
            if str(code) in {"-201", "-202", "2000", "401"}:
                raise ZaloAuthError(f"Session expired: {msg}")
        data = payload.get("data", {})
        for key in ("conversations", "convList", "convs", "items", "list"):
            val = data.get(key) if isinstance(data, dict) else None
            if isinstance(val, list):
                return [i for i in val if isinstance(i, dict)]
        if isinstance(data, list):
            return [i for i in data if isinstance(i, dict)]
        return []

    def _normalize_item(self, item: Dict[str, Any]) -> Dict[str, Any]:
        lm = item.get("last_msg") or item.get("lastMsg") or {}
        if isinstance(lm, str):
            lm = {}
        return {
            "sender_name": self._first_non_empty(
                item.get("sender_name"), item.get("dName"), item.get("display_name"),
                item.get("name"), lm.get("dName"), "Người dùng Zalo"
            ),
            "last_message": self._first_non_empty(
                item.get("last_message"), item.get("lastMsg"), item.get("last_msg_content"),
                lm.get("content"), lm.get("message"), ""
            ),
            "timestamp": self._to_iso8601(
                self._first_non_empty(
                    item.get("timestamp"), item.get("un_time"), item.get("update_time"),
                    item.get("lastMsgTime"), lm.get("ts"), None
                )
            ),
        }

    @staticmethod
    def _first_non_empty(*values: Any) -> Any:
        for v in values:
            if v is None:
                continue
            if isinstance(v, str) and not v.strip():
                continue
            return v
        return None

    @staticmethod
    def _to_iso8601(raw_ts: Any) -> Optional[str]:
        if raw_ts is None:
            return None
        try:
            ts = float(raw_ts)
            if ts > 1_000_000_000_000:
                ts /= 1000.0
            return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
        except (ValueError, TypeError, OverflowError):
            return None
