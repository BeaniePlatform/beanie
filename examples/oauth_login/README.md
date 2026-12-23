# Live check of the login with Google and GitHub

The automatic tests use a fake provider that copies the provider documents. This is the pass by hand with the real providers, to run before a release (issue #271). It takes about 20 minutes. Type the secrets yourself in your own terminal, never in a chat and never into a file that is committed.

## What you need

- Python with beanie installed from this repository, plus: `pip install "authlib>=1.9.1" "httpx2>=2.13" fastapi uvicorn pydantic-settings`
- A MongoDB on `localhost:27017`, or any other, set with `MONGODB_URL` (for example `mongodb://localhost:27214`)
- A Google account and a GitHub account

## 1. Get the client id and the secret

The menus of the providers change, so follow their own pages if a name differs.

**Google** (https://console.cloud.google.com/):
1. Make or pick a project.
2. "APIs and Services", "OAuth consent screen": set it up (type External is fine for a test, add your own Google address as a test user while the app is in testing mode).
3. "APIs and Services", "Credentials", "Create credentials", "OAuth client ID", type "Web application".
4. Under "Authorized redirect URIs" add exactly: `http://localhost:8000/oauth/google/callback`
5. Create. Copy the client id (ends with `apps.googleusercontent.com`) and the client secret.

**GitHub** (https://github.com/settings/developers):
1. "OAuth Apps", "New OAuth App".
2. Application name: anything. Homepage URL: `http://localhost:8000`
3. Authorization callback URL, exactly: `http://localhost:8000/oauth/github/callback`
4. Register the application, then "Generate a new client secret". Copy the client id and the secret (the secret is shown once).

## 2. Start the example

From this folder, in PowerShell:

```powershell
$env:AUTH_SECRET = "a random text of at least 32 characters"
$env:GOOGLE_ID = "..."
$env:GOOGLE_SECRET = "..."
$env:GITHUB_ID = "..."
$env:GITHUB_SECRET = "..."
$env:MONGODB_URL = "mongodb://localhost:27017"
uvicorn app:app --port 8000
```

Or in bash, the same with `export NAME=value`.

The app is then on http://localhost:8000/ . It uses plain http, which is fine for local work: the example turns the `Secure` flag of the cookies off for an `http://` address.

## 3. What to check, and what you should see

| Step | What you do | What you should see |
|---|---|---|
| 1 | Open http://localhost:8000/ | a page with two links, "Sign in with google" and "Sign in with github" |
| 2 | Click the Google link, choose your account, agree | you land on http://localhost:8000/me and see JSON: an `id` and `linked` with `{"provider": "google", "email": "<your address>"}` |
| 3 | In the browser developer tools, look at the cookies of localhost | `beanie_session` and `beanie_csrf` are there, `beanie_oauth` is gone |
| 4 | In MongoDB database `oauth_example` look at the collections | one user in `example_accounts`, one row in the social accounts collection with `provider` google and a long numeric `subject` |
| 5 | Open http://localhost:8000/ again, sign in with Google again | the same `id` as in step 2, no second user |
| 6 | Click the GitHub link while signed in (as a new login, not a link) | if your GitHub primary e-mail is verified and equals your Google one, you get the same user (linked by e-mail), otherwise a second user |
| 7 | Open http://localhost:8000/oauth/google/login, press "Cancel" at Google | you land on `http://localhost:8000/?failed=1&error=cancelled` |
| 8 | Open the login link, wait 11 minutes at the Google page, then finish | you land on `/?failed=1&error=session_expired` |
| 9 | Look at the terminal of the app | no secret, no code and no token in the log lines of the login |

Step 8 is optional if you do not want to wait: the same result comes from deleting the cookie `beanie_oauth` in the developer tools before finishing the login.

## 4. If something fails

- `redirect_uri_mismatch` (Google) or "redirect_uri is not associated" (GitHub): the callback address at the provider is not exactly the one above, including `http`, the port and the path.
- You land on `/?failed=1&error=provider_error`: read the terminal, the line from the logger `beanie.auth.oauth` says why (a wrong client secret is the usual reason).
- You land on `/?failed=1&error=access_denied`: your own rules refused (for example an account with the same e-mail exists and its e-mail is not verified). The reason is in the log only.
- `error=session_expired` right at the start: the cookie was not kept. Check that you open the app as `localhost`, not `127.0.0.1`, and that you did not block cookies.

## 5. Tell us the result

Write the result of steps 2 to 8 in the issue #271 (works or not, and the error line of the log if not).
