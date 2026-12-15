// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Practice hold. While an operator holds a practice, every other API call its
 * members make answers 403 `PRACTICE_ON_HOLD`; this read stays open so the
 * notice page can show the message.
 *
 * `GET /api/practice/hold` — whether the caller's practice is on hold, and what to tell them.
 */

import { get } from "./client"

export interface PracticeHoldNotice {
  on_hold: boolean
  message: string | null
}

export async function fetchPracticeHold(token?: string): Promise<PracticeHoldNotice> {
  return get<PracticeHoldNotice>("/api/practice/hold", token)
}
