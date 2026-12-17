// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { beforeEach, describe, expect, it, vi } from "vitest"
import type { ServerSession } from "@/lib/auth/types"
import { ApiError } from "@/lib/api/client"

const getServerSession = vi.hoisted(() => vi.fn<() => Promise<ServerSession | null>>())
const fetchPracticeHold = vi.hoisted(() => vi.fn())
const redirect = vi.hoisted(() =>
  vi.fn((path: string) => {
    throw new Error(`NEXT_REDIRECT ${path}`)
  }),
)

vi.mock("next/navigation", () => ({ redirect }))
vi.mock("@/lib/auth/server", () => ({ getServerSession }))
vi.mock("@/lib/api/practiceHold", () => ({ fetchPracticeHold }))
vi.mock("@/lib/devMode", () => ({ IS_DEV_MODE: false }))
vi.mock("@/components/practiceHold/PracticeHoldNotice", () => ({
  PracticeHoldNotice: () => null,
}))

import PracticeHoldPage from "../page"

describe("PracticeHoldPage", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    getServerSession.mockResolvedValue({ token: "t", claims: { email: "a@example.com" } })
  })

  it("sends a signed-out visitor to sign in", async () => {
    getServerSession.mockResolvedValue(null)
    await expect(PracticeHoldPage()).rejects.toThrow("NEXT_REDIRECT /login")
  })

  it("renders the hold's message for a held practice", async () => {
    fetchPracticeHold.mockResolvedValue({ on_hold: true, message: "Paused." })
    const page = await PracticeHoldPage()
    expect(fetchPracticeHold).toHaveBeenCalledWith("t")
    expect(redirect).not.toHaveBeenCalled()
    expect(JSON.stringify(page)).toContain("Paused.")
  })

  it("passes the hold's self-service fields to the notice", async () => {
    const verification = [{ name: "number", label: "Registry number", options: null, max_length: 20 }]
    fetchPracticeHold.mockResolvedValue({ on_hold: true, message: "Paused.", verification })
    const page = await PracticeHoldPage()
    expect(JSON.stringify(page)).toContain(JSON.stringify(verification))
  })

  it("sends a practice that is not on hold back to the dashboard", async () => {
    fetchPracticeHold.mockResolvedValue({ on_hold: false, message: null })
    await expect(PracticeHoldPage()).rejects.toThrow("NEXT_REDIRECT /dashboard")
  })

  it("sends a dead session to sign in", async () => {
    fetchPracticeHold.mockRejectedValue(new ApiError("TOKEN_EXPIRED", "expired", {}, 401))
    await expect(PracticeHoldPage()).rejects.toThrow("NEXT_REDIRECT /login?reason=session_expired")
  })

  it("lets any other failure reach the error screen rather than the dashboard", async () => {
    // The dashboard layout would send this session straight back here.
    fetchPracticeHold.mockRejectedValue(new ApiError("SERVER_ERROR", "boom", {}, 500))
    await expect(PracticeHoldPage()).rejects.toThrow("boom")
    expect(redirect).not.toHaveBeenCalled()
  })
})
