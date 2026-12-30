// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Billing's pages: each menu item's route renders only its own panel, with no
 * tab row; Billing itself opens Unbilled visits, with the prompts that need an
 * answer at its top; a claims item's address is a 404 for a practice that does
 * not file claims; and an old `?tab=` link lands on its item.
 */

import type { ComponentType, ReactNode } from "react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { render, screen } from "@testing-library/react"
import BillingPage from "../page"
import UnbilledPage from "../unbilled/page"
import ClaimsPage from "../claims/page"
import PaymentsFromPayersPage from "../payments/page"
import BalancesPage from "../balances/page"
import EligibilityPage from "../eligibility/page"
import ReportsPage from "../reports/page"
import InsurancePayersPage from "../setup/payers/page"
import PracticeIdentityPage from "../setup/identity/page"
import BillingContactPage from "../setup/contact/page"
import CredentialingPage from "../setup/credentialing/page"

const nav = vi.hoisted(() => ({
  search: new URLSearchParams(),
  notFound: vi.fn(() => {
    throw new Error("NEXT_NOT_FOUND")
  }),
  redirect: vi.fn((href: string) => {
    throw new Error(`NEXT_REDIRECT ${href}`)
  }),
}))
vi.mock("next/navigation", () => ({
  notFound: nav.notFound,
  redirect: nav.redirect,
  useSearchParams: () => nav.search,
}))

const features = vi.hoisted(() => ({ credentialing: true as boolean | null }))
vi.mock("@/lib/featureGates", () => ({
  useSettledFeature: (name: string | undefined) => (name ? features.credentialing : true),
}))
vi.mock("@/hooks/usePeopleTerm", async () => {
  const { peopleWords, sessionWords } = await import("@/lib/peopleTerm")
  return { usePeopleTerm: () => peopleWords("clients"), useSessionWords: () => sessionWords("clients") }
})

const filesClaims = vi.hoisted(() => ({ value: true as boolean | undefined }))
vi.mock("@/components/billing/billingSlots.extensions", () => ({
  ClaimsSetupSteps: () => null,
  useFilesClaims: () => filesClaims.value,
}))

const setup = vi.hoisted(() => ({ state: null as string[] | null, complete: false }))
vi.mock("@/hooks/usePreferences", () => ({
  usePreferences: () => ({
    data: { billing_setup_state: setup.state, billing_setup_complete: setup.complete },
  }),
}))

// The setup card is real here. With no checklist loaded it renders nothing.
const checklist = vi.hoisted(() => ({ data: undefined as unknown }))
vi.mock("@/hooks/useCredentialingChecklist", () => ({
  useChecklist: () => ({ data: checklist.data }),
}))
const PANELS_UNANSWERED = {
  supervised: false,
  prescriber: false,
  claims_ready: false,
  progress: [],
  fields: [{ key: "payer_participation", answered: false }],
}

const stub = vi.hoisted(() => (testId: string) => {
  const Stub = () => <div data-testid={testId} />
  return Stub
})
// A deployment's setup gate may stand in for the work panels, never for setup.
vi.mock("@/components/billing/BillingSetupGate", () => ({
  BillingSetupGate: ({ children }: { children: ReactNode }) => (
    <div data-testid="setup-gate">{children}</div>
  ),
}))
vi.mock("@/components/billing/UnbilledQueue", () => ({ UnbilledQueue: stub("unbilled-queue") }))
vi.mock("@/components/billing/BillerExport", () => ({ BillerExport: stub("biller-export") }))
vi.mock("@/components/billing/claims/RemittanceHolds", () => ({
  RemittanceHolds: stub("remittance-holds"),
}))
vi.mock("@/components/billing/claims/ClaimReminders", () => ({
  ClaimReminders: stub("claim-reminders"),
}))
vi.mock("@/components/billing/claims/ClaimsTracker", () => ({ ClaimsTracker: stub("claims-tracker") }))
vi.mock("@/components/billing/BalancesView", () => ({ BalancesView: stub("balances-view") }))
vi.mock("@/components/billing/ReportsView", () => ({ ReportsView: stub("reports-view") }))
vi.mock("@/components/settings/pages/RefreshEligibilityPage", () => ({
  RefreshEligibilityPage: stub("eligibility-page"),
}))
vi.mock("@/components/settings/pages/InsurancePage", () => ({ InsurancePage: stub("payers-page") }))
vi.mock("@/components/settings/pages/BillingProfilePage", () => ({
  BillingProfilePage: stub("identity-page"),
}))
vi.mock("@/components/settings/pages/BillingContactPage", () => ({
  BillingContactPage: stub("contact-page"),
}))
vi.mock("@/components/settings/pages/CredentialingStartPage", () => ({
  CredentialingStartPage: stub("credentialing-page"),
}))

// A practice that has set nothing up, so every checklist step is outstanding.
vi.mock("@/hooks/useBillingProfile", () => ({
  useBillingProfile: () => ({ data: { legal_name: null } }),
}))
const CLINICIAN = { npi_number: null, taxonomy_code: null } as Record<string, unknown>
const me = vi.hoisted(() => ({ data: undefined as Record<string, unknown> | undefined, isError: false }))
vi.mock("@/components/settings/useSettingsPreferences", () => ({
  useSettingsUserStatus: () => me,
}))
vi.mock("@/hooks/useCoverage", () => ({ usePayers: () => ({ data: { data: [], total: 0 } }) }))
vi.mock("@/hooks/useClaims", () => ({ useClaims: () => ({ data: { data: [], total: 0 } }) }))
vi.mock("@/hooks/useBilling", () => ({ useUnbilledQueue: () => ({ data: { items: [] } }) }))

beforeEach(() => {
  me.data = CLINICIAN
  nav.search = new URLSearchParams()
  nav.notFound.mockClear()
  nav.redirect.mockClear()
})
afterEach(() => {
  filesClaims.value = true
  setup.state = null
  setup.complete = false
  checklist.data = undefined
  features.credentialing = true
})

const ROUTES: [string, ComponentType, string, string][] = [
  ["/unbilled", UnbilledPage, "Unbilled visits", "unbilled-queue"],
  ["/claims", ClaimsPage, "Claims", "claims-tracker"],
  ["/payments", PaymentsFromPayersPage, "Payments from payers", "payments-empty"],
  ["/balances", BalancesPage, "Client balances", "balances-view"],
  ["/eligibility", EligibilityPage, "Eligibility", "eligibility-page"],
  ["/reports", ReportsPage, "Reports", "reports-view"],
  ["/setup/payers", InsurancePayersPage, "Insurance payers", "payers-page"],
  ["/setup/identity", PracticeIdentityPage, "Practice identity", "identity-page"],
  ["/setup/contact", BillingContactPage, "Billing contact", "contact-page"],
  ["/setup/credentialing", CredentialingPage, "Credentialing", "credentialing-page"],
]
const PANEL_IDS = ROUTES.map(([, , , panel]) => panel)

describe("each Billing route", () => {
  it.each(ROUTES)("%s shows its own panel under its title, and no other", (_path, Page, title, panel) => {
    render(<Page />)

    expect(screen.getByRole("heading", { level: 1, name: title })).toBeInTheDocument()
    expect(screen.getByTestId(panel)).toBeInTheDocument()
    for (const other of PANEL_IDS.filter((id) => id !== panel)) {
      expect(screen.queryByTestId(other), other).not.toBeInTheDocument()
    }
    expect(screen.queryByRole("tablist")).not.toBeInTheDocument()
  })
})

describe("the setup gate", () => {
  const BEHIND = ["/unbilled", "/claims", "/payments", "/balances", "/reports"]

  it.each(ROUTES)("%s is behind it only if it was one of Billing's tabs", (path, Page, _title, panel) => {
    render(<Page />)

    const gate = screen.queryByTestId("setup-gate")
    if (BEHIND.includes(path)) {
      expect(gate).toContainElement(screen.getByTestId(panel))
    } else {
      expect(gate).not.toBeInTheDocument()
    }
  })
})

describe("Billing itself", () => {
  it("opens Unbilled visits, with the prompts that need an answer at its top", () => {
    render(<BillingPage />)

    expect(screen.getByRole("heading", { level: 1, name: "Unbilled visits" })).toBeInTheDocument()
    for (const id of ["remittance-holds", "claim-reminders", "unbilled-queue", "biller-export"]) {
      expect(screen.getByTestId(id), id).toBeInTheDocument()
    }
    expect(screen.queryByRole("tablist")).not.toBeInTheDocument()
    expect(screen.queryByTestId("claims-tracker")).not.toBeInTheDocument()
  })

  it.each([
    ["unbilled", "/dashboard/billing/unbilled"],
    ["balances", "/dashboard/billing/balances"],
    ["claims", "/dashboard/billing/claims"],
    ["remittances", "/dashboard/billing/payments"],
    ["reports", "/dashboard/billing/reports"],
  ])("sends an old ?tab=%s link to %s", (tab, href) => {
    nav.search = new URLSearchParams({ tab })

    expect(() => render(<BillingPage />)).toThrow(`NEXT_REDIRECT ${href}`)
  })

  it("ignores a ?tab= it never had", () => {
    nav.search = new URLSearchParams({ tab: "nonsense" })
    render(<BillingPage />)

    expect(nav.redirect).not.toHaveBeenCalled()
    expect(screen.getByTestId("unbilled-queue")).toBeInTheDocument()
  })

  it("offers the setup card to a practice that files no claims", () => {
    filesClaims.value = false
    checklist.data = PANELS_UNANSWERED
    render(<BillingPage />)

    expect(screen.getByText("Set up how you get paid.")).toBeInTheDocument()
    expect(screen.getByRole("link", { name: "Set up billing" })).toHaveAttribute(
      "href",
      "/dashboard/billing/setup",
    )
  })
})

describe("Client balances and Reports, which show amounts only for the member's own clients", () => {
  const STAFF_BILLER = { member_kind: "staff", practice_roles: ["biller"] }
  const OWN_AMOUNTS: [string, ComponentType, string][] = [
    ["/balances", BalancesPage, "balances-view"],
    ["/reports", ReportsPage, "reports-view"],
  ]

  it.each(OWN_AMOUNTS)("%s sends a staff biller to Claims", (_path, Page) => {
    me.data = STAFF_BILLER

    expect(() => render(<Page />)).toThrow("NEXT_REDIRECT /dashboard/billing/claims")
  })

  it.each(OWN_AMOUNTS)("%s sends a staff biller to Settings when the practice files no claims", (_path, Page) => {
    me.data = STAFF_BILLER
    filesClaims.value = false

    expect(() => render(<Page />)).toThrow("NEXT_REDIRECT /dashboard/settings")
  })

  it.each(OWN_AMOUNTS)("%s shows nothing until it is known who is asking", (_path, Page) => {
    me.data = undefined

    const { container } = render(<Page />)
    expect(container).toBeEmptyDOMElement()
    expect(nav.redirect).not.toHaveBeenCalled()
  })

  it.each(OWN_AMOUNTS)("%s shows a staff biller nothing while the claims answer loads", (_path, Page) => {
    me.data = STAFF_BILLER
    filesClaims.value = undefined

    const { container } = render(<Page />)
    expect(container).toBeEmptyDOMElement()
    expect(nav.redirect).not.toHaveBeenCalled()
  })

  it.each(OWN_AMOUNTS)("%s stays for a clinician who holds the biller role", (_path, Page, panel) => {
    me.data = { ...CLINICIAN, member_kind: "clinician", practice_roles: ["biller"] }
    render(<Page />)

    expect(screen.getByTestId(panel)).toBeInTheDocument()
    expect(nav.redirect).not.toHaveBeenCalled()
  })
})

describe("Claims", () => {
  it("shows the setup checklist above the tracker without replacing it", () => {
    render(<ClaimsPage />)

    expect(screen.getByTestId("claims-setup-checklist")).toBeInTheDocument()
    expect(screen.getByTestId("claims-tracker")).toBeInTheDocument()
  })
})

const CLAIMS_ONLY = ROUTES.filter(([path]) =>
  ["/claims", "/payments", "/eligibility", "/setup/payers", "/setup/contact", "/setup/credentialing"].includes(path),
)
const FOR_EVERYONE = ROUTES.filter((route) => !CLAIMS_ONLY.includes(route))

describe.each([
  ["does not file claims", () => (filesClaims.value = false)],
  ["answered self-pay only", () => (setup.state = ["self_pay"])],
])("a practice that %s", (_label, arrange) => {
  it.each(CLAIMS_ONLY)("gets a 404 at %s", (_path, Page) => {
    arrange()

    expect(() => render(<Page />)).toThrow("NEXT_NOT_FOUND")
  })

  it.each(FOR_EVERYONE)("still has %s", (_path, Page, _title, panel) => {
    arrange()
    render(<Page />)

    expect(screen.getByTestId(panel)).toBeInTheDocument()
  })

  it("sees no claims work on Unbilled visits", () => {
    arrange()
    render(<BillingPage />)

    expect(screen.getByTestId("unbilled-queue")).toBeInTheDocument()
    expect(screen.queryByTestId("biller-export")).not.toBeInTheDocument()
  })
})

describe("before the practice's answer is in", () => {
  it.each(CLAIMS_ONLY)("%s renders nothing rather than refusing", (_path, Page) => {
    filesClaims.value = undefined
    const { container } = render(<Page />)

    expect(nav.notFound).not.toHaveBeenCalled()
    expect(container).toBeEmptyDOMElement()
  })
})

describe("Credentialing", () => {
  it("is a 404 where the deployment does not offer it", () => {
    features.credentialing = false

    expect(() => render(<CredentialingPage />)).toThrow("NEXT_NOT_FOUND")
  })

  it("waits for the account's answer before refusing", () => {
    features.credentialing = null
    const { container } = render(<CredentialingPage />)

    expect(nav.notFound).not.toHaveBeenCalled()
    expect(container).toBeEmptyDOMElement()
  })
})
