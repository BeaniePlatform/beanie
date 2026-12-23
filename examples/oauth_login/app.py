"""
Sign in with Google and GitHub: a small FastAPI app for the live check with
the real providers (see "Check it with the real providers" in
docs/batteries/auth.md).

Run it:

    pip install "beanie[auth-oauth,auth-fastapi]" uvicorn pydantic-settings
    export AUTH_SECRET="a random text of at least 32 characters"
    export GOOGLE_ID=... GOOGLE_SECRET=... GITHUB_ID=... GITHUB_SECRET=...
    uvicorn app:app --port 8000

Register these callback addresses at the providers (the app answers on
http://localhost:8000, plain http is fine for local work):

    http://localhost:8000/oauth/google/callback
    http://localhost:8000/oauth/github/callback

Then open http://localhost:8000/ and use the links. Type the secrets in your
own terminal, never in a chat and never into a file you commit.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import Depends, FastAPI
from fastapi.responses import HTMLResponse
from pydantic_settings import BaseSettings
from pymongo import AsyncMongoClient

from beanie import init_beanie
from beanie.auth import Auth, BrowserSettings, Secrets, SocialSettings, User
from beanie.auth.fastapi import FastAPIAuth
from beanie.auth.oauth import GitHub, Google


class Settings(BaseSettings):
    auth_secret: str
    google_id: str = ""
    google_secret: str = ""
    github_id: str = ""
    github_secret: str = ""
    mongodb_url: str = "mongodb://localhost:27017"
    base_url: str = "http://localhost:8000"


settings = Settings.model_validate({})  # reads the environment


class Account(User):
    class Settings:
        name = "example_accounts"


providers: list[Google | GitHub] = []
if settings.google_id:
    providers.append(
        Google(
            client_id=settings.google_id,
            client_secret=settings.google_secret,
        )
    )
if settings.github_id:
    providers.append(
        GitHub(
            client_id=settings.github_id,
            client_secret=settings.github_secret,
        )
    )

auth = Auth(
    user_model=Account,
    secrets=Secrets(current=settings.auth_secret),
    social=SocialSettings(authenticators=providers),
)
fa = FastAPIAuth(
    auth,
    browser_settings=BrowserSettings(
        cookie_secure=settings.base_url.startswith("https")
    ),
)
current_user = fa.current_user()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    client: AsyncMongoClient = AsyncMongoClient(settings.mongodb_url)
    await init_beanie(
        database=client.oauth_example,
        document_models=auth.models,
    )
    try:
        yield
    finally:
        await client.close()


app = FastAPI(lifespan=lifespan)
app.include_router(fa.router(), prefix="/auth")
app.include_router(
    fa.oauth_router(base_url=settings.base_url, error_url="/?failed=1")
)


@app.get("/", response_class=HTMLResponse)
async def home() -> str:
    links = "".join(
        f'<li><a href="/oauth/{p.name}/login?next=/me">Sign in with {p.name}</a></li>'
        for p in providers
    )
    return f"<h1>OAuth login example</h1><ul>{links}</ul>"


@app.get("/me")
async def me(
    user: Annotated[Account, Depends(current_user)],
) -> dict[str, Any]:
    accounts = await auth.social_accounts(user)
    return {
        "id": str(user.id),
        "linked": [
            {"provider": a.provider, "email": a.email} for a in accounts
        ],
    }
