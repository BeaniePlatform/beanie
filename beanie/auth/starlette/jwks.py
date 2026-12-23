"""The JWKS route for Starlette: `Starlette(routes=[jwks_route(auth)])`."""

from __future__ import annotations

from typing import Any

from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from beanie.auth._core import Auth
from beanie.auth._jwks import MAX_AGE, MEDIA_TYPE, PATH, build


def jwks_route(
    auth: Auth[Any], *, path: str = PATH, max_age: int = MAX_AGE
) -> Route:
    """The public keys of `Auth(tokens=TokenSettings(jwt=JWTConfig(keys=...)))`, for other services."""
    body, headers = build(auth, max_age)

    def endpoint(request: Request) -> Response:
        return Response(body, media_type=MEDIA_TYPE, headers=headers)

    return Route(path, endpoint, methods=["GET"])


__all__ = [
    "jwks_route",
]
