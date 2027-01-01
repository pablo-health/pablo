// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * apiClient auth-failure handling: an unrecoverable 401 boots the user to
 * /login instead of stranding them on a logged-in-looking page that throws on
 * every action. Covers the recoverable refresh-retry, the terminal
 * session-expired redirect (for each terminal code), idle-timeout, MFA
 * pass-through, the caller-token scope, and the single-redirect re-entry guard.
 *
 * WIRE SHAPE. Every case here runs against BOTH envelope shapes the API
 * emits, because the shape is what this suite previously got wrong. A route
 * that raises `HTTPException(detail={"error": ...})` reaches the client as
 * `{"detail": {"error": ...}}` — FastAPI's renderer wraps the detail — while a
 * body written straight to a `JSONResponse` arrives flat. The old fixtures
 * asserted only the flat shape, which no auth raise site actually produces, so
 * the suite passed green while every redirect and retry below was dead in a
 * real browser: the code resolved to UNKNOWN_ERROR and matched nothing.
 *
 * Keep both shapes. Dropping the nested one is what let this regress unseen.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest"

const getIdToken = vi.fn()
const signOut = vi.fn()

vi.mock("@/lib/auth/provider", () => ({
  getClientAuthProvider: () => ({ getIdToken, signOut }),
}))
// No error-path interceptors in these tests.
vi.mock("../client.extensions", () => ({ apiErrorInterceptors: [] }))

/**
 * The two real wire shapes. `nested` is what an `HTTPException(detail=...)`
 * raise site produces — the one every auth code below actually travels in.
 */
const ENVELOPES = {
  nested: (code: string) => ({ detail: { error: { code, message: code } } }),
  flat: (code: string) => ({ error: { code, message: code } }),
} as const

type EnvelopeShape = keyof typeof ENVELOPES

// Reassigned per shape by the describe.each below, so the existing cases read
// unchanged while running twice.
let envelope: EnvelopeShape = "nested"

function err401(code: string): Response {
  return new Response(JSON.stringify(ENVELOPES[envelope](code)), {
    status: 401,
    headers: { "content-type": "application/json" },
  })
}
function err403(code: string): Response {
  return new Response(JSON.stringify(ENVELOPES[envelope](code)), {
    status: 403,
    headers: { "content-type": "application/json" },
  })
}
function ok200(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { "content-type": "application/json" },
  })
}

let assignSpy: ReturnType<typeof vi.fn>

// Re-import the module fresh each test so its module-level "logout in flight"
// guard is reset between cases.
async function freshClient() {
  vi.resetModules()
  const mod = await import("../client")
  mod.setApiUrl("http://test")
  return mod
}

beforeEach(() => {
  getIdToken.mockReset().mockResolvedValue("tok")
  signOut.mockReset().mockResolvedValue(undefined)
  assignSpy = vi.fn()
  // happy-dom's real location.assign would attempt a navigation; replace it.
  Object.defineProperty(window, "location", {
    configurable: true,
    writable: true,
    value: { assign: assignSpy, href: "http://test/" },
  })
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe.each(["nested", "flat"] as const)(
  "apiClient terminal-auth handling (%s envelope)",
  (shape) => {
  beforeEach(() => {
    envelope = shape
  })

  it("retries once on an expired token, then succeeds without redirecting", async () => {
    const client = await freshClient()
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(err401("TOKEN_EXPIRED"))
      .mockResolvedValueOnce(ok200({ ok: true }))
    vi.stubGlobal("fetch", fetchMock)

    await expect(client.get("/api/x")).resolves.toEqual({ ok: true })
    expect(fetchMock).toHaveBeenCalledTimes(2) // initial + force-refresh retry
    expect(getIdToken).toHaveBeenNthCalledWith(2, true) // retry forces refresh
    expect(assignSpy).not.toHaveBeenCalled()
    expect(signOut).not.toHaveBeenCalled()
  })

  it("boots to /login?reason=session_expired when an expired token survives the retry", async () => {
    const client = await freshClient()
    const fetchMock = vi.fn().mockResolvedValue(err401("TOKEN_EXPIRED"))
    vi.stubGlobal("fetch", fetchMock)

    await expect(client.get("/api/x")).rejects.toMatchObject({ code: "TOKEN_EXPIRED" })
    expect(fetchMock).toHaveBeenCalledTimes(2) // initial + retry, both still 401
    await vi.waitFor(() => {
      expect(signOut).toHaveBeenCalledWith({ wipePersisted: true })
      expect(assignSpy).toHaveBeenCalledWith("/login?reason=session_expired")
    })
  })

  it.each(["TOKEN_REVOKED", "USER_DISABLED", "SESSION_EXPIRED"])(
    "boots to /login for terminal code %s without retrying",
    async (code) => {
      const client = await freshClient()
      const fetchMock = vi.fn().mockResolvedValue(err401(code))
      vi.stubGlobal("fetch", fetchMock)

      await expect(client.get("/api/x")).rejects.toMatchObject({ code })
      expect(fetchMock).toHaveBeenCalledTimes(1) // not a refresh-retry code
      await vi.waitFor(() =>
        expect(assignSpy).toHaveBeenCalledWith("/login?reason=session_expired"),
      )
    },
  )

  it("redirects with reason=idle_timeout on an idle 401", async () => {
    const client = await freshClient()
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(err401("IDLE_TIMEOUT")))

    await expect(client.get("/api/x")).rejects.toMatchObject({ code: "IDLE_TIMEOUT" })
    await vi.waitFor(() =>
      expect(assignSpy).toHaveBeenCalledWith("/login?reason=idle_timeout"),
    )
  })

  it("does NOT redirect on MFA_REQUIRED — that drives the step-up flow", async () => {
    const client = await freshClient()
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(err401("MFA_REQUIRED")))

    await expect(client.get("/api/x")).rejects.toMatchObject({ code: "MFA_REQUIRED" })
    await Promise.resolve()
    expect(assignSpy).not.toHaveBeenCalled()
    expect(signOut).not.toHaveBeenCalled()
  })

  it("does NOT auto-redirect when the caller supplied its own token", async () => {
    const client = await freshClient()
    const fetchMock = vi.fn().mockResolvedValue(err401("TOKEN_EXPIRED"))
    vi.stubGlobal("fetch", fetchMock)

    await expect(client.get("/api/x", "caller-token")).rejects.toMatchObject({
      code: "TOKEN_EXPIRED",
    })
    expect(fetchMock).toHaveBeenCalledTimes(1) // retry + redirect are !token-scoped
    await Promise.resolve()
    expect(assignSpy).not.toHaveBeenCalled()
  })

  it("retries once with a fresh token on 403 EMAIL_NOT_VERIFIED, then succeeds", async () => {
    const client = await freshClient()
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(err403("EMAIL_NOT_VERIFIED"))
      .mockResolvedValueOnce(ok200({ ok: true }))
    vi.stubGlobal("fetch", fetchMock)

    await expect(client.get("/api/x")).resolves.toEqual({ ok: true })
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(getIdToken).toHaveBeenNthCalledWith(2, true)
    expect(assignSpy).not.toHaveBeenCalled()
  })

  it("surfaces EMAIL_NOT_VERIFIED when it survives the single retry", async () => {
    const client = await freshClient()
    const fetchMock = vi.fn().mockResolvedValue(err403("EMAIL_NOT_VERIFIED"))
    vi.stubGlobal("fetch", fetchMock)

    await expect(client.get("/api/x")).rejects.toMatchObject({
      code: "EMAIL_NOT_VERIFIED",
    })
    expect(fetchMock).toHaveBeenCalledTimes(2)
    await Promise.resolve()
    expect(assignSpy).not.toHaveBeenCalled()
    expect(signOut).not.toHaveBeenCalled()
  })

  it("does not retry other 403s", async () => {
    const client = await freshClient()
    const fetchMock = vi.fn().mockResolvedValue(err403("FORBIDDEN"))
    vi.stubGlobal("fetch", fetchMock)

    await expect(client.get("/api/x")).rejects.toMatchObject({ code: "FORBIDDEN" })
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it("fires a single sign-out + redirect for a burst of terminal 401s", async () => {
    const client = await freshClient()
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(err401("TOKEN_REVOKED")))

    await Promise.allSettled([
      client.get("/api/a"),
      client.get("/api/b"),
      client.get("/api/c"),
    ])
    await vi.waitFor(() => expect(assignSpy).toHaveBeenCalled())
    expect(assignSpy).toHaveBeenCalledTimes(1)
    expect(signOut).toHaveBeenCalledTimes(1)
  })
})

describe.each(["nested", "flat"] as const)(
  "getBlob terminal-auth handling (%s envelope)",
  (shape) => {
  beforeEach(() => {
    envelope = shape
  })

  it("redirects with reason=idle_timeout on an idle 401", async () => {
    const client = await freshClient()
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(err401("IDLE_TIMEOUT")))

    await expect(client.getBlob("/api/download")).rejects.toMatchObject({
      code: "IDLE_TIMEOUT",
    })
    await vi.waitFor(() =>
      expect(assignSpy).toHaveBeenCalledWith("/login?reason=idle_timeout"),
    )
  })

  it("boots to /login?reason=session_expired on a terminal 401", async () => {
    const client = await freshClient()
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(err401("TOKEN_REVOKED")))

    await expect(client.getBlob("/api/download")).rejects.toMatchObject({
      code: "TOKEN_REVOKED",
    })
    await vi.waitFor(() =>
      expect(assignSpy).toHaveBeenCalledWith("/login?reason=session_expired"),
    )
  })

  it("does NOT auto-redirect for terminal codes when the caller supplied its own token", async () => {
    const client = await freshClient()
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(err401("TOKEN_REVOKED")))

    await expect(client.getBlob("/api/download", "caller-token")).rejects.toMatchObject({
      code: "TOKEN_REVOKED",
    })
    await Promise.resolve()
    expect(assignSpy).not.toHaveBeenCalled()
  })
})

/**
 * A 401 with no envelope at all. FastAPI renders a plain-detail
 * `HTTPException` as `{"detail": "..."}`, and an edge layer answering before
 * the backend may send nothing readable; both resolve to UNKNOWN_ERROR here.
 * That used to boot nothing — the observed shape of a session gone stale
 * overnight: every call 401s this way while the signed-in shell stays up.
 */
describe("apiClient bare-body 401s", () => {
  function bare401(): Response {
    return new Response(JSON.stringify({ detail: "Not authenticated" }), {
      status: 401,
      headers: { "content-type": "application/json" },
    })
  }

  it("boots to /login?reason=session_expired from the session peek", async () => {
    const client = await freshClient()
    const fetchMock = vi.fn().mockResolvedValue(bare401())
    vi.stubGlobal("fetch", fetchMock)

    await expect(client.get("/api/auth/session")).rejects.toMatchObject({
      code: "UNKNOWN_ERROR",
      status: 401,
    })
    expect(fetchMock).toHaveBeenCalledTimes(1) // no refresh-retry for an unclassified 401
    await vi.waitFor(() => {
      expect(signOut).toHaveBeenCalledWith({ wipePersisted: true })
      expect(assignSpy).toHaveBeenCalledWith("/login?reason=session_expired")
    })
  })

  it("boots from any client-managed request, not only the session peek", async () => {
    const client = await freshClient()
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(bare401()))

    await expect(client.get("/api/patients")).rejects.toMatchObject({ code: "UNKNOWN_ERROR" })
    await vi.waitFor(() =>
      expect(assignSpy).toHaveBeenCalledWith("/login?reason=session_expired"),
    )
  })

  it("boots on a 401 with no body to read at all", async () => {
    const client = await freshClient()
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(null, { status: 401 })))

    await expect(client.get("/api/x")).rejects.toMatchObject({ code: "UNKNOWN_ERROR" })
    await vi.waitFor(() =>
      expect(assignSpy).toHaveBeenCalledWith("/login?reason=session_expired"),
    )
  })

  it("does NOT boot when the caller supplied its own token", async () => {
    const client = await freshClient()
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(bare401()))

    await expect(client.get("/api/x", "caller-token")).rejects.toMatchObject({
      code: "UNKNOWN_ERROR",
    })
    await Promise.resolve()
    expect(assignSpy).not.toHaveBeenCalled()
    expect(signOut).not.toHaveBeenCalled()
  })

  it("fires a single sign-out + redirect for a burst of bare 401s", async () => {
    const client = await freshClient()
    vi.stubGlobal("fetch", vi.fn().mockImplementation(async () => bare401()))

    await Promise.allSettled([
      client.get("/api/a"),
      client.get("/api/b"),
      client.get("/api/c"),
    ])
    await vi.waitFor(() => expect(assignSpy).toHaveBeenCalled())
    expect(assignSpy).toHaveBeenCalledTimes(1)
    expect(signOut).toHaveBeenCalledTimes(1)
  })

  it("boots a download the same way", async () => {
    const client = await freshClient()
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(bare401()))

    await expect(client.getBlob("/api/download")).rejects.toMatchObject({
      code: "UNKNOWN_ERROR",
    })
    await vi.waitFor(() =>
      expect(assignSpy).toHaveBeenCalledWith("/login?reason=session_expired"),
    )
  })

  it("does NOT boot a download when the caller supplied its own token", async () => {
    const client = await freshClient()
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(bare401()))

    await expect(client.getBlob("/api/download", "caller-token")).rejects.toMatchObject({
      code: "UNKNOWN_ERROR",
    })
    await Promise.resolve()
    expect(assignSpy).not.toHaveBeenCalled()
  })
})

describe("apiClient when the token cannot be fetched", () => {
  async function networkFailure() {
    const { TokenRefreshNetworkError } = await import("@/lib/auth/types")
    return new TokenRefreshNetworkError()
  }

  it("fails the request, sends nothing and keeps the session when the sign-in service cannot be reached", async () => {
    const client = await freshClient()
    getIdToken.mockRejectedValue(await networkFailure())
    const fetchMock = vi.fn()
    vi.stubGlobal("fetch", fetchMock)

    await expect(client.get("/api/x")).rejects.toMatchObject({ code: "NETWORK_ERROR" })
    expect(fetchMock).not.toHaveBeenCalled()
    expect(signOut).not.toHaveBeenCalled()
    expect(assignSpy).not.toHaveBeenCalled()
  })

  it("does the same when the refresh after a 401 cannot reach the sign-in service", async () => {
    envelope = "nested"
    const client = await freshClient()
    getIdToken.mockResolvedValueOnce("tok").mockRejectedValueOnce(await networkFailure())
    const fetchMock = vi.fn().mockResolvedValueOnce(err401("TOKEN_EXPIRED"))
    vi.stubGlobal("fetch", fetchMock)

    await expect(client.get("/api/x")).rejects.toMatchObject({ code: "NETWORK_ERROR" })
    expect(fetchMock).toHaveBeenCalledTimes(1) // the retry never went out without its token
    expect(signOut).not.toHaveBeenCalled()
    expect(assignSpy).not.toHaveBeenCalled()
  })

  it("still signs out when the sign-in itself is over", async () => {
    envelope = "nested"
    const client = await freshClient()
    // Any failure that is not a network one: the request goes out with no
    // token, as before, and the 401 it earns ends the session.
    getIdToken.mockRejectedValue(Object.assign(new Error("expired"), { code: "auth/user-token-expired" }))
    const fetchMock = vi.fn().mockResolvedValue(err401("AUTH_REQUIRED"))
    vi.stubGlobal("fetch", fetchMock)

    await expect(client.get("/api/x")).rejects.toMatchObject({ status: 401 })
    const headers = (fetchMock.mock.calls[0][1] as RequestInit).headers as Record<string, string>
    expect(headers.Authorization).toBeUndefined()
    await vi.waitFor(() =>
      expect(assignSpy).toHaveBeenCalledWith(expect.stringContaining("/login?reason=session_expired")),
    )
    expect(signOut).toHaveBeenCalledOnce()
  })
})

describe("handleTerminalAuthLogout", () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  // Safari can leave an IndexedDB delete unsettled while another tab holds
  // the database open; a sign-out stalled on it must not strand the user on
  // the page that just declared their session dead.
  it("still redirects to /login when the sign-out never settles", async () => {
    vi.useFakeTimers()
    signOut.mockReturnValue(new Promise<void>(() => {}))
    const { handleTerminalAuthLogout } = await freshClient()

    handleTerminalAuthLogout("idle_timeout")
    await vi.advanceTimersByTimeAsync(2_999)
    expect(assignSpy).not.toHaveBeenCalled()
    await vi.advanceTimersByTimeAsync(1)

    expect(assignSpy).toHaveBeenCalledWith("/login?reason=idle_timeout")
  })
})

describe("returnToParam", () => {
  /** Stand the interrupted page up in `window.location`. */
  function atPage(pathname: string, search = "", hash = "") {
    Object.defineProperty(window, "location", {
      configurable: true,
      writable: true,
      value: { assign: assignSpy, href: "http://test/", pathname, search, hash },
    })
  }

  it("carries the interrupted page, query and hash included", async () => {
    const { returnToParam } = await import("../client")
    atPage("/dashboard/calendar", "?view=week", "#slot-3")

    expect(returnToParam()).toBe(
      `&returnTo=${encodeURIComponent("/dashboard/calendar?view=week#slot-3")}`,
    )
  })

  it("returns nothing worth returning to for the root path", async () => {
    const { returnToParam } = await import("../client")
    atPage("/")

    expect(returnToParam()).toBe("")
  })

  it("refuses to point back at the login screen", async () => {
    const { returnToParam } = await import("../client")
    atPage("/login", "?reason=idle_timeout")

    // Otherwise a boot that fires while already on /login round-trips into
    // itself and the user can never leave.
    expect(returnToParam()).toBe("")
  })

  it("refuses a protocol-relative path", async () => {
    const { returnToParam } = await import("../client")
    // `startsWith("/")` alone accepts "//evil.example", which the browser
    // resolves as an absolute URL to another origin — an open redirect once
    // the login screen reads this value back off the query string.
    atPage("//evil.example/steal")

    expect(returnToParam()).toBe("")
  })

  it("survives a partial location object instead of yielding NaN", async () => {
    const { returnToParam } = await import("../client")
    Object.defineProperty(window, "location", {
      configurable: true,
      writable: true,
      value: { assign: assignSpy, href: "http://test/" },
    })

    // pathname/search/hash all absent: concatenating them raw produces NaN,
    // and calling .startsWith on that throws inside the logout path — which
    // would swallow the redirect entirely rather than degrade to a default.
    expect(returnToParam()).toBe("")
  })

  it("appends the parameter to the boot URL", async () => {
    const client = await freshClient()
    atPage("/dashboard/calendar")
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(err401("IDLE_TIMEOUT")))

    await expect(client.getBlob("/api/download")).rejects.toMatchObject({
      code: "IDLE_TIMEOUT",
    })
    await vi.waitFor(() =>
      expect(assignSpy).toHaveBeenCalledWith(
        `/login?reason=idle_timeout&returnTo=${encodeURIComponent("/dashboard/calendar")}`,
      ),
    )
  })
})

describe("apiClient error messages", () => {
  /** A route that raised `HTTPException(status, "some words")`. */
  function bareDetail(status: number, detail: string): Response {
    return new Response(JSON.stringify({ detail }), {
      status,
      headers: { "content-type": "application/json" },
    })
  }

  it("keeps the words a route wrote itself when it raised with a bare detail", async () => {
    const client = await freshClient()
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(bareDetail(503, "The clearinghouse is not answering right now.")),
    )

    await expect(client.post("/api/x", {})).rejects.toMatchObject({
      status: 503,
      message: "The clearinghouse is not answering right now.",
    })
  })

  it("carries a request-validation failure's per-field messages on details", async () => {
    const client = await freshClient()
    const detail = [
      { type: "string_too_long", loc: ["body", "label"], msg: "String should have at most 80 characters", input: "x" },
    ]
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ detail }), { status: 422, headers: { "content-type": "application/json" } }),
      ),
    )

    await expect(client.put("/api/x", {})).rejects.toMatchObject({
      status: 422,
      details: { validation: [{ loc: ["body", "label"], msg: "String should have at most 80 characters" }] },
    })
  })

  it("falls back to the status when the body says nothing", async () => {
    const client = await freshClient()
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(JSON.stringify({}), {
          status: 500,
          headers: { "content-type": "application/json" },
        }),
      ),
    )

    await expect(client.post("/api/x", {})).rejects.toMatchObject({
      message: "API request failed with status 500",
    })
  })
})

describe("file downloads", () => {
  it("reads the filename out of a quoted or bare Content-Disposition", async () => {
    const client = await freshClient()
    expect(client.filenameFromDisposition('attachment; filename="chart.pdf"')).toBe("chart.pdf")
    expect(client.filenameFromDisposition("attachment; filename=chart.pdf; size=3")).toBe(
      "chart.pdf",
    )
    expect(client.filenameFromDisposition("attachment")).toBeNull()
    expect(client.filenameFromDisposition(null)).toBeNull()
  })

  it("returns the bytes with the name the server sent", async () => {
    const client = await freshClient()
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response("%PDF-1.4", {
          status: 200,
          headers: {
            "content-type": "application/pdf",
            "content-disposition": 'attachment; filename="patient_p1_export_2026-09-26.pdf"',
          },
        }),
      ),
    )

    const file = await client.getFile("/api/patients/p1/export?format=pdf")
    expect(file.filename).toBe("patient_p1_export_2026-09-26.pdf")
    expect(await file.blob.text()).toBe("%PDF-1.4")
  })

  function refusal(status: number, body: unknown): Response {
    return new Response(JSON.stringify(body), {
      status,
      headers: { "content-type": "application/json" },
    })
  }

  it("keeps a refusal's message and carries its other fields on details", async () => {
    const client = await freshClient()
    const detail = {
      message: "The estimate is missing required information.",
      missing: ["provider.npi", "provider.tax_id"],
    }
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(refusal(422, { detail })))

    await expect(client.postFile("/api/x/issue", {})).rejects.toMatchObject({
      status: 422,
      message: "The estimate is missing required information.",
      details: { missing: ["provider.npi", "provider.tax_id"] },
    })
  })

  it("keeps the words of a bare-detail refusal", async () => {
    const client = await freshClient()
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(refusal(409, { detail: "Only a draft can be issued." })),
    )

    await expect(client.postFile("/api/x/issue", {})).rejects.toMatchObject({
      status: 409,
      message: "Only a draft can be issued.",
    })
  })
})

/**
 * A dashboard whose reads are refused for want of a second factor goes to the
 * passkey step-up page. Seen in production: a returning session passed the
 * dashboard gate on its server cookie while the browser's own token lacked the
 * passkey, so every panel answered 403 MFA_REQUIRED and the page offered no way
 * forward.
 */
describe.each(["nested", "flat"] as const)("dashboard MFA step-up (%s envelope)", (shape) => {
  function err403(code: string): Response {
    return new Response(JSON.stringify(ENVELOPES[shape](code)), {
      status: 403,
      headers: { "content-type": "application/json" },
    })
  }

  function standOn(pathname: string) {
    Object.defineProperty(window, "location", {
      configurable: true,
      writable: true,
      value: { assign: assignSpy, href: `http://test${pathname}`, pathname },
    })
  }

  it("sends a refused dashboard load to step-up once, however many panels fail", async () => {
    standOn("/dashboard")
    const client = await freshClient()
    vi.stubGlobal("fetch", vi.fn().mockImplementation(async () => err403("MFA_REQUIRED")))

    const loads = ["/api/dashboard/summary", "/api/compliance", "/api/users/me/preferences"]
    const results = await Promise.allSettled(loads.map((path) => client.get(path)))

    expect(results.every((r) => r.status === "rejected")).toBe(true)
    expect(assignSpy).toHaveBeenCalledTimes(1)
    expect(assignSpy).toHaveBeenCalledWith("/mfa-step-up")
    expect(signOut).not.toHaveBeenCalled()
  })

  it("leaves a refused passkey change to the Settings screen that explains it", async () => {
    standOn("/dashboard/settings")
    const client = await freshClient()
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(err403("MFA_REQUIRED")))

    await expect(client.post("/api/auth/passkey/register/begin", {})).rejects.toMatchObject({
      code: "MFA_REQUIRED",
    })
    expect(assignSpy).not.toHaveBeenCalled()
  })

  it("does not redirect outside the dashboard, where onboarding owns the flow", async () => {
    standOn("/onboarding/passkey")
    const client = await freshClient()
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(err403("MFA_REQUIRED")))

    await expect(client.get("/api/users/me/devices")).rejects.toMatchObject({
      code: "MFA_REQUIRED",
    })
    expect(assignSpy).not.toHaveBeenCalled()
  })

  it("does not redirect when the caller supplied its own token", async () => {
    standOn("/dashboard")
    const client = await freshClient()
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(err403("MFA_REQUIRED")))

    await expect(client.get("/api/dashboard/summary", "caller-token")).rejects.toMatchObject({
      code: "MFA_REQUIRED",
    })
    expect(assignSpy).not.toHaveBeenCalled()
  })
})

/**
 * A hold placed while a page is open: whatever request meets it sends the
 * member to the notice, once.
 */
describe("practice on hold", () => {
  function onHold(): Response {
    return new Response(
      JSON.stringify({ error: { code: "PRACTICE_ON_HOLD", message: "Paused.", details: {} } }),
      { status: 403, headers: { "content-type": "application/json" } },
    )
  }

  function standOn(pathname: string) {
    Object.defineProperty(window, "location", {
      configurable: true,
      writable: true,
      value: { assign: assignSpy, href: `http://test${pathname}`, pathname },
    })
  }

  it("sends the member to the notice once, whatever the method", async () => {
    standOn("/onboarding/profile")
    const client = await freshClient()
    vi.stubGlobal("fetch", vi.fn().mockImplementation(async () => onHold()))

    const results = await Promise.allSettled([
      client.get("/api/users/me/preferences"),
      client.post("/api/patients", {}),
    ])

    expect(results.every((r) => r.status === "rejected")).toBe(true)
    expect(assignSpy).toHaveBeenCalledTimes(1)
    expect(assignSpy).toHaveBeenCalledWith("/on-hold")
    expect(signOut).not.toHaveBeenCalled()
  })

  it("stays put on the notice itself", async () => {
    standOn("/on-hold")
    const client = await freshClient()
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(onHold()))

    await expect(client.get("/api/x")).rejects.toMatchObject({ code: "PRACTICE_ON_HOLD" })
    expect(assignSpy).not.toHaveBeenCalled()
  })

  it("does not redirect when the caller supplied its own token", async () => {
    standOn("/dashboard")
    const client = await freshClient()
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(onHold()))

    await expect(client.get("/api/x", "caller-token")).rejects.toMatchObject({
      code: "PRACTICE_ON_HOLD",
    })
    expect(assignSpy).not.toHaveBeenCalled()
  })
})
