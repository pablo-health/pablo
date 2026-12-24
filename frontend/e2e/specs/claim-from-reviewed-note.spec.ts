// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * A psychiatric follow-up with therapy, billed from its note: the claim's
 * first line is the E/M code the clinician's MDM review gives, and its
 * second is the psychotherapy add-on the confirmed minutes give, priced from
 * the appointment type billed as that code. Nobody types either code.
 *
 * The stack drafts through its stand-in (scripts/fake_llm.py), which writes
 * every field, so the note has a psychotherapy portion and states no code.
 */

import type { ApiClient } from "../fixtures/api"
import { expect, test } from "../fixtures/auth"
import {
  giveCoverage,
  giveInsurablePatient,
  givePracticeReadyToBill,
  givePricedType,
  giveSessionWithCodes,
} from "../fixtures/scenarios"

const VISIT_FEE_CENTS = 15000
const ADD_ON_FEE_CENTS = 9000

// A medication check, then therapy from 10:00, the client leaving at 50:00.
const VISIT = [
  "[00:00:05] Therapist: How has the medication been since the dose change?",
  "[00:03:00] Client: Better sleep, and no side effects I have noticed.",
  "[00:10:00] Therapist: Now let's get into the session work you wanted.",
  "[00:30:00] Client: I keep replaying the argument with my sister every night.",
  "[00:50:00] Client: Thank you, see you next month.",
].join("\n")

type Session = { id: string; status: string }
type Sections = Record<string, Record<string, unknown>>
type SessionNote = { note: { id: string; content: Sections } }

/**
 * A booked visit, held as a recorded psychiatric follow-up, drafted and
 * signed. `visitDetails` is the clinician's own wording of the visit's codes.
 */
async function draftedFollowUp(
  api: ApiClient,
  patientId: string,
  appointmentTypeId: string,
  { daysBack = 4, visitDetails }: { daysBack?: number; visitDetails?: string } = {},
): Promise<SessionNote["note"]> {
  // Booked as a therapy visit; the note's review is what codes the claim.
  // Days back, clear of the hours the other billing specs book.
  const startAt = new Date(Date.now() - daysBack * 24 * 60 * 60 * 1000)
  const appointment = await giveSessionWithCodes(
    api,
    patientId,
    { service_code: "90834", diagnosis_codes: ["F41.1"], appointment_type_id: appointmentTypeId },
    startAt,
  )
  // start-session takes its note inputs from the appointment, not its body.
  await api.patch(`/api/appointments/${appointment.id}`, {
    note_type: "psychiatric_follow_up",
    note_inputs: { place_of_service: "In office" },
  })
  const session = await api.post<Session>(`/api/appointments/${appointment.id}/start-session`, {
    note_type: "psychiatric_follow_up",
  })
  await api.patch(`/api/sessions/${session.id}/status`, { status: "in_progress" })
  await api.patch(`/api/sessions/${session.id}/status`, { status: "recording_complete" })
  await api.post(`/api/sessions/${session.id}/transcript`, { format: "txt", content: VISIT })
  await expect
    .poll(async () => (await api.get<Session>(`/api/sessions/${session.id}`)).status, {
      timeout: 30_000,
    })
    .toBe("pending_review")
  const { note } = await api.get<SessionNote>(`/api/sessions/${session.id}`)
  await api.put(`/api/notes/${note.id}/mdm`, {
    problems: "moderate",
    data: "limited",
    risk: "moderate",
  })
  await api.put(`/api/sessions/${session.id}/psychotherapy-window`, { minutes: 40 })
  if (visitDetails !== undefined) {
    const encounter = { ...note.content.encounter, visit_details: visitDetails }
    await api.patch(`/api/notes/${note.id}`, { content_edited: { ...note.content, encounter } })
  }
  await api.post(`/api/notes/${note.id}/finalize`, {})
  return note
}

test("a reviewed follow-up's claim carries its E/M code and its psychotherapy add-on", async ({
  api,
  signedInPage: page,
}) => {
  await givePracticeReadyToBill(api)
  await api.post("/api/appointment-types", {
    name: `Therapy with a medical visit ${Date.now()}`,
    duration_minutes: 45,
    cpt: "90836",
    default_fee_cents: ADD_ON_FEE_CENTS,
  })
  const visitType = await givePricedType(api, VISIT_FEE_CENTS)
  const patient = await giveInsurablePatient(api)
  await giveCoverage(api, patient.id)
  await draftedFollowUp(api, patient.id, visitType.id)

  await page.goto("/dashboard/billing")
  const row = page.getByTestId("unbilled-row").filter({ hasText: patient.first_name })
  await row.getByTestId("file-claim").click()

  // The first list holds the claim lines; the findings below it are a list too.
  const lines = page.getByRole("dialog").getByRole("list").first().getByRole("listitem")
  await expect(lines).toHaveCount(2)
  await expect(lines.nth(0)).toContainText("99214")
  await expect(lines.nth(0)).toContainText("$150.00")
  await expect(lines.nth(1)).toContainText("90836")
  await expect(lines.nth(1)).toContainText("$90.00")
  await expect(page.getByRole("dialog")).toContainText("$240.00")
})

test("a claim bills the code the signed note states, and stops on the review's other code", async ({
  api,
  signedInPage: page,
}) => {
  await givePracticeReadyToBill(api)
  const visitType = await givePricedType(api, VISIT_FEE_CENTS)
  const patient = await giveInsurablePatient(api)
  await giveCoverage(api, patient.id)
  // The review gives 99214; the clinician wrote 99213 into the note.
  await draftedFollowUp(api, patient.id, visitType.id, {
    daysBack: 5,
    visitDetails: "E/M code: 99213.",
  })

  await page.goto("/dashboard/billing")
  const row = page.getByTestId("unbilled-row").filter({ hasText: patient.first_name })
  await row.getByTestId("file-claim").click()

  const dialog = page.getByRole("dialog")
  await expect(dialog.getByRole("list").first().getByRole("listitem").nth(0)).toContainText("99213")
  await expect(dialog.getByTestId("claim-findings")).toContainText(
    "The note states 99213; its MDM review gives 99214. Correct the note or the review.",
  )
  await expect(dialog.getByRole("button", { name: "Review and file" })).toBeDisabled()
})
