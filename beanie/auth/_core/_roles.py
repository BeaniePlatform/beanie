"""Roles in the database of `Auth`."""

from __future__ import annotations

import secrets
from contextlib import suppress
from datetime import datetime, timedelta
from typing import Any

from pydantic import ValidationError
from pymongo.errors import DuplicateKeyError, PyMongoError

from beanie._time import as_utc
from beanie.auth._core._base import AuthBase, UserT, log
from beanie.auth._models import StoredRole
from beanie.auth._permissions import (
    ADMINISTRATOR,
    Role,
    RoleBased,
)
from beanie.exceptions import (
    AccessError,
    AuthSetupError,
    RoleConflictError,
)

# how long a dead editor can hold the edit guard
_EDIT_LEASE = timedelta(seconds=60)


class AuthRoles(AuthBase[UserT]):
    # -- roles in the database --------------------------------------------------------

    async def _merged_roles(
        self,
        role_model: type[StoredRole],
        *,
        omit_stored: str | None = None,
        ignore_cache: bool = False,
    ) -> dict[str, Role]:
        """The roles in code, with the stored ones over them. A stored role
        that holds a name no enum of the `Auth` has is refused alone: it is
        logged with the way out and left out, the others work."""
        merged = dict(self._code_roles)
        for stored in await role_model.find_all(
            ignore_cache=ignore_cache
        ).to_list():
            if stored.name == omit_stored or stored.name == ADMINISTRATOR.name:
                continue
            try:
                merged[stored.name] = stored.to_role(self.registry)
            except (AuthSetupError, AccessError, ValidationError) as error:
                hint = getattr(error, "beanie_hint", "")
                detail = f"{error} ({hint})" if hint else str(error)
                log.warning(
                    "the stored role %r is left out: %s", stored.name, detail
                )
        return merged

    @staticmethod
    async def _roles_state(
        role_model: type[StoredRole],
    ) -> tuple[int, datetime | None]:
        count = await role_model.find_all().count()
        latest = (
            await role_model.find_all().sort("-updated_at").limit(1).to_list()
        )
        return (count, as_utc(latest[0].updated_at) if latest else None)

    async def load_roles(self) -> None:
        """
        Read the roles of the database and put them over the roles in code.
        """
        if self.role_model is None:
            return
        with self._in_database():
            state = await self._roles_state(self.role_model)
            merged = await self._merged_roles(self.role_model)
        self.authorizer = RoleBased(merged, self._rules, self.registry)
        self._roles_stamp = state
        self._roles_loaded_at = self._now()

    async def _refresh_roles(self) -> None:
        if self.role_model is None:
            return
        now = self._now()
        loaded = self._roles_loaded_at
        if loaded is None:
            await self.load_roles()
        elif now - loaded >= self.roles_ttl:
            # read the stored graph at every interval, so a committed
            # edit is found whatever clock the editing host had
            await self.load_roles()

    def _guard_collection(self, role_model: type[StoredRole]) -> Any:
        roles = role_model.get_pymongo_collection(self._pinned_database())
        return roles.database[f"{roles.name}_guard"]

    async def _begin_edit(self, role_model: type[StoredRole]) -> str:
        """Take the edit guard before anything is read or written.

        The guard is one document next to the roles. It is taken with one
        atomic write that succeeds only when no other edit holds it, so two
        overlapping edits cannot both check the graph: the second one gets a
        `RoleConflictError` at once. A holder that died keeps the guard only
        until its lease ends.
        """
        now = self._now()
        token = secrets.token_hex(8)
        free = {
            "_id": "roles",
            "$or": [{"until": None}, {"until": {"$lte": now}}],
        }
        try:
            await self._guard_collection(role_model).update_one(
                free,
                {"$set": {"owner": token, "until": now + _EDIT_LEASE}},
                upsert=True,
            )
        except DuplicateKeyError as error:
            # the guard document exists and is held: the upsert of a second
            # document with the same _id is refused
            raise RoleConflictError(
                "another edit of the roles is running",
                hint="Wait a moment and repeat the edit.",
            ) from error
        return token

    async def _end_edit(
        self, role_model: type[StoredRole], token: str
    ) -> None:
        # a release that fails must not hide the error of the edit; the lease
        # frees the guard anyway
        with suppress(PyMongoError):
            await self._guard_collection(role_model).update_one(
                {"_id": "roles", "owner": token},
                {"$set": {"owner": None, "until": None}},
            )

    def _prepare_role_write(self, call: str, role: Role) -> type[StoredRole]:
        model = self._need_role_model(call)
        self._need_not_built_in(role.name)
        for right in role.rights:
            self.registry.check(right)
        return model

    def _role_fields(
        self, model: type[StoredRole], role: Role
    ) -> dict[Any, Any]:
        return {
            **model.fields_of(role),
            "updated_at": self._now(),
        }

    async def create_role(self, role: Role) -> None:
        """Insert a new role in the database. Works at once here. Refuses
        with `RoleConflictError` if a role with the same name already exists."""
        model = self._prepare_role_write("create_role", role)
        with self._in_database():
            try:
                await model(
                    name=role.name, **self._role_fields(model, role)
                ).insert()
            except DuplicateKeyError as error:
                raise RoleConflictError(
                    f"role {role.name!r} already exists",
                    hint="Use save_role() to update an existing role, or choose a different role name.",
                ) from error
            await self.load_roles()

    async def save_role(self, role: Role) -> None:
        """Make or change a role in the database. Works at once here. The
        name of the built-in role is not given away."""
        model = self._prepare_role_write("save_role", role)
        with self._in_database():
            token = await self._begin_edit(model)
            try:
                stored = await model.find_one(
                    {"name": role.name}, ignore_cache=True
                )
                fields = self._role_fields(model, role)
                if stored is None:
                    try:
                        await model(name=role.name, **fields).insert()
                    except DuplicateKeyError as error:
                        raise RoleConflictError(
                            "another edit of the roles is running",
                            hint="Wait a moment and repeat the edit.",
                        ) from error
                else:
                    await stored.set(fields)
            finally:
                await self._end_edit(model, token)
            await self.load_roles()

    async def delete_role(self, name: str) -> None:
        """Delete a database role. A role in code with the same name stays."""
        model = self._need_role_model("delete_role")
        self._need_not_built_in(name)
        with self._in_database():
            token = await self._begin_edit(model)
            try:
                stored = await model.find_one(
                    {"name": name}, ignore_cache=True
                )
                if stored is not None:
                    await stored.delete()
            finally:
                await self._end_edit(model, token)
            await self.load_roles()

    def _need_role_model(self, call: str) -> type[StoredRole]:
        if self.role_model is None:
            raise AuthSetupError(
                f"{call} needs a role_model: "
                "Auth(rights=RightsSettings(role_model=...))",
                hint="Configure Auth(rights=RightsSettings(role_model=...)) to manage database roles.",
            )
        return self.role_model

    @staticmethod
    def _need_not_built_in(name: str) -> None:
        if name == ADMINISTRATOR.name:
            raise AuthSetupError(
                f"{name!r} is the built-in role and cannot be changed",
                hint="Choose another name for your own role.",
            )
