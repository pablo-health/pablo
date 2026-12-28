// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * @practice-biller: a staff member holding the biller role works the claims of
 * a clinician's visit without any access to that client's chart, and reads
 * none of the clinician's group meetings.
 *
 * What only the real stack can prove: the role written at redeem is what the
 * next request's billing check and the claim tables' row policy read, on the
 * real claim build from a finalized visit. Every caller and every refusal is
 * in tests_integration/api/test_biller_claims_routes.py; the row policies are
 * in tests_integration/database/test_claims_billing_rls.py.
 *
 * Each run invites its own staff biller into the "invites" practice, whose
 * owner is the clinician who held the visit.
 */

import { ApiClient, ApiError, ensureEmulatorUser } from "../fixtures/api"
import { expect, test } from "../fixtures/auth"
import { freshPracticeApi } from "../fixtures/freshPractice"
import { firstLink, mail } from "../fixtures/mail"
import {
  giveCoverage,
  giveInsurablePatient,
  givePracticeReadyToBill,
  givePricedType,
  giveVisitReadyToBill,
} from "../fixtures/scenarios"

const PASSWORD = "E2e-practice-biller-password-long-enough"

interface ClaimBody {
  id: string
  patient_id: string
  state: string
  frequency_code: string
}

/** The status of a call, 200 when it succeeded. */
async function statusOf(call: Promise<unknown>): Promise<number> {
  return call.then(
    () => 200,
    (error: unknown) => {
      if (!(error instanceof ApiError)) throw error
      return error.status
    },
  )
}

async function joinAsStaffBiller(owner: ApiClient, run: string): Promise<ApiClient> {
  const email = `e2e-biller-${run}@example.com`
  await owner.post("/api/practice/invites", { email, kind: "staff", roles: ["biller"] })
  const token = new URL(firstLink(await mail.waitFor(email))).hash.slice(1)
  await ensureEmulatorUser(email, PASSWORD)
  const biller = await ApiClient.forUser(email, PASSWORD)
  await biller.post("/api/invites/redeem", { token, confirm_mismatch: false })
  return biller
}

/** Today's weekday as the groups API counts it: 0 is Monday. */
function weekdayToday(): number {
  return (new Date().getUTCDay() + 6) % 7
}

test.describe("@practice-biller a staff biller works claims, never the chart", () => {
  test("a staff biller files and corrects a claim for the owner's visit, and opens none of the chart", async ({}, testInfo) => {
    const owner = await freshPracticeApi("invites")
    // The visit is recorded for a client with no signed form on file.
    await owner.put("/api/users/me/practice/ai-notes-consent", {
      accept_verbal_ai_notes_consent: true,
    })
    await givePracticeReadyToBill(owner)
    const client = await giveInsurablePatient(owner)
    await giveCoverage(owner, client.id)
    const type = await givePricedType(owner, 15000)
    const visit = await giveVisitReadyToBill(owner, client.id, {
      service_code: "90834",
      diagnosis_codes: ["F41.1"],
      place_of_service: "11",
      unit_count: 1,
      appointment_type_id: type.id,
    })
    const biller = await joinAsStaffBiller(owner, `${Date.now()}-${testInfo.retry}`)

    // The claim: built from the owner's visit, validated, corrected and voided.
    const built = await biller.post<ClaimBody>(`/api/claims/from-session/${visit.appointmentId}`, {})
    expect(built.patient_id).toBe(client.id)
    await biller.post(`/api/claims/${built.id}/validate`, {})
    const listed = await biller.get<{ data: { id: string }[] }>("/api/claims")
    expect(listed.data.map((c) => c.id)).toContain(built.id)
    const corrected = await biller.post<ClaimBody>(`/api/claims/${built.id}/correct`, {})
    expect(corrected.frequency_code).toBe("7")
    const voided = await biller.post<ClaimBody>(`/api/claims/${built.id}/void`, {})
    expect(voided.frequency_code).toBe("8")
    // The owner sees the biller's work on the same claim.
    expect((await owner.get<ClaimBody>(`/api/claims/${built.id}`)).id).toBe(built.id)

    // The chart: the client, their notes, the visit's session and note, documents and diagnoses.
    for (const path of [
      `/api/patients/${client.id}`,
      `/api/patients/${client.id}/notes`,
      `/api/sessions/${visit.sessionId}`,
      `/api/notes/${visit.noteId}`,
      `/api/patients/${client.id}/documents`,
      `/api/patients/${client.id}/problems`,
    ]) {
      expect([403, 404], path).toContain(await statusOf(biller.get(path)))
    }
    // Nor the client's rate, nor the visit's codes.
    expect(await statusOf(biller.patch(`/api/patients/${client.id}`, { rate_cents: 1 }))).toBe(404)
    expect(
      await statusOf(
        biller.put(`/api/appointments/${visit.appointmentId}/billing-codes`, {
          service_code: "90837",
        }),
      ),
    ).toBe(404)
  })

  test("a staff biller reads none of the owner's group meetings", async ({}, testInfo) => {
    const owner = await freshPracticeApi("invites")
    const today = new Date().toISOString().slice(0, 10)
    const group = await owner.post<{ id: string }>("/api/groups", {
      name: `Biller check ${Date.now()}-${testInfo.retry}`,
      weekday: weekdayToday(),
      start_time: "23:00",
      starts_on: today,
    })
    const start = new Date(`${today}T00:00:00Z`)
    const range = `start=${start.toISOString()}&end=${new Date(start.getTime() + 7 * 864e5).toISOString()}`
    const meetings = await owner.get<{ sessions: { id: string; group_id: string }[] }>(
      `/api/groups/sessions?${range}`,
    )
    const meeting = meetings.sessions.find((s) => s.group_id === group.id)
    expect(meeting, "the owner's group meets this week").toBeDefined()
    const biller = await joinAsStaffBiller(owner, `${Date.now()}-${testInfo.retry}-g`)

    expect(await statusOf(biller.get(`/api/groups/${group.id}/sessions/${meeting?.id}`))).toBe(404)
    const seen = await biller.get<{ sessions: { group_id: string }[] }>(`/api/groups/sessions?${range}`)
    expect(seen.sessions.map((s) => s.group_id)).not.toContain(group.id)
    const groups = await biller.get<{ groups: { id: string }[] }>("/api/groups")
    expect(groups.groups.map((g) => g.id)).not.toContain(group.id)
  })
})
