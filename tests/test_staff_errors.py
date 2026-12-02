"""The messages the Team form shows when adding a staff member fails. The form matches on the
words "email" and "password", so these tests keep those words in the server's messages."""

import pytest


@pytest.fixture
def headers(signed_in):
    return {"X-CSRFToken": signed_in[1]}


def _staff(client, headers, **over):
    body = {"name": "Chidi", "email": "chidi.pilot@example.com", "password": "Staff1234", "role": "sales", "pages": []}
    body.update(over)
    return client.post("/api/staff", json=body, headers=headers)


def test_a_duplicate_email_says_so_clearly(client, headers):
    assert _staff(client, headers).status_code in (200, 201)
    response = _staff(client, headers)
    assert response.status_code == 400
    message = response.get_json()["message"]
    assert "email" in message.lower() and "already" in message.lower()


def test_a_weak_password_says_what_is_needed(client, headers):
    response = _staff(client, headers, email="weak.pilot@example.com", password="short")
    assert response.status_code == 400
    assert "password" in response.get_json()["message"].lower()
    assert "8 characters" in response.get_json()["message"]
