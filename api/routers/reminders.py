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

from ..deps import current_user_id

router = APIRouter()


def _err(message, status):
    return JSONResponse({"status": "error", "message": message}, status_code=status)


def _settings(db, user_id):
    row = db.execute("SELECT * FROM whatsapp_reminders WHERE user_id = ?", (str(user_id),)).fetchone()
    return dict(row) if row else None


def _view(db, user_id):
    row = _settings(db, user_id) or {}
    last = db.execute(
        "SELECT local_date, channel, status FROM reminder_sends WHERE user_id = ? AND channel <> 'test' "
        "ORDER BY local_date DESC LIMIT 1", (str(user_id),)).fetchone()
    return {
        "available": reminders.configured(),
        "enabled": bool(row.get("enabled")),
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
        phone = current.get("phone_e164") or None
        if raw_phone:
            phone = reminders.normalise_phone(raw_phone)
            if not phone:
                return _err("Enter a Nigerian WhatsApp number, for example 0803 123 4567.", 400)
        if enabled and not phone:
            return _err("Enter your WhatsApp number before you turn the reminder on.", 400)
        was_on = bool(current.get("enabled"))
        opted_in_at = now if enabled and not was_on else current.get("opted_in_at")
        opted_out_at = None if enabled else current.get("opted_out_at")
        db.execute(
            """INSERT INTO whatsapp_reminders (user_id, phone_e164, enabled, send_hour, opted_in_at, opted_out_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (user_id) DO UPDATE SET phone_e164 = excluded.phone_e164, enabled = excluded.enabled,
                   send_hour = excluded.send_hour, opted_in_at = excluded.opted_in_at,
                   opted_out_at = excluded.opted_out_at, updated_at = excluded.updated_at""",
            (str(user_id), phone, 1 if enabled else 0, send_hour, opted_in_at, opted_out_at, now),
        )
        db.commit()
        return {"status": "success", "message": "Reminder saved.", **_view(db, user_id)}


@router.post("/api/reminders/whatsapp/test")
def send_test(request: Request):
    user_id = current_user_id(request)
    if not user_id:
        return _err("Unauthorized", 401)
    if not reminders.configured():
        return _err("WhatsApp reminders are not set up on this server yet.", 503)
    with get_db() as db:
        phone = (_settings(db, user_id) or {}).get("phone_e164")
    if not phone:
        return _err("Save your WhatsApp number first.", 400)
    ok, message = reminders.send_test(user_id, phone)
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
