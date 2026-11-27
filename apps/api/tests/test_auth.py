"""Token verification and the 401/403 rules that apply before the database is touched."""

from __future__ import annotations

import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from viit_api.auth import email_allowed
from viit_api.main import create_app

from .conftest import USERS, headers_for, make_settings, make_token, make_verifier

PUBLIC_PATHS = {"/health", "/docs", "/docs/oauth2-redirect", "/openapi.json"}


def _protected_routes() -> list[tuple[str, str]]:
    """Every API operation from the OpenAPI schema, with ids filled in."""
    app = create_app(make_settings(), verifier=make_verifier())
    routes: list[tuple[str, str]] = []
    for path, operations in app.openapi()["paths"].items():
        if path in PUBLIC_PATHS:
            continue
        concrete = "/".join(
            "00000000-0000-4000-8000-000000000000" if seg.startswith("{") else seg
            for seg in path.split("/")
        )
        routes += [(method.upper(), concrete) for method in sorted(operations)]
    return routes


PROTECTED = _protected_routes()


def test_every_route_is_covered() -> None:
    """Guard: new routes are automatically part of the 401 test below."""
    assert ("GET", "/me") in PROTECTED
    assert len(PROTECTED) >= 13


@pytest.mark.parametrize(("method", "path"), PROTECTED)
def test_every_protected_route_requires_a_token(
    unit_client: TestClient, method: str, path: str
) -> None:
    assert unit_client.request(method, path).status_code == 401


@pytest.mark.parametrize(("method", "path"), PROTECTED)
def test_every_protected_route_rejects_a_forged_token(
    unit_client: TestClient, method: str, path: str
) -> None:
    other_key = ec.generate_private_key(ec.SECP256R1())
    sub, email = USERS["admin_1"]
    bad = {"Authorization": f"Bearer {make_token(sub, email, key=other_key)}"}
    assert unit_client.request(method, path, headers=bad).status_code == 401


def test_health_is_public(unit_client: TestClient) -> None:
    assert unit_client.get("/health").status_code == 200


@pytest.mark.parametrize(
    "headers",
    [
        {"Authorization": "Bearer"},
        {"Authorization": "Basic abc"},
        {"Authorization": "Bearer not-a-jwt"},
    ],
)
def test_malformed_tokens_are_401(unit_client: TestClient, headers: dict[str, str]) -> None:
    response = unit_client.get("/me", headers=headers)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_expired_token_is_401(unit_client: TestClient) -> None:
    assert (
        unit_client.get("/me", headers=headers_for("admin_1", expires_in=-120)).status_code == 401
    )


def test_wrong_audience_is_401(unit_client: TestClient) -> None:
    assert (
        unit_client.get("/me", headers=headers_for("admin_1", audience="anon")).status_code == 401
    )


def test_wrong_issuer_is_401(unit_client: TestClient) -> None:
    headers = headers_for("admin_1", issuer="https://evil.invalid/auth/v1")
    assert unit_client.get("/me", headers=headers).status_code == 401


def test_unknown_key_id_is_401(unit_client: TestClient) -> None:
    assert unit_client.get("/me", headers=headers_for("admin_1", kid="other")).status_code == 401


def test_wrong_domain_is_403_before_db(unit_client: TestClient) -> None:
    response = unit_client.get("/me", headers=headers_for("outsider_1"))
    assert response.status_code == 403


def test_valid_token_without_database_is_503(unit_client: TestClient) -> None:
    assert unit_client.get("/me", headers=headers_for("admin_1")).status_code == 503


def test_correlation_id_is_echoed(unit_client: TestClient) -> None:
    response = unit_client.get("/health", headers={"X-Request-ID": "abc-123"})
    assert response.headers["x-request-id"] == "abc-123"
    generated = unit_client.get("/health", headers={"X-Request-ID": "bad id with spaces"})
    assert generated.headers["x-request-id"] != "bad id with spaces"


@pytest.mark.parametrize(
    ("email", "domain", "expected"),
    [
        ("a@viit.test", "viit.test", True),
        ("A@VIIT.TEST", "viit.test", True),
        ("a@sub.viit.test", "viit.test", False),
        ("a@viit.test.evil", "viit.test", False),
        ("a@viit.test", "", False),
        (None, "viit.test", False),
    ],
)
def test_email_allowed(email: str | None, domain: str, expected: bool) -> None:
    assert email_allowed(email, domain) is expected
