// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * A practice export from one Pablo install is imported into another.
 *
 * The archive is the committed, captured practice export of a synthetic
 * practice (three clients, notes by two clinicians, past, upcoming and
 * cancelled appointments, a diagnosis). It is uploaded on the import screen
 * as "A Pablo export", previewed, and imported; the API is then asked what
 * the chart holds, and undo takes it back out.
 */

import { expect, test } from "../fixtures/auth"
import {
  deletePatient,
  noteCount,
  pabloPracticeExport,
  patientsNamed,
  undoAppliedImports,
} from "../fixtures/importArchive"

const IMPORT_URL = "/dashboard/settings/import"
const SURNAMES = ["Brightwater", "Calloway", "Okafor"]

test("a Pablo practice export is previewed, imported and undone", async ({ api, signedInPage: page }) => {
  test.setTimeout(240_000)
  await undoAppliedImports(api)
  for (const surname of SURNAMES) {
    for (const leftover of await patientsNamed(api, surname)) await deletePatient(api, leftover.id)
  }

  await page.goto(IMPORT_URL)
  await page.getByLabel("A Pablo export").check()
  await expect(page.getByRole("heading", { name: "Import a Pablo export" })).toBeVisible()
  await expect(page.getByTestId("import-archive-password")).toHaveCount(0)
  await page.getByTestId("import-archive-input").setInputFiles(await pabloPracticeExport())

  // --- the preview -----------------------------------------------------------
  const summary = page.getByTestId("import-summary")
  await expect(summary).toBeVisible({ timeout: 90_000 })
  await expect(summary).toContainText("3 clients")
  await expect(summary).toContainText("3 notes")
  await expect(summary).toContainText("4 appointments")
  await expect(summary).toContainText("1 diagnosis")
  await expect(page.getByTestId("import-authors")).toContainText("Dana Reyes, Sam Ortiz")
  await expect(page.getByText("Not coming across yet")).toBeVisible()
  await expect(page.getByText(/Submitted intake forms stay in the export file/)).toBeVisible()

  // --- apply -----------------------------------------------------------------
  const importButton = page.getByRole("button", { name: "Import", exact: true })
  await expect(importButton).toBeEnabled()
  await importButton.click()
  const receipt = page.getByTestId("import-receipt")
  await expect(receipt).toBeVisible({ timeout: 90_000 })
  await expect(receipt).toContainText("Imported 3 clients and 3 notes.")
  await expect(receipt).not.toContainText("Reading the notes")

  // --- what the chart holds, read back through the API -----------------------
  const [ada] = await patientsNamed(api, "Brightwater")
  const [grace] = await patientsNamed(api, "Calloway")
  expect(ada?.date_of_birth).toBe("1988-04-12")
  expect(await noteCount(api, ada!.id)).toBe(2) // the visit's note and a phone-call note
  expect(await noteCount(api, grace!.id)).toBe(1)
  expect(await patientsNamed(api, "Okafor")).toHaveLength(1)

  // --- undo ------------------------------------------------------------------
  await undoAppliedImports(api)
  for (const surname of SURNAMES) expect(await patientsNamed(api, surname)).toEqual([])
})
