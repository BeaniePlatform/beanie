"""Token limits in `Accounts`: `TokenLimit` creation, narrowing, refusal above
the person's rights, and `Policy` enforcement."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from beanie._modes import Mode
from beanie._rights import Group, Right
from beanie._rights_patterns import Name
from beanie.auth import ADMINISTRATOR, TokenLimit
from beanie.exceptions import AccessError
from beanie.platform.access import AccessRole, Collections
from beanie.platform.access._accounts import Accounts
from beanie.platform.access._policy import Policy
from tests.support.database import scratch_database

pytestmark = pytest.mark.feature

DATA = {r for r in Right if r.group is Group.DATA}
EDITOR = AccessRole(
    name="editor",
    mode=Mode.NO_DELETE,
    collections=Collections.ALL,
    rights={
        Right.READ,
        Right.QUERY,
        Right.EXPORT,
        Right.HISTORY,
        Right.CREATE,
        Right.EDIT,
    },
)
VIEWER = AccessRole(
    name="viewer",
    mode=Mode.READ_ONLY,
    collections=Collections.ALL,
    rights={Right.READ, Right.QUERY},
)


@pytest.fixture
async def accounts() -> AsyncIterator[Accounts]:
    async with scratch_database("acc_tok_rights") as db:
        found = Accounts(db)
        await found._start()
        await found.create_role(EDITOR)
        await found.create_role(VIEWER)
        await found.create_user("root", [ADMINISTRATOR.name])
        await found.create_user("ed", [EDITOR.name])
        await found.create_user("vi", [VIEWER.name])
        yield found


async def test_token_holds_chosen_limit_and_enforces_through_policy(
    accounts: Accounts,
) -> None:
    limit = TokenLimit(
        mode=Mode.NO_DELETE,
        rights={Right.READ, Right.CREATE},
        collections=(Name("orders"),),
    )
    secret, token = await accounts.create_token(
        "ed",
        "feeder",
        mode=Mode.NO_DELETE,
        rights={Right.READ, Right.CREATE},
        collections=(Name("orders"),),
    )
    assert token.limit == limit
    assert (await accounts.tokens("ed"))[0].limit == limit

    principal = await accounts.find_token(secret)
    assert principal is not None
    policy = Policy(mode=Mode.FULL, person=principal.effective)
    assert Right.READ in policy.rights_of("orders")
    assert Right.CREATE in policy.rights_of("orders")
    assert Right.EDIT not in policy.rights_of("orders")
    assert Right.QUERY not in policy.rights_of("orders")
    assert Right.READ not in policy.rights_of("customers")


async def test_token_cannot_exceed_user_rights_or_mode(
    accounts: Accounts,
) -> None:
    with pytest.raises(AccessError) as raised:
        await accounts.create_token(
            "ed",
            "big",
            mode=Mode.FULL,
            rights={Right.READ, Right.DELETE},
        )
    assert raised.value.beanie_hint
    assert await accounts.tokens("ed") == []

    with pytest.raises(AccessError):
        await accounts.create_token(
            "vi",
            "x",
            mode=Mode.NO_DELETE,
            rights={Right.EDIT},
        )


async def test_admin_can_grant_all_data_rights_and_default_token_matches_user(
    accounts: Accounts,
) -> None:
    limit = TokenLimit(mode=Mode.FULL, rights=DATA)
    _, token = await accounts.create_token(
        "root", "all", mode=Mode.FULL, rights=DATA
    )
    assert token.limit == limit

    secret, plain = await accounts.create_token("ed", "plain")
    assert plain.limit is None
    principal = await accounts.find_token(secret)
    assert principal is not None
    policy = Policy(mode=Mode.NO_DELETE, person=principal.effective)
    assert policy.rights_of("orders") == EDITOR.rights
