// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The practice owner merges two records of one client from the chart, and
 * undoes it.
 *
 * What only the real stack can prove: the newer record is made the way a
 * duplicate really arrives (a public booking under a new email), the merge
 * moves rows written as the colleague into the colleague's older record
 * under row-level security, the merged-away address lands on the survivor,
 * and the undo puts each appointment and email back. Every table, role and
 * refusal is in tests_integration/api/test_client_merge_routes.py and
 * tests_integration/database/test_client_merge_db.py.
 *
 * In a practice of its own with two clinicians and no admins
 * (fixtures/freshPractice.ts, "merge"): a merge changes who sees which record.
 */

import type { APIRequestContext, Page } from "@playwright/test"
import { expectNoAccessibilityViolations } from "../fixtures/accessibility"
import { ApiError, type ApiClient } from "../fixtures/api"
import { expect, test } from "../fixtures/auth"
import { signInAs, signInToFreshPractice, type FreshPractice } from "../fixtures/freshPractice"
import { firstLink, mail } from "../fixtures/mail"
import {
  giveBookableType,
  freeStart,
  giveCoverage,
  givePatient,
  giveWorkingHours,
  letNewClientsSelfBook,
} from "../fixtures/scenarios"
import { BACKEND_URL } from "../fixtures/stack"

const COLLEAGUE = {
  email: "e2e-fresh-merge-colleague@example.com",
  password: "E2e-fresh-merge-colleague-password-long-enough",
}
const DAY_MS = 24 * 60 * 60 * 1000
/** Monday-based, matching the engine's `date.weekday()`. */
const BOOKABLE_WEEKDAY = 2 // Wednesday
const DIALOG = '[data-testid="client-merge-dialog"]'

interface Appointment {
  id: string
  patient_id: string
  start_at: string
  status: string
}

let owner: FreshPractice
let colleague: FreshPractice
let ownerId: string

test.beforeAll(async ({ browser }) => {
  owner = await signInToFreshPractice(browser, "merge")
  colleague = await signInAs(browser, COLLEAGUE.email, COLLEAGUE.password)
  ownerId = (await owner.api.get<{ id: string }>("/api/users/me")).id
})

test.afterAll(async () => {
  await owner?.context.close()
  await colleague?.context.close()
})

async function status(api: ApiClient, path: string): Promise<number> {
  return api.get(path).then(
    () => 200,
    (error: unknown) => {
      if (error instanceof ApiError) return error.status
      throw error
    },
  )
}

/** A time in 2030 the calendar is free: a retry or an earlier run left visits on it. */
async function freeMinute(api: ApiClient): Promise<Date> {
  const from = new Date(Date.UTC(2030, 0, 7, 9))
  return freeStart(api, {
    from,
    to: new Date(from.getTime() + 300 * DAY_MS),
    minutes: 50,
    stepMinutes: 10,
  })
}

/** The next `BOOKABLE_WEEKDAY` at least two days out, as `YYYY-MM-DD` in UTC. */
function bookableDate(): string {
  const day = new Date(Date.now() + 2 * DAY_MS)
  while ((day.getUTCDay() + 6) % 7 !== BOOKABLE_WEEKDAY) day.setTime(day.getTime() + DAY_MS)
  return day.toISOString().slice(0, 10)
}

async function appointmentAt(api: ApiClient, startAt: string): Promise<Appointment> {
  const at = new Date(startAt).getTime()
  const from = new Date(at - DAY_MS).toISOString()
  const to = new Date(at + DAY_MS).toISOString()
  const listed = await api.get<{ data: Appointment[] }>(
    `/api/appointments?start=${encodeURIComponent(from)}&end=${encodeURIComponent(to)}`,
  )
  const found = listed.data.find(
    (a) => a.status !== "cancelled" && new Date(a.start_at).getTime() === at,
  )
  expect(found, `an appointment at ${startAt}`).toBeDefined()
  return found!
}

/** A new client books through the colleague's link and confirms from the email: a record of its own. */
async function bookAsNewClient(
  request: APIRequestContext,
  name: { first_name: string; last_name: string },
  email: string,
): Promise<{ patientId: string; startAt: string }> {
  await letNewClientsSelfBook(owner.api)
  await giveWorkingHours(colleague.api, BOOKABLE_WEEKDAY, { start: "09:00", end: "17:00" })
  const type = await giveBookableType(colleague.api)
  const link = await colleague.api.post<{ slug: string }>("/api/booking-links", {
    slug: `e2e-merge-${Date.now().toString(36)}`,
    host_name: "Merge Clinician",
    title: "Intake call",
    appointment_type_id: type.id,
  })
  const slots = await request.get(
    `${BACKEND_URL}/api/public/booking-links/${link.slug}/slots?date=${bookableDate()}`,
  )
  expect(slots.ok()).toBe(true)
  const openings = (await slots.json()).slots as { start: string }[]
  expect(openings.length, "the hours should leave an opening").toBeGreaterThan(0)
  const startAt = openings[Math.floor(Math.random() * openings.length)].start

  const held = await request.post(`${BACKEND_URL}/api/public/booking-links/${link.slug}/bookings`, {
    data: { ...name, email, start_at: startAt, note: null },
  })
  expect(held.status(), await held.text()).toBe(201)
  const token = new URL(firstLink(await mail.waitFor(email))).searchParams.get("token") ?? ""
  const confirmed = await request.post(
    `${BACKEND_URL}/api/public/booking-links/${link.slug}/confirm`,
    { data: { token } },
  )
  expect(confirmed.status(), await confirmed.text()).toBe(200)
  return { patientId: (await appointmentAt(colleague.api, startAt)).patient_id, startAt }
}

/** From a chart's edit form to the compare screen with *otherName*'s record picked. */
async function openCompare(page: Page, patientId: string, search: string, otherName: RegExp) {
  await page.goto(`/dashboard/patients/${patientId}`)
  await page.getByRole("button", { name: "Edit", exact: true }).click()
  await page.getByRole("button", { name: "Merge with another record" }).click()
  const dialog = page.getByTestId("client-merge-dialog")
  await dialog.getByLabel("Search by name").fill(search)
  await dialog.getByRole("button", { name: otherName }).click()
  await expect(dialog.getByTestId("merge-compare")).toBeVisible()
  return dialog
}

test("the owner merges a booked duplicate into the colleague's chart, then undoes it", async ({
  request,
}) => {
  const run = Date.now().toString(36)
  const lastName = `Ames${run}`
  const oldEmail = `robin.old.${run}@example.com`
  const newEmail = `robin.new.${run}@example.com`
  const memberId = `MEM${run.toUpperCase()}`

  // A: the colleague's chart, with a note and an appointment.
  const a = await givePatient(colleague.api, {
    first_name: "Robin",
    last_name: lastName,
    email: oldEmail,
    date_of_birth: "1990-05-02",
  })
  await giveCoverage(colleague.api, a.id, { member_id: memberId })
  const note = await colleague.api.post<{ id: string }>(`/api/patients/${a.id}/notes`, {
    note_type: "soap",
    content_edited: { subjective: "Sleeping better." },
  })
  const start = await freeMinute(colleague.api)
  const aVisit = await colleague.api.post<{ id: string }>("/api/appointments", {
    patient_id: a.id,
    title: "Session",
    start_at: start.toISOString(),
    end_at: new Date(start.getTime() + 50 * 60_000).toISOString(),
    duration_minutes: 50,
  })

  // B: the same person, booked under a new email, with the same member ID.
  const b = await bookAsNewClient(request, { first_name: "Robin", last_name: lastName }, newEmail)
  expect(b.patientId).not.toBe(a.id)
  await giveCoverage(colleague.api, b.patientId, { member_id: memberId })
  for (const id of [a.id, b.patientId]) {
    await colleague.api.put(`/api/patients/${id}/clinicians/${ownerId}`, { role: "co_treating" })
  }

  const page = owner.page
  await test.step("compare, both confirmations, merge", async () => {
    const dialog = await openCompare(page, b.patientId, lastName, new RegExp(lastName))
    const email = dialog.getByTestId("merge-row-email")
    await expect(email.getByRole("radio", { name: /newer record/ })).toBeChecked()
    await expect(email).toContainText(newEmail)
    await dialog.getByRole("button", { name: "Continue" }).click()

    await expect(dialog.getByRole("heading", { name: "Are these the same person?" })).toBeVisible()
    await dialog.getByRole("button", { name: "Yes, same person" }).click()

    await dialog.getByRole("button", { name: "Merge records" }).click()
    await expect(dialog.getByRole("alert")).toHaveText(`Type ${lastName} to merge.`)
    await dialog.getByLabel("Last name").fill(lastName.toLowerCase())
    await dialog.getByRole("button", { name: "Merge records" }).click()
    await page.waitForURL(`**/dashboard/patients/${a.id}`)
  })

  await test.step("the older chart holds both", async () => {
    await expect(page.getByTestId("client-merge-banner")).toContainText("You can undo this until")
    const merged = await owner.api.get<{ email: string }>(`/api/patients/${a.id}`)
    expect(merged.email).toBe(newEmail)
    const notes = await colleague.api.get<{ data: { id: string }[] }>(`/api/patients/${a.id}/notes`)
    expect(notes.data.map((n) => n.id)).toContain(note.id)
    expect((await appointmentAt(colleague.api, start.toISOString())).patient_id).toBe(a.id)
    expect((await appointmentAt(colleague.api, b.startAt)).patient_id).toBe(a.id)
    expect(await status(colleague.api, `/api/patients/${b.patientId}`), "B is gone").toBe(404)
    expect(await status(colleague.api, `/api/patients/${a.id}`)).toBe(200)
  })

  await test.step("the newer record's address lands on the older chart", async () => {
    await page.goto(`/dashboard/patients/${b.patientId}`)
    await page.waitForURL(`**/dashboard/patients/${a.id}?merged=1`)
    await expect(page.getByTestId("client-merge-banner")).toContainText(
      "The record you opened was merged into this one on",
    )
  })

  await test.step("the owner undoes it", async () => {
    await page.getByTestId("client-merge-banner").getByRole("button", { name: "Undo merge" }).click()
    const undo = page.getByTestId("client-merge-undo")
    await expect(undo).toContainText("This separates the two records again.")
    await undo.getByRole("button", { name: "Undo merge" }).click()
    await expect(page.getByText("Merge undone.")).toBeVisible()
    await expect(page.getByTestId("client-merge-banner")).toHaveCount(0)
  })

  await test.step("each record is back with its own appointment and email", async () => {
    const older = await colleague.api.get<{ email: string }>(`/api/patients/${a.id}`)
    const newer = await colleague.api.get<{ email: string }>(`/api/patients/${b.patientId}`)
    expect(older.email).toBe(oldEmail)
    expect(newer.email).toBe(newEmail)
    expect((await appointmentAt(colleague.api, start.toISOString())).id).toBe(aVisit.id)
    expect((await appointmentAt(colleague.api, start.toISOString())).patient_id).toBe(a.id)
    expect((await appointmentAt(colleague.api, b.startAt)).patient_id).toBe(b.patientId)
  })
})

test("a clinician co-treating on a chart gets no merge entry there, and the server refuses the pair", async () => {
  const run = Date.now().toString(36)
  const mine = await givePatient(colleague.api, { first_name: "Sole", last_name: `Mine${run}` })
  const theirs = await givePatient(owner.api, { first_name: "Sole", last_name: `Theirs${run}` })
  const colleagueId = (await colleague.api.get<{ id: string }>("/api/users/me")).id
  await owner.api.put(`/api/patients/${theirs.id}/clinicians/${colleagueId}`, {
    role: "co_treating",
  })

  const page = colleague.page
  await page.goto(`/dashboard/patients/${theirs.id}`)
  await page.getByRole("button", { name: "Edit", exact: true }).click()
  await expect(page.getByRole("button", { name: /^Archive / })).toBeVisible()
  await expect(page.getByRole("button", { name: "Merge with another record" })).toHaveCount(0)

  expect(
    await status(colleague.api, `/api/patients/${mine.id}/merge-preview?other=${theirs.id}`),
  ).toBe(403)
  const merge = await colleague.api
    .post(`/api/patients/${mine.id}/merge`, {
      other_id: theirs.id,
      confirm_same_person: true,
      confirm_last_name: `Mine${run}`,
    })
    .then(
      () => 200,
      (error: unknown) => (error instanceof ApiError ? error.status : 0),
    )
  expect(merge).toBe(403)
})

for (const theme of ["warm-paper", "dark"] as const) {
  test(`the compare screen and both confirmations pass axe in the ${theme} theme`, async () => {
    const run = Date.now().toString(36)
    const older = await givePatient(owner.api, {
      first_name: "Kit",
      last_name: `Axe${run}`,
      email: `kit.old.${run}@example.com`,
    })
    const newer = await givePatient(owner.api, {
      first_name: "Kit",
      last_name: `Axe${run}`,
      email: `kit.new.${run}@example.com`,
    })

    const page = owner.page
    // The signed-in account's saved theme wins over the browser's, so set it there.
    await owner.api.patch("/api/users/me/preferences", { theme })
    const dialog = await openCompare(page, newer.id, `Axe${run}`, new RegExp(`Axe${run}`))
    await expect(page.locator("html")).toHaveAttribute("data-theme", theme)
    await expectNoAccessibilityViolations(page, DIALOG)

    await dialog.getByRole("button", { name: "Continue" }).click()
    await expect(dialog.getByRole("heading", { name: "Are these the same person?" })).toBeVisible()
    await expectNoAccessibilityViolations(page, DIALOG)

    await dialog.getByRole("button", { name: "Yes, same person" }).click()
    await dialog.getByRole("button", { name: "Merge records" }).click()
    await expect(dialog.getByRole("alert")).toBeVisible()
    await expectNoAccessibilityViolations(page, DIALOG)

    await page.keyboard.press("Escape")
    expect(await status(owner.api, `/api/patients/${older.id}`), "nothing was merged").toBe(200)
    expect(await status(owner.api, `/api/patients/${newer.id}`)).toBe(200)
  })
}
