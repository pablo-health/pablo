// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * A recorded meeting drafted as a Meeting Summary: the minutes are never
 * signed, and the transcript names no clinical roles.
 *
 * Catches a meeting offered a sign step, listed as a note to sign, or shown
 * with "Therapist"/"Client" speakers.
 */

import { ApiError, type ApiClient } from "../fixtures/api"
import { expect, test } from "../fixtures/auth"
import { givePatient } from "../fixtures/scenarios"

const MEETING = [
  "[00:00:05] Therapist: Thanks for making time to talk about the referral pilot.",
  "[00:00:11] Client: Happy to. We can start in August.",
  "[00:00:18] Therapist: I'll send the agreement by Friday.",
].join("\n")

type Session = {
  id: string
  status: string
  transcript: { content: string }
  note: { id: string; requires_signature: boolean }
}
type InboxList = { data: { source_id: string }[] }

async function draftedSession(api: ApiClient, patientId: string, noteType: string) {
  const scheduled = await api.post<Session>("/api/sessions/schedule", {
    patient_id: patientId,
    scheduled_at: new Date().toISOString(),
    source: "companion",
    video_platform: "zoom",
    note_type: noteType,
  })
  await api.patch(`/api/sessions/${scheduled.id}/status`, { status: "in_progress" })
  await api.patch(`/api/sessions/${scheduled.id}/status`, { status: "recording_complete" })
  await api.post(`/api/sessions/${scheduled.id}/transcript`, { format: "txt", content: MEETING })
  await expect
    .poll(async () => (await api.get<Session>(`/api/sessions/${scheduled.id}`)).status, {
      timeout: 30_000,
    })
    .toBe("pending_review")
  return api.get<Session>(`/api/sessions/${scheduled.id}`)
}

test("meeting minutes are never signed and show neutral speakers", async ({
  api,
  signedInPage: page,
}) => {
  const patient = await givePatient(api)
  const session = await draftedSession(api, patient.id, "meeting_summary")
  expect(session.note.requires_signature).toBe(false)
  expect(session.transcript.content).toContain("Speaker 1: Thanks for making time")
  expect(session.transcript.content).not.toMatch(/Therapist|Client/)

  const refused = await api
    .post(`/api/notes/${session.note.id}/sign`, { signer_name: "Sam Ortiz" })
    .catch((error: unknown) => error)
  expect(refused).toBeInstanceOf(ApiError)
  expect((refused as ApiError).status).toBe(409)

  const toSign = await api.get<InboxList>("/api/inbox?view=open&kinds=note_to_sign")
  expect(toSign.data.map((item) => item.source_id)).not.toContain(session.id)

  await page.goto(`/dashboard/sessions/${session.id}`)
  const transcript = page.getByTestId("transcript-pane")
  await expect(transcript).toContainText("Speaker 1")
  await expect(transcript).toContainText("Speaker 2")
  await expect(transcript).not.toContainText("Therapist")
  await expect(
    page.getByRole("status", { name: "Session status: Ready", exact: true }),
  ).toBeVisible()
  await expect(page.getByRole("heading", { name: "Sign this note" })).toHaveCount(0)
  await expect(page.getByRole("button", { name: /Sign and lock/ })).toHaveCount(0)

  // A SOAP note drafted after the meeting must show, so the queue has loaded.
  const control = await givePatient(api)
  await draftedSession(api, control.id, "soap")
  await page.goto("/dashboard/sessions")
  const row = (first: string) =>
    page.getByRole("button", { name: new RegExp(`View session for .*\\b${first}\\b`) })
  await expect(row(control.first_name)).toHaveCount(1, { timeout: 15_000 })
  await expect(row(patient.first_name)).toHaveCount(0)
})
