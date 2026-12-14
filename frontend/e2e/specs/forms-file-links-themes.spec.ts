// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * A form's file links stay readable under every theme that re-tones honey.
 *
 * The blank-form download, a sent file's View link and its Sent chip are
 * drawn in primary-800, which each theme has to re-tone. They are checked in
 * the portal and in the chart's intake review, under the theme the browser
 * remembers. Axe is narrowed to those links: the rest of each screen under
 * these themes is a separate gap.
 */

import { expectReadableContrast } from "../fixtures/accessibility"
import type { ApiClient } from "../fixtures/api"
import { expect, test } from "../fixtures/auth"
import { giveBlankForm } from "../fixtures/intake"
import { givePortalInvitation, openPortalSection, signInToPortal } from "../fixtures/portal"
import { givePatient } from "../fixtures/scenarios"
import { fixtureFile, toInputFile } from "../fixtures/upload"

const RECORDS = "Any records from a previous therapist"
const THEMES = ["dark", "high-contrast", "boring-ehr"] as const
const PORTAL_LINKS =
  '[data-testid="forms-blank-form-download"], [data-testid="forms-upload-preview"], [data-testid="forms-upload-sent"]'
const CHART_LINKS = '[data-testid="forms-upload-view"], [data-testid="forms-upload-sent"]'

async function publishRecordsForm(api: ApiClient, blankFormId: string): Promise<string> {
  const template = await api.post<{ id: string; versions: { id: string }[] }>(
    "/api/intake/templates",
    { name: `Records ${Date.now().toString(36)}` },
  )
  const draftId = template.versions[0].id
  await api.put(`/api/intake/templates/${template.id}/versions/${draftId}/items`, {
    items: [
      {
        key: "records",
        item_type: "document_request",
        label: RECORDS,
        config: { blank_form_id: blankFormId },
      },
    ],
  })
  const published = await api.post<{ id: string; published_at: string | null }>(
    `/api/intake/templates/${template.id}/versions/${draftId}/publish`,
  )
  expect(published.published_at).not.toBeNull()
  return published.id
}

for (const theme of THEMES) {
  test(`a form's file links meet AA contrast under the ${theme} theme @portal`, async ({
    api,
    page,
    request,
  }) => {
    const stamp = Date.now().toString(36)
    const email = `themed-${theme}-${stamp}@example.com`
    const phone = `+1555${`${Date.now()}`.slice(-7)}`

    await page.context().addInitScript((id) => localStorage.setItem("pablo-theme", id), theme)
    const patient = await givePatient(api, { email, phone, date_of_birth: "1987-06-03" })
    const formId = await publishRecordsForm(api, await giveBlankForm(api, request))
    const assignment = await api.post<{ id: string }>(
      `/api/patients/${patient.id}/intake-assignments`,
      { version_id: formId },
    )

    await test.step("the portal's blank-form download and the sent file's View link", async () => {
      await signInToPortal(page, await givePortalInvitation(api, patient.id, email, phone))
      await expect(page.locator("html")).toHaveAttribute("data-theme", theme)
      await openPortalSection(page, "forms")
      await page.getByTestId(`forms-list-row-${assignment.id}`).getByTestId("forms-list-open").click()
      await expect(page.getByRole("heading", { name: RECORDS })).toBeVisible()
      await expect(page.getByTestId("forms-blank-form-download")).toBeVisible()
      await page
        .getByTestId("forms-upload-input")
        .setInputFiles(toInputFile(fixtureFile("records.pdf", "application/pdf")))
      await expect(page.getByTestId("forms-upload-preview")).toBeVisible()
      await expectReadableContrast(page, PORTAL_LINKS)
      await page.getByTestId("forms-continue").click()
      await expect(page.getByTestId("forms-review")).toBeVisible()
      await page.getByTestId("forms-submit").click()
      await expect(page.getByTestId("forms-receipt-code")).toBeVisible()
    })

    await test.step("the chart's intake review of the sent file", async () => {
      const chart = await page.context().newPage()
      await chart.goto(`/dashboard/patients/${patient.id}?tab=intake`)
      await expect(chart.locator("html")).toHaveAttribute("data-theme", theme)
      await chart.getByTestId(`intake-assignment-open-${assignment.id}`).click()
      const panel = chart.getByRole("dialog").getByTestId("intake-review-panel")
      await expect(panel.getByTestId("forms-upload-view")).toBeVisible()
      await expect(panel.getByTestId("forms-upload-sent")).toBeVisible()
      await expectReadableContrast(chart, CHART_LINKS)
    })
  })
}
