"""Product photos on the inventory list.

Photos are set from the Website builder and stored on the product. The inventory
list must return them, so the Inventory page can show them.
"""

import pytest

from server.database import get_db


@pytest.fixture
def headers(signed_in):
    return {"X-CSRFToken": signed_in[1]}


def _add_product(client, headers, name):
    response = client.post(
        "/api/inventory-presets",
        json={"item_name": name, "price": 1500, "stock": 4},
        headers=headers,
    )
    assert response.status_code == 201
    return response.get_json()["preset"]["id"]


def _set_photo(product_id, url):
    with get_db() as db:
        db.execute("UPDATE inventory_presets SET image_url = ? WHERE id = ?", (url, product_id))


def test_inventory_list_returns_the_product_photo(client, headers):
    with_photo = _add_product(client, headers, "Ankara bag")
    _set_photo(with_photo, "/media/abc123")

    listed = {p["id"]: p for p in client.get("/api/inventory-presets").get_json()["presets"]}
    assert listed[with_photo]["image_url"] == "/media/abc123"


def test_product_without_a_photo_returns_an_empty_image_url(client, headers):
    plain = _add_product(client, headers, "Plain tee")

    listed = {p["id"]: p for p in client.get("/api/inventory-presets").get_json()["presets"]}
    assert listed[plain]["image_url"] == ""
