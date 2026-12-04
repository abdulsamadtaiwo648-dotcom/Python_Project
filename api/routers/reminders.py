"""Daily WhatsApp reminder: the owner's settings, the scheduled job's endpoint, and Meta's webhook.

The /api/reminders routes are owner-only by default (see api/permissions.py), so staff never see them.
/internal/reminders/run is called by the scheduled job with REMINDER_CRON_SECRET. /webhooks/whatsapp
is called by Meta and checked by its signature.
"""

import hmac
import json
import os
from datetime import datetime, timezone

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from server import reminders
from server.database import get_db

from .. import core
from ..client_ip import client_ip
from ..deps import current_user_id

router = APIRouter()


def _err(message, status):
    return JSONResponse({"status": "error", "message": message}, status_code=status)


def _settings(db, user_id):
    row = db.execute("SELECT * FROM whatsapp_reminders WHERE user_id = ?", (str(user_id),)).fetchone()
    return dict(row) if row else None


def _code_key(user_id, phone):
    """The verification code is kept per owner and per number, in the one-time code store."""
    return f"whatsapp:{user_id}:{phone}"


def _view(db, user_id):
    row = _settings(db, user_id) or {}
    verified = bool(row.get("verified_at"))
    last = db.execute(
        "SELECT local_date, channel, status FROM reminder_sends WHERE user_id = ? AND channel <> 'test' "
        "ORDER BY local_date DESC LIMIT 1", (str(user_id),)).fetchone()
    return {
        "available": reminders.configured(),
        # Reminders run only for a verified number, so the switch is on only when the number is verified.
        "enabled": bool(row.get("enabled")) and verified,
        "verified": verified,
        "phone": row.get("phone_e164") or "",
        "send_hour": int(row.get("send_hour") or reminders.DEFAULT_HOUR),
        "last_sent": dict(last) if last else None,
    }


@router.get("/api/reminders/whatsapp")
def get_settings(request: Request):
    user_id = current_user_id(request)
    if not user_id:
        return _err("Unauthorized", 401)
    with get_db() as db:
        return {"status": "success", **_view(db, user_id)}


@router.put("/api/reminders/whatsapp")
async def save_settings(request: Request):
    user_id = current_user_id(request)
    if not user_id:
        return _err("Unauthorized", 401)
    if not reminders.configured():
        return _err("WhatsApp reminders are not set up on this server yet.", 503)
    try:
        data = await request.json()
    except Exception:
        data = {}
    data = data if isinstance(data, dict) else {}
    try:
        send_hour = int(data.get("send_hour", reminders.DEFAULT_HOUR))
    except (TypeError, ValueError):
        send_hour = None
    if send_hour not in reminders.SEND_HOURS:
        return _err("Choose a reminder time between 6 PM and 9 PM.", 400)
    enabled = bool(data.get("enabled"))
    raw_phone = str(data.get("phone") or "").strip()
    now = datetime.now(timezone.utc).isoformat()
    with get_db() as db:
        current = _settings(db, user_id) or {}
        old_phone = current.get("phone_e164") or None
        phone = old_phone
        if raw_phone:
            phone = reminders.normalise_phone(raw_phone)
            if not phone:
                return _err("Enter a Nigerian WhatsApp number, for example 0803 123 4567.", 400)
        if enabled and not phone:
            return _err("Enter your WhatsApp number before you turn the reminder on.", 400)
        changed = phone != old_phone
        verified = bool(current.get("verified_at")) and not changed

        # A number that is new, or not yet verified, gets a code by WhatsApp first. Reminders stay off until
        # the code is entered. Saving only the time of an already verified number needs no code.
        needs_code = bool(phone) and not verified and (changed or enabled)
        if needs_code:
            code, wait = core.upsert_otp(_code_key(user_id, phone), "whatsapp", payload=json.dumps({"enabled": enabled}))
            if wait:
                return _err(f"Please wait {wait}s before requesting a new code.", 429)
            try:
                reminders.send_verification_code(phone, code)
            except reminders.WhatsAppError as error:
                db.execute("DELETE FROM otp_codes WHERE email = ? AND purpose = ?", (_code_key(user_id, phone), "whatsapp"))
                db.commit()
                return _err(f"We could not send the code to WhatsApp: {error}", 502)
            stored_enabled = False
        else:
            stored_enabled = enabled and verified
        verified_at = current.get("verified_at") if verified else None
        opted_in_at = now if stored_enabled and not current.get("enabled") else current.get("opted_in_at")
        opted_out_at = None if stored_enabled else current.get("opted_out_at")
        db.execute(
            """INSERT INTO whatsapp_reminders (user_id, phone_e164, enabled, send_hour, opted_in_at, opted_out_at, updated_at, verified_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (user_id) DO UPDATE SET phone_e164 = excluded.phone_e164, enabled = excluded.enabled,
                   send_hour = excluded.send_hour, opted_in_at = excluded.opted_in_at,
                   opted_out_at = excluded.opted_out_at, updated_at = excluded.updated_at, verified_at = excluded.verified_at""",
            (str(user_id), phone, 1 if stored_enabled else 0, send_hour, opted_in_at, opted_out_at, now, verified_at),
        )
        db.commit()
        if needs_code:
            message = f"We sent a 6-digit code to WhatsApp ending {reminders.mask(phone)}. Enter it to turn the reminder on."
        else:
            message = "Reminder saved."
        return {"status": "success", "message": message, "needs_code": needs_code, **_view(db, user_id)}


@router.post("/api/reminders/whatsapp/verify")
async def verify_number(request: Request):
    """Confirm the 6-digit code sent to the owner's number. A right code verifies it and applies the
    on/off choice made when the code was sent. Wrong guesses are limited per day, as with sign-in PINs."""
    user_id = current_user_id(request)
    if not user_id:
        return _err("Unauthorized", 401)
    try:
        data = await request.json()
    except Exception:
        data = {}
    code = str((data if isinstance(data, dict) else {}).get("code") or "").strip()
    if not code:
        return _err("Enter the 6-digit code from WhatsApp.", 400)
    with get_db() as db:
        phone = (_settings(db, user_id) or {}).get("phone_e164")
    if not phone:
        return _err("Save your WhatsApp number first.", 400)
    record, error = core.verify_otp(_code_key(user_id, phone), "whatsapp", code, consume=True, address=client_ip(request))
    if error:
        return _err(error, 429 if error == core.OTP_LOCKED_MESSAGE else 400)
    wanted_on = bool((json.loads(record.get("payload") or "{}")).get("enabled"))
    now = datetime.now(timezone.utc).isoformat()
    with get_db() as db:
        current = _settings(db, user_id) or {}
        db.execute(
            "UPDATE whatsapp_reminders SET verified_at = ?, enabled = ?, opted_in_at = ?, opted_out_at = ?, updated_at = ? "
            "WHERE user_id = ?",
            (now, 1 if wanted_on else 0,
             (now if wanted_on and not current.get("enabled") else current.get("opted_in_at")),
             (None if wanted_on else current.get("opted_out_at")), now, str(user_id)),
        )
        db.commit()
        return {"status": "success", "message": "Number verified." + (" Reminder is on." if wanted_on else ""), **_view(db, user_id)}


@router.post("/api/reminders/whatsapp/test")
def send_test(request: Request):
    user_id = current_user_id(request)
    if not user_id:
        return _err("Unauthorized", 401)
    if not reminders.configured():
        return _err("WhatsApp reminders are not set up on this server yet.", 503)
    with get_db() as db:
        row = _settings(db, user_id) or {}
    if not row.get("phone_e164"):
        return _err("Save your WhatsApp number first.", 400)
    if not row.get("verified_at"):
        return _err("Verify your WhatsApp number first.", 400)
    ok, message = reminders.send_test(user_id, row["phone_e164"])
    if not ok:
        status = 429 if "today's test messages" in message else 502
        return _err(message, status)
    return {"status": "success", "message": message}


@router.post("/internal/reminders/run")
def run_job(request: Request):
    """Called every 15 minutes by the scheduled job. 404 when the secret is not configured, 403 when wrong."""
    secret = (os.environ.get("REMINDER_CRON_SECRET") or "").strip()
    if not secret:
        return _err("Not found.", 404)
    if not hmac.compare_digest(request.headers.get("X-Cron-Secret", ""), secret):
        return _err("Forbidden.", 403)
    return {"status": "success", **reminders.run_due()}


@router.get("/webhooks/whatsapp")
def verify_webhook(request: Request):
    challenge = reminders.verify_challenge(dict(request.query_params))
    if challenge is None:
        return PlainTextResponse("Forbidden", status_code=403)
    return PlainTextResponse(challenge)


@router.post("/webhooks/whatsapp")
async def receive_webhook(request: Request):
    body = await request.body()
    if not reminders.verify_signature(body, request.headers.get("X-Hub-Signature-256", "")):
        return PlainTextResponse("Forbidden", status_code=403)
    try:
        payload = json.loads(body or b"{}")
    except ValueError:
        return {"status": "ignored"}
    result = reminders.handle_webhook(payload if isinstance(payload, dict) else {})
    return {"status": "ok", **result}
