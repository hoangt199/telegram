# Zalo Forensics — Multi-Account Extraction

Persistent session management + background extraction cho nhiều tài khoản Zalo.

## 📁 Architecture

```
./data/                          ← Volume mount (Windows host có thể đọc trực tiếp)
├── _accounts.json               ← Registry tất cả accounts
└── {account_id}/                ← Mỗi account 1 folder riêng
    ├── session/                 ← Chrome persistent profile (survive restart)
    ├── qr.png                   ← QR code screenshot (tự update mỗi 10s)
    ├── conversations.json       ← Kết quả extraction
    ├── meta.json                ← Stats
    ├── last_screenshot.png      ← Debug screenshot
    └── _jobs.json               ← Job history
```

---

## 🚀 Quick Start

### 1. Start stack
```powershell
cd "D:\ProjectCode\R&D\z-forensic"
docker compose up -d --build
```

### 2. Tạo account
```powershell
Invoke-WebRequest "http://localhost:8000/accounts" -Method Post `
  -ContentType "application/json" `
  -Body '{"name":"nguyen_van_a","account_id":"user01"}' -UseBasicParsing
```

### 3. Login (QR code)
```powershell
# Start login
Invoke-WebRequest "http://localhost:8000/accounts/user01/login" -Method Post -UseBasicParsing

# Mở trang QR trong browser
Start-Process "http://localhost:8000/accounts/user01/qr"

# Poll cho đến khi active
do {
    Start-Sleep 5
    $s = Invoke-WebRequest "http://localhost:8000/accounts/user01/login/status" -UseBasicParsing | ConvertFrom-Json
    Write-Host "Status: $($s.status) | $($s.message)"
} while ($s.status -eq "qr_pending")
```

### 4. Extract conversations (background job)
```powershell
# Tạo job
$r = Invoke-WebRequest "http://localhost:8000/accounts/user01/jobs" -Method Post `
     -ContentType "application/json" -Body '{"scroll_rounds":80}' -UseBasicParsing | ConvertFrom-Json
$JOB_ID = $r.job_id
Write-Host "Job ID: $JOB_ID"

# Poll tiến độ
do {
    Start-Sleep 8
    $j = Invoke-WebRequest "http://localhost:8000/accounts/user01/jobs/$JOB_ID" -UseBasicParsing | ConvertFrom-Json
    Write-Host "[$($j.status)] total=$($j.total) | $($j.progress)"
} while ($j.status -in @("queued","running"))

# Xem kết quả trên host (không cần API)
Get-Content "D:\ProjectCode\R&D\z-forensic\data\user01\conversations.json" -Raw | ConvertFrom-Json
```

---

## 🐛 **QUAN TRỌNG: Fix 0 Conversations**

Job chạy xong nhưng `conversations.json` rỗng? → **Zalo API keys thay đổi**.

### Cách debug nhanh:

#### 1. Xem Zalo API thực tế (Chrome DevTools)
```
1. Mở Chrome → https://chat.zalo.me/ → đăng nhập
2. F12 → tab Network → filter "Fetch/XHR"
3. Reload trang → tìm request chứa "conversation" hoặc "convList"
4. Click request → tab Response → xem JSON structure
```

**Ví dụ response:**
```json
{
  "error_code": 0,
  "error_message": "Success",
  "data": {
    "convList": [
      {
        "convId": "123456",
        "dName": "Nguyễn Văn A",
        "lastMsg": {...},
        "un_time": 1714905600000
      }
    ]
  }
}
```

#### 2. Update `_deep_find()` trong `account_manager.py`

Mở `D:\ProjectCode\R&D\z-forensic\backend\account_manager.py`:

```python
# Line ~121
def _deep_find(obj, depth=0):
    # UPDATE keys này theo thực tế từ DevTools:
    KEYS = {"peerId","convId","dName","lastMsg","un_time"}  # ← ĐỔI thành keys thực tế
    
    # ...existing code...
    
    if isinstance(obj, dict):
        # UPDATE nested path nếu Zalo wrap trong "result" hoặc "payload":
        for k in ("convList","conversations","convs","data","items","list"):
            # ← THÊM keys wrap nếu có (ví dụ: "result", "payload")
```

#### 3. Rebuild
```powershell
docker compose build backend
docker compose up -d --force-recreate backend
```

#### 4. Chạy lại job
```powershell
Invoke-WebRequest "http://localhost:8000/accounts/user01/jobs" -Method Post `
  -ContentType "application/json" -Body '{"scroll_rounds":80}' -UseBasicParsing
```

---

## 📊 API Endpoints

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/health` | GET | Health check |
| `/accounts` | POST | Tạo account mới |
| `/accounts` | GET | List tất cả accounts |
| `/accounts/{id}` | GET | Xem info account |
| `/accounts/{id}/login` | POST | Bắt đầu login (QR) |
| `/accounts/{id}/login/status` | GET | Poll login status + QR expiration |
| `/accounts/{id}/reset-session` | POST | **Reset session (force QR mới)** |
| `/accounts/{id}/qr` | GET | Xem QR code trong browser (auto-refresh) |
| `/accounts/{id}/jobs` | POST | Tạo extraction job |
| `/accounts/{id}/jobs` | GET | List jobs của account |
| `/accounts/{id}/jobs/{job_id}` | GET | Poll job progress |
| `/accounts/{id}/conversations` | GET | Lấy conversations mới nhất |
| `/jobs` | GET | List tất cả jobs (all accounts) |

Full API docs: **http://localhost:8000/docs**

---

## 🔧 Session Management

### Session expired?
```powershell
# Login lại → quét QR mới
Invoke-WebRequest "http://localhost:8000/accounts/user01/login" -Method Post -UseBasicParsing
Start-Process "http://localhost:8000/accounts/user01/qr"
```

### QR code expired? (Auto-handled)
QR codes **tự động hết hạn sau 5 phút**. Khi hết hạn:

1. **Tự động phát hiện**: Hệ thống check expiration khi poll status
2. **Auto-reset**: Trang QR tự động reset session và reload QR mới sau 3s
3. **Manual reset**: Hoặc gọi API reset:

```powershell
# Force reset session (xóa QR cũ + status về NO_SESSION)
Invoke-WebRequest "http://localhost:8000/accounts/user01/reset-session" -Method Post -UseBasicParsing

# Tạo QR mới
Invoke-WebRequest "http://localhost:8000/accounts/user01/login" -Method Post -UseBasicParsing
Start-Process "http://localhost:8000/accounts/user01/qr"
```

Session được lưu trong `./data/user01/session/` → survive qua container restart.

---

## ⏱️ QR Code Expiration Flow

**Automatic handling** — no manual intervention needed!

### Timeline:
- **T+0**: QR code generated, `qr_generated_at` timestamp saved
- **T+0 to T+5min**: QR valid, countdown timer shows remaining time
- **T+5min**: QR expires automatically
  - Status changes: `qr_pending` → `no_session`
  - Frontend detects expiration via `/login/status` polling
  - **Auto-action**: Reset session + regenerate QR + reload page (3s delay)

### Detection Methods:
1. **Server-side**: `/login/status` checks `qr_generated_at` timestamp
   - Returns `qr_remaining_seconds` (300→0)
   - Returns `qr_expired: true` when > 5 minutes
2. **Client-side**: JavaScript countdown timer + status polling
   - Visual warning when < 60 seconds
   - Auto-triggers reset when expired

### Manual Reset API:
```powershell
# When you want to force a new QR (e.g., wrong account, corrupted session)
Invoke-WebRequest "http://localhost:8000/accounts/user01/reset-session" -Method Post -UseBasicParsing
```

**Note**: Saved sessions (already logged in) don't need QR → bypass expiration entirely.

---

## 🏗️ Tech Stack

- **Backend**: FastAPI + Playwright (persistent Chrome profiles)
- **Session**: Chrome `user_data_dir` (cookies + localStorage survive restarts)
- **Extraction**: 4 parallel strategies:
  1. HTTP API response interception
  2. WebSocket frame capture
  3. JS Redux store extraction (React fiber walk)
  4. Direct fetch() pagination (calls Zalo API từ page context)

- **Storage**: Volume mount `./data` → host có thể đọc trực tiếp
- **Multi-account**: Mỗi account 1 folder + session riêng biệt

---

## 📝 Troubleshooting

| Vấn đề | Fix |
|--------|-----|
| 0 conversations | Inspect Zalo API với DevTools → update `_deep_find()` keys |
| Job status `failed` — "Session expired" | Gọi lại `POST /accounts/{id}/login` |
| **QR hết hạn (5 phút)** | **✅ Tự động reset + gen QR mới sau 3s**<br>Hoặc manual: `POST /accounts/{id}/reset-session` |
| QR không load | Đợi 15-20s, refresh `/accounts/{id}/qr` |
| Container crash | `docker compose logs backend` |
| Port 8000 chiếm | `docker compose down; docker compose up -d` |

---

## 📚 Docs

- **Swagger UI**: http://localhost:8000/docs
- **ReDoc**: http://localhost:8000/redoc
- **Logs**: `docker logs zalo-backend -f`
- **Data trên host**: `D:\ProjectCode\R&D\z-forensic\data\`

