# -*- coding: utf-8 -*-
"""
chrome_cookie_extractor.py
Reads Zalo cookies directly from the user's real Chrome installation.
No browser automation needed — just use Chrome normally to login to Zalo,
then run this script.

Usage:
  python chrome_cookie_extractor.py
"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

# -----------------------------------------------------------------------
# Chrome cookie decryption on Windows uses DPAPI + AES-256-GCM (v10/v20)
# -----------------------------------------------------------------------
try:
    import win32crypt
    from Crypto.Cipher import AES
    CRYPTO_OK = True
except ImportError:
    CRYPTO_OK = False
    # pywin32 / pycryptodome are Windows-only — not needed inside Docker
    if __name__ == "__main__":
        print("[WARN] pywin32 / pycryptodome not available — encrypted cookies will be skipped.")


ROOT     = Path(__file__).parent
ENV_FILE = ROOT / "../.env"

CHROME_USER_DATA = Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "User Data"
COOKIE_FILE      = CHROME_USER_DATA / "Default" / "Network" / "Cookies"
LOCAL_STATE_FILE = CHROME_USER_DATA / "Local State"

ZALO_HOSTS = (".zalo.me", ".chat.zalo.me", ".id.zalo.me", "zalo.me")
TARGET_COOKIES = {"zpsid", "zpw_sek", "__zi", "zpw_enk", "app.zalo.me"}


def get_chrome_encryption_key() -> bytes | None:
    """Extract Chrome's AES key from Local State (DPAPI-encrypted)."""
    if not CRYPTO_OK:
        return None
    try:
        import base64
        state = json.loads(LOCAL_STATE_FILE.read_bytes())
        encrypted_key = base64.b64decode(state["os_crypt"]["encrypted_key"])
        # Remove "DPAPI" prefix (first 5 bytes)
        encrypted_key = encrypted_key[5:]
        key = win32crypt.CryptUnprotectData(encrypted_key, None, None, None, 0)[1]
        return key
    except Exception as e:
        print(f"[WARN] Could not get Chrome encryption key: {e}")
        return None


def decrypt_cookie_value(encrypted_value: bytes, key: bytes | None) -> str:
    """Decrypt a Chrome cookie value."""
    if not encrypted_value:
        return ""
    try:
        # v10/v20 prefix → AES-256-GCM
        if encrypted_value[:3] in (b"v10", b"v20"):
            if key is None:
                return ""
            nonce  = encrypted_value[3:15]
            cipher = AES.new(key, AES.MODE_GCM, nonce=nonce)
            return cipher.decrypt(encrypted_value[15:-16]).decode("utf-8", errors="replace")
        # Legacy DPAPI
        if CRYPTO_OK:
            return win32crypt.CryptUnprotectData(encrypted_value, None, None, None, 0)[1].decode("utf-8", errors="replace")
    except Exception:
        pass
    return ""


def _read_locked_file(path: Path) -> bytes:
    """Read a file locked by Chrome using ctypes CreateFileW with sharing flags."""
    import ctypes, ctypes.wintypes

    GENERIC_READ            = 0x80000000
    FILE_SHARE_READ         = 0x00000001
    FILE_SHARE_WRITE        = 0x00000002
    FILE_SHARE_DELETE       = 0x00000004
    OPEN_EXISTING           = 3
    FILE_ATTRIBUTE_NORMAL   = 0x80
    INVALID_HANDLE_VALUE    = ctypes.c_void_p(-1).value

    k32 = ctypes.windll.kernel32
    handle = k32.CreateFileW(
        str(path),
        GENERIC_READ,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
        None,
        OPEN_EXISTING,
        FILE_ATTRIBUTE_NORMAL,
        None,
    )
    if handle == INVALID_HANDLE_VALUE:
        err = ctypes.GetLastError()
        raise PermissionError(f"CreateFileW failed (err={err}): {path}")

    try:
        size = os.path.getsize(str(path))
        buf  = ctypes.create_string_buffer(size)
        read = ctypes.wintypes.DWORD(0)
        ok   = k32.ReadFile(handle, buf, size, ctypes.byref(read), None)
        if not ok:
            raise PermissionError(f"ReadFile failed for: {path}")
        return buf.raw[:read.value]
    finally:
        k32.CloseHandle(handle)


def extract_zalo_cookies() -> dict:
    """Read Chrome cookies DB and return Zalo cookies as a dict."""
    if not COOKIE_FILE.exists():
        print(f"[ERROR] Chrome cookie file not found: {COOKIE_FILE}")
        return {}

    # Method A: try reading with ctypes sharing flags into temp file
    tmp = None
    conn = None
    try:
        data = _read_locked_file(COOKIE_FILE)
        tmp  = tempfile.mktemp(suffix=".db")
        Path(tmp).write_bytes(data)
        conn = sqlite3.connect(tmp)
    except Exception as e:
        raise RuntimeError(
            f"Could not read Chrome Cookies DB: {e}\n"
            "Make sure Chrome is installed and you have logged into https://chat.zalo.me/"
        )

    key = get_chrome_encryption_key()
    cookies = {}

    try:
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()

        # Try both old and new schema column names
        try:
            cur.execute("""
                SELECT host_key, name, value, encrypted_value
                FROM cookies
                WHERE host_key LIKE '%.zalo.me%'
                ORDER BY last_access_utc DESC
            """)
        except sqlite3.OperationalError:
            cur.execute("""
                SELECT host_key, name, value, encrypted_value
                FROM cookies
                WHERE host_key LIKE '%.zalo.me%'
            """)

        for row in cur.fetchall():
            name = row["name"]
            if name not in TARGET_COOKIES:
                continue
            val = row["value"]
            if not val and row["encrypted_value"]:
                val = decrypt_cookie_value(bytes(row["encrypted_value"]), key)
            if val:
                # Keep the most recent (first) occurrence
                if name not in cookies:
                    cookies[name] = val

        conn.close()
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except Exception:
                pass

    return cookies


def save_to_env(cookies: dict):
    """Upsert Zalo cookies into the .env file."""
    import re
    try:
        text = ENV_FILE.read_text(encoding="utf-8")
    except FileNotFoundError:
        text = ""

    def upsert(t, key, val):
        if not val:
            return t
        pat  = rf"^{key}=.*$"
        line = f"{key}={val}"
        if re.search(pat, t, re.MULTILINE):
            return re.sub(pat, line, t, flags=re.MULTILINE)
        return t + f"\n{line}"

    text = upsert(text, "ZALO_ZPSID",    cookies.get("zpsid", ""))
    text = upsert(text, "ZALO_ZPW_SEK",  cookies.get("zpw_sek", ""))
    text = upsert(text, "ZALO_ZI_TOKEN", cookies.get("__zi", ""))

    ENV_FILE.write_text(text.strip() + "\n", encoding="utf-8")
    print(f"[SAVED] Cookies written to {ENV_FILE}")


def main():
    print("=" * 60)
    print("  Zalo Cookie Extractor — reads from your real Chrome")
    print("=" * 60)
    print()
    print("[INFO] Make sure you are logged into Zalo Web in Chrome.")
    print(f"[INFO] Reading: {COOKIE_FILE}")
    print()

    cookies = extract_zalo_cookies()

    if not cookies:
        print("[FAIL] No Zalo cookies found.")
        print()
        print("  Please:")
        print("  1. Open Chrome and go to https://chat.zalo.me/")
        print("  2. Log in with QR code on your phone")
        print("  3. Run this script again")
        sys.exit(1)

    print(f"[OK] Found {len(cookies)} Zalo cookies:")
    for k, v in cookies.items():
        print(f"  {k:15s} = {v[:40]}...")

    zpsid   = cookies.get("zpsid", "")
    zpw_sek = cookies.get("zpw_sek", "")

    if not zpsid or not zpw_sek:
        print()
        print("[WARN] zpsid or zpw_sek missing — Zalo session may not be active.")
        print("  Open https://chat.zalo.me/ in Chrome, login, then re-run.")
        sys.exit(1)

    save_to_env(cookies)

    print()
    print("[NEXT] Cookies saved. Now call the API to crawl conversations:")
    print("  POST http://127.0.0.1:8001/extract")
    print("  (no body needed — cookies are read from .env)")
    print()
    return cookies


if __name__ == "__main__":
    main()

