// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Inside a client's chart the sidebar is the chart's menu: back to the list,
 * the client's name and one line, and the chart's sections in four groups,
 * with the one `?tab=` names marked current. Everywhere else it is the main menu.
 */

import { beforeEach, describe, expect, it, vi } from "vitest"
import { fireEvent, render, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Sidebar } from "../Sidebar"
import { ageOn } from "../ChartMenu"
import { chartPatientId, chartSectionFor } from "@/components/patients/chartSections"

const route = vi.hoisted(() => ({ pathname: "/dashboard", search: "" }))

vi.mock("next/navigation", () => ({
  usePathname: () => route.pathname,
  useSearchParams: () => new URLSearchParams(route.search),
}))
vi.mock("@/hooks/usePeopleTerm", () => ({
  usePeopleTerm: () => ({ one: "client", many: "clients", One: "Client", Many: "Clients" }),
}))
vi.mock("../sidebarVisibility", () => ({ useNavVisibility: () => () => true }))
vi.mock("../useIsStaff", () => ({ useIsStaff: () => false, useIsStaffBiller: () => false }))
vi.mock("@/hooks/useShowsClaimsWork", () => ({ useShowsClaimsWork: () => true }))
vi.mock("../HelpNavItem", () => ({ HelpNavItem: () => null }))
vi.mock("../NavBadge", () => ({ NavBadge: () => null }))
vi.mock("../SidebarFooter", () => ({ SidebarFooter: () => null }))
vi.mock("../PabloNote", () => ({ PabloNote: () => <div data-testid="pablo-note" /> }))
vi.mock("../SidebarCard", () => ({ SidebarCard: () => <div data-testid="sidebar-card" /> }))
vi.mock("@/hooks/usePatients", () => ({
  usePatient: () => ({
    data: {
      id: "p1",
      first_name: "Dana",
      last_name: "Reyes",
      date_of_birth: "1990-01-01",
      next_session_date: "2030-03-04T15:00:00Z",
    },
  }),
}))
vi.mock("@/hooks/useNotes", () => ({ usePatientNotes: () => ({ data: { total: 4 } }) }))
vi.mock("@/hooks/usePatientDocuments", () => ({
  usePatientDocuments: () => ({ data: { total: 1 } }),
}))
vi.mock("@/hooks/useOutcomeMeasures", () => ({
  usePatientOutcomeMeasures: () => ({ data: { total: 0 } }),
}))
vi.mock("@/hooks/useDiagnoses", () => ({ usePatientDiagnoses: () => ({ data: undefined }) }))
vi.mock("@/hooks/useProblems", () => ({
  usePatientProblems: () => ({
    data: { data: [{ status: "active" }, { status: "resolved" }] },
  }),
}))
vi.mock("@/hooks/useMedications", () => ({ usePatientMedications: () => ({ data: undefined }) }))
vi.mock("@/hooks/usePayments", () => ({ usePatientCharges: () => ({ data: [] }) }))

const SECTIONS: [string, string][] = [
  ["notes", "Notes"],
  ["problems", "Problems"],
  ["diagnoses", "Diagnoses"],
  ["medications", "Medications"],
  ["history", "History"],
  ["measures", "Measures"],
  ["homework", "Homework"],
  ["intake", "Intake"],
  ["documents", "Documents"],
  ["billing", "Billing"],
]

const chartMenu = () => screen.getByRole("navigation", { name: "Chart" })
const current = () =>
  within(chartMenu())
    .getAllByRole("link")
    .filter((link) => link.getAttribute("aria-current") === "page")
    .map((link) => link.textContent)

function openChart(pathname = "/dashboard/patients/p1", search = "") {
  route.pathname = pathname
  route.search = search
  render(<Sidebar />)
}

describe("the chart menu", () => {
  beforeEach(() => {
    route.pathname = "/dashboard"
    route.search = ""
  })

  it("replaces the main menu with the way back, the client and the grouped sections", () => {
    openChart()

    expect(screen.queryByRole("navigation", { name: "Main navigation" })).toBeNull()
    const menu = within(chartMenu())
    expect(menu.getByRole("link", { name: "All clients" })).toHaveAttribute(
      "href",
      "/dashboard/patients",
    )
    expect(menu.getByText("Dana Reyes")).toBeInTheDocument()
    expect(menu.getByText(/^Age \d+ · Next /)).toBeInTheDocument()
    expect(menu.getAllByRole("heading").map((h) => h.textContent)).toEqual([
      "Notes",
      "Clinical",
      "Intake & documents",
      "Billing",
    ])
    const sections = menu
      .getAllByRole("link")
      .slice(1)
      .map((link) => link.getAttribute("href"))
    expect(sections).toEqual(SECTIONS.map(([key]) => `/dashboard/patients/p1?tab=${key}`))
  })

  it.each(SECTIONS)("marks ?tab=%s as the open section", (key, label) => {
    openChart("/dashboard/patients/p1", `tab=${key}`)
    expect(current()).toEqual([expect.stringMatching(new RegExp(`^${label}`))])
  })

  it.each(["balance", "rate", "payments", "insurance"])(
    "marks Billing for ?tab=%s, a part of Billing",
    (key) => {
      openChart("/dashboard/patients/p1", `tab=${key}`)
      expect(current()).toEqual(["Billing"])
    },
  )

  it("marks Notes for a tab it does not know", () => {
    openChart("/dashboard/patients/p1", "tab=nonsense")
    expect(current()).toEqual(["Notes4"])
  })

  it("stays the chart menu on a note page, with Notes open", () => {
    openChart("/dashboard/patients/p1/notes/n2")
    expect(current()).toEqual(["Notes4"])
  })

  it("shows the counts the sections had as tabs, and none at zero", () => {
    openChart()
    const menu = within(chartMenu())
    expect(menu.getByRole("link", { name: "Notes 4" })).toBeInTheDocument()
    expect(menu.getByRole("link", { name: "Documents 1" })).toBeInTheDocument()
    expect(menu.getByRole("link", { name: "Problems 1" })).toBeInTheDocument()
    expect(menu.getByRole("link", { name: "Measures" })).toBeInTheDocument()
    expect(menu.getByRole("link", { name: "Billing" })).toBeInTheDocument()
  })

  it("reaches every section from the keyboard, with a visible focus ring", async () => {
    openChart()
    const user = userEvent.setup()
    const links = within(chartMenu()).getAllByRole("link").slice(1)
    await user.tab() // All clients
    for (const link of links) {
      await user.tab()
      expect(link).toHaveFocus()
      expect(link.className).toContain("focus-visible:ring-2")
    }
  })

  it("is the main menu everywhere outside a chart", () => {
    for (const pathname of ["/dashboard", "/dashboard/patients", "/dashboard/calendar"]) {
      route.pathname = pathname
      const { unmount } = render(<Sidebar />)
      expect(screen.getByRole("navigation", { name: "Main navigation" })).toBeInTheDocument()
      expect(screen.queryByRole("navigation", { name: "Chart" })).toBeNull()
      unmount()
    }
  })

  it("keeps the main menu when the clinician menus are hidden", () => {
    route.pathname = "/dashboard/patients/p1"
    render(<Sidebar hideClinicianMenus />)
    expect(screen.getByRole("navigation", { name: "Main navigation" })).toBeInTheDocument()
    expect(screen.queryByRole("navigation", { name: "Chart" })).toBeNull()
  })
})

describe("the chart menu's room", () => {
  beforeEach(() => {
    route.pathname = "/dashboard"
    route.search = ""
  })

  it.each([
    ["/dashboard/patients/p1", ""],
    ["/dashboard/patients/p1", "tab=billing"],
    ["/dashboard/patients/p1/notes/n2", ""],
  ])("leaves out Pablo's tip and the sidebar card on %s?%s", (pathname, search) => {
    openChart(pathname, search)
    expect(chartMenu()).toBeInTheDocument()
    expect(screen.queryByTestId("pablo-note")).toBeNull()
    expect(screen.queryByTestId("sidebar-card")).toBeNull()
  })

  it("keeps Pablo's tip and the sidebar card on the main menu", () => {
    for (const pathname of ["/dashboard", "/dashboard/patients"]) {
      route.pathname = pathname
      const { unmount } = render(<Sidebar />)
      expect(screen.getByTestId("pablo-note")).toBeInTheDocument()
      expect(screen.getByTestId("sidebar-card")).toBeInTheDocument()
      unmount()
    }
  })
})

describe("the chart menu's scroll fade", () => {
  // jsdom lays nothing out, so the menu's scroll geometry is set by hand.
  function scrollable(nav: HTMLElement, clientHeight: number, scrollHeight: number) {
    Object.defineProperty(nav, "clientHeight", { configurable: true, value: clientHeight })
    Object.defineProperty(nav, "scrollHeight", { configurable: true, value: scrollHeight })
  }
  function scrollTo(nav: HTMLElement, top: number) {
    Object.defineProperty(nav, "scrollTop", { configurable: true, value: top })
    fireEvent.scroll(nav)
  }
  const fade = (edge: "top" | "bottom") => screen.queryByTestId(`chart-menu-fade-${edge}`)

  it("shows no fade when the whole menu fits", () => {
    openChart()
    scrollable(chartMenu(), 600, 600)
    scrollTo(chartMenu(), 0)
    expect(fade("top")).toBeNull()
    expect(fade("bottom")).toBeNull()
  })

  it("fades the bottom while more is below, the top once scrolled, and neither edge it has reached", () => {
    openChart()
    const nav = chartMenu()
    scrollable(nav, 400, 700)

    scrollTo(nav, 0)
    expect(fade("top")).toBeNull()
    expect(fade("bottom")).toBeInTheDocument()

    scrollTo(nav, 150)
    expect(fade("top")).toBeInTheDocument()
    expect(fade("bottom")).toBeInTheDocument()

    scrollTo(nav, 300)
    expect(fade("top")).toBeInTheDocument()
    expect(fade("bottom")).toBeNull()

    scrollTo(nav, 0)
    expect(fade("top")).toBeNull()
    expect(fade("bottom")).toBeInTheDocument()
  })

  it("keeps the fade out of the way of clicks and screen readers", () => {
    openChart()
    scrollable(chartMenu(), 400, 700)
    scrollTo(chartMenu(), 0)
    const bottom = fade("bottom")!
    expect(bottom).toHaveAttribute("aria-hidden", "true")
    expect(bottom.className).toContain("pointer-events-none")
  })

  it("scrolls a focused link clear of the fade, not under it", () => {
    openChart()
    scrollable(chartMenu(), 400, 700)
    scrollTo(chartMenu(), 0)
    expect(fade("bottom")!.className).toContain("h-8")
    expect(chartMenu().className).toContain("scroll-py-8")
  })
})

describe("chart routes and sections", () => {
  it("finds the client on the chart and its notes, and nowhere else", () => {
    expect(chartPatientId("/dashboard/patients/p1")).toBe("p1")
    expect(chartPatientId("/dashboard/patients/p1/notes/n2")).toBe("p1")
    expect(chartPatientId("/dashboard/patients")).toBeNull()
    expect(chartPatientId("/dashboard/sessions/s1")).toBeNull()
    expect(chartPatientId(null)).toBeNull()
  })

  it("opens Notes for a missing or unknown tab", () => {
    expect(chartSectionFor(undefined)).toBe("notes")
    expect(chartSectionFor("constructor")).toBe("notes")
    expect(chartSectionFor("payments")).toBe("billing")
  })
})

describe("ageOn", () => {
  it("counts a year only once the birthday has come", () => {
    expect(ageOn("1990-03-04", new Date(2026, 2, 3))).toBe(35)
    expect(ageOn("1990-03-04", new Date(2026, 2, 4))).toBe(36)
    expect(ageOn("not a date", new Date(2026, 2, 4))).toBeNull()
  })
})
