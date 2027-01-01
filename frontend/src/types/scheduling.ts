// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Scheduling Types
 *
 * Type definitions for appointment scheduling, matching backend API models.
 */

import type { SessionStatus } from "@/types/sessions"

/**
 * `pending` is a requested time that holds its slot until
 * `pending_expires_at`, and is not yet agreed to.
 */
export type AppointmentStatus = "pending" | "confirmed" | "cancelled" | "no_show" | "completed"

export type RecurrenceFrequency = "weekly" | "biweekly" | "monthly"

export type SessionType = "individual" | "couples" | "group"

export interface AppointmentResponse {
  id: string
  user_id: string
  patient_id: string
  title: string
  /** Patient display name, resolved server-side. Optional so cached
   * payloads from older servers still typecheck. */
  patient_name?: string | null
  start_at: string
  end_at: string
  duration_minutes: number
  status: AppointmentStatus
  session_type: string
  /** When a pending appointment stops holding its slot. Optional so cached
   * payloads from older servers still typecheck. */
  pending_expires_at?: string | null
  /** A cancelled occurrence of a series that the series carries on past. */
  skipped?: boolean
  video_link: string | null
  video_platform: string | null
  /**
   * Which video service made the room. Optional so a cached payload from
   * before providers existed still typechecks.
   */
  provider?: string | null
  /** The service's own handle for the meeting. Opens nothing by itself. */
  meeting_external_id?: string | null
  /** The visit's place-of-service code ("11" office, "02"/"10" telehealth). */
  place_of_service?: string | null
  /** The type the visit was booked as. */
  appointment_type_id?: string | null
  /** The visit's billing codes, which a claim and a superbill are built from. */
  service_code?: string | null
  modifiers?: string[] | null
  unit_count?: number | null
  /** ICD-10 codes, primary first. */
  diagnosis_codes?: string[] | null
  notes: string | null
  note_type: string
  /** Values for the note type's declared inputs. */
  note_inputs?: Record<string, string> | null
  recurrence_rule: string | null
  recurring_appointment_id: string | null
  recurrence_index: number | null
  is_exception: boolean
  google_event_id: string | null
  google_sync_status: string | null
  /**
   * Set on an appointment brought in from the clinician's own calendar: where
   * it came from (`google_calendar`, `ical:<feed>`) and that event's id. Its
   * time follows that event, so Pablo doesn't move it. Optional so cached
   * payloads from older servers still typecheck.
   */
  outside_source?: string | null
  outside_event_id?: string | null
  session_id: string | null
  /** Status of the linked session, when there is one the caller can see. */
  session_status?: SessionStatus | null
  created_at: string
  updated_at: string | null
}

/** Whether an appointment's time follows an event on another calendar. */
export function followsOutsideEvent(appointment: AppointmentResponse): boolean {
  return Boolean(appointment.outside_event_id)
}

/**
 * `google_sync_status` values the calendar acts on. The sync writes them when
 * a session Pablo pushed was changed in Google Calendar:
 * - `external_change`: moved there to a time it couldn't follow; kept here.
 * - `removed_in_google`: deleted there, so quietly cancelled here. Undoable.
 * - `missing_in_google`: deleted there with many others at once; still booked
 *   here until the therapist decides.
 */
export const GOOGLE_SYNC_STATUS = {
  externalChange: "external_change",
  removedInGoogle: "removed_in_google",
  missingInGoogle: "missing_in_google",
} as const

/** Keep (or restore) Pablo's version, or go with what Google Calendar says. */
export type GoogleChangeResolution = "keep_pablo" | "accept_google"

export interface HeldGoogleRemovals {
  count: number
}

export interface AppointmentListResponse {
  data: AppointmentResponse[]
  total: number
}

export interface CreateAppointmentRequest {
  patient_id: string
  title: string
  start_at: string
  end_at: string
  duration_minutes: number
  session_type?: string
  video_link?: string | null
  video_platform?: string | null
  /**
   * Which video service should make the room. Omit to use your own default.
   * Ignored when `video_link` is set: a link you typed is the room.
   */
  provider?: string | null
  /** Where the visit happens: "11" office, "02" or "10" telehealth. */
  place_of_service?: "11" | "02" | "10" | null
  notes?: string | null
  note_type?: string
  /** Values for the note type's declared inputs. */
  note_inputs?: Record<string, string> | null
  /**
   * The clinician has been shown the conflicting availability rules and
   * confirmed they want this booking anyway. Omitted means no: a hard rule
   * still refuses the booking.
   */
  rule_override?: boolean
}

export interface CreateRecurringAppointmentRequest {
  patient_id: string
  title: string
  start_at: string
  end_at: string
  duration_minutes: number
  session_type?: string
  video_link?: string | null
  video_platform?: string | null
  notes?: string | null
  note_type?: string
  frequency: RecurrenceFrequency
  timezone: string
  end_date?: string | null
  count?: number | null
  /**
   * The clinician has been shown the conflicting availability rules and
   * confirmed they want this booking anyway. Omitted means no: a hard rule
   * still refuses the booking.
   */
  rule_override?: boolean
}

export interface UpdateAppointmentRequest {
  title?: string
  patient_id?: string
  start_at?: string
  end_at?: string
  duration_minutes?: number
  session_type?: string
  video_link?: string | null
  video_platform?: string | null
  /**
   * Move the appointment to another video service; its old room is released.
   * Ignored when the appointment holds a link you pasted.
   */
  provider?: string | null
  /** Where the visit happens: "11" office, "02" or "10" telehealth. */
  place_of_service?: "11" | "02" | "10" | null
  /** Billing codes; an omitted field leaves the visit's code as it is. */
  service_code?: string
  modifiers?: string[]
  unit_count?: number
  diagnosis_codes?: string[]
  notes?: string | null
  note_type?: string
  /**
   * Values for the note type's declared inputs. An empty object clears them;
   * omitted leaves them as they are.
   */
  note_inputs?: Record<string, string> | null
  status?: AppointmentStatus
  /**
   * The clinician has been shown the conflicting availability rules and
   * confirmed they want this booking anyway. Omitted means no: a hard rule
   * still refuses the booking.
   */
  rule_override?: boolean
}

/**
 * Request to edit all future occurrences in a recurring series. The
 * backend's edit-series endpoint only accepts this subset of fields —
 * it does not carry start/end time, duration, or patient changes.
 */
export interface EditSeriesRequest {
  title?: string
  session_type?: string
  video_link?: string | null
  video_platform?: string | null
  notes?: string | null
  note_type?: string
}

// --- Appointment type models -------------------------------------------------

export type AppointmentAudience = "new" | "existing" | "both"
export type HorizonUnit = "business" | "days"
/** Where a service happens; the engine offers it only in blocks of that place. */
export type WhereOffered = "in_person" | "video" | "either"

export interface AppointmentTypeResponse {
  id: string
  user_id: string
  name: string
  default_fee_cents: number | null
  duration_minutes: number
  /** The service code this type bills as. `null` until the practice sets one. */
  cpt: string | null
  audience: AppointmentAudience
  /** `null` means "use the practice default", distinct from `0` (no notice). */
  min_notice_hours: number | null
  earliest_offer_business_days: number
  horizon: number
  horizon_unit: HorizonUnit
  self_bookable: boolean
  offerable: boolean
  where_offered: WhereOffered
  created_at: string | null
  updated_at: string | null
}

export interface AppointmentTypeListResponse {
  data: AppointmentTypeResponse[]
  total: number
  /** True once the practice's pre-existing types were joined by seeded ones. */
  migrated: boolean
}

export interface CreateAppointmentTypeRequest {
  name: string
  default_fee_cents?: number | null
  duration_minutes?: number
  cpt?: string | null
  audience?: AppointmentAudience
  min_notice_hours?: number | null
  earliest_offer_business_days?: number
  horizon?: number
  horizon_unit?: HorizonUnit
  self_bookable?: boolean
  offerable?: boolean
  where_offered?: WhereOffered
}

export interface UpdateAppointmentTypeRequest {
  name?: string
  default_fee_cents?: number | null
  duration_minutes?: number
  cpt?: string | null
  audience?: AppointmentAudience
  min_notice_hours?: number | null
  earliest_offer_business_days?: number
  horizon?: number
  horizon_unit?: HorizonUnit
  self_bookable?: boolean
  offerable?: boolean
  where_offered?: WhereOffered
}

/** One of a service's own times on a weekday. */
export interface WhenRange {
  start: string
  end: string
  only_this_service: boolean
  enforcement: "hard" | "soft"
}

/**
 * One weekday of a service: offered any time the clinician works, not at all,
 * or at its own times. A "none" day keeps any times its closed day hides.
 */
export interface WhenDay {
  day_of_week: number
  offered: "any" | "none" | "times"
  ranges: WhenRange[]
}

export interface ServiceWhenResponse {
  /** Seven days, Monday first. */
  days: WhenDay[]
  one_clinician: boolean
  warnings: string[]
}

/** One service across the practice: every clinician's copy of that name and length. */
export interface PracticeService {
  name: string
  duration_minutes: number
  offered_by: string[]
  type_ids: Record<string, string>
  default_fee_cents: number | null
  cpt: string | null
  audience: AppointmentAudience | null
  min_notice_hours: number | null
  earliest_offer_business_days: number | null
  horizon: number | null
  horizon_unit: HorizonUnit | null
  self_bookable: boolean | null
  offerable: boolean | null
  where_offered: WhereOffered | null
  /** The fields whose copies disagree; each is null above. */
  varies: string[]
  /** Null, with `when_varies`, when the clinicians' weeks for it differ. */
  when: WhenDay[] | null
  when_varies: boolean
}

export interface PracticeServicesResponse {
  /** The caller first, then by name. */
  clinicians: { user_id: string; name: string }[]
  data: PracticeService[]
}

// --- Scheduling policy models -------------------------------------------------

export interface SchedulingPolicyResponse {
  min_notice_hours: number
  max_horizon_days: number
  cancel_cutoff_hours: number
  reschedule_cutoff_hours: number
  pending_hold_hours: number
  self_book_existing: boolean
  self_book_new: boolean
  self_book_mode: "request" | "auto"
  new_patient_flow: "consult" | "intake"
  intake_forms_due_hours: number
}

export type UpdateSchedulingPolicyRequest = Partial<SchedulingPolicyResponse>
