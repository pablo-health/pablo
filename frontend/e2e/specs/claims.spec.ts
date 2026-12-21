// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Filing a claim: from a visit nobody has billed to a claim at the payer.
 *
 * This is the path the whole billing surface exists for, and until now no
 * test walked it in a browser — which is how the fake clearinghouse came to
 * be serving an endpoint claims are no longer submitted to without anything
 * noticing.
 *
 * It now runs the whole way to paid. It used to stop at the clearinghouse,
 * because writing it further surfaced defects that made "paid" unreachable:
 * the harness answered none of the three paths the adapter calls, it served
 * the submission accept where a 277CA report belongs, and money could not be
 * booked from the state the claim was actually in (PABLO-1qox, PABLO-ukzm).
 *
 * Those are fixed, so the assertion that matters is here rather than in a
 * bead: a payer's money reaches a claim, and the claim says so. This is the
 * only test that crosses the pipeline, the database, the row policy and the
 * browser at once, which is the combination every one of those defects hid
 * behind.
 */

import { expect, test } from "../fixtures/auth"
import { clearinghouse } from "../fixtures/clearinghouse"
import {
  giveCoverage,
  giveInsurablePatient,
  givePracticeReadyToBill,
  giveVisitReadyToBill,
} from "../fixtures/scenarios"
import { billingMenuLink } from "../fixtures/billing"

/** A routine 50-minute psychotherapy visit, coded to full specificity. */
const ROUTINE_VISIT = {
  service_code: "90834",
  diagnosis_codes: ["F41.1"],
  place_of_service: "11" as const,
  unit_count: 1,
}

/**
 * What the visit is billed at. It lives on the client, not on the visit —
 * the claim resolves the rate the same way the charge action does (client
 * override first, then the appointment type's default), so a client with no
 * rate produces a claim with nothing to charge and cannot be filed.
 */
const RATE_CENTS = 15000

// Serial, and the order matters: resetting the fake cancels the receipts
// it has queued, so a test that resets would cancel the acknowledgement
// and the remittance another test is still waiting for. The one that
// waits goes last.
test.describe.serial("filing a claim", () => {
  test("a category-level diagnosis is stopped before anything is sent", async ({
    api,
    signedInPage: page,
  }) => {
    await clearinghouse.reset()
    await givePracticeReadyToBill(api)
    const patient = await giveInsurablePatient(api, { rate_cents: RATE_CENTS })
    await giveCoverage(api, patient.id)
    // F41 is the category. A payer wants F41.1 — the billable code beneath it.
    await giveVisitReadyToBill(api, patient.id, { ...ROUTINE_VISIT, diagnosis_codes: ["F41"] })

    await page.goto("/dashboard/billing")
    const row = page.getByTestId("unbilled-row").filter({ hasText: patient.first_name })
    await row.getByTestId("file-claim").click()

    // The scrub is the point: this is caught here, for free, instead of
    // coming back from the payer as a rejection in three weeks.
    await expect(page.getByTestId("review-and-file")).toBeDisabled()
    expect(await clearinghouse.submissions()).toHaveLength(0)
  })
  test("a covered visit is scrubbed, filed, acknowledged, and paid", async ({
    api,
    signedInPage: page,
  }) => {
    await clearinghouse.reset()
    await givePracticeReadyToBill(api)
    const patient = await giveInsurablePatient(api, { rate_cents: RATE_CENTS })
    await giveCoverage(api, patient.id)
    await giveVisitReadyToBill(api, patient.id, ROUTINE_VISIT)

    await page.goto("/dashboard/billing")

    // The visit is waiting to be billed, and because the client has coverage
    // the queue offers the claim rather than only the card.
    const row = page.getByTestId("unbilled-row").filter({ hasText: patient.first_name })
    await expect(row).toBeVisible()
    await row.getByTestId("file-claim").click()

    // Review is a stop, not a formality: nothing leaves until somebody
    // presses the second button.
    const file = page.getByTestId("review-and-file")
    await expect(file).toBeEnabled()
    expect(await clearinghouse.submissions()).toHaveLength(0)
    await file.click()

    // The claim is on the tracker, and the copy never says "Sent" before it
    // has been: it is queued, and still ours, until the clearinghouse has it.
    await billingMenuLink(page, "Claims").click()
    const claim = page.getByTestId("claims-tracker-row").first()
    await expect(claim).toBeVisible()
    await expect(claim).toHaveAttribute("data-state", "validated")
    expect(await clearinghouse.submissions()).toHaveLength(0)

    // Confirming a claim only marks it ready. The pipeline inside the API is
    // what sends it, on its own interval — a minute in this stack, five in a
    // default one — so this waits on the clearinghouse's log rather than on
    // the screen.
    await expect
      .poll(async () => (await clearinghouse.submissions()).length, {
        timeout: 120_000,
        intervals: [3_000],
      })
      .toBe(1)

    const [submission] = await clearinghouse.submissions()
    // The endpoint matters: submission moved to the vendor's native API, and
    // the harness served only the old path for a while with nothing noticing.
    expect(submission.path).toContain("/professional-claim-submissions")
    // And the key matters: it is what makes a resend a replay rather than a
    // second claim for the same visit.
    expect(submission.headers["idempotency-key"]).toBeTruthy()

    const stateNow = async () => {
      await page.reload()
      await billingMenuLink(page, "Claims").click()
      return (await claim.getAttribute("data-state")) ?? ""
    }

    // The clearinghouse acknowledges, then the payer's 835 arrives, both on
    // the harness's own timers and both delivered to the webhook. The
    // therapist's screen is what is asserted, because that is where the
    // answer has to appear — a claim that is paid in the database and still
    // says "submitted" on the tracker has not told anybody anything.
    //
    // NO INTERMEDIATE STATE IS ASSERTED, including "submitted". The claim
    // can be acknowledged before a poll ever observes it there, so asserting
    // the rung makes the test fail on a fast answer — which is the good
    // case. Whether the payer's own acknowledgement is seen at all is the
    // payer's business too: the test payer sends only a clearinghouse-sourced
    // 277CA, and an 835 books from wherever the claim is waiting.
    await expect.poll(stateNow, { timeout: 180_000, intervals: [5_000] }).toBe("paid")

    // And the money is the payer's, not a placeholder: what was charged is
    // what came back, read from the API the client itself reads.
    const claimId = await claim.getAttribute("data-claim-id")
    const paid = await api.get<{ total_paid_cents: number; total_charge_cents: number }>(
      `/api/claims/${claimId}`,
    )
    expect(paid.total_paid_cents).toBe(RATE_CENTS)
    expect(paid.total_paid_cents).toBe(paid.total_charge_cents)
  })

  // A diagnosis outside the mental-health chapter is saved through the editor
  // and reaches the payer, so every code in the release is a code a visit can carry.
  test("a visit coded outside mental health files with those codes", async ({
    api,
    signedInPage: page,
  }) => {
    await givePracticeReadyToBill(api)
    const patient = await giveInsurablePatient(api, { rate_cents: RATE_CENTS })
    await giveCoverage(api, patient.id)
    // L60 is a category, so the scrub stops on it and offers the codes editor.
    await giveVisitReadyToBill(api, patient.id, { ...ROUTINE_VISIT, diagnosis_codes: ["L60"] })

    await page.goto("/dashboard/billing")
    const row = page.getByTestId("unbilled-row").filter({ hasText: patient.first_name })
    await row.getByTestId("file-claim").click()

    const dialog = page.getByRole("dialog")
    const file = page.getByTestId("review-and-file")
    await expect(file).toBeDisabled()
    const codes = dialog.getByTestId("visit-codes")
    await codes.getByLabel("Diagnoses").fill("L60.0, M79.671")
    await codes.getByRole("button", { name: "Save codes" }).click()

    // Saving rebuilds the claim; the rebuilt one is clean, so the editor closes.
    await expect(file).toBeEnabled()
    await file.click()

    // The pipeline sends on its own interval; the submission is picked out by
    // its codes, since the case above sent one too.
    const carries = (r: { json: unknown }) => JSON.stringify(r.json).includes('"L600"')
    await expect
      .poll(async () => (await clearinghouse.submissions()).filter(carries).length, {
        timeout: 120_000,
        intervals: [3_000],
      })
      .toBe(1)
    const [submission] = (await clearinghouse.submissions()).filter(carries)
    const sent = submission.json as {
      claimInformation: {
        healthCareCodeInformation: { diagnosisTypeCode: string; diagnosisCode: string }[]
      }
    }
    expect(sent.claimInformation.healthCareCodeInformation).toEqual([
      { diagnosisTypeCode: "ABK", diagnosisCode: "L600" },
      { diagnosisTypeCode: "ABF", diagnosisCode: "M79671" },
    ])
  })

  // Last: the claim it queues is sent on the pipeline's own interval, and the
  // cases above count what reaches the clearinghouse.
  test("a visit with no service code is coded from the review, then files", async ({
    api,
    signedInPage: page,
  }) => {
    await givePracticeReadyToBill(api)
    const patient = await giveInsurablePatient(api, { rate_cents: RATE_CENTS })
    await giveCoverage(api, patient.id)
    await api.patch(`/api/patients/${patient.id}`, { superbill_includes_diagnosis: true })
    // What a booked and noted visit carries today: diagnoses from the problem
    // list, and no service code, since no screen used to set one.
    const { diagnosis_codes, place_of_service, unit_count } = ROUTINE_VISIT
    await giveVisitReadyToBill(api, patient.id, { diagnosis_codes, place_of_service, unit_count })

    await page.goto("/dashboard/billing")
    const row = page.getByTestId("unbilled-row").filter({ hasText: patient.first_name })
    await row.getByTestId("file-claim").click()

    const dialog = page.getByRole("dialog")
    await expect(dialog.getByText("Line 1 has no service code.")).toBeVisible()
    const file = page.getByTestId("review-and-file")
    await expect(file).toBeDisabled()

    const codes = dialog.getByTestId("visit-codes")
    await codes.getByLabel("Service code").fill("90837")
    await codes.getByRole("button", { name: "Save codes" }).click()

    // Saving the codes rebuilds the claim, and the rebuilt one is clean.
    await expect(file).toBeEnabled()
    await file.click()
    // Filing takes the visit off the queue, and the dialog with its row, so
    // the outcome is read from the client's claims: one filed, coded 90837.
    await expect
      .poll(async () => {
        const { data } = await api.get<{
          data: { state: string; lines: { cpt: string | null }[] }[]
        }>(`/api/patients/${patient.id}/claims`)
        return data.filter((c) => c.state !== "draft").map((c) => c.lines.map((l) => l.cpt))
      })
      .toEqual([["90837"]])

    // The superbill reads the same codes off the visit's claim.
    const day = (offset: number) =>
      new Date(Date.now() + offset * 24 * 60 * 60 * 1000).toISOString().slice(0, 10)
    const pdf = await api.getBytes(
      `/api/patients/${patient.id}/superbill?start=${day(-7)}&end=${day(1)}`,
    )
    expect(pdf.toString("latin1")).toContain("90837")
    expect(pdf.toString("latin1")).toContain("F41.1")
  })
})
