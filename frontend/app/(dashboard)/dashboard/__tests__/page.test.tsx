// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/** Home is clinical, so a staff member lands on Settings, the first item they have. */

import { beforeEach, describe, expect, it, vi } from "vitest"

const getCachedUserStatus = vi.hoisted(() => vi.fn())
const redirect = vi.hoisted(() =>
  vi.fn((path: string) => {
    throw Object.assign(new Error(`NEXT_REDIRECT ${path}`), { digest: `NEXT_REDIRECT;${path}` })
  }),
)

vi.mock("next/navigation", () => ({ redirect }))
vi.mock("@/lib/auth/server", () => ({
  getServerSession: async () => ({ token: "t", claims: { email: "a@example.com" } }),
}))
vi.mock("@/lib/api/users.server", () => ({ getCachedUserStatus }))
vi.mock("@/lib/devMode", () => ({ IS_DEV_MODE: false }))

import DashboardPage from "../page"

describe("DashboardPage", () => {
  beforeEach(() => vi.clearAllMocks())

  it("sends a staff member to Settings", async () => {
    getCachedUserStatus.mockResolvedValue({ is_platform_admin: false, member_kind: "staff" })
    await expect(DashboardPage()).rejects.toThrow("NEXT_REDIRECT /dashboard/settings")
  })

  it("keeps a clinician on the home page", async () => {
    getCachedUserStatus.mockResolvedValue({ is_platform_admin: false, member_kind: "clinician" })
    await expect(DashboardPage()).resolves.toBeTruthy()
    expect(redirect).not.toHaveBeenCalled()
  })
})
