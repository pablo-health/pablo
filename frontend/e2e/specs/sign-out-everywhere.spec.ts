// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Signing out ends the account's sessions on every device.
 *
 * Each test uses an account of its own: signing out the worker's shared
 * clinician would sign every other spec's session out with it.
 */

import { expect, test } from "@playwright/test"
import { createEmulatorUser, signInTokens } from "../fixtures/api"
import { signInAs } from "../fixtures/freshPractice"
import { BACKEND_URL } from "../fixtures/stack"

const PASSWORD = "Correct-Horse-Battery-9"

function freshEmail(testName: string): string {
  return `sign-out-${testName}-${Date.now()}@example.invalid`
}

function meStatus(idToken: string): Promise<Response> {
  return fetch(`${BACKEND_URL}/api/users/me/status`, {
    headers: { Authorization: `Bearer ${idToken}` },
  })
}

/** Revocation is kept to the second: a token issued in the same second stays valid. */
function nextSecond(): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, 1100))
}

test("signing out refuses the other device's tokens", async () => {
  const email = freshEmail("api")
  await createEmulatorUser(email, PASSWORD)
  const otherDevice = await signInTokens(email, PASSWORD)
  const thisDevice = await signInTokens(email, PASSWORD)
  expect((await meStatus(otherDevice.idToken)).status, "before sign-out").toBe(200)
  await nextSecond()

  const signOut = await fetch(`${BACKEND_URL}/api/auth/sign-out`, {
    method: "POST",
    headers: { Authorization: `Bearer ${thisDevice.idToken}` },
  })
  expect(signOut.status, "sign-out").toBe(204)

  // The auth emulator still refreshes a revoked refresh token, so only the ID
  // token's refusal can be checked on this stack.
  expect((await meStatus(otherDevice.idToken)).status, "the other device's ID token").toBe(401)
})

test("Sign out in the account menu signs the account out everywhere", async ({ browser }) => {
  const email = freshEmail("menu")
  const { page, context } = await signInAs(browser, email, PASSWORD)
  try {
    const otherDevice = await signInTokens(email, PASSWORD)
    await nextSecond()

    const signOutCall = page.waitForResponse(
      (response) => new URL(response.url()).pathname === "/api/auth/sign-out",
    )
    await page.getByRole("button", { name: "Open user menu" }).click()
    await page.getByRole("button", { name: "Sign out" }).click()
    expect((await signOutCall).status(), "sign-out call").toBe(204)
    await expect(page).toHaveURL(/\/login$/)

    expect((await meStatus(otherDevice.idToken)).status, "the other device's ID token").toBe(401)
  } finally {
    await context.close()
  }
})
