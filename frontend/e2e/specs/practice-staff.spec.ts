// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * @practice-staff: a staff member joins by invitation as staff, holding the
 * roles the invitation named, and never becomes a clinician: they can't be
 * made a client's primary and can't book a visit as themselves. When the owner
 * removes them, their roles, staff row and admin go with them.
 *
 * What only the real stack can prove: redeem writes the kind and roles into
 * the practice's own schema, and the next requests of the owner and the staff
 * member are judged by them. Refusals for every role, the database guards and
 * the audit rows are in tests_integration/api/test_practice_roles_routes.py
 * and tests_integration/database/test_staff_guards_db.py.
 *
 * Each run invites its own staff member into the "invites" practice.
 */

import { ApiClient, ApiError, ensureEmulatorUser } from "../fixtures/api"
import { expect, test } from "../fixtures/auth"
import { freshPracticeApi } from "../fixtures/freshPractice"
import { firstLink, mail } from "../fixtures/mail"
import { givePatient } from "../fixtures/scenarios"

const PASSWORD = "E2e-practice-staff-password-long-enough"

interface Member {
  user_id: string
  email: string
  kind: "clinician" | "staff"
  roles: string[]
  is_admin: boolean
}

/** The refusal's status and error code, or 200 when the call succeeded. */
async function refusal(call: Promise<unknown>): Promise<[number, string]> {
  return call.then(
    () => [200, ""],
    (error: unknown) => {
      if (!(error instanceof ApiError)) throw error
      const body = JSON.parse(error.body) as { error?: { code?: string } }
      return [error.status, body.error?.code ?? ""]
    },
  )
}

async function joinAsStaff(owner: ApiClient, run: string): Promise<[ApiClient, Member]> {
  const email = `e2e-staff-${run}@example.com`
  const created = await owner.post<{ kind: string; roles: string[] }>("/api/practice/invites", {
    email,
    kind: "staff",
    roles: ["biller"],
  })
  expect([created.kind, created.roles]).toEqual(["staff", ["biller"]])
  const token = new URL(firstLink(await mail.waitFor(email))).hash.slice(1)
  await ensureEmulatorUser(email, PASSWORD)
  const staff = await ApiClient.forUser(email, PASSWORD)
  await staff.post("/api/invites/redeem", { token, confirm_mismatch: false })
  const listed = await owner.get<{ members: Member[] }>("/api/practice/roles")
  const member = listed.members.find((m) => m.email === email)
  expect(member, "the owner sees the new member").toBeDefined()
  return [staff, member as Member]
}

test.describe("@practice-staff a staff member never acts as a clinician", () => {
  test("an invited staff member joins as staff and can't be made a client's primary", async ({}, testInfo) => {
    const owner = await freshPracticeApi("invites")
    const [staff, member] = await joinAsStaff(owner, `${Date.now()}-${testInfo.retry}`)
    expect([member.kind, member.roles]).toEqual(["staff", ["biller"]])
    const status = await staff.get<{ member_kind: string; practice_roles: string[] }>(
      "/api/users/me/status",
    )
    expect([status.member_kind, status.practice_roles]).toEqual(["staff", ["biller"]])

    const client = await givePatient(owner, { first_name: "Kept", last_name: "Primary" })
    expect(
      await refusal(
        owner.post(`/api/patients/${client.id}/transfer`, { to_user_id: member.user_id }),
      ),
      "made primary",
    ).toEqual([422, "NOT_A_CLINICIAN"])
    expect(
      await refusal(owner.put(`/api/patients/${client.id}/clinicians/${member.user_id}`, {
          role: "co_treating",
        })),
      "made co-treating",
    ).toEqual([422, "NOT_A_CLINICIAN"])
    expect(await refusal(staff.post("/api/appointments", {})), "books as themselves").toEqual([
      403,
      "NOT_A_CLINICIAN",
    ])
  })

  test("the owner removes a staff biller and every role goes with them", async ({}, testInfo) => {
    const owner = await freshPracticeApi("invites")
    const [staff, member] = await joinAsStaff(owner, `${Date.now()}-${testInfo.retry}`)
    await owner.put(`/api/practice/roles/${member.user_id}/front_desk`, {})
    await owner.put(`/api/practice/admins/${member.user_id}`, {})
    const before = await owner.get<{ members: Member[] }>("/api/practice/roles")
    const held = before.members.find((m) => m.user_id === member.user_id)
    expect([held?.roles, held?.is_admin]).toEqual([["biller", "front_desk"], true])

    const removed = await owner.post<{ clients_handed_over: number }>(
      `/api/practice/members/${member.user_id}/remove`,
      {},
    )
    expect(removed.clients_handed_over).toBe(0)
    const after = await owner.get<{ members: Member[] }>("/api/practice/roles")
    expect(after.members.map((m) => m.user_id)).not.toContain(member.user_id)
    expect((await refusal(staff.get("/api/practice/roles")))[0], "cut off").not.toBe(200)
  })
})
