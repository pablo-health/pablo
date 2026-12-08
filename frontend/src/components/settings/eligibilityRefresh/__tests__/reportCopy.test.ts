// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { describe, expect, it } from "vitest"
import type { PayerProfile, RefreshReportRow } from "@/lib/api/eligibilityRefresh"
import { actionText, payerFacts } from "../reportCopy"

function failed(error_code: string | null): RefreshReportRow {
  return {
    patient_id: "p-1",
    first_name: "Client",
    last_name: "One",
    group: "check_failed",
    also: [],
    answered_by: null,
    answered_service_type: null,
    checked_at: null,
    plan_name: null,
    plan_on_file: null,
    copay_cents: null,
    coinsurance_pct: null,
    deductible_remaining_cents: null,
    carveout_name: null,
    error_code,
    error_detail: null,
  }
}

describe("actionText for a check that did not go through", () => {
  it("says a check a stopped refresh never sent was not sent, and nothing of the payer", () => {
    const text = actionText(failed("not_sent"))
    expect(text).toBe("Not sent: the refresh stopped before this check went out.")
    expect(text).not.toMatch(/payer|again later/i)
  })

  it("says a sent check with no answer was not answered", () => {
    expect(actionText(failed("no_answer"))).toBe("The payer did not answer. Check again later.")
  })

  it("does not claim the payer was asked when the clearinghouse never confirmed the check", () => {
    expect(actionText(failed("unconfirmed"))).toBe(
      "This check may not have reached the payer. Check by phone.",
    )
  })
})

describe("payerFacts", () => {
  const profile: PayerProfile = {
    payer_id: "54771",
    answered: 13,
    service_types: { A6: { checks: 44, answered: 41 }, MH: { checks: 50, answered: 3 } },
    carveouts: [{ administrator: "Example Behavioral Health", administrator_payer_id: "BH1", count: 12 }],
    pass_checks: { primary: 50, service_type: 44, carveout: 12 },
    reject_codes: { "72": 2 },
    follow_ups: { A6: [true] },
    response_seconds: [7200],
    median_response_seconds: 7200,
  }

  it("states each fact with the counts behind it", () => {
    expect(payerFacts(profile)).toEqual([
      "Answered with service type MH in 3 of 50 checks.",
      "Answered with service type A6 in 41 of 44 checks.",
      "Named Example Behavioral Health as the mental-health administrator in 12 of 13 answers.",
      "Checks sent: 50 first, 44 follow-up, 12 to a mental-health administrator.",
      "Member ID not found: check the card. (2 checks)",
      "Half of the answers came back within 2 hours.",
    ])
  })

  it("says nothing it has no count for", () => {
    const empty = { ...profile, service_types: {}, carveouts: [], pass_checks: {}, reject_codes: {} }
    expect(payerFacts({ ...empty, median_response_seconds: null })).toEqual([])
  })
})
