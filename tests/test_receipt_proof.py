"""Signed receipt proofs: issued once per receipt, checked on the public verify page."""

import pytest

from api import permissions
from server.database import get_db

FIELDS = {"company_name": "Ada Atelier", "business_phone": "+2348012345678", "business_address": "12 Market St"}


@pytest.fixture
def headers(signed_in):
    return {"X-CSRFToken": signed_in[1]}


def _save_profile(client, headers):
    response = client.post("/api/business_profile", data=FIELDS, headers=headers, content_type="multipart/form-data")
    assert response.status_code == 200, response.text
    return client.get("/api/business_profile").get_json()["profile"]["business_id"]


def _sale(client, headers, checkout_id, customer="Ada Okafor"):
    product = client.post("/api/inventory-presets", json={"item_name": "Ankara bag", "price": 5000, "stock": 20}, headers=headers).get_json()["preset"]
    result = client.post("/api/checkout", json={
        "checkout_id": checkout_id, "amount_paid": 1000, "customer_name": customer, "payment_mode": "Cash",
        "items": [{"inventory_item_id": product["id"], "quantity": 1}],
    }, headers=headers)
    assert result.status_code == 201, result.text
    body = result.get_json()
    return body["receipt_id"], body["items"][0]["id"]


def _proof(client, receipt_id):
    return client.get(f"/api/receipts/{receipt_id}/proof")


def _code(client, receipt_id):
    return _proof(client, receipt_id).get_json()["proof"]["code"]


def test_a_business_without_details_cannot_get_a_proof(client, headers):
    receipt_id, _ = _sale(client, headers, "no-profile")
    response = _proof(client, receipt_id)
    assert response.status_code == 400
    assert "Profile" in response.get_json()["message"]


def test_the_proof_is_issued_once_and_is_the_same_every_time(client, headers):
    _save_profile(client, headers)
    receipt_id, _ = _sale(client, headers, "issue-once")
    first = _proof(client, receipt_id).get_json()["proof"]
    second = _proof(client, receipt_id).get_json()["proof"]
    assert first == second
    assert len(first["code"].replace("-", "")) == 16
    assert first["verify_path"].endswith(f"/verify/{first['verify_path'].split('/')[2]}/{receipt_id}")


def test_a_receipt_that_is_not_yours_has_no_proof(client, headers):
    _save_profile(client, headers)
    assert _proof(client, "REC-NOT-MINE").status_code == 404


def test_the_verify_page_says_a_receipt_is_genuine(client, headers):
    business_id = _save_profile(client, headers)
    receipt_id, _ = _sale(client, headers, "genuine")
    code = _code(client, receipt_id)
    page = client.get(f"/verify/{business_id}/{receipt_id}?code={code}")
    assert page.status_code == 200
    assert "This receipt is genuine." in page.text
    assert "Ada Atelier" in page.text
    assert "Ada Okafor" not in page.text  # the customer's name is never shown to a checker


def test_a_wrong_code_is_not_verified(client, headers):
    business_id = _save_profile(client, headers)
    receipt_id, _ = _sale(client, headers, "wrong-code")
    _code(client, receipt_id)
    page = client.get(f"/verify/{business_id}/{receipt_id}?code=0000000000000000")
    assert "We could not verify this receipt." in page.text
    assert "This receipt is genuine." not in page.text


def test_a_code_from_another_receipt_is_not_accepted(client, headers):
    business_id = _save_profile(client, headers)
    first, _ = _sale(client, headers, "code-a")
    second, _ = _sale(client, headers, "code-b")
    other_code = _code(client, first)
    _code(client, second)
    page = client.get(f"/verify/{business_id}/{second}?code={other_code}")
    assert "This receipt is genuine." not in page.text


def test_a_changed_sale_total_is_reported_as_altered(client, headers):
    business_id = _save_profile(client, headers)
    receipt_id, line_id = _sale(client, headers, "altered")
    code = _code(client, receipt_id)
    with get_db() as db:
        db.execute("UPDATE income SET total_value = total_value + 1000 WHERE id = ?", (line_id,))
        db.commit()
    page = client.get(f"/verify/{business_id}/{receipt_id}?code={code}")
    assert "does not match our records" in page.text
    assert "This receipt is genuine." not in page.text


def test_a_deleted_sale_is_reported_as_cancelled(client, headers):
    business_id = _save_profile(client, headers)
    receipt_id, line_id = _sale(client, headers, "cancelled")
    code = _code(client, receipt_id)
    deleted = client.delete(f"/api/income/{line_id}", headers=headers)
    assert deleted.status_code == 200, deleted.text
    page = client.get(f"/verify/{business_id}/{receipt_id}?code={code}")
    assert "This sale was cancelled." in page.text


def test_the_verify_page_escapes_what_it_is_given(client, headers):
    page = client.get("/verify/SB-NOPE0000/%3Cb%3Ex?code=%3Cscript%3Ealert(1)%3C%2Fscript%3E")
    assert page.status_code == 200
    assert "<script>alert(1)</script>" not in page.text
    assert "&lt;script&gt;" in page.text


def test_staff_need_the_sales_page_for_proofs():
    assert permissions.required("GET", "/api/receipts/REC-1/proof") == frozenset({"sales"})
