"""API tests for the auth endpoints (HTTP surface, envelopes, error codes)."""

from __future__ import annotations

import uuid

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.config import Settings
from app.core.security import create_access_token
from app.repositories.user import UserRepository

REGISTER = "/api/v1/auth/register"
LOGIN = "/api/v1/auth/login"
REFRESH = "/api/v1/auth/refresh"
LOGOUT = "/api/v1/auth/logout"
PASSWORD = "/api/v1/auth/password"


async def _register(client: AsyncClient, email: str = "api@example.com") -> None:
    response = await client.post(
        REGISTER, json={"email": email, "password": "Password123", "nickname": "Api"}
    )
    assert response.status_code == 201


async def _login(client: AsyncClient, email: str = "api@example.com") -> dict[str, object]:
    response = await client.post(LOGIN, json={"email": email, "password": "Password123"})
    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0
    return body["data"]  # type: ignore[no-any-return]


async def test_health_liveness(client: AsyncClient) -> None:
    response = await client.get("/health/live")
    assert response.status_code == 200
    assert response.json()["data"]["status"] == "alive"


async def test_register_success_envelope(client: AsyncClient) -> None:
    response = await client.post(
        REGISTER, json={"email": "new@example.com", "password": "Password123", "nickname": "N"}
    )
    assert response.status_code == 201
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["email"] == "new@example.com"
    assert "password" not in body["data"]


async def test_register_duplicate_email(client: AsyncClient) -> None:
    await _register(client)
    response = await client.post(
        REGISTER, json={"email": "api@example.com", "password": "Password123"}
    )
    assert response.status_code == 409
    assert response.json()["code"] == 40901


async def test_register_weak_password_validation(client: AsyncClient) -> None:
    response = await client.post(REGISTER, json={"email": "weak@example.com", "password": "short"})
    assert response.status_code == 422
    assert response.json()["code"] == 42201


async def test_login_success_returns_tokens(client: AsyncClient) -> None:
    await _register(client)
    data = await _login(client)
    assert data["token_type"] == "Bearer"
    assert data["access_token"]
    assert data["refresh_token"]
    assert data["user"]["email"] == "api@example.com"


async def test_login_wrong_password(client: AsyncClient) -> None:
    await _register(client)
    response = await client.post(
        LOGIN, json={"email": "api@example.com", "password": "WrongPassword1"}
    )
    assert response.status_code == 401
    assert response.json()["code"] == 40106


async def test_logout_does_not_require_access_token(client: AsyncClient) -> None:
    # Nonexistent, malformed and already-invalid refresh tokens are deliberately
    # indistinguishable: every request gets the same success envelope.
    for token in ("whatever", "", "not-a-real-refresh-token"):
        response = await client.post(LOGOUT, json={"refresh_token": token})
        if token == "":
            assert response.status_code == 422
        else:
            assert response.status_code == 200
            assert response.json() == {"code": 0, "message": "success", "data": None}


async def test_logout_ignores_invalid_access_token(client: AsyncClient) -> None:
    await _register(client)
    data = await _login(client)
    response = await client.post(
        LOGOUT,
        json={"refresh_token": data["refresh_token"]},
        headers={"Authorization": "Bearer definitely-expired-or-invalid"},
    )
    assert response.status_code == 200
    assert response.json() == {"code": 0, "message": "success", "data": None}
    refreshed = await client.post(REFRESH, json={"refresh_token": data["refresh_token"]})
    assert refreshed.status_code == 401


async def test_password_change_api_revokes_every_credential(client: AsyncClient) -> None:
    await _register(client)
    data = await _login(client)
    headers = {"Authorization": f"Bearer {data['access_token']}"}

    response = await client.post(
        PASSWORD,
        json={"old_password": "Password123", "new_password": "NewPassword456"},
        headers=headers,
    )
    assert response.status_code == 200
    assert response.json() == {"code": 0, "message": "success", "data": None}

    old_access = await client.get("/api/v1/tasks", headers=headers)
    assert old_access.status_code == 401
    assert old_access.json()["code"] == 40103
    old_refresh = await client.post(REFRESH, json={"refresh_token": data["refresh_token"]})
    assert old_refresh.status_code == 401

    old_login = await client.post(
        LOGIN, json={"email": "api@example.com", "password": "Password123"}
    )
    assert old_login.status_code == 401
    new_login = await client.post(
        LOGIN, json={"email": "api@example.com", "password": "NewPassword456"}
    )
    assert new_login.status_code == 200
    new_refresh = await client.post(
        REFRESH, json={"refresh_token": new_login.json()["data"]["refresh_token"]}
    )
    assert new_refresh.status_code == 200


async def test_password_change_requires_access_token_and_old_password(
    client: AsyncClient,
) -> None:
    await _register(client)
    data = await _login(client)
    headers = {"Authorization": f"Bearer {data['access_token']}"}

    unauthenticated = await client.post(
        PASSWORD, json={"old_password": "Password123", "new_password": "NewPassword456"}
    )
    assert unauthenticated.status_code == 401
    assert unauthenticated.json()["code"] == 40101

    wrong_old = await client.post(
        PASSWORD,
        json={"old_password": "WrongPassword1", "new_password": "NewPassword456"},
        headers=headers,
    )
    assert wrong_old.status_code == 401
    assert wrong_old.json()["code"] == 40106

    weak_new = await client.post(
        PASSWORD,
        json={"old_password": "Password123", "new_password": "short"},
        headers=headers,
    )
    assert weak_new.status_code == 422
    assert weak_new.json()["code"] == 42201

    # No failed attempt changed the account.
    still_valid = await client.post(REFRESH, json={"refresh_token": data["refresh_token"]})
    assert still_valid.status_code == 200


async def test_logout_with_rotated_ancestor_revokes_successor(client: AsyncClient) -> None:
    await _register(client)
    data = await _login(client)
    rotated = await client.post(REFRESH, json={"refresh_token": data["refresh_token"]})
    assert rotated.status_code == 200
    successor = rotated.json()["data"]["refresh_token"]

    response = await client.post(LOGOUT, json={"refresh_token": data["refresh_token"]})
    assert response.status_code == 200
    assert response.json() == {"code": 0, "message": "success", "data": None}

    # The rotated ancestor still identified the family and revoked its successor.
    rejected = await client.post(REFRESH, json={"refresh_token": successor})
    assert rejected.status_code == 401


async def test_logout_works_with_an_expired_access_token(
    client: AsyncClient, settings: Settings
) -> None:
    await _register(client)
    data = await _login(client)
    expired_settings = settings.model_copy(update={"access_token_expire_minutes": -1})
    expired = create_access_token(
        expired_settings,
        uuid.UUID(str(data["user"]["id"])),
        int(data["user"].get("token_version", 0)),
    )

    response = await client.post(
        LOGOUT,
        json={"refresh_token": data["refresh_token"]},
        headers={"Authorization": f"Bearer {expired}"},
    )
    assert response.status_code == 200
    assert response.json() == {"code": 0, "message": "success", "data": None}
    refreshed = await client.post(REFRESH, json={"refresh_token": data["refresh_token"]})
    assert refreshed.status_code == 401


async def test_logout_success_and_refresh_fails_afterwards(client: AsyncClient) -> None:
    await _register(client)
    data = await _login(client)
    headers = {"Authorization": f"Bearer {data['access_token']}"}

    logout = await client.post(
        LOGOUT, json={"refresh_token": data["refresh_token"]}, headers=headers
    )
    assert logout.status_code == 200

    refreshed = await client.post(REFRESH, json={"refresh_token": data["refresh_token"]})
    assert refreshed.status_code == 401


async def test_refresh_rotates_token(client: AsyncClient) -> None:
    await _register(client)
    data = await _login(client)
    response = await client.post(REFRESH, json={"refresh_token": data["refresh_token"]})
    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0
    assert body["data"]["refresh_token"] != data["refresh_token"]


async def test_token_version_invalidates_access_token(
    client: AsyncClient, session_factory: async_sessionmaker
) -> None:
    await _register(client)
    data = await _login(client)
    user_id = data["user"]["id"]

    import uuid

    async with session_factory() as session:
        await UserRepository(session).bump_token_version(uuid.UUID(str(user_id)))
        await session.commit()

    headers = {"Authorization": f"Bearer {data['access_token']}"}
    response = await client.get("/api/v1/tasks", headers=headers)
    assert response.status_code == 401
    assert response.json()["code"] == 40103


async def test_account_locked_after_repeated_failures(client: AsyncClient) -> None:
    await _register(client)
    for _ in range(5):
        response = await client.post(
            LOGIN, json={"email": "api@example.com", "password": "WrongPassword1"}
        )
        assert response.status_code == 401

    locked = await client.post(LOGIN, json={"email": "api@example.com", "password": "Password123"})
    assert locked.status_code == 403
    assert locked.json()["code"] == 40105
