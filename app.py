"""Smart Ticket Bin: Flask backend for the BMTC ticket-deposit kiosk demo.

The camera is simulated. The kiosk page sends the ticket number and serial it
"read" from a sample ticket (or that someone typed in) to /api/scan. Everything
after that is real: duplicate checks, a recency check, points kept against a
mobile number, a daily cap, and an OTP-protected reward.
"""
import os
import random
import re
import secrets
import sqlite3
from datetime import datetime, timedelta
from functools import wraps
from zoneinfo import ZoneInfo

from flask import Flask, abort, g, jsonify, render_template, request

IST = ZoneInfo("Asia/Kolkata")

TICKET_RE = re.compile(r"^[A-Z0-9]{8,16}$")
SERIAL_RE = re.compile(r"^\d{6,12}$")
MOBILE_RE = re.compile(r"^[6-9]\d{9}$")
VOUCHER_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"

SCHEMA = """
CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_no TEXT NOT NULL,
    serial TEXT NOT NULL,
    route TEXT,
    from_stop TEXT,
    to_stop TEXT,
    fare REAL,
    payment_mode TEXT,
    bus_no TEXT,
    issued_at TEXT NOT NULL,
    deposited_at TEXT NOT NULL,
    session_id TEXT NOT NULL,
    mobile TEXT,
    claimed_at TEXT,
    UNIQUE (ticket_no, serial)
);
CREATE INDEX IF NOT EXISTS idx_tickets_session ON tickets (session_id);
CREATE INDEX IF NOT EXISTS idx_tickets_mobile ON tickets (mobile, claimed_at);

CREATE TABLE IF NOT EXISTS scan_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_no TEXT,
    serial TEXT,
    result TEXT NOT NULL,
    session_id TEXT,
    at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS accounts (
    mobile TEXT PRIMARY KEY,
    points INTEGER NOT NULL DEFAULT 0,
    lifetime_points INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS vouchers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    mobile TEXT NOT NULL,
    value_rupees INTEGER NOT NULL,
    points_spent INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS otps (
    mobile TEXT PRIMARY KEY,
    code TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0
);
"""

SAMPLE_STOPS = [
    ("Kempegowda Bus Station", "Silk Board"),
    ("Shivajinagar", "Koramangala"),
    ("Hebbal", "Majestic"),
    ("Banashankari", "Jayanagar 4th Block"),
    ("Yeshwanthpur", "Corporation"),
    ("Whitefield", "Marathahalli"),
]
SAMPLE_ROUTES = ["364B/3", "500D", "335E", "G4", "201", "KBS-1"]


def clean_ticket_no(value):
    text = re.sub(r"[^A-Za-z0-9]", "", str(value or "")).upper()
    return re.sub(r"^TNO", "", text)


def clean_digits(value):
    return re.sub(r"\D", "", str(value or ""))


def mask_mobile(mobile):
    return mobile[:2] + "X" * 5 + mobile[-3:] if len(mobile) == 10 else "XXXXXXXXXX"


def create_app(config=None):
    app = Flask(__name__)
    app.config.update(
        DATABASE=os.environ.get("TICKET_BIN_DB", os.path.join(app.instance_path, "ticketbin.db")),
        POINTS_PER_REWARD=int(os.environ.get("POINTS_PER_REWARD", 10)),
        REWARD_VALUE_RUPEES=int(os.environ.get("REWARD_VALUE_RUPEES", 10)),
        RECENT_HOURS=int(os.environ.get("RECENT_HOURS", 24)),
        DAILY_POINT_CAP=int(os.environ.get("DAILY_POINT_CAP", 20)),
        OTP_MINUTES=5,
        OTP_MAX_ATTEMPTS=3,
        DEMO_MODE=os.environ.get("DEMO_MODE", "1") == "1",
        ADMIN_TOKEN=os.environ.get("ADMIN_TOKEN", ""),
    )
    if config:
        app.config.update(config)

    db_path = os.path.abspath(app.config["DATABASE"])
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()

    # ---- helpers -------------------------------------------------------

    def get_db():
        if "db" not in g:
            g.db = sqlite3.connect(db_path, timeout=10)
            g.db.row_factory = sqlite3.Row
        return g.db

    @app.teardown_appcontext
    def close_db(_exc):
        db = g.pop("db", None)
        if db is not None:
            db.close()

    def now():
        return datetime.now(IST)

    def iso(moment):
        return moment.isoformat(timespec="seconds")

    def parse_time(text):
        moment = datetime.fromisoformat(str(text))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=IST)
        return moment.astimezone(IST)

    def send_sms(mobile, text):
        """Stand-in for an SMS gateway. A real build would call the gateway here."""
        app.logger.info("SMS to %s: %s", mask_mobile(mobile), text)

    def admin_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            token = app.config["ADMIN_TOKEN"]
            if token:
                supplied = request.headers.get("X-Admin-Token") or request.args.get("token", "")
                if not secrets.compare_digest(supplied, token):
                    abort(401)
            return view(*args, **kwargs)

        return wrapped

    def session_summary(db, session_id):
        row = db.execute(
            "SELECT COUNT(*) AS total, SUM(mobile IS NULL) AS unclaimed FROM tickets WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        return {"accepted": row["total"] or 0, "unclaimed": row["unclaimed"] or 0}

    def balance_of(db, mobile):
        row = db.execute("SELECT points FROM accounts WHERE mobile = ?", (mobile,)).fetchone()
        return row["points"] if row else 0

    # ---- pages ---------------------------------------------------------

    @app.get("/")
    def kiosk():
        return render_template("kiosk.html")

    @app.get("/admin")
    def admin():
        return render_template("admin.html")

    # ---- kiosk API -----------------------------------------------------

    @app.get("/api/config")
    def get_config():
        return jsonify(
            points_per_reward=app.config["POINTS_PER_REWARD"],
            reward_value_rupees=app.config["REWARD_VALUE_RUPEES"],
            recent_hours=app.config["RECENT_HOURS"],
            daily_point_cap=app.config["DAILY_POINT_CAP"],
            demo_mode=app.config["DEMO_MODE"],
        )

    @app.get("/api/samples")
    def samples():
        """Fresh sample tickets so the demo never runs out of new ones."""
        rng = random.SystemRandom()
        current = now()
        plan = [
            ("Fresh ticket (UPI)", 8, 24, "UPI"),
            ("Fresh ticket (cash)", 35, 15, "Cash"),
            ("Fresh ticket (UPI)", 95, 30, "UPI"),
            ("Zero-fare ticket (Shakti)", 140, 0, "Shakti"),
            ("Fresh ticket (UPI)", 22, 20, "UPI"),
        ]
        tickets = []
        for label, minutes_ago, fare, payment in plan:
            from_stop, to_stop = rng.choice(SAMPLE_STOPS)
            tickets.append(
                {
                    "label": label,
                    "ticket_no": f"{rng.randrange(10000, 99999)}A{rng.randrange(10000, 99999)}",
                    "serial": str(rng.randrange(10**7, 10**8)),
                    "route": rng.choice(SAMPLE_ROUTES),
                    "from_stop": from_stop,
                    "to_stop": to_stop,
                    "fare": fare,
                    "payment_mode": payment,
                    "bus_no": f"KA57F{rng.randrange(1000, 9999)}",
                    "issued_at": iso(current - timedelta(minutes=minutes_ago)),
                    "note": "",
                }
            )
        tickets.append(
            {
                "label": "Your scanned ticket",
                "ticket_no": "22321A34990",
                "serial": "34109784",
                "route": "364B/3",
                "from_stop": "Vijaya Bank Layout",
                "to_stop": "Corporation",
                "fare": 24,
                "payment_mode": "UPI",
                "bus_no": "KA57F4708",
                "issued_at": "2026-08-25T10:02:26+05:30",
                "note": "Issued 25 Aug, so it is rejected as too old.",
            }
        )
        return jsonify(tickets=tickets)

    @app.post("/api/scan")
    def scan():
        data = request.get_json(silent=True) or {}
        session_id = str(data.get("session_id") or "").strip()[:64]
        if not session_id:
            return jsonify(error="session_id is required"), 400

        db = get_db()
        current = now()
        ticket_no = clean_ticket_no(data.get("ticket_no"))
        serial = clean_digits(data.get("serial"))
        try:
            fare = float(data.get("fare"))
        except (TypeError, ValueError):
            fare = None
        ticket = {
            "ticket_no": ticket_no,
            "serial": serial,
            "route": str(data.get("route") or "")[:40],
            "from_stop": str(data.get("from_stop") or "")[:60],
            "to_stop": str(data.get("to_stop") or "")[:60],
            "fare": fare,
            "payment_mode": str(data.get("payment_mode") or "")[:20],
            "bus_no": str(data.get("bus_no") or "")[:20],
            "issued_at": str(data.get("issued_at") or iso(current)),
        }

        def finish(result, message):
            with db:
                db.execute(
                    "INSERT INTO scan_log (ticket_no, serial, result, session_id, at) VALUES (?, ?, ?, ?, ?)",
                    (ticket_no, serial, result, session_id, iso(current)),
                )
            return jsonify(
                result=result,
                message=message,
                points_added=1 if result == "accepted" else 0,
                ticket=ticket,
                session=session_summary(db, session_id),
            )

        if not TICKET_RE.match(ticket_no) or not SERIAL_RE.match(serial):
            return finish("invalid", "We could not read a valid ticket number and serial.")
        try:
            issued = parse_time(ticket["issued_at"])
        except (TypeError, ValueError):
            return finish("invalid", "The ticket date and time could not be read.")
        if issued > current + timedelta(minutes=5):
            return finish("invalid", "The ticket time is in the future.")
        hours = app.config["RECENT_HOURS"]
        if current - issued > timedelta(hours=hours):
            return finish("expired", f"This ticket is older than {hours} hours, so it does not count.")

        try:
            with db:
                db.execute(
                    "INSERT INTO tickets (ticket_no, serial, route, from_stop, to_stop, fare, payment_mode, bus_no,"
                    " issued_at, deposited_at, session_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        ticket_no, serial, ticket["route"], ticket["from_stop"], ticket["to_stop"], fare,
                        ticket["payment_mode"], ticket["bus_no"], iso(issued), iso(current), session_id,
                    ),
                )
        except sqlite3.IntegrityError:
            return finish("duplicate", "This ticket was deposited earlier. Each ticket counts once.")
        return finish("accepted", "Ticket accepted. 1 ride point is ready to save.")

    @app.post("/api/claim")
    def claim():
        data = request.get_json(silent=True) or {}
        session_id = str(data.get("session_id") or "").strip()[:64]
        mobile = clean_digits(data.get("mobile"))
        if not session_id:
            return jsonify(error="session_id is required"), 400
        if not MOBILE_RE.match(mobile):
            return jsonify(result="invalid_mobile", message="Enter a valid 10-digit mobile number."), 400

        db = get_db()
        current = now()
        day_start = current.replace(hour=0, minute=0, second=0, microsecond=0)
        cap = app.config["DAILY_POINT_CAP"]
        with db:
            rows = db.execute(
                "SELECT id FROM tickets WHERE session_id = ? AND mobile IS NULL ORDER BY id", (session_id,)
            ).fetchall()
            if not rows:
                return jsonify(result="nothing_to_claim", message="There are no unsaved tickets from this visit."), 400
            claimed_today = db.execute(
                "SELECT COUNT(*) FROM tickets WHERE mobile = ? AND claimed_at >= ?", (mobile, iso(day_start))
            ).fetchone()[0]
            allowed = max(0, cap - claimed_today)
            ids = [row["id"] for row in rows][:allowed]
            if ids:
                db.executemany(
                    "UPDATE tickets SET mobile = ?, claimed_at = ? WHERE id = ?",
                    [(mobile, iso(current), ticket_id) for ticket_id in ids],
                )
                db.execute(
                    "INSERT INTO accounts (mobile, points, lifetime_points, created_at) VALUES (?, ?, ?, ?)"
                    " ON CONFLICT (mobile) DO UPDATE SET points = points + excluded.points,"
                    " lifetime_points = lifetime_points + excluded.lifetime_points",
                    (mobile, len(ids), len(ids), iso(current)),
                )
            balance = balance_of(db, mobile)

        need = app.config["POINTS_PER_REWARD"]
        left_over = len(rows) - len(ids)
        message = "Points saved."
        if left_over:
            message = f"Daily limit of {cap} points reached, so {left_over} ticket(s) were not counted."
        return jsonify(
            result="claimed" if ids else "cap_reached",
            message=message,
            points_added=len(ids),
            left_over=left_over,
            balance=balance,
            points_per_reward=need,
            reward_value_rupees=app.config["REWARD_VALUE_RUPEES"],
            reward_ready=balance >= need,
        )

    @app.post("/api/redeem/request")
    def redeem_request():
        data = request.get_json(silent=True) or {}
        mobile = clean_digits(data.get("mobile"))
        if not MOBILE_RE.match(mobile):
            return jsonify(result="invalid_mobile", message="Enter a valid 10-digit mobile number."), 400
        db = get_db()
        need = app.config["POINTS_PER_REWARD"]
        balance = balance_of(db, mobile)
        if balance < need:
            return jsonify(
                result="not_enough_points", balance=balance, needed=need,
                message=f"You need {need} points to redeem a discount.",
            ), 400
        code = f"{secrets.randbelow(10000):04d}"
        expires = now() + timedelta(minutes=app.config["OTP_MINUTES"])
        with db:
            db.execute(
                "INSERT INTO otps (mobile, code, expires_at, attempts) VALUES (?, ?, ?, 0)"
                " ON CONFLICT (mobile) DO UPDATE SET code = excluded.code, expires_at = excluded.expires_at, attempts = 0",
                (mobile, code, iso(expires)),
            )
        send_sms(mobile, f"Your Smart Ticket Bin code is {code}. It is valid for {app.config['OTP_MINUTES']} minutes.")
        body = {"result": "otp_sent", "expires_in": app.config["OTP_MINUTES"] * 60}
        if app.config["DEMO_MODE"]:
            body["demo_otp"] = code
        return jsonify(body)

    @app.post("/api/redeem/confirm")
    def redeem_confirm():
        data = request.get_json(silent=True) or {}
        mobile = clean_digits(data.get("mobile"))
        otp = clean_digits(data.get("otp"))
        if not MOBILE_RE.match(mobile):
            return jsonify(result="invalid_mobile", message="Enter a valid 10-digit mobile number."), 400
        db = get_db()
        row = db.execute("SELECT * FROM otps WHERE mobile = ?", (mobile,)).fetchone()
        if row is None:
            return jsonify(result="no_otp", message="Ask for a new code first."), 400
        if parse_time(row["expires_at"]) < now():
            with db:
                db.execute("DELETE FROM otps WHERE mobile = ?", (mobile,))
            return jsonify(result="otp_expired", message="That code has expired. Ask for a new one."), 400
        max_attempts = app.config["OTP_MAX_ATTEMPTS"]
        if row["attempts"] >= max_attempts:
            return jsonify(result="otp_locked", message="Too many wrong codes. Ask for a new one."), 400
        if not secrets.compare_digest(row["code"], otp):
            with db:
                db.execute("UPDATE otps SET attempts = attempts + 1 WHERE mobile = ?", (mobile,))
            left = max_attempts - row["attempts"] - 1
            return jsonify(result="otp_wrong", attempts_left=left, message=f"Wrong code. {left} attempt(s) left."), 400

        need = app.config["POINTS_PER_REWARD"]
        value = app.config["REWARD_VALUE_RUPEES"]
        voucher_code = "BIN-" + "".join(secrets.choice(VOUCHER_ALPHABET) for _ in range(6))
        with db:
            spent = db.execute(
                "UPDATE accounts SET points = points - ? WHERE mobile = ? AND points >= ?", (need, mobile, need)
            )
            if spent.rowcount == 0:
                return jsonify(result="not_enough_points", message="Not enough points."), 400
            db.execute(
                "INSERT INTO vouchers (code, mobile, value_rupees, points_spent, created_at) VALUES (?, ?, ?, ?, ?)",
                (voucher_code, mobile, value, need, iso(now())),
            )
            db.execute("DELETE FROM otps WHERE mobile = ?", (mobile,))
        return jsonify(
            result="redeemed",
            voucher={"code": voucher_code, "value_rupees": value},
            balance=balance_of(db, mobile),
        )

    # ---- admin API -----------------------------------------------------

    @app.get("/api/admin/stats")
    @admin_required
    def admin_stats():
        db = get_db()
        current = now()
        by_result = {"accepted": 0, "duplicate": 0, "expired": 0, "invalid": 0}
        for row in db.execute("SELECT result, COUNT(*) AS n FROM scan_log GROUP BY result"):
            by_result[row["result"]] = row["n"]
        one = lambda sql: db.execute(sql).fetchone()[0]  # noqa: E731
        base = current.replace(minute=0, second=0, microsecond=0)
        hourly = []
        for back in range(11, -1, -1):
            start = base - timedelta(hours=back)
            count = db.execute(
                "SELECT COUNT(*) FROM tickets WHERE deposited_at >= ? AND deposited_at < ?",
                (iso(start), iso(start + timedelta(hours=1))),
            ).fetchone()[0]
            hourly.append({"hour": start.strftime("%H:00"), "count": count})
        recent = [
            {"ticket_no": r["ticket_no"], "serial": r["serial"], "result": r["result"], "at": r["at"]}
            for r in db.execute("SELECT * FROM scan_log ORDER BY id DESC LIMIT 15")
        ]
        vouchers = [
            {"code": r["code"], "value_rupees": r["value_rupees"], "mobile": mask_mobile(r["mobile"]), "at": r["created_at"]}
            for r in db.execute("SELECT * FROM vouchers ORDER BY id DESC LIMIT 5")
        ]
        return jsonify(
            totals={
                "tickets_accepted": one("SELECT COUNT(*) FROM tickets"),
                "tickets_unclaimed": one("SELECT COUNT(*) FROM tickets WHERE mobile IS NULL"),
                "riders": one("SELECT COUNT(*) FROM accounts"),
                "points_issued": one("SELECT COALESCE(SUM(lifetime_points), 0) FROM accounts"),
                "points_outstanding": one("SELECT COALESCE(SUM(points), 0) FROM accounts"),
                "vouchers": one("SELECT COUNT(*) FROM vouchers"),
            },
            by_result=by_result,
            hourly=hourly,
            recent=recent,
            recent_vouchers=vouchers,
        )

    @app.post("/api/admin/reset")
    @admin_required
    def admin_reset():
        if not app.config["DEMO_MODE"]:
            abort(403)
        db = get_db()
        with db:
            for table in ("tickets", "scan_log", "accounts", "vouchers", "otps"):
                db.execute(f"DELETE FROM {table}")
        return jsonify(result="reset")

    return app


if __name__ == "__main__":
    create_app().run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
