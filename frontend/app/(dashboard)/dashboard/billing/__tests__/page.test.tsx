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

const setup = vi.hoisted(() => ({ state: null as string[] | null }))
vi.mock("@/hooks/usePreferences", () => ({
  usePreferences: () => ({ data: { billing_setup_state: setup.state } }),
}))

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
vi.mock("@/components/billing/CredentialingPrompt", () => ({
  CredentialingPrompt: () => <div data-testid="credentialing-prompt" />,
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
        "credentialing-prompt",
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
