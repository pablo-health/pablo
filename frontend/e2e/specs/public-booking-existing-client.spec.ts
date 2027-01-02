// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * A booking made under an existing client's email reaches that client's
 * chart only through the link mailed to that address.
 *
 * Anyone can type an address into a booking form. The hold response hands
 * the booker a manage link for viewing or cancelling; the token in it must
 * not confirm the hold, or a stranger who knows a client's email could put a
 * booking on that client's chart. The emailed link still confirms it, and
 * only then does the booking join the existing chart.
 *
 * Design: docs/design/public-booking.md.
 */

import type { APIRequestContext } from "@playwright/test"
import type { ApiClient } from "../fixtures/api"
import { expect, test } from "../fixtures/auth"
import { firstLink, mail } from "../fixtures/mail"
import { giveBookingLink, givePatient, giveWorkingHours } from "../fixtures/scenarios"
import { BACKEND_URL } from "../fixtures/stack"

const DAY_MS = 24 * 60 * 60 * 1000
/** Monday-based, matching the engine's `date.weekday()`. */
const BOOKABLE_WEEKDAY = 3 // Thursday

interface CalendarAppointment {
  id: string
  patient_id: string
  start_at: string
  status: string
}

/** The next `BOOKABLE_WEEKDAY` at least two days out, as `YYYY-MM-DD` in UTC. */
function bookableDate(): string {
  const day = new Date(Date.now() + 2 * DAY_MS)
  while ((day.getUTCDay() + 6) % 7 !== BOOKABLE_WEEKDAY) {
    day.setTime(day.getTime() + DAY_MS)
  }
  return day.toISOString().slice(0, 10)
}

async function appointmentAt(api: ApiClient, startAt: string): Promise<CalendarAppointment> {
  const from = new Date(new Date(startAt).getTime() - DAY_MS).toISOString()
  const to = new Date(new Date(startAt).getTime() + DAY_MS).toISOString()
  const listed = await api.get<{ data: CalendarAppointment[] }>(
    `/api/appointments?start=${encodeURIComponent(from)}&end=${encodeURIComponent(to)}`,
  )
  const found = listed.data.find(
    (a) => a.status !== "cancelled" && new Date(a.start_at).getTime() === new Date(startAt).getTime(),
  )
  expect(found, "the booking should be on the clinician's calendar").toBeDefined()
  return found!
}

async function confirm(request: APIRequestContext, slug: string, token: string): Promise<number> {
  const resp = await request.post(`${BACKEND_URL}/api/public/booking-links/${slug}/confirm`, {
    data: { token },
  })
  return resp.status()
}

test("only the emailed link puts a booking on an existing client's chart", async ({
  api,
  request,
}) => {
  const email = `harper.vance.${Date.now()}@example.com`
  const chart = await givePatient(api, { first_name: "Harper", last_name: "Vance", email })
  const date = bookableDate()
  // The hours go on the worker's clinician, whom every later spec in the
  // worker shares. Left behind, they refuse any booking that spec makes on a
  // Thursday outside 09:00-17:00, so they come off at the end.
  const hours = await giveWorkingHours(api, BOOKABLE_WEEKDAY, { start: "09:00", end: "17:00" })
  try {
    await bookOntoChart(api, request, email, chart.id, date)
  } finally {
    await api.delete(`/api/availability/rules/${hours.id}`)
  }
})

async function bookOntoChart(
  api: ApiClient,
  request: APIRequestContext,
  email: string,
  chartId: string,
  date: string,
): Promise<void> {
  const link = await giveBookingLink(api, { title: "Chart check" })

  const slots = await request.get(
    `${BACKEND_URL}/api/public/booking-links/${link.slug}/slots?date=${date}`,
  )
  expect(slots.ok()).toBe(true)
  // A middle opening: other booking specs share this practice and take the
  // first and last ones.
  const openings = (await slots.json()).slots as { start: string }[]
  expect(openings.length, "the hours should leave an opening").toBeGreaterThan(0)
  const startAt = openings[Math.floor(openings.length / 2)].start

  const held = await request.post(`${BACKEND_URL}/api/public/booking-links/${link.slug}/bookings`, {
    data: { first_name: "Mallory", last_name: "Stone", email, start_at: startAt, note: null },
  })
  expect(held.status(), await held.text()).toBe(201)
  const manageUrl = new URL((await held.json()).manage_url)
  const handedBack = manageUrl.searchParams.get("token") ?? ""
  expect(handedBack).not.toBe("")

  // The booker's own token cannot confirm, so the chart is untouched.
  expect(await confirm(request, link.slug, handedBack)).toBe(404)
  const pending = await appointmentAt(api, startAt)
  expect(pending.status).toBe("pending")
  expect(pending.patient_id).not.toBe(chartId)

  // The link mailed to the client's address confirms onto the chart.
  const message = await mail.waitFor(email)
  const emailed = new URL(firstLink(message)).searchParams.get("token") ?? ""
  expect(emailed).not.toBe(handedBack)
  expect(await confirm(request, link.slug, emailed)).toBe(200)
  const booked = await appointmentAt(api, startAt)
  expect(booked.status).toBe("confirmed")
  expect(booked.patient_id).toBe(chartId)
}
