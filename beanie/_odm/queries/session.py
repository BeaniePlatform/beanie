from typing import Self

from pymongo.asynchronous.client_session import AsyncClientSession

from beanie._odm.queries.chain import ImmutableQuery
from beanie._odm.utils.query_checks import check_session


class SessionQueryInterface(ImmutableQuery):
    """
    Session methods. The session is a field of the spec of the query.
    """

    def set_session(self, session: AsyncClientSession | None = None) -> Self:
        """
        A new query with the session set. `None` (or no argument) clears it,
        like any other optional setting. The query it is called on keeps its
        session.

        :param session: Optional[AsyncClientSession] - pymongo session
        :return: the new query
        """
        return self._with_spec(self.spec.replace(session=session))

    def _keep_session(self, session: AsyncClientSession | None) -> Self:
        """The query for a call that was given a session: a session that is
        given replaces the one of the query (in a new query), `None` leaves
        the query as it is."""
        check_session(session)
        if session is None:
            return self
        return self.set_session(session)
