// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { ApiError } from "@/lib/api/client"

/** One short line for each reason the server refuses a merge or an undo. */
const REASONS: Record<string, string> = {
  pending_record:
    "One of these records is from a booking that isn't confirmed yet. Merge once it's confirmed.",
  pending_payment: "A card payment is still processing. Try again when it's done.",
  claim_submitting: "A claim is being sent. Try again shortly.",
  already_merged: "One of these records has already been merged.",
  later_merge: "This record was merged again later. Undo that merge first.",
  undo_closed: "This merge can no longer be undone.",
  undo_expired: "This merge can no longer be undone.",
  already_undone: "This merge has already been undone.",
  tied_since: "This merge can't be undone. Something added since then belongs to both records.",
  no_clinician: "One of these records has no clinician assigned.",
  unknown_field: "Something went wrong. Try again.",
}

/** `undo`: the refusal came from undoing a merge, where a 403 is the owner check. */
export function mergeErrorText(error: unknown, { undo = false }: { undo?: boolean } = {}): string {
  if (error instanceof ApiError) {
    const reason = error.details?.reason
    if (typeof reason === "string" && REASONS[reason]) return REASONS[reason]
    if (error.status === 403 && undo) return "Only the practice owner can undo a merge."
    if (error.status === 403) return "You need to be the primary clinician on both records to merge them."
    if (error.status === 409 && error.message) return error.message
  }
  return "Something went wrong. Try again."
}

/** Whether the server refused the typed last name. */
export function isLastNameRefusal(error: unknown): boolean {
  return error instanceof ApiError && error.status === 422
}
