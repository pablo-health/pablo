// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * hardSignOut's provider split and its API sign-out. The OIDC sign-out
 * navigates to the identity provider itself, so its navigation must not be
 * replaced by one to the logout path. The cookie-session path asks the API to
 * sign the account out everywhere, with the token it held before the local
 * sign-out dropped it.
 */
import { describe, it, expect, vi, beforeEach } from "vitest"

const { provider } = vi.hoisted(() => ({
  provider: { id: "firebase", signOut: vi.fn(), getIdToken: vi.fn() },
}))

vi.mock("@/lib/auth/provider", () => ({
  getClientAuthProvider: () => provider,
}))

vi.mock("@/lib/api/client", () => ({
  buildApiUrl: (endpoint: string) => `https://api.test${endpoint}`,
}))

import { hardSignOut } from "../hardSignOut"

let assignSpy: ReturnType<typeof vi.fn>
let fetchMock: ReturnType<typeof vi.fn>

beforeEach(() => {
  let idToken: string | null = "id-token"
  provider.getIdToken.mockReset().mockImplementation(async () => idToken)
  // The local sign-out drops the token, as the SDK does.
  provider.signOut.mockReset().mockImplementation(async () => {
    idToken = null
  })
  fetchMock = vi.fn().mockResolvedValue(new Response(null, { status: 204 }))
  vi.stubGlobal("fetch", fetchMock)
  assignSpy = vi.fn()
  Object.defineProperty(window, "location", {
    configurable: true,
    writable: true,
    value: { assign: assignSpy, href: "http://test/" },
  })
})

describe("hardSignOut", () => {
  it("leaves the navigation to the OIDC provider's own sign-out", async () => {
    provider.id = "oidc"

    await hardSignOut()

    expect(provider.signOut).toHaveBeenCalledTimes(1)
    expect(assignSpy).not.toHaveBeenCalled()
  })

  it("sends the cookie-session provider through the logout path", async () => {
    provider.id = "firebase"

    await hardSignOut()

    expect(provider.signOut).toHaveBeenCalledWith({ wipePersisted: true })
    expect(assignSpy).toHaveBeenCalledWith("/api/logout")
  })

  it("signs the account out on every device with the token it held", async () => {
    provider.id = "firebase"

    await hardSignOut()

    expect(fetchMock).toHaveBeenCalledWith("https://api.test/api/auth/sign-out", {
      method: "POST",
      headers: { Authorization: "Bearer id-token" },
      keepalive: true,
    })
    expect(provider.signOut).toHaveBeenCalledWith({ wipePersisted: true })
    expect(assignSpy).toHaveBeenCalledWith("/api/logout")
  })

  it("still ends this device's session when the API cannot be reached", async () => {
    provider.id = "firebase"
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"))

    await hardSignOut()

    expect(provider.signOut).toHaveBeenCalledWith({ wipePersisted: true })
    expect(assignSpy).toHaveBeenCalledWith("/api/logout")
  })

  it("still signs this device out in time when reading the token hangs", async () => {
    provider.id = "firebase"
    provider.getIdToken.mockImplementation(() => new Promise(() => {}))
    vi.useFakeTimers()
    try {
      const done = hardSignOut()

      // Well inside the 3 s budget, the token read has given up.
      await vi.advanceTimersByTimeAsync(1000)
      expect(provider.signOut).toHaveBeenCalledWith({ wipePersisted: true })
      expect(fetchMock).not.toHaveBeenCalled()

      await vi.advanceTimersByTimeAsync(2000)
      await done
      expect(assignSpy).toHaveBeenCalledWith("/api/logout")
    } finally {
      vi.useRealTimers()
    }
  })

  it("skips the API when it already signed the account out, and carries the reason", async () => {
    provider.id = "firebase"

    await hardSignOut({ reason: "passkey_removed", signOutOtherDevices: false })

    expect(fetchMock).not.toHaveBeenCalled()
    expect(provider.signOut).toHaveBeenCalledWith({ wipePersisted: true })
    expect(assignSpy).toHaveBeenCalledWith("/api/logout?reason=passkey_removed")
  })
})
