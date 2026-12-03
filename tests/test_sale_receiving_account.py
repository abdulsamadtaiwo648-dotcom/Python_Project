"""Sale payments go into the account the owner chooses ("Received into")."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from server.database import _sale_payment_accounts, get_db

LAGOS_TODAY = datetime.now(ZoneInfo("Africa/Lagos")).date().isoformat()


@pytest.fixture
def headers(signed_in):
    return {"X-CSRFToken": signed_in[1]}


def _accounts(client):
    return client.get("/api/accounts").get_json()["accounts"]


def _default_id(client):
    return next(a["id"] for a in _accounts(client) if a["is_default"])


def _add_account(client, headers, name):
    response = client.post("/api/accounts", json={"name": name}, headers=headers)
    assert response.status_code == 201, response.text
    return response.get_json()["account"]["id"]


def _statement(client, account_id):
    return client.get(f"/api/accounts/{account_id}/statement?period=month&date={LAGOS_TODAY}").get_json()


def _balance(client, account_id):
    return float(_statement(client, account_id)["closing"]["balance"])


def _product(client, headers):
    return client.post("/api/inventory-presets", json={"item_name": "Ankara bag", "price": 5000, "stock": 20}, headers=headers).get_json()["preset"]["id"]


def _checkout(client, headers, product_id, paid, account_id=None, checkout_id="c"):
    body = {"checkout_id": checkout_id, "amount_paid": paid, "customer_name": "Ada", "payment_mode": "Cash",
            "items": [{"inventory_item_id": product_id, "quantity": 1}]}
    if account_id is not None:
        body["account_id"] = account_id
    return client.post("/api/checkout", json=body, headers=headers)


def test_a_new_sale_payment_goes_into_the_chosen_account(client, headers):
    default = _default_id(client)
    opay = _add_account(client, headers, "Opay")
    product = _product(client, headers)
    before_default, before_opay = _balance(client, default), _balance(client, opay)

    result = _checkout(client, headers, product, 1000, account_id=opay, checkout_id="chosen")
    assert result.status_code == 201, result.text

    assert _balance(client, opay) == before_opay + 1000
    assert _balance(client, default) == before_default


def test_a_later_part_payment_goes_into_the_chosen_account(client, headers):
    default = _default_id(client)
    opay = _add_account(client, headers, "Opay")
    product = _product(client, headers)
    receipt_id = _checkout(client, headers, product, 0, checkout_id="later").get_json()["receipt_id"]
    line_id = _checkout_line(client, receipt_id)
    before_default, before_opay = _balance(client, default), _balance(client, opay)

    paid = client.post(f"/update_payment/{line_id}", json={"payment_amount": 2000, "payment_date": LAGOS_TODAY, "account_id": opay}, headers=headers)
    assert paid.status_code == 200, paid.text

    assert _balance(client, opay) == before_opay + 2000
    assert _balance(client, default) == before_default


def _checkout_line(client, receipt_id):
    with get_db() as db:
        return dict(db.execute("SELECT id FROM income WHERE receipt_id = ?", (receipt_id,)).fetchone())["id"]


def test_without_a_choice_the_default_account_is_used(client, headers):
    default = _default_id(client)
    _add_account(client, headers, "Opay")
    product = _product(client, headers)
    before = _balance(client, default)
    assert _checkout(client, headers, product, 700, checkout_id="no-choice").status_code == 201
    assert _balance(client, default) == before + 700


def test_an_account_from_another_business_is_refused(client, headers):
    product = _product(client, headers)
    response = _checkout(client, headers, product, 500, account_id=999999, checkout_id="foreign")
    assert response.status_code == 400
    assert "Choose an account" in response.get_json()["message"]


def test_an_archived_account_is_refused(client, headers):
    product = _product(client, headers)
    old = _add_account(client, headers, "Old box")
    assert client.put(f"/api/accounts/{old}", json={"archived": True}, headers=headers).status_code == 200
    response = _checkout(client, headers, product, 500, account_id=old, checkout_id="archived")
    assert response.status_code == 400
    assert "archived" in response.get_json()["message"]


def test_the_migration_gives_existing_payments_the_default_account(client, headers):
    default = _default_id(client)
    opay = _add_account(client, headers, "Opay")
    product = _product(client, headers)
    _checkout(client, headers, product, 900, account_id=opay, checkout_id="old-payment")
    with get_db() as db:
        db.execute("UPDATE sale_payments SET account_id = NULL")
        db.commit()
    _sale_payment_accounts()
    with get_db() as db:
        missing = db.execute("SELECT COUNT(*) AS n FROM sale_payments WHERE account_id IS NULL").fetchone()
        assert dict(missing)["n"] == 0
    assert _balance(client, default) >= 900


def test_the_statement_lists_sale_receipts(client, headers):
    opay = _add_account(client, headers, "Opay")
    product = _product(client, headers)
    _checkout(client, headers, product, 1200, account_id=opay, checkout_id="statement")
    items = _statement(client, opay)["receipts"]["items"]
    assert any(r["label"].startswith("Sale payment") and r["amount"] == "1200.00" for r in items)
