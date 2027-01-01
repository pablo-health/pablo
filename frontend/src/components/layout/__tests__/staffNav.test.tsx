// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * A staff member's sidebar has no clinical items, whatever roles they hold:
 * only the items naming one of their roles, then Settings. One who holds the
 * biller role has Billing, opening on Claims (or on balances when the practice
 * files no claims here), and its menu on a Billing page.
 */

import { beforeEach, describe, expect, it, vi } from "vitest"
import { render, screen, within } from "@testing-library/react"
import { Sidebar } from "../Sidebar"

const route = vi.hoisted(() => ({ pathname: "/dashboard" }))
const status = vi.hoisted(() => ({ data: undefined as Record<string, unknown> | undefined }))
const claims = vi.hoisted(() => ({ shows: true as boolean | undefined }))
const gate = vi.hoisted(() => ({ ledger: true as boolean | undefined }))

vi.mock("next/navigation", () => ({ usePathname: () => route.pathname }))
vi.mock("@/components/settings/useSettingsPreferences", () => ({
  useSettingsUserStatus: () => status,
}))
vi.mock("@/hooks/useShowsClaimsWork", () => ({ useShowsClaimsWork: () => claims.shows }))
vi.mock("@/hooks/usePeopleTerm", () => ({
  usePeopleTerm: () => ({ one: "client", many: "clients", One: "Client", Many: "Clients" }),
}))
vi.mock("../sidebarVisibility", () => ({
  useNavVisibility: () => (item: { href: string }) => (item.href === "/dashboard/ledger" ? gate.ledger : true),
}))
// A deployment registers its own staff role's item through the merge slot.
vi.mock("../sidebarExtensions.extensions", () => ({
  navExtensions: {
    overrides: {},
    append: [
      { name: "Ledger", href: "/dashboard/ledger", icon: () => null, staffRoles: ["bookkeeper"], insertAfter: "/dashboard/billing" },
    ],
  },
}))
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
  claims.shows = true
  gate.ledger = true
})

describe("the sidebar by kind and role", () => {
  it.each([
    ["owner", { member_kind: "clinician", practice_roles: [], is_practice_owner: true }],
    ["clinician", { member_kind: "clinician", practice_roles: [] }],
    ["clinician who bills", { member_kind: "clinician", practice_roles: ["biller"] }],
    ["clinician who keeps the books", { member_kind: "clinician", practice_roles: ["bookkeeper"] }],
  ])("keeps the clinical items for the %s", (_who, me) => {
    status.data = me
    render(<Sidebar />)
    expect(links()).toEqual(expect.arrayContaining(CLINICAL))
  })

  it.each([
    ["no role", [], ["Settings"]],
    ["the Front desk role", ["front_desk"], ["Settings"]],
    ["the Biller role", ["biller"], ["Billing", "Settings"]],
    ["several roles", ["biller", "front_desk"], ["Billing", "Settings"]],
    ["a role the deployment registered", ["bookkeeper"], ["Ledger", "Settings"]],
    ["two roles with items", ["bookkeeper", "biller"], ["Billing", "Ledger", "Settings"]],
  ])("shows a staff member with %s no clinical item", (_who, roles, expected) => {
    status.data = { member_kind: "staff", practice_roles: roles }
    render(<Sidebar />)
    expect(links()).toEqual(expected)
  })

  it.each([
    ["is off for the practice", false],
    ["is still loading", undefined],
  ])("leaves out a role's item while it %s", (_state, visible) => {
    gate.ledger = visible
    status.data = { member_kind: "staff", practice_roles: ["bookkeeper"] }
    render(<Sidebar />)
    expect(links()).toEqual(["Settings"])
  })

  it("opens a staff biller's Billing on Claims", () => {
    status.data = { member_kind: "staff", practice_roles: ["biller"] }
    render(<Sidebar />)
    const nav = screen.getByRole("navigation", { name: "Main navigation" })
    expect(within(nav).getByRole("link", { name: "Billing" })).toHaveAttribute("href", "/dashboard/billing/claims")
  })

  it("opens a staff biller's Billing on balances when the practice files no claims", () => {
    claims.shows = false
    status.data = { member_kind: "staff", practice_roles: ["biller"] }
    render(<Sidebar />)
    const nav = screen.getByRole("navigation", { name: "Main navigation" })
    expect(within(nav).getByRole("link", { name: "Billing" })).toHaveAttribute("href", "/dashboard/billing/balances")
  })

  it("gives a staff biller no Billing while the practice's claims answer loads", () => {
    claims.shows = undefined
    status.data = { member_kind: "staff", practice_roles: ["biller"] }
    render(<Sidebar />)
    expect(links()).toEqual(["Settings"])
  })

  it("keeps Billing on the overview for a clinician who bills", () => {
    status.data = { member_kind: "clinician", practice_roles: ["biller"] }
    render(<Sidebar />)
    const nav = screen.getByRole("navigation", { name: "Main navigation" })
    expect(within(nav).getByRole("link", { name: "Billing" })).toHaveAttribute("href", "/dashboard/billing")
  })

  it("gives a staff biller the Billing menu on a Billing page", () => {
    route.pathname = "/dashboard/billing/claims"
    status.data = { member_kind: "staff", practice_roles: ["biller"] }
    render(<Sidebar />)
    expect(screen.getByRole("navigation", { name: "Billing" })).toBeInTheDocument()
    expect(screen.queryByRole("navigation", { name: "Main navigation" })).toBeNull()
  })

  it("gives a staff member without the biller role no Billing menu on a Billing page", () => {
    route.pathname = "/dashboard/billing/claims"
    status.data = { member_kind: "staff", practice_roles: ["front_desk"] }
    render(<Sidebar />)
    expect(screen.queryByRole("navigation", { name: "Billing" })).toBeNull()
    expect(links()).toEqual(["Settings"])
  })

  it("shows Billing to no one when the clinician menus are hidden", () => {
    status.data = { member_kind: "staff", practice_roles: ["biller"] }
    render(<Sidebar hideClinicianMenus />)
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
