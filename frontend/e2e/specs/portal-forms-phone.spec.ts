// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * A form on a phone, measured.
 *
 * jsdom has no layout, so the sizes a thumb meets are checked here: at 390px
 * every control on a question, in the portal's navigation and each Edit on
 * the review screen is at least 44px to tap. The two questions that take a
 * file are also checked for what a phone's picker is handed, and for a
 * screen reader meeting only the button that opens it. The renderers' muted
 * labels and links meet AA contrast at the same width.
 */

import AxeBuilder from "@axe-core/playwright"
import type { APIRequestContext, Locator, Page } from "@playwright/test"
import { expectReadableContrast } from "../fixtures/accessibility"
import { expect, test } from "../fixtures/auth"
import type { ApiClient } from "../fixtures/api"
import { givePortalInvitation, openPortalSection, signInToPortal } from "../fixtures/portal"
import { givePatient } from "../fixtures/scenarios"
import { fixtureFile, sendToUploadTarget, toInputFile, type UploadTarget } from "../fixtures/upload"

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
}

interface InitBlankForm {
  form_id: string
  upload: UploadTarget
}

const PHONE = { width: 390, height: 844 }
const TAP = 44

const CARD = "A photo of your insurance card"
const RECORDS = "Any records from a previous therapist"
const HEARD = "How did you hear about us?"
const BEFORE = "Have you seen a therapist before?"
const HOPES = "What would you like to work on?"
const SLEEP = "How often has trouble sleeping bothered you?"

async function publishPhoneForm(api: ApiClient, blankFormId: string): Promise<string> {
  const template = await api.post<IntakeTemplate>("/api/intake/templates", {
    name: `On a phone ${Date.now().toString(36)}`,
  })
  const draftId = template.versions[0].id

  await api.put(`/api/intake/templates/${template.id}/versions/${draftId}/items`, {
    items: [
      {
        key: "card",
        item_type: "insurance_card",
        label: CARD,
        config: { sides: "both", collect_fields: true },
      },
      {
        key: "records",
        item_type: "document_request",
        label: RECORDS,
        config: { blank_form_id: blankFormId },
      },
      {
        key: "heard",
        item_type: "single_choice",
        label: HEARD,
        config: {
          options: [
            { key: "gp", label: "My doctor" },
            { key: "search", label: "I searched for one" },
          ],
        },
      },
      { key: "before", item_type: "yes_no", label: BEFORE, config: {} },
      { key: "hopes", item_type: "free_text", label: HOPES, config: {} },
    ],
  })

  const published = await api.post<IntakeVersion>(
    `/api/intake/templates/${template.id}/versions/${draftId}/publish`,
  )
  expect(published.published_at).not.toBeNull()
  return published.id
}

/** One of the practice's own blank forms, uploaded and finalized so a question can offer it. */
async function giveBlankForm(api: ApiClient, request: APIRequestContext): Promise<string> {
  const file = fixtureFile("records.pdf", "application/pdf")
  const init = await api.post<InitBlankForm>("/api/intake/blank-forms/init", {
    title: "Release of records",
    filename: file.name,
    mime_type: file.mimeType,
    size_bytes: file.body.length,
  })
  expect(await sendToUploadTarget(request, init.upload, file)).toBeLessThan(300)
  await api.post(`/api/intake/blank-forms/${init.form_id}/finalize`)
  return init.form_id
}

/** A scale, the identity check and both file questions: the renderers with muted text or links. */
async function publishRendererForm(api: ApiClient, blankFormId: string): Promise<string> {
  const template = await api.post<IntakeTemplate>("/api/intake/templates", {
    name: `Read on a phone ${Date.now().toString(36)}`,
  })
  const draftId = template.versions[0].id

  await api.put(`/api/intake/templates/${template.id}/versions/${draftId}/items`, {
    items: [
      { key: "identity", item_type: "demographics", config: {} },
      {
        key: "sleep",
        item_type: "scale",
        label: SLEEP,
        config: { min: 0, max: 10, min_label: "Not at all", max_label: "Every night" },
      },
      { key: "card", item_type: "insurance_card", label: CARD, config: { sides: "both" } },
      {
        key: "records",
        item_type: "document_request",
        label: RECORDS,
        config: { blank_form_id: blankFormId },
      },
    ],
  })

  const published = await api.post<IntakeVersion>(
    `/api/intake/templates/${template.id}/versions/${draftId}/publish`,
  )
  expect(published.published_at).not.toBeNull()
  return published.id
}

/** Every visible control under `scope` shorter than a tap, named for the failure message. */
async function shortControls(scope: Locator): Promise<string[]> {
  return scope.evaluate((root, tap) => {
    const controls = root.querySelectorAll<HTMLElement>(
      'a, button, input:not([type="checkbox"], [type="radio"], [type="file"]), textarea, select, label:has(input)',
    )
    return Array.from(controls)
      .filter((control) => control.getClientRects().length > 0)
      .filter((control) => control.getBoundingClientRect().height < tap)
      .map((control) => {
        const name = control.dataset.testid ?? control.textContent?.trim() ?? control.tagName
        return `${name}: ${Math.round(control.getBoundingClientRect().height)}px`
      })
  }, TAP)
}

async function expectLabelledInputs(page: Page): Promise<void> {
  const { violations } = await new AxeBuilder({ page }).withRules(["label"]).analyze()
  expect(violations.map(({ nodes }) => nodes.map(({ target }) => target))).toEqual([])
}

test("a form is comfortable to tap on a phone, and its pickers offer the photo library @portal", async ({
  api,
  page,
  request,
}) => {
  const stamp = Date.now().toString(36)
  const email = `phone-${stamp}@example.com`
  const phone = `+1555${`${Date.now()}`.slice(-7)}`

  const patient = await givePatient(api, { email, phone, date_of_birth: "1990-05-03" })
  const assignment = await api.post<Assignment>(`/api/patients/${patient.id}/intake-assignments`, {
    version_id: await publishPhoneForm(api, await giveBlankForm(api, request)),
  })

  await page.setViewportSize(PHONE)
  await signInToPortal(page, await givePortalInvitation(api, patient.id, email, phone))
  await openPortalSection(page, "forms")
  const screen = page.getByTestId("forms-item-screen")

  await test.step("the portal's section links and sign-out are a tap tall", async () => {
    expect(await shortControls(page.getByTestId("portal-shell-nav"))).toEqual([])
    const signOut = await page.getByTestId("portal-shell-sign-out").boundingBox()
    expect(signOut?.height).toBeGreaterThanOrEqual(TAP)
  })

  await page.getByTestId(`forms-list-row-${assignment.id}`).getByTestId("forms-list-open").click()

  await test.step("the card question offers more than the camera, and names only its buttons", async () => {
    await expect(page.getByRole("heading", { name: CARD })).toBeVisible()
    for (const side of ["front", "back"]) {
      await expect(page.getByTestId(`forms-upload-${side}-input`)).not.toHaveAttribute("capture")
      await expect(page.getByTestId(`forms-upload-${side}-choose`)).toHaveText("Choose a file")
    }
    await expect(page.getByTestId("forms-coverage-fields")).toBeVisible()
    await expectLabelledInputs(page)
    expect(await shortControls(screen)).toEqual([])
    await page
      .getByTestId("forms-upload-front-input")
      .setInputFiles(toInputFile(fixtureFile("insurance-card.png", "image/png")))
    await expect(page.getByTestId("forms-upload-front-preview")).toBeVisible()
    expect(await shortControls(screen)).toEqual([])
    await page.getByTestId("forms-continue").click()
  })

  await test.step("the document request names only its button; its download and View are a tap tall", async () => {
    await expect(page.getByRole("heading", { name: RECORDS })).toBeVisible()
    await expect(page.getByTestId("forms-blank-form-download")).toBeVisible()
    await expectLabelledInputs(page)
    expect(await shortControls(screen)).toEqual([])
    await page
      .getByTestId("forms-upload-input")
      .setInputFiles(toInputFile(fixtureFile("records.pdf", "application/pdf")))
    await expect(page.getByTestId("forms-upload-preview")).toBeVisible()
    expect(await shortControls(screen)).toEqual([])
    await page.getByTestId("forms-continue").click()
  })

  await test.step("choice rows, yes/no rows and a text box are a tap tall", async () => {
    await expect(page.getByRole("heading", { name: HEARD })).toBeVisible()
    expect(await shortControls(screen)).toEqual([])
    await page.getByTestId("forms-single-choice").getByRole("radio", { name: "My doctor" }).check()
    await page.getByTestId("forms-continue").click()

    await expect(page.getByRole("heading", { name: BEFORE })).toBeVisible()
    expect(await shortControls(screen)).toEqual([])
    await page.getByTestId("forms-yes-no").getByText("No", { exact: true }).click()
    await page.getByTestId("forms-continue").click()

    await expect(page.getByRole("heading", { name: HOPES })).toBeVisible()
    expect(await shortControls(screen)).toEqual([])
    await page.getByTestId("forms-free-text").fill("Sleeping better.")
    await page.getByTestId("forms-continue").click()
  })

  await test.step("each Edit on the review screen is a 44px square or more", async () => {
    await expect(page.getByTestId("forms-review")).toBeVisible()
    const edits = page.getByTestId("forms-review-edit")
    await expect(edits).toHaveCount(5)
    for (const edit of await edits.all()) {
      const box = await edit.boundingBox()
      expect(box?.height).toBeGreaterThanOrEqual(TAP)
      expect(box?.width).toBeGreaterThanOrEqual(TAP)
    }
    expect(await shortControls(page.getByTestId("forms-review"))).toEqual([])
  })
})

test("a question's muted labels and links meet AA contrast on a phone @portal", async ({
  api,
  page,
  request,
}) => {
  const stamp = Date.now().toString(36)
  const email = `contrast-${stamp}@example.com`
  const phone = `+1555${`${Date.now()}`.slice(-7)}`

  const patient = await givePatient(api, { email, phone, date_of_birth: "1988-02-14" })
  const formId = await publishRendererForm(api, await giveBlankForm(api, request))
  const assignment = await api.post<Assignment>(`/api/patients/${patient.id}/intake-assignments`, {
    version_id: formId,
  })

  await page.setViewportSize(PHONE)
  await signInToPortal(page, await givePortalInvitation(api, patient.id, email, phone))
  await openPortalSection(page, "forms")
  await page.getByTestId(`forms-list-row-${assignment.id}`).getByTestId("forms-list-open").click()

  await test.step("the identity check's labels and corrections note", async () => {
    await expect(page.getByTestId("forms-identity-name")).toBeVisible()
    await page.getByTestId("forms-identity-deny").click()
    await expect(page.getByTestId("forms-corrections")).toBeVisible()
    await expectReadableContrast(page)
    await page.getByTestId("forms-corrections").fill("My last name is spelled differently.")
    await page.getByTestId("forms-continue").click()
  })

  await test.step("a scale's end labels", async () => {
    await expect(page.getByRole("heading", { name: SLEEP })).toBeVisible()
    await expect(page.getByTestId("forms-scale-min-label")).toHaveText("Not at all")
    await expectReadableContrast(page)
    await page.getByTestId("forms-scale").getByText("3", { exact: true }).click()
    await page.getByTestId("forms-continue").click()
  })

  await test.step("a sent card side's View link", async () => {
    await expect(page.getByRole("heading", { name: CARD })).toBeVisible()
    await page
      .getByTestId("forms-upload-front-input")
      .setInputFiles(toInputFile(fixtureFile("insurance-card.png", "image/png")))
    await expect(page.getByTestId("forms-upload-front-preview")).toBeVisible()
    await expectReadableContrast(page)
    await page.getByTestId("forms-continue").click()
  })

  await test.step("the blank form's download and a sent document's View link", async () => {
    await expect(page.getByRole("heading", { name: RECORDS })).toBeVisible()
    await expect(page.getByTestId("forms-blank-form-download")).toBeVisible()
    await page
      .getByTestId("forms-upload-input")
      .setInputFiles(toInputFile(fixtureFile("records.pdf", "application/pdf")))
    await expect(page.getByTestId("forms-upload-preview")).toBeVisible()
    await expectReadableContrast(page)
  })
})
