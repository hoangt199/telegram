from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

from account_manager import AccountManager, AccountStatus, JobStatus, SessionExpiredError

app = FastAPI(
    title="Zalo Forensics API",
    version="1.0.0",
    description="""
## Zalo Forensics Extractor

### Quick Start
1. `POST /accounts` — create an account slot
2. `POST /accounts/{id}/login` — start QR login
3. `GET  /accounts/{id}/qr` — open in browser, scan QR with Zalo app
4. `GET  /accounts/{id}/login/status` — poll until status == **active**
5. `POST /accounts/{id}/jobs` — start background extraction
6. `GET  /accounts/{id}/jobs/{job_id}` — poll until status == **done**
7. `GET  /accounts/{id}/conversations` — get latest conversations

All data saved to **./data/{account_id}/** on the host machine.
""",
)

acct_mgr = AccountManager()


# ===========================================================================
# Health
# ===========================================================================

@app.get("/health", tags=["System"])
def health():
    return {"status": "ok", "version": "1.0.0"}


# ===========================================================================
# Account management
# ===========================================================================

class CreateAccountRequest(BaseModel):
    name:       str = Field(..., description="Human-readable name, e.g. 'nguyen_van_a'")
    account_id: str = Field(default="", description="Custom ID (slug). Uses name if empty.")


@app.post("/accounts", tags=["Accounts"], summary="Create a new account slot")
def create_account(body: CreateAccountRequest):
    """
    Register a new account. Creates an isolated folder under /data/{account_id}/.
    No login happens yet — call POST /accounts/{id}/login next.
    """
    acc = acct_mgr.create_account(name=body.name, account_id=body.account_id)
    return acc


@app.get("/accounts", tags=["Accounts"], summary="List all accounts")
def list_accounts():
    return {"accounts": acct_mgr.list_accounts()}


@app.get("/accounts/{account_id}", tags=["Accounts"], summary="Get account info")
def get_account(account_id: str):
    acc = acct_mgr.get_account(account_id)
    if not acc:
        raise HTTPException(404, f"Account '{account_id}' not found.")
    return acc


@app.delete("/accounts/{account_id}", tags=["Accounts"], summary="Delete account record")
def delete_account(account_id: str):
    if not acct_mgr.delete_account(account_id):
        raise HTTPException(404, f"Account '{account_id}' not found.")
    return {"deleted": True, "account_id": account_id}


# ===========================================================================
# Login / Session
# ===========================================================================

@app.post("/accounts/{account_id}/login", tags=["Login"], summary="Start QR login for account")
def start_login(account_id: str):
    """
    Opens a headless Chromium with the account's persistent session profile.

    - If a **saved session** exists → reuses it (no QR needed)
    - If **no session or expired** → saves QR screenshot for phone scan

    After calling this:
    1. Open **GET /accounts/{id}/qr** in your browser
    2. Scan the QR with Zalo app
    3. Poll **GET /accounts/{id}/login/status** until status == `active`
    """
    acc = acct_mgr.get_account(account_id)
    if not acc:
        raise HTTPException(404, f"Account '{account_id}' not found.")
    try:
        result = acct_mgr.start_login(account_id)
        result["qr_url"] = f"/accounts/{account_id}/qr"
        return result
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/accounts/{account_id}/login/status", tags=["Login"], summary="Poll login progress")
def login_status(account_id: str):
    """
    | status      | meaning |
    |-------------|---------|
    | `no_session`| Never logged in |
    | `qr_pending`| QR shown — waiting for phone scan |
    | `active`    | Session valid, ready to extract |
    | `expired`   | Session expired — login again |

    Returns `qr_remaining_seconds` (0-300) when QR is active.
    """
    try:
        return acct_mgr.get_login_status(account_id)
    except ValueError as e:
        raise HTTPException(404, str(e))


@app.post("/accounts/{account_id}/reset-session", tags=["Login"], summary="Reset session (force new QR)")
def reset_session(account_id: str):
    """
    Force reset session to allow fresh QR login.
    Useful when:
    - QR expired (after 5 minutes)
    - Want to login with different account
    - Session corrupted
    """
    try:
        return acct_mgr.reset_session(account_id)
    except ValueError as e:
        raise HTTPException(404, str(e))


@app.post("/accounts/{account_id}/quick-qr", tags=["Login"], summary="Quick QR generation (fast)")
def quick_qr(account_id: str):
    """
    Fast QR generation without waiting for full login.
    - Max 20 seconds to generate QR
    - Useful when QR expired and need fresh one quickly
    - Returns immediately with QR URL
    """
    try:
        return acct_mgr.quick_regenerate_qr(account_id)
    except ValueError as e:
        raise HTTPException(404, str(e))


@app.get("/accounts/{account_id}/qr", tags=["Login"], summary="View QR code in browser")
def view_qr(account_id: str):
    """Open this URL in your browser to see the QR code. Shows countdown timer (5 minutes)."""
    acc = acct_mgr.get_account(account_id)
    if not acc:
        raise HTTPException(404, f"Account '{account_id}' not found.")

    qr_path = acct_mgr.get_qr_path(account_id)
    status  = acc.get("status", "")
    login_msg = acc.get("login_msg", "")

    # Check if QR expired or no session
    if status == AccountStatus.NO_SESSION:
        html = f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<title>QR Expired — {account_id}</title>
<style>body{{font-family:sans-serif;text-align:center;padding:40px;background:#f0f4f8}}
.card{{background:#fff;border-radius:12px;padding:24px;max-width:480px;margin:20px auto;box-shadow:0 2px 12px rgba(0,0,0,.1)}}
.expired{{color:#ff4444;font-size:18px;font-weight:bold}}
.btn{{display:inline-block;margin-top:16px;padding:12px 24px;background:#0068ff;color:#fff;text-decoration:none;border-radius:8px;font-weight:bold;cursor:pointer;border:none}}
.btn:hover{{background:#0052cc}}</style>
</head><body>
<h2>⏰ QR Code đã hết hạn</h2>
<div class="card">
<p class="expired">QR code đã hết hạn sau 5 phút</p>
<p>Vui lòng bắt đầu login lại để tạo QR mới</p>
<button class="btn" onclick="resetSession()">🔄 Tạo QR Mới</button>
<p style="font-size:13px;color:#666;margin-top:16px">
Status: <strong>{status}</strong><br>
<a href="/accounts/{account_id}/login/status" target="_blank">Check status</a>
</p>
</div>
<script>
async function resetSession() {{
  try {{
    const btn = document.querySelector('.btn');
    btn.textContent = '⏳ Đang reset...';
    btn.disabled = true;
    await fetch('/accounts/{account_id}/reset-session', {{method: 'POST'}});
    await fetch('/accounts/{account_id}/login', {{method: 'POST'}});
    setTimeout(() => window.location.reload(), 2000);
  }} catch(e) {{
    alert('Error: ' + e);
  }}
}}
</script>
</body></html>"""
        return HTMLResponse(html)

    # If QR_PENDING and file not ready, show loading page with polling
    if not qr_path.exists() and status == AccountStatus.QR_PENDING:
        html = f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<title>QR — {account_id}</title>
<style>
body{{font-family:sans-serif;text-align:center;padding:40px;background:#f0f4f8}}
.card{{background:#fff;border-radius:12px;padding:24px;max-width:480px;margin:20px auto;box-shadow:0 2px 12px rgba(0,0,0,.1)}}
.spinner{{display:inline-block;width:40px;height:40px;border:4px solid #f3f3f3;border-top:4px solid #0068ff;border-radius:50%;animation:spin 1s linear infinite}}
@keyframes spin{{0%{{transform:rotate(0deg)}}100%{{transform:rotate(360deg)}}}}
.msg{{font-size:14px;color:#666;margin-top:10px}}
</style>
</head><body>
<h2>⏳ Đang chuẩn bị QR...</h2>
<div class="card">
<div class="spinner"></div>
<div class="msg" id="status">{login_msg or "Initializing..."}</div>
<p style="font-size:12px;color:#999;margin-top:20px">
<a href="/accounts/{account_id}/login/status" target="_blank">📊 Check detailed status</a>
</p>
</div>
<script>
// Poll for QR file creation every 2 seconds
const pollInterval = setInterval(async () => {{
  try {{
    // Try to load the QR image to see if it's ready
    const img = new Image();
    img.onload = () => {{
      clearInterval(pollInterval);
      window.location.reload();
    }};
    img.onerror = () => {{}};
    img.src = '/accounts/{account_id}/qr-image?t=' + Date.now();
    
    // Also update status message
    const res = await fetch('/accounts/{account_id}/login/status');
    const data = await res.json();
    document.getElementById('status').textContent = data.message || 'Processing...';
  }} catch(e) {{
    console.error('Poll error:', e);
  }}
}}, 2000);

// Timeout after 30 seconds
setTimeout(() => {{
  clearInterval(pollInterval);
  document.querySelector('.msg').innerHTML = '<strong style="color:#f00">⚠️ QR generation timeout</strong><br><a href="">Reload</a>';
}}, 30000);
</script>
</body></html>"""
        return HTMLResponse(html)

    # Fallback for other statuses
    if not qr_path.exists():
        html = f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<meta http-equiv="refresh" content="3"><title>QR — {account_id}</title>
<style>body{{font-family:sans-serif;text-align:center;padding:40px;background:#f0f4f8}}
.card{{background:#fff;border-radius:12px;padding:24px;max-width:480px;margin:20px auto;box-shadow:0 2px 12px rgba(0,0,0,.1)}}</style>
</head><body>
<h2>⏳ Đang chuẩn bị QR...</h2>
<div class="card"><p>Status: <strong>{status}</strong></p>
<p>Message: {login_msg}</p>
<p>Trang tự reload sau 3 giây. <a href="">Reload ngay</a></p></div></body></html>"""
        return HTMLResponse(html)

    html = f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<title>QR — {account_id}</title>
<style>
body{{font-family:sans-serif;text-align:center;padding:20px;background:#f0f4f8}}
h2{{color:#0068ff}}
img{{max-width:440px;border-radius:12px;box-shadow:0 4px 20px rgba(0,0,0,.2);margin:16px 0}}
.card{{background:#fff;border-radius:12px;padding:20px;max-width:480px;margin:16px auto;text-align:left;box-shadow:0 2px 12px rgba(0,0,0,.1)}}
.step{{margin:10px 0;font-size:15px}}
.tag{{background:#0068ff;color:#fff;border-radius:20px;padding:2px 10px;font-size:12px}}
.timer{{font-size:24px;font-weight:bold;color:#ff6600;margin:12px 0}}
.timer.warning{{color:#ff4444}}
.expired-box{{background:#ffeeee;border:2px solid #ff4444;border-radius:8px;padding:16px;margin:12px 0;display:none}}
</style></head><body>
<h2>📱 Quét mã QR để đăng nhập Zalo</h2>
<span class="tag">Account: {account_id}</span><br>
<div id="timer-box" class="timer">⏱️ <span id="timer">5:00</span></div>
<img src="/accounts/{account_id}/qr-image?t=0" alt="QR" id="qr">
<div id="expired-msg" class="expired-box">
  <strong>⏰ QR code đã hết hạn!</strong><br>
  Đang tự động tạo QR mới...
</div>
<div class="card">
  <div class="step">1️⃣ Mở <strong>Zalo</strong> trên điện thoại</div>
  <div class="step">2️⃣ Bấm biểu tượng <strong>quét QR</strong> (góc trên phải)</div>
  <div class="step">3️⃣ Quét mã QR trên màn hình này</div>
  <div class="step">4️⃣ Xác nhận đăng nhập trên điện thoại</div>
  <hr style="margin:12px 0">
  <div style="font-size:13px;color:#666">
    Ảnh tự cập nhật mỗi 8 giây.<br>
    Status: <a href="/accounts/{account_id}/login/status" target="_blank">
      /accounts/{account_id}/login/status</a>
  </div>
</div>
<script>
let qrRemaining = 300; // 5 minutes
let expired = false;

// Update QR image
const updateQR = () => {{
  if (!expired) {{
    document.getElementById('qr').src='/accounts/{account_id}/qr-image?t='+Date.now();
  }}
}};
setInterval(updateQR, 8000);

// Check status and update timer
const checkStatus = async () => {{
  try {{
    const res = await fetch('/accounts/{account_id}/login/status');
    const data = await res.json();
    
    if (data.qr_remaining_seconds !== undefined) {{
      qrRemaining = data.qr_remaining_seconds;
    }}
    
    if (data.status === 'active') {{
      window.location.href = '/accounts/{account_id}/login/status';
    }} else if (data.status === 'no_session' || data.qr_expired) {{
      expired = true;
      document.getElementById('expired-msg').style.display = 'block';
      document.getElementById('qr').style.opacity = '0.3';
      document.getElementById('timer-box').style.display = 'none';
      
      // Auto reset and reload after 3 seconds
      setTimeout(async () => {{
        await fetch('/accounts/{account_id}/reset-session', {{method: 'POST'}});
        await fetch('/accounts/{account_id}/login', {{method: 'POST'}});
        setTimeout(() => window.location.reload(), 2000);
      }}, 3000);
    }}
  }} catch(e) {{
    console.error('Status check failed:', e);
  }}
}};

// Update countdown timer
setInterval(() => {{
  if (qrRemaining > 0) {{
    qrRemaining--;
    const min = Math.floor(qrRemaining / 60);
    const sec = qrRemaining % 60;
    const timerEl = document.getElementById('timer');
    timerEl.textContent = min + ':' + (sec < 10 ? '0' : '') + sec;
    
    const timerBox = document.getElementById('timer-box');
    if (qrRemaining <= 60) {{
      timerBox.className = 'timer warning';
    }}
    
    if (qrRemaining === 0) {{
      checkStatus();
    }}
  }}
}}, 1000);

// Poll status every 3 seconds
setInterval(checkStatus, 3000);
checkStatus(); // Initial check
</script>
</body></html>"""
    return HTMLResponse(html)


@app.get("/accounts/{account_id}/qr-image", tags=["Login"], summary="Raw QR PNG")
def qr_image(account_id: str):
    qr_path = acct_mgr.get_qr_path(account_id)
    if not qr_path.exists():
        raise HTTPException(404, "QR not ready. Call POST /accounts/{id}/login first.")
    return FileResponse(str(qr_path), media_type="image/png")


# ===========================================================================
# Jobs
# ===========================================================================

class CreateJobRequest(BaseModel):
    scroll_rounds: int = Field(
        default=60, ge=5, le=300,
        description="Scroll rounds (each ~1.8s). More = more conversations captured.",
    )


@app.post("/accounts/{account_id}/jobs", tags=["Jobs"], summary="Start extraction job")
def create_job(account_id: str, body: CreateJobRequest = CreateJobRequest()):
    """
    Start a background extraction job:
    1. Uses the account's saved Chrome session (no QR needed)
    2. Loads chat.zalo.me and scrolls through conversation list
    3. Intercepts all Zalo API responses to capture every conversation
    4. Saves to **/data/{account_id}/conversations.json** (visible on host)

    Returns **401** if session is expired → call POST /accounts/{id}/login first.
    """
    acc = acct_mgr.get_account(account_id)
    if not acc:
        raise HTTPException(404, f"Account '{account_id}' not found.")
    try:
        job_id = acct_mgr.create_job(account_id, scroll_rounds=body.scroll_rounds)
    except SessionExpiredError as e:
        raise HTTPException(401, f"{e} → Call POST /accounts/{account_id}/login to refresh session.")
    except ValueError as e:
        raise HTTPException(400, str(e))

    job = acct_mgr.get_job(account_id, job_id)
    return {
        "job_id":      job_id,
        "account_id":  account_id,
        "status":      job["status"],
        "output_file": job["output_file"],
        "message":     f"Job started. Poll GET /accounts/{account_id}/jobs/{job_id}",
    }


@app.get("/accounts/{account_id}/jobs", tags=["Jobs"], summary="List jobs for account")
def list_jobs(account_id: str):
    acc = acct_mgr.get_account(account_id)
    if not acc:
        raise HTTPException(404, f"Account '{account_id}' not found.")
    return {"jobs": acct_mgr.list_jobs(account_id), "account_id": account_id}


@app.get("/accounts/{account_id}/jobs/{job_id}", tags=["Jobs"], summary="Poll job status")
def get_job(account_id: str, job_id: str):
    """
    | status  | meaning |
    |---------|---------|
    | queued  | Waiting |
    | running | Extracting — watch `progress` and `total` fields |
    | done    | Finished — see `output_file` |
    | failed  | Error — see `error` field |
    """
    job = acct_mgr.get_job(account_id, job_id)
    if not job:
        raise HTTPException(404, f"Job '{job_id}' not found.")
    return job


@app.get("/accounts/{account_id}/jobs/{job_id}/result", tags=["Jobs"], summary="Download result")
def get_result(account_id: str, job_id: str):
    """Returns the full conversation list from a completed job."""
    from pathlib import Path as _P
    job = acct_mgr.get_job(account_id, job_id)
    if not job:
        raise HTTPException(404, f"Job '{job_id}' not found.")
    if job["status"] != JobStatus.DONE:
        raise HTTPException(409, f"Job status is '{job['status']}' — not done yet.")
    out = _P(job["output_file"])
    if not out.exists():
        raise HTTPException(404, "Output file missing on disk.")
    convs = json.loads(out.read_text(encoding="utf-8"))
    return {"account_id": account_id, "job_id": job_id,
            "extracted_at": job["updated_at"], "total": len(convs), "conversations": convs}


@app.get("/jobs", tags=["Jobs"], summary="List ALL jobs across all accounts")
def list_all_jobs():
    return {"jobs": acct_mgr.list_all_jobs()}


# ===========================================================================
# Data access
# ===========================================================================

@app.get("/accounts/{account_id}/conversations", tags=["Data"],
         summary="Get latest saved conversations")
def get_conversations(account_id: str):
    """
    Returns the latest conversations from /data/{account_id}/conversations.json.
    This file is also accessible directly on the host at **./data/{account_id}/conversations.json**.
    """
    from pathlib import Path as _P
    from account_manager import DATA_ROOT as _DR
    f = _DR / account_id / "conversations.json"
    if not f.exists():
        raise HTTPException(404, "No conversations yet. Create a job first.")
    convs = json.loads(f.read_text(encoding="utf-8"))
    meta_f = _DR / account_id / "meta.json"
    meta = json.loads(meta_f.read_text(encoding="utf-8")) if meta_f.exists() else {}
    return {"account_id": account_id, "extracted_at": meta.get("extracted_at"),
            "total": len(convs), "conversations": convs}

