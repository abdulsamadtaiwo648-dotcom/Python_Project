"""Proof that a receipt was issued by SoloBiz.

When a receipt is first printed, SoloBiz signs it: an HMAC-SHA256 over the business ID, the
receipt number, the time it was issued and the total. The printed receipt carries the code,
and https://<site>/verify/<business ID>/<receipt number> checks it against the records.

The check fails when:
- the code does not match (the receipt was typed or edited by someone else),
- the sale's total has changed since the receipt was issued, or
- the sale has been deleted (shown as cancelled).

The signing key is derived from SECRET_KEY, so there is no separate secret to manage. Changing
SECRET_KEY makes every issued code stop verifying.
"""

import hashlib
import hmac
import os
import re
from datetime import datetime, timezone
from decimal import Decimal

from api import core

CODE_LENGTH = 16  # hex characters: 64 bits, which is enough to resist guessing against a rate-limited endpoint
_KEY_LABEL = b"solobiz-receipt-proof-v1"
_DEV_FALLBACK = "development-only-receipt-proof-key"


def _key() -> bytes:
    # Production always sets SECRET_KEY (api/settings.py refuses to start without it).
    secret = os.environ.get("SECRET_KEY") or _DEV_FALLBACK
    return hmac.new(secret.encode("utf-8"), _KEY_LABEL, hashlib.sha256).digest()


def _money(value) -> str:
    return f"{Decimal(str(value or 0)):.2f}"


def code_for(business_id: str, receipt_id: str, issued_at: str, total) -> str:
    """The proof code for one receipt. The fields are joined with newlines, so a value cannot
    run into the next field and produce the same message as a different receipt."""
    message = "\n".join(["v1", business_id, receipt_id, issued_at, _money(total)]).encode("utf-8")
    return hmac.new(_key(), message, hashlib.sha256).hexdigest()[:CODE_LENGTH]


def display_code(code: str) -> str:
    """The code as printed: upper case, in groups of four, e.g. 3F9A-0C1B-7E2D-44AB."""
    return "-".join(code[i:i + 4] for i in range(0, len(code), 4)).upper()


def normalize_code(text: str) -> str:
    return re.sub(r"[^0-9a-f]", "", (text or "").lower())


def current_total(db, user_id: str, receipt_id: str):
    """The sum of the sale lines on a receipt now, or None if there are none."""
    rows = db.execute("SELECT total_value FROM income WHERE user_id = ? AND receipt_id = ?", (user_id, receipt_id)).fetchall()
    if not rows:
        return None
    return sum((Decimal(str(dict(r)["total_value"] or 0)) for r in rows), Decimal("0"))


def issue(db, user_id: str, receipt_id: str, _retry: bool = True):
    """The proof for a receipt, issued the first time it is asked for and the same every time after.

    Returns a dict with business_id, code and issued_at; None when the user has no such receipt;
    or raises ValueError when the business has no business ID yet. If another request issued the
    proof first, the stored one is returned. Any other error is raised."""
    existing = db.execute(
        "SELECT business_id, issued_at, total_value, code FROM receipt_proofs WHERE user_id = ? AND receipt_id = ?",
        (user_id, receipt_id),
    ).fetchone()
    if existing:
        row = dict(existing)
        return {"business_id": row["business_id"], "issued_at": row["issued_at"], "code": row["code"]}

    profile = db.execute("SELECT business_id FROM business_profiles WHERE user_id = ?", (user_id,)).fetchone()
    business_id = (dict(profile).get("business_id") or "") if profile else ""
    if not business_id:
        raise ValueError("Set up your business details on the Profile page first.")

    total = current_total(db, user_id, receipt_id)
    if total is None:
        return None
    issued_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    code = code_for(business_id, receipt_id, issued_at, total)
    try:
        db.execute(
            "INSERT INTO receipt_proofs (user_id, receipt_id, business_id, total_value, issued_at, code) VALUES (?, ?, ?, ?, ?, ?)",
            (user_id, receipt_id, business_id, _money(total), issued_at, code),
        )
        db.commit()
    except Exception as exc:
        db.rollback()
        # Another request issued the proof first: read that one once, so every copy of the receipt agrees.
        # Any other error, or a second clash, is raised rather than retried.
        if not _retry or not core.is_unique_violation(exc):
            raise
        return issue(db, user_id, receipt_id, _retry=False)
    return {"business_id": business_id, "issued_at": issued_at, "code": code}


def verify(db, business_id: str, receipt_id: str, code_given: str) -> dict:
    """Check a receipt against the records. The result never includes the customer's name."""
    row = db.execute(
        """SELECT p.user_id, p.issued_at, p.total_value, p.code, b.company_name
           FROM receipt_proofs p JOIN business_profiles b ON b.user_id = p.user_id
           WHERE p.business_id = ? AND p.receipt_id = ?""",
        (business_id, receipt_id),
    ).fetchone()
    if not row:
        return {"status": "not_found"}
    proof = dict(row)
    expected = code_for(business_id, receipt_id, proof["issued_at"], proof["total_value"])
    given = normalize_code(code_given)
    if not (hmac.compare_digest(given, expected) and hmac.compare_digest(expected, proof["code"])):
        return {"status": "invalid"}

    result = {
        "business_name": proof["company_name"] or "SoloBiz business",
        "receipt_id": receipt_id,
        "issued_at": proof["issued_at"],
        "total": proof["total_value"],
    }
    now_total = current_total(db, proof["user_id"], receipt_id)
    if now_total is None:
        return {"status": "cancelled", **result}
    if _money(now_total) != _money(proof["total_value"]):
        return {"status": "altered", **result}
    return {"status": "genuine", **result}
