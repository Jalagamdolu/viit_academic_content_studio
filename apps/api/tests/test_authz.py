import pytest
from fastapi import HTTPException
from viit_api.auth import CurrentUser
from viit_api.authz import Resource, authorize


def test_authorize_denies_by_default() -> None:
    with pytest.raises(HTTPException) as exc:
        authorize(CurrentUser("u1", "a@example.edu"), "read", Resource("course"))
    assert exc.value.status_code == 403
