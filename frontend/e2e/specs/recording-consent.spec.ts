// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Starting a recording from Today respects the client's answer about
 * AI-assisted notes, while the practice asks its clients about them.
 *
 * - Declined: "Start session" says so, with the date, and links to the chart;
 *   the session start the desktop app would make is refused by the server
 *   with CLIENT_DECLINED_AI_NOTES.
 * - Not asked yet, in person or over telehealth: only "Start recording and
 *   ask" and "Don't record". The first hands off an intent that tells the
 *   desktop app to ask on the recording, and nothing goes on the chart until
 *   the client answers there. Over telehealth the server also refuses a start
 *   that does not say so.
 *
 * - Without verbal consent (a new practice's default): recording waits for the
 *   signed form. "Start session" says none is on file yet and links to the
 *   chart, and the server refuses a start with CLIENT_SIGNED_AI_CONSENT_NEEDED,
 *   with nothing on file or a spoken yes on the chart. The last test.
 *
 * The desktop app is the one thing the stack cannot run. Two of its edges
 * are stood in for in the browser, and nothing else: the list of enrolled
 * installs (enrolling one takes the app's own sign-in) and the launch intent,
 * whose handoff link is pointed at a page that only records it was reached.
 * The "Start recording and ask" tests let the intent through to the real
 * server and redeem it the way the app does. The consent record, the setting,
 * the chart and the server's refusal are all the real stack.
 *
 * In a practice of its own (fixtures/freshPractice.ts): the answer only
 * counts while the practice asks, and the spec about that setting turns it
 * off in the shared practice for a while.
 */

import type { Page, Route } from "@playwright/test"
import { ApiError, type ApiClient } from "../fixtures/api"
import { test, expect } from "../fixtures/auth"
import { BROWSER_TIME_ZONE } from "../fixtures/clock"
import { signInToFreshPractice, type FreshPractice } from "../fixtures/freshPractice"
import { givePatient, type Appointment, type Patient } from "../fixtures/scenarios"

test.describe.configure({ mode: "serial", retries: 0 })

/** The handoff link the stand-in launch intent hands out. */
const HANDOFF_PATH = "/e2e-desktop-handoff"

/** "Start session" is offered on a Mac with the desktop app enrolled. */
const MAC_USER_AGENT =
  "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"

/** A civil date as the chart shows it, on the browser's (and the clinician's) calendar. */
function shown(at: Date): string {
  return at.toLocaleDateString("en-US", {
    month: "short",
    day: "numeric",
    year: "numeric",
    timeZone: BROWSER_TIME_ZONE,
  })
}

/** The same date as an answer is recorded with it, YYYY-MM-DD. */
function isoDay(at: Date): string {
  return new Intl.DateTimeFormat("en-CA", { timeZone: BROWSER_TIME_ZONE }).format(at)
}

/**
 * `hour`:00 today on the browser's calendar, as an instant.
 *
 * Not "now plus a few minutes": Today lists the sessions on the clinician's
 * calendar day, and for the hour around midnight in that zone an offset from
 * now lands on yesterday or tomorrow and the row is not there to click.
 */
function todayAt(hour: number): Date {
  const guess = new Date(`${isoDay(new Date())}T${String(hour).padStart(2, "0")}:00:00Z`)
  const zonedHour = Number(
    new Intl.DateTimeFormat("en-US", {
      timeZone: BROWSER_TIME_ZONE,
      hour: "numeric",
      hourCycle: "h23",
    }).format(guess),
  )
  const behindBy = (hour - zonedHour + 24) % 24
  return new Date(guess.getTime() + behindBy * 60 * 60 * 1000)
}

/** A session today, twenty minutes long, starting at `hour`:00 on the browser's calendar. */
async function giveSessionToday(
  api: ApiClient,
  patient: Patient,
  hour: number,
  extra: Record<string, unknown> = {},
): Promise<Appointment> {
  const start = todayAt(hour)
  const end = new Date(start.getTime() + 20 * 60 * 1000)
  return api.post<Appointment>("/api/appointments", {
    patient_id: patient.id,
    title: `${patient.first_name} ${patient.last_name}`,
    start_at: start.toISOString(),
    end_at: end.toISOString(),
    duration_minutes: 20,
    session_type: "individual",
    ...extra,
  })
}

/** Stand in for the desktop app's two edges; see the header. */
async function standInForTheDesktopApp(page: Page): Promise<void> {
  await page.route("**/api/users/me/devices", (route) =>
    route.fulfill({
      json: [
        {
          install_id: "e2e-install",
          platform: "mac",
          os_version: "15.0",
          enrolled_at: "2026-01-01T00:00:00Z",
          last_seen: "2026-01-01T00:00:00Z",
          jkt_fingerprint: null,
        },
      ],
    }),
  )
  await page.route("**/api/launch/intent", (route) =>
    route.fulfill({
      json: {
        intent_id: "e2e-intent",
        launch_url: new URL(HANDOFF_PATH, page.url()).toString(),
        expires_in: 180,
      },
    }),
  )
  await page.route(`**${HANDOFF_PATH}`, (route) =>
    route.fulfill({ contentType: "text/html", body: "<p>Handed off</p>" }),
  )
}

let practice: FreshPractice

test.beforeAll(async ({ browser }) => {
  practice = await signInToFreshPractice(browser, "consent", {
    timezoneId: BROWSER_TIME_ZONE,
    userAgent: MAC_USER_AGENT,
  })
  const { api, page } = practice
  await api.put("/api/users/me/practice/ai-notes-consent", {
    ask_clients_about_ai_notes: true,
    accept_verbal_ai_notes_consent: true,
  })
  await api.patch("/api/users/me/preferences", {
    calendar_setup_complete: true,
    timezone: BROWSER_TIME_ZONE,
  })
  await standInForTheDesktopApp(page)
})

test.afterAll(async () => {
  await practice?.context.close()
})

/** Today on the dashboard, and the row for this client's session. */
async function startSessionFor(page: Page, patient: Patient): Promise<void> {
  await page.goto("/dashboard")
  const row = page
    .getByRole("listitem")
    .filter({ hasText: `${patient.first_name} ${patient.last_name}` })
  await row.getByRole("link", { name: "Start session" }).click()
}

test("a client who declined is not recorded, and the chart says when", async () => {
  const { page, api } = practice
  const patient = await givePatient(api)
  const declinedOn = new Date(Date.now() - 3 * 24 * 60 * 60 * 1000)
  await api.post(`/api/patients/${patient.id}/ai-consent`, {
    decision: "declined",
    effective_on: isoDay(declinedOn),
  })
  const appointment = await giveSessionToday(api, patient, 9)
  try {
    await startSessionFor(page, patient)

    const dialog = page.getByRole("dialog", { name: "AI-assisted notes declined" })
    await expect(dialog).toContainText(
      `This client declined AI-assisted notes on ${shown(declinedOn)}.`,
    )
    await expect(page).not.toHaveURL(new RegExp(HANDOFF_PATH))

    // What the desktop app would ask next is refused by the server itself.
    const refused = await api
      .post(`/api/appointments/${appointment.id}/start-session`, {})
      .then(
        () => null,
        (error: unknown) => error,
      )
    expect(refused).toBeInstanceOf(ApiError)
    expect((refused as ApiError).status).toBe(403)
    expect(JSON.parse((refused as ApiError).body).error.code).toBe("CLIENT_DECLINED_AI_NOTES")

    await dialog.getByRole("link", { name: "Open chart" }).click()
    await expect(page).toHaveURL(new RegExp(`/dashboard/patients/${patient.id}`))
    // The decline is on the folded chart's pinned line, without opening Details.
    await expect(page.getByTestId("chart-details-toggle")).toHaveAttribute("aria-expanded", "false")
    await expect(page.getByTestId("chart-pinned").getByTestId("ai-consent-line")).toHaveText(
      `AI notes: declined ${shown(declinedOn)}`,
    )
  } finally {
    await api.delete(`/api/appointments/${appointment.id}`)
  }
})

interface Redeemed {
  appointment_id: string
  ai_consent_prompted: boolean
  ask_consent_on_recording: boolean
  telehealth: boolean
}

/**
 * Let launch intents through to the real server, pointing only the handoff
 * link at the stand-in page. Returns the intents issued, in order.
 */
async function issueIntentsForReal(
  page: Page,
): Promise<{ issued: { intentId: string; askNow: boolean }[]; stop: () => Promise<void> }> {
  const issued: { intentId: string; askNow: boolean }[] = []
  const issueForReal = async (route: Route) => {
    const response = await route.fetch()
    const body = (await response.json()) as { intent_id: string }
    issued.push({
      intentId: body.intent_id,
      askNow: route.request().postDataJSON().ask_consent_on_recording === true,
    })
    await route.fulfill({
      response,
      json: { ...body, launch_url: new URL(HANDOFF_PATH, page.url()).toString() },
    })
  }
  await page.route("**/api/launch/intent", issueForReal)
  return { issued, stop: () => page.unroute("**/api/launch/intent", issueForReal) }
}

/** The dialog offers asking on the recording or not recording, and nothing else. */
async function expectOnlyAskOrDontRecord(page: Page) {
  const dialog = page.getByRole("dialog", { name: "No consent for AI-assisted notes" })
  await expect(dialog).toContainText("You'll see what to read aloud once recording starts.")
  await expect(dialog.getByRole("button", { name: "Record anyway" })).toHaveCount(0)
  await expect(dialog.getByRole("button", { name: /agreed today/ })).toHaveCount(0)
  await expect(dialog.getByRole("button", { name: "Don't record" })).toBeVisible()
  // The read-aloud script says recording has started, so it is not shown yet.
  await expect(dialog).not.toContainText(/started recording/i)
  return dialog
}

test("in person with nothing on file, 'Start recording and ask' hands off asking on the recording", async () => {
  const { page, api } = practice
  const patient = await givePatient(api)
  const appointment = await giveSessionToday(api, patient, 15)
  const intents = await issueIntentsForReal(page)
  try {
    await startSessionFor(page, patient)

    const dialog = await expectOnlyAskOrDontRecord(page)
    await dialog.getByRole("button", { name: "Start recording and ask" }).click()
    await expect(page).toHaveURL(new RegExp(HANDOFF_PATH))

    // Redeemed as the desktop app does: it learns to ask on the recording.
    const askNow = intents.issued.find((intent) => intent.askNow)
    expect(askNow).toBeDefined()
    const handedOff = await api.post<Redeemed>("/api/launch/redeem", {
      intent_id: askNow?.intentId,
    })
    expect(handedOff).toMatchObject({
      appointment_id: appointment.id,
      ask_consent_on_recording: true,
      ai_consent_prompted: false,
      telehealth: false,
    })

    // Nothing was put on the chart: the answer comes from the recording.
    const record = await api.get<{ current: unknown }>(`/api/patients/${patient.id}/ai-consent`)
    expect(record.current).toBeNull()

    // The server starts an in-person session that says it is asking.
    const started = await api.post<{ id: string }>(
      `/api/appointments/${appointment.id}/start-session`,
      { asking_consent_on_recording: true },
    )
    expect(started.id).toBeTruthy()
  } finally {
    await intents.stop()
    await api.delete(`/api/appointments/${appointment.id}`).catch(() => undefined)
  }
})

test("in person with nothing on file, 'Don't record' hands nothing off", async () => {
  const { page, api } = practice
  const patient = await givePatient(api)
  const appointment = await giveSessionToday(api, patient, 16)
  try {
    await startSessionFor(page, patient)

    const dialog = await expectOnlyAskOrDontRecord(page)
    await dialog.getByRole("button", { name: "Don't record" }).click()
    await expect(dialog).toBeHidden()
    await expect(page).not.toHaveURL(new RegExp(HANDOFF_PATH))

    const record = await api.get<{ current: unknown }>(`/api/patients/${patient.id}/ai-consent`)
    expect(record.current).toBeNull()
  } finally {
    await api.delete(`/api/appointments/${appointment.id}`)
  }
})

test("a telehealth session with nothing on file is asked on the recording, never recorded anyway", async () => {
  const { page, api } = practice
  const patient = await givePatient(api)
  const appointment = await giveSessionToday(api, patient, 17, {
    video_link: "https://video.example/room",
  })
  const intents = await issueIntentsForReal(page)
  try {
    await startSessionFor(page, patient)

    const dialog = await expectOnlyAskOrDontRecord(page)
    await dialog.getByRole("button", { name: "Start recording and ask" }).click()
    await expect(page).toHaveURL(new RegExp(HANDOFF_PATH))

    // Redeemed as the desktop app does: it learns to ask on the recording.
    const askNow = intents.issued.find((intent) => intent.askNow)
    expect(askNow).toBeDefined()
    const handedOff = await api.post<Redeemed>("/api/launch/redeem", {
      intent_id: askNow?.intentId,
    })
    expect(handedOff).toMatchObject({
      appointment_id: appointment.id,
      ask_consent_on_recording: true,
      ai_consent_prompted: false,
      telehealth: true,
    })

    // The server itself refuses to record before asking...
    const refused = await api
      .post(`/api/appointments/${appointment.id}/start-session`, {})
      .then(
        () => null,
        (error: unknown) => error,
      )
    expect(refused).toBeInstanceOf(ApiError)
    expect((refused as ApiError).status).toBe(403)
    expect(JSON.parse((refused as ApiError).body).error.code).toBe("CLIENT_AI_CONSENT_NEEDED")

    // ...and starts once the clinician is asking on the recording.
    const started = await api.post<{ id: string }>(
      `/api/appointments/${appointment.id}/start-session`,
      { asking_consent_on_recording: true },
    )
    expect(started.id).toBeTruthy()
  } finally {
    await intents.stop()
    await api.delete(`/api/appointments/${appointment.id}`).catch(() => undefined)
  }
})

test("without verbal consent, recording waits for the signed form", async () => {
  const { page, api } = practice
  // Where a new practice starts; the tests above had it on.
  await api.put("/api/users/me/practice/ai-notes-consent", { accept_verbal_ai_notes_consent: false })

  const unasked = await givePatient(api)
  const spoken = await givePatient(api)
  await api.post(`/api/patients/${spoken.id}/ai-consent`, { decision: "consented" })
  const appointments = [
    await giveSessionToday(api, unasked, 10),
    await giveSessionToday(api, spoken, 11),
  ]
  try {
    for (const [patient, appointment] of [
      [unasked, appointments[0]],
      [spoken, appointments[1]],
    ] as const) {
      await startSessionFor(page, patient)

      const dialog = page.getByRole("dialog", { name: "No signed consent on file yet" })
      await expect(dialog).toContainText(
        "Recording starts once this client's signed AI notes consent form is accepted on their chart.",
      )
      await expect(dialog.getByRole("button", { name: "Start recording and ask" })).toHaveCount(0)
      await expect(dialog.getByRole("link", { name: "Open chart" })).toHaveAttribute(
        "href",
        `/dashboard/patients/${patient.id}`,
      )
      await expect(page).not.toHaveURL(new RegExp(HANDOFF_PATH))
      // The footer's Close, not the dialog's X (whose accessible name is also "Close").
      const footer = dialog.locator('[data-slot="dialog-footer"]')
      await footer.getByRole("button", { name: "Close" }).click()

      // Asking on the recording does not stand in for the form.
      const refused = await api
        .post(`/api/appointments/${appointment.id}/start-session`, {
          asking_consent_on_recording: true,
        })
        .then(
          () => null,
          (error: unknown) => error,
        )
      expect(refused).toBeInstanceOf(ApiError)
      expect((refused as ApiError).status).toBe(403)
      expect(JSON.parse((refused as ApiError).body).error.code).toBe(
        "CLIENT_SIGNED_AI_CONSENT_NEEDED",
      )
    }

    // No read-aloud script on Today without verbal consent.
    await page.goto("/dashboard")
    await expect(page.getByRole("button", { name: "Consent script" })).toHaveCount(0)
  } finally {
    for (const appointment of appointments) {
      await api.delete(`/api/appointments/${appointment.id}`).catch(() => undefined)
    }
  }
})
