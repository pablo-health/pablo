// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { ApiError } from "@/lib/api/client"

/**
 * What a refusal for someone who does not run the practice means to the
 * person pressing the button, e.g. `adminRefusal(error, "export the
 * practice")`. Null when the error is not one.
 */
export function adminRefusal(error: unknown, action: string): string | null {
  if (!(error instanceof ApiError)) return null
  if (error.code === "HARDWARE_KEY_REQUIRED") {
    return `Sign in with your security key to ${action}.`
  }
  if (error.status === 403) {
    return `Only the practice owner or a practice admin can ${action}.`
  }
  return null
}
