// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * An operator holds a practice: its member sees only the notice, can sign
 * out, and has the app back as soon as the hold is released.
 *
 * Driven through the real admin routes, the real request gate and the real
 * pages. The gate's edges (paths left open, the message switch, the public
 * doors) are in backend/tests and backend/tests_integration; this is the one
 * place a browser meets a hold.
 *
 * The practice is seeded for this file only
 * (backend/scripts/e2e_seed_second_practice.py, FRESH_HOLD): a hold on a
 * shared practice would refuse every other spec signed into it. The operator
 * is the second practice's owner, an admin like every clinician on the local
 * stack.
 */

import { ApiError, type ApiClient } from "../fixtures/api"
import { expect, test } from "../fixtures/auth"
import { freshPracticeApi, signInToFreshPractice } from "../fixtures/freshPractice"

const PRACTICE_ID = "e2e-fresh-hold"
const MESSAGE = "We're checking a few details. Write to help@example.com with any questions."

async function release(operator: ApiClient): Promise<void> {
  await operator.post(`/api/admin/practices/${PRACTICE_ID}/hold/release`, {
    reason: "e2e: released",
  })
}

/** Release a hold an earlier attempt left in place; nothing held is fine. */
async function releaseIfHeld(operator: ApiClient): Promise<void> {
  await release(operator).catch((error: unknown) => {
    if (!(error instanceof ApiError && error.status === 409)) throw error
  })
}

test("a held practice sees only the notice until the hold is released", async ({
  browser,
  otherPracticeApi: operator,
}) => {
  await releaseIfHeld(operator)
  const member = await freshPracticeApi("hold")
  let held = false

  try {
    await operator.post(`/api/admin/practices/${PRACTICE_ID}/hold`, {
      reason: "e2e: checking details",
      message: MESSAGE,
    })
    held = true

    // Every API call is refused with the hold's message.
    const refusal = await member.get("/api/patients").then(
      () => null,
      (error: unknown) => error,
    )
    expect(refusal, "a held practice's member reached the API").toBeInstanceOf(ApiError)
    expect((refusal as ApiError).status).toBe(403)
    expect((refusal as ApiError).body).toContain("PRACTICE_ON_HOLD")

    // The app sends the signed-in member to the notice, and nowhere else.
    const signedIn = await signInToFreshPractice(browser, "hold", {}, /\/on-hold$/)
    try {
      await expect(signedIn.page.getByText("We're checking a few details.")).toBeVisible()
      await expect(signedIn.page.getByRole("link", { name: "help@example.com" })).toHaveAttribute(
        "href",
        "mailto:help@example.com",
      )
      await signedIn.page.goto("/dashboard/patients")
      await expect(signedIn.page).toHaveURL(/\/on-hold$/)

      // Signing out works from the notice.
      await signedIn.page.getByRole("button", { name: "Sign out" }).click()
      await expect(signedIn.page).toHaveURL(/\/login/)
    } finally {
      await signedIn.context.close()
    }

    await release(operator)
    held = false

    // Released: the API and the app are back at once.
    await member.get("/api/patients")
    const back = await signInToFreshPractice(browser, "hold")
    try {
      await expect(back.page).toHaveURL(/\/dashboard/)
      await back.page.goto("/on-hold")
      await expect(back.page).toHaveURL(/\/dashboard/)
    } finally {
      await back.context.close()
    }
  } finally {
    if (held) await release(operator)
  }
})
