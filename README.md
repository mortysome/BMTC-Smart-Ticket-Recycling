# Smart Ticket Bin (BMTC) — demo web app

A Flask + SQLite demo of a bin that accepts used BMTC paper tickets and gives riders ride points.
Built for an IDT lab concept presentation. **Ticket reading is simulated** (no real camera/OCR),
and **no real SMS is sent**.

## Run

Needs Python 3.11+.

    pip install -r requirements.txt
    python app.py            # http://127.0.0.1:5000  (kiosk)
                             # http://127.0.0.1:5000/admin  (dashboard)

Tests: `python -m pytest -q`

## Demo script (2 minutes)

1. Open the kiosk. On the right ("Demo camera") click **Drop into bin** on a fresh ticket -> accepted, +1 point.
2. Click the same ticket again -> **Already used** (the ticket no. + serial pair is stored once).
3. Drop the "Your real ticket (Aug 2025)" sample -> **Too old** (only tickets from the last 24 h count).
4. Drop several more fresh tickets (or use "Type a ticket in manually"), then **Save my points**, enter any
   10-digit mobile starting 6-9.
5. At 10 points press **Redeem**. In demo mode the 4-digit code is shown on screen instead of an SMS.
6. Open `/admin` to show live counts. "Reset demo data" clears everything.

## Settings (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `TICKET_BIN_DB` | `instance/ticketbin.db` | SQLite file |
| `POINTS_PER_REWARD` | 10 | points per discount |
| `REWARD_VALUE_RUPEES` | 10 | illustrative discount value |
| `RECENT_HOURS` | 24 | max ticket age |
| `DAILY_POINT_CAP` | 20 | max points per mobile per day |
| `DEMO_MODE` | 1 | shows OTP on screen, allows reset |
| `ADMIN_TOKEN` | empty | if set, `/admin?token=...` is required |
| `PORT` | 5000 | server port |

## API

`GET /api/config`, `GET /api/samples`, `POST /api/scan`, `POST /api/claim`,
`POST /api/redeem/request`, `POST /api/redeem/confirm`, `GET /api/admin/stats`, `POST /api/admin/reset`.

## Not real yet

- Camera + OCR: replace the simulated `/api/scan` input with text read from the ticket image.
- SMS: `send_sms()` in `app.py` only logs. Plug in an SMS provider.
- Rate values are illustrative; BMTC integration for redeeming codes does not exist.
- Set `DEMO_MODE=0` and an `ADMIN_TOKEN` for anything beyond a demo. Single SQLite file, one server.
