// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * A colleague sees the owner's week as busy times; while covering, the
 * covered client's visit by name, which opens to a session and a note of the
 * colleague's own; once the owner is back early, busy times again.
 *
 * What only the real stack can prove: the level the owner sets reaches the
 * colleague's calendar, the cover arranged through the away routes names the
 * client on it, and starting the session links the owner's visit under the
 * row policies. The role and level matrix and the refusals are in
 * tests_integration/api/test_calendar_visibility_routes.py and
 * test_covering_calendar_routes.py.
 *
 * In a practice of its own with two clinicians (fixtures/freshPractice.ts,
 * "calendars"): a level and away dates in the shared practice would change
 * what every other spec sees.
 */

import { expect, test } from "../fixtures/auth"
import { signInAs, signInToFreshPractice, type FreshPractice } from "../fixtures/freshPractice"
import { freeStart, givePatient } from "../fixtures/scenarios"

test.describe.configure({ mode: "serial", retries: 0 })

const OWNER_NAME = "Robin Avery"
const COLLEAGUE = {
  email: "e2e-fresh-calendars-colleague@example.com",
  password: "E2e-fresh-calendars-colleague-password-long-enough",
}
const VISIT =
  "Client reports steadier sleep this week and fewer worries at work. We practised a grounding exercise."

/** A calendar day `offset` days from today, as the API takes it. */
function isoDay(offset: number): string {
  const day = new Date()
  day.setDate(day.getDate() + offset)
  const month = String(day.getMonth() + 1).padStart(2, "0")
  const date = String(day.getDate()).padStart(2, "0")
  return `${day.getFullYear()}-${month}-${date}`
}

async function endEverything(practice: FreshPractice): Promise<void> {
  const listed = await practice.api.get<{ periods: { id: string }[] }>("/api/away-periods")
  for (const period of listed.periods) {
    await practice.api.post(`/api/away-periods/${period.id}/end`)
  }
}

let owner: FreshPractice
let colleague: FreshPractice

test.beforeAll(async ({ browser }) => {
  owner = await signInToFreshPractice(browser, "calendars")
  colleague = await signInAs(browser, COLLEAGUE.email, COLLEAGUE.password)
  await owner.api.patch("/api/users/me", { name: OWNER_NAME })
  // A re-run against the same stack starts from no away dates.
  await endEverything(owner)
})

test.afterAll(async () => {
  if (owner) await endEverything(owner)
  await owner?.context.close()
  await colleague?.context.close()
})

test("a colleague sees busy times, the covered client while covering, and busy times again", async () => {
  const me = await colleague.api.get<{ id: string }>("/api/users/me")
  const client = await givePatient(owner.api, { first_name: "Covered", last_name: "Visit" })
  // Later today, at a minute the owner's calendar is free: a re-run's visit is still on it.
  const from = new Date(Date.now() + 60 * 60_000)
  from.setSeconds(0, 0)
  const start = await freeStart(owner.api, {
    from,
    to: new Date(from.getTime() + 119 * 60_000),
    minutes: 50,
    stepMinutes: 1,
  })
  const visit = await owner.api.post<{ id: string }>("/api/appointments", {
    patient_id: client.id,
    title: "Session",
    start_at: start.toISOString(),
    end_at: new Date(start.getTime() + 50 * 60_000).toISOString(),
    duration_minutes: 50,
    session_type: "individual",
  })

  // The owner sets the colleague to busy times only.
  await owner.api.put(`/api/practice/calendar-visibility/${me.id}`, { level: "availability" })
  const page = colleague.page
  const blocks = page.getByTestId("practice-block")
  await page.goto("/dashboard/practice/calendar")
  await expect(blocks.filter({ hasText: OWNER_NAME })).toContainText("Busy")
  await expect(page.getByText("Covered Visit")).toHaveCount(0)

  // The owner goes away and the colleague covers.
  const period = await owner.api.post<{ id: string }>("/api/away-periods", {
    // A day of slack either side, so the owner's zone and the runner's agree.
    start_date: isoDay(-1),
    end_date: isoDay(4),
    covering_user_id: me.id,
    acknowledgment_text: "Thanks for writing. I'm away for a few days.",
  })
  await colleague.api.post(`/api/covering/${period.id}/accept`)

  await page.reload()
  const covered = blocks.filter({ hasText: "Covered Visit" })
  await expect(covered).toBeVisible()
  await covered.getByRole("button", { name: "Open the visit" }).click()
  await page.waitForURL(/\/dashboard\/sessions\//)
  const sessionId = page.url().split("/dashboard/sessions/")[1].split(/[?#]/)[0]

  // The note is the colleague's own, written from the visit.
  const api = colleague.api
  await api.patch(`/api/sessions/${sessionId}/status`, { status: "in_progress" })
  await api.patch(`/api/sessions/${sessionId}/status`, { status: "recording_complete" })
  await api.post(`/api/sessions/${sessionId}/transcript`, { format: "txt", content: VISIT })
  await expect
    .poll(async () => (await api.get<{ status: string }>(`/api/sessions/${sessionId}`)).status, {
      timeout: 30_000,
    })
    .toBe("pending_review")
  const linked = await owner.api.get<{ session_id: string | null }>(`/api/appointments/${visit.id}`)
  expect(linked.session_id).toBe(sessionId)

  // The owner is back early; the visit is a busy time again.
  await owner.api.post(`/api/away-periods/${period.id}/end`)
  await page.goto("/dashboard/practice/calendar")
  await expect(blocks.filter({ hasText: OWNER_NAME }).first()).toContainText("Busy")
  await expect(page.getByText("Covered Visit")).toHaveCount(0)
})
