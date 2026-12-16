// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Display helpers for the audit trail.
 *
 * Everything here is a pure transform of what the API already returned. In
 * particular, nothing resolves an id to a name: the audit log is documented
 * as PHI-free, and looking up the patient behind `patient_id` to make the
 * row friendlier would quietly turn this screen into a second view of the
 * chart, with a different data classification than the one it claims.
 */

import type { RecordActivityItem } from "@/lib/api/patientActivity"
import type { AuditLogItem } from "@/lib/api/users"
import type { PeopleWords } from "@/lib/peopleTerm"

/** Words that read wrong in sentence case, because they are not words. */
const ACRONYMS: Record<string, string> = {
  soap: "SOAP",
  baa: "BAA",
  mfa: "MFA",
  otp: "OTP",
  phi: "PHI",
  sms: "SMS",
  ip: "IP",
  npi: "NPI",
  ical: "iCal",
  ehr: "EHR",
  pdf: "PDF",
  csv: "CSV",
  id: "ID",
  url: "URL",
  api: "API",
}

/**
 * `patient_viewed` → `Patient viewed` (or `Client viewed`, given `people`).
 *
 * Generic on purpose. A hand-written label per action would be a second
 * list to keep in step with the server's, and the day it drifts the log
 * starts describing events by the wrong name — worse than a plain one.
 */
export function formatAuditAction(action: string, people?: PeopleWords): string {
  const words = action.split("_").filter(Boolean)
  if (words.length === 0) return action
  const said: Record<string, string> = people ? { patient: people.one, patients: people.many } : {}
  const spelled = words.map((word) => ACRONYMS[word] ?? said[word] ?? word)
  const [first, ...rest] = spelled
  const head = ACRONYMS[words[0]] ? first : first.charAt(0).toUpperCase() + first.slice(1)
  return [head, ...rest].join(" ")
}

/** `patient` → `Patient`. Same reasoning as above. */
export function formatResourceType(resourceType: string, people?: PeopleWords): string {
  return formatAuditAction(resourceType, people)
}

/**
 * The absolute local time, spelled out.
 *
 * Not "2 hours ago": someone reading this is usually checking whether a
 * specific access was theirs, and a relative time cannot answer that.
 */
export function formatAuditTimestamp(timestamp: string): string {
  const parsed = new Date(timestamp)
  if (Number.isNaN(parsed.getTime())) return timestamp
  return parsed.toLocaleString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
    second: "2-digit",
  })
}

/**
 * A short name for the browser or app behind the request.
 *
 * The full string stays available on hover — it is the part that lets you
 * recognise access you do not remember making, so it is never discarded,
 * only shortened.
 */
export function summarizeUserAgent(userAgent: string | null): string {
  if (!userAgent) return "—"
  const known: Array<[RegExp, string]> = [
    [/Pablo[- ]?Companion/i, "Pablo Companion"],
    [/Edg\//, "Edge"],
    [/OPR\/|Opera/, "Opera"],
    [/Firefox\//, "Firefox"],
    [/Chrome\//, "Chrome"],
    [/Safari\//, "Safari"],
    [/curl\//i, "curl"],
    [/python-requests/i, "python-requests"],
  ]
  for (const [pattern, label] of known) {
    if (pattern.test(userAgent)) return label
  }
  return userAgent.length > 40 ? `${userAgent.slice(0, 40)}…` : userAgent
}

/**
 * Which id this row is actually about.
 *
 * `resource_id` is polymorphic — it holds whichever id the action was for —
 * so the row shows that one, and says which kind it is. Ids, never names.
 */
export function describeAuditResource(entry: AuditLogItem, people?: PeopleWords): string {
  return `${formatResourceType(entry.resource_type, people)} ${entry.resource_id}`
}

/**
 * Whether the row was written by someone other than the account holder.
 *
 * A trail scoped to you is not the same as a trail written by you: a public
 * booking lands in your practice's log as an anonymous actor, and that
 * distinction is the whole reason `actor_type` travels with the row.
 */
export function isSomeoneElsesAction(entry: AuditLogItem): boolean {
  return entry.actor_type !== "clinician"
}

/**
 * What an action looks like as the rest of a sentence about who did it:
 * "viewed the chart", "sent a message".
 *
 * A short list on purpose, covering what a reviewer looks for on a record —
 * opened, changed, signed, and what the person in care did through the
 * portal. Anything else falls back to `formatAuditAction`, which is plain if
 * less natural, so a new server action is never shown wrongly, only plainly.
 */
const ACTIVITY_PHRASES: Record<string, string> = {
  patient_created: "created the record",
  patient_viewed: "viewed the chart",
  patient_updated: "edited the chart",
  patient_exported: "exported the chart",
  patient_activity_viewed: "viewed record activity",
  chart_closed: "closed the chart",
  chart_reopened: "reopened the chart",
  // session-term-ok: audit log wording keeps "session" by spec
  session_viewed: "opened a session",
  // session-term-ok: audit log wording keeps "session" by spec
  session_updated: "edited a session",
  // session-term-ok: audit log wording keeps "session" by spec
  session_finalized: "finished a session",
  note_signed: "signed a note",
  note_addendum_added: "added an addendum",
  patient_document_viewed: "viewed a document",
  patient_document_uploaded: "uploaded a document",
  patient_document_downloaded: "downloaded a document",
  patient_portal_invite_issued: "sent a portal invitation",
  patient_portal_session_redeemed: "signed in to the portal",
  patient_session_revoked: "signed out of the portal",
  patient_access_recovery_requested: "asked for a new sign-in link",
  patient_profile_updated: "updated their profile",
  patient_profile_contact_changed: "changed their contact details",
  patient_email_consent_recorded: "recorded an email choice",
  patient_message_thread_created: "started a conversation",
  patient_message_sent: "sent a message",
  patient_message_thread_read: "read a message",
  patient_intake_draft_saved: "saved forms to finish later",
  patient_intake_submitted: "submitted forms",
  patient_consent_signed: "signed a consent form",
  refill_request_created: "requested a refill",
  appointment_created: "booked an appointment",
  appointment_updated: "changed an appointment",
  appointment_cancelled: "cancelled an appointment",
}

/** Who acted, as the owner reading the record would say it. */
export function describeActivityActor(item: RecordActivityItem, people: PeopleWords): string {
  if (item.is_you) return "You"
  switch (item.actor_type) {
    case "clinician":
      return item.actor_name ?? "A clinician"
    case "patient":
      return people.One
    case "staff":
      return item.actor_name ? `${item.actor_name} (support)` : "Support"
    case "anonymous":
      return "Someone booking online"
    default:
      // A background job. Its component name is for engineers, not readers.
      return "Pablo"
  }
}

/** "Client sent a message", "You viewed the chart". */
export function describeActivity(item: RecordActivityItem, people: PeopleWords): string {
  const who = describeActivityActor(item, people)
  const phrase = ACTIVITY_PHRASES[item.action]
  return phrase ? `${who} ${phrase}` : `${who}: ${formatAuditAction(item.action, people)}`
}
