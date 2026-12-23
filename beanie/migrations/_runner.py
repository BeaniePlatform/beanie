import importlib.util
import inspect
import logging
import os
import stat
import sys
from collections.abc import Callable, Collection
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any
from uuid import uuid4

from pymongo.asynchronous.client_session import AsyncClientSession
from pymongo.asynchronous.database import AsyncDatabase

from beanie._encryption._prepare import prepare as prepare_encryption
from beanie._odm.database_context import bound_database
from beanie._odm.fields import PydanticObjectId
from beanie._odm.utils.close_match import close_match
from beanie._odm.utils.init.class_setup import (
    declared_indexes,
    plan_of_set_up_class,
)
from beanie._odm.utils.init.indexes import IndexSync
from beanie._odm.utils.init.orchestrator import Initializer
from beanie.documents import Document
from beanie.exceptions import MigrationError, MigrationFolderNotFoundError
from beanie.migrations._controllers._base import BaseMigrationController
from beanie.migrations._controllers._iterative import IterativeMigration
from beanie.migrations._database import MigrationContext
from beanie.migrations._lease import DEFAULT_LEASE_SECONDS, MigrationLease
from beanie.migrations._models import (
    MigrationLog,
    RunningDirections,
    RunningMode,
)

logger = logging.getLogger(__name__)


def _status_or_none(entry: Path) -> os.stat_result | None:
    """The status of a folder entry; None for a link to nothing. Other errors
    (no right to search the folder) are for the caller."""
    try:
        return entry.stat()
    except FileNotFoundError:
        return None


def _migration_controllers(cls: type | None) -> list[BaseMigrationController]:
    """The migration functions that a Forward or Backward class holds, in
    the order they are written: base classes first, and a name written again
    in a subclass keeps its place with the function of the subclass."""
    found: dict[str, BaseMigrationController] = {}
    for klass in reversed(cls.__mro__ if cls is not None else ()):
        for name, value in vars(klass).items():
            if isinstance(value, BaseMigrationController):
                found[name] = value
    return list(found.values())


def _classes_of(file: Path) -> tuple[type | None, type | None]:
    """Run a migration file as a module of its own and give back its
    Forward and Backward classes (None for a missing one).

    The module gets a private unique name, so a file called json.py or
    typing.py never replaces the real module, and a failed load removes only
    its own entry. The entry stays after a good load: the classes of the file
    need their module to resolve their annotations."""
    module_name = f"_beanie_migration_{uuid4().hex}_{file.stem}"
    spec = importlib.util.spec_from_file_location(module_name, file)
    if spec is None or spec.loader is None:
        raise MigrationError(
            f"The migration file {file.name} cannot be loaded: no loader "
            "for this file",
            hint="Name the file *.py and keep it in the migration folder.",
        )
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        try:
            spec.loader.exec_module(module)
        except Exception as error:
            raise MigrationError(
                f"The migration file {file.name} cannot be loaded because of "
                f"{type(error).__name__}: {error}",
                hint="Fix the error that the text names in the migration file.",
            ) from error
        found = [getattr(module, name, None) for name in _SIDES]
        forward, backward = (
            item if inspect.isclass(item) else None for item in found
        )
        _refuse_misspelled_sides(file, module_name, vars(module))
        for side, item in zip(_SIDES, (forward, backward), strict=True):
            if item is not None:
                _refuse_undecorated_functions(file, side, item)
        return forward, backward
    except BaseException:
        sys.modules.pop(module_name, None)
        raise


_SIDES = ("Forward", "Backward")


def _looks_like_a_migration_class(cls: type) -> bool:
    """A class that holds a migration function, or nothing at all (the
    template `class Foward: ...`). A helper class with its own methods or
    values is not taken for a misspelled Forward."""
    own = [name for name in vars(cls) if not name.startswith("__")]
    return not own or bool(_migration_controllers(cls))


def _refuse_misspelled_sides(
    file: Path, module_name: str, names: dict[str, Any]
) -> None:
    """A class of the file that is written like Forward or Backward but is
    not, and looks like a migration class: such a file would run as a
    migration that does nothing."""
    own = [
        name
        for name, value in names.items()
        if inspect.isclass(value)
        and value.__module__ == module_name
        and _looks_like_a_migration_class(value)
    ]
    for side in _SIDES:
        if side in names:
            continue
        for name in own:
            if close_match(name.lower(), [side.lower()], cutoff=0.8):
                raise MigrationError(
                    f"The migration file {file.name} has no class {side}, "
                    f"but it has a class {name}: did you mean {side}?",
                    hint="Rename the class to Forward or Backward.",
                )


def _refuse_undecorated_functions(file: Path, side: str, cls: type) -> None:
    """An async method of Forward or Backward that is not decorated is not
    a migration and would never run."""
    for klass in reversed(cls.__mro__[:-1]):
        if klass.__module__ != cls.__module__:
            continue  # a base class of a library is not ours to judge
        for name, value in vars(klass).items():
            if inspect.iscoroutinefunction(getattr(value, "__func__", value)):
                raise MigrationError(
                    f"The migration file {file.name}: {side}.{name} is an "
                    "async function without a migration decorator, so it "
                    "would never run. Decorate it with "
                    "@iterative_migration() or @free_fall_migration()",
                    hint="Add @iterative_migration() or @free_fall_migration() above the function.",
                )


async def _sync_iterative_indexes(
    database: Any,
    models: list[type[Document]],
    input_model: type[Document],
) -> None:
    """Reconcile regular indexes for an iterative migration with index
    dropping enabled. Only non-input models (output_model and any extra
    models) define the desired indexes so old input_model indexes on a
    shared collection are dropped."""
    by_collection: dict[str, list[Any]] = {}
    for model in models:
        if model is input_model:
            continue
        collection_name = plan_of_set_up_class(model).collection_name
        by_collection.setdefault(collection_name, []).extend(
            declared_indexes(model, model.beanie_model.settings)
        )
    index_sync = IndexSync(database)
    for collection_name, indexes in by_collection.items():
        await index_sync.sync(
            collection_name, indexes, indexes, allow_index_dropping=True
        )


async def _read_migration_log(
    database: AsyncDatabase[Any],
) -> list[MigrationLog]:
    """Read all `migrations_log` entries in `_id` order directly from
    `database` (never by wall clock, and without mutating global model
    registration across concurrent contexts)."""
    raw_entries = (
        await database[MigrationLog.Settings.name]
        .find({})
        .sort("_id")
        .to_list()
    )
    return [MigrationLog.model_validate(raw) for raw in raw_entries]


def _resolve_applied_order(
    entries: list[MigrationLog],
) -> tuple[str | None, list[str]]:
    """Determine the current migration name and ordered list of applied
    migration filenames from `migrations_log` entries sorted by `_id`."""
    current_index: int | None = None
    for index in range(len(entries) - 1, -1, -1):
        if entries[index].is_current:
            current_index = index
            break
    if current_index is None:
        return None, []
    current = entries[current_index]
    if current.applied is not None:
        return current.name, list(current.applied)
    applied: list[str] = []
    for entry in entries[: current_index + 1]:
        if entry.name == "root":
            applied.clear()
        elif entry.name in applied:
            applied = applied[: applied.index(entry.name) + 1]
        else:
            applied.append(entry.name)
    return current.name, applied


class MigrationNode:
    def __init__(
        self,
        name: str,
        context: MigrationContext,
        forward_class: type | None = None,
        backward_class: type | None = None,
        next_migration: "MigrationNode | None" = None,
        prev_migration: "MigrationNode | None" = None,
        skipped: bool = False,
    ):
        """
        Node of the migration linked list

        :param name: name of the migration
        :param context: the database this run works on
        :param forward_class: Forward class of the migration
        :param backward_class: Backward class of the migration
        :param next_migration: link to the next migration
        :param prev_migration: link to the previous migration
        :param skipped: the file was left out of this run: it is not
            loaded and a run that needs it is refused
        """
        self.skipped = skipped
        self.name = name
        self.context = context
        self.forward_class = forward_class
        self.backward_class = backward_class
        self.next_migration = next_migration
        self.prev_migration = prev_migration
        self._all_nodes: list[MigrationNode] | None = None
        self._applied_order: list[str] | None = None
        self._root: MigrationNode | None = None
        self._path: Path | None = None

    async def clean_current_migration(
        self,
        session: AsyncClientSession | None = None,
        keep: PydanticObjectId | None = None,
    ):
        """
        Mark the log entries as not current, except the entry `keep`.
        """
        query: dict[str, Any] = {"is_current": True}
        if keep is not None:
            query["_id"] = {"$ne": keep}
        mark_not_current = {"$set": {"is_current": False}}
        await self.context.database[MigrationLog.Settings.name].update_many(
            query, mark_not_current, session=session
        )

    async def update_current_migration(
        self,
        session: AsyncClientSession | None = None,
        applied: list[str] | None = None,
    ):
        """
        Set self as the current migration.

        The new entry is written first and the old ones are cleared after it,
        so a stop between the two writes leaves two current entries (the
        newest one wins when the log is read) and never none. With a
        transaction session both writes are one atomic step.
        """
        entry = MigrationLog(
            is_current=True,
            name=self.name,
            applied=applied,
        )
        payload = entry.model_dump(exclude={"id"})
        result = await self.context.database[
            MigrationLog.Settings.name
        ].insert_one(payload, session=session)
        await self.clean_current_migration(session, keep=result.inserted_id)

    def _plan(
        self, is_forward: bool, distance: int
    ) -> tuple[
        list["MigrationNode"],
        list[str],
        "MigrationNode",
        dict[str, "MigrationNode"],
    ]:
        if (
            self._all_nodes is not None
            and self._applied_order is not None
            and self._root is not None
        ):
            root = self._root
            all_nodes = self._all_nodes
            applied = list(self._applied_order)
        else:
            root = self
            chain_back: list[MigrationNode] = []
            while root.prev_migration is not None:
                chain_back.append(root)
                root = root.prev_migration
            applied = [node.name for node in reversed(chain_back)]
            all_nodes = []
            cursor = root.next_migration
            while cursor is not None:
                all_nodes.append(cursor)
                cursor = cursor.next_migration

        by_name = {node.name: node for node in all_nodes}
        if is_forward:
            applied_set = set(applied)
            targets = [
                node for node in all_nodes if node.name not in applied_set
            ]
        else:
            targets = [by_name[name] for name in reversed(applied)]
        if distance > 0:
            targets = targets[:distance]
        return targets, applied, root, by_name

    async def _refresh_applied_order(self) -> None:
        """Re-read `migrations_log` after acquiring the lease so a run built
        just before another run finished never re-applies completed files."""
        if self._all_nodes is None or self._root is None:
            return
        log_entries = await _read_migration_log(self.context.database)
        _, applied_order = _resolve_applied_order(log_entries)
        known = {node.name for node in self._all_nodes}
        for name in applied_order:
            if name not in known:
                raise MigrationError(
                    f"The migration log names {name} as an applied "
                    f"migration, but {self._path} has no such file. Put the "
                    "file back under this name",
                    hint="Put the file back under that name, or fix the migration log.",
                )
        self._applied_order = applied_order

    async def run(
        self,
        mode: RunningMode,
        allow_index_dropping: bool,
        use_transaction: bool,
        before_start: Callable[[], None] | None = None,
        *,
        lease_seconds: float = DEFAULT_LEASE_SECONDS,
    ):
        async with MigrationLease(
            self.context.database, lease_seconds=lease_seconds
        ).hold():
            await self._refresh_applied_order()
            is_forward = mode.direction == RunningDirections.FORWARD
            targets, applied, root, by_name = self._plan(
                is_forward, mode.distance
            )
            if not targets:
                if not is_forward:
                    logger.info("Nothing is applied, there is nothing to undo")
                if before_start is not None:
                    before_start()
                return None

            self._check_targets(targets, is_forward)

            if before_start is not None:
                before_start()

            distance_label = (
                "unlimited" if mode.distance == 0 else str(mode.distance)
            )
            logger.info(
                "Running migrations %s, distance=%s",
                mode.direction.lower(),
                distance_label,
            )

            for node in targets:
                if is_forward:
                    next_applied = [*applied, node.name]
                    await node.run_forward(
                        allow_index_dropping=allow_index_dropping,
                        use_transaction=use_transaction,
                        applied=next_applied,
                    )
                else:
                    next_applied = applied[:-1]
                    log_as = (
                        by_name[next_applied[-1]] if next_applied else root
                    )
                    await node.run_backward(
                        allow_index_dropping=allow_index_dropping,
                        use_transaction=use_transaction,
                        log_as=log_as,
                        applied=next_applied,
                    )
                applied = next_applied
                if self._applied_order is not None:
                    self._applied_order = list(applied)
            return None

    @staticmethod
    def _check_targets(
        targets: list["MigrationNode"], is_forward: bool
    ) -> None:
        """Before anything runs: a skipped file in the range of the run is
        an error, and so is a file without a Backward class in the range of
        a rollback (the steps before it must not run and leave a half way
        state)."""
        for node in targets:
            if node.skipped:
                action = "run" if is_forward else "undone"
                raise MigrationError(
                    f"The migration file {node.name} was skipped, so it "
                    f"cannot be {action}",
                    hint="Run it again without --ignore-file for it, or choose another migration.",
                )
            if not is_forward and node.backward_class is None:
                raise MigrationError(
                    f"The migration {node.name} has no Backward class, so it "
                    "cannot be undone. Nothing was changed",
                    hint="Add a Backward class to the migration to undo it.",
                )

    async def run_forward(
        self,
        allow_index_dropping: bool,
        use_transaction: bool,
        applied: list[str] | None = None,
    ):
        await self.run_migration_class(
            self.forward_class,
            allow_index_dropping=allow_index_dropping,
            use_transaction=use_transaction,
            log_as=self,
            applied=applied,
        )

    async def run_backward(
        self,
        allow_index_dropping: bool,
        use_transaction: bool,
        log_as: "MigrationNode | None" = None,
        applied: list[str] | None = None,
    ):
        if self.backward_class is None:
            raise MigrationError(
                f"The migration {self.name} has no Backward class, so it "
                "cannot be undone",
                hint="Add a Backward class to the migration, or do not undo it.",
            )
        target_log = self.prev_migration if log_as is None else log_as
        await self.run_migration_class(
            self.backward_class,
            allow_index_dropping=allow_index_dropping,
            use_transaction=use_transaction,
            log_as=target_log,
            applied=applied,
        )

    async def run_migration_class(
        self,
        cls: type | None,
        allow_index_dropping: bool,
        use_transaction: bool,
        log_as: "MigrationNode | None" = None,
        applied: list[str] | None = None,
    ):
        controllers = _migration_controllers(cls)
        database = self.context.database
        async with AsyncExitStack() as stack:
            session = await stack.enter_async_context(
                self.context.client.start_session()
            )
            if use_transaction:
                await stack.enter_async_context(
                    await session.start_transaction()
                )
            await self._apply(
                controllers,
                database,
                session,
                allow_index_dropping,
                log_as,
                applied,
            )

    async def _apply(
        self,
        controllers: list[BaseMigrationController],
        database: Any,
        session: AsyncClientSession,
        allow_index_dropping: bool,
        log_as: "MigrationNode | None",
        applied: list[str] | None = None,
    ) -> None:
        for controller in controllers:
            models = controller.models
            if models:
                if (
                    allow_index_dropping
                    and isinstance(controller, IterativeMigration)
                    and controller.input_model is not controller.output_model
                ):
                    with bound_database(database):
                        await Initializer(
                            database=database,
                            document_models=models,
                            allow_index_dropping=False,
                            skip_indexes=True,
                            shared_collections=True,
                            keys=self.context.keys,
                        )
                        await prepare_encryption(models, self.context.keys)
                        await _sync_iterative_indexes(
                            database, models, controller.input_model
                        )
                else:
                    with bound_database(database):
                        await Initializer(
                            database=database,
                            document_models=models,
                            allow_index_dropping=allow_index_dropping,
                            shared_collections=True,
                            keys=self.context.keys,
                        )
                        await prepare_encryption(models, self.context.keys)
            with bound_database(database):
                await controller.run(session)
        if log_as is None:
            await self.clean_current_migration(session)
        else:
            await log_as.update_current_migration(session, applied=applied)

    @classmethod
    async def build(
        cls,
        path: Path,
        context: MigrationContext,
        skip_files: Collection[str] = (),
    ) -> "MigrationNode":
        """
        Read the migration folder and the log, return the node a run starts
        from.

        :param path: folder with the migration files
        :param context: the database this run works on (kept by every node)
        :param skip_files: names (with the suffix) of files that are not
            loaded (`--ignore-file`, `ignore_files`)
        :return: the node of the current migration, or the start node
        """
        if not path.is_dir():
            raise MigrationFolderNotFoundError(
                f"The migration folder {path} does not exist",
                hint="Create it (`beanie migrations new --create` makes it) or "
                "check the path given with --out.",
            )
        try:
            entries = [
                (entry, status)
                for entry in path.iterdir()
                if (status := _status_or_none(entry)) is not None
            ]
        except OSError as error:
            raise MigrationError(
                f"The migration folder {path} cannot be read: "
                f"{error.strerror or error}",
                hint="Give this user the right to read and search the folder, or "
                "check the path of the migrations.",
            ) from error
        files = sorted(
            (
                entry
                for entry, status in entries
                if stat.S_ISREG(status.st_mode)
                and entry.suffix == ".py"
                and not entry.name.startswith("_")
            ),
            key=lambda entry: entry.name,
        )
        unknown = set(skip_files) - {entry.name for entry in files}
        if unknown:
            raise MigrationError(
                "No migration file with the name "
                + ", ".join(sorted(unknown))
                + f" in {path}, so it cannot be skipped",
                hint="Check the names given with --ignore-file against the files of the folder.",
            )

        start = cls("root", context)
        by_name = {start.name: start}
        nodes: list[MigrationNode] = []
        last = start
        for entry in files:
            skipped = entry.name in skip_files
            forward_class, backward_class = (
                (None, None) if skipped else _classes_of(entry)
            )
            node = cls(
                entry.name,
                context,
                forward_class=forward_class,
                backward_class=backward_class,
                prev_migration=last,
                skipped=skipped,
            )
            last.next_migration = node
            by_name[entry.name] = node
            nodes.append(node)
            last = node

        log_entries = await _read_migration_log(context.database)
        current_name, applied_order = _resolve_applied_order(log_entries)
        if current_name is None:
            start._all_nodes = nodes
            start._applied_order = []
            start._root = start
            start._path = path
            return start
        for name in applied_order:
            if name not in by_name:
                raise MigrationError(
                    f"The migration log names {name} as an applied "
                    f"migration, but {path} has no such file. Put the file "
                    "back under this name",
                    hint="Put the file back under that name, or fix the migration log.",
                )
        target = by_name[current_name]
        target._all_nodes = nodes
        target._applied_order = applied_order
        target._root = start
        target._path = path
        return target
