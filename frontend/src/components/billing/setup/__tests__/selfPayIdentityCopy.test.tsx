// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The identity and contact steps, with the real cards, for each setup answer.
 * Self-pay only (and no wish for insurance contracts) reads in superbill
 * terms; every other answer keeps the insurer wording.
 */

import { render, screen } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import type { BillingProfileResponse } from "@/types/practiceBilling"
import type { CurrentStateId } from "../routes"
import { STEP_BODIES, type StepBodyProps } from "../stepBodies"

const PROFILE: BillingProfileResponse = {
  legal_name: null,
  tax_id_last4: null,
  tax_id_type: null,
  billing_npi: null,
  address_line1: null,
  address_line2: null,
  city: null,
  state: null,
  postal_code: null,
  phone: null,
  contact_email: null,
  clearinghouse_provider_id: null,
  eligibility_auto_check: true,
  allow_courtesy_writeoffs: false,
  small_balance_cents: 500,
}

vi.mock("@/hooks/useBillingProfile", () => ({
  useBillingProfile: () => ({ data: PROFILE }),
  useUpdateBillingProfile: () => ({ mutateAsync: vi.fn(), isPending: false }),
}))
vi.mock("@/components/settings/SettingsSavedContext", () => ({
  useSettingsSaved: () => ({ flashSaved: vi.fn() }),
}))
vi.mock("@/components/settings/useSettingsPreferences", () => ({
  useSettingsUserStatus: () => ({ data: { npi_number: null, is_practice_admin: true } }),
}))
vi.mock("@/hooks/usePreferences", () => ({
  usePreferences: () => ({ data: { billing_setup_state: [] } }),
}))

function props(selected: CurrentStateId[], wantsCredentialing = false): StepBodyProps {
  return {
    selected,
    wantsCredentialing,
    wantsCardPayments: false,
    onToggle: vi.fn(),
    onToggleCredentialing: vi.fn(),
    onToggleCardPayments: vi.fn(),
    onContinue: vi.fn(),
    onBack: vi.fn(),
    onNoClients: vi.fn(),
  }
}

const Identity = STEP_BODIES.identity
const Contact = STEP_BODIES.contact

beforeEach(() => {
  vi.clearAllMocks()
})

describe("a practice that answered self-pay only", () => {
  it("is asked for its legal details in superbill terms", () => {
    render(<Identity {...props(["self_pay"])} />)

    expect(screen.getByText("Your practice’s legal details")).toBeInTheDocument()
    expect(
      screen.getByText("These appear on superbills. Your legal name also heads your statements."),
    ).toBeInTheDocument()
    expect(
      screen.getByText(
        "Your practice's legal name and tax ID, as they appear on superbills.",
      ),
    ).toBeInTheDocument()
    expect(screen.getByText(/^Your practice's NPI\. For a group/)).toBeInTheDocument()
    expect(screen.queryByText(/insur/i)).not.toBeInTheDocument()
  })

  it("is asked for its billing contact in superbill terms", () => {
    render(<Contact {...props(["self_pay"])} />)

    expect(screen.getAllByRole("heading", { name: "Billing contact" })).toHaveLength(2)
    expect(
      screen.getByText("The address and phone printed on what you give clients."),
    ).toBeInTheDocument()
    expect(
      screen.getByText("The address and phone printed on superbills and statements."),
    ).toBeInTheDocument()
    expect(screen.getByText("Use an address you check regularly.")).toBeInTheDocument()
    expect(screen.queryByText(/insur|enrollment|clearinghouse/i)).not.toBeInTheDocument()
  })
})

describe.each<[string, CurrentStateId[], boolean]>([
  ["self-pay and own insurance", ["self_pay", "own_insurance"], false],
  ["a platform", ["platform"], false],
  ["no answer yet", [], false],
  ["self-pay, wanting insurance contracts", ["self_pay"], true],
])("a practice with %s", (_label, selected, wantsCredentialing) => {
  it("keeps the insurer wording on the identity step", () => {
    render(<Identity {...props(selected, wantsCredentialing)} />)

    expect(screen.getByText("How insurers identify your practice")).toBeInTheDocument()
    expect(
      screen.getByText(/^The details insurers use to identify your practice\./),
    ).toBeInTheDocument()
    expect(screen.getByText(/^The NPI used when you bill insurance\./)).toBeInTheDocument()
  })

  it("keeps the insurer wording on the contact step", () => {
    render(<Contact {...props(selected, wantsCredentialing)} />)

    expect(screen.getByText("Where should insurers reach you?")).toBeInTheDocument()
    expect(
      screen.getByText(
        "Where insurers and your clearinghouse should contact you about enrollments and claims.",
      ),
    ).toBeInTheDocument()
    expect(screen.getByText(/this is where enrollment questions arrive/)).toBeInTheDocument()
  })
})
