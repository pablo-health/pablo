// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The practice owner sees a colleague's visit on the practice calendar
 * without the client's name, and the colleague, who is neither owner nor
 * admin, is refused the summary. What the colleague sees of the calendar is
 * calendar-visibility.spec.ts's.
 *
 * What only the real stack can prove: two real accounts resolve to one
 * practice, the visit written as the colleague is read past the row policies
 * by the practice directory's function, and the owner is judged by the
 * practice's own owner record. The counts per clinician, group meetings,
 * covering grants and every refusal are in
 * tests_integration/api/test_practice_overview_routes.py.
 *
 * In a practice of its own with two clinicians (fixtures/freshPractice.ts,
 * "overview"): the admins spec makes its colleague an admin.
 */

import { expect, test } from "../fixtures/auth"
import { ApiClient, ApiError, ensureEmulatorUser } from "../fixtures/api"
import { freshPracticeApi } from "../fixtures/freshPractice"
import { freeStart, givePatient } from "../fixtures/scenarios"

const COLLEAGUE = {
  email: "e2e-fresh-overview-colleague@example.com",
  password: "E2e-fresh-overview-colleague-password-long-enough",
}

interface Block {
  id: string
  clinician_ids: string[]
  patient_id: string | null
  first_name: string | null
  last_name: string | null
}

async function status(api: ApiClient, path: string): Promise<number> {
  return api.get(path).then(
    () => 200,
    (error: unknown) => {
      if (error instanceof ApiError) return error.status
      throw error
    },
  )
}

test("the owner sees a colleague's visit without the client's name; the colleague is refused the summary", async () => {
  const owner = await freshPracticeApi("overview")
  await ensureEmulatorUser(COLLEAGUE.email, COLLEAGUE.password)
  const colleague = await ApiClient.forUser(COLLEAGUE.email, COLLEAGUE.password)
  const me = await colleague.get<{ id: string }>("/api/users/me")

  // A time the colleague's calendar is free: a retry or an earlier run left visits on it.
  const from = new Date(Date.UTC(2030, 0, 7, 9))
  const start = await freeStart(colleague, {
    from,
    to: new Date(from.getTime() + 300 * 24 * 60 * 60_000),
    minutes: 50,
    stepMinutes: 10,
  })
  const client = await givePatient(colleague, { first_name: "Overview", last_name: "Client" })
  const visit = await colleague.post<{ id: string }>("/api/appointments", {
    patient_id: client.id,
    title: "Session",
    start_at: start.toISOString(),
    end_at: new Date(start.getTime() + 50 * 60_000).toISOString(),
    duration_minutes: 50,
    session_type: "individual",
  })
  const window = new URLSearchParams({
    start: new Date(start.getTime() - 60 * 60_000).toISOString(),
    end: new Date(start.getTime() + 2 * 60 * 60_000).toISOString(),
  })

  const calendar = await owner.get<{ blocks: Block[] }>(`/api/practice/calendar?${window}`)
  const block = calendar.blocks.find((b) => b.id === visit.id)
  expect(block, "the colleague's visit is on the owner's practice calendar").toBeDefined()
  expect(block).toMatchObject({
    clinician_ids: [me.id],
    patient_id: null,
    first_name: null,
    last_name: null,
  })
  expect(JSON.stringify(calendar)).not.toContain("Overview")

  expect(await status(colleague, `/api/practice/summary?${window}`)).toBe(403)
})
