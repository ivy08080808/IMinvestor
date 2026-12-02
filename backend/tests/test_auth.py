"""Registration creates the account and login issues the token."""

from uuid import uuid4

from app.constants import INITIAL_CASH, ROLE_USER
from app.services import auth_service


def test_registration_returns_profile_and_requires_separate_login(conn):
    name = f"test_{uuid4().hex[:12]}"
    email = f"{name}@example.test"
    password = "test-password"

    user = auth_service.register(conn, name, email, password)

    assert user == {"user_id": user["user_id"], "user_name": name, "email": email, "role": ROLE_USER}
    account = conn.execute(
        "SELECT available_cash, frozen_cash FROM account WHERE user_id = %s", (user["user_id"],)
    ).fetchone()
    assert account == {"available_cash": INITIAL_CASH, "frozen_cash": 0}

    result = auth_service.login(conn, name, password)
    assert result["access_token"]
    assert result["user"] == user
