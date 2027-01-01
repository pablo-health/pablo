// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Good Faith Estimates over the real stack, for a self-pay client with a
 * weekly series: the clinician drafts and issues one from Billing > Estimate,
 * the client confirms receipt and downloads it in the portal, billing shows
 * against it, a fee change opens a re-issue, and the new one replaces the old.
 *
 * The re-issue comes from the daily estimate job, which this spec runs in the
 * backend container, as `membership.spec.ts` runs SQL in the database one.
 *
 * E2E_DEMO_PAUSE_MS=<ms> holds each screen that long and turns the trace off,
 * so the run can be recorded as a demo. Unset, the run is the ordinary test.
 */

import { execFileSync } from "node:child_process"
import { fileURLToPath } from "node:url"

import type { Page } from "@playwright/test"
import { expect, test } from "../fixtures/auth"
import type { ApiClient } from "../fixtures/api"
import {
  givePortalContactDetails,
  givePortalInvitation,
  openPortalSection,
  signInToPortal,
} from "../fixtures/portal"
import { freeStart, givePatient, givePracticeReadyToBill } from "../fixtures/scenarios"

const COMPOSE_FILE = fileURLToPath(new URL("../../../docker-compose.e2e.yml", import.meta.url))
const DEMO_PAUSE_MS = Number(process.env.E2E_DEMO_PAUSE_MS ?? 0)

test.use({ trace: DEMO_PAUSE_MS > 0 ? "off" : "on-first-retry" })

/** On a demo take, hold the screen so the viewer can read it. */
async function linger(page: Page): Promise<void> {
  if (DEMO_PAUSE_MS > 0) await page.waitForTimeout(DEMO_PAUSE_MS)
}

/** The once-a-day job that opens re-issue drafts, run now. */
function runEstimateJob(): void {
  execFileSync(
    "docker",
    [
      "compose",
      "-f",
      COMPOSE_FILE,
      "exec",
      "-T",
      "backend",
      "python",
      "-m",
      "backend.app.jobs.good_faith_estimate_drafts",
    ],
    { encoding: "utf8" },
  )
}

interface Visit {
  id: string
  start_at: string
}

/**
 * Eight weekly visits well ahead, at a ten-minute start the shared calendar is
 * free for all eight. An hour is kept clear either side of each: the series
 * keeps New York's wall clock, so it moves an hour in UTC across a clock change.
 */
async function giveWeeklySeries(api: ApiClient, patientId: string): Promise<Visit[]> {
  const from = new Date()
  from.setUTCHours(0, 0, 0, 0)
  from.setUTCDate(from.getUTCDate() + 30)
  const start = await freeStart(api, {
    from,
    to: new Date(from.getTime() + 300 * 24 * 60 * 60 * 1000),
    minutes: 50,
    stepMinutes: 10,
    weeks: 8,
    slackMinutes: 60,
  })
  const end = new Date(start.getTime() + 50 * 60 * 1000)
  const series = await api.post<{ data: Visit[] }>("/api/appointments/recurring", {
    patient_id: patientId,
    title: "Session",
    start_at: start.toISOString(),
    end_at: end.toISOString(),
    duration_minutes: 50,
    frequency: "weekly",
    timezone: "America/New_York",
    count: 8,
    rule_override: true,
  })
  return series.data
}

test("a self-pay client's estimate: issued, received in the portal, billed against, re-issued after a fee change @portal", async ({
  api,
  signedInPage: page,
  browser,
}) => {
  test.setTimeout(DEMO_PAUSE_MS > 0 ? 600_000 : 180_000)
  await givePracticeReadyToBill(api)
  const { email, phone } = givePortalContactDetails()
  const patient = await givePatient(api, {
    email,
    phone,
    rate_cents: 15000,
    date_of_birth: "1988-03-14",
  })
  await api.patch(`/api/patients/${patient.id}`, { pays_without_insurance: true })
  const visits = await giveWeeklySeries(api, patient.id)

  // The clinician drafts the estimate from the client's booking and issues it.
  await page.goto(`/dashboard/patients/${patient.id}?tab=estimate`)
  const section = page.getByRole("region", { name: "Estimate", exact: true })
  await expect(section.getByText("No estimate yet for this client.")).toBeVisible()
  await linger(page)
  await section.getByRole("button", { name: "Draft estimate" }).click()
  const editor = page.getByRole("dialog")
  await expect(editor.getByLabel("Fee")).toHaveValue("150.00")
  await expect(editor.getByText("Issue sends it to the client’s portal.")).toBeVisible()
  await linger(page)
  await editor.getByRole("button", { name: "Issue" }).click()
  await expect(editor).toHaveCount(0)
  await expect(section.getByTestId("estimate-delivery")).toHaveText(/^Sent to portal, \w{3} \d{1,2}$/)
  await linger(page)

  // The client finds it in the portal, confirms receipt and downloads it.
  const invitation = await givePortalInvitation(api, patient.id, email, phone)
  const clientContext = await browser.newContext({ storageState: { cookies: [], origins: [] } })
  try {
    const portal = await clientContext.newPage()
    await signInToPortal(portal, invitation)
    await openPortalSection(portal, "estimates")
    const row = portal.getByTestId("portal-estimate")
    await expect(row).toHaveCount(1)
    await linger(portal)
    await row.getByRole("button", { name: "I received this estimate" }).click()
    await expect(row).toContainText("received")
    await expect(row.getByRole("button", { name: "I received this estimate" })).toHaveCount(0)
    const download = portal.waitForEvent("download")
    await row.getByRole("button", { name: "Download" }).click()
    expect((await download).suggestedFilename()).toMatch(/^good-faith-estimate-.*\.pdf$/)
    await linger(portal)
  } finally {
    await clientContext.close()
  }

  // A visit is paid for; the clinician sees the receipt and what has been billed.
  await api.post(`/api/patients/${patient.id}/payments`, {
    amount_cents: 15000,
    method: "cash",
    appointment_id: visits[0].id,
  })
  await page.reload()
  await expect(section.getByTestId("estimate-delivery")).toHaveText(
    /^Sent to portal, \w{3} \d{1,2} · received \w{3} \d{1,2}$/,
  )
  await expect(section.getByTestId("estimate-billed")).toContainText("Billed so far: $150.00 of $")
  await expect(section.getByRole("button", { name: /Draft/ })).toHaveCount(0)
  await linger(page)

  // The fee changes; the next run of the job asks for a new estimate.
  await api.patch(`/api/patients/${patient.id}`, { rate_cents: 16000 })
  runEstimateJob()
  await page.reload()
  await expect(section.getByTestId("estimate-due")).toContainText(
    /The fee changed\. New estimate due \w{3} \d{1,2}\./,
  )
  await linger(page)
  await section.getByRole("button", { name: "Draft new estimate" }).click()
  await expect(editor.getByLabel("Fee")).toHaveValue("160.00")
  await linger(page)
  await editor.getByRole("button", { name: "Issue" }).click()
  await expect(editor).toHaveCount(0)

  // The new one is current; the old one is under Earlier estimates.
  await expect(section.getByTestId("estimate-due")).toHaveCount(0)
  await expect(section.getByTestId("estimate-current")).toContainText("× $160.00")
  const earlier = section.getByTestId("estimate-earlier")
  await expect(earlier).toContainText("Earlier estimates (1)")
  await earlier.getByText("Earlier estimates (1)").click()
  await expect(earlier).toContainText("Replaced")
  await linger(page)
})
