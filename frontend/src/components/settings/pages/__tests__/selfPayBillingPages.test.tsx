// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Settings > Practice identity and Billing contact take their wording from
 * useShowsClaimsWork: superbill terms only when it answers false.
 */

import { render, screen } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import { BillingContactPage } from "../BillingContactPage"
import { BillingProfilePage } from "../BillingProfilePage"

const showsClaims = vi.hoisted(() => ({ value: true as boolean | undefined }))
vi.mock("@/hooks/useShowsClaimsWork", () => ({
  useShowsClaimsWork: () => showsClaims.value,
}))

vi.mock("@/hooks/useBillingProfile", () => ({
  useBillingProfile: () => ({
    data: {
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
    },
  }),
  useUpdateBillingProfile: () => ({ mutateAsync: vi.fn(), isPending: false }),
}))
vi.mock("../../useSettingsPreferences", () => ({
  useSettingsUserStatus: () => ({
    data: { npi_number: null, taxonomy_code: null, is_practice_admin: true },
  }),
}))
vi.mock("../../SettingsSavedContext", () => ({
  useSettingsSaved: () => ({ flashSaved: vi.fn() }),
}))
vi.mock("@/hooks/usePreferences", () => ({
  usePreferences: () => ({ data: { billing_setup_state: ["self_pay"] } }),
}))
vi.mock("../../BillingProfileBanner", () => ({ BillingProfileBanner: () => null }))
vi.mock("../../RenderingProviderCard", () => ({ RenderingProviderCard: () => null }))
vi.mock("../../WaiverPolicyCard", () => ({ WaiverPolicyCard: () => null }))

function withShowsClaims(value: boolean | undefined, run: () => void) {
  showsClaims.value = value
  try {
    run()
  } finally {
    showsClaims.value = true
  }
}

describe("a practice that bills self-pay only", () => {
  it("sees its practice identity in superbill terms", () => {
    withShowsClaims(false, () => {
      render(<BillingProfilePage />)

      expect(
        screen.getByText(
          "Your practice's legal name and tax ID, as they appear on superbills and statements.",
        ),
      ).toBeInTheDocument()
      expect(screen.queryByText(/insur/i)).not.toBeInTheDocument()
    })
  })

  it("sees its billing contact in superbill terms", () => {
    withShowsClaims(false, () => {
      render(<BillingContactPage />)

      expect(
        screen.getByText("The address and phone printed on superbills and statements."),
      ).toBeInTheDocument()
      expect(screen.queryByText(/insur|enrollment/i)).not.toBeInTheDocument()
    })
  })
})

describe.each([true, undefined])("when claims work shows (%s)", (value) => {
  it("keeps the insurer wording on both pages", () => {
    withShowsClaims(value, () => {
      render(
        <>
          <BillingProfilePage />
          <BillingContactPage />
        </>,
      )

      expect(
        screen.getByText(/^The details insurers use to identify your practice\./),
      ).toBeInTheDocument()
      expect(
        screen.getByText(
          "Where insurers and your clearinghouse should contact you about enrollments and claims.",
        ),
      ).toBeInTheDocument()
    })
  })
})
