// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/** How a client's Good Faith Estimates read on the Billing tab and in the portal. */

import { formatCivilDate } from "@/lib/dates"
import { sayPeople, type PeopleWords } from "@/lib/peopleTerm"
import type { GoodFaithEstimate, ReissueReason } from "@/types/goodFaithEstimates"

const SHORT_DATE: Intl.DateTimeFormatOptions = { month: "short", day: "numeric" }

/** "Dec 3" for a civil date or a timestamp. */
export function shortDate(value: string): string {
  return /^\d{4}-\d{2}-\d{2}$/.test(value)
    ? formatCivilDate(value, SHORT_DATE, "en-US")
    : new Date(value).toLocaleDateString("en-US", SHORT_DATE)
}

export function periodLabel(estimate: GoodFaithEstimate): string {
  const medium: Intl.DateTimeFormatOptions = { month: "short", day: "numeric", year: "numeric" }
  return `${formatCivilDate(estimate.period_start, medium, "en-US")} – ${formatCivilDate(estimate.period_end, medium, "en-US")}`
}

export const newestFirst = (a: GoodFaithEstimate, b: GoodFaithEstimate) =>
  (b.issued_at ?? b.created_at).localeCompare(a.issued_at ?? a.created_at)

/** The estimate in force: the newest issued one. */
export function currentEstimate(estimates: GoodFaithEstimate[]): GoodFaithEstimate | null {
  return estimates.filter((e) => e.status === "issued").sort(newestFirst)[0] ?? null
}

/** The draft waiting on the clinician: a re-issue first, else the one due soonest. */
export function pendingDraft(estimates: GoodFaithEstimate[]): GoodFaithEstimate | null {
  const drafts = estimates.filter((e) => e.status === "draft")
  const reissue = drafts.find((e) => e.trigger === "reissue")
  if (reissue) return reissue
  return [...drafts].sort((a, b) => (a.due_by ?? "9999").localeCompare(b.due_by ?? "9999"))[0] ?? null
}

/** Everything else that was issued or closed, newest first. */
export function earlierEstimates(
  estimates: GoodFaithEstimate[],
  current: GoodFaithEstimate | null,
): GoodFaithEstimate[] {
  return estimates.filter((e) => e.status !== "draft" && e.id !== current?.id).sort(newestFirst)
}

/** One line on how the client got it: "Sent to portal, Dec 3 · received Dec 4". */
export function deliveryLine(estimate: GoodFaithEstimate): string | null {
  if (!estimate.issued_at) return null
  const on = shortDate(estimate.issued_at)
  switch (estimate.delivered_via) {
    case "packet_signature":
      return `Signed in intake, ${on}`
    case "portal":
      return estimate.acknowledged_at
        ? `Sent to portal, ${on} · received ${shortDate(estimate.acknowledged_at)}`
        : `Sent to portal, ${on}`
    case "clinician":
      return `Given as PDF, ${on}`
    default:
      return `Issued ${on}`
  }
}

const REASONS: Record<ReissueReason, string> = {
  services_changed: "The services booked changed.",
  frequency_changed: "How often {sessions} happen changed.",
  fee_changed: "The fee changed.",
  period_ending: "The current estimate is ending.",
  client_request: "The {person} asked for a new estimate.",
}

/** Why a new estimate is needed and by when, as one line. */
export function dueLine(draft: GoodFaithEstimate, people: PeopleWords): string {
  const reason = draft.reissue_reason ? sayPeople(REASONS[draft.reissue_reason], people) : null
  const noun = draft.trigger === "reissue" ? "New estimate" : "Estimate"
  const due = draft.due_by
    ? `${noun} ${draft.overdue ? "was due" : "due"} ${shortDate(draft.due_by)}.`
    : null
  return [reason, due].filter(Boolean).join(" ") || `${noun} not issued yet.`
}

/** How far billing has gone against the estimate's total, 0 to 1. */
export function billedShare(estimate: GoodFaithEstimate): number {
  if (!estimate.total_cents || estimate.billed_cents === null) return 0
  return Math.min(1, estimate.billed_cents / estimate.total_cents)
}

const PROVIDER_FIELDS: Record<string, string> = {
  "provider.name": "legal name",
  "provider.npi": "NPI",
  "provider.tax_id": "tax ID",
}

/** What to add before Issue goes through, from a refusal's `missing` list; null when none is a practice detail. */
export function missingDetailsLine(missing: unknown): string | null {
  if (!Array.isArray(missing)) return null
  const fields = Object.keys(PROVIDER_FIELDS)
    .filter((key) => missing.includes(key))
    .map((key) => PROVIDER_FIELDS[key])
  if (fields.length === 0) return null
  return `Add the practice’s ${new Intl.ListFormat("en", { type: "conjunction" }).format(fields)} in billing settings, then issue.`
}
