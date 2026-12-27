// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/** A staff member's sidebar has no clinical items, whatever roles they hold. */

import { beforeEach, describe, expect, it, vi } from "vitest"
import { render, screen, within } from "@testing-library/react"
import { Sidebar } from "../Sidebar"

const route = vi.hoisted(() => ({ pathname: "/dashboard" }))
const status = vi.hoisted(() => ({ data: undefined as Record<string, unknown> | undefined }))

vi.mock("next/navigation", () => ({ usePathname: () => route.pathname }))
vi.mock("@/components/settings/useSettingsPreferences", () => ({
  useSettingsUserStatus: () => status,
}))
vi.mock("@/hooks/usePeopleTerm", () => ({
  usePeopleTerm: () => ({ one: "client", many: "clients", One: "Client", Many: "Clients" }),
}))
vi.mock("../sidebarVisibility", () => ({ useNavVisibility: () => () => true }))
vi.mock("../HelpNavItem", () => ({ HelpNavItem: () => null }))
vi.mock("../NavBadge", () => ({ NavBadge: () => null }))
vi.mock("../SidebarFooter", () => ({ SidebarFooter: () => null }))
vi.mock("../PabloNote", () => ({ PabloNote: () => null }))
vi.mock("../SidebarCard", () => ({ SidebarCard: () => null }))
vi.mock("../ChartMenu", () => ({ ChartMenu: () => <nav aria-label="Chart" /> }))
vi.mock("../BillingMenu", () => ({ BillingMenu: () => <nav aria-label="Billing" /> }))

const CLINICAL = ["Clients", "Groups", "Notes to sign", "Calendar", "Inbox", "Dashboard"]

const links = () =>
  within(screen.getByRole("navigation", { name: "Main navigation" }))
    .getAllByRole("link")
    .map((link) => link.textContent)

beforeEach(() => {
  route.pathname = "/dashboard"
})

describe("the sidebar by kind and role", () => {
  it.each([
    ["owner", { member_kind: "clinician", practice_roles: [], is_practice_owner: true }],
    ["clinician", { member_kind: "clinician", practice_roles: [] }],
    ["clinician who bills", { member_kind: "clinician", practice_roles: ["biller"] }],
  ])("keeps the clinical items for the %s", (_who, me) => {
    status.data = me
    render(<Sidebar />)
    expect(links()).toEqual(expect.arrayContaining(CLINICAL))
  })

  it.each([
    ["no role", []],
    ["the Biller role", ["biller"]],
    ["the Front desk role", ["front_desk"]],
    ["several roles", ["biller", "front_desk"]],
  ])("shows a staff member with %s no clinical item", (_who, roles) => {
    status.data = { member_kind: "staff", practice_roles: roles }
    render(<Sidebar />)
    expect(links()).toEqual(["Settings"])
  })

  it("gives a staff member no chart menu inside a chart", () => {
    route.pathname = "/dashboard/patients/p1"
    status.data = { member_kind: "staff", practice_roles: [] }
    render(<Sidebar />)
    expect(screen.queryByRole("navigation", { name: "Chart" })).toBeNull()
    expect(links()).toEqual(["Settings"])
  })
})
