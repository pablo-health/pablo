// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * A clinician turns on a two-week pattern in Settings > Availability, gives
 * Week A and Week B different hours, saves, and the calendar's week view then
 * draws each week's own hours, alternating. Turning the pattern off keeps
 * Week A's hours on every week.
 *
 * What only the real stack can prove: the save writes both weeks' rules and
 * the anchor date to the practice's own schema, a reload reads them back, and
 * the calendar works out which week a date falls in from what was stored. The
 * week arithmetic itself has unit tests; here the browser reads it.
 *
 * How a week is read. Each day column draws its time outside working hours
 * as off-hours gaps, and each gap carries its bounds in minutes
 * (data-start-min, data-end-min). The working band is the stretch between a
 * weekday's two gaps. Minutes, not pixels: the current week's grid is laid
 * out differently from the weeks after it. A week counts as Week A only when
 * all five weekdays carry Week A's band and the weekend none, so a week that
 * mixes the two, or draws both at once, fails.
 *
 * The clinician's zone is set to the browser's, so the hours saved are the
 * hours drawn. "This week" is the week of the browser's clock, which the
 * spec sets to a Friday afternoon (see below). The pattern is anchored on the Wednesday of next week: the
 * calendar's weeks start on Sunday and a two-week pattern counts from the
 * Monday of its anchor's week, so this week is Week B and the next three
 * read A, B, A. A Wednesday also proves the count starts from that Monday,
 * not from the date itself.
 *
 * Its own practice (see fixtures/freshPractice.ts): a save replaces all of a
 * clinician's hours, and this spec reads every hour the calendar draws.
 */

import type { Locator, Page } from "@playwright/test"
import { expect, test } from "../fixtures/auth"
import { BROWSER_TIME_ZONE } from "../fixtures/clock"
import { signInToFreshPractice } from "../fixtures/freshPractice"

const WEEK_A = { start: "08:00", end: "10:00", shown: "8:00 AM – 10:00 AM" }
const WEEK_B = { start: "10:00", end: "14:00", shown: "10:00 AM – 2:00 PM" }
const WEEKDAYS = [0, 1, 2, 3, 4]
// Settings lists the week from Monday, as day_of_week counts it.
const DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
const DAY_MS = 24 * 60 * 60 * 1000

type WeekBlock = { day_of_week: number; start: string; end: string; place: string; week: "a" | "b" | null }
type Week = { repeats: "every_week" | "two_weeks"; week_a_start: string | null; blocks: WeekBlock[] }
type Band = { start: number; end: number }
type DrawnWeek = [string, Band | null][]

function minutesOf(clock: string): number {
  const [h, m] = clock.split(":").map(Number)
  return h * 60 + m
}

/** A "YYYY-MM-DD" date moved by whole days. */
function addDays(civil: string, days: number): string {
  const [y, m, d] = civil.split("-").map(Number)
  return new Date(Date.UTC(y, m - 1, d + days)).toISOString().slice(0, 10)
}

/**
 * 3 PM on the most recent Friday in the browser's zone that is already
 * behind us, and its date. In the past, so the sign-in token issued a moment
 * ago still reads as current under the browser's clock.
 */
function lastFridayAfternoon(): { at: Date; civil: string } {
  const now = Date.now()
  const inZone = (at: Date, options: Intl.DateTimeFormatOptions) =>
    new Intl.DateTimeFormat("en-US", { timeZone: BROWSER_TIME_ZONE, ...options }).format(at)
  for (let back = 0; back < 8; back++) {
    const day = new Date(now - back * DAY_MS)
    if (inZone(day, { weekday: "long" }) !== "Friday") continue
    const civil = new Intl.DateTimeFormat("en-CA", { timeZone: BROWSER_TIME_ZONE }).format(day)
    const [y, m, d] = civil.split("-").map(Number)
    // 20:00 UTC is 3 PM in New York in standard time; the zone corrects it.
    const guess = new Date(Date.UTC(y, m - 1, d, 20))
    const hour = Number(inZone(guess, { hour: "numeric", hourCycle: "h23" }))
    const at = new Date(guess.getTime() + (15 - hour) * 60 * 60 * 1000)
    if (at.getTime() < now) return { at, civil }
  }
  throw new Error("no Friday afternoon in the last week")
}

/** A "YYYY-MM-DD" date as the calendar labels its column: "Sunday Jan 3". */
function columnLabel(civil: string): string {
  const [y, m, d] = civil.split("-").map(Number)
  const at = new Date(Date.UTC(y, m - 1, d, 12))
  const part = (options: Intl.DateTimeFormatOptions) =>
    new Intl.DateTimeFormat("en-US", { timeZone: "UTC", ...options }).format(at)
  return `${part({ weekday: "long" })} ${part({ month: "short" })} ${part({ day: "numeric" })}`
}

const DAY_COLUMNS = / schedule\. Click to add appointment\.$/

/**
 * The working band in one day column, in minutes after midnight: the stretch
 * between its two off-hours gaps. Null when the column does not have exactly
 * two gaps (a day off is one gap from top to bottom).
 */
async function bandIn(column: Locator): Promise<Band | null> {
  return column.evaluate((el) => {
    const gaps = Array.from(el.querySelectorAll<HTMLElement>(':scope > [data-testid="off-hours"]'))
      .map((g) => ({ start: Number(g.dataset.startMin), end: Number(g.dataset.endMin) }))
      .sort((a, b) => a.start - b.start)
    if (gaps.length !== 2) return null
    return { start: gaps[0].end, end: gaps[1].start }
  })
}

async function readWeek(page: Page): Promise<DrawnWeek> {
  const found: DrawnWeek = []
  for (const column of await page.getByLabel(DAY_COLUMNS).all()) {
    found.push([(await column.getAttribute("aria-label")) ?? "", await bandIn(column)])
  }
  return found
}

/**
 * The week whose Sunday is *sunday*, once drawn: the rules load after the
 * grid, so a read is taken only when two reads half a second apart agree and
 * at least one day has a band.
 */
async function settledWeek(page: Page, sunday: string): Promise<DrawnWeek> {
  const first = `${columnLabel(sunday)} schedule. Click to add appointment.`
  let last = ""
  let week: DrawnWeek = []
  await expect
    .poll(
      async () => {
        week = await readWeek(page)
        const now = JSON.stringify(week)
        const settled = week.length === 7 && week[0][0] === first && week.some(([, b]) => b) && now === last
        last = now
        return settled
      },
      { message: `the week of ${sunday} is drawn`, timeout: 15_000, intervals: [500] },
    )
    .toBe(true)
  return week
}

/**
 * This week and the three after it. The calendar opens on next week when
 * nothing is left in this one, as on the Friday afternoon the browser's
 * clock reads, so it opens there and is walked back to this week first.
 */
async function fourWeeks(page: Page, thisSunday: string): Promise<DrawnWeek[]> {
  await page.goto("/dashboard/calendar")
  await expect(page.getByLabel("Weekly appointment calendar")).toBeVisible()
  await expect(page.getByLabel(DAY_COLUMNS).first(), "the calendar opens on next week").toHaveAttribute(
    "aria-label",
    `${columnLabel(addDays(thisSunday, 7))} schedule. Click to add appointment.`,
  )
  await page.getByRole("button", { name: "Previous", exact: true }).click()
  const read: DrawnWeek[] = []
  for (let i = 0; i < 4; i++) {
    if (i > 0) await page.getByRole("button", { name: "Next", exact: true }).click()
    read.push(await settledWeek(page, addDays(thisSunday, 7 * i)))
  }
  return read
}

/**
 * Which week's hours one calendar week draws: Monday to Friday all carry the
 * same one of the two bands and the weekend none. Fails on anything else.
 */
function letterOf(week: DrawnWeek, a: Band, b: Band): "a" | "b" {
  const label = week[0][0].split(" schedule")[0]
  // Columns run Sunday to Saturday.
  for (const i of [0, 6]) expect(week[i][1], `week of ${label}: ${week[i][0]} is a day off`).toBeNull()
  const bands = week.slice(1, 6).map(([, band]) => band)
  const all = (want: Band) => bands.every((band) => band?.start === want.start && band?.end === want.end)
  expect(all(a) || all(b), `week of ${label}: every weekday shows one week's hours, ${JSON.stringify(bands)}`).toBe(
    true,
  )
  return all(a) ? "a" : "b"
}

async function openAvailability(page: Page): Promise<void> {
  await page.goto("/dashboard/settings/availability")
  await expect(page.getByTestId("day-line-0")).toBeVisible()
}

/** Monday to Friday read *hours* and not *other*; the weekend is off. */
async function expectDayLines(page: Page, hours: string, other: string): Promise<void> {
  for (const day of WEEKDAYS) {
    await expect(page.getByTestId(`day-line-${day}`)).toContainText(`${DAY_NAMES[day]}: ${hours}`)
    await expect(page.getByTestId(`day-line-${day}`)).not.toContainText(other)
  }
  for (const day of [5, 6]) await expect(page.getByTestId(`day-line-${day}`)).toContainText(`${DAY_NAMES[day]}: off`)
}

const isWeekPut = (method: string, url: string) =>
  method === "PUT" && new URL(url).pathname === "/api/availability/week"

/** Click "Save week" and expect the one PUT it sends to succeed. */
async function saveWeek(page: Page): Promise<Week> {
  const saved = page.waitForResponse((r) => isWeekPut(r.request().method(), r.url()))
  await page.getByRole("button", { name: "Save week" }).click()
  const resp = await saved
  expect(resp.status(), await resp.text()).toBe(200)
  await expect(page.getByText("Saved.", { exact: true })).toBeVisible()
  return (await resp.json()) as Week
}

const shape = (w: Week) => w.blocks.map((b) => `${b.week}:${b.day_of_week}:${b.start}-${b.end}:${b.place}`).sort()

test("a two-week pattern keeps Week A and Week B apart, on Settings and on the calendar", async ({ browser }) => {
  test.setTimeout(180_000)
  const { page, context, api } = await signInToFreshPractice(browser, "two-week", { timezoneId: BROWSER_TIME_ZONE })
  try {
    // The clinician's zone is the browser's, and the calendar opens on the
    // week view with setup done. Week A's hours stand on every week: the
    // state a clinician turns the pattern on from. A retried run starts here
    // too.
    await api.patch("/api/users/me/preferences", {
      timezone: BROWSER_TIME_ZONE,
      calendar_setup_complete: true,
      calendar_default_view: "timeGridWeek",
    })
    await api.put("/api/availability/week", {
      repeats: "every_week",
      week_a_start: null,
      blocks: WEEKDAYS.map((day) => ({ day_of_week: day, start: WEEK_A.start, end: WEEK_A.end, place: "video" })),
    })
    // The browser's clock reads a Friday afternoon, after Week B's hours: with
    // nothing left in the week the calendar opens on the next one, and the
    // spec has to walk back to this one. It reads that way every run, so the
    // weeks counted never depend on the day the suite happens to run.
    const friday = lastFridayAfternoon()
    await page.clock.install({ time: friday.at })
    const thisSunday = addDays(friday.civil, -5)
    const anchor = addDays(thisSunday, 10) // next week's Wednesday

    // ── Turn the pattern on. Without a start date it says so and sends nothing ──
    await openAvailability(page)
    const puts: string[] = []
    page.on("request", (r) => {
      if (isWeekPut(r.method(), r.url())) puts.push(r.url())
    })
    await page.getByRole("radio", { name: "Two-week pattern" }).click()
    await page.getByLabel("Week A starts").fill("")
    await page.getByRole("button", { name: "Save week" }).click()
    await expect(page.getByText("Week A starts: pick a date.", { exact: true })).toBeVisible()
    // Give a request the time to leave before saying none did.
    await page.waitForTimeout(1_000)
    expect(puts, "no save is sent without a start date").toEqual([])

    // ── Pick the date and give Week B its own hours ──
    await page.getByLabel("Week A starts").fill(anchor)
    await page.getByRole("tab", { name: "Week B" }).click()
    await expect(page.getByRole("tab", { name: "Week B" })).toHaveAttribute("aria-selected", "true")
    for (const day of WEEKDAYS) {
      const name = DAY_NAMES[day]
      // One button opens and closes a day's editor; its name stays "Edit <day>".
      const edit = page.getByRole("button", { name: `Edit ${name}` })
      await edit.click()
      await expect(edit).toHaveAttribute("aria-expanded", "true")
      await page.getByLabel(`${name} hours 1 start`).fill(WEEK_B.start)
      await page.getByLabel(`${name} hours 1 end`).fill(WEEK_B.end)
      await edit.click()
      await expect(edit).toHaveAttribute("aria-expanded", "false")
    }
    await expectDayLines(page, WEEK_B.shown, WEEK_A.shown)
    await page.getByRole("tab", { name: "Week A" }).click()
    await expectDayLines(page, WEEK_A.shown, WEEK_B.shown)
    expect((await saveWeek(page)).repeats).toBe("two_weeks")

    // Both weeks and the date survive a reload, on the page and in the API.
    await page.reload()
    await openAvailability(page)
    await expect(page.getByRole("radio", { name: "Two-week pattern" })).toBeChecked()
    await expect(page.getByLabel("Week A starts")).toHaveValue(anchor)
    await expect(page.getByRole("tab", { name: "Week A" })).toHaveAttribute("aria-selected", "true")
    await expectDayLines(page, WEEK_A.shown, WEEK_B.shown)
    await page.getByRole("tab", { name: "Week B" }).click()
    await expectDayLines(page, WEEK_B.shown, WEEK_A.shown)
    const stored = await api.get<Week>("/api/availability/week")
    expect(stored.repeats).toBe("two_weeks")
    expect(stored.week_a_start).toBe(anchor)
    expect(shape(stored)).toEqual(
      [
        ...WEEKDAYS.map((d) => `a:${d}:${WEEK_A.start}-${WEEK_A.end}:video`),
        ...WEEKDAYS.map((d) => `b:${d}:${WEEK_B.start}-${WEEK_B.end}:video`),
      ].sort(),
    )

    // ── The calendar: this week is B (the pattern starts next week), then A, B, A ──
    const a = { start: minutesOf(WEEK_A.start), end: minutesOf(WEEK_A.end) }
    const b = { start: minutesOf(WEEK_B.start), end: minutesOf(WEEK_B.end) }
    const drawn = await fourWeeks(page, thisSunday)
    expect(drawn.map((week) => letterOf(week, a, b))).toEqual(["b", "a", "b", "a"])

    // ── Turn the pattern off and keep Week A ──
    await openAvailability(page)
    const asked: string[] = []
    page.once("dialog", (dialog) => {
      asked.push(dialog.message())
      void dialog.accept()
    })
    await page.getByRole("radio", { name: "Every week" }).click()
    await expect.poll(() => asked).toEqual(["Keep Week A and remove Week B?"])
    await expect(page.getByRole("tablist", { name: "Which week" })).toHaveCount(0)
    expect((await saveWeek(page)).repeats).toBe("every_week")
    await page.reload()
    await openAvailability(page)
    await expect(page.getByRole("radio", { name: "Every week" })).toBeChecked()
    await expect(page.getByRole("tablist", { name: "Which week" })).toHaveCount(0)
    await expectDayLines(page, WEEK_A.shown, WEEK_B.shown)
    const off = await api.get<Week>("/api/availability/week")
    expect(off.repeats).toBe("every_week")
    expect(off.week_a_start).toBeNull()
    expect(shape(off)).toEqual(WEEKDAYS.map((d) => `null:${d}:${WEEK_A.start}-${WEEK_A.end}:video`).sort())

    const everyWeek = await fourWeeks(page, thisSunday)
    expect(everyWeek.map((week) => letterOf(week, a, b))).toEqual(["a", "a", "a", "a"])
  } finally {
    await context.close()
  }
})
