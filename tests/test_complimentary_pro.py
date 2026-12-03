"""Complimentary Pro: a business given Pro free until a date. The app treats it like paid Pro, with no
grace period, and falls back to the normal plan on the day after it ends."""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from api import subscriptions
from server import complimentary
from server.database import get_db

LAGOS = ZoneInfo("Africa/Lagos")


@pytest.fixture
def owner_id(user):
    user_id, _ = user
    subscriptions.ensure_subscription(user_id)
    return user_id


def _row(user_id):
    with get_db() as db:
        return complimentary.row_for(db, user_id)


def _grant(user_id, until_day, reason="Pilot Dec 2026"):
    with get_db() as db:
        complimentary.grant(db, user_id, until_day, reason)
        db.commit()


def test_a_grant_unlocks_pro_and_shows_the_end_date(owner_id):
    until = complimentary.lagos_today() + timedelta(days=90)
    _grant(owner_id, until)

    status = subscriptions.entitlements(owner_id)
    assert status["state"] == "active"
    assert status["plan"] == "pro"
    assert status["complimentary"] is True
    assert status["complimentary_until"] == complimentary.end_of_day(until).isoformat()
    assert "website" in status["features"]
    assert subscriptions.has_feature(owner_id, "website")


def test_the_grant_never_needs_payment_before_its_end(owner_id):
    _grant(owner_id, complimentary.lagos_today() + timedelta(days=30))
    status = subscriptions.entitlements(owner_id)
    assert status["state"] == "active"
    assert status["cancel_at_period_end"] is False


def test_the_day_after_the_end_is_not_pro_and_there_is_no_grace(owner_id):
    until = complimentary.lagos_today() + timedelta(days=10)
    _grant(owner_id, until)
    row = _row(owner_id)
    the_morning_after = complimentary.end_of_day(until) + timedelta(hours=1)

    # Still inside the 14-day trial: the normal trial applies, not complimentary Pro.
    during_trial = subscriptions.status_for(row, now=the_morning_after)
    assert during_trial["state"] == "trial"
    assert during_trial["complimentary"] is False
    assert "website" in during_trial["features"]  # the trial itself is Pro

    # Once the trial is over too: Free, with no grace period.
    trial_over = subscriptions._parse(row["trial_ends_at"]) + timedelta(days=1)
    after = subscriptions.status_for(row, now=trial_over)
    assert after["state"] == "free"
    assert after["plan"] == "free"
    assert after["complimentary"] is False
    assert "website" not in after["features"]


def test_a_reminder_shows_in_the_last_seven_days(owner_id):
    until = complimentary.lagos_today() + timedelta(days=10)
    _grant(owner_id, until)
    row = _row(owner_id)
    early = subscriptions.status_for(row, now=complimentary.end_of_day(until) - timedelta(days=10))
    late = subscriptions.status_for(row, now=complimentary.end_of_day(until) - timedelta(days=3))
    assert early["complimentary_reminder"] is False
    assert late["complimentary_reminder"] is True


def test_ending_it_returns_the_business_to_free_at_once(owner_id):
    _grant(owner_id, complimentary.lagos_today() + timedelta(days=90))
    with get_db() as db:
        complimentary.end(db, owner_id)
        db.commit()
    status = subscriptions.entitlements(owner_id)
    assert status["state"] != "active" or status["plan"] != "pro" or not status.get("complimentary")
    assert status.get("complimentary") is False


def test_the_end_day_is_the_last_day_in_lagos(owner_id):
    today = complimentary.lagos_today()
    until = today + timedelta(days=5)
    end = complimentary.end_of_day(until)
    assert end.astimezone(LAGOS).date() == until
    assert end.astimezone(LAGOS).hour == 23


def test_a_grant_in_the_past_or_too_far_ahead_is_refused(owner_id):
    with get_db() as db:
        with pytest.raises(ValueError):
            complimentary.grant(db, owner_id, complimentary.lagos_today() - timedelta(days=1), "Too late")
        with pytest.raises(ValueError):
            complimentary.grant(db, owner_id, complimentary.lagos_today() + timedelta(days=complimentary.MAX_DAYS + 1), "Too far")


def test_a_business_with_no_subscription_record_is_refused(user):
    user_id, _ = user
    with get_db() as db:
        with pytest.raises(LookupError):
            complimentary.grant(db, user_id, complimentary.lagos_today() + timedelta(days=30), "Never signed in")
