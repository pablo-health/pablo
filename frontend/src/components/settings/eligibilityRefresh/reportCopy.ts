// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The sentences on the eligibility refresh report, written from a row's fields.
 * A 271 is what the payer knew when asked: "plan active as of", never "covered".
 */

import { formatCents } from "@/lib/money"
import type {
  RefreshPassKind,
  RefreshReportGroup,
  RefreshReportRow,
} from "@/lib/api/eligibilityRefresh"

export const GROUP_HEADINGS: Record<RefreshReportGroup, string> = {
  coverage_ended: "Coverage inactive or ended",
  plan_changed: "Plan changed",
  check_failed: "Check did not go through",
  carveout: "Mental health handled by another payer",
  authorization: "Authorization needed",
  active: "Plan active",
}

const ALSO_LABELS: Record<RefreshReportGroup, string> = {
  coverage_ended: "coverage ended",
  plan_changed: "plan changed",
  check_failed: "check did not go through",
  carveout: "mental health handled elsewhere",
  authorization: "authorization needed",
  active: "plan active",
}

const ANSWERED_BY: Record<RefreshPassKind, string> = {
  primary: "Answered on the first check",
  carveout: "Answered by the mental-health administrator",
  service_type: "Answered on a second service type",
  recheck: "Answered on a recheck",
}

export const PASS_LABELS: Record<RefreshPassKind, string> = {
  primary: "First check",
  carveout: "Mental-health administrators",
  service_type: "Follow-up check",
  recheck: "Recheck",
}

const NOT_ANSWERED = "The payer did not answer. Check again later."
const BY_PHONE = "The payer could not answer. Check by phone."

/** The payer's rejection codes, in plain words. */
const FAILURES: [codes: string[], text: string][] = [
  [["72"], "Member ID not found: check the card."],
  [["76"], "The payer has more than one member with this ID: check the card."],
  [["65", "73"], "Name does not match the payer's records: check the spelling on the card."],
  [["58", "71"], "Date of birth does not match the payer's records: check it on the card."],
  [
    ["67", "75"],
    "The payer has no member with these details: check the member ID, name and date of birth.",
  ],
  [
    ["41", "43", "44", "45", "47", "50", "51"],
    "The payer did not recognize your practice for this check: check the NPI you bill under.",
  ],
  [["79"], "The payer ID on file may be wrong: check the payer on this plan."],
  [["42", "80", "no_answer", "no_payer_response"], NOT_ANSWERED],
  [["unknown_status"], "The payer answered without saying whether the plan is active. Check by phone."],
  [["not_sent"], "Not sent: the refresh stopped before this check went out."],
  // Never sent again on its own, so the next step is the phone.
  [["unconfirmed"], "This check may not have reached the payer. Check by phone."],
]

function failureText(row: RefreshReportRow): string {
  const code = row.error_code ?? "no_answer"
  if (code === "invalid_request") return `Not sent: ${row.error_detail ?? "details are missing."}`
  return FAILURES.find(([codes]) => codes.includes(code))?.[1] ?? BY_PHONE
}

function checkedOn(row: RefreshReportRow): string {
  return row.checked_at ? new Date(row.checked_at).toLocaleDateString() : ""
}

/** What the client pays, from the answering 271; empty when it gave no amounts. */
export function amountsText(row: RefreshReportRow): string {
  const parts: string[] = []
  if (row.copay_cents !== null) parts.push(`Collect copay of ${formatCents(row.copay_cents)}.`)
  if (row.coinsurance_pct !== null) parts.push(`Coinsurance ${row.coinsurance_pct}%.`)
  if (row.deductible_remaining_cents !== null) {
    parts.push(`Deductible ${formatCents(row.deductible_remaining_cents)} left.`)
  }
  return parts.join(" ")
}

/** The row's next step, for the group it is listed in. */
export function actionText(row: RefreshReportRow): string {
  switch (row.group) {
    case "coverage_ended":
      return "Ask for the new card."
    case "plan_changed":
      return `Update the plan on file to ${row.plan_name}.`
    case "check_failed":
      return failureText(row)
    case "carveout": {
      const handled = `Mental health is handled by ${row.carveout_name}.`
      const found = row.answered_by === "carveout" ? amountsText(row) : ""
      return `${handled} ${found || "Check by phone."}`
    }
    case "authorization":
      return "Get an authorization before the next session."
    case "active":
      return [`Plan active as of ${checkedOn(row)}.`, amountsText(row)].filter(Boolean).join(" ")
  }
}

export function answeredByText(row: RefreshReportRow): string | null {
  return row.answered_by ? ANSWERED_BY[row.answered_by] : null
}

export function alsoText(row: RefreshReportRow): string | null {
  return row.also.length ? `Also: ${row.also.map((g) => ALSO_LABELS[g]).join(", ")}.` : null
}
