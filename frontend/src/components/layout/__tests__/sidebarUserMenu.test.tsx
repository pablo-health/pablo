// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The account menu lives in the sidebar footer, on the main menu and on a
 * client's chart, and opens upward from there.
 */

import { describe, expect, it, vi } from "vitest"
import { fireEvent, screen, within } from "@testing-library/react"
import { renderWithProviders } from "@/test/renderWithProviders"
import { Sidebar } from "../Sidebar"

const nav = vi.hoisted(() => ({ pathname: "/dashboard" }))

vi.mock("next/navigation", () => ({
  usePathname: () => nav.pathname,
  useSearchParams: () => new URLSearchParams(),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}))
vi.mock("../sidebarVisibility", () => ({ useNavVisibility: () => () => true }))
vi.mock("../useIsStaff", () => ({ useIsStaff: () => false, useIsStaffBiller: () => false }))
vi.mock("@/hooks/useShowsClaimsWork", () => ({ useShowsClaimsWork: () => true }))
vi.mock("../HelpNavItem", () => ({ HelpNavItem: () => null }))
vi.mock("../NavBadge", () => ({ NavBadge: () => null }))
vi.mock("../PabloNote", () => ({ PabloNote: () => null }))
vi.mock("../ChartMenu", () => ({ ChartMenu: () => <nav aria-label="Chart" /> }))
vi.mock("@/components/theme/ThemeMenu", () => ({ ThemeMenu: () => null }))

const user = { name: "Ann Lee", email: "ann@example.com" }

const footer = () => screen.getByTestId("sidebar-footer")

describe("account menu in the sidebar footer", () => {
  it.each([
    ["the main menu", "/dashboard"],
    ["a client's chart", "/dashboard/patients/p1"],
  ])("is in the footer on %s", (_where, pathname) => {
    nav.pathname = pathname
    renderWithProviders(<Sidebar user={user} />)

    const menuButton = within(footer()).getByRole("button", { name: "Open user menu" })
    expect(menuButton).toHaveTextContent("Ann Lee")
    // Name only on the button; the address is inside the menu.
    expect(menuButton).not.toHaveTextContent("ann@example.com")

    fireEvent.click(menuButton)
    expect(within(footer()).getByText("ann@example.com")).toBeInTheDocument()
    expect(within(footer()).getByRole("button", { name: "Sign out" })).toBeInTheDocument()
  })

  it("opens upward, since the footer is at the bottom of the screen", () => {
    nav.pathname = "/dashboard"
    renderWithProviders(<Sidebar user={user} />)
    fireEvent.click(screen.getByRole("button", { name: "Open user menu" }))

    const panel = screen.getByRole("button", { name: "Sign out" }).parentElement as HTMLElement
    expect(panel.className).toContain("bottom-full")
    expect(panel.className).not.toContain("top-full")
  })

  it("is absent when the layout passes no account", () => {
    nav.pathname = "/dashboard"
    renderWithProviders(<Sidebar />)
    expect(screen.queryByRole("button", { name: "Open user menu" })).toBeNull()
  })
})
