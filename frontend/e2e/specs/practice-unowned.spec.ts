// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * A practice registered under no owner address is owned by the first
 * clinician to sign in, and by nobody else: a colleague can neither export it
 * nor sign its agreement, and the owner can do both.
 *
 * What only the real stack can prove: the owner is recorded by a real sign-in
 * into a practice that names no owner, and the export and agreement routes
 * judge both accounts by that record. Blank and whitespace owner addresses,
 * admins and every gate are in backend/tests/test_practice_admin_routes.py.
 *
 * In a practice of its own with two clinicians (fixtures/freshPractice.ts,
 * "unowned"), signed into owner first so the owner is never in doubt.
 */

import { ApiClient, ApiError, ensureEmulatorUser } from "../fixtures/api"
import { expect, test } from "../fixtures/auth"
import { signInToFreshPractice, type FreshPractice } from "../fixtures/freshPractice"

const COLLEAGUE = {
  email: "e2e-fresh-unowned-colleague@example.com",
  password: "E2e-fresh-unowned-colleague-password-long-enough",
}

interface Status {
  practice_name?: string
  is_practice_owner?: boolean
  is_practice_admin?: boolean
}

interface BaaStatus {
  accepted: boolean
  current_version: string
}

/** The refusal *call* ends in, as its status and error code. */
async function refusal(call: Promise<unknown>): Promise<{ status: number; code: string }> {
  try {
    await call
  } catch (error: unknown) {
    if (!(error instanceof ApiError)) throw error
    const body = JSON.parse(error.body) as { error?: { code?: string } }
    return { status: error.status, code: body.error?.code ?? "" }
  }
  throw new Error("the call was allowed")
}

let owner: FreshPractice
let colleague: ApiClient

test.beforeAll(async ({ browser }) => {
  owner = await signInToFreshPractice(browser, "unowned")
  await ensureEmulatorUser(COLLEAGUE.email, COLLEAGUE.password)
  colleague = await ApiClient.forUser(COLLEAGUE.email, COLLEAGUE.password)
})

test.afterAll(async () => {
  await owner?.context.close()
})

test("only the clinician who signed in first owns a practice with no owner address", async () => {
  const seen = await colleague.get<Status>("/api/users/me/status")
  expect(seen.practice_name, "the colleague resolves to the seeded practice").toBe(
    "Fresh Practice Unowned",
  )
  expect(seen).toMatchObject({ is_practice_owner: false, is_practice_admin: false })
  expect(await owner.api.get<Status>("/api/users/me/status")).toMatchObject({
    is_practice_owner: true,
    is_practice_admin: true,
  })

  const { current_version: version } = await owner.api.get<BaaStatus>("/api/users/me/baa-status")
  const agreement = { accepted: true, version }

  expect(await refusal(colleague.post("/api/admin/tenant-export", {}))).toEqual({
    status: 403,
    code: "NOT_PRACTICE_ADMIN",
  })
  expect(await refusal(colleague.post("/api/users/me/practice/baa/resign", agreement))).toEqual({
    status: 403,
    code: "NOT_PRACTICE_OWNER",
  })

  const signed = await owner.api.post<BaaStatus>("/api/users/me/practice/baa/resign", agreement)
  expect(signed).toMatchObject({ accepted: true, current_version: version })

  const { page } = owner
  await page.goto("/dashboard/settings/export")
  const served = page.waitForResponse(
    (response) =>
      response.url().endsWith("/api/admin/tenant-export") && response.request().method() === "POST",
  )
  const saved = page.waitForEvent("download")
  await page.getByRole("button", { name: "Export practice data" }).click()
  const [response, download] = await Promise.all([served, saved])
  expect(response.status(), `the owner's export is served (${response.status()})`).toBe(200)
  expect(download.suggestedFilename()).toBe("practice-export.zip")
})
