"""API tests for the auth endpoints (HTTP surface, envelopes, error codes)."""

from __future__ import annotations

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.repositories.user import UserRepository

REGISTER = "/api/v1/auth/register"
LOGIN = "/api/v1/auth/login"
REFRESH = "/api/v1/auth/refresh"
LOGOUT = "/api/v1/auth/logout"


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


async def test_logout_requires_authentication(client: AsyncClient) -> None:
    response = await client.post(LOGOUT, json={"refresh_token": "whatever"})
    assert response.status_code == 401
    assert response.json()["code"] == 40101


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
    response = await client.post(
        LOGOUT, json={"refresh_token": data["refresh_token"]}, headers=headers
    )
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
