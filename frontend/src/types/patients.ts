// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Patient API Types
 *
 * TypeScript types matching backend Patient API contracts.
 * Field names use snake_case to match backend exactly.
 */

/**
 * Patient response from API
 *
 * Represents a patient record with all metadata.
 *
 * `deleted_at` and `archived` are set only on an archived row: the archived
 * listing (`include_deleted=recent`) or a search with `include_archived`.
 */
export interface PatientResponse {
  id: string
  first_name: string
  last_name: string
  email: string | null
  phone: string | null
  status: string
  date_of_birth: string | null
  /** The active problems as one line, derived from the problem list. */
  diagnosis: string | null
  allergy_status?: AllergyStatus
  allergies?: AllergyEntry[]
  session_count: number
  last_session_date: string | null
  next_session_date: string | null
  created_at: string
  updated_at: string
  deleted_at: string | null
  archived?: boolean
  address_line1: string | null
  address_line2: string | null
  city: string | null
  state: string | null
  postal_code: string | null
  /** X12 DMG03 administrative sex code (M/F/U) — "Sex on insurance card". */
  sex: string | null
  /** What the person is called, when it is not their first name. */
  preferred_name?: string | null
  /** The pronouns the person uses, in their own words. */
  pronouns?: string | null
  /** Who to call in an emergency, as written. */
  emergency_contact?: string | null
  /** The chart has no first or no last name yet — for one added from a
   * calendar event with the name left blank. Adding the name clears it. */
  needs_name?: boolean
  /** Whether this person's superbills print their diagnosis. Off unless turned on. */
  superbill_includes_diagnosis?: boolean
  /** This person's own fee per session, in cents; `null` uses the appointment type's. */
  rate_cents?: number | null
  /** The sliding-scale arrangement, in the clinician's words. */
  sliding_scale_note?: string | null
  /** True when the client pays without insurance; null when never answered. */
  pays_without_insurance?: boolean | null
  /** Whether a plan is on file; on the detail read only, `null` or absent when unknown. */
  has_active_coverage?: boolean | null
  /** What the caller's role on this client lets them do; on the detail read only. */
  abilities?: PatientAbility[]
}

/**
 * The allergy record. "nkda" (no known drug allergies) is its own state,
 * distinct from "not_recorded"; "recorded" always has at least one entry.
 */
export type AllergyStatus = "not_recorded" | "nkda" | "recorded"

export interface AllergyEntry {
  substance: string
  reaction?: string | null
  severity?: "mild" | "moderate" | "severe" | null
  /** What has been said about it since (taken without a reaction, say); the entry stands. */
  note?: string | null
  /** The note the entry, or its note, was accepted from. */
  source_note_id?: string | null
}

export interface UpdateAllergiesRequest {
  status: AllergyStatus
  allergies: AllergyEntry[]
}

/**
 * Paginated list of patients
 */
export interface PatientListResponse {
  data: PatientResponse[]
  total: number
  page: number
  page_size: number
}

/**
 * Request payload for creating a new patient
 */
export interface CreatePatientRequest {
  first_name: string
  last_name: string
  email?: string
  phone?: string
  status?: string
  date_of_birth?: string
  address_line1?: string
  address_line2?: string
  city?: string
  state?: string
  postal_code?: string
  sex?: string
}

/**
 * Request payload for updating a patient
 *
 * All fields are optional - only provided fields will be updated.
 */
export interface UpdatePatientRequest {
  first_name?: string
  last_name?: string
  email?: string
  phone?: string
  status?: string
  date_of_birth?: string
  address_line1?: string
  address_line2?: string
  city?: string
  state?: string
  postal_code?: string
  sex?: string
  superbill_includes_diagnosis?: boolean
  /** `null` clears it, returning the person to the appointment type's fee. */
  rate_cents?: number | null
  /** `null` clears it. */
  sliding_scale_note?: string | null
  pays_without_insurance?: boolean | null
}

/**
 * Response from deleting a patient
 */
export interface DeletePatientResponse {
  message: string
}

/**
 * Query parameters for listing patients
 *
 * `include_deleted: "recent"` switches the listing to archived
 * (soft-deleted) patients, paginated. Default (omitted) lists only live
 * patients.
 */
export interface PatientListParams {
  /** Case-insensitive substring matched against both first and last name. */
  search?: string
  page?: number
  page_size?: number
  include_deleted?: "recent"
  /** With a search, match archived clients too. Ignored without one. */
  include_archived?: boolean
}

/** An action a clinician's role on a client may allow (the server's permission table). */
export type PatientAbility =
  | "edit_own_note"
  | "change_diagnosis"
  | "change_treatment_plan"
  | "view_rates"
  | "edit_rates"
  | "discharge"
  | "transfer"
  | "grant_access"
  | "code_visit"
  | "merge"
