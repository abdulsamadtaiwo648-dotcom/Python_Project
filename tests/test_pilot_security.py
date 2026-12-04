"""Fixes made before the pilot: PIN guessing, sessions after a password change, a payment
applied twice, the old shop link, and receipt numbers shared by two sales."""

from datetime import datetime, timedelta, timezone

from api import core
from api import flutterwave as flw
from api import subscriptions as subs
from server.database import get_db

from .conftest import PASSWORD, csrf_token, make_user, new_client, sign_in

NEW_PASSWORD = "NewPassword456"


def _clear_guards():
    with get_db() as db:
        db.execute("DELETE FROM user_login_attempts")
        db.execute("DELETE FROM otp_codes")
        db.commit()


def _fresh_code(email, purpose="reset"):
    """A new PIN, as if the 30-second wait had passed."""
    with get_db() as db:
        db.execute("DELETE FROM otp_codes WHERE email = ? AND purpose = ?", (email, purpose))
        db.commit()
    code, _ = core.upsert_otp(email, purpose)
    return code


# --- 1. Reset PINs cannot be guessed by asking for new ones ---------------------------------

def test_new_pins_do_not_give_more_guesses_than_the_daily_limit():
    _clear_guards()
    _, email = make_user()
    wrong = 0
    for _ in range(4):                       # four PINs, guessing wrong on each
        code = _fresh_code(email)
        for _ in range(3):
            guess = "000000" if code != "000000" else "111111"
            _, error = core.verify_otp(email, "reset", guess)
            wrong += 1
            if error == core.OTP_LOCKED_MESSAGE:
                break
    assert wrong <= core.OTP_DAILY_MAX_FAILURES + 1
    code = _fresh_code(email)
    record, error = core.verify_otp(email, "reset", code)  # even the right PIN is refused today
    assert record is None and error == core.OTP_LOCKED_MESSAGE


def test_a_locked_email_is_not_sent_more_pins():
    _clear_guards()
    _, email = make_user()
    for _ in range(core.OTP_DAILY_MAX_FAILURES):
        code = _fresh_code(email)
        core.verify_otp(email, "reset", "000000" if code != "000000" else "111111")
    with get_db() as db:
        db.execute("DELETE FROM otp_codes")
        db.commit()
    sent, message, status, _ = core.send_and_store_otp(email, "reset", None, "Password Reset")
    assert not sent and status == 429 and message == core.OTP_LOCKED_MESSAGE


def test_the_right_pin_clears_the_count_and_the_limit_is_per_purpose():
    _clear_guards()
    _, email = make_user()
    code = _fresh_code(email)
    core.verify_otp(email, "reset", "000000" if code != "000000" else "111111")
    record, error = core.verify_otp(email, "reset", code)
    assert error is None and record
    for _ in range(core.OTP_DAILY_MAX_FAILURES):
        code = _fresh_code(email)
        core.verify_otp(email, "reset", "000000" if code != "000000" else "111111")
    profile_code = _fresh_code(email, "profile")
    assert core.verify_otp(email, "profile", profile_code)[1] is None


def test_one_address_guessing_many_emails_is_stopped():
    _clear_guards()
    address = "203.0.113.9"
    for _ in range(core.OTP_IP_DAILY_MAX_FAILURES):
        _, email = make_user()
        code = _fresh_code(email)
        core.verify_otp(email, "reset", "000000" if code != "000000" else "111111", address=address)
    _, email = make_user()
    code = _fresh_code(email)
    assert core.verify_otp(email, "reset", code, address=address)[1] == core.OTP_LOCKED_MESSAGE
    assert core.verify_otp(email, "reset", code, address="198.51.100.1")[1] is None


def test_reset_endpoint_reports_the_lock():
    _clear_guards()
    _, email = make_user()
    client = new_client()
    token = csrf_token(client)
    for _ in range(core.OTP_DAILY_MAX_FAILURES):
        code = _fresh_code(email)
        client.post("/api/forgot-password/reset", headers={"X-CSRFToken": token},
                    json={"email": email, "code": "000000" if code != "000000" else "111111", "password": NEW_PASSWORD})
    code = _fresh_code(email)
    refused = client.post("/api/forgot-password/reset", headers={"X-CSRFToken": token},
                          json={"email": email, "code": code, "password": NEW_PASSWORD})
    assert refused.status_code == 400 and refused.json()["message"] == core.OTP_LOCKED_MESSAGE


# --- 2. A new password signs out every other device -------------------------------------------

def test_password_reset_signs_out_other_devices():
    _clear_guards()
    user_id, email = make_user()
    phone = new_client()
    assert sign_in(phone, email)[0].status_code == 200
    assert phone.get("/api/session").json()["user"]["id"] == user_id

    laptop = new_client()
    token = csrf_token(laptop)
    code = _fresh_code(email)
    reset = laptop.post("/api/forgot-password/reset", headers={"X-CSRFToken": token},
                        json={"email": email, "code": code, "password": NEW_PASSWORD})
    assert reset.status_code == 200
    assert laptop.get("/api/session").json()["user"]["id"] == user_id   # the device that reset stays in
    assert phone.get("/api/session").json()["user"] is None              # the old session is gone
    assert phone.get("/api/dashboard").status_code == 401
    assert sign_in(new_client(), email, NEW_PASSWORD)[0].status_code == 200


def test_sessions_made_before_this_release_keep_working():
    user_id, email = make_user()
    client = new_client()
    sign_in(client, email)
    with get_db() as db:
        assert int(db.execute("SELECT session_version FROM users WHERE id = ?", (user_id,)).fetchone()["session_version"]) == 0
    assert client.get("/api/session").json()["user"]["id"] == user_id


def test_owner_changing_a_staff_password_signs_the_staff_member_out():
    owner = new_client()
    owner_id, owner_email = make_user()
    sign_in(owner, owner_email)
    token = csrf_token(owner)
    staff_email = f"staff-{owner_id}@example.com"
    added = owner.post("/api/staff", headers={"X-CSRFToken": token},
                       json={"name": "Tunde Staff", "email": staff_email, "password": PASSWORD, "role": "sales"})
    assert added.status_code == 200, added.text
    staff = new_client()
    assert sign_in(staff, staff_email)[0].status_code == 200
    assert staff.get("/api/session").json()["user"] is not None

    changed = owner.put(f"/api/staff/{added.json()['id']}", headers={"X-CSRFToken": token}, json={"password": NEW_PASSWORD})
    assert changed.status_code == 200
    assert staff.get("/api/session").json()["user"] is None
    assert owner.get("/api/session").json()["user"]["id"] == owner_id    # the owner is not affected


# --- 3. One payment activates one period ----------------------------------------------------

def _pending_payment(user_id, tx_ref):
    with get_db() as db:
        db.execute(
            "INSERT INTO payments (user_id, plan, amount, currency, tx_ref, provider_tx_id, status, created_at) "
            "VALUES (?, 'basic', 2500, 'NGN', ?, NULL, 'pending', ?)",
            (user_id, tx_ref, datetime.now(timezone.utc).isoformat()),
        )
        db.commit()


def _period_end(user_id):
    return datetime.fromisoformat(subs.entitlements(user_id)["period_end"])


def test_callback_and_webhook_racing_activate_one_period(monkeypatch):
    """The second request has already passed the "seen this transaction?" check when the first
    one saves: it must still not add a second month."""
    user_id, _ = make_user()
    _pending_payment(user_id, "sb_race_1")
    tx = {"id": 77001, "tx_ref": "sb_race_1", "amount": 2500, "currency": "NGN", "status": "successful"}

    assert flw.settle(tx) == "activated"
    first_end = _period_end(user_id)

    real_get_db = flw.get_db

    class MissedCheck:
        """A connection that answers the first "already recorded?" lookup as a racing request would."""

        def __init__(self):
            self.db = real_get_db()

        def __enter__(self):
            self.inner = self.db.__enter__()
            return self

        def __exit__(self, *exc):
            return self.db.__exit__(*exc)

        def __getattr__(self, name):
            return getattr(self.inner, name)

        def execute(self, sql, params=()):
            if sql.startswith("SELECT 1 FROM payments WHERE provider_tx_id"):
                class Nothing:
                    def fetchone(self):
                        return None
                return Nothing()
            return self.inner.execute(sql, params)

    monkeypatch.setattr(flw, "get_db", MissedCheck)
    assert flw.settle(tx) == "already"
    assert _period_end(user_id) == first_end
    with get_db() as db:
        assert db.execute("SELECT COUNT(*) AS n FROM payments WHERE provider_tx_id = '77001'").fetchone()["n"] == 1


def test_a_failed_attempt_then_success_on_the_same_reference_activates():
    user_id, _ = make_user()
    _pending_payment(user_id, "sb_retry_1")
    assert flw.settle({"id": 77101, "tx_ref": "sb_retry_1", "amount": 2500, "currency": "NGN", "status": "failed"}) == "failed"
    assert flw.settle({"id": 77102, "tx_ref": "sb_retry_1", "amount": 2500, "currency": "NGN", "status": "successful"}) == "activated"
    assert subs.entitlements(user_id)["state"] == "active"


def test_a_renewal_charged_on_the_same_reference_adds_one_period():
    user_id, _ = make_user()
    _pending_payment(user_id, "sb_renew_1")
    flw.settle({"id": 77201, "tx_ref": "sb_renew_1", "amount": 2500, "currency": "NGN", "status": "successful"})
    first_end = _period_end(user_id)
    renewal = {"id": 77202, "tx_ref": "sb_renew_1", "amount": 2500, "currency": "NGN", "status": "successful"}
    assert flw.settle(renewal) == "activated"
    assert _period_end(user_id) - first_end == timedelta(days=30)
    assert flw.settle(renewal) == "already"
    assert _period_end(user_id) - first_end == timedelta(days=30)


# --- 4. The old shop link exposes nothing ----------------------------------------------------

def test_old_shop_link_never_shows_sales_or_contact_details(client, signed_in):
    user_id = signed_in[0]
    with get_db() as db:
        db.execute(
            "INSERT INTO business_profiles (user_id, company_name, business_phone, business_address, store_slug) "
            "VALUES (?, 'Ada Atelier', '08031234567', '12 Yaba Road', 'ada-atelier')",
            (user_id,),
        )
        db.commit()
    response = client.get("/store/ada-atelier")
    body = response.text
    assert response.status_code == 404
    for secret in ("08031234567", "12 Yaba Road", "Sales Recorded", "Verified Business"):
        assert secret not in body
    assert client.get("/store/nobody-here").status_code == 404


# --- 5. Two sales never share a receipt number ---------------------------------------------

def test_sales_saved_in_the_same_second_get_different_receipt_numbers(client, signed_in):
    token = signed_in[1]
    numbers = set()
    for _ in range(3):
        saved = client.post("/api/income", headers={"X-CSRFToken": token},
                            json={"description": "Ankara top", "total_value": 5000, "amount_paid": 5000})
        assert saved.status_code == 201
        numbers.add(saved.json()["receipt_id"])
    assert len(numbers) == 3


def test_a_receipt_number_already_used_is_replaced(client, signed_in):
    token = signed_in[1]
    first = client.post("/api/income", headers={"X-CSRFToken": token},
                        json={"description": "Cap", "total_value": 3000, "amount_paid": 3000, "receipt_id": "REC-1700000000"})
    second = client.post("/api/income", headers={"X-CSRFToken": token},
                         json={"description": "Belt", "total_value": 2000, "amount_paid": 2000, "receipt_id": "REC-1700000000"})
    assert first.json()["receipt_id"] == "REC-1700000000"
    assert second.json()["receipt_id"] != "REC-1700000000"

    synced = client.post("/api/sync-sales", headers={"X-CSRFToken": token},
                         json={"sales": [{"description": "Bag", "total_value": 4000, "amount_paid": 4000, "receipt_id": "REC-1700000000"},
                                         {"description": "Shoe", "total_value": 9000, "amount_paid": 9000}]})
    receipts = [item["receipt_id"] for item in synced.json()["items"]]
    assert "REC-1700000000" not in receipts and len(set(receipts)) == 2


def test_checkout_lines_share_one_receipt_number_but_not_with_another_checkout(client, signed_in):
    token = signed_in[1]

    def checkout(checkout_id, receipt_id=None):
        body = {"checkout_id": checkout_id, "payment_mode": "Cash", "amount_paid": 0,
                "items": [{"item_name": "Scarf", "quantity": 1, "unit_price": 1500, "checkout_line_id": "a"},
                          {"item_name": "Socks", "quantity": 2, "unit_price": 500, "checkout_line_id": "b"}]}
        if receipt_id:
            body["receipt_id"] = receipt_id
        response = client.post("/api/checkout", headers={"X-CSRFToken": token}, json=body)
        assert response.status_code == 201, response.text
        return response.json()

    first = checkout("c0ffee00-0000-4000-8000-000000000001", "REC-SHARED")
    assert {item["receipt_id"] for item in first["items"]} == {"REC-SHARED"}
    second = checkout("c0ffee00-0000-4000-8000-000000000002", "REC-SHARED")
    assert len({item["receipt_id"] for item in second["items"]}) == 1
    assert second["receipt_id"] != "REC-SHARED"
