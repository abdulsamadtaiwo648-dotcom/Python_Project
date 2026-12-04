"""Daily WhatsApp reminder: one message a day to a business owner who has not recorded anything yet.

The message is a WhatsApp Cloud API template (utility category), sent through Meta's Graph API.
If WhatsApp is not configured, or a send fails, the same reminder goes out as a web push
notification instead, when the owner has turned on push on a device. A day is claimed in the
database before anything is sent, so two overlapping runs cannot send twice.

Configuration (all optional; the feature is off until the first three are set):
  WHATSAPP_TOKEN            permanent system-user access token
  WHATSAPP_PHONE_NUMBER_ID the business phone number's id in Meta
  WHATSAPP_TEMPLATE_NAME   the approved template's name
  WHATSAPP_TEMPLATE_LANG   the template's language code (default en_US)
  WHATSAPP_OTP_TEMPLATE_NAME the authentication template that sends the verification code
                           (default solobiz_verify_code)
  WHATSAPP_VERIFY_TOKEN    the webhook verify token you choose in Meta
  WHATSAPP_APP_SECRET      the app secret, used to check webhook signatures
  REMINDER_CRON_SECRET     the secret the scheduled job sends with each run

Tokens, full phone numbers and message bodies are never logged.
"""

import hashlib
import hmac
import logging
import os
import re
import time
from datetime import datetime, timezone

import requests

from api.record_rules import business_now, business_today
from server import push as push_service
from server import websites
from server.database import get_db

SEND_HOURS = (18, 19, 20, 21)          # 6 PM to 9 PM, Lagos time
LATEST_SEND_HOUR = 22                 # nothing is sent at or after 10 PM, Lagos time
DEFAULT_TEMPLATE_LANG = "en_US"
DEFAULT_OTP_TEMPLATE = "solobiz_verify_code"
DEFAULT_HOUR = 20
MAX_SENDS_PER_RUN = 200
TEST_LIMIT_PER_DAY = 3
REQUEST_TIMEOUT = 10
GRAPH_VERSION = "v21.0"
STOP_WORDS = {"STOP", "STOP.", "UNSUBSCRIBE"}
PUSH_TITLE = "Record today's sales and expenses"
PUSH_BODY = "It takes a minute and keeps your profit accurate."

log = logging.getLogger(__name__)


class WhatsAppError(Exception):
    """A send to Meta failed. `retryable` is True for timeouts and server errors."""

    def __init__(self, message, retryable=False):
        super().__init__(message)
        self.retryable = retryable


def lagos_now(now=None):
    """The current time in the business zone, the same clock the rest of the app uses."""
    return business_now(now)


def _env(name):
    return (os.environ.get(name) or "").strip()


def configured():
    """True only when the token, the phone number id and the template name are all set."""
    return bool(_env("WHATSAPP_TOKEN") and _env("WHATSAPP_PHONE_NUMBER_ID") and _env("WHATSAPP_TEMPLATE_NAME"))


def mask(phone):
    """Only the last four digits, for logs and error messages."""
    text = str(phone or "")
    return f"…{text[-4:]}" if len(text) >= 4 else "…"


def normalise_phone(raw):
    """A Nigerian mobile number as +234XXXXXXXXXX, or None when it is not one.

    Accepts 0803 123 4567, 234803 123 4567 and +234 803 123 4567. The national number must be ten
    digits starting with 7, 8 or 9 (Nigerian mobile ranges)."""
    if not websites.normalize_phone(raw):
        return None
    digits = websites.whatsapp_digits(raw)
    if not re.fullmatch(r"234[789]\d{9}", digits):
        return None
    return "+" + digits


def today_for(now=None):
    return business_today(now).isoformat()


def recorded_today(db, user_id, day):
    """True when the owner has recorded a sale, an expense or money in dated today."""
    for table in ("income", "expenses", "money_in"):
        row = db.execute(
            f"SELECT 1 FROM {table} WHERE user_id = ? AND COALESCE(entry_date, SUBSTR(date, 1, 10)) = ? LIMIT 1",
            (str(user_id), day),
        ).fetchone()
        if row:
            return True
    return False


def _is_unique_violation(error):
    """True for a duplicate-key error. psycopg2 raises UniqueViolation, a subclass of IntegrityError,
    so the class name is checked along the whole MRO. Postgres errors carry a SQLSTATE code:
    23505 is a unique violation. Other integrity errors (such as NOT NULL) are not swallowed."""
    if not any(c.__name__ == "IntegrityError" for c in type(error).__mro__):
        return False
    code = getattr(error, "pgcode", None)
    if code:
        return code == "23505"
    return "unique" in str(error).lower()  # SQLite (tests)


def claim_day(db, user_id, day, channel="whatsapp"):
    """Reserve today's reminder for this owner. Returns the send-log row id, or None when today's
    reminder has already been claimed. The claim is made before anything is sent to Meta."""
    try:
        cursor = db.execute(
            "INSERT INTO reminder_sends (user_id, local_date, channel, status, created_at) VALUES (?, ?, ?, ?, ?)",
            (str(user_id), day, channel, "sending", datetime.now(timezone.utc).isoformat()),
        )
        db.commit()
        return cursor.lastrowid
    except Exception as error:
        db.conn.rollback()
        if _is_unique_violation(error):
            return None
        raise


def _update_send(db, send_id, **fields):
    assignments = ", ".join(f"{name} = ?" for name in fields)
    db.execute(f"UPDATE reminder_sends SET {assignments} WHERE id = ?", (*fields.values(), send_id))
    db.commit()


def _truncate(text, limit=200):
    return re.sub(r"\s+", " ", str(text or "")).strip()[:limit]


def _post(url, headers, payload):
    """One HTTP call to Meta. Separated so tests can replace it. Returns (status, json)."""
    response = requests.post(url, headers=headers, json=payload, timeout=REQUEST_TIMEOUT)
    try:
        body = response.json()
    except ValueError:
        body = {}
    return response.status_code, body


def _template_payload(to_e164, first_name, business_name):
    """The template message. Only the owner's first name and business name are in it: no money."""
    first = _truncate(first_name, 40) or "there"
    business = _truncate(business_name, 60) or "your business"
    return {
        "messaging_product": "whatsapp",
        "to": to_e164.lstrip("+"),
        "type": "template",
        "template": {
            "name": _env("WHATSAPP_TEMPLATE_NAME"),
            "language": {"code": _env("WHATSAPP_TEMPLATE_LANG") or DEFAULT_TEMPLATE_LANG},
            "components": [{
                "type": "body",
                "parameters": [
                    {"type": "text", "text": first},
                    {"type": "text", "text": business},
                ],
            }],
        },
    }


def _otp_template_payload(to_e164, code):
    """The verification template (authentication category): the code in the body, and Meta's copy-code button."""
    return {
        "messaging_product": "whatsapp",
        "to": to_e164.lstrip("+"),
        "type": "template",
        "template": {
            "name": otp_template_name(),
            "language": {"code": _env("WHATSAPP_TEMPLATE_LANG") or DEFAULT_TEMPLATE_LANG},
            "components": [
                {"type": "body", "parameters": [{"type": "text", "text": code}]},
                {"type": "button", "sub_type": "url", "index": "0", "parameters": [{"type": "text", "text": code}]},
            ],
        },
    }


def otp_template_name():
    return _env("WHATSAPP_OTP_TEMPLATE_NAME") or DEFAULT_OTP_TEMPLATE


def send_verification_code(to_e164, code):
    """Send the 6-digit code that confirms a reminder number. The code is never logged."""
    if not configured():
        raise WhatsAppError("WhatsApp is not set up on this server.")
    return _send(_otp_template_payload(to_e164, code))


def send_template(to_e164, first_name, business_name):
    """Send the reminder template. Returns Meta's message id. Retries once on timeouts and 5xx."""
    if not configured():
        raise WhatsAppError("WhatsApp is not set up on this server.")
    return _send(_template_payload(to_e164, first_name, business_name))


def _send(payload):
    """POST one message to Meta. Returns Meta's message id. Retries once on timeouts and 5xx."""
    url = f"https://graph.facebook.com/{GRAPH_VERSION}/{_env('WHATSAPP_PHONE_NUMBER_ID')}/messages"
    headers = {"Authorization": f"Bearer {_env('WHATSAPP_TOKEN')}"}
    last_error = None
    for attempt in range(2):
        try:
            status, body = _post(url, headers, payload)
        except requests.RequestException:
            last_error = WhatsAppError("Could not reach WhatsApp.", retryable=True)
        else:
            if status < 300:
                messages = body.get("messages") or []
                return messages[0].get("id", "") if messages else ""
            message = _truncate((body.get("error") or {}).get("message") or f"WhatsApp answered {status}.")
            last_error = WhatsAppError(message, retryable=status >= 500)
            if not last_error.retryable:
                raise last_error
        if attempt == 0 and last_error.retryable:
            time.sleep(1)
            continue
        break
    raise last_error


def _owner_names(db, user_id):
    row = db.execute(
        "SELECT u.first_name, bp.company_name FROM users u LEFT JOIN business_profiles bp ON bp.user_id = u.id WHERE u.id = ?",
        (str(user_id),),
    ).fetchone()
    row = dict(row) if row else {}
    return row.get("first_name") or "", row.get("company_name") or ""


def _push_fallback(user_id, send_id, db, error_text):
    """Send the same reminder as a push notification. Returns True when a device received it."""
    if not push_service.push_enabled():
        return False
    delivered = push_service.send_to_user(user_id, [{
        "title": PUSH_TITLE,
        "body": PUSH_BODY,
        "url": "/sales",
        "tag": "daily-reminder",
    }], background=False)
    if delivered:
        _update_send(db, send_id, channel="push", status="sent", error=_truncate(error_text) or None)
        return True
    return False


def run_due(now=None, limit=MAX_SENDS_PER_RUN):
    """Send today's reminder to every owner who is due. Safe to run often and in parallel."""
    current = lagos_now(now)
    day = current.date().isoformat()
    result = {"due": 0, "sent_whatsapp": 0, "sent_push": 0, "skipped_recorded": 0, "failed": 0}
    if current.hour >= LATEST_SEND_HOUR:
        return result  # too late in the evening: reminders wait for tomorrow's window
    with get_db() as db:
        rows = [dict(r) for r in db.execute(
            """SELECT r.user_id, r.phone_e164, r.send_hour
               FROM whatsapp_reminders r JOIN users u ON u.id = r.user_id
               WHERE r.enabled = 1 AND r.verified_at IS NOT NULL AND r.send_hour <= ?
                 AND COALESCE(u.account_status, 'active') <> 'paused'
               ORDER BY r.user_id""",
            (current.hour,),
        ).fetchall()]
    attempts = 0
    for row in rows:
        user_id = row["user_id"]
        with get_db() as db:
            already = db.execute(
                "SELECT 1 FROM reminder_sends WHERE user_id = ? AND local_date = ? AND channel <> 'test' LIMIT 1",
                (str(user_id), day),
            ).fetchone()
            if already:
                continue
            result["due"] += 1
            if recorded_today(db, user_id, day):
                result["skipped_recorded"] += 1
                continue
            if attempts >= limit:
                continue
            send_id = claim_day(db, user_id, day, "whatsapp")
            if send_id is None:
                continue  # another run has today's reminder
            attempts += 1
            first, business = _owner_names(db, user_id)
            failure = "WhatsApp is not set up on this server."
            if configured() and row["phone_e164"]:
                try:
                    message_id = send_template(row["phone_e164"], first, business)
                    _update_send(db, send_id, status="sent", provider_message_id=message_id or None)
                    result["sent_whatsapp"] += 1
                    continue
                except WhatsAppError as error:
                    failure = str(error)
                    log.warning("WhatsApp reminder failed for %s: %s", mask(row["phone_e164"]), error)
            elif configured():
                failure = "No WhatsApp number is saved."
            if _push_fallback(user_id, send_id, db, failure):
                result["sent_push"] += 1
            else:
                _update_send(db, send_id, status="failed", error=_truncate(failure))
                result["failed"] += 1
    return result


def send_test(user_id, phone_e164, now=None):
    """Send a test reminder now. Limited to TEST_LIMIT_PER_DAY a day per owner. Returns (ok, message)."""
    day = today_for(now)
    with get_db() as db:
        used = db.execute(
            "SELECT COUNT(*) AS n FROM reminder_sends WHERE user_id = ? AND local_date = ? AND channel = 'test'",
            (str(user_id), day),
        ).fetchone()
        if dict(used)["n"] >= TEST_LIMIT_PER_DAY:
            return False, "You have used today's test messages. Try again tomorrow."
        first, business = _owner_names(db, user_id)
        send_id = db.execute(
            "INSERT INTO reminder_sends (user_id, local_date, channel, status, created_at) VALUES (?, ?, 'test', 'sending', ?)",
            (str(user_id), day, datetime.now(timezone.utc).isoformat()),
        ).lastrowid
        db.commit()
    try:
        message_id = send_template(phone_e164, first, business)
    except WhatsAppError as error:
        with get_db() as db:
            _update_send(db, send_id, status="failed", error=_truncate(str(error)))
        return False, str(error)
    with get_db() as db:
        _update_send(db, send_id, status="sent", provider_message_id=message_id or None)
    return True, "Test message sent to your WhatsApp."


# --- webhook ------------------------------------------------------------------

def verify_signature(body, header):
    """Meta signs each webhook body with the app secret: X-Hub-Signature-256 is "sha256=<hex>"."""
    secret = _env("WHATSAPP_APP_SECRET")
    if not secret or not header:
        return False
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, str(header))


def verify_challenge(params):
    """Meta's one-time check when the webhook is added. Returns the challenge to echo, or None."""
    token = _env("WHATSAPP_VERIFY_TOKEN")
    if not token or params.get("hub.mode") != "subscribe":
        return None
    if not hmac.compare_digest(str(params.get("hub.verify_token") or ""), token):
        return None
    return str(params.get("hub.challenge") or "")


def handle_webhook(payload, now=None):
    """Apply one signed webhook: STOP turns the reminder off; delivery statuses update the send log."""
    current = (now or datetime.now(timezone.utc)).isoformat()
    stopped = 0
    updated = 0
    with get_db() as db:
        for entry in (payload.get("entry") or []):
            for change in (entry.get("changes") or []):
                value = change.get("value") or {}
                for message in (value.get("messages") or []):
                    text = str(((message.get("text") or {}).get("body")) or "").strip().upper()
                    sender = "+" + re.sub(r"\D", "", str(message.get("from") or ""))
                    if text in STOP_WORDS:
                        cursor = db.execute(
                            "UPDATE whatsapp_reminders SET enabled = 0, opted_out_at = ?, updated_at = ? WHERE phone_e164 = ?",
                            (current, current, sender),
                        )
                        stopped += cursor.rowcount or 0
                for status in (value.get("statuses") or []):
                    cursor = db.execute(
                        "UPDATE reminder_sends SET status = ? WHERE provider_message_id = ?",
                        (_truncate(status.get("status"), 20), str(status.get("id") or "")),
                    )
                    updated += cursor.rowcount or 0
        db.commit()
    return {"stopped": stopped, "status_updates": updated}
