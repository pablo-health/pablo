// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Home is clinical, so a staff member lands on the first item their nav shows,
 * else Settings: Billing for a biller, a deployment's own item for its role.
 */

import { beforeEach, describe, expect, it, vi } from "vitest"
import { render } from "@testing-library/react"

const getCachedUserStatus = vi.hoisted(() => vi.fn())
const redirect = vi.hoisted(() =>
  vi.fn((path: string) => {
    throw Object.assign(new Error(`NEXT_REDIRECT ${path}`), { digest: `NEXT_REDIRECT;${path}` })
  }),
)
const replace = vi.hoisted(() => vi.fn())
const client = vi.hoisted(() => ({ status: undefined as Record<string, unknown> | undefined }))
const claims = vi.hoisted(() => ({ shows: true as boolean | undefined }))
const gate = vi.hoisted(() => ({ ledger: true as boolean | undefined }))

vi.mock("next/navigation", () => ({ redirect, useRouter: () => ({ replace }) }))
vi.mock("@/lib/auth/server", () => ({
  getServerSession: async () => ({ token: "t", claims: { email: "a@example.com" } }),
}))
vi.mock("@/lib/api/users.server", () => ({ getCachedUserStatus }))
vi.mock("@/lib/devMode", () => ({ IS_DEV_MODE: false }))
vi.mock("@/components/settings/useSettingsPreferences", () => ({
  useSettingsUserStatus: () => ({ data: client.status }),
}))
vi.mock("@/hooks/useShowsClaimsWork", () => ({ useShowsClaimsWork: () => claims.shows }))
vi.mock("@/components/layout/sidebarVisibility", () => ({
  useNavVisibility: () => (item: { href: string }) => (item.href === "/dashboard/ledger" ? gate.ledger : true),
}))
// A deployment registers its own staff role's item through the merge slot.
vi.mock("@/components/layout/sidebarExtensions.extensions", () => ({
  navExtensions: {
    overrides: {},
    append: [
      { name: "Ledger", href: "/dashboard/ledger", icon: () => null, staffRoles: ["bookkeeper"], insertAfter: "/dashboard" },
    ],
  },
}))

import DashboardPage from "../page"

function asStaff(roles: string[] | undefined) {
  const status = { is_platform_admin: false, member_kind: "staff", practice_roles: roles }
  getCachedUserStatus.mockResolvedValue(status)
  client.status = status
}

async function landStaff(roles: string[] | undefined) {
  asStaff(roles)
  render(await DashboardPage())
}

describe("DashboardPage", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    claims.shows = true
    gate.ledger = true
  })

  it.each([
    ["no roles", []],
    ["no roles in the answer", undefined],
    ["only roles with no item", ["front_desk"]],
  ])("sends a staff member with %s to Settings", async (_who, roles) => {
    asStaff(roles)
    await expect(DashboardPage()).rejects.toThrow("NEXT_REDIRECT /dashboard/settings")
  })

  it("sends a staff member who holds the biller role to Billing, on Claims", async () => {
    await landStaff(["biller", "front_desk"])
    expect(replace).toHaveBeenCalledWith("/dashboard/billing/claims")
  })

  it("opens a staff biller's Billing on balances when the practice files no claims", async () => {
    claims.shows = false
    await landStaff(["biller"])
    expect(replace).toHaveBeenCalledWith("/dashboard/billing/balances")
  })

  it("sends a staff member to the item of a role the deployment registered", async () => {
    await landStaff(["bookkeeper"])
    expect(replace).toHaveBeenCalledWith("/dashboard/ledger")
  })

  it("sends a staff member with two roles to the first of their items in the nav", async () => {
    await landStaff(["biller", "bookkeeper"])
    expect(replace).toHaveBeenCalledWith("/dashboard/ledger")
  })

  it("sends a staff member whose only item is off for the practice to Settings", async () => {
    gate.ledger = false
    await landStaff(["bookkeeper"])
    expect(replace).toHaveBeenCalledWith("/dashboard/settings")
  })

  it("skips an item that is off to the next one the staff member has", async () => {
    gate.ledger = false
    await landStaff(["bookkeeper", "biller"])
    expect(replace).toHaveBeenCalledWith("/dashboard/billing/claims")
  })

  it.each([
    ["their only item", ["bookkeeper"]],
    ["their first item, not passing it for the next", ["bookkeeper", "biller"]],
  ])("waits while %s is still loading", async (_which, roles) => {
    gate.ledger = undefined
    await landStaff(roles)
    expect(replace).not.toHaveBeenCalled()
  })

  it("waits while the practice's claims answer loads for a biller", async () => {
    claims.shows = undefined
    await landStaff(["biller"])
    expect(replace).not.toHaveBeenCalled()
  })

  it.each([
    ["a clinician", []],
    ["a clinician who holds the biller role", ["biller"]],
    ["a clinician who holds a deployment's role", ["bookkeeper"]],
  ])("keeps %s on the home page", async (_who, roles) => {
    getCachedUserStatus.mockResolvedValue({ is_platform_admin: false, member_kind: "clinician", practice_roles: roles })
    await expect(DashboardPage()).resolves.toBeTruthy()
    expect(redirect).not.toHaveBeenCalled()
  })
})
