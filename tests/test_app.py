import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app import create_app

IST = ZoneInfo("Asia/Kolkata")


def make_client(tmp_path, **config):
    settings = {
        "DATABASE": str(tmp_path / "test.db"),
        "TESTING": True,
        "DEMO_MODE": True,
        "ADMIN_TOKEN": "",
        "RECENT_HOURS": 24,
        "DAILY_POINT_CAP": 20,
        "POINTS_PER_REWARD": 10,
    }
    settings.update(config)
    app = create_app(settings)
    return app.test_client(), settings["DATABASE"]


@pytest.fixture
def client(tmp_path):
    return make_client(tmp_path)[0]


def ticket(n, serial=None, minutes_ago=10, session="s1"):
    when = datetime.now(IST) - timedelta(minutes=minutes_ago)
    return {
        "session_id": session,
        "ticket_no": f"{10000 + n}A{20000 + n}",
        "serial": serial or str(30000000 + n),
        "route": "364B/3",
        "from_stop": "A",
        "to_stop": "B",
        "fare": 24,
        "payment_mode": "UPI",
        "bus_no": "KA57F4708",
        "issued_at": when.isoformat(timespec="seconds"),
    }


def scan(client, payload):
    return client.post("/api/scan", json=payload).get_json()


# ---- scanning ------------------------------------------------------------


def test_new_ticket_is_accepted(client):
    body = scan(client, ticket(1))
    assert body["result"] == "accepted"
    assert body["points_added"] == 1
    assert body["session"] == {"accepted": 1, "unclaimed": 1}


def test_same_ticket_cannot_be_deposited_twice(client):
    assert scan(client, ticket(1))["result"] == "accepted"
    again = scan(client, ticket(1, session="another-visit"))
    assert again["result"] == "duplicate"
    assert again["points_added"] == 0


def test_same_ticket_number_with_other_serial_is_a_different_ticket(client):
    first = ticket(1)
    second = ticket(1, serial="99999999")
    assert scan(client, first)["result"] == "accepted"
    assert scan(client, second)["result"] == "accepted"


def test_typed_input_is_cleaned_before_checking(client):
    first = ticket(2)
    assert scan(client, first)["result"] == "accepted"
    messy = dict(first, ticket_no="t no: " + first["ticket_no"].lower(), serial=" " + first["serial"] + " ")
    assert scan(client, messy)["result"] == "duplicate"


def test_old_ticket_is_rejected(client):
    assert scan(client, ticket(3, minutes_ago=60 * 30))["result"] == "expired"


def test_future_ticket_is_invalid(client):
    assert scan(client, ticket(4, minutes_ago=-120))["result"] == "invalid"


@pytest.mark.parametrize("ticket_no,serial", [("", "12345678"), ("12", "12345678"), ("22321A34990", "abc"), ("22321A34990", "")])
def test_unreadable_ticket_is_invalid(client, ticket_no, serial):
    payload = dict(ticket(5), ticket_no=ticket_no, serial=serial)
    assert scan(client, payload)["result"] == "invalid"


def test_bad_time_is_invalid(client):
    assert scan(client, dict(ticket(6), issued_at="not a time"))["result"] == "invalid"


def test_scan_needs_a_session(client):
    payload = ticket(7)
    payload.pop("session_id")
    assert client.post("/api/scan", json=payload).status_code == 400


def test_sample_tickets_behave_as_described(client):
    tickets = client.get("/api/samples").get_json()["tickets"]
    results = [scan(client, dict(t, session_id="demo"))["result"] for t in tickets]
    assert results[:-1] == ["accepted"] * (len(tickets) - 1)
    assert results[-1] == "expired"


# ---- claiming points -----------------------------------------------------


def test_claim_saves_points_against_a_mobile_number(client):
    scan(client, ticket(1))
    scan(client, ticket(2))
    body = client.post("/api/claim", json={"session_id": "s1", "mobile": "98450 12345"}).get_json()
    assert body["result"] == "claimed"
    assert body["points_added"] == 2
    assert body["balance"] == 2
    assert body["reward_ready"] is False


def test_claim_rejects_bad_mobile_numbers(client):
    scan(client, ticket(1))
    response = client.post("/api/claim", json={"session_id": "s1", "mobile": "12345"})
    assert response.status_code == 400
    assert response.get_json()["result"] == "invalid_mobile"


def test_claim_with_nothing_to_claim(client):
    response = client.post("/api/claim", json={"session_id": "empty", "mobile": "9845012345"})
    assert response.status_code == 400
    assert response.get_json()["result"] == "nothing_to_claim"


def test_tickets_can_only_be_claimed_once(client):
    scan(client, ticket(1))
    assert client.post("/api/claim", json={"session_id": "s1", "mobile": "9845012345"}).status_code == 200
    second = client.post("/api/claim", json={"session_id": "s1", "mobile": "9845012345"})
    assert second.get_json()["result"] == "nothing_to_claim"


def test_daily_cap_limits_points(tmp_path):
    client, _ = make_client(tmp_path, DAILY_POINT_CAP=3)
    for n in range(5):
        scan(client, ticket(n))
    body = client.post("/api/claim", json={"session_id": "s1", "mobile": "9845012345"}).get_json()
    assert body["result"] == "claimed"
    assert body["points_added"] == 3
    assert body["left_over"] == 2
    again = client.post("/api/claim", json={"session_id": "s1", "mobile": "9845012345"}).get_json()
    assert again["result"] == "cap_reached"
    assert again["points_added"] == 0


# ---- redeeming -----------------------------------------------------------


def earn(client, how_many, mobile="9845012345", start=0):
    for n in range(start, start + how_many):
        scan(client, ticket(n))
    return client.post("/api/claim", json={"session_id": "s1", "mobile": mobile}).get_json()


def test_cannot_redeem_without_enough_points(client):
    earn(client, 3)
    response = client.post("/api/redeem/request", json={"mobile": "9845012345"})
    assert response.status_code == 400
    assert response.get_json()["result"] == "not_enough_points"


def test_full_redeem_flow(client):
    assert earn(client, 10)["reward_ready"] is True
    otp = client.post("/api/redeem/request", json={"mobile": "9845012345"}).get_json()["demo_otp"]
    body = client.post("/api/redeem/confirm", json={"mobile": "9845012345", "otp": otp}).get_json()
    assert body["result"] == "redeemed"
    assert body["voucher"]["code"].startswith("BIN-")
    assert body["balance"] == 0
    # the same code cannot be used again
    replay = client.post("/api/redeem/confirm", json={"mobile": "9845012345", "otp": otp})
    assert replay.status_code == 400


def test_demo_otp_is_hidden_outside_demo_mode(tmp_path):
    client, _ = make_client(tmp_path, DEMO_MODE=False)
    earn(client, 10)
    body = client.post("/api/redeem/request", json={"mobile": "9845012345"}).get_json()
    assert body["result"] == "otp_sent"
    assert "demo_otp" not in body


def test_wrong_codes_lock_the_otp(client):
    earn(client, 10)
    otp = client.post("/api/redeem/request", json={"mobile": "9845012345"}).get_json()["demo_otp"]
    wrong = "0000" if otp != "0000" else "1111"
    for _ in range(3):
        assert client.post("/api/redeem/confirm", json={"mobile": "9845012345", "otp": wrong}).get_json()["result"] == "otp_wrong"
    locked = client.post("/api/redeem/confirm", json={"mobile": "9845012345", "otp": otp}).get_json()
    assert locked["result"] == "otp_locked"


def test_expired_otp_is_refused(tmp_path):
    client, db_path = make_client(tmp_path)
    earn(client, 10)
    otp = client.post("/api/redeem/request", json={"mobile": "9845012345"}).get_json()["demo_otp"]
    past = (datetime.now(IST) - timedelta(minutes=1)).isoformat(timespec="seconds")
    with sqlite3.connect(db_path) as conn:
        conn.execute("UPDATE otps SET expires_at = ?", (past,))
    body = client.post("/api/redeem/confirm", json={"mobile": "9845012345", "otp": otp}).get_json()
    assert body["result"] == "otp_expired"


# ---- admin ---------------------------------------------------------------


def test_admin_stats_count_everything(client):
    scan(client, ticket(1))
    scan(client, ticket(1))
    scan(client, ticket(2, minutes_ago=60 * 30))
    scan(client, dict(ticket(3), serial="x"))
    client.post("/api/claim", json={"session_id": "s1", "mobile": "9845012345"})
    stats = client.get("/api/admin/stats").get_json()
    assert stats["by_result"] == {"accepted": 1, "duplicate": 1, "expired": 1, "invalid": 1}
    assert stats["totals"]["tickets_accepted"] == 1
    assert stats["totals"]["riders"] == 1
    assert stats["totals"]["points_issued"] == 1
    assert len(stats["hourly"]) == 12
    assert stats["hourly"][-1]["count"] == 1


def test_admin_token_is_enforced_when_set(tmp_path):
    client, _ = make_client(tmp_path, ADMIN_TOKEN="secret")
    assert client.get("/api/admin/stats").status_code == 401
    assert client.get("/api/admin/stats", headers={"X-Admin-Token": "nope"}).status_code == 401
    assert client.get("/api/admin/stats", headers={"X-Admin-Token": "secret"}).status_code == 200
    assert client.post("/api/admin/reset").status_code == 401


def test_reset_clears_the_demo(client):
    scan(client, ticket(1))
    assert client.post("/api/admin/reset").get_json()["result"] == "reset"
    assert client.get("/api/admin/stats").get_json()["totals"]["tickets_accepted"] == 0
    assert scan(client, ticket(1))["result"] == "accepted"


def test_reset_is_blocked_outside_demo_mode(tmp_path):
    client, _ = make_client(tmp_path, DEMO_MODE=False)
    assert client.post("/api/admin/reset").status_code == 403


def test_pages_load(client):
    assert client.get("/").status_code == 200
    assert client.get("/admin").status_code == 200
