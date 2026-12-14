// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Firebase implementation of route-protection middleware, built on
 * ``next-firebase-auth-edge``. The shared `middleware.ts` delegates here
 * through `@/lib/auth/middleware` based on the active provider.
 */

import { type NextRequest, NextResponse } from "next/server"
import { authMiddleware, redirectToLogin, redirectToHome } from "next-firebase-auth-edge"
import { REFRESH_TOKEN_HEADER_NAME } from "next-firebase-auth-edge/next/cookies"
import { authConfig, loginPath, logoutPath } from "@/lib/auth-config"
import { isForcedLogoutArrival } from "@/lib/auth/forced-logout"
import { isLogoutNavigation, loginRedirectAfterLogout } from "@/lib/auth/logout-navigation"
import { builtInPublicPaths, extraPublicPaths } from "@/lib/auth/public-paths"
import {
  browserApiOrigin,
  browserStorageOrigin,
  extraSources,
  generateNonce,
  NONCE_HEADER,
  requestHeadersWithNonce,
  STRIPE_CONNECT_SRC,
  STRIPE_FRAME_SRC,
  STRIPE_SCRIPT_SRC,
} from "@/lib/auth/csp"
import { IS_DEV_MODE } from "@/lib/devMode"
import { errorCode } from "@/lib/errors/errorCode"

const PUBLIC_PATHS = ["/login", "/native-auth", "/baa-acceptance", "/mfa-enrollment", "/api/config", "/api/auth/native", "/api/auth/exchange-setup-token", ...builtInPublicPaths(), ...extraPublicPaths()]

const API_ORIGIN = browserApiOrigin()

// Where a document upload actually goes. Empty on Google-managed
// deployments, whose signed URLs are already covered by the googleapis
// wildcard below; set where the store is S3-compatible. See
// ``browserStorageOrigin``.
const STORAGE_ORIGIN = browserStorageOrigin()

const EXTRA_SCRIPT_SRC = extraSources("CSP_EXTRA_SCRIPT_SRC")
const EXTRA_FRAME_SRC = extraSources("CSP_EXTRA_FRAME_SRC")
const EXTRA_CONNECT_SRC = extraSources("CSP_EXTRA_CONNECT_SRC")

// The Firebase Auth emulator serves plain HTTP on a loopback host, so a
// local end-to-end build must let the SDK reach it; unset (every deployed
// build) this contributes nothing to the policy.
const AUTH_EMULATOR_ORIGIN = process.env.NEXT_PUBLIC_FIREBASE_AUTH_EMULATOR_HOST
  ? `http://${process.env.NEXT_PUBLIC_FIREBASE_AUTH_EMULATOR_HOST}`
  : ""

function buildCsp(nonce: string): string {
  return [
    "default-src 'self'",
    `script-src 'self' 'nonce-${nonce}' https://apis.google.com ${STRIPE_SCRIPT_SRC} ${EXTRA_SCRIPT_SRC}`.replace(/\s+/g, " ").trim(),
    "style-src 'self' 'unsafe-inline'",
    "font-src 'self' data:",
    "img-src 'self' https: data:",
    `connect-src 'self' https://*.googleapis.com https://*.firebaseio.com https://*.cloudfunctions.net https://*.pablo.health ${API_ORIGIN} ${AUTH_EMULATOR_ORIGIN} ${STORAGE_ORIGIN} wss://*.firebaseio.com ${STRIPE_CONNECT_SRC} ${EXTRA_CONNECT_SRC}`.replace(/\s+/g, " ").trim(),
    `frame-src 'self' https://*.firebaseapp.com https://accounts.google.com ${STRIPE_FRAME_SRC} ${EXTRA_FRAME_SRC}`.replace(/\s+/g, " ").trim(),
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

// Any refused login gets the same answer. The library names some refusals
// (revoked, disabled, not found) and throws on the rest, which would be a 500.
function unauthorizedLogin(nonce: string): NextResponse {
  return addSecurityHeaders(
    NextResponse.json({ success: false, message: "Unauthorized" }, { status: 401 }),
    nonce
  )
}

export default async function firebaseAuthMiddleware(request: NextRequest) {
  const nonce = generateNonce()

  // A navigation to the logout path (the account menu's Sign out) lands on
  // /login; a fetch() to it keeps the library's JSON answer. See
  // `@/lib/auth/logout-navigation`.
  const logoutNavigation =
    request.nextUrl.pathname === logoutPath && isLogoutNavigation(request.headers)

  // Dev mode: skip auth, just add security headers. There are no session
  // cookies to clear, but no page at the logout path either.
  if (IS_DEV_MODE) {
    if (logoutNavigation) {
      return addSecurityHeaders(loginRedirectAfterLogout(request, []), nonce)
    }
    const headers = requestHeadersWithNonce(request, buildCsp(nonce), nonce)
    return addSecurityHeaders(NextResponse.next({ request: { headers } }), nonce)
  }

  const runAuthMiddleware = () => authMiddleware(request, {
    loginPath,
    logoutPath,
    ...authConfig,

    handleValidToken: async (_tokens, headers) => {
      const { pathname, searchParams } = request.nextUrl

      // Authenticated user on /login → redirect to dashboard. "Valid"
      // here means the cookie verifies — the backend session may still be
      // dead (idle-timed-out); a forced-logout arrival must render /login
      // or it loops back into the dead session.
      if (pathname === "/login" && !isForcedLogoutArrival(searchParams)) {
        return addSecurityHeaders(redirectToHome(request, { path: "/dashboard" }), nonce)
      }

      // `headers` carries the library's refreshed cookie; layer the nonce
      // and CSP onto it rather than starting from a fresh copy of the
      // request headers, so the rotated cookie isn't dropped.
      headers.set(NONCE_HEADER, nonce)
      headers.set("Content-Security-Policy", buildCsp(nonce))
      const response = NextResponse.next({ request: { headers } })
      return addSecurityHeaders(response, nonce)
    },

    handleInvalidToken: async (_reason) => {
      const { pathname } = request.nextUrl

      // Allow public paths without auth
      if (PUBLIC_PATHS.some((p) => pathname.startsWith(p))) {
        const passthroughHeaders = requestHeadersWithNonce(request, buildCsp(nonce), nonce)
        return addSecurityHeaders(
          NextResponse.next({ request: { headers: passthroughHeaders } }),
          nonce
        )
      }

      return addSecurityHeaders(
        redirectToLogin(request, { path: "/login", publicPaths: PUBLIC_PATHS }),
        nonce
      )
    },

    handleError: async (_error) => {
      return addSecurityHeaders(
        redirectToLogin(request, { path: "/login", publicPaths: PUBLIC_PATHS }),
        nonce
      )
    },
  })

  if (request.nextUrl.pathname.replace(/\/+$/, "") === loginPath) {
    // A session starts only from the refresh token every sign-in sends.
    if (!request.headers.get(REFRESH_TOKEN_HEADER_NAME)) {
      console.warn("login refused: no refresh token")
      return unauthorizedLogin(nonce)
    }
    // The client always gets the same 401; the log line is what tells a
    // wrong credential apart from login being broken for everyone.
    try {
      const login = await runAuthMiddleware()
      if (login.ok) return login
      console.warn("login refused: status", login.status)
    } catch (err) {
      // Code and name only: an INVALID_CREDENTIAL message embeds securetoken's body.
      console.warn("login refused:", errorCode(err), err instanceof Error ? err.name : typeof err)
    }
    return unauthorizedLogin(nonce)
  }

  const response = await runAuthMiddleware()

  // The library answers the logout path before verifying anything, with the
  // cookie-expiry headers on a JSON 200. Those headers are carried onto the
  // redirect as they are.
  if (logoutNavigation) {
    return addSecurityHeaders(
      loginRedirectAfterLogout(request, response.headers.getSetCookie()),
      nonce
    )
  }
  return response
}
