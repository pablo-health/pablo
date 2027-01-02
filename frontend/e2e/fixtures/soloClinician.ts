// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * `solo`: the clinician of a practice of one, signed in, for specs that edit
 * their own services. An owner whose practice has a colleague gets the
 * practice's services instead, and other specs sign colleagues into the
 * shared practice, so a spec on the shared one would test either view by
 * shard order.
 */

import type { Page } from "@playwright/test"
import { test as base, expect } from "./auth"
import type { ApiClient } from "./api"
import { signInToFreshPractice } from "./freshPractice"
import { attachServerErrorGuard } from "./serverErrorGuard"

export const test = base.extend<{ solo: { page: Page; api: ApiClient } }>({
  solo: async ({ browser }, provide) => {
    const { page, context, api } = await signInToFreshPractice(browser, "services")
    const serverErrors = attachServerErrorGuard(page)
    try {
      await provide({ page, api })
    } finally {
      serverErrors.dispose()
      await context.close()
      serverErrors.assertNone()
    }
  },
})

export { expect }
