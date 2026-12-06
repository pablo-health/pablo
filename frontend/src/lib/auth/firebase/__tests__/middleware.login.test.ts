// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.
// @vitest-environment node

// The login route runs the real next-firebase-auth-edge, with Google's
// endpoints answered here, so every refusal the library can produce is seen
// as the browser would see it.

import { generateKeyPairSync, sign, type KeyObject } from "node:crypto"
import { afterEach, describe, expect, it, vi } from "vitest"
import { NextRequest } from "next/server"

vi.mock("@/lib/auth-config", () => ({
  authConfig: {
    apiKey: "test-api-key",
    cookieName: "AuthToken",
    cookieSignatureKeys: ["test-cookie-signature-key-of-32-chars"],
    cookieSerializeOptions: { path: "/", httpOnly: true, secure: true, sameSite: "lax", maxAge: 3600 },
    serviceAccount: undefined,
    enableMultipleCookies: true,
  },
  loginPath: "/api/login",
  logoutPath: "/api/logout",
}))
vi.mock("@/lib/auth/forced-logout", () => ({ isForcedLogoutArrival: () => false }))
vi.mock("@/lib/auth/public-paths", () => ({ builtInPublicPaths: () => [], extraPublicPaths: () => [] }))

const PROJECT = "pablo-test"
const KID = "kid-1"
const CERT_URL = "https://www.googleapis.com/robot/v1/metadata/x509/securetoken@system.gserviceaccount.com"
const REFRESH_URL = "https://securetoken.googleapis.com/v1/token?key=test-api-key"

const rsa = () => generateKeyPairSync("rsa", { modulusLength: 2048 })
const google = rsa()
const publicPem = google.publicKey.export({ type: "spki", format: "pem" }).toString()
const strangerKey = rsa().privateKey

const b64url = (value: object) => Buffer.from(JSON.stringify(value)).toString("base64url")

async function idToken(uid: string, opts: { tenant?: string; key?: KeyObject } = {}): Promise<string> {
  const now = Math.floor(Date.now() / 1000)
  const body = `${b64url({ alg: "RS256", kid: KID, typ: "JWT" })}.${b64url({
    iss: `https://securetoken.google.com/${PROJECT}`,
    aud: PROJECT,
    sub: uid,
    user_id: uid,
    iat: now,
    exp: now + 3600,
    auth_time: now,
    firebase: { sign_in_provider: "password", ...(opts.tenant ? { tenant: opts.tenant } : {}) },
  })}`
  const signature = sign("RSA-SHA256", Buffer.from(body), opts.key ?? google.privateKey)
  return `${body}.${signature.toString("base64url")}`
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json", "cache-control": "public, max-age=3600" },
  })
}

const refreshError = (message: string) => json({ error: { code: 400, message } }, 400)

// What securetoken answers for each refresh token a test sends.
const REFRESH_ANSWERS: Record<string, () => Promise<Response>> = {
  "rt-uid-1": async () => json({ id_token: await idToken("uid-1"), refresh_token: "rt-next" }),
  "rt-uid-2": async () => json({ id_token: await idToken("uid-2"), refresh_token: "rt-next" }),
  "rt-other-tenant": async () =>
    json({ id_token: await idToken("uid-1", { tenant: "tenant-2" }), refresh_token: "rt-next" }),
  "rt-invalid": async () => refreshError("INVALID_REFRESH_TOKEN"),
  "rt-disabled": async () => refreshError("USER_DISABLED"),
  "rt-deleted": async () => refreshError("USER_NOT_FOUND"),
  "rt-offline": async () => {
    throw new TypeError("fetch failed")
  },
}

const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
  const url = input.toString()
  if (url === CERT_URL) return json({ [KID]: publicPem })
  if (url === REFRESH_URL) {
    const token = new URLSearchParams(String(init?.body)).get("refresh_token") ?? ""
    return REFRESH_ANSWERS[token]()
  }
  // Anything else (the metadata server above all) is a host this test has no route to.
  throw new TypeError(`fetch failed: ${url}`)
})

afterEach(() => {
  vi.unstubAllEnvs()
  vi.unstubAllGlobals()
  fetchMock.mockClear()
})

async function login(headers: Record<string, string>): Promise<Response> {
  vi.stubEnv("GOOGLE_CLOUD_PROJECT", PROJECT)
  vi.stubEnv("FIREBASE_AUTH_EMULATOR_HOST", "")
  vi.stubGlobal("fetch", fetchMock)
  const { default: firebaseAuthMiddleware } = await import("../middleware")
  return firebaseAuthMiddleware(
    new NextRequest("https://example.test/api/login", { method: "POST", headers }),
  )
}

async function expectPlainUnauthorized(response: Response): Promise<void> {
  expect(response.status).toBe(401)
  expect(await response.json()).toEqual({ success: false, message: "Unauthorized" })
  expect(response.headers.get("content-security-policy")).toContain("default-src 'self'")
  expect(response.headers.get("set-cookie")).toBeNull()
}

describe("the login route", () => {
  it("starts the session from the refresh token when both belong to the same user", async () => {
    const response = await login({
      Authorization: `Bearer ${await idToken("uid-1")}`,
      "X-Firebase-Refresh-Token": "rt-uid-1",
    })

    expect(response.status).toBe(200)
    expect(await response.json()).toEqual({ success: true })
    expect(response.headers.get("set-cookie")).toContain("AuthToken")
    // No service-account signing, so nothing asks the metadata server.
    expect(fetchMock.mock.calls.map(([url]) => url.toString())).not.toContainEqual(
      expect.stringContaining("metadata.google.internal"),
    )
  })

  it.each([
    ["the refresh token belongs to another user", "uid-1", "rt-uid-2"],
    ["the refresh token belongs to another tenant", "uid-1", "rt-other-tenant"],
    ["the refresh token is not valid", "uid-1", "rt-invalid"],
    ["the user is disabled", "uid-1", "rt-disabled"],
    ["the user was deleted", "uid-1", "rt-deleted"],
    ["the refresh exchange cannot reach Google", "uid-1", "rt-offline"],
  ])("answers a plain 401 when %s", async (_case, uid, refreshToken) => {
    const response = await login({
      Authorization: `Bearer ${await idToken(uid)}`,
      "X-Firebase-Refresh-Token": refreshToken,
    })
    await expectPlainUnauthorized(response)
  })

  it("answers a plain 401 when the ID token is not signed by Google", async () => {
    const response = await login({
      Authorization: `Bearer ${await idToken("uid-1", { key: strangerKey })}`,
      "X-Firebase-Refresh-Token": "rt-uid-1",
    })
    await expectPlainUnauthorized(response)
  })

  it("answers a plain 401 when the ID token is not a token at all", async () => {
    await expectPlainUnauthorized(
      await login({ Authorization: "Bearer not-a-jwt", "X-Firebase-Refresh-Token": "rt-uid-1" }),
    )
  })

  it("answers a plain 401 when no ID token is sent", async () => {
    await expectPlainUnauthorized(await login({ "X-Firebase-Refresh-Token": "rt-uid-1" }))
  })

  it.each([
    ["is missing", {}],
    ["is empty", { "X-Firebase-Refresh-Token": "" }],
  ])("answers a plain 401 without verifying anything when the refresh token %s", async (_case, refresh) => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {})
    await expectPlainUnauthorized(
      await login({ Authorization: `Bearer ${await idToken("uid-1")}`, ...refresh }),
    )
    // Refused before the library runs: no certificate fetch, no exchange.
    expect(fetchMock).not.toHaveBeenCalled()
    expect(warn).toHaveBeenCalledWith("login refused: no refresh token")
    warn.mockRestore()
  })

  it.each([
    ["securetoken refuses the user", "rt-disabled", ["login refused:", "INVALID_CREDENTIAL", expect.any(String)], "USER_DISABLED"],
    ["the library answers a coded 401", "rt-deleted", ["login refused: status", 401], "USER_NOT_FOUND"],
    ["the refresh exchange cannot reach Google", "rt-offline", ["login refused:", "unknown", "TypeError"], "fetch failed"],
  ])("logs why when %s, without the error's message", async (_case, refreshToken, expected, secret) => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {})
    await expectPlainUnauthorized(
      await login({ Authorization: `Bearer ${await idToken("uid-1")}`, "X-Firebase-Refresh-Token": refreshToken }),
    )
    expect(warn).toHaveBeenCalledWith(...expected)
    expect(JSON.stringify(warn.mock.calls)).not.toContain(secret)
    warn.mockRestore()
  })
})
