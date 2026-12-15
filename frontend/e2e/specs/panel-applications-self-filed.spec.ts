// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * A clinician adds a panel application she filed herself, and updates it.
 *
 * The component tests cover each state; what only the stack shows is the
 * round trip: the form's dates and status reach the API, survive a reload,
 * and a row an operator filed stays read-only in the browser and at the API.
 *
 * Its own practice ("panels"), because the shared clinician's credentialing
 * screen changes once any application exists, and other specs read it.
 * Operator rows are written by a surface outside this repo, so the spec
 * seeds one with SQL.
 */

import { execFileSync } from "node:child_process"
import { fileURLToPath } from "node:url"

import { ApiError } from "../fixtures/api"
import { expect, test } from "../fixtures/auth"
import { signInToFreshPractice } from "../fixtures/freshPractice"

const COMPOSE_FILE = fileURLToPath(new URL("../../../docker-compose.e2e.yml", import.meta.url))
const PRACTICE_ID = "e2e-fresh-panels"
const CREDENTIALING = "/dashboard/billing/setup/credentialing"
const APPLICATIONS = "/api/credentialing/panel-applications"

interface Application {
  id: string
  payer_name: string | null
  status: string
  filed_by: string
}

/** Run SQL against the stack's database as one transaction. */
function sql(statement: string): string {
  return execFileSync(
    "docker",
    [
      "compose",
      "-f",
      COMPOSE_FILE,
      "exec",
      "-T",
      "postgres",
      "psql",
      "-U",
      "pablo",
      "-d",
      "pablo",
      "-v",
      "ON_ERROR_STOP=1",
      "-tAc",
      statement,
    ],
    { encoding: "utf8" },
  ).trim()
}

/** As her, so the table's row security accepts the write. */
function asHer(userId: string, statement: string): string {
  return sql(`SELECT set_config('app.current_user_id', '${userId}', true); ${statement}`)
}

test("she adds an application she filed, updates it, and a row filed for her stays read-only", async ({
  browser,
}) => {
  const { page, context, api } = await signInToFreshPractice(browser, "panels")
  try {
    const me = await api.get<{ id: string }>("/api/users/me")
    // A retry or a second run starts from an empty board.
    asHer(me.id, `DELETE FROM platform.panel_applications WHERE user_id = '${me.id}'`)

    const suffix = Date.now()
    const mine = await api.post<{ id: string }>("/api/payers", {
      name: `Optum ${suffix}`,
      payer_id: "87726",
    })
    const theirs = await api.post<{ id: string }>("/api/payers", {
      name: `Aetna ${suffix}`,
      payer_id: "60054",
    })
    const operatorRow = crypto.randomUUID()
    asHer(
      me.id,
      `INSERT INTO platform.panel_applications
         (id, user_id, practice_id, payer_id, status, action_owner, created_at, updated_at)
       VALUES ('${operatorRow}', '${me.id}', '${PRACTICE_ID}', '${theirs.id}',
               'in_review', 'pablo', now(), now())`,
    )

    await page.goto(CREDENTIALING)
    await page.getByRole("button", { name: "Add an application" }).click()
    const dialog = page.getByRole("dialog")
    await dialog.getByLabel("Insurance company").selectOption({ label: `Optum ${suffix}` })
    await dialog.getByLabel("Where it stands").selectOption({ label: "Filed" })
    await dialog.getByLabel("Date you filed").fill("2026-12-06")
    await dialog.getByLabel("Follow up on").fill("2099-01-10")
    await dialog.getByLabel(/their reference number/i).fill("OPT-88231")
    await dialog.getByRole("button", { name: "Save" }).click()
    await expect(dialog).toHaveCount(0)

    const tracking = page.locator("section", {
      has: page.getByRole("heading", { name: "What you’re tracking" }),
    })
    await expect(tracking.getByText(`Optum ${suffix}`)).toBeVisible({ timeout: 15_000 })
    await expect(tracking.getByText("Reference OPT-88231")).toBeVisible()

    await page.getByRole("button", { name: `Update Optum ${suffix}` }).click()
    await dialog.getByLabel("Where it stands").selectOption({ label: "With the payer" })
    await dialog.getByRole("button", { name: "Save" }).click()
    await expect(dialog).toHaveCount(0)

    await page.reload()
    const myRow = page.locator("li", { hasText: `Optum ${suffix}` })
    await expect(myRow).toContainText("With the payer", { timeout: 15_000 })
    await expect(myRow).toContainText("You filed this")

    const listed = await api.get<{ data: Application[] }>(APPLICATIONS)
    const stored = listed.data.find((app) => app.payer_name === `Optum ${suffix}`)
    expect(stored).toMatchObject({ status: "in_review", filed_by: "clinician" })

    // The row filed for her: shown, read-only on screen and at the API.
    const operatorCard = page.locator("li", { hasText: `Aetna ${suffix}` })
    await expect(operatorCard).toContainText("Filed by Pablo")
    await expect(operatorCard.getByRole("button")).toHaveCount(0)
    const refusal = await api.patch(`${APPLICATIONS}/${operatorRow}`, { status: "effective" }).then(
      () => null,
      (error: unknown) => error,
    )
    expect(refusal).toBeInstanceOf(ApiError)
    expect((refusal as ApiError).status).toBe(403)
  } finally {
    await context.close()
  }
})
