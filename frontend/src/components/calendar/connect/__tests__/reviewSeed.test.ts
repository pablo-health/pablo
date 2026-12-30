// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { describe, expect, it } from "vitest"
import type { ImportPatientChoice, ImportProposal, ProposedSeries } from "@/lib/api/scheduling"
import { initialReview } from "../reviewSeed"

const AVERY: ImportPatientChoice = { patient_id: "p-avery", display_name: "Avery Stone", date_of_birth: null }
const BLAKE: ImportPatientChoice = { patient_id: "p-blake", display_name: "Blake Rowe", date_of_birth: null }

function series(overrides: Partial<ProposedSeries>): ProposedSeries {
  return {
    candidate_key: "key-1",
    summary: "Weekly session",
    weekday: 0,
    local_start_time: "09:00",
    duration_minutes: 50,
    cadence: "weekly",
    occurrences_in_window: 8,
    occurrences_ahead: 4,
    first_future_start: "2026-09-07T09:00:00Z",
    last_seen: "2026-08-31T09:00:00Z",
    recurrence_rule: "RRULE:FREQ=WEEKLY",
    status: "active",
    confidence: 0.9,
    preselected: true,
    source_identifier: "series:rec-1",
    match: { patient: null, possible: [], suggested_patient_id: null },
    ...overrides,
  }
}

function proposal(...all: ProposedSeries[]): ImportProposal {
  return {
    series: all,
    left_alone: 0,
    events_read: all.length,
    partial: false,
    lookback_days: 56,
    horizon_days: 90,
    timezone: "America/New_York",
  }
}

describe("initialReview", () => {
  it("checks each series as the API preselected it", () => {
    const review = initialReview(
      proposal(series({ candidate_key: "a", preselected: true }), series({ candidate_key: "b", preselected: false })),
    )
    expect(review.checked).toEqual({ a: true, b: false })
  })

  it("starts a certain match on that client", () => {
    const review = initialReview(
      proposal(series({ candidate_key: "a", match: { patient: AVERY, possible: [], suggested_patient_id: null } })),
    )
    expect(review.clientFor).toEqual({ a: "p-avery" })
  })

  it("starts a name-only match on the chart it named", () => {
    const review = initialReview(
      proposal(
        series({ candidate_key: "a", match: { patient: null, possible: [AVERY, BLAKE], suggested_patient_id: "p-blake" } }),
      ),
    )
    expect(review.clientFor).toEqual({ a: "p-blake" })
  })

  it("prefers the certain match over a name suggestion", () => {
    const review = initialReview(
      proposal(
        series({ candidate_key: "a", match: { patient: AVERY, possible: [BLAKE], suggested_patient_id: "p-blake" } }),
      ),
    )
    expect(review.clientFor).toEqual({ a: "p-avery" })
  })

  it("starts anything less as a new client", () => {
    const review = initialReview(
      proposal(series({ candidate_key: "a", match: { patient: null, possible: [AVERY, BLAKE], suggested_patient_id: null } })),
    )
    expect(review.clientFor).toEqual({ a: null })
  })
})
