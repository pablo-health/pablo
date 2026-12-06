// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * /api/login starts a session only from the refresh token a sign-in sends.
 *
 * Every sign-in in the product sends the ID token and the refresh token
 * together. A request with only the ID token is refused with the same 401 as
 * any other refused login, and an ordinary sign-in still gets its cookie.
 */

import { createEmulatorUser, signInTokens } from "../fixtures/api"
import { expect, test } from "../fixtures/auth"
import { BASE_URL } from "../fixtures/stack"

const REFRESH_TOKEN_HEADER = "X-Firebase-Refresh-Token"

function login(headers: Record<string, string>): Promise<Response> {
  return fetch(`${BASE_URL}/api/login`, { method: "POST", headers, redirect: "manual" })
}

test("/api/login refuses a request without the refresh token", async () => {
  const email = `login-refresh-${Date.now()}@example.invalid`
  const password = "Correct-Horse-Battery-9"
  await createEmulatorUser(email, password)
  const { idToken, refreshToken } = await signInTokens(email, password)

  const refused = await login({ Authorization: `Bearer ${idToken}` })
  expect(refused.status, "ID token alone").toBe(401)
  expect(await refused.json()).toEqual({ success: false, message: "Unauthorized" })
  expect(refused.headers.get("set-cookie"), "no session cookie").toBeNull()

  const accepted = await login({
    Authorization: `Bearer ${idToken}`,
    [REFRESH_TOKEN_HEADER]: refreshToken,
  })
  expect(accepted.status, "ID token with its refresh token").toBe(200)
  expect(accepted.headers.get("set-cookie")).toContain("AuthToken")
})

test("a signed-in browser's first auth tick still gets its session cookie", async ({
  signedInPage: page,
}) => {
  const cookieSync = page.waitForResponse(
    (response) => new URL(response.url()).pathname === "/api/login",
  )
  await page.goto("/dashboard")
  expect((await cookieSync).status(), "boot-time cookie sync").toBe(200)
  await page.goto("/dashboard/settings")
  await expect(page).toHaveURL(/\/dashboard\/settings/)
})
