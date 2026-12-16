// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * A form with sections, walked as parts.
 *
 * The unit tests pin the walk against fixtures. This spec is for the part
 * they cannot reach: that a form published through the builder, with its
 * sections stored and served by the real API, reaches the patient as named
 * parts — a section is never a screen of its own, the count stays inside
 * the part, the review screen groups answers by part, and the server takes
 * the form in at the end. It also walks the two things that used to make a
 * part's count wrong: a block of instructions, which leads into the next
 * question rather than taking a screen of its own, and a follow-up a rule
 * opens, which must not grow the part's total under the patient. At a
 * phone's width, the text on each screen meets AA contrast.
 */

import { expectReadableContrast } from "../fixtures/accessibility"
import { expect, test } from "../fixtures/auth"
import type { ApiClient } from "../fixtures/api"
import { givePortalInvitation, openPortalSection, signInToPortal } from "../fixtures/portal"
import { givePatient } from "../fixtures/scenarios"

interface IntakeVersion {
  id: string
  published_at: string | null
}

interface IntakeTemplate {
  id: string
  versions: IntakeVersion[]
}

interface Assignment {
  id: string
  status: string
}

const MEDICAL = "Medical history"
const SUBSTANCE = "Substance use"
const CONDITIONS = "Do you have any ongoing health conditions?"
const MEDICINES = "Which medicines do you take?"
const DRINK = "Do you drink alcohol?"
const HOW_MUCH = "About how many drinks in a week?"
const SMOKE = "Do you smoke?"
const NOTE = "The next question is about anything you take regularly."

/**
 * Publish a form of two sections: a medical part with instructions before
 * its second question, and a substance part whose first question opens a
 * follow-up.
 */
async function publishSectionedForm(api: ApiClient): Promise<string> {
  const template = await api.post<IntakeTemplate>("/api/intake/templates", {
    name: `Health and habits ${Date.now().toString(36)}`,
  })
  const draftId = template.versions[0].id

  await api.put(`/api/intake/templates/${template.id}/versions/${draftId}/items`, {
    items: [
      { key: "medical_part", item_type: "section", label: null, config: { title: MEDICAL } },
      { key: "conditions", item_type: "free_text", label: CONDITIONS, config: {} },
      {
        key: "medicines_note",
        item_type: "instructions",
        label: null,
        config: { body_markdown: NOTE },
      },
      { key: "medicines", item_type: "free_text", label: MEDICINES, config: {} },
      { key: "substance_part", item_type: "section", label: null, config: { title: SUBSTANCE } },
      { key: "drink", item_type: "yes_no", label: DRINK, config: {} },
      {
        key: "how_much",
        item_type: "free_text",
        label: HOW_MUCH,
        config: { visible_when: { item_key: "drink", op: "eq", value: true } },
      },
      { key: "smoke", item_type: "yes_no", label: SMOKE, config: {} },
    ],
  })

  const published = await api.post<IntakeVersion>(
    `/api/intake/templates/${template.id}/versions/${draftId}/publish`,
  )
  expect(published.published_at).not.toBeNull()
  return published.id
}

test("a form's sections are walked as named parts", async ({ api, page }) => {
  const stamp = Date.now().toString(36)
  const email = `parts-${stamp}@example.com`
  const phone = `+1555${`${Date.now()}`.slice(-7)}`

  const patient = await givePatient(api, { email, phone, date_of_birth: "1987-02-14" })
  const assignment = await api.post<Assignment>(`/api/patients/${patient.id}/intake-assignments`, {
    version_id: await publishSectionedForm(api),
  })

  await page.setViewportSize({ width: 390, height: 844 })
  await signInToPortal(page, await givePortalInvitation(api, patient.id, email, phone))
  await openPortalSection(page, "forms")
  const row = page.getByTestId(`forms-list-row-${assignment.id}`)

  await test.step("the list counts the form in parts, under the practice's name", async () => {
    await expect(row.getByTestId("forms-list-state")).toHaveText("2 parts")
    await expect(row.getByTestId("forms-list-title")).toContainText("Forms from")
    await expect(row).not.toContainText("Health and habits")
    await expectReadableContrast(page)
  })

  await row.getByTestId("forms-list-open").click()

  await test.step("the first part opens on its first question, not on its heading", async () => {
    await expect(page.getByRole("heading", { name: CONDITIONS })).toBeVisible()
    await expect(page.getByTestId("forms-item-section")).toHaveCount(0)
    await expect(page.getByTestId("forms-part-count")).toHaveText("Part 1 of 2")
    // A part of questions says so before its name.
    await expect(page.getByTestId("forms-part-verb")).toHaveText("Answer:")
    await expect(page.getByTestId("forms-part-title")).toHaveText(MEDICAL)
    await expect(page.getByTestId("forms-progress")).toHaveText("1 of 2")
    await expectReadableContrast(page)

    await page.getByTestId("forms-free-text").fill("Asthma.")
    await page.getByTestId("forms-continue").click()

    // The instructions sit above the question they lead into: no screen of
    // their own, and no Continue press that collects nothing.
    await expect(page.getByRole("heading", { name: MEDICINES })).toBeVisible()
    await expect(page.getByTestId("forms-item-instructions")).toHaveText(NOTE)
    await expect(page.getByTestId("forms-progress")).toHaveText("2 of 2")
    await page.getByTestId("forms-free-text").fill("An inhaler when I need it.")
    await page.getByTestId("forms-continue").click()
  })

  await test.step("the next section is the next part, with its own count", async () => {
    await expect(page.getByRole("heading", { name: DRINK })).toBeVisible()
    await expect(page.getByTestId("forms-item-section")).toHaveCount(0)
    await expect(page.getByTestId("forms-part-count")).toHaveText("Part 2 of 2")
    await expect(page.getByTestId("forms-part-title")).toHaveText(SUBSTANCE)
    await expect(page.getByTestId("forms-progress")).toHaveText("1 of 2")

    await page.getByTestId("forms-yes-no").getByText("Yes", { exact: true }).click()
    await page.getByTestId("forms-continue").click()
  })

  await test.step("a follow-up keeps the part's total and its question's number, and says it is one", async () => {
    await expect(page.getByRole("heading", { name: HOW_MUCH })).toBeVisible()
    await expect(page.getByTestId("forms-part-title")).toHaveText(SUBSTANCE)
    await expect(page.getByTestId("forms-progress")).toHaveText("1 of 2 · Follow-up")
    await page.getByTestId("forms-free-text").fill("Three or four.")
    await page.getByTestId("forms-continue").click()

    await expect(page.getByRole("heading", { name: SMOKE })).toBeVisible()
    await expect(page.getByTestId("forms-progress")).toHaveText("2 of 2")
    await page.getByTestId("forms-yes-no").getByText("No", { exact: true }).click()
    await page.getByTestId("forms-continue").click()
  })

  await test.step("the review screen groups answers by part, and the form goes in", async () => {
    const review = page.getByTestId("forms-review")
    await expect(review).toBeVisible()
    await expect(review.getByTestId("forms-review-part-title")).toHaveText([MEDICAL, SUBSTANCE])

    const parts = review.getByTestId("forms-review-part")
    await expect(parts.nth(0)).toContainText(CONDITIONS)
    await expect(parts.nth(0)).toContainText(MEDICINES)
    await expect(parts.nth(1)).toContainText(DRINK)
    await expect(parts.nth(1)).toContainText(HOW_MUCH)
    await expect(parts.nth(1)).toContainText(SMOKE)
    await expect(review).not.toContainText(NOTE)
    await expect(parts.nth(1)).not.toContainText(CONDITIONS)
    await expectReadableContrast(page)

    await page.getByTestId("forms-submit").click()
    await expect(page.getByTestId("forms-receipt-code")).toHaveText(/^[2-9A-HJ-NP-TV-Z]{8}$/)
    await expectReadableContrast(page)
  })
})
