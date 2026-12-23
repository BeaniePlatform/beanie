"""Frozen pydantic result models: AuthResult, Issued, and OAuth Finished."""

from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from pydantic import ValidationError

import beanie.auth.oauth as oauth
from beanie._modes import Mode
from beanie._rights import Right
from beanie.auth import AuthResult, Issued, TokenLimit, User
from beanie.auth.oauth import Finished

pytestmark = pytest.mark.unit

ENDS = datetime(2030, 1, 1, tzinfo=UTC)


class Account(User):
    company: str | None = None


def person() -> Account:
    return Account(company="Acme", password_hash="scrypt$x")


def issued() -> Issued:
    return Issued(
        token="bns_secret-access-value",
        kind="access",
        expires_at=ENDS,
        refresh_token="bnr_secret-refresh-value",
        refresh_expires_at=ENDS + timedelta(days=1),
    )


def test_auth_result_defaults() -> None:
    found = AuthResult(user=person())
    assert found.limit is None
    assert found.token is None
    assert found.method == "unknown"
    assert found.cookie is None
    assert found.ambient is False


def test_auth_result_refuses_unknown_key() -> None:
    with pytest.raises(ValidationError) as caught:
        AuthResult(user=person(), **cast(Any, {"scope": ("a",)}))
    assert caught.value.errors()[0]["type"] == "extra_forbidden"


def test_auth_result_cannot_be_changed() -> None:
    found = AuthResult(user=person(), method="session")
    with pytest.raises(ValidationError) as caught:
        cast(Any, found).method = "other"
    assert caught.value.errors()[0]["type"] == "frozen_instance"


def test_auth_result_is_given_by_name() -> None:
    with pytest.raises(TypeError):
        cast(Any, AuthResult)(person())


def test_auth_result_requires_a_user() -> None:
    with pytest.raises(ValidationError) as caught:
        AuthResult(user=cast(Any, object()))
    assert caught.value.errors()[0]["loc"] == ("user",)


def test_auth_result_keeps_limit() -> None:
    limit = TokenLimit(mode=Mode.READ_ONLY, rights={Right.READ})
    assert AuthResult(user=person(), limit=limit).limit == limit


def test_auth_result_model_copy_creates_new_result() -> None:
    first = AuthResult(user=person(), method="session")
    second = first.model_copy(update={"cookie": "sid", "ambient": True})
    assert (second.cookie, second.ambient) == ("sid", True)
    assert (first.cookie, first.ambient) == (None, False)
    assert second.user is first.user


def test_issued_defaults() -> None:
    one = Issued(token="t", kind="session", expires_at=None)
    assert one.refresh_token is None
    assert one.refresh_expires_at is None


def test_issued_is_given_by_name() -> None:
    with pytest.raises(TypeError):
        cast(Any, Issued)("t", "session", None)


def test_an_unknown_key_of_issued_is_refused_by_pydantic() -> None:
    with pytest.raises(ValidationError) as caught:
        Issued(
            token="t",
            kind="session",
            expires_at=None,
            **cast(Any, {"refresh": "x"}),
        )
    assert caught.value.errors()[0]["type"] == "extra_forbidden"


def test_a_missing_token_is_refused_by_pydantic() -> None:
    with pytest.raises(ValidationError) as caught:
        cast(Any, Issued)(kind="session", expires_at=None)
    assert caught.value.errors()[0]["loc"] == ("token",)


def test_issued_cannot_be_changed() -> None:
    with pytest.raises(ValidationError) as caught:
        cast(Any, issued()).token = "other"
    assert caught.value.errors()[0]["type"] == "frozen_instance"


def test_neither_secret_of_issued_is_in_its_repr() -> None:
    text = repr(issued())
    assert "secret-access-value" not in text
    assert "secret-refresh-value" not in text
    assert "kind='access'" in text


def test_issued_with_the_same_values_is_equal_and_hashable() -> None:
    assert issued() == issued()
    assert hash(issued()) == hash(issued())


def test_finished_is_published_by_beanie_auth_oauth() -> None:
    assert oauth.Finished is Finished
    assert "Finished" in oauth.__all__


def test_finished_holds_the_issued_and_defaults_the_policy_to_web() -> None:
    done = Finished(user="ann", issued=issued(), next_url="/", linked=False)
    assert done.policy == "web"
    assert done.issued == issued()
    assert done.user == "ann"


def test_a_linked_account_has_no_issued() -> None:
    done = Finished(
        user="ann", issued=None, next_url="/x", linked=True, policy="mobile"
    )
    assert (done.issued, done.linked, done.policy) == (None, True, "mobile")


def test_finished_is_given_by_name() -> None:
    with pytest.raises(TypeError):
        cast(Any, Finished)("ann", None, "/", True)


def test_an_unknown_key_of_finished_is_refused_by_pydantic() -> None:
    with pytest.raises(ValidationError) as caught:
        Finished(
            user="a",
            issued=None,
            next_url="/",
            linked=True,
            **cast(Any, {"plan": "x"}),
        )
    assert caught.value.errors()[0]["type"] == "extra_forbidden"


def test_finished_refuses_an_issued_that_is_not_one() -> None:
    with pytest.raises(ValidationError) as caught:
        Finished(
            user="a",
            issued=cast(Any, "token"),
            next_url="/",
            linked=False,
        )
    assert caught.value.errors()[0]["loc"] == ("issued",)


def test_finished_cannot_be_changed() -> None:
    done = Finished(user="a", issued=None, next_url="/", linked=True)
    with pytest.raises(ValidationError) as caught:
        cast(Any, done).next_url = "/other"
    assert caught.value.errors()[0]["type"] == "frozen_instance"


def test_the_secrets_of_the_issued_in_finished_stay_out_of_its_repr() -> None:
    done = Finished(user="a", issued=issued(), next_url="/", linked=False)
    text = repr(done)
    assert "secret-access-value" not in text
    assert "secret-refresh-value" not in text
