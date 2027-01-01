// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Settings > Services, "Who offers it": the practice owner takes a colleague
 * off a service and puts them back. What only the real stack can prove: the
 * owner's click removes the colleague's own copy, which the colleague's own
 * session then no longer reads, and putting them back copies the owner's.
 * Who may ask and the all-or-nothing writes are the backend's tests.
 */

import type { Page } from "@playwright/test"
import { test, expect } from "../fixtures/auth"
import { ApiClient, ensureEmulatorUser } from "../fixtures/api"
import { signInAs, signInToFreshPractice } from "../fixtures/freshPractice"

// The practice with a colleague who is neither owner nor admin.
const COLLEAGUE = {
  email: "e2e-fresh-whose-week-colleague@example.com",
  password: "E2e-fresh-whose-week-colleague-password-long-enough",
}

const INTAKE = "name=Intake&minutes=60"

interface Service {
  name: string
  duration_minutes: number
  where_offered: string
}

interface PracticeServices {
  clinicians: { user_id: string; name: string }[]
  data: (Service & { offered_by: string[] })[]
}

const intakeRow = (page: Page) => page.getByRole("button", { name: /^Intake \d+ min/ })

async function colleagueIntake(api: ApiClient): Promise<Service | undefined> {
  const { data } = await api.get<{ data: Service[] }>("/api/appointment-types")
  return data.find((t) => t.name === "Intake")
}

test("the owner takes a colleague off a service and puts them back", async ({ browser }) => {
  const owner = await signInToFreshPractice(browser, "whose-week")
  await ensureEmulatorUser(COLLEAGUE.email, COLLEAGUE.password)
  const colleagueApi = await ApiClient.forUser(COLLEAGUE.email, COLLEAGUE.password)
  let colleague: Awaited<ReturnType<typeof signInAs>> | null = null
  try {
    // Each clinician's first list gives them Intake; a retried run puts both back on it.
    await owner.api.get("/api/appointment-types")
    await colleagueApi.get("/api/appointment-types")
    const before = await owner.api.get<PracticeServices>("/api/practice/services")
    const everyone = before.clinicians.map((c) => c.user_id)
    await owner.api.put(`/api/practice/services/clinicians?${INTAKE}`, { user_ids: everyone })
    await owner.api.patch(`/api/practice/services?${INTAKE}`, { where_offered: "either" })
    const colleagueName = before.clinicians.find((c) => c.user_id !== before.clinicians[0].user_id)?.name
    expect(colleagueName, "the colleague is listed").toBeTruthy()

    await owner.page.goto("/dashboard/settings/services")
    await intakeRow(owner.page).click()
    const who = owner.page.getByTestId("service-who")
    await who.getByRole("button", { name: colleagueName! }).click()
    await expect(owner.page.getByRole("dialog")).toContainText(`Stop offering Intake with ${colleagueName}?`)
    await owner.page.getByRole("button", { name: "Stop offering" }).click()
    await expect(who.getByRole("button", { name: colleagueName! })).toHaveAttribute("aria-pressed", "false")

    expect(await colleagueIntake(colleagueApi), "the colleague's own list has no Intake").toBeUndefined()
    colleague = await signInAs(browser, COLLEAGUE.email, COLLEAGUE.password)
    await colleague.page.goto("/dashboard/settings/services")
    await expect(colleague.page.getByRole("button", { name: /^Session \d+ min/ })).toBeVisible()
    await expect(intakeRow(colleague.page)).toHaveCount(0)

    // Only the owner offers it now, so this is the owner's copy; putting the colleague back copies it.
    const saved = owner.page.waitForResponse(
      (r) => r.request().method() === "PATCH" && r.url().includes("/api/practice/services?"),
    )
    await owner.page.getByRole("radiogroup", { name: "Where it happens" }).getByRole("radio", { name: "Video" }).click()
    expect((await saved).ok()).toBe(true)
    await who.getByRole("button", { name: colleagueName! }).click()
    await expect(who.getByRole("button", { name: colleagueName! })).toHaveAttribute("aria-pressed", "true")

    expect(await colleagueIntake(colleagueApi)).toMatchObject({ duration_minutes: 60, where_offered: "video" })
    await colleague.page.reload()
    await intakeRow(colleague.page).click()
    await expect(intakeRow(colleague.page)).toHaveAccessibleName(/^Intake 60 min/)
    await expect(
      colleague.page.getByRole("radiogroup", { name: "Where it happens" }).getByRole("radio", { name: "Video" }),
    ).toHaveAttribute("aria-checked", "true")
    await expect(colleague.page.getByTestId("service-who")).toHaveCount(0)
  } finally {
    await colleague?.context.close()
    await owner.context.close()
  }
})
