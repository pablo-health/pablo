// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The portal's one-time question about email, on the real stack.
 *
 *   1. A client with an email signs in, reads the practice's edited wording,
 *      says yes, and the record's activity shows the client recorded it.
 *   2. "Decide later" records nothing, and the question is back next visit.
 *   3. A client with no email on file is never asked (fixme: PABLO-d00v).
 *
 * The 409s (stale wording, a second answer) are route facts, covered in
 * backend/tests/test_client_email_consent.py.
 */

import type { Page } from "@playwright/test"
import { expect, test } from "../fixtures/auth"
import type { ApiClient } from "../fixtures/api"
import {
  givePortalContactDetails,
  givePortalInvitation,
  redeemPortalInvitation,
  signInToPortal,
} from "../fixtures/portal"
import { givePatient } from "../fixtures/scenarios"
import { BACKEND_URL } from "../fixtures/stack"

const ASK_PATH = "/api/patient/email-consent"

interface Document {
  id: string
}

/** The practice's own email wording, published, with a line unique to this run. */
async function publishPracticeWording(api: ApiClient): Promise<string> {
  const line = `Our practice may email you about visits (${Date.now().toString(36)}).`
  const adopted = await api.post<{ document: Document }>("/api/intake/starters/email_consent", {})
  const draft = await api.post<Document>(
    `/api/intake/documents/${adopted.document.id}/new-version`,
  )
  await api.put(`/api/intake/documents/${draft.id}`, {
    title: "Email communication consent",
    body_markdown: `# Email communication consent\n\n${line}\n`,
  })
  await api.post(`/api/intake/documents/${draft.id}/publish`)
  return line
}

/** Open the portal and wait for the shell to have asked whether to show the question. */
async function waitForTheAsk(page: Page, open: () => Promise<unknown>): Promise<void> {
  const asked = page.waitForResponse(
    (r) => r.url().endsWith(ASK_PATH) && r.request().method() === "GET",
  )
  await open()
  await expect(page.getByTestId("portal-shell-active")).toBeVisible()
  await asked
}

test("a client with an email reads the practice's wording and says yes @portal", async ({
  api,
  page,
}) => {
  const line = await publishPracticeWording(api)
  const { email, phone } = givePortalContactDetails()
  const patient = await givePatient(api, { email, phone })
  const invitation = await givePortalInvitation(api, patient.id, email, phone)

  await signInToPortal(page, invitation)
  const card = page.getByTestId("portal-email-consent")
  await expect(card).toBeVisible()
  await expect(page.getByTestId("portal-email-consent-wording")).toContainText(line)

  await page.getByTestId("portal-email-consent-yes").click()
  await expect(page.getByTestId("portal-email-consent-answered")).toBeVisible()

  const activity = await api.get<{
    data: { action: string; actor_type: string; timestamp: string }[]
  }>(`/api/patients/${patient.id}/activity`)
  const recorded = activity.data.find((row) => row.action === "patient_email_consent_recorded")
  expect(recorded, "the record shows the client's answer").toBeTruthy()
  expect(recorded?.actor_type).toBe("patient")
  expect(new Date(recorded?.timestamp ?? 0).toDateString()).toBe(new Date().toDateString())

  // Answered once: the next visit does not ask again.
  await waitForTheAsk(page, () => page.reload())
  await expect(card).toHaveCount(0)
})

test("Decide later records nothing, and the question comes back @portal", async ({
  api,
  page,
}) => {
  const { email, phone } = givePortalContactDetails()
  const patient = await givePatient(api, { email, phone })
  const invitation = await givePortalInvitation(api, patient.id, email, phone)

  await signInToPortal(page, invitation)
  await page.getByTestId("portal-email-consent-later").click()
  await expect(page.getByTestId("portal-email-consent")).toHaveCount(0)

  await waitForTheAsk(page, () => page.reload())
  await expect(page.getByTestId("portal-email-consent")).toBeVisible()
  const activity = await api.get<{ data: { action: string }[] }>(
    `/api/patients/${patient.id}/activity`,
  )
  expect(activity.data.map((row) => row.action)).not.toContain("patient_email_consent_recorded")
})

// An invitation needs an address, so the client takes it off their profile, and
// that write answers 500 today (PABLO-d00v). The route test covers the rule meanwhile.
test.fixme("a client with no email on file is never asked @portal", async ({
  api,
  page,
  request,
}) => {
  const { email, phone } = givePortalContactDetails()
  const patient = await givePatient(api, { email, phone })
  const invitation = await givePortalInvitation(api, patient.id, email, phone)
  const sessionToken = await redeemPortalInvitation(request, invitation)
  const headers = { Authorization: `Bearer ${sessionToken}` }

  const cleared = await request.patch(`${BACKEND_URL}/api/patient/profile`, {
    headers,
    data: { email: null },
  })
  expect(cleared.status()).toBe(200)
  const ask = await request.get(`${BACKEND_URL}${ASK_PATH}`, { headers })
  expect(await ask.json()).toEqual({ ask: false, wording: null })

  const portal = invitation.link.split("#")[0]
  const slug = new URL(portal).pathname.split("/").filter(Boolean).pop() as string
  await page.addInitScript(
    ([key, token]) => {
      window.localStorage.setItem(
        key,
        JSON.stringify({ sessionToken: token, expiresAt: Date.now() / 1000 + 3600 }),
      )
    },
    [`pablo-portal-session:${slug}`, sessionToken] as const,
  )
  await waitForTheAsk(page, () => page.goto(portal))
  await expect(page.getByTestId("portal-email-consent")).toHaveCount(0)
})
