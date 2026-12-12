# Standard: Next.js App Router conventions (only used when the repo has "next" in package.json)

- A page at URL `/x` is `app/x/page.tsx` (default export). Layouts: `app/x/layout.tsx`. Never add a route by editing `app/page.tsx`.
- An API route at `/api/a/b` is `app/api/a/b/route.ts`, exporting `async function GET(request: Request)` or `POST`, and returning `Response` or `NextResponse` from `"next/server"`. Never `app/api/a/b.ts` or `pages/api`.
- Server-only code (secrets, the token exchange) goes in route handlers or `lib/*.ts` imported only by them. Client components start with `"use client"`.
- Crypto in route handlers: `import { randomBytes, createHash } from "node:crypto"`; base64url with `.toString("base64url")`.
- Cookies: `import { cookies } from "next/headers"`, then `(await cookies()).set(name, value, { httpOnly: true, secure: true, sameSite: "lax", path: "/" })`. Redirect: `NextResponse.redirect(new URL("/dashboard", request.url))`.
- Protect a page in the page itself (server component): read the cookie; if missing, `redirect("/api/auth/login")` from `"next/navigation"`.
- Env vars: `process.env.NAME`. Don't import env helper modules that don't exist.
- Use only packages already in package.json. Don't add new dependencies (no jsonwebtoken, axios or date-fns) unless the task says so.
- Imports use the `@/` alias for the repo root (`@/lib/format`).
- Strict TypeScript: type every parameter (`request: Request`), no implicit any.
- Tests: Vitest (`import { describe, it, expect } from "vitest"`), files named `*.test.ts` next to the code.
