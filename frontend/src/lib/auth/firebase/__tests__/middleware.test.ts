// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { NextRequest, NextResponse } from "next/server"

vi.mock("@/lib/auth-config", () => ({
  authConfig: {},
  loginPath: "/api/login",
  logoutPath: "/api/logout",
}))

vi.mock("@/lib/auth/forced-logout", () => ({
  isForcedLogoutArrival: () => false,
}))

vi.mock("@/lib/auth/public-paths", () => ({
  builtInPublicPaths: () => ["/portal"],
  extraPublicPaths: () => [],
}))

// The library's answer to the logout path: a JSON 200 carrying the expiry
// of every session cookie, sent before any token is looked at. Shape as
// `removeAuthCookies` in next-firebase-auth-edge produces it with
// `enableMultipleCookies` on.
const EXPIRED_COOKIES = ["id", "refresh", "custom", "metadata", "sig"].map(
  (part) =>
    `AuthToken.${part}=; Path=/; Expires=Thu, 01 Jan 1970 00:00:00 GMT; HttpOnly; SameSite=Lax`
)

vi.mock("next-firebase-auth-edge", () => ({
  authMiddleware: async (
    request: NextRequest,
    options: {
      logoutPath: string
      handleInvalidToken: (reason: unknown) => Promise<NextResponse>
    }
  ) => {
    if (request.nextUrl.pathname === options.logoutPath) {
      const response = new NextResponse(JSON.stringify({ success: true }), {
        status: 200,
        headers: { "content-type": "application/json" },
      })
      for (const cookie of EXPIRED_COOKIES) response.headers.append("set-cookie", cookie)
      return response
    }
    return options.handleInvalidToken("no-token")
  },
  redirectToLogin: (_request: NextRequest, { path }: { path: string }) =>
    NextResponse.redirect(new URL(path, "https://example.test")),
  redirectToHome: (_request: NextRequest, { path }: { path: string }) =>
    NextResponse.redirect(new URL(path, "https://example.test")),
}))

afterEach(() => {
  vi.unstubAllEnvs()
  vi.resetModules()
})

describe("firebaseAuthMiddleware", () => {
  it("redirects an unauthenticated request to /login even when DEV_MODE is set on a production build", async () => {
    vi.stubEnv("NODE_ENV", "production")
    vi.stubEnv("DEV_MODE", "true")
    vi.resetModules()

    const { default: firebaseAuthMiddleware } = await import("../middleware")
    const request = new NextRequest("https://example.test/dashboard")

    const response = await firebaseAuthMiddleware(request)

    expect(response.status).toBe(307)
    expect(response.headers.get("location")).toBe("https://example.test/login")
  })

  it("skips auth for a non-production build with DEV_MODE set", async () => {
    vi.stubEnv("NODE_ENV", "development")
    vi.stubEnv("DEV_MODE", "true")
    vi.resetModules()

    const { default: firebaseAuthMiddleware } = await import("../middleware")
    const request = new NextRequest("https://example.test/dashboard")

    const response = await firebaseAuthMiddleware(request)

    expect(response.status).toBe(200)
    expect(response.headers.get("location")).toBeNull()  })
})

/**
 * The account menu signs out by navigating to the logout path. The library
 * answers that path with cookie expiry on a JSON body; a navigation must
 * land on /login carrying that same expiry, while a fetch() keeps the JSON.
 *
 * The requests say what they are through `Accept`: happy-dom's Request
 * drops `Sec-Fetch-Mode` as a forbidden header, so that branch is pinned in
 * logout-navigation.test.ts on a plain Headers instead.
 */
describe("firebaseAuthMiddleware logout path", () => {
  beforeEach(() => {
    vi.stubEnv("NODE_ENV", "production")
    vi.stubEnv("DEV_MODE", "")
    vi.resetModules()
  })

  it("answers a navigation with a redirect to /login carrying the cookie expiry unchanged", async () => {
    const { default: firebaseAuthMiddleware } = await import("../middleware")
    const request = new NextRequest("https://example.test/api/logout", {
      headers: { accept: "text/html,application/xhtml+xml" },
    })

    const response = await firebaseAuthMiddleware(request)

    expect(response.status).toBe(307)
    expect(response.headers.get("location")).toBe("https://example.test/login")
    expect(response.headers.getSetCookie()).toEqual(EXPIRED_COOKIES)
  })

  it("keeps the library's JSON answer for a fetch()", async () => {
    const { default: firebaseAuthMiddleware } = await import("../middleware")
    const request = new NextRequest("https://example.test/api/logout", {
      headers: { accept: "application/json" },
    })

    const response = await firebaseAuthMiddleware(request)

    expect(response.status).toBe(200)
    expect(response.headers.get("location")).toBeNull()
    expect(await response.json()).toEqual({ success: true })
    expect(response.headers.getSetCookie()).toEqual(EXPIRED_COOKIES)
  })

  it("lands a navigation on /login in dev mode too, where nothing serves the logout path", async () => {
    vi.stubEnv("NODE_ENV", "development")
    vi.stubEnv("DEV_MODE", "true")
    vi.resetModules()

    const { default: firebaseAuthMiddleware } = await import("../middleware")
    const request = new NextRequest("https://example.test/api/logout", {
      headers: { accept: "text/html,application/xhtml+xml" },
    })

    const response = await firebaseAuthMiddleware(request)

    expect(response.status).toBe(307)
    expect(response.headers.get("location")).toBe("https://example.test/login")
  })
})

function scriptSrcDirective(csp: string): string {
  return namedDirective(csp, "script-src")
}

function namedDirective(csp: string, name: string): string {
  const directive = csp.split(";").find((d) => d.trim().startsWith(`${name} `))
  if (!directive) throw new Error(`${name} directive not found in CSP`)
  return directive.trim()
}

describe("firebase middleware CSP", () => {
  beforeEach(() => {
    vi.resetModules()
    process.env.DEV_MODE = "true"
  })

  it("carries a nonce in script-src, with no 'unsafe-inline'", async () => {
    const { default: firebaseAuthMiddleware } = await import("../middleware")
    const request = new NextRequest("https://app.example.com/")

    const response = await firebaseAuthMiddleware(request)

    const csp = response.headers.get("Content-Security-Policy")
    expect(csp).toBeTruthy()
    const scriptSrc = scriptSrcDirective(csp!)
    expect(scriptSrc).not.toMatch(/unsafe-inline/)
    expect(scriptSrc).toMatch(/'nonce-[^']+'/)
  })

  it("lets the browser reach the object store a document upload goes to", async () => {
    // Silent when missing, and silent in the worst direction: the init call
    // is allowed, so a patient_documents row is created and the upload it
    // exists for is blocked by the browser, with nothing server-side to say
    // anything went wrong. A managed deployment does not need it — those
    // signed URLs are on storage.googleapis.com — which is exactly why it
    // can be left out of an S3-backed one without anybody noticing.
    vi.stubEnv("PUBLIC_FILE_STORAGE_URL", "https://s3.us-east-1.amazonaws.com")
    vi.resetModules()

    const { default: firebaseAuthMiddleware } = await import("../middleware")
    const request = new NextRequest("https://app.example.com/")

    const csp = (await firebaseAuthMiddleware(request)).headers.get(
      "Content-Security-Policy"
    )!

    expect(namedDirective(csp, "connect-src")).toContain(
      "https://s3.us-east-1.amazonaws.com"
    )
  })

  it("names no store when the deployment does not configure one", async () => {
    // The control: the directive is filled in from configuration, not
    // widened by default.
    vi.stubEnv("PUBLIC_FILE_STORAGE_URL", "")
    vi.resetModules()

    const { default: firebaseAuthMiddleware } = await import("../middleware")
    const request = new NextRequest("https://app.example.com/")

    const csp = (await firebaseAuthMiddleware(request)).headers.get(
      "Content-Security-Policy"
    )!

    expect(namedDirective(csp, "connect-src")).not.toContain("amazonaws.com")
    // Still reaches the managed store, through the wildcard it always had.
    expect(namedDirective(csp, "connect-src")).toContain("https://*.googleapis.com")
  })

  it("allows the hosts Stripe documents for Elements", async () => {
    // Each of these is silent when missing: the dialog still opens and the
    // card field simply never appears, or — worse for the frame wildcard and
    // the 3-D Secure host — it works until the load where it doesn't, because
    // whether Stripe starts a frame on a subdomain or a bank demands a
    // challenge is not our decision. Pinned so nobody trims the list back to
    // whatever one local page load happened to need.
    const { default: firebaseAuthMiddleware } = await import("../middleware")
    const request = new NextRequest("https://app.example.com/")

    const response = await firebaseAuthMiddleware(request)

    const csp = response.headers.get("Content-Security-Policy")!
    const scriptSrc = namedDirective(csp, "script-src")
    const frameSrc = namedDirective(csp, "frame-src")

    expect(scriptSrc).toContain("https://js.stripe.com")

    expect(frameSrc).toContain("https://js.stripe.com")
    expect(frameSrc).toContain("https://*.js.stripe.com")
    expect(frameSrc).toContain("https://hooks.stripe.com")

    expect(namedDirective(csp, "connect-src")).toContain("https://api.stripe.com")
  })

  it("adds the deployment's extra sources to their directives", async () => {
    vi.stubEnv("CSP_EXTRA_SCRIPT_SRC", "https://cdn.example.com/link/v2/stable/init.js")
    vi.stubEnv("CSP_EXTRA_FRAME_SRC", "https://cdn.example.com")
    vi.stubEnv("CSP_EXTRA_CONNECT_SRC", "https://sandbox.example.com")
    vi.resetModules()

    const { default: firebaseAuthMiddleware } = await import("../middleware")
    const csp = (
      await firebaseAuthMiddleware(new NextRequest("https://app.example.com/"))
    ).headers.get("Content-Security-Policy")!

    expect(namedDirective(csp, "script-src")).toContain(
      "https://cdn.example.com/link/v2/stable/init.js"
    )
    expect(namedDirective(csp, "frame-src")).toContain("https://cdn.example.com")
    expect(namedDirective(csp, "connect-src")).toContain("https://sandbox.example.com")
    expect(namedDirective(csp, "script-src")).not.toContain("sandbox.example.com")
  })

  it("fails at startup on an extra source that would widen the policy", async () => {
    vi.stubEnv("CSP_EXTRA_SCRIPT_SRC", "'unsafe-inline'")
    vi.resetModules()

    await expect(import("../middleware")).rejects.toThrow(/CSP_EXTRA_SCRIPT_SRC/)
  })

  it("does not allow Stripe products this app does not use", async () => {
    // Checkout, Connect embedded components, Link and the crypto onramp all
    // have their own hosts in Stripe's CSP guide. None are used here, and a
    // policy is only as good as what it leaves out.
    const { default: firebaseAuthMiddleware } = await import("../middleware")
    const request = new NextRequest("https://app.example.com/")

    const csp = (await firebaseAuthMiddleware(request)).headers.get(
      "Content-Security-Policy"
    )!

    for (const host of [
      "checkout.stripe.com",
      "connect-js.stripe.com",
      "crypto-js.stripe.com",
      "link.com",
    ]) {
      expect(csp).not.toContain(host)
    }
  })

  it("threads the same nonce through to the request headers the theme script reads", async () => {
    const { default: firebaseAuthMiddleware } = await import("../middleware")
    const request = new NextRequest("https://app.example.com/")

    const response = await firebaseAuthMiddleware(request)

    const csp = response.headers.get("Content-Security-Policy")!
    const [, nonce] = scriptSrcDirective(csp).match(/'nonce-([^']+)'/) ?? []
    expect(nonce).toBeTruthy()

    // Next.js propagates request headers via x-middleware-request-<name>;
    // this is what `headers().get("x-nonce")` resolves to in the layout.
    expect(response.headers.get("x-middleware-request-x-nonce")).toBe(nonce)
  })

  it("adds form-action 'self' https://accounts.google.com", async () => {
    const { default: firebaseAuthMiddleware } = await import("../middleware")
    const request = new NextRequest("https://app.example.com/")

    const response = await firebaseAuthMiddleware(request)

    expect(response.headers.get("Content-Security-Policy")).toContain(
      "form-action 'self' https://accounts.google.com"
    )
  })

  it("names no wildcard host in script-src", async () => {
    // The page's own scripts are the ones that can read a session token, so
    // every host they load from is named.
    const { default: firebaseAuthMiddleware } = await import("../middleware")
    const request = new NextRequest("https://app.example.com/")

    const csp = (await firebaseAuthMiddleware(request)).headers.get(
      "Content-Security-Policy"
    )!

    expect(namedDirective(csp, "script-src")).not.toContain("*")
  })

  it("refuses to be framed, which default-src does not cover", async () => {
    // next.config.ts sends frame-ancestors too, but this header replaces it
    // on every page the middleware answers.
    const { default: firebaseAuthMiddleware } = await import("../middleware")
    const request = new NextRequest("https://app.example.com/portal/acme")

    const csp = (await firebaseAuthMiddleware(request)).headers.get(
      "Content-Security-Policy"
    )!

    expect(namedDirective(csp, "frame-ancestors")).toBe("frame-ancestors 'none'")
  })

  it("keeps object-src 'none'", async () => {
    const { default: firebaseAuthMiddleware } = await import("../middleware")
    const request = new NextRequest("https://app.example.com/")

    const response = await firebaseAuthMiddleware(request)

    expect(response.headers.get("Content-Security-Policy")).toContain("object-src 'none'")  })
})
