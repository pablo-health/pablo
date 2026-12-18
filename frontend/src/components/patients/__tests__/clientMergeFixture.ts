// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import type { MergeDemographics, MergePreview } from "@/lib/api/clientMerge"

function person(overrides: Partial<MergeDemographics>): MergeDemographics {
  return {
    first_name: "Robin",
    last_name: "Ames",
    preferred_name: null,
    pronouns: null,
    date_of_birth: "1990-05-02",
    sex: null,
    email: null,
    phone: null,
    address_line1: null,
    address_line2: null,
    city: null,
    state: null,
    postal_code: null,
    emergency_contact: null,
    created_at: "2025-01-10T12:00:00Z",
    deleted_at: null,
    ...overrides,
  }
}

/** An older chart a clinician made and a newer one the client made by booking. */
export function mergePreview(overrides: Partial<MergePreview> = {}): MergePreview {
  return {
    survivor_id: "older",
    merged_id: "newer",
    survivor: person({ email: "robin.old@example.com", phone: "555-0100", city: "Albany" }),
    merged: person({
      last_name: "Ames-Lee",
      email: "robin.new@example.com",
      phone: "555-0199",
      created_at: "2026-11-01T12:00:00Z",
    }),
    default_sources: {
      first_name: "survivor",
      last_name: "survivor",
      preferred_name: "survivor",
      pronouns: "survivor",
      date_of_birth: "survivor",
      sex: "survivor",
      email: "merged",
      phone: "merged",
      address_line1: "survivor",
      address_line2: "survivor",
      city: "survivor",
      state: "survivor",
      postal_code: "survivor",
      emergency_contact: "survivor",
    },
    coverage: { older: [], newer: [] },
    cards: { older: null, newer: null },
    counts: { notes: 12, appointments: 3, claims: 1, patient_clinicians: 2 },
    conflicts: { card: false, coverage: false, chart_history: [] },
    ...overrides,
  }
}
