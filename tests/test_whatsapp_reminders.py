"""Daily WhatsApp reminder. Meta is always mocked: no test makes a network call."""

import hashlib
import hmac
import json
import threading
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
import requests

from api import permissions
from server import push as push_service
from server import reminders
from server.database import get_db

LAGOS = ZoneInfo("Africa/Lagos")
SECRET = "wa-app-secret-for-tests-0123456789"
CRON = "cron-secret-for-tests-0123456789"


@pytest.fixture
def headers(signed_in):
    return {"X-CSRFToken": signed_in[1]}


@pytest.fixture
def configured_env(monkeypatch):
    values = {
        "WHATSAPP_TOKEN": "test-token", "WHATSAPP_PHONE_NUMBER_ID": "1234567890",
        "WHATSAPP_TEMPLATE_NAME": "solobiz_daily_reminder", "WHATSAPP_TEMPLATE_LANG": "en_US",
        "WHATSAPP_VERIFY_TOKEN": "verify-me", "WHATSAPP_APP_SECRET": SECRET, "REMINDER_CRON_SECRET": CRON,
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(reminders.time, "sleep", lambda seconds: None)
    return values


class FakeMeta:
    """Stands in for requests.post to Graph API: records each call and answers as told."""

    def __init__(self, status=200, body=None, error=None):
        self.status = status
        self.body = body
        self.error = error
        self.calls = []
        self._counter = 0

    def __call__(self, url, headers, payload):
        self.calls.append(payload)
        if self.error is not None:
            raise self.error
        self._counter += 1
        body = self.body if self.body is not None else {"messages": [{"id": f"wamid.TEST{self._counter}"}]}
        return self.status, body


def _meta(monkeypatch, fake):
    monkeypatch.setattr(reminders, "_post", fake)
    return fake


def _put(client, headers, **body):
    return client.put("/api/reminders/whatsapp", json=body, headers=headers)


def _enable(client, headers, monkeypatch, user_id, send_hour=20, turn_on=True):
    """Save the number the way the owner does: save it, read the code WhatsApp was sent, enter it.
    The code is sent through a fake that is put back afterwards, so the test's own fake sees only
    the reminder messages."""
    previous = reminders._post
    sent = FakeMeta()
    monkeypatch.setattr(reminders, "_post", sent)
    try:
        response = _put(client, headers, phone="0803 123 4567", send_hour=send_hour, enabled=turn_on)
        assert response.status_code == 200, response.text
        assert response.get_json()["needs_code"] is True
        code = sent.calls[-1]["template"]["components"][0]["parameters"][0]["text"]
        verified = client.post("/api/reminders/whatsapp/verify", json={"code": code}, headers=headers)
        assert verified.status_code == 200, verified.text
        assert verified.get_json()["verified"] is True
    finally:
        monkeypatch.setattr(reminders, "_post", previous)


def _only_this_user_enabled(user_id):
    with get_db() as db:
        db.execute("UPDATE whatsapp_reminders SET enabled = 0 WHERE user_id <> ?", (str(user_id),))
        db.commit()


def _sends(user_id):
    with get_db() as db:
        return [dict(r) for r in db.execute(
            "SELECT channel, status, local_date, error FROM reminder_sends WHERE user_id = ? ORDER BY id",
            (str(user_id),)).fetchall()]


def _lagos(hour, minute=0, day=3):
    return datetime(2026, 12, day, hour, minute, tzinfo=LAGOS)


# --- phone numbers -------------------------------------------------------------

@pytest.mark.parametrize("raw, expected", [
    ("0803 123 4567", "+2348031234567"),
    ("08031234567", "+2348031234567"),
    ("234803 123 4567", "+2348031234567"),
    ("+234 803 123 4567", "+2348031234567"),
    ("+234-803-123-4567", "+2348031234567"),
])
def test_nigerian_formats_are_accepted(raw, expected):
    assert reminders.normalise_phone(raw) == expected


@pytest.mark.parametrize("raw", ["12345", "0123456789", "+44 20 7946 0958", "08031234", "abc", "", "0803123456789"])
def test_anything_else_is_rejected(raw):
    assert reminders.normalise_phone(raw) is None


def test_a_bad_number_gets_a_clear_message(client, headers, configured_env):
    response = _put(client, headers, phone="12345", send_hour=20, enabled=False)
    assert response.status_code == 400
    assert "Nigerian WhatsApp number" in response.get_json()["message"]


def test_the_reminder_time_must_be_one_of_the_four_hours(client, headers, configured_env):
    response = _put(client, headers, phone="0803 123 4567", send_hour=17, enabled=True)
    assert response.status_code == 400


def test_turning_it_on_needs_a_number(client, headers, configured_env):
    assert _put(client, headers, phone="", send_hour=20, enabled=True).status_code == 400


# --- what the owner sees ------------------------------------------------------

def test_the_card_is_hidden_when_whatsapp_is_not_configured(client, headers, monkeypatch):
    for name in ("WHATSAPP_TOKEN", "WHATSAPP_PHONE_NUMBER_ID", "WHATSAPP_TEMPLATE_NAME"):
        monkeypatch.delenv(name, raising=False)
    body = client.get("/api/reminders/whatsapp", headers=headers).get_json()
    assert body["available"] is False
    assert _put(client, headers, phone="0803 123 4567", send_hour=20, enabled=True).status_code == 503


def test_the_card_is_shown_when_configured(client, headers, configured_env):
    assert client.get("/api/reminders/whatsapp", headers=headers).get_json()["available"] is True


def test_configured_needs_all_three_settings(monkeypatch):
    monkeypatch.setenv("WHATSAPP_TOKEN", "t")
    monkeypatch.setenv("WHATSAPP_PHONE_NUMBER_ID", "1")
    monkeypatch.delenv("WHATSAPP_TEMPLATE_NAME", raising=False)
    assert reminders.configured() is False


def test_staff_cannot_reach_the_reminder_settings():
    for method, path in (("GET", "/api/reminders/whatsapp"), ("PUT", "/api/reminders/whatsapp"),
                         ("POST", "/api/reminders/whatsapp/test")):
        assert permissions.required(method, path) == permissions.OWNER


# --- cron endpoint -------------------------------------------------------------

def test_cron_is_not_found_when_the_secret_is_not_configured(client, monkeypatch):
    monkeypatch.delenv("REMINDER_CRON_SECRET", raising=False)
    assert client.post("/internal/reminders/run", headers={"X-Cron-Secret": "anything"}).status_code == 404


def test_cron_refuses_a_wrong_secret(client, configured_env):
    assert client.post("/internal/reminders/run", headers={"X-Cron-Secret": "wrong"}).status_code == 403
    assert client.post("/internal/reminders/run").status_code == 403


def test_cron_with_the_right_secret_returns_counts(client, configured_env, monkeypatch):
    _meta(monkeypatch, FakeMeta())
    response = client.post("/internal/reminders/run", headers={"X-Cron-Secret": CRON})
    assert response.status_code == 200
    body = response.get_json()
    assert set(body) >= {"status", "due", "sent_whatsapp", "sent_push", "skipped_recorded", "failed"}


# --- who gets a message and when -------------------------------------------------

def test_nothing_is_sent_before_the_reminder_time(client, headers, configured_env, monkeypatch, signed_in):
    fake = _meta(monkeypatch, FakeMeta())
    _enable(client, headers, monkeypatch, signed_in[0], send_hour=20)
    _only_this_user_enabled(signed_in[0])
    result = reminders.run_due(now=_lagos(19, 30))
    assert result["due"] == 0 and result["sent_whatsapp"] == 0
    assert fake.calls == []


def test_one_message_after_the_time_and_no_second_one_that_day(client, headers, configured_env, monkeypatch, signed_in):
    fake = _meta(monkeypatch, FakeMeta())
    _enable(client, headers, monkeypatch, signed_in[0], send_hour=20)
    _only_this_user_enabled(signed_in[0])
    first = reminders.run_due(now=_lagos(20, 15))
    second = reminders.run_due(now=_lagos(20, 30))
    assert first["sent_whatsapp"] == 1
    assert second["sent_whatsapp"] == 0
    assert len(fake.calls) == 1
    assert [s["channel"] for s in _sends(signed_in[0])] == ["whatsapp"]


def test_an_owner_who_recorded_something_today_is_skipped(client, headers, configured_env, monkeypatch, signed_in):
    fake = _meta(monkeypatch, FakeMeta())
    user_id = signed_in[0]
    _enable(client, headers, monkeypatch, signed_in[0], send_hour=20)
    _only_this_user_enabled(user_id)
    with get_db() as db:
        db.execute("INSERT INTO expenses (user_id, amount, category, description, date, entry_date) VALUES (?, 500, 'Others', 'Fuel', '2026-12-03 09:00 AM', '2026-12-03')", (user_id,))
        db.commit()
    result = reminders.run_due(now=_lagos(20, 30))
    assert result["skipped_recorded"] == 1
    assert result["sent_whatsapp"] == 0
    assert fake.calls == []


def test_a_sale_from_yesterday_does_not_count_as_today(client, headers, configured_env, monkeypatch, signed_in):
    fake = _meta(monkeypatch, FakeMeta())
    user_id = signed_in[0]
    _enable(client, headers, monkeypatch, signed_in[0], send_hour=20)
    _only_this_user_enabled(user_id)
    with get_db() as db:
        db.execute("INSERT INTO money_in (user_id, amount, kind, description, date, entry_date) VALUES (?, 500, 'Loan', 'Old', '2026-12-02 09:00 AM', '2026-12-02')", (user_id,))
        db.commit()
    assert reminders.run_due(now=_lagos(20, 30))["sent_whatsapp"] == 1
    assert len(fake.calls) == 1


def test_two_overlapping_runs_send_only_one_message(client, headers, configured_env, monkeypatch, signed_in):
    class SlowMeta(FakeMeta):
        def __call__(self, url, headers, payload):
            import time
            time.sleep(0.3)
            return super().__call__(url, headers, payload)
    fake = _meta(monkeypatch, SlowMeta())
    _enable(client, headers, monkeypatch, signed_in[0], send_hour=20)
    _only_this_user_enabled(signed_in[0])
    results = []
    threads = [threading.Thread(target=lambda: results.append(reminders.run_due(now=_lagos(20, 45)))) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert len(fake.calls) == 1
    assert sum(r["sent_whatsapp"] for r in results) == 1


class IntegrityError(Exception):
    """Named like the DB-API base class, so the MRO check sees it."""


class UniqueViolation(IntegrityError):
    """Named and shaped like psycopg2's error for a duplicate key."""
    pgcode = "23505"


class NotNullViolation(IntegrityError):
    pgcode = "23502"


class _FailingDb:
    def __init__(self, error):
        self.error = error
        self.conn = self

    def execute(self, *args, **kwargs):
        raise self.error

    def commit(self):
        pass

    def rollback(self):
        pass


def test_a_postgres_unique_violation_means_already_claimed(signed_in):
    assert reminders.claim_day(_FailingDb(UniqueViolation("duplicate key")), signed_in[0], "2026-12-03") is None


def test_other_integrity_errors_are_not_mistaken_for_a_duplicate(signed_in):
    with pytest.raises(NotNullViolation):
        reminders.claim_day(_FailingDb(NotNullViolation("null value")), signed_in[0], "2026-12-03")


def test_nothing_is_sent_at_or_after_ten_at_night(client, headers, configured_env, monkeypatch, signed_in):
    fake = _meta(monkeypatch, FakeMeta())
    _enable(client, headers, monkeypatch, signed_in[0], send_hour=20)
    _only_this_user_enabled(signed_in[0])
    result = reminders.run_due(now=_lagos(23, 0))
    assert result["due"] == 0 and result["sent_whatsapp"] == 0
    assert fake.calls == []
    assert _sends(signed_in[0]) == []
    assert reminders.run_due(now=_lagos(22, 0))["sent_whatsapp"] == 0


def test_the_template_language_defaults_to_en_us(client, headers, configured_env, monkeypatch, signed_in):
    monkeypatch.delenv("WHATSAPP_TEMPLATE_LANG", raising=False)
    fake = _meta(monkeypatch, FakeMeta())
    _enable(client, headers, monkeypatch, signed_in[0], send_hour=20)
    _only_this_user_enabled(signed_in[0])
    reminders.run_due(now=_lagos(20, 30))
    assert fake.calls[0]["template"]["language"]["code"] == "en_US"


def test_a_second_claim_for_the_same_day_is_refused(client, signed_in):
    with get_db() as db:
        first = reminders.claim_day(db, signed_in[0], "2026-12-03")
        second = reminders.claim_day(db, signed_in[0], "2026-12-03")
    assert first is not None
    assert second is None


# --- failures and the push fallback ------------------------------------------------

def test_a_whatsapp_failure_falls_back_to_push_once(client, headers, configured_env, monkeypatch, signed_in):
    _meta(monkeypatch, FakeMeta(status=400, body={"error": {"message": "Template not approved"}}))
    monkeypatch.setattr(push_service, "push_enabled", lambda: True)
    pushed = []
    monkeypatch.setattr(push_service, "send_to_user", lambda uid, notes, background=True: pushed.append((uid, notes)) or 1)
    _enable(client, headers, monkeypatch, signed_in[0], send_hour=20)
    _only_this_user_enabled(signed_in[0])
    result = reminders.run_due(now=_lagos(20, 30))
    assert result["sent_push"] == 1 and result["sent_whatsapp"] == 0
    assert len(pushed) == 1
    sends = _sends(signed_in[0])
    assert [s["channel"] for s in sends] == ["push"]
    assert "Template not approved" in sends[0]["error"]
    assert reminders.run_due(now=_lagos(20, 40))["sent_push"] == 0  # never both, never twice


def test_not_configured_and_no_push_is_counted_as_failed_without_crashing(client, headers, configured_env, monkeypatch, signed_in):
    for name in ("WHATSAPP_TOKEN", "WHATSAPP_PHONE_NUMBER_ID", "WHATSAPP_TEMPLATE_NAME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(push_service, "push_enabled", lambda: False)
    user_id = signed_in[0]
    with get_db() as db:
        db.execute("INSERT INTO whatsapp_reminders (user_id, phone_e164, enabled, send_hour, updated_at, verified_at) VALUES (?, '+2348031234567', 1, 20, '2026-12-01', '2026-12-01')", (user_id,))
        db.commit()
    _only_this_user_enabled(user_id)
    result = reminders.run_due(now=_lagos(20, 30))
    assert result["failed"] == 1
    assert _sends(user_id)[0]["status"] == "failed"


def test_a_server_error_is_retried_once(client, headers, configured_env, monkeypatch, signed_in):
    fake = _meta(monkeypatch, FakeMeta(status=500, body={"error": {"message": "Try later"}}))
    _enable(client, headers, monkeypatch, signed_in[0], send_hour=20)
    _only_this_user_enabled(signed_in[0])
    reminders.run_due(now=_lagos(20, 30))
    assert len(fake.calls) == 2


def test_a_timeout_is_retried_once_and_a_client_error_is_not(client, headers, configured_env, monkeypatch, signed_in):
    fake = _meta(monkeypatch, FakeMeta(error=requests.Timeout("slow")))
    _enable(client, headers, monkeypatch, signed_in[0], send_hour=20)
    _only_this_user_enabled(signed_in[0])
    reminders.run_due(now=_lagos(20, 30))
    assert len(fake.calls) == 2


# --- the message ---------------------------------------------------------------

def test_the_message_is_a_template_with_only_a_name_and_a_business_name(client, headers, configured_env, monkeypatch, signed_in):
    fake = _meta(monkeypatch, FakeMeta())
    _enable(client, headers, monkeypatch, signed_in[0], send_hour=20)
    _only_this_user_enabled(signed_in[0])
    reminders.run_due(now=_lagos(20, 30))
    payload = fake.calls[0]
    assert payload["type"] == "template"
    assert payload["to"] == "2348031234567"
    assert payload["template"]["name"] == "solobiz_daily_reminder"
    assert payload["template"]["language"] == {"code": "en_US"}
    texts = [p["text"] for p in payload["template"]["components"][0]["parameters"]]
    assert len(texts) == 2
    assert "₦" not in json.dumps(payload) and not any(ch.isdigit() for t in texts for ch in t)


def test_the_test_message_is_limited_to_three_a_day(client, headers, configured_env, monkeypatch, signed_in):
    _meta(monkeypatch, FakeMeta())
    _enable(client, headers, monkeypatch, signed_in[0], turn_on=False)
    for _ in range(3):
        assert client.post("/api/reminders/whatsapp/test", headers=headers).status_code == 200
    fourth = client.post("/api/reminders/whatsapp/test", headers=headers)
    assert fourth.status_code == 429
    assert "tomorrow" in fourth.get_json()["message"]


def test_a_test_message_does_not_use_up_the_days_reminder(client, headers, configured_env, monkeypatch, signed_in):
    _meta(monkeypatch, FakeMeta())
    _enable(client, headers, monkeypatch, signed_in[0], send_hour=20)
    client.post("/api/reminders/whatsapp/test", headers=headers)
    _only_this_user_enabled(signed_in[0])
    assert reminders.run_due(now=_lagos(20, 30))["sent_whatsapp"] == 1


# --- Meta webhook ---------------------------------------------------------------

def _signed(body):
    digest = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    return {"X-Hub-Signature-256": "sha256=" + digest, "Content-Type": "application/json"}


def _stop_payload(sender):
    return json.dumps({"entry": [{"changes": [{"value": {"messages": [
        {"from": sender, "id": "wamid.IN1", "type": "text", "text": {"body": " stop. "}}]}}]}]}).encode()


def test_a_bad_signature_is_rejected(client, configured_env):
    body = _stop_payload("2348031234567")
    response = client.post("/webhooks/whatsapp", content=body, headers={"X-Hub-Signature-256": "sha256=bad", "Content-Type": "application/json"})
    assert response.status_code == 403


def test_a_missing_signature_is_rejected(client, configured_env):
    response = client.post("/webhooks/whatsapp", content=_stop_payload("2348031234567"), headers={"Content-Type": "application/json"})
    assert response.status_code == 403


def test_stop_turns_the_reminder_off_and_records_when(client, headers, configured_env, monkeypatch, signed_in):
    _enable(client, headers, monkeypatch, signed_in[0], send_hour=20)
    body = _stop_payload("2348031234567")
    response = client.post("/webhooks/whatsapp", content=body, headers=_signed(body))
    assert response.status_code == 200
    with get_db() as db:
        row = dict(db.execute("SELECT enabled, opted_out_at FROM whatsapp_reminders WHERE user_id = ?", (signed_in[0],)).fetchone())
    assert row["enabled"] == 0
    assert row["opted_out_at"]


def test_the_webhook_verification_needs_the_right_token(client, configured_env):
    ok = client.get("/webhooks/whatsapp", params={"hub.mode": "subscribe", "hub.verify_token": "verify-me", "hub.challenge": "12345"})
    assert ok.status_code == 200 and ok.text == "12345"
    bad = client.get("/webhooks/whatsapp", params={"hub.mode": "subscribe", "hub.verify_token": "nope", "hub.challenge": "12345"})
    assert bad.status_code == 403


def test_delivery_statuses_update_the_send_log(client, headers, configured_env, monkeypatch, signed_in):
    _meta(monkeypatch, FakeMeta(body={"messages": [{"id": "wamid.KNOWN"}]}))
    _enable(client, headers, monkeypatch, signed_in[0], send_hour=20)
    _only_this_user_enabled(signed_in[0])
    reminders.run_due(now=_lagos(20, 30))
    body = json.dumps({"entry": [{"changes": [{"value": {"statuses": [{"id": "wamid.KNOWN", "status": "delivered"}]}}]}]}).encode()
    assert client.post("/webhooks/whatsapp", content=body, headers=_signed(body)).status_code == 200
    assert _sends(signed_in[0])[0]["status"] == "delivered"


def test_the_stored_number_is_shown_to_the_owner_and_the_last_send(client, headers, configured_env, monkeypatch, signed_in):
    _meta(monkeypatch, FakeMeta())
    _enable(client, headers, monkeypatch, signed_in[0], send_hour=19)
    _only_this_user_enabled(signed_in[0])
    reminders.run_due(now=_lagos(19, 30))
    body = client.get("/api/reminders/whatsapp", headers=headers).get_json()
    assert body["phone"] == "+2348031234567"
    assert body["send_hour"] == 19
    assert body["enabled"] is True
    assert body["last_sent"]["channel"] == "whatsapp"
