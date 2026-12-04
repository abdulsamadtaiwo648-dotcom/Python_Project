"""Tests for the medium review fixes: receipt proofs, checkout duplicates, the business time zone,
sync-sales rejections, client addresses, PIN send limits, staff updates, orphan clean-up and the
WhatsApp reminder number check."""

import dataclasses
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from api import accounts, core, record_rules, subscriptions
from server import database, receipt_proof, reminders
from server.database import get_db, init_db

from .conftest import csrf_token, make_user, new_client, sign_in
from .test_staff import add_staff, owner_client
from .test_websites import add_product, host, make_profile, save
from api import pages
from api.settings import settings

LAGOS_MIDNIGHT_UTC = datetime(2026, 12, 4, 23, 30, tzinfo=timezone.utc)  # 00:30 on 5 Dec in Lagos


def _unique(prefix):
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _add_business(user_id):
    business_id = _unique("SB-TEST")
    with get_db() as db:
        db.execute(
            "INSERT INTO business_profiles (user_id, company_name, business_id) VALUES (?, ?, ?)",
            (user_id, "Test Shop", business_id),
        )
        db.commit()
    return business_id


def _add_sale(user_id, receipt_id, total=500, paid=500, day="2026-12-05"):
    with get_db() as db:
        cursor = db.execute(
            "INSERT INTO income (user_id, description, total_value, amount_paid, customer_name, payment_mode, date, "
            "receipt_id, entry_date) VALUES (?, 'Bread', ?, ?, 'Walk-in', 'Cash', ?, ?, ?)",
            (user_id, total, paid, f"{day} 12:30 AM", receipt_id, day),
        )
        db.commit()
        return cursor.lastrowid


class _RacingDb:
    """Wraps the real connection. `on_insert` runs before each receipt_proofs insert."""

    def __init__(self, db, on_insert):
        self.db = db
        self.on_insert = on_insert
        self.inserts = 0

    def execute(self, sql, params=()):
        if sql.lstrip().startswith("INSERT INTO receipt_proofs"):
            self.inserts += 1
            self.on_insert(self.db)
        return self.db.execute(sql, params)

    def commit(self):
        self.db.commit()

    def rollback(self):
        self.db.rollback()


# --- 1. receipt proofs: one bounded retry on a unique violation ---------------------

def test_a_unique_clash_on_a_receipt_proof_returns_the_proof_already_issued():
    user_id, _ = make_user()
    business_id = _add_business(user_id)
    receipt = _unique("REC-RACE")
    _add_sale(user_id, receipt)
    other_code = "deadbeefdeadbeef"
    raced = {"done": False}

    def another_request_issues_first(db):
        if not raced["done"]:
            raced["done"] = True
            db.execute(
                "INSERT INTO receipt_proofs (user_id, receipt_id, business_id, total_value, issued_at, code) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (user_id, receipt, business_id, "500.00", "2026-12-04T23:30:00Z", other_code),
            )
            db.commit()

    with get_db() as db:
        wrapper = _RacingDb(db, another_request_issues_first)
        first = receipt_proof.issue(wrapper, user_id, receipt)
        second = receipt_proof.issue(db, user_id, receipt)
    assert first["code"] == other_code
    assert second["code"] == other_code
    assert wrapper.inserts == 1


def test_any_other_error_while_issuing_a_proof_is_raised_not_retried():
    user_id, _ = make_user()
    _add_business(user_id)
    receipt = _unique("REC-DISK")
    _add_sale(user_id, receipt)

    def disk_full(db):
        raise RuntimeError("disk full")

    with get_db() as db:
        wrapper = _RacingDb(db, disk_full)
        with pytest.raises(RuntimeError, match="disk full"):
            receipt_proof.issue(wrapper, user_id, receipt)
    assert wrapper.inserts == 1


def test_a_second_unique_clash_is_raised_after_one_retry():
    user_id, _ = make_user()
    _add_business(user_id)
    receipt = _unique("REC-LOOP")
    _add_sale(user_id, receipt)

    def always_clash(db):
        raise sqlite3.IntegrityError("UNIQUE constraint failed: receipt_proofs.user_id, receipt_proofs.receipt_id")

    with get_db() as db:
        wrapper = _RacingDb(db, always_clash)
        with pytest.raises(sqlite3.IntegrityError):
            receipt_proof.issue(wrapper, user_id, receipt)
    assert wrapper.inserts == 2


def test_database_wrapper_has_a_rollback_method():
    with get_db() as db:
        db.rollback()  # must exist and not raise on an idle connection


# --- 2. checkout: one saved set of lines under a double tap -------------------------

def _owner_session(email):
    client = new_client()
    response, token = sign_in(client, email)
    assert response.status_code == 200, response.text
    return client, {"X-CSRFToken": token}


def test_two_checkouts_with_the_same_id_at_once_save_one_set_and_take_stock_once():
    user_id, email = make_user()
    first_client, headers = _owner_session(email)
    created = first_client.post(
        "/api/inventory-presets", json={"item_name": "Cap", "price": 1000, "stock": 10}, headers=headers
    )
    assert created.status_code == 201, created.text
    product_id = created.json()["preset"]["id"] if "preset" in created.json() else created.json()["id"]
    checkout_id = _unique("chk-race")
    body = {
        "checkout_id": checkout_id, "amount_paid": 0,
        "items": [{"inventory_item_id": product_id, "quantity": 2, "checkout_line_id": "line-1"}],
    }
    clients = [_owner_session(email) for _ in range(2)]
    barrier = threading.Barrier(2)
    results = []

    def tap(client, client_headers):
        barrier.wait()
        results.append(client.post("/api/checkout", json=body, headers=client_headers))

    threads = [threading.Thread(target=tap, args=(c, h)) for c, h in clients]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert sorted(r.status_code for r in results) == [200, 201], [r.text for r in results]
    with get_db() as db:
        rows = db.execute("SELECT COUNT(*) AS n FROM income WHERE user_id = ? AND checkout_id = ?", (user_id, checkout_id)).fetchone()
        stock = db.execute("SELECT stock FROM inventory_presets WHERE id = ?", (product_id,)).fetchone()
    assert dict(rows)["n"] == 1
    assert dict(stock)["stock"] == 8


def test_a_checkout_that_hits_the_unique_index_returns_the_saved_one_and_keeps_stock(client, signed_in, monkeypatch):
    from api.routers import sales

    headers = {"X-CSRFToken": signed_in[1]}
    product = client.post("/api/inventory-presets", json={"item_name": "Pen", "price": 200, "stock": 10}, headers=headers)
    product_id = product.json().get("preset", product.json()).get("id")
    checkout_id = _unique("chk-index")
    body = {"checkout_id": checkout_id, "amount_paid": 0,
            "items": [{"inventory_item_id": product_id, "quantity": 2, "checkout_line_id": "line-1"}]}
    saved = client.post("/api/checkout", json=body, headers=headers)
    assert saved.status_code == 201, saved.text

    # Make the first check miss, as if the other copy had not been saved yet when this request looked.
    real_existing = sales._existing_checkout
    calls = {"n": 0}

    def first_look_misses(db, user_id, checkout_id_):
        calls["n"] += 1
        return None if calls["n"] == 1 else real_existing(db, user_id, checkout_id_)

    monkeypatch.setattr(sales, "_existing_checkout", first_look_misses)
    again = client.post("/api/checkout", json=body, headers=headers)

    assert again.status_code == 200, again.text
    assert again.json()["receipt_id"] == saved.json()["receipt_id"]
    with get_db() as db:
        rows = dict(db.execute("SELECT COUNT(*) AS n FROM income WHERE checkout_id = ?", (checkout_id,)).fetchone())["n"]
        stock = dict(db.execute("SELECT stock FROM inventory_presets WHERE id = ?", (product_id,)).fetchone())["stock"]
    assert rows == 1
    assert stock == 8  # the second attempt's stock change was rolled back


def test_the_migration_merges_duplicate_checkout_lines_and_returns_their_stock():
    user_id, _ = make_user()
    checkout_id = _unique("chk-dup")
    with get_db() as db:
        accounts.ensure_default(db, user_id)
        default_account = dict(db.execute(
            "SELECT id FROM accounts WHERE user_id = ? AND is_default = 1", (user_id,)).fetchone())["id"]
        db.execute("DROP INDEX IF EXISTS idx_income_checkout_line")
        cursor = db.execute(
            "INSERT INTO inventory_presets (user_id, item_name, price, stock, track_stock) VALUES (?, 'Mug', 1000, 6, 1)",
            (user_id,),
        )
        product_id = cursor.lastrowid
        keep = db.execute(
            "INSERT INTO income (user_id, description, total_value, amount_paid, customer_name, payment_mode, date, receipt_id, "
            "checkout_id, checkout_line_id, inventory_item_id, quantity, unit_price, entry_date) "
            "VALUES (?, 'Mug', 2000, 0, 'Walk-in', 'Cash', '2026-12-05 12:30 AM', 'REC-DUP', ?, 'line-1', ?, 2, 1000, '2026-12-05')",
            (user_id, checkout_id, product_id),
        ).lastrowid
        extra = db.execute(
            "INSERT INTO income (user_id, description, total_value, amount_paid, customer_name, payment_mode, date, receipt_id, "
            "checkout_id, checkout_line_id, inventory_item_id, quantity, unit_price, entry_date) "
            "VALUES (?, 'Mug', 2000, 0, 'Walk-in', 'Cash', '2026-12-05 12:30 AM', 'REC-DUP', ?, 'line-1', ?, 2, 1000, '2026-12-05')",
            (user_id, checkout_id, product_id),
        ).lastrowid
        db.execute(
            "INSERT INTO sale_payments (user_id, income_id, account_id, amount_kobo, payment_date, is_approximate, created_at) "
            "VALUES (?, ?, ?, 200000, '2026-12-05', 0, '2026-12-05T00:00:00+00:00')",
            (user_id, extra, default_account),
        )
        db.commit()

    database._unique_checkout_lines()

    with get_db() as db:
        rows = [dict(r) for r in db.execute("SELECT id, amount_paid FROM income WHERE checkout_id = ?", (checkout_id,)).fetchall()]
        payments = db.execute("SELECT income_id FROM sale_payments WHERE user_id = ?", (user_id,)).fetchall()
        stock = db.execute("SELECT stock FROM inventory_presets WHERE id = ?", (product_id,)).fetchone()
        index = db.execute("SELECT 1 FROM sqlite_master WHERE name = 'idx_income_checkout_line'").fetchone()
    assert [r["id"] for r in rows] == [keep]
    assert rows[0]["amount_paid"] == 2000.0
    assert [dict(p)["income_id"] for p in payments] == [keep]
    assert dict(stock)["stock"] == 8  # the extra row's two units come back
    assert index is not None
    with get_db() as db:
        with pytest.raises(Exception):
            db.execute(
                "INSERT INTO income (user_id, description, total_value, amount_paid, customer_name, payment_mode, date, receipt_id, "
                "checkout_id, checkout_line_id, entry_date) VALUES (?, 'Mug', 1, 0, 'x', 'Cash', 'd', 'REC-X', ?, 'line-1', 'd')",
                (user_id, checkout_id),
            )
            db.commit()


# --- 3. business time zone: Africa/Lagos for the day and the clock -----------------

@pytest.fixture
def lagos_half_past_midnight(monkeypatch):
    """Freeze the clock at 2026-12-04 23:30 UTC: 00:30 on 5 December in Lagos."""
    monkeypatch.setattr(record_rules, "utc_now", lambda: LAGOS_MIDNIGHT_UTC)
    return LAGOS_MIDNIGHT_UTC


def test_the_business_day_and_clock_are_lagos_time(lagos_half_past_midnight):
    assert record_rules.business_today().isoformat() == "2026-12-05"
    assert record_rules.business_now().strftime("%Y-%m-%d %H:%M") == "2026-12-05 00:30"
    assert record_rules.display_stamp("2026-12-05") == "2026-12-05 12:30 AM"
    assert record_rules.check_entry_date(None) == ("2026-12-05", None)


def test_a_sale_with_no_date_lands_on_the_lagos_day(lagos_half_past_midnight, client, signed_in):
    headers = {"X-CSRFToken": signed_in[1]}
    product = client.post("/api/inventory-presets", json={"item_name": "Soap", "price": 300, "stock": 5}, headers=headers)
    product_id = product.json().get("preset", product.json()).get("id")
    checkout_id = _unique("chk-tz")
    response = client.post(
        "/api/checkout",
        json={"checkout_id": checkout_id, "amount_paid": 0,
              "items": [{"inventory_item_id": product_id, "quantity": 1, "checkout_line_id": "line-1"}]},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    with get_db() as db:
        row = dict(db.execute("SELECT entry_date, date FROM income WHERE checkout_id = ?", (checkout_id,)).fetchone())
    assert row["entry_date"] == "2026-12-05"
    assert row["date"] == "2026-12-05 12:30 AM"


def test_the_dashboard_today_and_month_are_lagos_time(lagos_half_past_midnight, client, signed_in):
    body = client.get("/api/dashboard", headers={"X-CSRFToken": signed_in[1]}).json()
    assert body["today"] == "2026-12-05"
    assert body["current_month"] == "2026-12"


def test_the_reminder_counts_a_sale_made_at_half_past_midnight_as_recorded_today(lagos_half_past_midnight):
    user_id, _ = make_user()
    _add_sale(user_id, _unique("REC-REMIND"), day="2026-12-05")
    with get_db() as db:
        assert reminders.recorded_today(db, user_id, "2026-12-05") is True
        db.execute(
            "INSERT INTO whatsapp_reminders (user_id, phone_e164, enabled, send_hour, updated_at, verified_at) "
            "VALUES (?, '+2348031234599', 1, 20, '2026-12-04', '2026-12-04')",
            (user_id,),
        )
        db.commit()
    # 20:30 in Lagos on 5 December, when the reminder is due: the sale means no reminder.
    result = reminders.run_due(now=datetime(2026, 12, 5, 19, 30, tzinfo=timezone.utc))
    assert result["skipped_recorded"] >= 1
    with get_db() as db:
        sends = db.execute("SELECT COUNT(*) AS n FROM reminder_sends WHERE user_id = ?", (user_id,)).fetchone()
    assert dict(sends)["n"] == 0


def test_the_history_cutoff_counts_days_in_lagos(lagos_half_past_midnight, monkeypatch):
    monkeypatch.setattr(subscriptions, "entitlements", lambda user_id, now=None: {"history_days": 30})
    assert subscriptions.history_cutoff("any-user") == "2026-11-05"


# --- 4. sync-sales: rejected sales come back with a reason ---------------------------

def test_a_sync_with_two_bad_sales_saves_the_good_one_and_reports_both(client, signed_in):
    headers = {"X-CSRFToken": signed_in[1]}
    user_id = signed_in[0]
    good_receipt = _unique("REC-SYNC-OK")
    bad_name = {"description": "", "total_value": 500, "amount_paid": 0, "receipt_id": _unique("REC-SYNC-NAME")}
    good = {"description": "Bread", "total_value": 500, "amount_paid": 500, "receipt_id": good_receipt}
    bad_paid = {"description": "Tea", "total_value": 100, "amount_paid": 300, "receipt_id": _unique("REC-SYNC-PAID")}
    response = client.post("/api/sync-sales", json={"sales": [bad_name, good, bad_paid]}, headers=headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["count"] == 1
    assert [r["index"] for r in body["rejected"]] == [0, 2]
    assert body["rejected"][0]["receipt_id"] == bad_name["receipt_id"]
    assert "item name" in body["rejected"][0]["reason"]
    assert body["rejected"][1]["receipt_id"] == bad_paid["receipt_id"]
    assert "more than the total" in body["rejected"][1]["reason"]
    with get_db() as db:
        saved = db.execute("SELECT COUNT(*) AS n FROM income WHERE user_id = ? AND receipt_id = ?", (user_id, good_receipt)).fetchone()
    assert dict(saved)["n"] == 1


# --- 5. client address behind Render's proxy ----------------------------------------

def _request(xff=None, peer="10.9.9.9"):
    headers = {"x-forwarded-for": xff} if xff is not None else {}
    return SimpleNamespace(headers=headers, client=SimpleNamespace(host=peer))


def test_the_right_most_forwarded_address_is_the_client(monkeypatch):
    monkeypatch.delenv("TRUSTED_PROXY_HOPS", raising=False)
    from api.client_ip import client_ip

    assert client_ip(_request("6.6.6.6, 203.0.113.7")) == "203.0.113.7"


def test_the_hop_count_is_read_from_the_right(monkeypatch):
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "2")
    from api.client_ip import client_ip

    assert client_ip(_request("9.9.9.9, 198.51.100.4, 203.0.113.7")) == "198.51.100.4"


def test_without_a_forwarded_header_the_direct_peer_is_used(monkeypatch):
    monkeypatch.delenv("TRUSTED_PROXY_HOPS", raising=False)
    from api.client_ip import client_ip

    assert client_ip(_request(None, "10.0.0.5")) == "10.0.0.5"
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "3")
    assert client_ip(_request("1.2.3.4", "10.0.0.5")) == "10.0.0.5"  # fewer entries than hops


def test_a_spoofed_left_most_entry_does_not_change_the_address_used_for_sign_in_limits(monkeypatch):
    monkeypatch.delenv("TRUSTED_PROXY_HOPS", raising=False)
    monkeypatch.setattr(core, "LOGIN_IP_MAX_ATTEMPTS", 2)
    client = new_client()

    def wrong_password(spoof, real):
        token = csrf_token(client)
        return client.post(
            "/api/login",
            json={"email": f"nobody-{uuid.uuid4().hex[:6]}@example.com", "password": "Wrong1234"},
            headers={"X-CSRFToken": token, "X-Forwarded-For": f"{spoof}, {real}"},
        )

    real = "198.51.100.9"
    wrong_password("1.1.1.1", real)
    wrong_password("2.2.2.2", real)
    locked = wrong_password("3.3.3.3", real)
    assert locked.status_code == 429


def test_two_real_addresses_are_counted_separately(monkeypatch):
    monkeypatch.delenv("TRUSTED_PROXY_HOPS", raising=False)
    monkeypatch.setattr(core, "LOGIN_IP_MAX_ATTEMPTS", 2)
    client = new_client()

    def wrong_password(real):
        token = csrf_token(client)
        return client.post(
            "/api/login",
            json={"email": f"nobody-{uuid.uuid4().hex[:6]}@example.com", "password": "Wrong1234"},
            headers={"X-CSRFToken": token, "X-Forwarded-For": real},
        )

    wrong_password("198.51.100.21")
    wrong_password("198.51.100.21")
    assert wrong_password("198.51.100.21").status_code == 429
    assert wrong_password("198.51.100.22").status_code == 401


# --- 6. PIN emails: daily caps per email and per address ----------------------------

@pytest.fixture
def pins_sent_instantly(monkeypatch):
    monkeypatch.setattr(core, "OTP_RESEND_SECONDS", 0)
    monkeypatch.setattr(core, "send_otp_email", lambda to, code, subject_type="Email Verification": (True, "sent", True))


def test_an_email_gets_five_pins_a_day_for_each_purpose(pins_sent_instantly):
    email = f"{_unique('pins')}@example.com"
    for index in range(5):
        sent, _, status, _ = core.send_and_store_otp(email, "reset", None, "Password Reset", address=f"10.2.0.{index}")
        assert sent and status == 200
    sent, message, status, _ = core.send_and_store_otp(email, "reset", None, "Password Reset", address="10.2.0.9")
    assert not sent and status == 429
    assert message == core.EMAIL_SEND_LIMIT_MESSAGE
    other_purpose, _, _, _ = core.send_and_store_otp(email, "register", None, "Email Verification", address="10.2.0.10")
    assert other_purpose is True


def test_an_address_gets_twenty_pins_a_day_across_emails(pins_sent_instantly):
    address = "10.3.3.3"
    for _ in range(20):
        sent, _, _, _ = core.send_and_store_otp(f"{_unique('many')}@example.com", "reset", None, "Password Reset", address=address)
        assert sent
    sent, message, status, _ = core.send_and_store_otp(f"{_unique('many')}@example.com", "reset", None, "Password Reset", address=address)
    assert not sent and status == 429
    assert message == core.IP_SEND_LIMIT_MESSAGE


def test_a_forgot_password_request_past_the_limit_gets_the_generic_answer(pins_sent_instantly, client, signed_in):
    user_id, email = make_user()
    for index in range(5):
        core.send_and_store_otp(email, "reset", None, "Password Reset", address=f"10.4.0.{index}")
    response = client.post("/api/forgot-password/request", json={"email": email}, headers={"X-CSRFToken": signed_in[1]})
    assert response.status_code == 200, response.text
    assert response.json()["message"] == core.GENERIC_RESET_MESSAGE


def test_a_registration_pin_past_the_limit_says_so_in_plain_words(pins_sent_instantly, client, signed_in):
    email = f"{_unique('signup')}@example.com"
    for index in range(5):
        core.send_and_store_otp(email, "register", "{}", "Email Verification", address=f"10.5.0.{index}")
    response = client.post(
        "/api/register/request",
        json={"email": email, "first_name": "Ada", "last_name": "Test", "password": "Passw0rd1",
              "confirm_password": "Passw0rd1", "privacy_accepted": True},
        headers={"X-CSRFToken": signed_in[1]},
    )
    assert response.status_code == 429
    assert response.json()["message"] == core.EMAIL_SEND_LIMIT_MESSAGE


# --- 7. staff updates: nothing changes unless everything is valid -------------------

def test_a_role_change_with_an_empty_name_is_refused_and_the_role_is_unchanged():
    _, owner, headers = owner_client()
    created, _ = add_staff(owner, headers, role="sales")
    staff_id = created.json()["id"]
    response = owner.put(f"/api/staff/{staff_id}", json={"role": "inventory", "name": "   "}, headers=headers)
    assert response.status_code == 400
    with get_db() as db:
        role = dict(db.execute("SELECT role FROM staff_members WHERE user_id = ?", (staff_id,)).fetchone())["role"]
    assert role == "sales"


def test_a_role_change_with_a_weak_password_is_refused_and_the_role_is_unchanged():
    _, owner, headers = owner_client()
    created, _ = add_staff(owner, headers, role="sales")
    staff_id = created.json()["id"]
    response = owner.put(f"/api/staff/{staff_id}", json={"role": "inventory", "password": "short"}, headers=headers)
    assert response.status_code == 400
    with get_db() as db:
        role = dict(db.execute("SELECT role FROM staff_members WHERE user_id = ?", (staff_id,)).fetchone())["role"]
    assert role == "sales"


# --- 8. orphan clean-up is a one-time migration --------------------------------------

def _orphan_expense(user_id):
    with get_db() as db:
        db.execute(
            "INSERT INTO expenses (user_id, amount, category, description, date, entry_date) "
            "VALUES (?, 100, 'Others', 'orphan', '2026-12-01 09:00 AM', '2026-12-01')",
            (user_id,),
        )
        db.commit()


def _delete_orphans(user_id):
    with get_db() as db:
        db.execute("DELETE FROM expenses WHERE user_id = ?", (user_id,))
        db.commit()


def _orphan_count(user_id):
    with get_db() as db:
        return dict(db.execute("SELECT COUNT(*) AS n FROM expenses WHERE user_id = ?", (user_id,)).fetchone())["n"]


def test_a_start_with_the_migration_recorded_does_not_delete_orphans():
    ghost = _unique("ghost")
    _orphan_expense(ghost)
    try:
        init_db()
        assert _orphan_count(ghost) == 1
    finally:
        _delete_orphans(ghost)


def test_the_orphan_migration_deletes_once_and_logs_the_count(caplog):
    first_ghost = _unique("ghost")
    _orphan_expense(first_ghost)
    with get_db() as db:
        db.execute("DELETE FROM schema_migrations WHERE version = '0021_remove_orphans'")
        db.commit()
    with caplog.at_level("INFO", logger="solobiz.migrations"):
        init_db()
    assert _orphan_count(first_ghost) == 0
    assert any("orphan row(s) found in expenses" in record.getMessage() for record in caplog.records)

    second_ghost = _unique("ghost")
    _orphan_expense(second_ghost)
    try:
        init_db()  # a second start: the migration is recorded, so nothing is deleted
        assert _orphan_count(second_ghost) == 1
    finally:
        _delete_orphans(second_ghost)


def test_a_table_whose_user_id_type_differs_from_users_is_skipped(monkeypatch):
    with get_db() as db:
        db.execute("CREATE TABLE IF NOT EXISTS legacy_rows (id INTEGER PRIMARY KEY, user_id INTEGER, note TEXT)")
        db.execute("INSERT INTO legacy_rows (user_id, note) VALUES (424242, 'orphan by number')")
        db.commit()
    monkeypatch.setattr(database, "ORPHAN_TABLES", ("legacy_rows",))
    try:
        database._remove_orphans()
        with get_db() as db:
            remaining = dict(db.execute("SELECT COUNT(*) AS n FROM legacy_rows WHERE user_id = 424242").fetchone())["n"]
        assert remaining == 1
    finally:
        with get_db() as db:
            db.execute("DROP TABLE IF EXISTS legacy_rows")
            db.commit()


# --- 9. WhatsApp reminder numbers are verified with a code first --------------------

REMINDER_ENV = {
    "WHATSAPP_TOKEN": "test-token", "WHATSAPP_PHONE_NUMBER_ID": "1234567890",
    "WHATSAPP_TEMPLATE_NAME": "solobiz_daily_reminder", "WHATSAPP_TEMPLATE_LANG": "en_US",
    "REMINDER_CRON_SECRET": "cron-secret-for-tests-0123456789",
}


class _MetaRecorder:
    def __init__(self):
        self.calls = []

    def __call__(self, url, headers, payload):
        self.calls.append(payload)
        return 200, {"messages": [{"id": f"wamid.MEDIUM{len(self.calls)}"}]}


@pytest.fixture
def whatsapp(monkeypatch):
    for name, value in REMINDER_ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(reminders.time, "sleep", lambda seconds: None)
    meta = _MetaRecorder()
    monkeypatch.setattr(reminders, "_post", meta)
    return meta


def _code_from(payload):
    return payload["template"]["components"][0]["parameters"][0]["text"]


def _messages_to(meta, phone):
    digits = phone.lstrip("+")
    return [c for c in meta.calls if c["to"] == digits and c["template"]["name"] == "solobiz_daily_reminder"]


def _only(user_id):
    with get_db() as db:
        db.execute("UPDATE whatsapp_reminders SET enabled = 0 WHERE user_id <> ?", (str(user_id),))
        db.commit()


def _save(client, headers, enabled=True, phone="0803 123 4567", send_hour=20):
    return client.put("/api/reminders/whatsapp", json={"phone": phone, "send_hour": send_hour, "enabled": enabled}, headers=headers)


def _verify(client, headers, code):
    return client.post("/api/reminders/whatsapp/verify", json={"code": code}, headers=headers)


def test_the_verification_code_uses_the_authentication_template_with_copy_code(client, signed_in, whatsapp):
    headers = {"X-CSRFToken": signed_in[1]}
    response = _save(client, headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["needs_code"] is True
    assert body["enabled"] is False and body["verified"] is False
    code_message = whatsapp.calls[-1]
    assert code_message["template"]["name"] == "solobiz_verify_code"
    assert code_message["template"]["language"]["code"] == "en_US"
    code = _code_from(code_message)
    assert len(code) == 6 and code.isdigit()
    button = code_message["template"]["components"][1]
    assert button["type"] == "button" and button["sub_type"] == "url" and button["parameters"][0]["text"] == code


def test_unverified_numbers_get_no_reminders(client, signed_in, whatsapp):
    user_id, headers = signed_in[0], {"X-CSRFToken": signed_in[1]}
    _only(user_id)
    _save(client, headers, enabled=True)
    result = reminders.run_due(now=datetime(2026, 12, 3, 19, 30, tzinfo=timezone.utc))  # 20:30 Lagos
    assert result["sent_whatsapp"] == 0
    assert _messages_to(whatsapp, "+2348031234567") == []


def test_a_number_enabled_before_verification_existed_gets_no_reminders(whatsapp):
    user_id, _ = make_user()
    with get_db() as db:
        db.execute(
            "INSERT INTO whatsapp_reminders (user_id, phone_e164, enabled, send_hour, updated_at) "
            "VALUES (?, '+2348031234577', 1, 20, '2026-12-01')",
            (user_id,),
        )
        db.commit()
    _only(user_id)
    reminders.run_due(now=datetime(2026, 12, 3, 19, 30, tzinfo=timezone.utc))
    assert _messages_to(whatsapp, "+2348031234577") == []


def test_a_wrong_code_is_refused_and_the_number_stays_unverified(client, signed_in, whatsapp):
    headers = {"X-CSRFToken": signed_in[1]}
    _save(client, headers, enabled=True)
    real = _code_from(whatsapp.calls[-1])
    wrong = "000000" if real != "000000" else "111111"
    response = _verify(client, headers, wrong)
    assert response.status_code == 400
    assert response.json()["status"] == "error"
    assert client.get("/api/reminders/whatsapp", headers=headers).json()["verified"] is False


def test_the_right_code_verifies_the_number_and_turns_the_reminder_on(client, signed_in, whatsapp):
    user_id, headers = signed_in[0], {"X-CSRFToken": signed_in[1]}
    _only(user_id)
    _save(client, headers, enabled=True, send_hour=19)
    code = _code_from(whatsapp.calls[-1])
    response = _verify(client, headers, code)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["verified"] is True and body["enabled"] is True
    whatsapp.calls.clear()
    reminders.run_due(now=datetime(2026, 12, 3, 18, 30, tzinfo=timezone.utc))  # 19:30 Lagos
    assert len(_messages_to(whatsapp, "+2348031234567")) == 1


def test_five_wrong_guesses_end_the_code(client, signed_in, whatsapp):
    headers = {"X-CSRFToken": signed_in[1]}
    _save(client, headers, enabled=True)
    real = _code_from(whatsapp.calls[-1])
    wrong = "000000" if real != "000000" else "111111"
    for _ in range(5):
        _verify(client, headers, wrong)
    response = _verify(client, headers, real)
    assert response.status_code == 400
    assert client.get("/api/reminders/whatsapp", headers=headers).json()["verified"] is False


# --- Behind the proxy: public links are https on the hosted site ---------------------

def test_the_sitemap_of_a_business_site_is_https_on_the_hosted_site(client, signed_in, monkeypatch):
    headers = {"X-CSRFToken": signed_in[1]}
    monkeypatch.setenv("SITE_SUBDOMAINS", "1")
    monkeypatch.setattr(pages, "settings", dataclasses.replace(settings, is_hosted=True))
    slug = _unique("shop").replace("_", "").lower()[:20]
    make_profile(signed_in[0], name="Shop", slug=slug)
    add_product(client, headers, "Cap", 1500)
    assert save(client, headers, tagline="Hats").status_code == 200
    assert client.post("/api/website/publish", headers=headers).status_code == 200
    robots = client.get("/robots.txt", base_url=host(slug))
    assert robots.status_code == 200
    assert f"Sitemap: https://{slug}.solobiz.dev/sitemap.xml" in robots.text
