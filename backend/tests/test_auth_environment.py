"""Sign-in environment surface and account provisioning.

CheckR is institution-controlled infrastructure: there is no demo account and
self-service account creation is closed unless deliberately enabled.
"""

from __future__ import annotations

from tests.conftest import TEACHER


async def test_environment_endpoint_is_public_and_reports_registration(client):
    """No token required: the screen must know this before anyone signs in."""
    resp = await client.get("/api/auth/environment")
    assert resp.status_code == 200
    body = resp.json()
    assert body["environment"] == "test"
    assert body["self_registration_enabled"] is True
    assert "demo_credentials" not in body


async def test_environment_endpoint_has_no_demo_payload_in_production(
    client, monkeypatch
):
    from app.api.routes import auth as auth_routes

    monkeypatch.setattr(auth_routes.settings, "environment", "production")
    body = (await client.get("/api/auth/environment")).json()
    assert body["environment"] == "production"
    assert "demo_credentials" not in body


# --------------------------------------------------------------------------- #
# Account provisioning
# --------------------------------------------------------------------------- #
async def test_registration_is_rejected_when_disabled(client, monkeypatch):
    from app.api.routes import auth as auth_routes

    monkeypatch.setattr(auth_routes.settings, "self_registration_enabled", False)

    resp = await client.post("/api/auth/register", json=TEACHER)
    assert resp.status_code == 403
    assert "institution" in resp.json()["detail"].lower()


async def test_registration_succeeds_when_explicitly_enabled(client):
    resp = await client.post("/api/auth/register", json=TEACHER)
    assert resp.status_code == 201, resp.text


async def test_provisioned_account_can_sign_in_while_registration_is_closed(
    client, monkeypatch, db
):
    """An administrator-provisioned account works even though sign-up is closed."""
    from app.api.routes import auth as auth_routes
    from app.services import auth_service

    monkeypatch.setattr(auth_routes.settings, "self_registration_enabled", False)

    await auth_service.register_user(
        db,
        email=TEACHER["email"],
        full_name=TEACHER["full_name"],
        password=TEACHER["password"],
        department=TEACHER["department"],
    )
    await db.commit()

    assert (await client.post("/api/auth/register", json=TEACHER)).status_code == 403
    resp = await client.post(
        "/api/auth/login",
        json={"email": TEACHER["email"], "password": TEACHER["password"]},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["user"]["email"] == TEACHER["email"]
