"""Complimentary Pro: Pro given free until a date, chosen by SoloBiz staff in the admin portal.

The date is the last day it applies, in Africa/Lagos. The grant is stored on the business's
subscription record, and api/subscriptions.py treats an active grant like paid Pro. There is no
grace period: the day after the end date the business is back on the normal plan.

This module has no web code, so both the app and the admin portal can use it.
"""

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

LAGOS = ZoneInfo("Africa/Lagos")
MAX_DAYS = 730          # a grant can run up to two years ahead
DEFAULT_DAYS = 90       # the admin form starts at today + 90
REMINDER_DAYS = 7       # the app reminds the business this many days before the end
MIN_REASON = 3
MAX_REASON = 200


def lagos_today(now=None):
    return (now or datetime.now(timezone.utc)).astimezone(LAGOS).date()


def lagos_day(stored: str) -> str:
    """The Lagos calendar day (YYYY-MM-DD) that a stored end-of-day instant falls on."""
    return datetime.fromisoformat(stored).astimezone(LAGOS).date().isoformat()


def end_of_day(day: date) -> datetime:
    """The last moment of `day` in Lagos, as an aware UTC time."""
    return datetime.combine(day, time(23, 59, 59), LAGOS).astimezone(timezone.utc)


def row_for(db, user_id):
    row = db.execute("SELECT * FROM subscriptions WHERE user_id = ?", (str(user_id),)).fetchone()
    return dict(row) if row else None


def grant(db, user_id, until_day: date, reason: str, granted_by=None, now=None):
    """Give Pro until the end of `until_day` (Lagos). Refuses a date that is not in the future, one too
    far ahead, a business with no subscription record yet, and a reason that is too short or too long.
    The caller commits."""
    today = lagos_today(now)
    if until_day <= today:
        raise ValueError("Choose a date after today.")
    if until_day > today + timedelta(days=MAX_DAYS):
        raise ValueError(f"Choose a date within {MAX_DAYS} days.")
    reason = (reason or "").strip()
    if not MIN_REASON <= len(reason) <= MAX_REASON:
        raise ValueError(f"Give a reason of {MIN_REASON} to {MAX_REASON} characters.")
    if row_for(db, user_id) is None:
        raise LookupError("This business has not signed in yet, so it has no subscription record. Ask them to sign in first.")
    stamp = (now or datetime.now(timezone.utc)).isoformat()
    db.execute(
        "UPDATE subscriptions SET complimentary_until = ?, complimentary_reason = ?, "
        "complimentary_granted_at = ?, complimentary_granted_by = ?, updated_at = ? WHERE user_id = ?",
        (end_of_day(until_day).isoformat(), reason, stamp, str(granted_by) if granted_by is not None else None, stamp, str(user_id)),
    )


def end(db, user_id, now=None):
    """End complimentary Pro now. The business falls back to its normal plan. The caller commits."""
    stamp = (now or datetime.now(timezone.utc)).isoformat()
    db.execute(
        "UPDATE subscriptions SET complimentary_until = NULL, updated_at = ? WHERE user_id = ?",
        (stamp, str(user_id)),
    )
