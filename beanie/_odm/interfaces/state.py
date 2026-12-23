from typing import TYPE_CHECKING, Any, ClassVar

from beanie._deprecation import warn_member
from beanie._odm.state import DocumentState

if TYPE_CHECKING:
    from beanie._odm.namespaces import NameGroup


class StateModelInterface:
    """The 2.x flat names of the state of a document, kept with a warning.
    The state is `Document.beanie_state` (see
    `beanie._odm.state.DocumentState`): `document.beanie_state.is_changed`
    instead of `document.is_changed`.
    """

    id: Any

    beanie_state: "ClassVar[NameGroup[DocumentState, Any]]"
    beanie_model: "ClassVar[NameGroup[Any]]"

    @classmethod
    def use_state_management(cls) -> bool:
        """
        Is state management turned on
        :return: bool
        """
        warn_member("Model.use_state_management()")
        return cls.beanie_model.use_state_management

    @classmethod
    def _state_management_save_previous(cls) -> bool:
        """
        True when every commit to the database keeps the state before it
        as the previous state.
        """
        settings = cls.beanie_model.settings
        return settings.state_management_save_previous

    @classmethod
    def _state_management_replace_objects(cls) -> bool:
        """
        True when a changed nested object is reported as a whole, not
        field by field.
        """
        settings = cls.beanie_model.settings
        return settings.state_management_replace_objects

    @property
    def is_changed(self) -> bool:
        warn_member("Document.is_changed")
        return self.beanie_state.is_changed

    @property
    def has_changed(self) -> bool:
        warn_member("Document.has_changed")
        return self.beanie_state.has_changed

    def get_changes(self) -> dict[str, Any]:
        warn_member("Document.get_changes()")
        return self.beanie_state.changes()

    def get_previous_changes(self) -> dict[str, Any]:
        warn_member("Document.get_previous_changes()")
        return self.beanie_state.previous_changes()

    def rollback(self) -> None:
        warn_member("Document.rollback()")
        self.beanie_state.rollback()

    def get_saved_state(self) -> dict[str, Any] | None:
        """
        Give the state that was saved at the last load or save of the document.

        This is meant for Beanie itself and is protected, so application code
        should not rely on it.

        :return: the saved state as a dict, or None when nothing was saved
        """
        warn_member("Document.get_saved_state()")
        return self.beanie_state.saved_state

    def get_previous_saved_state(self) -> dict[str, Any] | None:
        """
        The state before the last commit, or None when none was kept.
        """
        warn_member("Document.get_previous_saved_state()")
        return self.beanie_state.previous_saved_state
