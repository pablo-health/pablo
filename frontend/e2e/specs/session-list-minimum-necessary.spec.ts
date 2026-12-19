// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The notes-to-sign list carries what its rows show and nothing more: the
 * visit's transcript and note reach the browser only when the clinician
 * opens that visit.
 *
 * Catches a list response that starts sending note bodies or transcripts
 * again, and a detail page that stops fetching them.
 */

import { expect, test } from "../fixtures/auth"
import { givePatient } from "../fixtures/scenarios"

const PHRASE = "the garden needs watering on Thursdays"

type Session = { id: string; status: string }

test("the session list sends no transcript or note; opening a visit does", async ({
  api,
  signedInPage: page,
}) => {
  const patient = await givePatient(api)
  const session = await api.post<Session>("/api/sessions/schedule", {
    patient_id: patient.id,
    scheduled_at: new Date().toISOString(),
    source: "companion",
    video_platform: "zoom",
  })
  await api.patch(`/api/sessions/${session.id}/status`, { status: "in_progress" })
  await api.patch(`/api/sessions/${session.id}/status`, { status: "recording_complete" })
  await api.post(`/api/sessions/${session.id}/transcript`, {
    format: "txt",
    content: `[00:00:05] Client: I keep forgetting that ${PHRASE}.`,
  })
  await expect
    .poll(async () => (await api.get<Session>(`/api/sessions/${session.id}`)).status, {
      timeout: 30_000,
    })
    .toBe("pending_review")

  const isGet = (path: string) => (response: { url(): string; request(): { method(): string } }) =>
    new URL(response.url()).pathname === path && response.request().method() === "GET"

  const listed = page.waitForResponse(isGet("/api/sessions"))
  await page.goto("/dashboard/sessions")
  const list = await (await listed).text()
  expect(list).toContain(session.id)
  expect(list).not.toContain(PHRASE)

  const opened = page.waitForResponse(isGet(`/api/sessions/${session.id}`))
  await page.getByRole("button", { name: new RegExp(patient.first_name) }).first().click()
  expect(await (await opened).text()).toContain(PHRASE)
  await expect(page.getByTestId("session-note")).toBeVisible()
})
