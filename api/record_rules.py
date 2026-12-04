"""Limits and rules for sales and expenses that arrive from the app, including offline replays."""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

# The business day is Lagos time for every SoloBiz account. Stored real instants (entered_at,
# created_at) stay in UTC; only the calendar day and the display time use this zone.
BUSINESS_TZ = ZoneInfo("Africa/Lagos")


def utc_now():
    """The current instant. Tests replace this to freeze the clock."""
    return datetime.now(timezone.utc)


def business_now(now=None):
    """The current time in the business zone."""
    return (now or utc_now()).astimezone(BUSINESS_TZ)


def business_today(now=None):
    """Today's calendar day in the business zone."""
    return business_now(now).date()

PAYMENT_MODES = ("Cash", "Transfer", "POS", "Card", "Other")
MAX_DESCRIPTION = 200
MAX_CUSTOMER_NAME = 120
MAX_RECEIPT_ID = 64
MAX_CATEGORY = 80
MAX_SYNC_SALES = 100
SALE_DATE_FORMAT = "%Y-%m-%d %I:%M %p"
CLOCK_SKEW = timedelta(minutes=5)
MAX_SALE_AGE = timedelta(days=730)


def payment_mode_or_none(value):
    """The canonical payment mode for a value like 'cash' or 'POS', or None if it is not allowed."""
    text = str(value or "").strip()
    if not text:
        return "Cash"
    for mode in PAYMENT_MODES:
        if text.lower() == mode.lower():
            return mode
    return None


def _parse_client_date(text):
    """A datetime in the business zone from the app's own format or from an ISO date or time, or None.
    A time with no zone is read as business time, which is what the app's own clock shows."""
    try:
        return datetime.strptime(text, SALE_DATE_FORMAT).replace(tzinfo=BUSINESS_TZ)
    except ValueError:
        pass
    try:
        when = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if when.tzinfo is None:
        return when.replace(tzinfo=BUSINESS_TZ)
    return when.astimezone(BUSINESS_TZ)


def sale_date_label(value, now=None):
    """The date to store for a sale. A client date is kept only when it parses, is not in the
    future (beyond clock skew) and is not older than two years. Otherwise the server's time is used."""
    now = business_now(now)
    when = _parse_client_date(str(value or "").strip()[:40])
    if when is None or when > now + CLOCK_SKEW or when < now - MAX_SALE_AGE:
        return now.strftime(SALE_DATE_FORMAT)
    return when.strftime(SALE_DATE_FORMAT)


def too_long(value, limit):
    return len(str(value or "")) > limit


# --- Business dates (the day a sale or expense belongs to) ----------------------

MAX_ENTRY_AGE = timedelta(days=730)   # two years back
MAX_ENTRY_AHEAD = timedelta(days=1)   # businesses in other time zones can be a day ahead of UTC


def entry_day_or_none(value):
    """A calendar day from YYYY-MM-DD text, or None. Anything else is not a date."""
    text = str(value or "").strip()
    if len(text) != 10:
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        return None


def check_entry_date(value, today=None):
    """(business_date, None) when the date is allowed, or (None, reason). Missing means today."""
    today = today or business_today()
    if value in (None, ""):
        return today.isoformat(), None
    day = entry_day_or_none(value)
    if day is None:
        return None, "the date must look like 2026-11-25"
    if day > today + MAX_ENTRY_AHEAD:
        return None, "the date cannot be in the future"
    if day < today - MAX_ENTRY_AGE:
        return None, "the date cannot be more than two years back"
    return day.isoformat(), None


def display_stamp(entry_day, when=None):
    """The stored display form, 'YYYY-MM-DD hh:mm AM', on the business day."""
    when = business_now(when)
    return f"{entry_day} {when.strftime('%I:%M %p')}"
