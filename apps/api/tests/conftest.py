"""Shared fixtures: test signing key, token factory, unit and DB-backed clients.

DB-backed tests need the local Supabase database (`npx supabase db start`, seeded).
They are skipped when it is unreachable, unless REQUIRE_DB=1 (CI database job).
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
import uuid
from collections.abc import Callable, Iterator
from typing import Any

import jwt
import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from viit_api.auth import TokenVerifier
from viit_api.main import create_app
from viit_core.config import Settings
from viit_core.storage import InMemoryStorage

if sys.platform == "win32":
    # psycopg's async driver needs the selector event loop on Windows.
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://api_app:api-app-local-only@127.0.0.1:54322/postgres"
)
ALLOWED_DOMAIN = "viit.test"
ISSUER = "https://auth.test.invalid/auth/v1"
KID = "test-key-1"

# Seed users (supabase/seed.sql)
USERS: dict[str, tuple[str, str]] = {
    "faculty_a": ("a0000000-0000-4000-8000-000000000001", "faculty_a@viit.test"),
    "faculty_b": ("a0000000-0000-4000-8000-000000000002", "faculty_b@viit.test"),
    "hod_cse": ("a0000000-0000-4000-8000-000000000003", "hod_cse@viit.test"),
    "hod_ece": ("a0000000-0000-4000-8000-000000000004", "hod_ece@viit.test"),
    "iqac_1": ("a0000000-0000-4000-8000-000000000005", "iqac_1@viit.test"),
    "admin_1": ("a0000000-0000-4000-8000-000000000006", "admin_1@viit.test"),
    "inactive_1": ("a0000000-0000-4000-8000-000000000007", "inactive_1@viit.test"),
    "outsider_1": ("a0000000-0000-4000-8000-000000000008", "outsider_1@elsewhere.test"),
}
DEPT_CSE = "d0000000-0000-4000-8000-000000000001"
DEPT_ECE = "d0000000-0000-4000-8000-000000000002"
REGULATION = "c0000000-0000-4000-8000-000000000001"
COURSE_CSE = "c1000000-0000-4000-8000-000000000001"
COURSE_ECE = "c1000000-0000-4000-8000-000000000002"
OFFERING_A = "e0000000-0000-4000-8000-000000000001"
OFFERING_B = "e0000000-0000-4000-8000-000000000002"

_PRIVATE_KEY = ec.generate_private_key(ec.SECP256R1())
_JWK = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(_PRIVATE_KEY.public_key()))
_JWK.update({"kid": KID, "alg": "ES256", "use": "sig"})
JWK_SET = {"keys": [_JWK]}

# API tests queue jobs on their own queue: a running worker never picks them up.
TEST_QUEUE = f"test_api_{uuid.uuid4().hex[:12]}"

# Shared in-memory Storage for API tests (no Supabase Storage needed).
STORAGE = InMemoryStorage()
WORKER_TEST_URL = os.environ.get(
    "TEST_WORKER_DATABASE_URL",
    "postgresql://worker_app:worker-app-local-only@127.0.0.1:54322/postgres",
)


def make_token(
    sub: str,
    email: str,
    *,
    expires_in: int = 300,
    key: Any = None,
    kid: str = KID,
    audience: str = "authenticated",
    issuer: str = ISSUER,
) -> str:
    now = int(time.time())
    claims = {
        "sub": sub,
        "email": email,
        "aud": audience,
        "iss": issuer,
        "role": "authenticated",
        "iat": now,
        "exp": now + expires_in,
    }
    return jwt.encode(claims, key or _PRIVATE_KEY, algorithm="ES256", headers={"kid": kid})


def headers_for(user: str, **kwargs: Any) -> dict[str, str]:
    sub, email = USERS[user]
    return {"Authorization": f"Bearer {make_token(sub, email, **kwargs)}"}


def make_settings(database_url: str = "") -> Settings:
    return Settings(
        app_env="test",
        log_level="WARNING",
        database_url=database_url,
        allowed_email_domain=ALLOWED_DOMAIN,
        job_queue=TEST_QUEUE,
    )


def make_verifier() -> TokenVerifier:
    return TokenVerifier(jwk_set=JWK_SET, issuer=ISSUER)


@pytest.fixture
def unit_client() -> Iterator[TestClient]:
    """App with a real verifier but no database."""
    app = create_app(make_settings(), verifier=make_verifier(), storage=STORAGE)
    with TestClient(app) as client:
        yield client


def _db_reachable() -> bool:
    try:
        with psycopg.connect(TEST_DATABASE_URL, connect_timeout=2):
            return True
    except psycopg.Error:
        return False


@pytest.fixture(scope="session")
def db_url() -> str:
    if not _db_reachable():
        if os.environ.get("REQUIRE_DB") == "1":
            pytest.fail(f"database not reachable at {TEST_DATABASE_URL}")
        pytest.skip("local Supabase database not running (npx supabase db start)")
    return TEST_DATABASE_URL


@pytest.fixture(scope="session")
def db_client(db_url: str) -> Iterator[TestClient]:
    """App wired to the seeded local database as api_app."""
    app = create_app(make_settings(db_url), verifier=make_verifier(), storage=STORAGE)
    with TestClient(app) as client:
        yield client


@pytest.fixture
def as_user(db_url: str) -> Callable[[str, str], list[tuple[Any, ...]]]:
    """Run a read query directly in Postgres as a seed user (role authenticated + claims)."""

    def run(user: str, query: str) -> list[tuple[Any, ...]]:
        sub, _ = USERS[user]
        with psycopg.connect(db_url) as conn, conn.transaction():
            conn.execute("set local role authenticated")
            conn.execute(
                "select set_config('request.jwt.claims', %s, true)", (json.dumps({"sub": sub}),)
            )
            return conn.execute(query).fetchall()

    return run


def unique(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:6].upper()}"
