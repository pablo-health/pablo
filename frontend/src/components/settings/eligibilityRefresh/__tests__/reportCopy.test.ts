// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { describe, expect, it } from "vitest"
import type { RefreshReportRow } from "@/lib/api/eligibilityRefresh"
import { actionText } from "../reportCopy"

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
