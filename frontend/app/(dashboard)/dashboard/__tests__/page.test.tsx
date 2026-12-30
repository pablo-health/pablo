// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/** Home is clinical, so a staff member lands on the first item they have: Billing for a biller, else Settings. */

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

  it.each([
    ["the Front desk role", ["front_desk"]],
    ["no roles in the answer", undefined],
  ])("sends a staff member with %s to Settings", async (_who, roles) => {
    getCachedUserStatus.mockResolvedValue({ is_platform_admin: false, member_kind: "staff", practice_roles: roles })
    await expect(DashboardPage()).rejects.toThrow("NEXT_REDIRECT /dashboard/settings")
  })

  it("sends a staff member who holds the biller role to Billing", async () => {
    getCachedUserStatus.mockResolvedValue({
      is_platform_admin: false,
      member_kind: "staff",
      practice_roles: ["biller", "front_desk"],
    })
    await expect(DashboardPage()).rejects.toThrow("NEXT_REDIRECT /dashboard/billing")
  })

  it("keeps a clinician who holds the biller role on the home page", async () => {
    getCachedUserStatus.mockResolvedValue({
      is_platform_admin: false,
      member_kind: "clinician",
      practice_roles: ["biller"],
    })
    await expect(DashboardPage()).resolves.toBeTruthy()
    expect(redirect).not.toHaveBeenCalled()
  })

  it("keeps a clinician on the home page", async () => {
    getCachedUserStatus.mockResolvedValue({ is_platform_admin: false, member_kind: "clinician" })
    await expect(DashboardPage()).resolves.toBeTruthy()
    expect(redirect).not.toHaveBeenCalled()
  })
})
