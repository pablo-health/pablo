// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * On every Billing page the sidebar is the Billing menu, the way a chart's is
 * the chart menu: Main menu to get out, then Billing's sections in groups, with
 * the one the path names marked current. Claims items show only to a practice
 * that files claims.
 */

import { beforeEach, describe, expect, it, vi } from "vitest"
import { render, screen, within } from "@testing-library/react"
import { Sidebar } from "../Sidebar"

const route = vi.hoisted(() => ({ pathname: "/dashboard/billing" }))
const claims = vi.hoisted(() => ({ shows: true as boolean | undefined }))
const features = vi.hoisted(() => ({ off: [] as string[] }))
// `known` is whether /me/status has answered; until it has, nobody reads as staff.
const me = vi.hoisted(() => ({ staffBiller: false, known: true }))

vi.mock("next/navigation", () => ({
  usePathname: () => route.pathname,
  useSearchParams: () => new URLSearchParams(),
}))
vi.mock("@/hooks/useShowsClaimsWork", () => ({ useShowsClaimsWork: () => claims.shows }))
vi.mock("@/lib/featureGates", () => ({
  useFeaturePredicate: () => (name: string | undefined) => !name || !features.off.includes(name),
}))
vi.mock("@/hooks/usePeopleTerm", () => ({
  usePeopleTerm: () => ({ one: "client", many: "clients", One: "Client", Many: "Clients" }),
}))
vi.mock("../sidebarVisibility", () => ({ useNavVisibility: () => () => true }))
vi.mock("../useIsStaff", () => ({
  useIsStaff: () => me.known && me.staffBiller,
  useIsStaffOnceKnown: () => (me.known ? me.staffBiller : undefined),
  useStaffNavItems: () =>
    !me.known ? undefined : me.staffBiller ? [{ name: "Billing", href: "/dashboard/billing/claims", icon: () => null }] : [],
}))
vi.mock("../HelpNavItem", () => ({ HelpNavItem: () => null }))
vi.mock("../NavBadge", () => ({ NavBadge: () => null }))
vi.mock("../SidebarFooter", () => ({ SidebarFooter: () => null }))
vi.mock("../PabloNote", () => ({ PabloNote: () => <div data-testid="pablo-note" /> }))
vi.mock("../SidebarCard", () => ({ SidebarCard: () => <div data-testid="sidebar-card" /> }))

const FULL_MENU = {
  "Get paid": ["Unbilled visits", "Claims", "Payments from payers", "Client balances"],
  Coverage: ["Eligibility"],
  Reports: ["Reports"],
  Setup: ["Billing setup", "Insurance payers", "Practice identity", "Billing contact", "Credentialing"],
}

const billingMenu = () => screen.getByRole("navigation", { name: "Billing" })
const menuShape = () =>
  Object.fromEntries(
    within(billingMenu())
      .getAllByRole("heading", { level: 2 })
      .map((heading) => [
        heading.textContent,
        within(heading.parentElement as HTMLElement)
          .getAllByRole("link")
          .map((link) => link.textContent),
      ]),
  )
const current = () =>
  within(billingMenu())
    .getAllByRole("link")
    .filter((link) => link.getAttribute("aria-current") === "page")
    .map((link) => link.textContent)

beforeEach(() => {
  route.pathname = "/dashboard/billing"
  claims.shows = true
  features.off = []
  me.staffBiller = false
  me.known = true
})

describe("the sidebar in Billing", () => {
  it.each(["/dashboard/billing", "/dashboard/billing/claims/c-1", "/dashboard/billing/setup/contact"])(
    "is the Billing menu at %s, with no main menu, tip or card",
    (pathname) => {
      route.pathname = pathname
      render(<Sidebar />)

      expect(billingMenu()).toBeInTheDocument()
      expect(screen.queryByRole("navigation", { name: "Main navigation" })).not.toBeInTheDocument()
      expect(screen.queryByTestId("sidebar-card")).not.toBeInTheDocument()
      expect(screen.queryByTestId("pablo-note")).not.toBeInTheDocument()
    },
  )

  it("is the main menu everywhere else", () => {
    route.pathname = "/dashboard/billingx"
    render(<Sidebar />)

    expect(screen.queryByRole("navigation", { name: "Billing" })).not.toBeInTheDocument()
    expect(screen.getByRole("navigation", { name: "Main navigation" })).toBeInTheDocument()
  })

  it("is not shown to an account without the clinician menus", () => {
    render(<Sidebar hideClinicianMenus />)

    expect(screen.queryByRole("navigation", { name: "Billing" })).not.toBeInTheDocument()
  })

  it("leads back to the main menu", () => {
    render(<Sidebar />)

    expect(within(billingMenu()).getByRole("link", { name: "Main menu" })).toHaveAttribute(
      "href",
      "/dashboard",
    )
  })

  it("leads a staff biller back through Settings, since home returns them to Billing", () => {
    me.staffBiller = true
    render(<Sidebar />)

    expect(within(billingMenu()).getByRole("link", { name: "Main menu" })).toHaveAttribute(
      "href",
      "/dashboard/settings",
    )
  })

  it.each([true, false])(
    "holds Main menu's place, with no link, until the member kind is known (staff: %s)",
    (staffBiller) => {
      me.staffBiller = staffBiller
      me.known = false
      const { rerender } = render(<Sidebar />)

      expect(within(billingMenu()).queryByRole("link", { name: "Main menu" })).not.toBeInTheDocument()
      const placeholder = screen.getByTestId("billing-menu-back-pending")
      expect(placeholder).toHaveTextContent("Main menu")
      expect(placeholder).toHaveClass("invisible")
      expect(placeholder.closest("a")).toBeNull()
      // It sits where the link will, first in the menu, before the Billing header.
      expect(billingMenu().firstElementChild).toBe(placeholder)

      me.known = true
      rerender(<Sidebar />)

      expect(screen.queryByTestId("billing-menu-back-pending")).not.toBeInTheDocument()
      const link = within(billingMenu()).getByRole("link", { name: "Main menu" })
      expect(link).toHaveAttribute("href", staffBiller ? "/dashboard/settings" : "/dashboard")
      expect(billingMenu().firstElementChild).toBe(link)
    },
  )
})

describe("the Billing menu's items", () => {
  it("are every section, grouped, for a practice that files claims", () => {
    render(<Sidebar />)

    expect(menuShape()).toEqual(FULL_MENU)
  })

  it.each([false, undefined])(
    "leave out claims work for a practice whose answer is %s",
    (answer) => {
      claims.shows = answer
      render(<Sidebar />)

      expect(menuShape()).toEqual({
        "Get paid": ["Unbilled visits", "Client balances"],
        Reports: ["Reports"],
        Setup: ["Billing setup", "Practice identity"],
      })
    },
  )

  it("leave out Unbilled visits for a staff member, who signs no visits of their own", () => {
    me.staffBiller = true
    route.pathname = "/dashboard/billing/claims"
    render(<Sidebar />)

    expect(menuShape()).toEqual({
      ...FULL_MENU,
      "Get paid": FULL_MENU["Get paid"].filter((label) => label !== "Unbilled visits"),
    })
  })

  it("leave out Credentialing where the deployment does not offer it", () => {
    features.off = ["credentialing"]
    render(<Sidebar />)

    expect(menuShape().Setup).toEqual(FULL_MENU.Setup.filter((label) => label !== "Credentialing"))
  })

  it("link to their own routes", () => {
    render(<Sidebar />)
    const href = (name: string) =>
      within(billingMenu()).getByRole("link", { name }).getAttribute("href")

    expect(href("Unbilled visits")).toBe("/dashboard/billing/unbilled")
    expect(href("Payments from payers")).toBe("/dashboard/billing/payments")
    expect(href("Eligibility")).toBe("/dashboard/billing/eligibility")
    expect(href("Insurance payers")).toBe("/dashboard/billing/setup/payers")
  })

  it.each([
    ["/dashboard/billing", "Unbilled visits"],
    ["/dashboard/billing/unbilled", "Unbilled visits"],
    ["/dashboard/billing/claims", "Claims"],
    ["/dashboard/billing/claims/c-1", "Claims"],
    ["/dashboard/billing/payments", "Payments from payers"],
    ["/dashboard/billing/balances", "Client balances"],
    ["/dashboard/billing/eligibility", "Eligibility"],
    ["/dashboard/billing/reports", "Reports"],
    ["/dashboard/billing/setup", "Billing setup"],
    ["/dashboard/billing/setup/identity", "Practice identity"],
    ["/dashboard/billing/setup/credentialing", "Credentialing"],
  ])("mark the item %s opens: %s", (pathname, label) => {
    route.pathname = pathname
    render(<Sidebar />)

    expect(current()).toEqual([label])
  })
})
