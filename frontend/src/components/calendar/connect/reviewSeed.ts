// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import type { ImportProposal } from "@/lib/api/scheduling"

/** Where the review step starts for a fresh proposal. */
export interface InitialReview {
  /** Each series, checked as the API preselected it: never all-checked, never all-unchecked. */
  checked: Record<string, boolean>
  /** The chart each series starts on, or null for a new client. */
  clientFor: Record<string, string | null>
}

export function initialReview(proposal: ImportProposal): InitialReview {
  return {
    checked: Object.fromEntries(
      proposal.series.map((series) => [series.candidate_key, series.preselected]),
    ),
    // A certain match is that client, and a name-only match starts on the
    // chart it named; anything less starts as a new client until the
    // therapist picks one of the possible names.
    clientFor: Object.fromEntries(
      proposal.series.map((series) => [
        series.candidate_key,
        series.match.patient?.patient_id ?? series.match.suggested_patient_id ?? null,
      ]),
    ),
  }
}
