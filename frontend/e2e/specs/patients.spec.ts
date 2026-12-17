// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Patient management, end to end: the list, search, create / edit / delete
 * through the dialogs, form validation, and navigation to the detail page.
 * Runs as a signed-in clinician against the compose stack.
 */

import type { Page } from "@playwright/test"
import { test, expect } from "../fixtures/auth"
import { chartMenuLink, openChartDetails } from "../fixtures/chart"
import { givePatient } from "../fixtures/scenarios"

async function openPatients(page: Page): Promise<void> {
  await page.goto("/dashboard/patients")
  await expect(page.getByRole("heading", { name: /clients/i })).toBeVisible()
}

/**
 * With the portal on (as it is on this stack), saving a new client runs on
 * to what they should do next. These specs are about the record itself, so
 * they answer "not now"; new-client-intake.spec.ts walks the step.
 */
async function skipNextStep(page: Page): Promise<void> {
  await page.getByTestId("new-client-next-step").getByRole("button", { name: "Not now" }).click()
  await expect(page.getByRole("dialog")).not.toBeVisible({ timeout: 5000 })
}

/** The list shows a page at a time, so a spec finds its client by searching. */
async function searchFor(page: Page, name: string): Promise<void> {
  await page.getByPlaceholder(/search clients/i).fill(name)
}

async function createPatientViaDialog(page: Page, firstName: string, lastName: string): Promise<void> {
  await page.getByRole("button", { name: /add client/i }).click()
  await page.getByLabel(/first name/i).fill(firstName)
  await page.getByLabel(/last name/i).fill(lastName)
  await page.getByRole("button", { name: /create client/i }).click()
  await skipNextStep(page)
  await searchFor(page, firstName)
}

test.describe("Patient Management", () => {
  test.beforeEach(async ({ signedInPage }) => {
    await openPatients(signedInPage)
  })

  test.describe("Patient List", () => {
    test("displays patient table with data", async ({ signedInPage: page, api }) => {
      await givePatient(api)
      await openPatients(page)

      await expect(page.getByRole("table")).toBeVisible()
      await expect(page.getByRole("columnheader", { name: /name/i })).toBeVisible()
      await expect(page.getByRole("columnheader", { name: /email/i })).toBeVisible()
      await expect(page.getByRole("columnheader", { name: /phone/i })).toBeVisible()
      await expect(page.getByRole("columnheader", { name: /status/i })).toBeVisible()
      await expect(page.getByRole("columnheader", { name: /sessions/i }).first()).toBeVisible()
      await expect(page.getByRole("columnheader", { name: "Next Session" })).toBeVisible()
    })

    test("shows empty state or patients", async ({ signedInPage: page }) => {
      const emptyMessage = page.getByText(/no clients yet/i)
      const rows = page.locator("table tbody tr")

      const isEmpty = await emptyMessage.isVisible().catch(() => false)
      const hasData = (await rows.count()) > 0

      expect(isEmpty || hasData).toBeTruthy()
    })

    test("displays Add Patient button", async ({ signedInPage: page }) => {
      await expect(page.getByRole("button", { name: /add client/i })).toBeVisible()
    })
  })

  test.describe("Search Functionality", () => {
    test("renders search input", async ({ signedInPage: page }) => {
      await expect(page.getByPlaceholder(/search clients/i)).toBeVisible()
    })

    test("filters patients by search term", async ({ signedInPage: page, api }) => {
      const smith = await givePatient(api, { last_name: "Smith" })
      const other = await givePatient(api, { last_name: "Jones" })
      await openPatients(page)

      await page.getByPlaceholder(/search clients/i).fill("Smith")

      await expect(page.getByText(`${smith.first_name} Smith`)).toBeVisible()
      await expect(page.getByText(`${other.first_name} Jones`)).not.toBeVisible()
    })

    test("matches part of a first or a last name, in any case", async ({ signedInPage: page, api }) => {
      const tag = Date.now().toString(36)
      const byFirst = await givePatient(api, { first_name: `Marigold${tag}`, last_name: "Ames" })
      const byLast = await givePatient(api, { first_name: "Theo", last_name: `Quillfeather${tag}` })
      await openPatients(page)
      const search = page.getByPlaceholder(/search clients/i)

      await search.fill(`rigold${tag}`.toUpperCase())
      await expect(page.getByText(`${byFirst.first_name} Ames`)).toBeVisible()
      await expect(page.getByText(`Theo ${byLast.last_name}`)).not.toBeVisible()

      await search.fill(`feather${tag}`)
      await expect(page.getByText(`Theo ${byLast.last_name}`)).toBeVisible()
      await expect(page.getByText(`${byFirst.first_name} Ames`)).not.toBeVisible()
    })

    test("shows no results message for non-existent name", async ({ signedInPage: page }) => {
      await page.getByPlaceholder(/search clients/i).fill("NonexistentPatientName12345")

      await expect(page.getByText(/no clients found matching your search/i)).toBeVisible()
    })
  })

  test.describe("Create Patient Flow", () => {
    test("opens create patient dialog", async ({ signedInPage: page }) => {
      await page.getByRole("button", { name: /add client/i }).click()

      await expect(page.getByRole("dialog")).toBeVisible()
      await expect(page.getByRole("heading", { name: /add client/i })).toBeVisible()
    })

    test("validates required fields", async ({ signedInPage: page }) => {
      await page.getByRole("button", { name: /add client/i }).click()
      await page.getByRole("button", { name: /create client/i }).click()

      await expect(page.getByText(/first name is required/i)).toBeVisible()
      await expect(page.getByText(/last name is required/i)).toBeVisible()
    })

    test("creates patient with required fields only", async ({ signedInPage: page }) => {
      const timestamp = Date.now()
      await createPatientViaDialog(page, `Test-${timestamp}`, "Patient")

      await expect(page.getByText(`Test-${timestamp} Patient`)).toBeVisible()
    })

    test("creates patient with all fields", async ({ signedInPage: page }) => {
      await page.getByRole("button", { name: /add client/i }).click()

      const timestamp = Date.now()
      await page.getByLabel(/first name/i).fill(`John-${timestamp}`)
      await page.getByLabel(/last name/i).fill("Doe")
      await page.getByLabel(/email/i).fill(`john${timestamp}@example.com`)
      await page.getByLabel(/phone/i).fill("(555) 123-4567")
      await page.getByLabel(/date of birth/i).fill("1985-03-15")

      await page.getByRole("combobox", { name: /status/i }).click()
      await page.getByRole("option", { name: "Active", exact: true }).click()

      await page.getByRole("button", { name: /create client/i }).click()
      await skipNextStep(page)
      await searchFor(page, `John-${timestamp}`)

      await expect(page.getByText(`John-${timestamp} Doe`)).toBeVisible()
      await expect(page.getByText(`john${timestamp}@example.com`)).toBeVisible()
    })

    test("validates email format", async ({ signedInPage: page }) => {
      await page.getByRole("button", { name: /add client/i }).click()

      await page.getByLabel(/first name/i).fill("Test")
      await page.getByLabel(/last name/i).fill("Patient")
      const emailInput = page.getByLabel(/email/i)
      await emailInput.fill("invalid-email")

      await page.getByRole("button", { name: /create client/i }).click()

      // The field is type="email": the browser refuses the submit and reports
      // the format problem itself, before the form's own validator runs.
      expect(await emailInput.evaluate((el: HTMLInputElement) => el.validity.valid)).toBe(false)
      await expect(page.getByRole("dialog")).toBeVisible()
    })

    test("validates phone number length", async ({ signedInPage: page }) => {
      await page.getByRole("button", { name: /add client/i }).click()

      await page.getByLabel(/first name/i).fill("Test")
      await page.getByLabel(/last name/i).fill("Patient")
      await page.getByLabel(/phone/i).fill("123")

      await page.getByRole("button", { name: /create client/i }).click()

      await expect(page.getByText(/phone must be at least 10 digits/i)).toBeVisible()
    })

    test("allows changing status dropdown", async ({ signedInPage: page }) => {
      await page.getByRole("button", { name: /add client/i }).click()

      await page.getByRole("combobox", { name: /status/i }).click()

      await expect(page.getByRole("option", { name: "Active", exact: true })).toBeVisible()
      await expect(page.getByRole("option", { name: "Inactive", exact: true })).toBeVisible()
      await expect(page.getByRole("option", { name: "On Hold", exact: true })).toBeVisible()

      await page.getByRole("option", { name: /inactive/i }).click()

      await expect(page.getByRole("combobox", { name: /status/i })).toContainText(/inactive/i)
    })

    test("cancels creation without saving", async ({ signedInPage: page }) => {
      await page.getByRole("button", { name: /add client/i }).click()

      await page.getByLabel(/first name/i).fill("Test")
      await page.getByLabel(/last name/i).fill("Canceled")

      await page.getByRole("button", { name: /cancel/i }).click()

      await expect(page.getByRole("dialog")).not.toBeVisible()
      await expect(page.getByText("Test Canceled")).not.toBeVisible()
    })
  })

  test.describe("Edit Patient Flow", () => {
    test("opens edit dialog with pre-filled data", async ({ signedInPage: page }) => {
      const timestamp = Date.now()
      await createPatientViaDialog(page, `Edit-${timestamp}`, "Test")

      const row = page.locator("tr", { hasText: `Edit-${timestamp}` })
      await row.locator("button").first().click()

      await expect(page.getByRole("dialog")).toBeVisible()
      await expect(page.getByRole("heading", { name: /edit client/i })).toBeVisible()
      await expect(page.getByLabel(/first name/i)).toHaveValue(`Edit-${timestamp}`)
      await expect(page.getByLabel(/last name/i)).toHaveValue("Test")
    })

    test("updates patient information", async ({ signedInPage: page }) => {
      const timestamp = Date.now()
      await createPatientViaDialog(page, `Update-${timestamp}`, "Original")

      const row = page.locator("tr", { hasText: `Update-${timestamp}` })
      await row.locator("button").first().click()

      await page.getByLabel(/last name/i).clear()
      await page.getByLabel(/last name/i).fill("Updated")
      await page.getByLabel(/email/i).fill(`updated${timestamp}@example.com`)

      await page.getByRole("button", { name: /update client/i }).click()
      await expect(page.getByRole("dialog")).not.toBeVisible({ timeout: 5000 })

      await expect(page.getByText(`Update-${timestamp} Updated`)).toBeVisible()
      await expect(page.getByText(`updated${timestamp}@example.com`)).toBeVisible()
    })
  })

  test("Clients in the sidebar opens the client list", async ({ signedInPage: page }) => {
    await page.goto("/dashboard")
    await page
      .getByRole("navigation", { name: "Main navigation" })
      .getByRole("link", { name: "Clients", exact: true })
      .click()
    await expect(page).toHaveURL(/\/dashboard\/patients$/)
    await expect(page.getByRole("heading", { name: /^clients$/i })).toBeVisible()
  })

  test("the row's pencil is labelled with the client's name and opens Edit Client", async ({
    signedInPage: page,
    api,
  }) => {
    const patient = await givePatient(api)
    await openPatients(page)
    await searchFor(page, patient.first_name)
    await page
      .getByRole("button", { name: `Edit client ${patient.first_name} ${patient.last_name}` })
      .click()
    await expect(page.getByRole("heading", { name: "Edit Client" })).toBeVisible()
    await expect(page.getByLabel(/first name/i)).toHaveValue(patient.first_name)
  })

  test("adding a client asks for no diagnosis; one is added on the chart's list", async ({
    signedInPage: page,
  }) => {
    const timestamp = Date.now()
    await page.getByRole("button", { name: /add client/i }).click()
    await expect(page.getByRole("dialog").getByLabel(/diagnosis/i)).toHaveCount(0)
    await page.getByLabel(/first name/i).fill(`Dx-${timestamp}`)
    await page.getByLabel(/last name/i).fill("Client")
    await page.getByRole("button", { name: /create client/i }).click()
    await skipNextStep(page)
    await searchFor(page, `Dx-${timestamp}`)

    await page.getByText(`Dx-${timestamp} Client`).click()
    await openChartDetails(page)
    await expect(page.getByTestId("chart-diagnoses")).toHaveText("Diagnoses:None recorded")

    await chartMenuLink(page, /Problems/).click()
    const form = page.getByRole("form", { name: "Add a diagnosis" })
    await form.getByLabel("Diagnosis").fill("Adjustment disorder")
    await form.getByLabel("ICD-10 code").fill("F43.20")
    await form.getByRole("button", { name: "Add" }).click()
    await expect(
      page.getByTestId("problem-row").filter({ hasText: "Adjustment disorder" }),
    ).toContainText("F43.20Active")
    await expect(page.getByTestId("chart-diagnoses")).toHaveText(
      "Diagnoses:Adjustment disorder (F43.20)",
    )
  })

  test.describe("Archive and reactivate", () => {
    test("the client list offers no Delete or Archive on a row", async ({ signedInPage: page }) => {
      const timestamp = Date.now()
      await createPatientViaDialog(page, `Row-${timestamp}`, "Kept")

      const row = page.locator("tr", { hasText: `Row-${timestamp}` })
      await expect(row.getByRole("button", { name: /edit client/i })).toBeVisible()
      await expect(row.getByRole("button", { name: /delete|archive/i })).toHaveCount(0)
    })

    test("cancelling the archive keeps the chart", async ({ signedInPage: page }) => {
      const timestamp = Date.now()
      await createPatientViaDialog(page, `Keep-${timestamp}`, "Me")
      await page.getByText(`Keep-${timestamp} Me`).click()

      await page.getByRole("button", { name: "Edit", exact: true }).click()
      await page.getByRole("dialog").getByRole("button", { name: "Archive client" }).click()
      const confirm = page.getByRole("dialog")
      await expect(confirm.getByRole("heading", { name: "Archive Client" })).toBeVisible()
      await confirm.getByRole("button", { name: "Cancel" }).click()

      await expect(page.getByRole("dialog")).not.toBeVisible()
      await expect(page.getByRole("heading", { name: `Keep-${timestamp} Me` })).toBeVisible()
    })

    test("archive from the chart needs the last name, then the client reactivates from Archived", async ({
      signedInPage: page,
    }) => {
      const timestamp = Date.now()
      const first = `Archive-${timestamp}`
      await createPatientViaDialog(page, first, "Rivera")
      await page.getByText(`${first} Rivera`).click()

      await page.getByRole("button", { name: "Edit", exact: true }).click()
      await page.getByRole("dialog").getByRole("button", { name: "Archive client" }).click()
      const confirm = page.getByRole("dialog")
      await expect(confirm).toContainText("you can reactivate them from Archived at any time")

      await confirm.getByRole("checkbox", { name: /retention obligations/i }).check()
      await confirm.getByLabel(/to confirm/i).fill("Rivers")
      await confirm.getByRole("button", { name: "Archive", exact: true }).click()
      await expect(confirm.getByRole("alert")).toHaveText(
        "The name you typed doesn't match. Type Rivera to confirm.",
      )

      await confirm.getByLabel(/to confirm/i).fill("Rivera")
      await confirm.getByRole("button", { name: "Archive", exact: true }).click()
      await expect(page).toHaveURL(/\/dashboard\/patients$/)
      await expect(page.getByText(`${first} Rivera`)).toHaveCount(0)

      await page.getByRole("tab", { name: "Archived" }).click()
      await page
        .getByRole("button", { name: new RegExp(`reactivate client ${first} Rivera`, "i") })
        .click()
      await expect(page.getByText(`Reactivated ${first} Rivera.`)).toBeVisible()

      await page.getByRole("tab", { name: "Active" }).click()
      await searchFor(page, first)
      const row = page.locator("tr", { hasText: `${first} Rivera` })
      await expect(row).toBeVisible()
      await expect(row.getByTestId("archived-badge")).toHaveCount(0)
    })
  })

  test("Active shows a page of 25; an archived client is listed in Archived and found by search", async ({
    signedInPage: page,
    api,
  }) => {
    for (let i = 0; i < 30; i++) await givePatient(api)
    // Sorts ahead of every other client, so on page one if it were active.
    const archived = await givePatient(api, {
      first_name: "Wren",
      last_name: `Aaarchived${Date.now().toString(36)}`,
    })
    const name = `Wren ${archived.last_name}`
    await api.request("DELETE", `/api/patients/${archived.id}`, {
      acknowledged_retention_obligation: true,
    })
    await openPatients(page)

    await expect(page.getByRole("tab", { name: "Active" })).toHaveAttribute("aria-selected", "true")
    await expect(page.locator("table tbody tr")).toHaveCount(25)
    await expect(page.getByRole("button", { name: "Next" })).toBeVisible()
    await expect(page.getByText(name)).toHaveCount(0)

    await page.getByRole("tab", { name: "Archived" }).click()
    await expect(page).toHaveURL(/\/dashboard\/patients\?view=archived$/)
    await expect(page.getByRole("button", { name: `Reactivate client ${name}` })).toBeVisible()

    await page.getByRole("tab", { name: "Active" }).click()
    await expect(page).toHaveURL(/\/dashboard\/patients$/)
    await searchFor(page, archived.last_name)
    const row = page.locator("tr", { hasText: name })
    await expect(row.getByTestId("archived-badge")).toHaveText("Archived")
    await expect(row.getByRole("button", { name: `Reactivate client ${name}` })).toBeVisible()
  })

  test.describe("Patient Detail Navigation", () => {
    test("navigates to patient detail page when row is clicked", async ({ signedInPage: page }) => {
      const timestamp = Date.now()
      await createPatientViaDialog(page, `Detail-${timestamp}`, "View")

      await page.getByText(`Detail-${timestamp} View`).click()

      await expect(page).toHaveURL(/\/dashboard\/patients\/[a-z0-9-]+/)
      await expect(page.getByRole("heading", { name: `Detail-${timestamp} View` })).toBeVisible()
    })

    test("the chart menu leads back to all clients", async ({ signedInPage: page }) => {
      const timestamp = Date.now()
      await createPatientViaDialog(page, `Back-${timestamp}`, "Test")
      await page.getByText(`Back-${timestamp} Test`).click()

      await chartMenuLink(page, "All clients").click()

      await expect(page).toHaveURL(/\/dashboard\/patients$/)
      await expect(page.getByRole("heading", { name: /^clients$/i })).toBeVisible()
    })
  })

  test.describe("Status Badge Display", () => {
    test("displays different status badges correctly", async ({ signedInPage: page }) => {
      const statuses = { active: "Active", inactive: "Inactive", on_hold: "On Hold" }

      for (const [status, label] of Object.entries(statuses)) {
        await page.getByRole("button", { name: /add client/i }).click()
        const timestamp = Date.now()
        await page.getByLabel(/first name/i).fill(`Status-${status}-${timestamp}`)
        await page.getByLabel(/last name/i).fill("Test")

        await page.getByRole("combobox", { name: /status/i }).click()
        await page.getByRole("option", { name: label, exact: true }).click()

        await page.getByRole("button", { name: /create client/i }).click()
        await skipNextStep(page)
        await searchFor(page, `Status-${status}-${timestamp}`)

        const row = page.locator("tr", { hasText: `Status-${status}-${timestamp}` })
        await expect(row.getByText(status.replace("_", " "), { exact: true })).toBeVisible()
      }
    })
  })
})
