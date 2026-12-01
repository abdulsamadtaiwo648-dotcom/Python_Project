"""RC number and business ID on the business profile, printed on receipts.

Neither field is locked: changing them never asks for the PIN.
"""

import pytest

FIELDS = {"company_name": "Ada Atelier", "business_phone": "+2348012345678", "business_address": "12 Market St"}


@pytest.fixture
def headers(signed_in):
    return {"X-CSRFToken": signed_in[1]}


def _save(client, headers, **fields):
    return client.post("/api/business_profile", data=fields, headers=headers, content_type="multipart/form-data")


def test_rc_number_and_business_id_are_saved_and_returned(client, headers):
    response = _save(client, headers, **FIELDS, rc_number="RC 1234567", business_id="TIN-99887")
    assert response.status_code == 200, response.text

    profile = client.get("/api/business_profile").get_json()["profile"]
    assert profile["rc_number"] == "RC 1234567"
    assert profile["business_id"] == "TIN-99887"


def test_both_fields_are_optional(client, headers):
    assert _save(client, headers, **FIELDS).status_code == 200
    profile = client.get("/api/business_profile").get_json()["profile"]
    assert profile["rc_number"] == ""
    assert profile["business_id"] == ""


def test_a_value_longer_than_40_characters_is_refused(client, headers):
    response = _save(client, headers, **FIELDS, rc_number="R" * 41)
    assert response.status_code == 400
    assert "40 characters" in response.get_json()["message"]


def test_markup_in_these_fields_is_refused(client, headers):
    response = _save(client, headers, **FIELDS, business_id="<script>x</script>")
    assert response.status_code == 400


def test_changing_them_after_setup_needs_no_pin(client, headers):
    assert _save(client, headers, **FIELDS, rc_number="RC 1").status_code == 200
    response = _save(client, headers, **FIELDS, rc_number="RC 2", business_id="NEW-7")
    assert response.status_code == 200, response.text
    profile = client.get("/api/business_profile").get_json()["profile"]
    assert (profile["rc_number"], profile["business_id"]) == ("RC 2", "NEW-7")
