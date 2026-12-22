// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * User API Functions
 *
 * API functions for user-related endpoints, including BAA (Business Associate Agreement).
 */

import type { AcceptBAARequest, BAAStatusResponse } from "@/types/baa"
import type { ThemeId } from "@/lib/theme"
import type { PeopleTerm } from "@/lib/peopleTerm"
import { get, patch, post } from "./client"
import type {
  UpdateUserRequestExtensions,
  UserStatusExtensions,
} from "./users-extensions"

// Surface any extra user-API types / functions a downstream build registers in
// the extension slot, so consumers keep importing from `@/lib/api/users`.
export * from "./users-extensions"

export type ProviderType = "therapist" | "prescriber" | "both"

export interface UserProfile {
  id: string
  email: string
  name: string
  status: string
  mfa_enrolled_at: string | null
  is_platform_admin: boolean
  baa_accepted_at: string | null
  provider_type: ProviderType | null
  phone: string | null
}

export interface UserStatusBase {
  status: string
  /**
   * When the account first enrolled a second factor. This records enrollment
   * history; use `session_mfa_satisfied` for the current token's MFA state.
   */
  mfa_enrolled_at: string | null
  /**
   * Whether the current session token carries a verified second factor.
   */
  session_mfa_satisfied: boolean
  /**
   * Whether stored credentials contain a passkey available for step-up.
   */
  has_passkey: boolean
  is_platform_admin: boolean
  name: string
  email: string
  /** Credentials as the clinician profile displays them, e.g. "PhD, LMFT". */
  credentials?: string | null
  /** Version of the security & privacy guide the user last acknowledged. */
  security_guide_version: string | null
  security_guide_acknowledged_at: string | null
  /**
   * Practice id for the current user, when multi-tenancy is enabled.
   * Undefined in single-tenant deployments.
   */
  practice_id?: string
  /**
   * The practice's own name and phone, as the professional-info step
   * recorded them. Both are undefined when no practice resolves for the
   * user; the phone is null when the step left it blank.
   */
  practice_name?: string
  /**
   * Whether this user owns the practice, and so may rename it or sign its
   * BAA again. Undefined when no practice resolves for the user.
   */
  is_practice_owner?: boolean
  /**
   * Whether this user may change practice-wide settings: the owner, or a
   * clinician the owner made a practice admin. Undefined when no practice
   * resolves for the user.
   */
  is_practice_admin?: boolean
  /**
   * Whether this user may read who acted on a client's record: the account
   * the practice recorded as its owner. Undefined when no practice resolves.
   */
  can_view_record_activity?: boolean
  /** Staff members never see clients clinically. Undefined when no practice resolves. */
  member_kind?: 'clinician' | 'staff'
  /** The per-practice roles this user holds, such as `biller`. Undefined when no practice resolves. */
  practice_roles?: string[]
  practice_phone?: string | null
  /**
   * The practice's address, one free-text line as it was typed rather than
   * split into street/city/state. Undefined when no practice resolves for
   * the user; null when the step left it blank.
   */
  practice_address?: string | null
  /**
   * "therapist" | "prescriber" | "both". `null` means the user has not
   * picked a provider type yet; downstream onboarding flows treat this
   * as the "needs onboarding" signal.
   */
  provider_type: ProviderType | null
  /**
   * Set when the user explicitly completes the profile-basics onboarding step.
   * Null for users who have never gone through the step (e.g. Google auth users
   * whose name was pre-filled). The wizard gates on this rather than name
   * presence so every user sees the step and can set title/credentials/phone.
   */
  profile_basics_completed_at: string | null
  /**
   * "in_progress" | "completed" | null. Set by the client via
   * `updateUserProfile` as onboarding steps finish; onboarding surfaces
   * can key an optional step's gate off this rather than adding a
   * dedicated backend field per step.
   */
  onboarding_state: string | null
  /**
   * The onboarding answer to "are you importing from another records
   * system?" — "simplepractice", "other" or "none" — and when it was asked.
   * A Skip leaves the source null and stamps the time, so the step is asked
   * once.
   */
  import_source?: ImportSource | null
  import_prompted_at?: string | null
  /** The clinician's own (type 1) NPI, from their clinician profile. */
  npi_number: string | null
  /** NUCC taxonomy code for the clinician, the specialty a claim's rendering-provider loop carries. */
  taxonomy_code: string | null
  /**
   * Whether this clinician's screens say "clients" or "patients", already
   * resolved by the server. Read it through `usePeopleTerm()`.
   */
  people_term?: PeopleTerm
  /**
   * Whether a session another calendar puts on the diary books on its own
   * when its title is one client's full name: the clinician's choice, or the
   * server's default when there is none.
   */
  books_sessions_named_in_title?: boolean
  /**
   * Whether this practice takes card payments. The chart asks for a card or a
   * charge amount only when this is true, so a practice that takes no cards
   * never sends those reads at all.
   */
  card_payments_configured?: boolean
}

/**
 * The user-status shape. A downstream build may widen it with extra fields via
 * `UserStatusExtensions` in the extension slot; here that is `unknown`, so this
 * is exactly `UserStatusBase`.
 */
export type UserStatus = UserStatusBase & UserStatusExtensions

export interface UpdateUserRequestBase {
  name?: string
  title?: string
  credentials?: string
  provider_type?: ProviderType
  /** Optional contact number. May be used for account recovery or support. */
  phone?: string
  /** Set to true when the user explicitly submits the profile-basics step. */
  profile_basics_completed?: boolean
  /**
   * Mirrors the backend's ``OnboardingState`` literal. "later" is a real,
   * persisted state — the deferral path writes it and the dashboard reads it —
   * so omitting it here made the type narrower than the endpoint it describes.
   */
  onboarding_state?: "in_progress" | "later" | "completed"
  /** The onboarding import answer; setting it also records the time asked. */
  import_source?: ImportSource
  /** Set alone to record a Skip: asked, nothing named. */
  import_prompted?: boolean
}

/** Where a practice said its records are coming from. */
export type ImportSource = "simplepractice" | "other" | "none"

export type UpdateUserRequest = UpdateUserRequestBase & UpdateUserRequestExtensions

/**
 * Get the current user's status without requiring MFA.
 *
 * Used by the dashboard layout to check if the user needs MFA enrollment
 * or is disabled, before MFA is fully set up.
 *
 * @param token - Optional auth token for server-side calls
 * @returns User status with MFA enrollment info
 */
export async function getUserStatus(
  token?: string
): Promise<UserStatus> {
  return get<UserStatus>("/api/users/me/status", token)
}

/**
 * Get the current user's profile (requires MFA)
 *
 * @param token - Optional auth token for server-side calls
 * @returns User profile with status and MFA enrollment info
 */
export async function getUserProfile(
  token?: string
): Promise<UserProfile> {
  return get<UserProfile>("/api/users/me", token)
}

/**
 * Partial update of the current user's profile. `name` and `provider_type`
 * persist on the user; `title` and `credentials` on the clinician's profile
 * in their practice. An omitted field keeps its stored value.
 */
export async function updateUserProfile(
  data: UpdateUserRequest,
  token?: string
): Promise<UserProfile> {
  return patch<UserProfile>("/api/users/me", data, token)
}

/**
 * The clinician's professional identifiers, as a claim's rendering-provider
 * loop carries them. Partial: an omitted field keeps its stored value.
 */
export interface ProfessionalInfoUpdate {
  /** The clinician's own (type 1) NPI: ten digits. */
  npi_number?: string
  /** NUCC taxonomy code, at most ten characters. */
  taxonomy_code?: string
  /** Licence number as the issuing board wrote it. */
  license_number?: string
  /** Two-letter state or territory that issued the licence. */
  license_state?: string
  /** The practice's display name. Only the practice owner may change it. */
  practice_name?: string
}

export async function updateProfessionalInfo(
  data: ProfessionalInfoUpdate,
  token?: string
): Promise<ProfessionalInfoUpdate> {
  return patch<ProfessionalInfoUpdate>("/api/users/me/professional-info", data, token)
}

/**
 * Get the current user's BAA acceptance status
 *
 * @param token - Optional auth token for server-side calls
 * @returns BAA status including acceptance state and version info
 *
 * @example
 * const status = await getBAAStatus()
 * if (!status.accepted) {
 *   // Redirect to BAA acceptance page
 * }
 */
export async function getBAAStatus(
  token?: string
): Promise<BAAStatusResponse> {
  return get<BAAStatusResponse>("/api/users/me/baa-status", token)
}

/**
 * Get the BAA text (markdown format)
 *
 * @param version - Optional specific version (e.g., "2024-01-01"). If not provided, returns current version.
 * @param token - Optional auth token for server-side calls
 * @returns BAA text in markdown format
 *
 * @example
 * const baaText = await getBAAText()
 * // Returns markdown text of current BAA version
 *
 * const oldVersion = await getBAAText("2024-01-01")
 * // Returns markdown text of specific version
 */
export async function getBAAText(
  version?: string,
  token?: string
): Promise<string> {
  const endpoint = version ? `/api/users/baa/${version}` : "/api/users/baa"
  return get<string>(endpoint, token)
}

/**
 * Accept the Business Associate Agreement
 *
 * Submits the user's acceptance with their professional credentials.
 * Upon successful acceptance, the backend records:
 * - Acceptance timestamp
 * - BAA version accepted
 * - Professional credentials (legal name, license info, practice info)
 * - Full BAA text for audit trail
 *
 * @param data - Acceptance request with professional information
 * @param token - Optional auth token for server-side calls
 * @returns Updated BAA status
 * @throws ApiError if acceptance fails (e.g., validation error, version not found)
 *
 * @example
 * const result = await acceptBAA({
 *   legal_name: "Dr. Jane Smith",
 *   license_number: "PSY12345",
 *   license_state: "CA",
 *   practice_name: "Smith Therapy Services",
 *   business_address: "123 Main St, San Francisco, CA 94101",
 *   version: "2024-01-01",
 *   accepted: true
 * })
 *
 * if (result.accepted) {
 *   // Redirect to dashboard
 * }
 */
export async function acceptBAA(
  data: AcceptBAARequest,
  token?: string
): Promise<BAAStatusResponse> {
  return post<BAAStatusResponse>("/api/users/me/accept-baa", data, token)
}

/**
 * Sign the current BAA again, as the practice owner, outside onboarding —
 * typically after renaming the practice, so the agreement names it as it is
 * called now. Requires a session that has passed the second factor.
 */
export async function resignBAA(version: string, token?: string): Promise<BAAStatusResponse> {
  return post<BAAStatusResponse>(
    "/api/users/me/practice/baa/resign",
    { version, accepted: true },
    token,
  )
}

export interface UserPreferences {
  /**
   * The video service a session uses when the appointment does not say. Null
   * until there is one: connecting Google Calendar makes it Google Meet.
   */
  default_video_platform: string | null
  /**
   * Your own permanent video room, for a service that gives you one rather
   * than a meeting per appointment. Null until you paste it in settings.
   */
  telehealth_room_url?: string | null
  /** Your own Zoom room, pasted once in settings. Null until you do. */
  zoom_room_url?: string | null
  /**
   * Where your last booking from the appointment form happened, as its
   * place-of-service code: "11" office, "02" or "10" telehealth. A new
   * appointment starts there. Optional so an older server's answer still
   * typechecks.
   */
  last_place_of_service?: "11" | "02" | "10" | null
  default_session_type: string
  default_duration_minutes: number
  auto_transcribe: boolean
  quality_preset: string
  therapist_display_name: string | null
  calendar_default_view: string
  timezone: string
  theme: ThemeId
  calendar_density: "gentle" | "balanced" | "compact"
  /** Set once the first-visit calendar setup wizard has been finished or
   * waved away. Optional because a response from before the flag existed
   * simply lacks it, which reads as "not yet". */
  calendar_setup_complete?: boolean
  /** The same, for billing setup. Set on finish AND on "finish later": a
   * first-visit surface she cannot leave is a trap, not a wizard. */
  billing_setup_complete?: boolean
  /** SUPERSEDED by `billing_setup_state`. Read only to seed the checklist for
   * a clinician who answered the old single-select question, so she resumes
   * rather than meeting an empty one. */
  billing_setup_route?: BillingSetupRoute | null
  /** Everything true of how she is paid today. `null` means she has not
   * answered; `[]` is her real answer of "not seeing clients yet" and must
   * never read back as unanswered. */
  billing_setup_state?: BillingSetupState[] | null
  /** Whether she asked for help getting in-network under her own contracts.
   * Its own field because it is about what she WANTS and changes on its own
   * schedule — folding a wish into a description of today is what made the
   * single answer unable to describe a platform clinician. */
  billing_setup_wants_credentialing?: boolean
  /** Whether she wants clients to be able to pay by card. Nullable on
   * purpose: `null` is "has not said", and the wizard defaults it on for a
   * practice whose clients already pay it directly. A plain `false` would be
   * indistinguishable from having declined, so unticking would not survive. */
  billing_setup_wants_card_payments?: boolean | null
  /** Where she had got to, as the step's id rather than its position — an
   * index would point at the wrong screen once a step is inserted ahead of
   * it. An unknown id falls back to the start of her branch. */
  billing_setup_step?: string | null
  /** After replying to a client, what happens to their earlier unanswered
   * messages: ask each time, mark them handled too, or leave them open.
   * Optional because a response from before the field existed lacks it,
   * which reads as "ask". */
  inbox_reply_earlier_messages?: "ask" | "always" | "never"
  /** The clinician's own "clients"/"patients" choice; null leaves it to the
   * license and the practice default. Set it through `useSetPeopleTerm()`. */
  people_term?: PeopleTerm | null
  /** Whether a followed session whose title is one client's full name books
   * on its own; null leaves it to the server's default, which user status
   * reports as `books_sessions_named_in_title`. */
  book_sessions_named_in_title?: boolean | null
}

/** SUPERSEDED by {@link BillingSetupState}. It asked one question and got two
 * answers back — "platform_to_own" and "wants_panels" each describe where she
 * is AND where she wants to go — so a therapist on a platform who also took
 * cash clients could not describe herself at all. */
export type BillingSetupRoute =
  | "private_pay"
  | "already_paneled"
  | "wants_panels"
  | "platform_to_own"

/** What is true of how she is paid today. Several hold at once, and none of
 * them says anything about what she wants next. */
export type BillingSetupState = "self_pay" | "platform" | "own_insurance"

/**
 * One row of the caller's own audit trail.
 *
 * PHI-free by construction on the server side — ids, never names. Nothing
 * here should be resolved to a patient or session name for display: doing
 * so would change what this screen is, from a record of access into a
 * second view of the chart.
 */
export interface AuditLogItem {
  id: string
  timestamp: string
  /** What kind of principal acted. A row in your trail is not necessarily a
   * row you wrote — a public booking lands here as an anonymous actor. */
  actor_type: string
  action: string
  resource_type: string
  resource_id: string
  patient_id: string | null
  session_id: string | null
  ip_address: string | null
  user_agent: string | null
}

export interface AuditLogPage {
  data: AuditLogItem[]
  limit: number
  /** Present when older rows may exist behind this page; null at the end of
   * the history. */
  next_cursor: string | null
}

/**
 * Read a page of the caller's own audit log, newest first.
 *
 * `cursor` is the previous page's `next_cursor` — it pages BACKWARDS into
 * older history. Reading writes an audit row of its own, which always lands
 * newer than the page just returned, so paging never chases its own tail.
 */
export async function getMyAuditLog(
  params: { cursor?: string | null; limit?: number } = {},
  token?: string
): Promise<AuditLogPage> {
  const query = new URLSearchParams()
  if (params.limit) query.set("limit", String(params.limit))
  if (params.cursor) query.set("cursor", params.cursor)
  const suffix = query.size > 0 ? `?${query.toString()}` : ""
  return get<AuditLogPage>(`/api/users/me/audit-log${suffix}`, token)
}

export async function getPreferences(
  token?: string
): Promise<UserPreferences> {
  return get<UserPreferences>("/api/users/me/preferences", token)
}

/**
 * The preferences one save changes. `null` removes a key, so it reads back as
 * its default; a key left out is not touched.
 */
export type PreferenceChanges = {
  [K in keyof UserPreferences]?: UserPreferences[K] | null
}

/**
 * Save only the preferences named in `changes`; resolves to all of them.
 *
 * Never send a copy of the whole object: a copy read before someone else's
 * save puts their keys back as they were, erasing what they just saved. The
 * server merges what is sent into what is stored, in one write.
 */
export async function updatePreferences(
  changes: PreferenceChanges,
  token?: string
): Promise<UserPreferences> {
  return patch<UserPreferences>("/api/users/me/preferences", changes, token)
}
