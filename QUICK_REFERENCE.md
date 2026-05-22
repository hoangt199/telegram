# QR Expiration & Reset Session - Quick Reference

## 🔗 New Endpoint

### POST /accounts/{account_id}/reset-session

**Purpose**: Force reset session to allow fresh QR login

**Use Cases**:
- QR code expired (after 5 minutes)
- Want to login with different Zalo account
- Session corrupted or stuck
- Manual cleanup before new login attempt

**Request**:
```powershell
Invoke-WebRequest "http://localhost:8000/accounts/user01/reset-session" `
  -Method Post -UseBasicParsing
```

**Response**:
```json
{
  "account_id": "user01",
  "status": "reset",
  "message": "Session reset successfully."
}
```

**Side Effects**:
- Deletes `data/{account_id}/qr.png`
- Sets account status to `no_session`
- Clears `qr_generated_at` timestamp
- Sets login_msg to "Session reset. Ready for new login."

---

## 📊 Enhanced Status Response

### GET /accounts/{account_id}/login/status

**New Fields**:
- `qr_remaining_seconds`: Integer (0-300) - seconds until QR expires
- `qr_expired`: Boolean - true if QR is older than 5 minutes

**Example Response (QR Active)**:
```json
{
  "account_id": "user01",
  "status": "qr_pending",
  "message": "QR ready — /accounts/user01/qr",
  "qr_url": "/accounts/user01/qr",
  "qr_remaining_seconds": 287,
  "qr_expired": false
}
```

**Example Response (QR Expired)**:
```json
{
  "account_id": "user01",
  "status": "no_session",
  "message": "QR expired. Please start login again.",
  "qr_url": null,
  "qr_remaining_seconds": 0,
  "qr_expired": true
}
```

---

## 🎬 Usage Workflows

### Workflow 1: First Time Login
```powershell
# 1. Create account
Invoke-WebRequest "http://localhost:8000/accounts" -Method Post `
  -ContentType "application/json" `
  -Body '{"name":"my_account","account_id":"acc01"}' -UseBasicParsing

# 2. Start login (generates QR)
Invoke-WebRequest "http://localhost:8000/accounts/acc01/login" -Method Post -UseBasicParsing

# 3. Open QR page (countdown timer shows 5:00)
Start-Process "http://localhost:8000/accounts/acc01/qr"

# 4. Poll status
do {
    Start-Sleep 3
    $s = Invoke-WebRequest "http://localhost:8000/accounts/acc01/login/status" -UseBasicParsing | ConvertFrom-Json
    Write-Host "Status: $($s.status) | Remaining: $($s.qr_remaining_seconds)s"
} while ($s.status -eq "qr_pending" -and -not $s.qr_expired)
```

### Workflow 2: QR Expired (Auto-Handled)
```
1. User opens /accounts/acc01/qr in browser
2. Countdown timer reaches 0:00
3. Page automatically:
   - Shows "QR expired" message
   - Calls POST /reset-session
   - Calls POST /login (generates new QR)
   - Reloads page after 2 seconds
4. New QR displayed with fresh 5:00 timer
```

### Workflow 3: Manual Reset (Corrupted Session)
```powershell
# 1. Reset session
Invoke-WebRequest "http://localhost:8000/accounts/acc01/reset-session" -Method Post -UseBasicParsing

# 2. Verify status changed
Invoke-WebRequest "http://localhost:8000/accounts/acc01" -UseBasicParsing | ConvertFrom-Json
# Expected: status = "no_session", qr_generated_at = null

# 3. Start fresh login
Invoke-WebRequest "http://localhost:8000/accounts/acc01/login" -Method Post -UseBasicParsing
Start-Process "http://localhost:8000/accounts/acc01/qr"
```

### Workflow 4: Monitor QR Countdown
```powershell
# Real-time monitoring (updates every 5 seconds)
$acc = "user01"
Write-Host "Monitoring QR expiration for $acc..." -ForegroundColor Cyan

while ($true) {
    try {
        $s = Invoke-WebRequest "http://localhost:8000/accounts/$acc/login/status" -UseBasicParsing | ConvertFrom-Json
        
        if ($s.status -ne "qr_pending") {
            Write-Host "✓ Status changed to: $($s.status)" -ForegroundColor Green
            break
        }
        
        $remaining = $s.qr_remaining_seconds
        $min = [Math]::Floor($remaining / 60)
        $sec = $remaining % 60
        
        $color = if ($remaining -le 60) { "Red" } elseif ($remaining -le 120) { "Yellow" } else { "Green" }
        Write-Host "⏱️  $($min):$($sec.ToString('00')) remaining | Expired: $($s.qr_expired)" -ForegroundColor $color
        
        if ($s.qr_expired) {
            Write-Host "⏰ QR EXPIRED - Auto-reset triggered" -ForegroundColor Red
            break
        }
        
        Start-Sleep 5
    } catch {
        Write-Host "Error: $($_.Exception.Message)" -ForegroundColor Red
        break
    }
}
```

---

## 🧪 Testing Commands

### Test 1: Reset Functionality
```powershell
# Reset account
$response = Invoke-WebRequest "http://localhost:8000/accounts/qr_test/reset-session" -Method Post -UseBasicParsing | ConvertFrom-Json
Write-Host "Reset result: $($response.status) - $($response.message)"

# Verify account status
$account = Invoke-WebRequest "http://localhost:8000/accounts/qr_test" -UseBasicParsing | ConvertFrom-Json
Write-Host "Account status: $($account.status)"
Write-Host "QR timestamp: $($account.qr_generated_at)"
# Expected: status = no_session, qr_generated_at = null
```

### Test 2: QR Generation
```powershell
# Start login
Invoke-WebRequest "http://localhost:8000/accounts/qr_test/login" -Method Post -UseBasicParsing

# Wait for QR generation
Start-Sleep 15

# Check status
$status = Invoke-WebRequest "http://localhost:8000/accounts/qr_test/login/status" -UseBasicParsing | ConvertFrom-Json
Write-Host "Status: $($status.status)"
Write-Host "Remaining: $($status.qr_remaining_seconds) seconds"
Write-Host "Expired: $($status.qr_expired)"
# Expected: status = qr_pending, remaining ≈ 285-295, expired = false
```

### Test 3: Wait for Expiration (5 min)
```powershell
# Generate QR
Invoke-WebRequest "http://localhost:8000/accounts/qr_test/reset-session" -Method Post -UseBasicParsing
Invoke-WebRequest "http://localhost:8000/accounts/qr_test/login" -Method Post -UseBasicParsing

# Poll until expired
do {
    Start-Sleep 30
    $s = Invoke-WebRequest "http://localhost:8000/accounts/qr_test/login/status" -UseBasicParsing | ConvertFrom-Json
    Write-Host "$(Get-Date -Format 'HH:mm:ss') | Remaining: $($s.qr_remaining_seconds)s | Expired: $($s.qr_expired)"
} while (-not $s.qr_expired)

Write-Host "QR EXPIRED! Auto-reset triggered." -ForegroundColor Red

# Verify auto-reset
$acc = Invoke-WebRequest "http://localhost:8000/accounts/qr_test" -UseBasicParsing | ConvertFrom-Json
Write-Host "New status: $($acc.status)"
# Expected: status = no_session
```

---

## 📋 Account Status Fields

### Standard Fields
| Field | Type | Description |
|-------|------|-------------|
| `account_id` | string | Unique account identifier |
| `name` | string | Human-readable name |
| `status` | enum | `no_session`, `qr_pending`, `active`, `expired` |
| `login_msg` | string | Latest login message |
| `created_at` | timestamp | Account creation time |
| `updated_at` | timestamp | Last update time |
| `last_sync` | timestamp | Last successful extraction |
| `total_conversations` | integer | Number of conversations extracted |

### ✨ New Field
| Field | Type | Description |
|-------|------|-------------|
| **`qr_generated_at`** | timestamp | When QR code was generated (null if no QR) |

---

## 🎨 Frontend Features

### Countdown Timer
- Displays `MM:SS` format (5:00 → 0:00)
- Updates every second
- Color changes:
  - Green: > 60 seconds
  - Red: ≤ 60 seconds (warning state)

### Auto-Refresh
- QR image refreshes every 8 seconds
- Status polled every 3 seconds
- Detects expiration automatically

### Expired State
- Shows "QR code đã hết hạn" message
- Auto-triggers reset after 3 seconds
- Reloads page with fresh QR

### Manual Reset Button
- Visible on expired QR page
- Calls reset-session API
- Restarts login flow
- Reloads page after 2 seconds

---

## 🔍 Debugging

### Check Account State
```powershell
Invoke-WebRequest "http://localhost:8000/accounts/user01" -UseBasicParsing | ConvertFrom-Json | Format-List
```

### Check All Accounts
```powershell
Invoke-WebRequest "http://localhost:8000/accounts" -UseBasicParsing | ConvertFrom-Json | Select-Object -ExpandProperty accounts | Format-Table account_id, status, qr_generated_at
```

### View QR File
```powershell
# Check if QR exists
Test-Path "D:\ProjectCode\R&D\z-forensic\data\user01\qr.png"

# Open QR in image viewer
Start-Process "D:\ProjectCode\R&D\z-forensic\data\user01\qr.png"
```

### Check Backend Logs
```powershell
docker logs zalo-backend -f --tail 50
```

### Restart Backend
```powershell
docker compose restart backend
```

---

## 📚 Related Documentation

- **Main README**: `README.md` - Full system documentation
- **Test Report**: `TESTING_QR_RESET.md` - Comprehensive test results
- **Implementation**: `IMPLEMENTATION_SUMMARY.md` - Technical details
- **API Docs**: http://localhost:8000/docs - Interactive Swagger UI
- **ReDoc**: http://localhost:8000/redoc - Alternative API documentation

---

## ⚡ Performance Notes

- **QR Generation**: 15-20 seconds (includes Chromium startup)
- **Reset Operation**: < 1 second
- **Status Check**: ~100ms response time
- **Auto-reset**: 3 second delay (user-friendly transition)
- **Countdown Timer**: No performance impact (client-side only)

---

## 🎯 Best Practices

### Do's ✅
- Let auto-reset handle QR expiration (no manual intervention)
- Use reset-session for corrupted sessions only
- Monitor qr_remaining_seconds when integrating
- Check qr_expired flag before showing QR to users
- Poll status every 3-5 seconds (balance freshness vs. load)

### Don'ts ❌
- Don't poll status more than once per second (unnecessary load)
- Don't manually delete QR files (use reset-session API)
- Don't assume QR is valid without checking timestamp
- Don't restart backend to clear session (use reset-session)

---

## 🚨 Error Handling

### Common Errors

**404 - Account not found**
```powershell
# Create account first
Invoke-WebRequest "http://localhost:8000/accounts" -Method Post `
  -ContentType "application/json" -Body '{"name":"my_account"}' -UseBasicParsing
```

**QR file not found**
```
Wait 15-20 seconds after calling /login for QR to generate
```

**Session already active**
```powershell
# Reset first, then login
Invoke-WebRequest "http://localhost:8000/accounts/user01/reset-session" -Method Post -UseBasicParsing
Invoke-WebRequest "http://localhost:8000/accounts/user01/login" -Method Post -UseBasicParsing
```

---

## ✅ Quick Checklist

Before using QR features:
- [ ] Backend is running (`docker ps | grep zalo-backend`)
- [ ] Account exists (`GET /accounts/{id}`)
- [ ] Port 8000 is accessible
- [ ] Data directory is mounted correctly

After QR generation:
- [ ] `qr_generated_at` timestamp is set
- [ ] `qr.png` file exists in data directory
- [ ] Status is `qr_pending`
- [ ] `qr_remaining_seconds` is between 0-300

On expiration:
- [ ] Status changes to `no_session`
- [ ] `qr_expired` flag is `true`
- [ ] `qr_generated_at` is cleared to `null`
- [ ] Frontend auto-resets (if using browser)

---

**Last Updated**: May 6, 2026  
**Version**: 1.0.0  
**Status**: ✅ Production Ready

