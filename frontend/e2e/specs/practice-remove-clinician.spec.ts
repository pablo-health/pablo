// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * @practice-remove-clinician: the practice owner removes a colleague from
 * Settings > Team, handing the colleague's client to the owner. The owner then
 * opens that client, and the colleague's next request is refused. The
 * colleague's upcoming appointment stays, is listed for the owner, and the
 * owner reassigns it to themselves.
 *
 * What only the real stack can prove: the hand-over writes the grants into the
 * practice's own schema and cuts the colleague's sign-in, and the next request
 * of each is judged by that. Refusals, admins, the membership hook and the
 * audit rows are in tests_integration/api/test_remove_practice_member.py, and
 * the rearranging in tests_integration/api/test_removed_appointments.py.
 *
 * The colleague joins by invitation, as a real colleague does, in the
 * "invites" practice; each run invites and removes its own.
 */

import { ApiClient, ApiError, ensureEmulatorUser } from "../fixtures/api"
import { expect, test } from "../fixtures/auth"
import { signInToFreshPractice } from "../fixtures/freshPractice"
import { firstLink, mail } from "../fixtures/mail"
import { freeStart, givePatient } from "../fixtures/scenarios"

const PASSWORD = "E2e-remove-clinician-password-long-enough"
const OWNER_NAME = "Remy Owner"

type Appointment = { id: string; patient_id: string; status: string }

async function status(api: ApiClient, path: string): Promise<number> {
  return api.get(path).then(
    () => 200,
    (error: unknown) => {
      if (error instanceof ApiError) return error.status
      throw error
    },
  )
}

test("@practice-remove-clinician the owner removes a colleague and opens their client", async ({
  browser,
}, testInfo) => {
  const owner = await signInToFreshPractice(browser, "invites")
  try {
    // The receiver picker lists clinicians by the name they entered.
    await owner.api.patch("/api/users/me", { name: OWNER_NAME })
    const run = `${Date.now()}-${testInfo.retry}`
    const email = `e2e-remove-${run}@example.com`
    // Unique, so a member left by a failed earlier run is never matched instead.
    const COLLEAGUE_NAME = `Blair Leaving ${run}`
    await owner.api.post("/api/practice/invites", { email })
    const token = new URL(firstLink(await mail.waitFor(email))).hash.slice(1)
    await ensureEmulatorUser(email, PASSWORD)
    const colleague = await ApiClient.forUser(email, PASSWORD)
    await colleague.post("/api/invites/redeem", { token, confirm_mismatch: false })
    await colleague.patch("/api/users/me", { name: COLLEAGUE_NAME })
    // Unique too: a client left by an earlier try would be a second "Handed Over" row.
    const CLIENT_NAME = `Handed Over${run}`
    const client = await givePatient(colleague, { first_name: "Handed", last_name: `Over${run}` })
    expect(await status(owner.api, `/api/patients/${client.id}`), "before").toBe(404)
    // A day out, at an hour the owner's calendar is free: the reassignment
    // below books it there, and the owner is shared with other specs.
    const firstHour = new Date(Date.now() + 24 * 60 * 60 * 1000)
    firstHour.setUTCMinutes(0, 0, 0)
    const startAt = await freeStart(owner.api, {
      from: firstHour,
      to: new Date(firstHour.getTime() + 500 * 60 * 60 * 1000),
      minutes: 50,
    })
    await colleague.post<Appointment>("/api/appointments", {
      patient_id: client.id,
      title: "Session",
      start_at: startAt.toISOString(),
      end_at: new Date(startAt.getTime() + 50 * 60 * 1000).toISOString(),
      duration_minutes: 50,
      session_type: "individual",
    })

    const page = owner.page
    await page.goto("/dashboard/settings/team")
    await page
      .getByRole("button", { name: `Remove ${COLLEAGUE_NAME} from the practice` })
      .click()
    const dialog = page.getByRole("dialog")
    await expect(dialog.getByText(CLIENT_NAME)).toBeVisible()
    await expect(dialog.getByText("1 upcoming appointment stays on the calendar.", { exact: false })).toBeVisible()
    await dialog.getByLabel(/^Hand their /).selectOption({ label: OWNER_NAME })
    await dialog.getByRole("button", { name: `Remove ${COLLEAGUE_NAME}` }).click()
    await expect(dialog).toBeHidden()
    await expect(
      page.getByRole("button", { name: `Remove ${COLLEAGUE_NAME} from the practice` }),
    ).toBeHidden()

    expect(await status(owner.api, `/api/patients/${client.id}`), "the owner has the client").toBe(
      200,
    )
    expect(await status(colleague, "/api/patients"), "the colleague is cut off").not.toBe(200)

    // This run's row: an earlier try's appointment can still be listed beside it.
    const toRearrange = page
      .getByRole("region", { name: "Appointments to rearrange" })
      .getByRole("listitem")
      .filter({ hasText: CLIENT_NAME })
    await expect(toRearrange).toBeVisible()
    await expect(toRearrange.getByText(`with ${COLLEAGUE_NAME}`, { exact: false })).toBeVisible()
    await toRearrange.getByRole("button", { name: "Reassign" }).click()
    await expect(toRearrange.getByRole("combobox")).toHaveValue(
      (await owner.api.get<{ id: string }>("/api/users/me")).id,
    )
    await toRearrange.getByRole("button", { name: "Reassign" }).click()
    await expect(toRearrange).toBeHidden()

    const range = `start=${encodeURIComponent(new Date(startAt.getTime() - 60_000).toISOString())}&end=${encodeURIComponent(new Date(startAt.getTime() + 60 * 60 * 1000).toISOString())}`
    const mine = await owner.api.get<{ data: Appointment[] }>(`/api/appointments?${range}`)
    expect(
      mine.data.filter((a) => a.patient_id === client.id && a.status === "confirmed"),
      "the owner holds the appointment now",
    ).toHaveLength(1)
  } finally {
    await owner.context.close()
  }
})
