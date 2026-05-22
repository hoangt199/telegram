# QR Expiration Flow Diagram

## 🔄 Complete QR Login & Expiration Cycle

```
┌─────────────────────────────────────────────────────────────────────────┐
│                        ACCOUNT CREATION                                  │
└─────────────────────────────────────────────────────────────────────────┘
                                   │
                                   │ POST /accounts
                                   │
                                   ▼
                        ┌──────────────────┐
                        │  NO_SESSION      │
                        │                  │
                        │ qr_generated_at: │
                        │      null        │
                        └──────────────────┘
                                   │
                                   │ POST /login
                                   │
                                   ▼
┌─────────────────────────────────────────────────────────────────────────┐
│                        QR GENERATION PHASE                               │
│                     (Browser launches in 15-20s)                         │
└─────────────────────────────────────────────────────────────────────────┘
                                   │
                                   ▼
                        ┌──────────────────┐
                        │  QR_PENDING      │◄────────────┐
                        │                  │             │
                        │ qr_generated_at: │             │
                        │  2026-05-06T     │             │
                        │  02:03:03Z       │             │
                        └──────────────────┘             │
                                   │                     │
                ┌──────────────────┼──────────────────┐  │
                │                  │                  │  │
                │                  │                  │  │
         T=0-300s            T=300s (expired)   User scans QR
                │                  │                  │  │
                │                  │                  │  │
                ▼                  ▼                  │  │
                                                      │  │
┌─────────────────────┐  ┌─────────────────────┐    │  │
│  ACTIVE MONITORING  │  │   AUTO-EXPIRATION    │    │  │
│                     │  │                      │    │  │
│ Frontend:           │  │ Server-side:         │    │  │
│ • Countdown timer   │  │ • Checks timestamp   │    │  │
│ • QR refresh (8s)   │  │ • age > 300?         │    │  │
│ • Status poll (3s)  │  │ • Sets qr_expired    │    │  │
│                     │  │                      │    │  │
│ Client-side:        │  │ Frontend detects:    │    │  │
│ • Shows MM:SS       │  │ • qr_expired = true  │    │  │
│ • Warning at 60s    │  │ • Shows expired msg  │    │  │
│ • Detects expired   │  │ • Calls reset API    │    │  │
└─────────────────────┘  └─────────────────────┘    │  │
                                   │                 │  │
                                   │ (3s delay)      │  │
                                   ▼                 │  │
                        ┌──────────────────┐         │  │
                        │  NO_SESSION      │         │  │
                        │                  │         │  │
                        │ qr_generated_at: │         │  │
                        │      null        │         │  │
                        └──────────────────┘         │  │
                                   │                 │  │
                                   │ Auto-restart    │  │
                                   │ POST /login     │  │
                                   │                 │  │
                                   └─────────────────┘  │
                                                        │
                                                        ▼
┌─────────────────────────────────────────────────────────────────────────┐
│                         SUCCESSFUL LOGIN                                 │
└─────────────────────────────────────────────────────────────────────────┘
                                   │
                                   ▼
                        ┌──────────────────┐
                        │     ACTIVE       │
                        │                  │
                        │ qr_generated_at: │
                        │      null        │
                        │                  │
                        │ Session saved    │
                        │ (survives        │
                        │  restart)        │
                        └──────────────────┘
                                   │
                                   │ POST /jobs
                                   │
                                   ▼
                        ┌──────────────────┐
                        │  EXTRACTION      │
                        │   (Background)   │
                        └──────────────────┘
```

---

## 🔀 Manual Reset Flow

```
                        ┌──────────────────┐
                        │   ANY STATUS     │
                        │  (qr_pending,    │
                        │   active, etc)   │
                        └──────────────────┘
                                   │
                                   │ POST /reset-session
                                   │
                                   ▼
                        ┌──────────────────┐
                        │  Actions:        │
                        │  • Delete QR     │
                        │  • Clear         │
                        │    timestamp     │
                        │  • Set status    │
                        │    NO_SESSION    │
                        └──────────────────┘
                                   │
                                   ▼
                        ┌──────────────────┐
                        │  NO_SESSION      │
                        │                  │
                        │ qr_generated_at: │
                        │      null        │
                        │                  │
                        │ Ready for fresh  │
                        │ login attempt    │
                        └──────────────────┘
```

---

## ⏱️ Timeline Visualization

```
START LOGIN (T=0)
│
├─ T+0s    : POST /login called
├─ T+5s    : Browser launching...
├─ T+10s   : Opening chat.zalo.me...
├─ T+15s   : QR detected, screenshot taken
│            qr_generated_at = NOW
│            status = QR_PENDING
│
├─ T+15s   : QR.PNG saved to disk
│            Frontend countdown starts: 5:00
│
├─ T+30s   : User opens /qr page
│            Countdown shows: 4:45
│
├─ T+60s   : Countdown shows: 4:00
│            Timer color: GREEN
│
├─ T+120s  : Countdown shows: 3:00
│            Timer color: GREEN
│
├─ T+180s  : Countdown shows: 2:00
│            Timer color: YELLOW
│
├─ T+240s  : Countdown shows: 1:00
│            Timer color: RED (warning)
│
├─ T+270s  : Countdown shows: 0:30
│            Timer color: RED (warning)
│
├─ T+295s  : Countdown shows: 0:05
│            Timer color: RED (warning)
│
└─ T+300s  : EXPIRATION
             │
             ├─ Server-side:
             │  • GET /login/status detects age > 300s
             │  • qr_expired = true
             │  • status → NO_SESSION
             │  • qr_generated_at → null
             │
             └─ Client-side:
                • Countdown shows: 0:00
                • Displays "QR expired" message
                • Auto-calls POST /reset-session
                • Auto-calls POST /login (new QR)
                • Page reload after 2s
                • NEW QR with fresh 5:00 timer
```

---

## 📊 Status Transitions

```
┌─────────────┐
│ NO_SESSION  │ ◄──────────────────┐
└─────────────┘                    │
      │                            │
      │ POST /login                │
      │                            │
      ▼                            │
┌─────────────┐                    │
│ QR_PENDING  │                    │
└─────────────┘                    │
      │                            │
      ├─────────┬──────────────────┤
      │         │                  │
   Scan QR   Timeout           Manual
      │       (5 min)           Reset
      │         │                  │
      ▼         ▼                  │
┌─────────────┐ ┌─────────────┐   │
│   ACTIVE    │ │ NO_SESSION  │───┘
└─────────────┘ └─────────────┘
      │
      │ Session expires
      │ (days/weeks later)
      ▼
┌─────────────┐
│  EXPIRED    │
└─────────────┘
      │
      │ POST /login
      │
      ▼
┌─────────────┐
│ QR_PENDING  │
└─────────────┘
```

---

## 🔍 API Response Evolution

### T+0: Before Login
```json
GET /accounts/user01/login/status
{
  "status": "no_session",
  "message": "Never logged in",
  "qr_url": null
}
```

### T+15s: QR Generated
```json
GET /accounts/user01/login/status
{
  "status": "qr_pending",
  "message": "QR ready — /accounts/user01/qr",
  "qr_url": "/accounts/user01/qr",
  "qr_remaining_seconds": 285,
  "qr_expired": false
}
```

### T+180s: Mid-Countdown
```json
GET /accounts/user01/login/status
{
  "status": "qr_pending",
  "message": "QR ready — /accounts/user01/qr",
  "qr_url": "/accounts/user01/qr",
  "qr_remaining_seconds": 120,
  "qr_expired": false
}
```

### T+300s: Expired
```json
GET /accounts/user01/login/status
{
  "status": "no_session",
  "message": "QR expired. Please start login again.",
  "qr_url": null,
  "qr_remaining_seconds": 0,
  "qr_expired": true
}
```

### After QR Scan: Success
```json
GET /accounts/user01/login/status
{
  "status": "active",
  "message": "Login successful.",
  "qr_url": null
}
```

---

## 🎨 Frontend State Machine

```
┌────────────────────────────────────────────────────┐
│                   QR PAGE STATE                    │
└────────────────────────────────────────────────────┘

State 1: LOADING
├─ Display: "⏳ Đang chuẩn bị QR..."
├─ Action: Auto-refresh every 3s
└─ Transition: When qr.png exists → State 2

State 2: ACTIVE_QR
├─ Display: QR image + countdown timer
├─ Timer: MM:SS format (5:00 → 0:00)
├─ Color: 
│  • Green when > 60s
│  • Red when ≤ 60s
├─ Actions:
│  • Refresh QR image every 8s
│  • Poll status every 3s
│  • Decrement timer every 1s
└─ Transition: 
   • When timer=0:00 → State 3
   • When user scans → State 4

State 3: EXPIRED
├─ Display: "⏰ QR code đã hết hạn!"
├─ Action: Auto-reset sequence
│  1. Show expired message
│  2. Wait 3 seconds
│  3. Call POST /reset-session
│  4. Call POST /login
│  5. Reload page after 2s
└─ Transition: Page reload → State 1

State 4: SUCCESS
├─ Display: Redirect to /login/status
├─ Status: "active"
└─ Next: Ready for extraction
```

---

## 🧩 Component Interaction

```
┌──────────────┐     ┌──────────────┐     ┌──────────────┐
│   BROWSER    │     │  FASTAPI     │     │  DATA DIR    │
│  (Frontend)  │     │  (Backend)   │     │  (Storage)   │
└──────────────┘     └──────────────┘     └──────────────┘
      │                     │                     │
      │ POST /login         │                     │
      │────────────────────>│                     │
      │                     │                     │
      │                     │ Launch Playwright   │
      │                     │ ─────────────────┐  │
      │                     │                  │  │
      │                     │ Generate QR      │  │
      │                     │ <────────────────┘  │
      │                     │                     │
      │                     │ Save qr.png         │
      │                     │────────────────────>│
      │                     │                     │
      │                     │ Save qr_generated_at│
      │                     │────────────────────>│
      │                     │                     │
      │ {status: started}   │                     │
      │<────────────────────│                     │
      │                     │                     │
      │ GET /qr page        │                     │
      │────────────────────>│                     │
      │                     │                     │
      │                     │ Read qr.png         │
      │                     │<────────────────────│
      │                     │                     │
      │ HTML + JS           │                     │
      │<────────────────────│                     │
      │                     │                     │
      │ [Timer starts]      │                     │
      │                     │                     │
      │ (Every 3s)          │                     │
      │ GET /login/status   │                     │
      │────────────────────>│                     │
      │                     │                     │
      │                     │ Read qr_generated_at│
      │                     │<────────────────────│
      │                     │                     │
      │                     │ Calculate age       │
      │                     │ remaining = 300-age │
      │                     │                     │
      │ {remaining: 287s}   │                     │
      │<────────────────────│                     │
      │                     │                     │
      │ [Update countdown]  │                     │
      │                     │                     │
      │ ... (5 minutes) ... │                     │
      │                     │                     │
      │ GET /login/status   │                     │
      │────────────────────>│                     │
      │                     │                     │
      │                     │ age > 300?          │
      │                     │ YES → expired=true  │
      │                     │                     │
      │                     │ Update status       │
      │                     │────────────────────>│
      │                     │                     │
      │ {expired: true}     │                     │
      │<────────────────────│                     │
      │                     │                     │
      │ [Show expired msg]  │                     │
      │                     │                     │
      │ POST /reset-session │                     │
      │────────────────────>│                     │
      │                     │                     │
      │                     │ Delete qr.png       │
      │                     │────────────────────>│
      │                     │                     │
      │                     │ Clear timestamp     │
      │                     │────────────────────>│
      │                     │                     │
      │ {status: reset}     │                     │
      │<────────────────────│                     │
      │                     │                     │
      │ POST /login         │                     │
      │────────────────────>│                     │
      │                     │                     │
      │ [New QR cycle]      │                     │
      │                     │                     │
```

---

## 🎯 Key Timestamps

| Event | Field Updated | Value |
|-------|--------------|-------|
| Account created | `created_at` | ISO timestamp |
| QR generated | `qr_generated_at` | ISO timestamp |
| Login completed | `qr_generated_at` | null |
| QR expired | `qr_generated_at` | null |
| Reset session | `qr_generated_at` | null |
| Account updated | `updated_at` | ISO timestamp |
| Extraction done | `last_sync` | ISO timestamp |

---

## 📐 Decision Points

### Should I reset?
```
START
  │
  ├─ QR expired (> 5 min)?
  │  └─ YES → Auto-reset (no action needed)
  │  └─ NO → Continue
  │
  ├─ Want different account?
  │  └─ YES → Manual reset: POST /reset-session
  │  └─ NO → Continue
  │
  ├─ Session corrupted?
  │  └─ YES → Manual reset: POST /reset-session
  │  └─ NO → Continue
  │
  └─ Normal operation
     └─ NO → No reset needed
```

### Should I start new login?
```
START
  │
  ├─ status = "active"?
  │  └─ YES → No login needed, use session
  │  └─ NO → Continue
  │
  ├─ status = "qr_pending"?
  │  └─ YES → Wait for QR scan or expiration
  │  └─ NO → Continue
  │
  ├─ status = "no_session"?
  │  └─ YES → Call POST /login
  │  └─ NO → Continue
  │
  └─ status = "expired"?
     └─ YES → Call POST /login
```

---

**Last Updated**: May 6, 2026  
**Version**: 1.0.0

