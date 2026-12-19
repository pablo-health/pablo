// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Merging two records of one client, and the practice owner's undo.
 *
 * The older record (by created date) keeps its id: "survivor" below. The
 * other is "merged", archived afterwards with a pointer to the survivor.
 */

import { get, post } from "./client"

export type MergeSide = "survivor" | "merged"

/** The demographic fields a merge can take from either record. */
export interface MergeDemographics {
  first_name: string | null
  last_name: string | null
  preferred_name: string | null
  pronouns: string | null
  date_of_birth: string | null
  sex: string | null
  email: string | null
  phone: string | null
  address_line1: string | null
  address_line2: string | null
  city: string | null
  state: string | null
  postal_code: string | null
  emergency_contact: string | null
  created_at: string
  deleted_at: string | null
}

export type MergeField = Exclude<keyof MergeDemographics, "created_at" | "deleted_at">

export interface MergeCoverage {
  id: string
  payer_id: string | null
  member_id: string | null
  plan_name: string | null
  active: boolean
}

export interface MergeCard {
  brand: string | null
  last4: string | null
}

export interface SharedHistoryField {
  key: string
  label: string
  /** Each side's text; absent for a record the caller holds no role on. */
  survivor?: string | null
  merged?: string | null
}

export interface MergePreview {
  survivor_id: string
  merged_id: string
  survivor: MergeDemographics
  merged: MergeDemographics
  /** Which record each field comes from when nobody chooses. */
  default_sources: Record<MergeField, MergeSide>
  /** Keyed by record id. */
  coverage: Record<string, MergeCoverage[]>
  /** Keyed by record id; null when the record has no saved card, absent when the caller holds no role on it. */
  cards: Record<string, MergeCard | null>
  /** Table -> rows on the merged record that move to the survivor. */
  counts: Record<string, number>
  conflicts: {
    card: boolean
    coverage: boolean
    chart_history: SharedHistoryField[]
  }
}

export interface MergeChoices {
  fields: Partial<Record<MergeField, MergeSide>>
  card: MergeSide
  coverage: MergeSide
  chart_history: Record<string, MergeSide>
}

export interface MergeResult {
  merge_id: string
  survivor_id: string
  merged_id: string
  moved: Record<string, number>
}

export interface MergeRecord {
  merge_id: string
  survivor_id: string
  merged_id: string
  merged_by: string
  merged_at: string
  state: "done" | "undone"
  undone_at: string | null
  /** Null once undo has closed: a claim went out, the 30 days passed, or it was undone. */
  undo_until: string | null
}

export interface UndoPreview {
  merge_id: string
  /** Table -> rows added to the survivor since the merge, which stay on it. */
  added_since: Record<string, number>
  carried: Record<string, number>
  /** Survivor fields edited since the merge, which keep the edit. */
  kept_edits: string[]
}

export function fetchMergePreview(patientId: string, otherId: string): Promise<MergePreview> {
  return get(`/api/patients/${patientId}/merge-preview?other=${encodeURIComponent(otherId)}`)
}

export function mergeClients(
  patientId: string,
  otherId: string,
  choices: MergeChoices,
  confirmLastName: string,
): Promise<MergeResult> {
  return post(`/api/patients/${patientId}/merge`, {
    other_id: otherId,
    choices,
    confirm_same_person: true,
    confirm_last_name: confirmLastName,
  })
}

export function fetchMerges(patientId: string): Promise<MergeRecord[]> {
  return get(`/api/patients/${patientId}/merges`)
}

export function fetchUndoPreview(mergeId: string): Promise<UndoPreview> {
  return get(`/api/patient-merges/${mergeId}/undo-preview`)
}

export function undoMerge(mergeId: string): Promise<unknown> {
  return post(`/api/patient-merges/${mergeId}/undo`, {})
}
