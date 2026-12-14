// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

// @vitest-environment node
// The proxy runs in the Node.js runtime. The suite's default DOM environment
// supplies a browser `Request`, which drops the `Host` header as a forbidden
// name — and the portal-host rules read exactly that header.

import { readFileSync } from "fs"
import { join } from "path"
import { NextRequest, NextResponse } from "next/server"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

import proxy from "../proxy"
import { authProviderMiddleware } from "@/lib/auth/middleware"
import { lookupPortalSlug, lookupPracticeHost } from "@/lib/portal-host/practice-host-lookup"
import { UNKNOWN_PRACTICE_HEADER, UNKNOWN_PRACTICE_PATH } from "@/lib/portal-host/unknown-practice"
import { fetchSiteFile, lookupSiteHost } from "@/lib/portal-host/practice-site-lookup"

// Stubbing the provider chain keeps the edge auth stack (and its env
// requirements) out of the test environment; what matters here is only
// whether the proxy delegates to it.
vi.mock("@/lib/auth/middleware", () => ({
  authProviderMiddleware: vi.fn(() => NextResponse.next()),
}))

// The backend lookup is its own unit (practice-host-lookup.test.ts); here it
// only matters what the proxy does with each answer.
vi.mock("@/lib/portal-host/practice-host-lookup", () => ({
  lookupPracticeHost: vi.fn(async () => null),
  lookupPortalSlug: vi.fn(async () => true),
}))

// Likewise the website lookup and file fetch (practice-site-lookup.test.ts).
vi.mock("@/lib/portal-host/practice-site-lookup", () => ({
  lookupSiteHost: vi.fn(async () => null),
  fetchSiteFile: vi.fn(async () => new Response("<h1>Home</h1>", { status: 200 })),
}))

// proxy.ts (renamed from middleware.ts per the Next 16 convention)
// carries the matcher list that downstream deployment configs mirror,
// so its shape is a contract worth guarding directly. Asserting on the
// file text, not the imported config, avoids pulling the auth provider
// chain into the test environment.

const proxySource = readFileSync(join(__dirname, "..", "proxy.ts"), "utf8")

describe("frontend/proxy.ts matcher contract", () => {
  it("still exempts /api/login", () => {
    expect(proxySource).toContain("/api/login")
  })

  it("still exempts /api/logout", () => {
    expect(proxySource).toContain("/api/logout")
  })

  it("still bypasses the Firebase auth helper (__/) prefix", () => {
    expect(proxySource).toContain("__/")
  })
})

describe("frontend/proxy.ts static asset methods", () => {
  const chunkUrl = "https://example.test/_next/static/chunks/x.js"

  beforeEach(() => {
    vi.mocked(authProviderMiddleware).mockClear()
  })

  it("rejects a POST to a build asset path with 405 instead of letting it reach the action handler", async () => {
    const response = await proxy(new NextRequest(chunkUrl, { method: "POST" }))

    expect(response.status).toBe(405)
    expect(response.headers.get("Allow")).toBe("GET, HEAD")
    expect(await response.text()).toBe("")
    expect(authProviderMiddleware).not.toHaveBeenCalled()
  })

  it.each(["PUT", "DELETE", "PATCH"])("rejects %s to a build asset path too", async (method) => {
    const response = await proxy(new NextRequest(chunkUrl, { method }))

    expect(response.status).toBe(405)
  })

  it("passes a GET of a build asset straight through without a redirect", async () => {
    const response = await proxy(new NextRequest(chunkUrl, { method: "GET" }))

    expect(response.status).toBe(200)
    expect(response.headers.get("location")).toBeNull()
    expect(authProviderMiddleware).not.toHaveBeenCalled()
  })

  it("passes a HEAD of a build asset straight through", async () => {
    const response = await proxy(new NextRequest(chunkUrl, { method: "HEAD" }))

    expect(response.status).toBe(200)
    expect(authProviderMiddleware).not.toHaveBeenCalled()
  })

  it("still hands non-asset requests to the auth provider", async () => {
    await proxy(new NextRequest("https://example.test/patients", { method: "POST" }))

    expect(authProviderMiddleware).toHaveBeenCalledTimes(1)
  })

  it("matches build asset paths so the check can run at all", () => {
    expect(proxySource).toContain("/_next/static/:path*")
  })
})

describe("frontend/proxy.ts redirect Content-Type", () => {
  // Next writes a redirect's target address as its body; the type of that
  // body is the one header a redirect cannot leave to the page it leads to.
  afterEach(() => {
    vi.unstubAllEnvs()
  })

  it("types the body of the provider's sign-in redirect", async () => {
    vi.mocked(authProviderMiddleware).mockImplementationOnce(() =>
      NextResponse.redirect(new URL("https://example.test/login?redirect=%2F")),
    )

    const response = await proxy(new NextRequest("https://example.test/"))

    expect(response.status).toBe(307)
    expect(response.headers.get("content-type")).toBe("text/plain; charset=utf-8")
  })

  it("types the body of the proxy's own redirect", async () => {
    vi.stubEnv("PORTAL_HOSTS", "portal.example.org")
    const response = await proxy(
      new NextRequest("https://app.example.org/portal/acme", { headers: { host: "app.example.org" } }),
    )

    expect(response.status).toBe(301)
    expect(response.headers.get("content-type")).toBe("text/plain; charset=utf-8")
  })

  it("leaves a redirect that already names its type", async () => {
    vi.mocked(authProviderMiddleware).mockImplementationOnce(() =>
      NextResponse.redirect(new URL("https://example.test/login"), {
        headers: { "Content-Type": "text/html; charset=utf-8" },
      }),
    )

    const response = await proxy(new NextRequest("https://example.test/"))

    expect(response.headers.get("content-type")).toBe("text/html; charset=utf-8")
  })

  it("sets no type on a pass-through, whose page sends its own", async () => {
    // A middleware header on a pass-through lands on the page's answer, so a
    // type set here would overwrite the page's.
    const response = await proxy(new NextRequest("https://example.test/dashboard"))

    expect(response.headers.get("location")).toBeNull()
    expect(response.headers.get("content-type")).toBeNull()
  })
})

describe("frontend/proxy.ts portal host", () => {
  const PORTAL = "portal.example.org"

  function at(url: string, host: string, method = "GET") {
    return new NextRequest(url, { method, headers: { host } })
  }

  beforeEach(() => {
    vi.mocked(authProviderMiddleware).mockClear()
  })

  afterEach(() => {
    vi.unstubAllEnvs()
  })

  it("changes nothing when PORTAL_HOSTS is unset", async () => {
    vi.stubEnv("PORTAL_HOSTS", "")
    const response = await proxy(at("https://app.example.org/portal/acme?x=1", "app.example.org"))

    expect(response.status).toBe(200)
    expect(response.headers.get("location")).toBeNull()
    expect(response.headers.get("x-middleware-rewrite")).toBeNull()
    expect(authProviderMiddleware).toHaveBeenCalledTimes(1)
  })

  it("rewrites /{slug} on the portal host, carrying the provider's security headers", async () => {
    vi.stubEnv("PORTAL_HOSTS", PORTAL)
    vi.mocked(authProviderMiddleware).mockImplementationOnce(() => {
      const response = NextResponse.next({ request: { headers: new Headers({ "x-nonce": "abc" }) } })
      response.headers.set("Content-Security-Policy", "default-src 'self'")
      return response
    })

    const response = await proxy(at(`https://${PORTAL}/acme/recover?utm=1`, PORTAL))

    expect(response.headers.get("x-middleware-rewrite")).toBe(`https://${PORTAL}/portal/acme/recover?utm=1`)
    expect(response.headers.get("Content-Security-Policy")).toBe("default-src 'self'")
    expect(response.headers.get("x-middleware-request-x-nonce")).toBe("abc")
    expect(response.headers.get("location")).toBeNull()
    const seen = vi.mocked(authProviderMiddleware).mock.calls[0][0]
    expect(seen.nextUrl.pathname).toBe("/portal/acme/recover")
  })

  it("serves /portal/... on the portal host through the provider as it is", async () => {
    vi.stubEnv("PORTAL_HOSTS", PORTAL)
    const response = await proxy(at(`https://${PORTAL}/portal/acme`, PORTAL))

    expect(response.status).toBe(200)
    expect(response.headers.get("x-middleware-rewrite")).toBeNull()
    expect(authProviderMiddleware).toHaveBeenCalledTimes(1)
  })

  it.each(["/", "/dashboard", "/login", "/dashboard/patients", "/__/auth/handler", "/api/logout", "/api/auth/session"])(
    "answers %s on the portal host with a 404 and never a sign-in redirect",
    async (path) => {
      vi.stubEnv("PORTAL_HOSTS", PORTAL)
      const response = await proxy(at(`https://${PORTAL}${path}`, PORTAL))

      expect(response.status).toBe(404)
      expect(response.headers.get("location")).toBeNull()
      expect(authProviderMiddleware).not.toHaveBeenCalled()
    },
  )

  describe("a slug no practice holds", () => {
    beforeEach(() => {
      // Both real providers forward the request's headers on a public path
      // (requestHeadersWithNonce copies them), which is how the mark reaches
      // the page; the default stub drops them.
      vi.mocked(authProviderMiddleware).mockImplementation((req: NextRequest) =>
        NextResponse.next({ request: { headers: req.headers } }),
      )
    })

    afterEach(() => {
      vi.mocked(authProviderMiddleware).mockImplementation(() => NextResponse.next())
      vi.mocked(lookupPortalSlug).mockReset()
      vi.mocked(lookupPortalSlug).mockResolvedValue(true)
    })

    // Serving a path no route matches is what makes the status a 404; the
    // mark is what makes app/not-found.tsx show the portal's card there.
    it.each([
      ["the portal host", PORTAL, "/no-such-practice"],
      ["the portal host's /portal route", PORTAL, "/portal/no-such-practice/forms"],
    ])("on %s, is served as the unknown-practice 404, marked", async (_where, host, path) => {
      vi.stubEnv("PORTAL_HOSTS", PORTAL)
      vi.mocked(lookupPortalSlug).mockResolvedValue(null)
      const response = await proxy(at(`https://${host}${path}`, host))

      expect(lookupPortalSlug).toHaveBeenCalledWith("no-such-practice")
      expect(response.headers.get("x-middleware-rewrite")).toBe(`https://${host}${UNKNOWN_PRACTICE_PATH}`)
      expect(response.headers.get(`x-middleware-request-${UNKNOWN_PRACTICE_HEADER}`)).toBe("1")
      expect(response.headers.get("location")).toBeNull()
      // The provider saw the public portal route, so it neither redirected
      // to sign-in nor withheld the security headers.
      expect(vi.mocked(authProviderMiddleware).mock.calls[0][0].nextUrl.pathname).toMatch(/^\/portal\/no-such-practice/)
    })

    it("is served the same way with no portal host, at /portal/{slug}", async () => {
      vi.stubEnv("PORTAL_HOSTS", "")
      vi.mocked(lookupPortalSlug).mockResolvedValue(null)
      const response = await proxy(at("https://app.example.org/portal/no-such-practice", "app.example.org"))

      expect(response.headers.get("x-middleware-rewrite")).toBe(`https://app.example.org${UNKNOWN_PRACTICE_PATH}`)
    })

    it("serves the portal as before when the lookup could not be made", async () => {
      vi.stubEnv("PORTAL_HOSTS", PORTAL)
      vi.mocked(lookupPortalSlug).mockResolvedValue("unavailable")
      const response = await proxy(at(`https://${PORTAL}/acme`, PORTAL))

      expect(response.headers.get("x-middleware-rewrite")).toBe(`https://${PORTAL}/portal/acme`)
      expect(response.headers.get(`x-middleware-request-${UNKNOWN_PRACTICE_HEADER}`)).toBeNull()
    })

    it("drops a mark the visitor sent for a practice that exists", async () => {
      vi.stubEnv("PORTAL_HOSTS", PORTAL)
      const response = await proxy(
        new NextRequest(`https://${PORTAL}/acme`, { headers: { host: PORTAL, [UNKNOWN_PRACTICE_HEADER]: "1" } }),
      )

      expect(response.headers.get("x-middleware-rewrite")).toBe(`https://${PORTAL}/portal/acme`)
      expect(response.headers.get(`x-middleware-request-${UNKNOWN_PRACTICE_HEADER}`)).toBeNull()
    })
  })

  it.each(["/actuator/env", "/acme/phpinfo", "/portal/acme/actuator"])(
    "answers %s, which no portal page serves, with a 404 before the page is ever reached",
    async (path) => {
      vi.stubEnv("PORTAL_HOSTS", PORTAL)
      const response = await proxy(at(`https://${PORTAL}${path}`, PORTAL))

      expect(response.status).toBe(404)
      expect(response.headers.get("x-middleware-rewrite")).toBeNull()
      expect(authProviderMiddleware).not.toHaveBeenCalled()
    },
  )

  it("passes the frontend's own /api through on the portal host", async () => {
    vi.stubEnv("PORTAL_HOSTS", PORTAL)
    const response = await proxy(at(`https://${PORTAL}/api/config`, PORTAL))

    expect(response.status).toBe(200)
    expect(authProviderMiddleware).not.toHaveBeenCalled()
  })

  it("redirects /portal/... off the portal host with a 301, query kept", async () => {
    vi.stubEnv("PORTAL_HOSTS", `${PORTAL},second.example.org`)
    const response = await proxy(at("https://app.example.org/portal/acme/recover?a=1", "app.example.org"))

    expect(response.status).toBe(301)
    expect(response.headers.get("location")).toBe(`https://${PORTAL}/acme/recover?a=1`)
    expect(authProviderMiddleware).not.toHaveBeenCalled()
  })

  it("leaves the clinician host's own routes to the provider", async () => {
    vi.stubEnv("PORTAL_HOSTS", PORTAL)
    await proxy(at("https://app.example.org/dashboard", "app.example.org"))

    expect(authProviderMiddleware).toHaveBeenCalledTimes(1)
  })

  it("passes the Firebase helper through untouched off the portal host", async () => {
    for (const hosts of ["", PORTAL]) {
      vi.stubEnv("PORTAL_HOSTS", hosts)
      const response = await proxy(at("https://app.example.org/__/auth/handler", "app.example.org"))

      expect(response.status).toBe(200)
      expect(response.headers.get("location")).toBeNull()
    }
    expect(authProviderMiddleware).not.toHaveBeenCalled()
  })
})

describe("frontend/proxy.ts practice host", () => {
  const APP = "app.example.org"
  const PRIMARY = "portal.example.com"
  const ALIAS = "clients.example.com"

  function at(url: string, host: string) {
    return new NextRequest(url, { headers: { host } })
  }

  beforeEach(() => {
    vi.mocked(authProviderMiddleware).mockClear()
    vi.mocked(lookupPracticeHost).mockReset()
    vi.mocked(lookupPracticeHost).mockResolvedValue({ slug: "acme", primaryHost: PRIMARY, theme: null, siteHost: null, header: null })
    vi.stubEnv("APP_HOSTS", APP)
    vi.stubEnv("PORTAL_HOSTS", "portal.example.org")
  })

  afterEach(() => {
    vi.unstubAllEnvs()
  })

  it("looks nothing up when APP_HOSTS is unset", async () => {
    vi.stubEnv("APP_HOSTS", "")
    await proxy(at(`https://${PRIMARY}/dashboard`, PRIMARY))

    expect(lookupPracticeHost).not.toHaveBeenCalled()
    expect(authProviderMiddleware).toHaveBeenCalledTimes(1)
  })

  it("looks nothing up for the app's own host, which is served as before", async () => {
    const response = await proxy(at(`https://${APP}/dashboard`, APP))

    expect(lookupPracticeHost).not.toHaveBeenCalled()
    expect(response.headers.get("x-middleware-rewrite")).toBeNull()
    expect(authProviderMiddleware).toHaveBeenCalledTimes(1)
  })

  it("serves the practice's portal at the root of its primary host, address unchanged", async () => {
    const response = await proxy(at(`https://${PRIMARY}/messaging?x=1`, `${PRIMARY}:443`))

    expect(lookupPracticeHost).toHaveBeenCalledWith(PRIMARY)
    expect(response.headers.get("x-middleware-rewrite")).toBe(`https://${PRIMARY}/portal/acme/messaging?x=1`)
    expect(response.headers.get("location")).toBeNull()
    const seen = vi.mocked(authProviderMiddleware).mock.calls[0][0]
    expect(seen.nextUrl.pathname).toBe("/portal/acme/messaging")
  })

  it("sends an alias to the primary with a 301", async () => {
    const response = await proxy(at(`https://${ALIAS}/forms?y=2`, ALIAS))

    expect(response.status).toBe(301)
    expect(response.headers.get("location")).toBe(`https://${PRIMARY}/forms?y=2`)
  })

  it("answers another practice's portal on this host with a 404", async () => {
    const response = await proxy(at(`https://${PRIMARY}/portal/other`, PRIMARY))

    expect(response.status).toBe(404)
    expect(authProviderMiddleware).not.toHaveBeenCalled()
  })

  it("moves the practice's own /portal/{slug} address to the root with a 301", async () => {
    const response = await proxy(at(`https://${PRIMARY}/portal/acme/recover`, PRIMARY))

    expect(response.status).toBe(301)
    expect(response.headers.get("location")).toBe(`https://${PRIMARY}/recover`)
  })

  it("answers a host that serves nothing with a 404, never the clinician app", async () => {
    vi.mocked(lookupPracticeHost).mockResolvedValue(null)
    for (const path of ["/", "/dashboard", "/login", "/portal/acme"]) {
      const response = await proxy(at(`https://unknown.example.com${path}`, "unknown.example.com"))
      expect(response.status, path).toBe(404)
      expect(response.headers.get("location"), path).toBeNull()
    }
    expect(authProviderMiddleware).not.toHaveBeenCalled()
  })

  it("answers 503 when the lookup could not be made", async () => {
    vi.mocked(lookupPracticeHost).mockResolvedValue("unavailable")
    const response = await proxy(at(`https://${PRIMARY}/`, PRIMARY))

    expect(response.status).toBe(503)
    expect(authProviderMiddleware).not.toHaveBeenCalled()
  })

  it("answers a host no practice could hold with a 404 without asking", async () => {
    const response = await proxy(at("https://bad_host.example.com/", "bad_host.example.com"))

    expect(response.status).toBe(404)
    expect(lookupPracticeHost).not.toHaveBeenCalled()
  })
})

describe("frontend/proxy.ts website host", () => {
  const APP = "app.example.org"
  const SITE = "example.com"
  const WWW = "www.example.com"

  function at(url: string, host: string, init: { method?: string; headers?: Record<string, string> } = {}) {
    return new NextRequest(url, { method: init.method, headers: { host, ...init.headers } })
  }

  beforeEach(() => {
    vi.mocked(authProviderMiddleware).mockClear()
    vi.mocked(lookupPracticeHost).mockReset()
    vi.mocked(lookupPracticeHost).mockResolvedValue(null)
    vi.mocked(lookupSiteHost).mockReset()
    vi.mocked(lookupSiteHost).mockResolvedValue({ primaryHost: SITE, portalHost: null, hideFromSearch: false })
    vi.mocked(fetchSiteFile).mockClear()
    vi.stubEnv("APP_HOSTS", APP)
  })

  afterEach(() => {
    vi.unstubAllEnvs()
  })

  it.each(["/", "/about/", "/css/site.css", "/favicon.ico", "/api/login", "/dashboard"])(
    "serves %s from the website, never the app",
    async (path) => {
      const response = await proxy(at(`https://${SITE}${path}`, SITE, { headers: { "if-none-match": '"v2"' } }))

      expect(await response.text()).toBe("<h1>Home</h1>")
      expect(fetchSiteFile).toHaveBeenCalledWith({
        hostname: SITE,
        address: `https://${SITE}${path}`,
        pathname: path,
        method: "GET",
        ifNoneMatch: '"v2"',
        hideFromSearch: false,
        forwardHeaders: {},
      })
      expect(response.headers.get("location")).toBeNull()
      expect(authProviderMiddleware).not.toHaveBeenCalled()
    },
  )

  it("tells the backend which visitor each website file is for, so visitors do not share one budget", async () => {
    vi.stubEnv("FRONTEND_FORWARD_SECRET", "s3cret")
    const visitor = { "x-forwarded-for": "6.6.6.6, 198.51.100.7", "user-agent": "Browser/1" }

    await proxy(at(`https://${SITE}/css/site.css`, SITE, { headers: visitor }))

    expect(vi.mocked(fetchSiteFile).mock.calls[0][0].forwardHeaders).toEqual({
      "X-Pablo-Frontend-Auth": "s3cret",
      "X-Pablo-Client-IP": "198.51.100.7",
      "X-Pablo-Client-UA": "Browser/1",
    })
  })

  it("asks for the website only once the host is known to be no practice's portal", async () => {
    await proxy(at(`https://${SITE}/`, SITE))

    expect(lookupPracticeHost).toHaveBeenCalledWith(SITE)
    expect(lookupSiteHost).toHaveBeenCalledWith(SITE)
  })

  it("sends www to the primary with a 301, path and query kept", async () => {
    const response = await proxy(at(`https://${WWW}/team/?ref=card`, WWW))

    expect(response.status).toBe(301)
    expect(response.headers.get("location")).toBe(`https://${SITE}/team/?ref=card`)
    expect(fetchSiteFile).not.toHaveBeenCalled()
  })

  it("answers a host with nothing published, or not working, with a plain 404", async () => {
    vi.mocked(lookupSiteHost).mockResolvedValue(null)
    for (const path of ["/", "/index.html"]) {
      const response = await proxy(at(`https://${SITE}${path}`, SITE))
      expect(response.status, path).toBe(404)
      expect(await response.text()).toBe("Not Found")
    }
    expect(fetchSiteFile).not.toHaveBeenCalled()
  })

  it("answers 503 when the website lookup could not be made", async () => {
    vi.mocked(lookupSiteHost).mockResolvedValue("unavailable")
    const response = await proxy(at(`https://${SITE}/`, SITE))

    expect(response.status).toBe(503)
  })

  it("sends /portal on a hosted website address to the practice's portal host", async () => {
    const hosted = "acme.hosted.example"
    vi.mocked(lookupSiteHost).mockResolvedValue({ primaryHost: null, portalHost: "acme.portal.hosted.example", hideFromSearch: false })

    const response = await proxy(at(`https://${hosted}/portal/forms?from=email`, hosted))

    expect(response.status).toBe(301)
    expect(response.headers.get("location")).toBe("https://acme.portal.hosted.example/forms?from=email")
    expect(fetchSiteFile).not.toHaveBeenCalled()
    expect(authProviderMiddleware).not.toHaveBeenCalled()
  })

  it("refuses a POST: a website is static", async () => {
    const response = await proxy(at(`https://${SITE}/contact`, SITE, { method: "POST" }))

    expect(response.status).toBe(405)
    expect(response.headers.get("allow")).toBe("GET, HEAD")
    expect(fetchSiteFile).not.toHaveBeenCalled()
  })

  it("leaves robots.txt and every answer to the website while the practice lets search engines list it", async () => {
    for (const [host, path] of [
      [SITE, "/robots.txt"],
      [WWW, "/"],
    ]) {
      const response = await proxy(at(`https://${host}${path}`, host))
      expect(response.headers.get("x-robots-tag"), `${host}${path}`).toBeNull()
    }
    expect(fetchSiteFile).toHaveBeenCalledWith(expect.objectContaining({ pathname: "/robots.txt", hideFromSearch: false }))
  })

  describe("for a practice that asks search engines not to list its website", () => {
    beforeEach(() => {
      vi.mocked(lookupSiteHost).mockResolvedValue({ primaryHost: SITE, portalHost: null, hideFromSearch: true })
    })

    it("asks for each file with the setting, so its answer says noindex", async () => {
      await proxy(at(`https://${SITE}/about/`, SITE))

      expect(fetchSiteFile).toHaveBeenCalledWith(expect.objectContaining({ pathname: "/about/", hideFromSearch: true }))
    })

    it.each([SITE, WWW])("answers robots.txt on %s itself, disallowing everything", async (host) => {
      const response = await proxy(at(`https://${host}/robots.txt`, host))

      expect(response.status).toBe(200)
      expect(await response.text()).toBe("User-agent: *\nDisallow: /\n")
      expect(response.headers.get("content-type")).toBe("text/plain; charset=utf-8")
      expect(response.headers.get("x-robots-tag")).toBe("noindex, nofollow")
      expect(response.headers.get("location")).toBeNull()
      expect(fetchSiteFile).not.toHaveBeenCalled()
    })

    it("says noindex on the redirect to the primary and on a refused method", async () => {
      const redirect = await proxy(at(`https://${WWW}/team/`, WWW))
      expect(redirect.status).toBe(301)
      expect(redirect.headers.get("x-robots-tag")).toBe("noindex, nofollow")

      const refused = await proxy(at(`https://${SITE}/contact`, SITE, { method: "POST" }))
      expect(refused.status).toBe(405)
      expect(refused.headers.get("x-robots-tag")).toBe("noindex, nofollow")
    })
  })

  it("leaves a portal host's files to the app, as before", async () => {
    vi.mocked(lookupPracticeHost).mockResolvedValue({ slug: "acme", primaryHost: "portal.example.com", theme: null, siteHost: null, header: null })
    const response = await proxy(at("https://portal.example.com/icon.png", "portal.example.com"))

    expect(response.status).toBe(200)
    expect(response.headers.get("x-middleware-next")).toBe("1")
    expect(lookupSiteHost).not.toHaveBeenCalled()
  })
})

describe("frontend/proxy.ts files and trailing slashes off a website host", () => {
  const APP = "app.example.org"

  function at(url: string) {
    return new NextRequest(url, { headers: { host: APP } })
  }

  beforeEach(() => {
    vi.mocked(authProviderMiddleware).mockClear()
    vi.mocked(lookupPracticeHost).mockClear()
    vi.stubEnv("APP_HOSTS", APP)
  })

  afterEach(() => {
    vi.unstubAllEnvs()
  })

  it.each(["/robots.txt", "/favicon.ico", "/brand/logo.svg"])("passes %s on the app's host straight through", async (path) => {
    const response = await proxy(at(`https://${APP}${path}`))

    expect(response.headers.get("x-middleware-next")).toBe("1")
    expect(authProviderMiddleware).not.toHaveBeenCalled()
    expect(lookupPracticeHost).not.toHaveBeenCalled()
  })

  it("redirects /path/ to /path on the app's host, as Next did before the proxy took it over", async () => {
    const response = await proxy(at(`https://${APP}/dashboard/patients/?tab=all`))

    expect(response.status).toBe(308)
    expect(response.headers.get("location")).toBe(`https://${APP}/dashboard/patients?tab=all`)
    expect(authProviderMiddleware).not.toHaveBeenCalled()
  })

  it("matches file paths so a website host can serve its own", () => {
    expect(proxySource).toContain(String.raw`"/((?!_next/|__/).*\\..*)"`)
  })
})
