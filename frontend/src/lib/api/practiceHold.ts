// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Practice hold. While an operator holds a practice, every other API call its
 * members make answers 403 `PRACTICE_ON_HOLD`; this read stays open so the
 * notice page can show the message.
 *
 * `GET /api/practice/hold` — whether the caller's practice is on hold, and what to tell them.
 * `POST /api/practice/hold/verify` — the self-service step, when the hold has one.
 */

import { get, post } from "./client"

export interface HoldVerificationField {
  name: string
  label: string
  options: string[] | null
  max_length: number
}

export interface PracticeHoldNotice {
  on_hold: boolean
  message: string | null
  /** The form's fields when the member may release the hold themselves. */
  verification: HoldVerificationField[] | null
}

export interface HoldVerifyResult {
  released: boolean
  message: string
}

export async function verifyPracticeHold(values: Record<string, string>): Promise<HoldVerifyResult> {
  return post<HoldVerifyResult>("/api/practice/hold/verify", { values })
}

export async function fetchPracticeHold(token?: string): Promise<PracticeHoldNotice> {
  return get<PracticeHoldNotice>("/api/practice/hold", token)
}
