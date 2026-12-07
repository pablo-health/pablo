// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The practice owner transfers a client to a colleague from the client's
 * chart; the colleague opens the chart, and the owner no longer can.
 *
 * What only the real stack can prove: the chart's Transfer writes the grants
 * into the practice's own schema as each clinician, and the next request of
 * each is judged by them. Adding, removing, keeping the old primary on and the
 * 404s for everyone else are in
 * tests_integration/api/test_patient_clinicians_routes.py.
 *
 * In a practice of its own with two clinicians (fixtures/freshPractice.ts,
 * "transfer"): the transfer changes who sees the client.
 */

import { expect, test } from "../fixtures/auth"
import { ApiError, type ApiClient } from "../fixtures/api"
import { signInAs, signInToFreshPractice, type FreshPractice } from "../fixtures/freshPractice"
import { givePatient } from "../fixtures/scenarios"
import { openChartDetails } from "../fixtures/chart"

const OWNER_NAME = "Dana Owner"
const COLLEAGUE_NAME = "Blair Bose"
const COLLEAGUE = {
  email: "e2e-fresh-transfer-colleague@example.com",
  password: "E2e-fresh-transfer-colleague-password-long-enough",
}

async function chartStatus(api: ApiClient, patientId: string): Promise<number> {
  return api.get(`/api/patients/${patientId}`).then(
    () => 200,
    (error: unknown) => {
      if (error instanceof ApiError) return error.status
      throw error
    },
  )
}

let owner: FreshPractice
let colleague: FreshPractice

test.beforeAll(async ({ browser }) => {
  owner = await signInToFreshPractice(browser, "transfer")
  colleague = await signInAs(browser, COLLEAGUE.email, COLLEAGUE.password)
  // The picker lists clinicians by the name they entered.
  await owner.api.patch("/api/users/me", { name: OWNER_NAME })
  await colleague.api.patch("/api/users/me", { name: COLLEAGUE_NAME })
})

test.afterAll(async () => {
  await owner?.context.close()
  await colleague?.context.close()
})

test("the owner transfers a client and the colleague opens it", async () => {
  const client = await givePatient(owner.api, { first_name: "Moving", last_name: "Client" })
  expect(await chartStatus(colleague.api, client.id), "before the transfer").toBe(404)

  const page = owner.page
  await page.goto(`/dashboard/patients/${client.id}`)
  await expect(page.getByRole("region", { name: "Notes", exact: true })).toBeVisible()
  await expect(page.getByTestId("chart-clinicians"), "folded under the overview strip").toHaveCount(0)
  await openChartDetails(page)
  const section = page.getByTestId("chart-clinicians")
  await expect(section).toContainText(OWNER_NAME)
  await section.getByRole("button", { name: "Transfer" }).click()
  await section.getByLabel("New primary clinician").selectOption({ label: COLLEAGUE_NAME })
  await section.getByLabel(`Keep ${OWNER_NAME} on as co-treating`).uncheck()
  await section.getByRole("button", { name: /^Transfer this / }).click()

  await expect.poll(() => chartStatus(colleague.api, client.id)).toBe(200)
  expect(await chartStatus(owner.api, client.id), "the owner let the client go").toBe(404)

  await colleague.page.goto(`/dashboard/patients/${client.id}`)
  await openChartDetails(colleague.page)
  await expect(colleague.page.getByText("Moving Client").first()).toBeVisible()
  const theirs = colleague.page.getByTestId("chart-clinicians")
  await expect(theirs).toContainText(`${COLLEAGUE_NAME}Primary`)
  await expect(theirs).not.toContainText(OWNER_NAME)
})
