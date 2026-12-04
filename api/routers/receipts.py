"""Receipt proofs: the signed code a printed receipt carries, so it can be checked later."""

from fastapi import Request

from server import receipt_proof
from server.database import get_db

from ..compat import JsonRouter, jsonify
from ..deps import current_user_id

router = JsonRouter()


@router.api_route("/api/receipts/{receipt_id}/proof", methods=['GET'])
def receipt_proof_api(receipt_id: str, request: Request):
    user_id = current_user_id(request)
    if not user_id:
        return jsonify({"status": "error", "message": "Unauthorized"}), 401
    if len(receipt_id) > 120:
        return jsonify({"status": "error", "message": "Receipt not found."}), 404
    try:
        with get_db() as db:
            proof = receipt_proof.issue(db, user_id, receipt_id)
    except ValueError as err:
        return jsonify({"status": "error", "message": str(err)}), 400
    if proof is None:
        return jsonify({"status": "error", "message": "Receipt not found."}), 404
    return jsonify({
        "status": "success",
        "proof": {
            "code": receipt_proof.display_code(proof["code"]),
            "verify_path": f"/verify/{proof['business_id']}/{receipt_id}",
            "issued_at": proof["issued_at"],
        },
    }), 200
