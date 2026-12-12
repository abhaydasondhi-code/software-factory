# Standard: Company sign-in (Potato)

Source: {{POTATO_URL}}/docs/auth/* (read 2026-12-11). Every app signs users in through Potato.

## Rules (MUST)
- Use Potato for sign-in: OAuth 2.0 / OpenID Connect, **Authorization Code + PKCE (S256)**. No other auth provider, no local passwords, no self-made login JWTs.
- Only the company's Google Workspace users can sign in (Potato enforces this).
- `client_secret` lives on the server only, read from env. Never in frontend code, never committed.
- The code → token exchange happens in the **backend**.
- Send a random `state` and check it in the callback.

## Config (env vars; put placeholders in `.env.example`)
```
POTATO_BASE_URL={{POTATO_URL}}
POTATO_CLIENT_ID=
POTATO_CLIENT_SECRET=
POTATO_REDIRECT_URI=http://localhost:3000/callback
```
Register an app at `/register-app` (or `POST /auth/applications`). Use **non_production** for dev: credentials are issued at once, sensitive employee fields are fake.

## Endpoints (base `{{POTATO_URL}}`)
| Method | Path | Use |
|---|---|---|
| GET | `/auth` | start login (browser redirect) |
| POST | `/auth/token` | code → tokens; refresh; client_credentials |
| GET | `/auth/userinfo` | profile; `Authorization: Bearer <access_token>` |
| POST | `/auth/logout` | revoke refresh token; body `{refresh_token}` + Bearer access token |
| GET | `/.well-known/jwks.json`, `/.well-known/openid-configuration` | verify RS256 JWTs |

## Flow
1. **Login** – backend creates `code_verifier` = base64url(32 random bytes), `code_challenge` = base64url(sha256(verifier)), random `state`; store verifier+state in the server session; redirect:
```js
const url = new URL(process.env.POTATO_BASE_URL + "/auth");
url.searchParams.set("client_id", process.env.POTATO_CLIENT_ID);
url.searchParams.set("redirect_uri", process.env.POTATO_REDIRECT_URI);
url.searchParams.set("response_type", "code");
url.searchParams.set("scope", "openid profile email");
url.searchParams.set("code_challenge", codeChallenge);
url.searchParams.set("code_challenge_method", "S256");
url.searchParams.set("state", state);
res.redirect(url.toString());
```
2. **Callback** `GET /callback?code=...&state=...` – check `state`, then:
```js
const r = await fetch(process.env.POTATO_BASE_URL + "/auth/token", {
  method: "POST", headers: { "Content-Type": "application/json" },
  body: JSON.stringify({ grant_type: "authorization_code", code, redirect_uri: process.env.POTATO_REDIRECT_URI,
    client_id: process.env.POTATO_CLIENT_ID, client_secret: process.env.POTATO_CLIENT_SECRET, code_verifier }) });
// -> { access_token (RS256 JWT, 7d), id_token (JWT: name, email, picture, 7d), refresh_token (opaque, 30d), token_type, expires_in }
```
3. **Who is the user** – `GET /auth/userinfo` with the access token → `{ sub, name, email, picture, email_verified }`. Local JWKS verification is fine for speed (`iss` = `potato`) but does **not** see revocation; `/auth/userinfo` does.
4. **Refresh** – `POST /auth/token` `{grant_type:"refresh_token", refresh_token, client_id, client_secret}`. Refresh tokens **rotate**: store the new one; replaying an old one is rejected. 30 days of inactivity → log in again.
5. **Logout** – `POST /auth/logout` (Bearer access token, body `{refresh_token}`), then clear all tokens from the session/cookies/storage.
6. **Server-to-server** – `POST /auth/token` form-encoded `grant_type=client_credentials&client_id&client_secret` → access token, no refresh/id token.

## Protecting routes
Middleware: read the session access token → verify (JWKS or `/auth/userinfo`) → 401 / redirect to login if missing or expired. Production apps calling Potato APIs from a server send `X-Potato-Origin: <registered authorised URL>`.

## Testing
Don't call real Potato in unit tests: mock `/auth/token` and `/auth/userinfo`. Test: state mismatch → 400; missing session → 401/redirect; refresh rotation stores the new token; logout clears the session.
