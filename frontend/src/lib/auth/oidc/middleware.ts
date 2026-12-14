// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * OIDC implementation of route-protection middleware (Next.js Edge Runtime).
 * The shared `middleware.ts` delegates here through `@/lib/auth/middleware`
 * when `NEXT_PUBLIC_AUTH_PROVIDER=oidc`.
 *
 * Behaviour mirrors the Firebase middleware:
 *   - Public paths pass through unauthenticated.
 *   - Authenticated users hitting /login are redirected to /dashboard.
 *   - Unauthenticated requests to protected routes are redirected to /login.
 *   - Security headers (CSP, HSTS, etc.) are added on every response.
 *
 * Token check: Auth.js stores the encrypted session JWT in a cookie; `auth()`
 * from the config verifies and decrypts it inside the edge runtime.
 */

import { type NextRequest, NextResponse } from "next/server"
import { auth } from "./config"
import { isForcedLogoutArrival } from "@/lib/auth/forced-logout"
import { builtInPublicPaths, extraPublicPaths } from "@/lib/auth/public-paths"
import {
  browserApiOrigin,
  browserStorageOrigin,
  extraSources,
  generateNonce,
  requestHeadersWithNonce,
  STRIPE_CONNECT_SRC,
  STRIPE_FRAME_SRC,
  STRIPE_SCRIPT_SRC,
} from "@/lib/auth/csp"
import { IS_DEV_MODE } from "@/lib/devMode"

const PUBLIC_PATHS = [
  "/login",
  "/native-auth",
  "/baa-acceptance",
  "/mfa-enrollment",
  "/api/config",
  "/api/auth",
  ...builtInPublicPaths(),
  ...extraPublicPaths(),
]

/**
 * CSP for the OIDC path. Keycloak replaces Google/Firebase connect targets;
 * `frame-src` allows the Keycloak domain so any embedded frames work.
 * The Keycloak origin is inferred from `AUTH_KEYCLOAK_ISSUER` at build time;
 * fall back to allowing 'self' when the env is absent.
 */
const keycloakOrigin = (() => {
  try {
    const issuer = process.env.AUTH_KEYCLOAK_ISSUER
    return issuer ? new URL(issuer).origin : ""
  } catch {
    return ""
  }
})()

const API_ORIGIN = browserApiOrigin()

// Where a document upload actually goes. This policy names no storage host
// at all otherwise — not even Google's — so a self-hosted deployment has to
// say where its store is or every browser upload is blocked. See
// ``browserStorageOrigin``.
const STORAGE_ORIGIN = browserStorageOrigin()

const EXTRA_SCRIPT_SRC = extraSources("CSP_EXTRA_SCRIPT_SRC")
const EXTRA_FRAME_SRC = extraSources("CSP_EXTRA_FRAME_SRC")
const EXTRA_CONNECT_SRC = extraSources("CSP_EXTRA_CONNECT_SRC")

function buildCsp(nonce: string): string {
  return [
    "default-src 'self'",
    `script-src 'self' 'nonce-${nonce}' ${STRIPE_SCRIPT_SRC} ${EXTRA_SCRIPT_SRC}`.replace(/\s+/g, " ").trim(),
    "style-src 'self' 'unsafe-inline'",
    "font-src 'self' data:",
    "img-src 'self' https: data:",
    `connect-src 'self' ${API_ORIGIN} ${keycloakOrigin} ${STORAGE_ORIGIN} ${STRIPE_CONNECT_SRC} ${EXTRA_CONNECT_SRC}`.replace(/\s+/g, " ").trim(),
    `frame-src 'self' ${keycloakOrigin} ${STRIPE_FRAME_SRC} ${EXTRA_FRAME_SRC}`.replace(/\s+/g, " ").trim(),
    "object-src 'none'",
    "base-uri 'self'",
    "frame-ancestors 'none'",
    "form-action 'self' https://accounts.google.com",
  ].join("; ")
}

function addSecurityHeaders(response: NextResponse, nonce: string): NextResponse {
  response.headers.set("Content-Security-Policy", buildCsp(nonce))
  response.headers.set(
    "Strict-Transport-Security",
    "max-age=31536000; includeSubDomains; preload"
  )
  response.headers.set("X-Content-Type-Options", "nosniff")
  response.headers.set("X-Frame-Options", "DENY")
  response.headers.set("Referrer-Policy", "strict-origin-when-cross-origin")
  // Same policy as next.config.ts: the microphone only for this site's own
  // pages (dictating to a note).
  response.headers.set(
    "Permissions-Policy",
    "geolocation=(), microphone=(self), camera=()"
  )
  return response
}

function isPublicPath(pathname: string): boolean {
  return PUBLIC_PATHS.some((p) => pathname.startsWith(p))
}

/**
 * The protected handler, wrapped by Auth.js `auth()`.
 *
 * Wrapping (rather than calling `auth()` imperatively) is load-bearing: when
 * the session read triggers a Keycloak token rotation in the `jwt` callback,
 * the `auth()` wrapper writes the rotated token back to the cookie on the
 * outgoing response. A bare `await auth()` would refresh the token but drop
 * the new value, so the next request would refresh again with an
 * already-consumed refresh token — forcing a spurious re-login.
 *
 * NOTE: even with persistence, multiple session readers in one request
 * (middleware + SSR + the client session endpoint) can each attempt a
 * refresh. Keycloak realms with refresh-token rotation enabled should
 * disable it for this client (or accept reuse) so concurrent refreshes
 * don't invalidate each other. See the deployment notes.
 */
const handleProtected = auth((request) => {
  const nonce = generateNonce()
  const { pathname } = request.nextUrl
  const session = request.auth as { error?: string } | null
  const isAuthenticated = !!session && !session.error

  if (isAuthenticated) {
    // Authenticated user on /login → redirect to dashboard. "Authenticated"
    // here means the cookie verifies — the backend session may still be
    // dead (idle-timed-out); a forced-logout arrival must render /login
    // or it loops back into the dead session.
    if (pathname === "/login" && !isForcedLogoutArrival(request.nextUrl.searchParams)) {
      const dashboardUrl = new URL("/dashboard", request.url)
      return addSecurityHeaders(NextResponse.redirect(dashboardUrl), nonce)
    }
    const headers = requestHeadersWithNonce(request, buildCsp(nonce), nonce)
    return addSecurityHeaders(NextResponse.next({ request: { headers } }), nonce)
  }

  // Unauthenticated: allow public paths through.
  if (isPublicPath(pathname)) {
    const headers = requestHeadersWithNonce(request, buildCsp(nonce), nonce)
    return addSecurityHeaders(NextResponse.next({ request: { headers } }), nonce)
  }

  // Redirect to login, preserving the requested path as `callbackUrl`.
  const loginUrl = new URL("/login", request.url)
  loginUrl.searchParams.set("callbackUrl", request.url)
  return addSecurityHeaders(NextResponse.redirect(loginUrl), nonce)
})

export default function oidcAuthMiddleware(request: NextRequest) {
  // Dev mode: skip auth entirely (no IdP configured), just add headers.
  // Done before `auth()` runs so it isn't invoked without a configured secret.
  if (IS_DEV_MODE) {
    const nonce = generateNonce()
    const headers = requestHeadersWithNonce(request, buildCsp(nonce), nonce)
    return addSecurityHeaders(NextResponse.next({ request: { headers } }), nonce)
  }
  // Delegate to the auth()-wrapped handler so cookie rotation is persisted.
  return (handleProtected as unknown as (req: NextRequest) => Promise<NextResponse>)(request)
}
