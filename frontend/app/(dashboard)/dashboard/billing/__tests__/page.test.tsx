// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Billing page tests
 *
 * The setup checklist is guidance, not a gate: with nothing set up it appears
 * above the Claims tab and the tracker still renders under it, and the unbilled
 * queue is untouched.
 */

import { describe, expect, it, vi } from "vitest"
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import BillingPage from "../page"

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

vi.mock("@/components/billing/UnbilledQueue", () => ({
  UnbilledQueue: () => <div data-testid="unbilled-queue" />,
}))
vi.mock("@/components/billing/BillerExport", () => ({
  BillerExport: () => <div data-testid="biller-export" />,
}))
vi.mock("@/components/billing/claims/RemittanceHolds", () => ({
  RemittanceHolds: () => <div data-testid="remittance-holds" />,
}))
vi.mock("@/components/billing/claims/ClaimsTracker", () => ({
  ClaimsTracker: () => <div data-testid="claims-tracker" />,
}))

// A practice that has set nothing up, so every checklist step is outstanding.
vi.mock("@/hooks/useBillingProfile", () => ({
  useBillingProfile: () => ({ data: { legal_name: null } }),
}))
vi.mock("@/components/settings/useSettingsPreferences", () => ({
  useSettingsUserStatus: () => ({ data: { npi_number: null, taxonomy_code: null } }),
}))
vi.mock("@/hooks/useCoverage", () => ({ usePayers: () => ({ data: { data: [], total: 0 } }) }))
vi.mock("@/hooks/useBilling", () => ({ useUnbilledQueue: () => ({ data: { items: [] } }) }))
vi.mock("@/hooks/useClaims", () => ({
  useClaims: () => ({ data: { data: [], total: 0 } }),
  // The page also mounts ClaimReminders above the tabs, for the same reason it
  // mounts RemittanceHolds there: noticing that a payer wants something should
  // not depend on picking the right tab. Empty here so it renders nothing.
  useClaimReminders: () => ({ data: { data: [], total: 0 }, isLoading: false, isError: false }),
  useCompleteClaimReminder: () => ({ mutate: vi.fn(), isPending: false }),
}))

describe("BillingPage", () => {
  it("shows the checklist above the tracker without replacing it", async () => {
    const user = userEvent.setup()
    render(<BillingPage />)

    await user.click(screen.getByTestId("billing-tab-claims"))

    expect(screen.getByTestId("claims-setup-checklist")).toBeInTheDocument()
    expect(screen.getByTestId("claims-tracker")).toBeInTheDocument()
  })

  it("leaves the unbilled queue alone", () => {
    render(<BillingPage />)

    expect(screen.getByTestId("unbilled-queue")).toBeInTheDocument()
    expect(screen.getByTestId("biller-export")).toBeInTheDocument()
  })
})

describe("a client whose bill is held", () => {
  it("is surfaced without the therapist having to pick the right tab", () => {
    // The panel renders nothing when nothing is held, so placing it above
    // the tabs costs an empty node on almost every day — and on the day it
    // matters, a client has stopped being billed and nobody has to have
    // gone looking.
    render(<BillingPage />)

    expect(screen.getByTestId("remittance-holds")).toBeInTheDocument()
    expect(screen.queryByTestId("claims-tracker")).not.toBeInTheDocument()
  })
})


describe("a practice that files no claims", () => {
  it.each([false, undefined])("sees card payments, balances and reports, and nothing about claims, when the slot answers %s", (answer) => {
    filesClaims.value = answer
    try {
      render(<BillingPage />)

      expect(screen.getByTestId("unbilled-queue")).toBeInTheDocument()
      expect(screen.getByTestId("billing-tab-balances")).toBeInTheDocument()
      expect(screen.getByTestId("billing-tab-reports")).toBeInTheDocument()
      for (const id of [
        "billing-tab-claims",
        "billing-tab-remittances",
        "remittance-holds",
        "biller-export",
      ]) {
        expect(screen.queryByTestId(id), id).not.toBeInTheDocument()
      }
      expect(screen.queryByText(/claims filed/)).not.toBeInTheDocument()
      expect(screen.getByText("Sessions that happened and haven’t been charged yet.")).toBeInTheDocument()
    } finally {
      filesClaims.value = true
    }
  })
})

describe("a practice that answered self-pay only", () => {
  it("sees no claims, remittances or biller export, and the page says what is left", () => {
    setup.state = ["self_pay"]
    try {
      render(<BillingPage />)

      expect(screen.getByTestId("unbilled-queue")).toBeInTheDocument()
      expect(screen.getByTestId("billing-tab-balances")).toBeInTheDocument()
      expect(screen.getByTestId("billing-tab-reports")).toBeInTheDocument()
      for (const id of ["billing-tab-claims", "billing-tab-remittances", "biller-export"]) {
        expect(screen.queryByTestId(id), id).not.toBeInTheDocument()
      }
      expect(
        screen.getByText("Sessions that happened and haven’t been paid yet."),
      ).toBeInTheDocument()
    } finally {
      setup.state = null
    }
  })

  it.each([[["self_pay", "own_insurance"]], [["platform"]], [null], [[]]])(
    "keeps claims work for the answer %j",
    (state) => {
      setup.state = state
      try {
        render(<BillingPage />)

        expect(screen.getByTestId("billing-tab-claims")).toBeInTheDocument()
        expect(screen.getByTestId("billing-tab-remittances")).toBeInTheDocument()
        expect(screen.getByTestId("biller-export")).toBeInTheDocument()
        expect(screen.getByText(/and the claims filed for them/)).toBeInTheDocument()
      } finally {
        setup.state = null
      }
    },
  )
})

describe("the way into billing setup", () => {
  const setupLink = () => screen.getByRole("link", { name: "Billing setup" })

  it.each([
    ["incomplete", false, true],
    ["complete", true, true],
    ["incomplete, filing no claims", false, false],
    ["complete, filing no claims", true, false],
  ])("is in the header with setup %s", (_label, complete, files) => {
    setup.complete = complete
    filesClaims.value = files
    try {
      render(<BillingPage />)

      expect(setupLink()).toHaveAttribute("href", "/dashboard/billing/setup")
    } finally {
      setup.complete = false
      filesClaims.value = true
    }
  })

  it("offers the setup card to a practice that files no claims", () => {
    filesClaims.value = false
    checklist.data = PANELS_UNANSWERED
    try {
      render(<BillingPage />)

      expect(screen.getByText("Set up how you get paid.")).toBeInTheDocument()
      expect(
        screen.getByText("A few questions about your practice and your rates."),
      ).toBeInTheDocument()
      expect(screen.getByRole("link", { name: "Set up billing" })).toHaveAttribute(
        "href",
        "/dashboard/billing/setup",
      )
    } finally {
      filesClaims.value = true
      checklist.data = undefined
    }
  })

  it("keeps the header link once setup is done and the card has gone", () => {
    setup.complete = true
    checklist.data = PANELS_UNANSWERED
    try {
      render(<BillingPage />)

      expect(screen.queryByText("Set up how you get paid.")).not.toBeInTheDocument()
      expect(setupLink()).toHaveAttribute("href", "/dashboard/billing/setup")
    } finally {
      setup.complete = false
      checklist.data = undefined
    }
  })
})
