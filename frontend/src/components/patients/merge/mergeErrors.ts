// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { ApiError } from "@/lib/api/client"

/** One short line for each reason the server refuses a merge or an undo. */
const REASONS: Record<string, string> = {
  pending_record: "This booking isn't confirmed yet. Merge after it is.",
  pending_payment: "A payment is still processing. Try again once it settles.",
  claim_submitting: "A claim is being sent right now. Try again once it has gone.",
  already_merged: "One of these records has already been merged.",
  later_merge: "Undo the later merge first.",
  undo_closed: "This merge can no longer be undone.",
  undo_expired: "This merge can no longer be undone.",
  already_undone: "This merge has already been undone.",
}

export function mergeErrorText(error: unknown): string {
  if (error instanceof ApiError) {
    const reason = error.details?.reason
    if (typeof reason === "string" && REASONS[reason]) return REASONS[reason]
    if (error.status === 403) return "You need to be the primary clinician on both records to merge them."
    if (error.status === 409 && error.message) return error.message
  }
  return "Something went wrong. Try again."
}

/** Whether the server refused the typed last name. */
export function isLastNameRefusal(error: unknown): boolean {
  return error instanceof ApiError && error.status === 422
}
