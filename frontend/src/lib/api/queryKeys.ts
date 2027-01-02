// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Query Key Factory
 *
 * Centralized query key management for React Query.
 * Provides type-safe, hierarchical keys for cache management.
 *
 * Pattern:
 * - Base keys: ["patients"] or ["sessions"]
 * - List keys: ["patients", "list", { search?, search_by? }]
 * - Detail keys: ["patients", "detail", patientId]
 *
 * This enables precise invalidation:
 * - Invalidate all patient queries: queryClient.invalidateQueries({ queryKey: queryKeys.patients.all })
 * - Invalidate patient lists only: queryClient.invalidateQueries({ queryKey: queryKeys.patients.lists() })
 * - Invalidate specific patient: queryClient.invalidateQueries({ queryKey: queryKeys.patients.detail(id) })
 *
 * @example
 * // Invalidate everything about patients
 * queryClient.invalidateQueries({ queryKey: queryKeys.patients.all })
 *
 * // Invalidate only patient lists (not individual patient details)
 * queryClient.invalidateQueries({ queryKey: queryKeys.patients.lists() })
 *
 * // Invalidate specific patient
 * queryClient.invalidateQueries({ queryKey: queryKeys.patients.detail("123") })
 *
 * // Invalidate a specific search
 * queryClient.invalidateQueries({
 *   queryKey: queryKeys.patients.list({ search: "Smith", search_by: "last_name" })
 * })
 *
 * Extending: a downstream build adds keys via `queryKeys.extensions.ts`
 * (the merge slot) — never by re-declaring this object. See that file.
 */

import { queryKeyExtensions } from "./queryKeys.extensions"
import type { ClaimTrackerFilters } from "@/types/claims"
import type { PatientListParams } from "@/types/patients"

// --- Extension seam ---------------------------------------------------------
// A query-key value is a "leaf": a readonly tuple (a concrete key) or a
// key-factory function. Namespaces are plain objects we recurse into; leaves
// are replaced wholesale by an extension, objects deep-merge.
type QueryKeyLeaf = readonly unknown[] | ((...args: never[]) => unknown)

type Mergeable<T> = T extends QueryKeyLeaf
  ? false
  : T extends object
    ? true
    : false

type DeepMerge<A, B> = Mergeable<A> extends true
  ? Mergeable<B> extends true
    ? {
        [K in keyof A | keyof B]: K extends keyof A
          ? K extends keyof B
            ? DeepMerge<A[K], B[K]>
            : A[K]
          : K extends keyof B
            ? B[K]
            : never
      }
    : B
  : B

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return (
    typeof value === "object" &&
    value !== null &&
    !Array.isArray(value) &&
    typeof value !== "function"
  )
}

/**
 * Deep-merge the extension slot into the base factory, per namespace. Plain
 * objects merge recursively; leaves (tuples / functions) from the extension
 * replace the base. With an empty extension this is the identity, so the OSS
 * build is byte-for-byte the base factory.
 */
function mergeQueryKeys<A, B>(base: A, ext: B): DeepMerge<A, B> {
  const out: Record<string, unknown> = { ...(base as Record<string, unknown>) }
  for (const [key, extValue] of Object.entries(ext as Record<string, unknown>)) {
    const baseValue = out[key]
    out[key] =
      isPlainObject(baseValue) && isPlainObject(extValue)
        ? mergeQueryKeys(baseValue, extValue)
        : extValue
  }
  return out as DeepMerge<A, B>
}

// --- Base factory -----------------------------------------------------------
// Internal references use `baseQueryKeys` (not the merged `queryKeys` export)
// so the base stays self-contained; the merged export is assembled below.
const baseQueryKeys = {
  // Dashboard summary (one aggregate read for the home screen)
  dashboard: {
    all: ["dashboard"] as const,
    summary: (params: { today: string; week: string }) =>
      [...baseQueryKeys.dashboard.all, "summary", params] as const,
  },

  // Patient query keys
  patients: {
    all: ["patients"] as const,
    lists: () => [...baseQueryKeys.patients.all, "list"] as const,
    list: (params?: PatientListParams) =>
      [...baseQueryKeys.patients.lists(), params] as const,
    details: () => [...baseQueryKeys.patients.all, "detail"] as const,
    detail: (patientId: string) =>
      [...baseQueryKeys.patients.details(), patientId] as const,
  },

  // Who acted on a client's record. Outside `patients` on purpose: reading it
  // writes an audit row, so invalidating a patient must not refetch it.
  recordActivity: (patientId: string) => ["record-activity", patientId] as const,

  // Who treats a client. Outside `patients` for the same reason: reading it is audited.
  patientClinicians: (patientId: string) => ["patient-clinicians", patientId] as const,

  // A chart's merges, and what merging two records would do. Both reads are audited.
  clientMerges: (patientId: string) => ["client-merges", patientId] as const,
  clientMergePreview: (patientId: string, otherId: string) =>
    ["client-merge-preview", patientId, otherId] as const,
  clientMergeUndoPreview: (mergeId: string) => ["client-merge-undo-preview", mergeId] as const,

  // Session query keys
  sessions: {
    all: ["sessions"] as const,
    lists: () => [...baseQueryKeys.sessions.all, "list"] as const,
    list: () => [...baseQueryKeys.sessions.lists()] as const,
    details: () => [...baseQueryKeys.sessions.all, "detail"] as const,
    detail: (sessionId: string) =>
      [...baseQueryKeys.sessions.details(), sessionId] as const,
    // Patient-specific sessions (for future use)
    byPatient: (patientId: string) =>
      [...baseQueryKeys.sessions.all, "byPatient", patientId] as const,
    // Sessions deleted on their own inside the undo window, per chart
    // (PABLO-ocvu). Under `all` so a restore or delete refreshes it.
    recentlyDeleted: (patientId: string) =>
      [...baseQueryKeys.sessions.all, "recentlyDeleted", patientId] as const,
    allDictations: () => [...baseQueryKeys.sessions.all, "dictations"] as const,
    dictations: (sessionId: string) =>
      [...baseQueryKeys.sessions.allDictations(), sessionId] as const,
  },

  // Appointment query keys
  appointments: {
    all: ["appointments"] as const,
    lists: () => [...baseQueryKeys.appointments.all, "list"] as const,
    list: (params: { start: string; end: string }) =>
      [...baseQueryKeys.appointments.lists(), params] as const,
    details: () => [...baseQueryKeys.appointments.all, "detail"] as const,
    detail: (appointmentId: string) =>
      [...baseQueryKeys.appointments.details(), appointmentId] as const,
    // Under `all` so anything that refreshes appointments refreshes this too.
    heldGoogleRemovals: () =>
      [...baseQueryKeys.appointments.all, "held-google-removals"] as const,
    // Also under `all`: answering one turns it into appointments.
    outsideSessions: (params: { start: string; end: string }) =>
      [...baseQueryKeys.appointments.all, "outside-sessions", params] as const,
    outsideQuestions: () =>
      [...baseQueryKeys.appointments.all, "outside-questions"] as const,
    // Also under `all`: cancelling one takes it off the list.
    autoBooked: () =>
      [...baseQueryKeys.appointments.all, "auto-booked"] as const,
  },

  // Availability rule query keys
  availability: {
    all: ["availability"] as const,
    // A colleague's (their time off) is keyed by their id; the caller's has none.
    rules: (userId?: string | null) =>
      userId
        ? ([...baseQueryKeys.availability.all, "rules", userId] as const)
        : ([...baseQueryKeys.availability.all, "rules"] as const),
    slots: (date: string, duration?: number) =>
      [...baseQueryKeys.availability.all, "slots", date, duration ?? null] as const,
    // Under `availability.all`, so a rule edit moves the bands too. Appointment
    // writes invalidate the prefix as well: a booking can push a block along.
    floatingBlocksAll: () => [...baseQueryKeys.availability.all, "floating-blocks"] as const,
    floatingBlocks: (date: string) =>
      [...baseQueryKeys.availability.all, "floating-blocks", date] as const,
    // Under `availability.all`, so removing a rule from anywhere rereads it.
    serviceWhen: (appointmentTypeId: string) =>
      [...baseQueryKeys.availability.all, "service-when", appointmentTypeId] as const,
    // Under `availability.all`, so a time off or flexible break edit rereads the week.
    week: (userId?: string | null) =>
      userId
        ? ([...baseQueryKeys.availability.all, "week", userId] as const)
        : ([...baseQueryKeys.availability.all, "week"] as const),
    weekClinicians: () => [...baseQueryKeys.availability.all, "week-clinicians"] as const,
    offices: () => [...baseQueryKeys.availability.all, "offices"] as const,
  },

  // User query keys
  user: {
    all: ["user"] as const,
    preferences: () => [...baseQueryKeys.user.all, "preferences"] as const,
    profile: () => [...baseQueryKeys.user.all, "profile"] as const,
    // Enrolled companion installs for the current user (desktop handoff).
    devices: () => [...baseQueryKeys.user.all, "devices"] as const,
    // The user's own access trail. One key for the whole paged history —
    // the cursor rides in the page param, not the key.
    auditLog: () => [...baseQueryKeys.user.all, "audit-log"] as const,
  },

  // Note (clinical artifact) query keys
  notes: {
    all: ["notes"] as const,
    detail: (noteId: string) =>
      [...baseQueryKeys.notes.all, "detail", noteId] as const,
    byPatient: (patientId: string) =>
      [...baseQueryKeys.notes.all, "byPatient", patientId] as const,
    // The note's signature, signed versions and addenda.
    signing: (noteId: string) =>
      [...baseQueryKeys.notes.all, "signing", noteId] as const,
  },

  // Outcome measure (scored instrument) query keys (PABLO-cwj)
  outcomeMeasures: {
    all: ["outcome-measures"] as const,
    detail: (measureId: string) =>
      [...baseQueryKeys.outcomeMeasures.all, "detail", measureId] as const,
    // Patient-level prefix — invalidate this to clear every instrument
    // variant for the patient (React Query matches keys by prefix).
    byPatientAll: (patientId: string) =>
      [...baseQueryKeys.outcomeMeasures.all, "byPatient", patientId] as const,
    byPatient: (patientId: string, instrument?: string) =>
      [
        ...baseQueryKeys.outcomeMeasures.byPatientAll(patientId),
        instrument ?? null,
      ] as const,
  },

  // Diagnostic-criteria engine query keys (PABLO-6xj)
  diagnoses: {
    all: ["diagnoses"] as const,
    // Global definition catalog (the rubric set), not patient-scoped.
    definitions: ["diagnoses", "definitions"] as const,
    detail: (assessmentId: string) =>
      [...baseQueryKeys.diagnoses.all, "detail", assessmentId] as const,
    // Patient-level prefix — invalidate this to clear every instrument
    // variant for the patient (React Query matches keys by prefix).
    byPatientAll: (patientId: string) =>
      [...baseQueryKeys.diagnoses.all, "byPatient", patientId] as const,
    byPatient: (patientId: string, instrument?: string) =>
      [
        ...baseQueryKeys.diagnoses.byPatientAll(patientId),
        instrument ?? null,
      ] as const,
  },

  // Patient document query keys (THERAPY-ak6m.2)
  patientDocuments: {
    all: ["patient-documents"] as const,
    byPatient: (patientId: string) =>
      [...baseQueryKeys.patientDocuments.all, "byPatient", patientId] as const,
    detail: (documentId: string) =>
      [...baseQueryKeys.patientDocuments.all, "detail", documentId] as const,
  },

  // Intake submissions, as the chart reads them
  patientIntakeSubmissions: {
    all: ["patient-intake-submissions"] as const,
    byPatient: (patientId: string) =>
      [
        ...baseQueryKeys.patientIntakeSubmissions.all,
        "byPatient",
        patientId,
      ] as const,
  },

  // The practice's own intake forms, as the builder reads them
  intakeTemplates: {
    all: ["intake-templates"] as const,
    list: () => [...baseQueryKeys.intakeTemplates.all, "list"] as const,
    // Under the packets' key, so saving or archiving a packet refreshes it.
    documentUsage: () => [...baseQueryKeys.intakeTemplates.all, "document-usage"] as const,
    version: (templateId: string, versionId: string) =>
      [...baseQueryKeys.intakeTemplates.all, "version", templateId, versionId] as const,
  },

  // Consent document query keys (the documents a practice asks people to sign)
  intakeDocuments: {
    all: ["intake-documents"] as const,
    list: () => [...baseQueryKeys.intakeDocuments.all, "list"] as const,
    published: () => [...baseQueryKeys.intakeDocuments.all, "published"] as const,
    starters: () => [...baseQueryKeys.intakeDocuments.all, "starters"] as const,
    publishedVersions: (documentKey: string) =>
      [...baseQueryKeys.intakeDocuments.all, "published-versions", documentKey] as const,
  },

  // The instrument catalogue and what this practice is licensed to ask.
  // One key, because the settings section and the form builder read the
  // same list and have to see the same answer after either one changes it.
  instruments: {
    all: ["instruments"] as const,
    list: () => [...baseQueryKeys.instruments.all, "list"] as const,
    wording: (codes: string[]) => [...baseQueryKeys.instruments.all, "wording", ...codes] as const,
  },

  // The practice's own empty paperwork, for a question that asks for a form
  // back on paper.
  intakeBlankForms: {
    all: ["intake-blank-forms"] as const,
    list: () => [...baseQueryKeys.intakeBlankForms.all, "list"] as const,
  },

  // Note-type catalog query keys
  noteTypes: {
    all: ["note-types"] as const,
    list: () => [...baseQueryKeys.noteTypes.all, "list"] as const,
    detail: (key: string, version?: number | null) =>
      [...baseQueryKeys.noteTypes.all, "detail", key, version ?? null] as const,
    deriveReferences: () => [...baseQueryKeys.noteTypes.all, "derive-references"] as const,
    bases: () => [...baseQueryKeys.noteTypes.all, "bases"] as const,
  },

  // Compliance query keys (therapist-owned reminders)
  compliance: {
    all: ["compliance"] as const,
    templates: () => [...baseQueryKeys.compliance.all, "templates"] as const,
    items: () => [...baseQueryKeys.compliance.all, "items"] as const,
    documents: (itemId: string) =>
      [...baseQueryKeys.compliance.all, "documents", itemId] as const,
  },

  // Task query keys. Compliance items are tasks too, so a write to either
  // invalidates both families.
  tasks: {
    all: ["tasks"] as const,
    templates: () => [...baseQueryKeys.tasks.all, "templates"] as const,
    list: (filters: Record<string, string | boolean | undefined> = {}) =>
      [...baseQueryKeys.tasks.all, "list", filters] as const,
    documents: (taskId: string) => [...baseQueryKeys.tasks.all, "documents", taskId] as const,
  },

  // Supervision / delegation query keys
  supervision: {
    all: ["supervision"] as const,
    list: () => [...baseQueryKeys.supervision.all, "list"] as const,
    hours: (id: string) =>
      [...baseQueryKeys.supervision.all, "hours", id] as const,
  },

  // Credentialing checklist query keys
  credentialing: {
    all: ["credentialing"] as const,
    // The branch is part of the key: the fork's two answers are two different
    // question sets, and caching them under one key would show her the other
    // one for a beat after she answers.
    checklist: (branch?: { supervised?: boolean; prescriber?: boolean }) =>
      [...baseQueryKeys.credentialing.all, "checklist", branch ?? {}] as const,
    confirmations: () =>
      [...baseQueryKeys.credentialing.all, "confirmations"] as const,
    // Keyed by the number: looking up a corrected NPI must not read the
    // previous number's answer out of the cache.
    nppes: (npi: string) => [...baseQueryKeys.credentialing.all, "nppes", npi] as const,
    nppesSearch: (query: { last_name: string; first_name?: string; state?: string }) =>
      [...baseQueryKeys.credentialing.all, "nppes-search", query] as const,
    panelApplications: () =>
      [...baseQueryKeys.credentialing.all, "panel-applications"] as const,
    payerAuthorization: () =>
      [...baseQueryKeys.credentialing.all, "payer-authorization"] as const,
    // Keyed by version: reading an earlier version she signed must not serve
    // the current one out of the cache, which would show her the wrong words.
    payerAuthorizationDocument: (version?: string) =>
      [
        ...baseQueryKeys.credentialing.all,
        "payer-authorization-document",
        version ?? "current",
      ] as const,
  },

  // Admin query keys
  admin: {
    all: ["admin"] as const,
    exportQueue: () => [...baseQueryKeys.admin.all, "export-queue"] as const,
    driveCopy: () => [...baseQueryKeys.admin.all, "drive-copy"] as const,
    users: () => [...baseQueryKeys.admin.all, "users"] as const,
    allowlist: () => [...baseQueryKeys.admin.all, "allowlist"] as const,
    tenants: () => [...baseQueryKeys.admin.all, "tenants"] as const,
  },

  // A client's answer about AI-assisted notes
  aiConsent: {
    all: ["aiConsent"] as const,
    byPatient: (patientId: string) =>
      [...baseQueryKeys.aiConsent.all, patientId] as const,
    // Whether the practice asks clients about AI-assisted notes at all
    practiceSetting: () => [...baseQueryKeys.aiConsent.all, "practice-setting"] as const,
  },

  // When the practice deletes session audio
  audioRetention: {
    all: ["audioRetention"] as const,
  },

  // Whether the practice sends clients their video link
  clientVideoLink: {
    all: ["clientVideoLink"] as const,
  },

  // The owner's and admins' per-clinician summary of the whole practice
  practiceSummary: {
    all: ["practiceSummary"] as const,
    window: (start: string, end: string, noteDays: number) =>
      ["practiceSummary", start, end, noteDays] as const,
  },

  // Every clinician's visits and group meetings, for the owner and admins
  practiceCalendar: {
    all: ["practiceCalendar"] as const,
    window: (start: string, end: string) => ["practiceCalendar", start, end] as const,
  },

  calendarVisibility: {
    all: ["calendarVisibility"] as const,
  },
  // Every member's kind, roles and admin flag
  practiceRoles: {
    all: ["practiceRoles"] as const,
  },

  // A clinician being removed from the practice: their clients and who may take them
  practiceMembers: {
    all: ["practiceMembers"] as const,
    clients: (userId: string) => ["practiceMembers", "clients", userId] as const,
    removedAppointments: ["practiceMembers", "removed-appointments"] as const,
  },

  // Open invitations into the practice
  practiceInvites: {
    all: ["practiceInvites"] as const,
  },

  // The running and the latest release, on a deployment that updates itself
  softwareUpdate: {
    all: ["softwareUpdate"] as const,
  },

  // Medication list query keys
  medications: {
    all: ["medications"] as const,
    byPatientAll: (patientId: string) =>
      [...baseQueryKeys.medications.all, "byPatient", patientId] as const,
    byPatient: (patientId: string, status?: string) =>
      [
        ...baseQueryKeys.medications.byPatientAll(patientId),
        status ?? null,
      ] as const,
  },

  // A client's problem list (diagnoses)
  problems: {
    all: ["problems"] as const,
    byPatient: (patientId: string) =>
      [...baseQueryKeys.problems.all, "byPatient", patientId] as const,
  },

  // How to work with a client: their preferences on the chart
  patientPreferences: {
    all: ["patientPreferences"] as const,
    byPatient: (patientId: string) =>
      [...baseQueryKeys.patientPreferences.all, "byPatient", patientId] as const,
  },

  // A client's history fields on the chart
  chartHistory: {
    all: ["chartHistory"] as const,
    byPatient: (patientId: string) =>
      [...baseQueryKeys.chartHistory.all, "byPatient", patientId] as const,
  },

  // The chart updates a note proposes
  chartProposals: {
    all: ["chartProposals"] as const,
    byNote: (noteId: string) =>
      [...baseQueryKeys.chartProposals.all, "byNote", noteId] as const,
    byPatient: (patientId: string) =>
      [...baseQueryKeys.chartProposals.all, "byPatient", patientId] as const,
  },

  // Availability rule query keys
  availabilityRules: {
    all: ["availabilityRules"] as const,
    list: () => [...baseQueryKeys.availabilityRules.all, "list"] as const,
  },

  // Self-pay card payment query keys
  payments: {
    all: ["payments"] as const,
    // Patient-level prefix — invalidate this to clear the card, the resolved
    // amount and the ledger in one go after a card change or a charge.
    byPatientAll: (patientId: string) =>
      [...baseQueryKeys.payments.all, "byPatient", patientId] as const,
    card: (patientId: string) =>
      [...baseQueryKeys.payments.byPatientAll(patientId), "card"] as const,
    charges: (patientId: string) =>
      [...baseQueryKeys.payments.byPatientAll(patientId), "charges"] as const,
    balance: (patientId: string) =>
      [...baseQueryKeys.payments.byPatientAll(patientId), "balance"] as const,
    amount: (patientId: string, appointmentId?: string) =>
      [
        ...baseQueryKeys.payments.byPatientAll(patientId),
        "amount",
        appointmentId ?? null,
      ] as const,
  },

  // The practice's insurance payer list (Settings and the coverage picker)
  payers: {
    // Keyed by the term: a second search must not read the first
    // search's answer out of the cache.
    directory: (query: string) => ["payers", "directory", query] as const,
    all: ["payers"] as const,
    list: () => [...baseQueryKeys.payers.all, "list"] as const,
    enrollments: (payerRowId: string) =>
      [...baseQueryKeys.payers.all, "enrollments", payerRowId] as const,
    enrollmentTasks: (payerRowId: string, transactionType: string) =>
      [...baseQueryKeys.payers.all, "enrollments", payerRowId, transactionType, "tasks"] as const,
  },

  // A client's coverage on file
  coverage: {
    all: ["coverage"] as const,
    byPatient: (patientId: string) =>
      [...baseQueryKeys.coverage.all, "byPatient", patientId] as const,
  },

  // A client's homework, on their chart
  homework: {
    all: ["homework"] as const,
    byPatient: (patientId: string) =>
      [...baseQueryKeys.homework.all, "byPatient", patientId] as const,
  },

  // A client's Good Faith Estimates, on the Billing tab
  goodFaithEstimates: {
    all: ["goodFaithEstimates"] as const,
    byPatient: (patientId: string) =>
      [...baseQueryKeys.goodFaithEstimates.all, "byPatient", patientId] as const,
    drafts: () => [...baseQueryKeys.goodFaithEstimates.all, "drafts"] as const,
  },

  // The clinician's away dates
  away: {
    all: ["away"] as const,
    coverageActivity: (periodId: string) =>
      [...baseQueryKeys.away.all, "coverageActivity", periodId] as const,
  },

  // Groups the clinician leads (or every group, for an admin), and one group's home
  groups: {
    all: ["groups"] as const,
    list: () => [...baseQueryKeys.groups.all, "list"] as const,
    detail: (groupId: string) => [...baseQueryKeys.groups.all, "detail", groupId] as const,
    clients: () => [...baseQueryKeys.groups.all, "client"] as const,
    client: (patientId: string) => [...baseQueryKeys.groups.clients(), patientId] as const,
    allSessions: () => [...baseQueryKeys.groups.all, "sessions"] as const,
    sessions: (params: { start: string; end: string }) =>
      [...baseQueryKeys.groups.allSessions(), params] as const,
  },

  // Away dates a colleague asked the clinician to cover
  covering: {
    all: ["covering"] as const,
  },

  // The clinician's waitlist, and one client's place on it
  waitlist: {
    all: ["waitlist"] as const,
    list: () => [...baseQueryKeys.waitlist.all, "list"] as const,
    byPatient: (patientId: string) =>
      [...baseQueryKeys.waitlist.all, "byPatient", patientId] as const,
  },

  // One group meeting being run: its state and each member's mark
  groupSession: (groupId: string, sessionId: string) =>
    ["groups", groupId, "sessions", sessionId] as const,
  groupNotes: (groupId: string, sessionId: string) =>
    ["groups", groupId, "sessions", sessionId, "notes"] as const,

  // Refill requests (the prescriber's queue) query keys
  refills: {
    all: ["refills"] as const,
    queue: (view: "pending" | "recent") => [...baseQueryKeys.refills.all, "queue", view] as const,
  },

  // Billing (unbilled-sessions queue) query keys
  billing: {
    all: ["billing"] as const,
    unbilledQueue: () => [...baseQueryKeys.billing.all, "unbilledQueue"] as const,
    balances: () => [...baseQueryKeys.billing.all, "balances"] as const,
    report: (params: { from: string; to: string }) =>
      [...baseQueryKeys.billing.all, "report", params] as const,
    balanceAdjustments: (params: { from: string; to: string }) =>
      [...baseQueryKeys.billing.all, "balanceAdjustments", params] as const,
  },

  // Claims: the tracker and one claim's detail
  claims: {
    all: ["claims"] as const,
    lists: () => [...baseQueryKeys.claims.all, "list"] as const,
    list: (filters?: ClaimTrackerFilters) => [...baseQueryKeys.claims.lists(), filters] as const,
    details: () => [...baseQueryKeys.claims.all, "detail"] as const,
    detail: (claimId: string) => [...baseQueryKeys.claims.details(), claimId] as const,
    holds: () => [...baseQueryKeys.claims.all, "holds"] as const,
    reminders: () => [...baseQueryKeys.claims.all, "reminders"] as const,
  },

  // Booking link query keys
  bookingLinks: {
    all: ["bookingLinks"] as const,
    list: () => [...baseQueryKeys.bookingLinks.all, "list"] as const,
  },

  // Appointment type (practice's scheduling catalog) query keys
  appointmentTypes: {
    all: ["appointmentTypes"] as const,
    list: () => [...baseQueryKeys.appointmentTypes.all, "list"] as const,
    practice: () => [...baseQueryKeys.appointmentTypes.all, "practice"] as const,
  },

  // Scheduling policy (practice-wide notice/cutoff/self-booking defaults)
  schedulingPolicy: {
    all: ["schedulingPolicy"] as const,
    detail: () => [...baseQueryKeys.schedulingPolicy.all, "detail"] as const,
  },

  // The practice's billing identity and billing-side switches
  billingProfile: {
    all: ["billingProfile"] as const,
    detail: () => [...baseQueryKeys.billingProfile.all, "detail"] as const,
  },
} as const

export const queryKeys = mergeQueryKeys(baseQueryKeys, queryKeyExtensions)
