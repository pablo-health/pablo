// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * RecordPaymentDialog tests.
 *
 * The behaviours worth pinning are the ones that encode a decision rather
 * than a layout: card is not offerable, `other` has to say what it was, the
 * amount is not capped at the balance, and a client already in credit does
 * not get a negative figure pre-filled. "For" picks the visit being paid,
 * and only that visit's rate can settle it; a visit with a claim open is never
 * offered, so its payment is never a full-rate bill beside the payer's answer.
 */

import { describe, it, expect, vi, beforeEach } from "vitest"
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"

import { RecordPaymentDialog } from "../RecordPaymentDialog"

const mockRecordPayment = vi.fn()

let mockUnbilled: Array<Record<string, unknown>> = []
let mockSearch = new URLSearchParams()

vi.mock("@/hooks/usePayments", () => ({
  useRecordPayment: () => ({ mutate: mockRecordPayment, isPending: false }),
}))

vi.mock("@/hooks/useBilling", () => ({
  useUnbilledQueue: () => ({ data: { items: mockUnbilled } }),
}))

vi.mock("@/hooks/usePreferences", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/hooks/usePreferences")>()),
  useUserTimeZone: () => "UTC",
}))

vi.mock("next/navigation", () => ({
  useSearchParams: () => mockSearch,
}))

function unbilled(
  appointmentId: string,
  sessionDate: string,
  amountCents: number,
  patientId = "patient-1",
) {
  return {
    session_id: `session-${appointmentId}`,
    patient_id: patientId,
    patient_name: "Client",
    session_date: sessionDate,
    amount_cents: amountCents,
    currency: "usd",
    appointment_id: appointmentId,
    has_coverage: false,
    copay_cents: null,
    claim: null,
  }
}

function renderDialog(balanceCents: number | null = 15_000) {
  return render(
    <RecordPaymentDialog
      patientId="patient-1"
      balanceCents={balanceCents}
      open
      onOpenChange={() => {}}
    />,
  )
}

async function chooseMethod(user: ReturnType<typeof userEvent.setup>, label: string) {
  await user.click(screen.getByRole("combobox", { name: /how it arrived/i }))
  await user.click(await screen.findByRole("option", { name: label }))
}

describe("RecordPaymentDialog", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockUnbilled = []
    mockSearch = new URLSearchParams()
  })

  it("records a cheque with its number", async () => {
    const user = userEvent.setup()
    renderDialog()

    await chooseMethod(user, "Check")
    await user.type(screen.getByLabelText(/check number/i), "1042")
    await user.click(screen.getByRole("button", { name: /record payment/i }))

    await waitFor(() => expect(mockRecordPayment).toHaveBeenCalled())
    expect(mockRecordPayment.mock.calls[0][0]).toMatchObject({
      patientId: "patient-1",
      data: { amount_cents: 15_000, method: "check", reference: "1042" },
    })
  })

  it("does not offer card", async () => {
    const user = userEvent.setup()
    renderDialog()

    await user.click(screen.getByRole("combobox", { name: /how it arrived/i }))

    expect(await screen.findByRole("option", { name: "Cash" })).toBeInTheDocument()
    expect(screen.queryByRole("option", { name: /card/i })).not.toBeInTheDocument()
  })

  it("refuses 'other' with nothing said about it", async () => {
    const user = userEvent.setup()
    renderDialog()

    await chooseMethod(user, "Something else")
    await user.click(screen.getByRole("button", { name: /record payment/i }))

    expect(await screen.findByRole("alert")).toHaveTextContent(/what this payment was/i)
    expect(mockRecordPayment).not.toHaveBeenCalled()
  })

  it("accepts more than the balance, because paying ahead is ordinary", async () => {
    const user = userEvent.setup()
    renderDialog(10_000)

    const amount = screen.getByLabelText(/amount/i)
    await user.clear(amount)
    await user.type(amount, "250.00")
    await chooseMethod(user, "Cash")
    await user.click(screen.getByRole("button", { name: /record payment/i }))

    await waitFor(() => expect(mockRecordPayment).toHaveBeenCalled())
    expect(mockRecordPayment.mock.calls[0][0].data.amount_cents).toBe(25_000)
  })

  it("does not prefill a negative amount for a client already in credit", () => {
    renderDialog(-5_000)

    // The balance is the practice's debt, not something to record a payment
    // for. Prefilling "-50.00" would be an amount nobody can act on.
    expect(screen.getByLabelText(/amount/i)).toHaveValue("0.00")
  })

  it("starts empty, and records what is typed, for a role that does not see the balance", async () => {
    const user = userEvent.setup()
    renderDialog(null)

    const amount = screen.getByLabelText(/amount/i)
    expect(amount).toHaveValue("")
    await user.type(amount, "80.00")
    await chooseMethod(user, "Cash")
    await user.click(screen.getByRole("button", { name: /record payment/i }))

    await waitFor(() => expect(mockRecordPayment).toHaveBeenCalled())
    expect(mockRecordPayment.mock.calls[0][0].data).toMatchObject({
      amount_cents: 8_000,
      method: "cash",
    })
  })

  it("refuses an amount that is not a number", async () => {
    const user = userEvent.setup()
    renderDialog()

    const amount = screen.getByLabelText(/amount/i)
    await user.clear(amount)
    await user.type(amount, "abc")
    await chooseMethod(user, "Cash")
    await user.click(screen.getByRole("button", { name: /record payment/i }))

    expect(await screen.findByRole("alert")).toBeInTheDocument()
    expect(mockRecordPayment).not.toHaveBeenCalled()
  })

  describe("for a visit", () => {
    beforeEach(() => {
      mockUnbilled = [
        unbilled("appt-new", "2026-06-01T15:00:00Z", 15_000),
        unbilled("appt-old", "2026-05-01T15:00:00Z", 12_000),
        unbilled("appt-other", "2026-04-01T15:00:00Z", 9_000, "patient-2"),
      ]
    })

    it("preselects the visit in ?visit= and fills its rate", async () => {
      mockSearch = new URLSearchParams("tab=billing&visit=appt-new")
      const user = userEvent.setup()
      renderDialog(27_000)

      expect(screen.getByRole("combobox", { name: "For" })).toHaveTextContent(
        "Jun 1, 2026 · $150.00",
      )
      expect(screen.getByLabelText(/amount/i)).toHaveValue("150.00")

      await chooseMethod(user, "Check")
      await user.click(screen.getByRole("button", { name: /record payment/i }))

      await waitFor(() => expect(mockRecordPayment).toHaveBeenCalled())
      expect(mockRecordPayment.mock.calls[0][0].data).toMatchObject({
        amount_cents: 15_000,
        method: "check",
        appointment_id: "appt-new",
      })
    })

    it("defaults to the oldest unbilled visit, and lists only this client's", async () => {
      const user = userEvent.setup()
      renderDialog(27_000)

      expect(screen.getByLabelText(/amount/i)).toHaveValue("120.00")
      await user.click(screen.getByRole("combobox", { name: "For" }))
      const options = (await screen.findAllByRole("option")).map((o) => o.textContent)
      expect(options).toEqual([
        "May 1, 2026 · $120.00",
        "Jun 1, 2026 · $150.00",
        "No specific visit",
      ])
    })

    it("switches to 'No specific visit' when the amount is edited", async () => {
      mockSearch = new URLSearchParams("visit=appt-new")
      const user = userEvent.setup()
      renderDialog(27_000)

      const amount = screen.getByLabelText(/amount/i)
      await user.clear(amount)
      await user.type(amount, "100.00")
      await user.tab()

      expect(screen.getByRole("combobox", { name: "For" })).toHaveTextContent("No specific visit")

      await chooseMethod(user, "Cash")
      await user.click(screen.getByRole("button", { name: /record payment/i }))

      await waitFor(() => expect(mockRecordPayment).toHaveBeenCalled())
      const data = mockRecordPayment.mock.calls[0][0].data
      expect(data.amount_cents).toBe(10_000)
      expect(data.appointment_id).toBeUndefined()
    })

    function withClaim(
      appointmentId: string,
      sessionDate: string,
      frequencyCode: string,
      state = "submitted",
    ) {
      return {
        ...unbilled(appointmentId, sessionDate, 15_000),
        has_coverage: true,
        claim: {
          id: `claim-${appointmentId}`,
          control_number: "C1",
          state,
          frequency_code: frequencyCode,
        },
      }
    }

    it("offers a visit with no claim, a void or an original draft, and no other", async () => {
      mockUnbilled = [
        withClaim("appt-claim", "2026-03-01T15:00:00Z", "1"),
        withClaim("appt-void", "2026-03-02T15:00:00Z", "8"),
        // A replacement draft's parent is with a payer.
        withClaim("appt-correction", "2026-03-15T15:00:00Z", "7", "draft"),
        withClaim("appt-draft", "2026-04-01T15:00:00Z", "1", "draft"),
        unbilled("appt-self", "2026-05-01T15:00:00Z", 12_000),
      ]
      const user = userEvent.setup()
      renderDialog(27_000)

      // The oldest payable visit, not the older one with a claim.
      expect(screen.getByRole("combobox", { name: "For" })).toHaveTextContent(
        "Mar 2, 2026 · $150.00",
      )
      await user.click(screen.getByRole("combobox", { name: "For" }))
      const options = (await screen.findAllByRole("option")).map((o) => o.textContent)
      expect(options).toEqual([
        "Mar 2, 2026 · $150.00",
        "Apr 1, 2026 · $150.00",
        "May 1, 2026 · $120.00",
        "No specific visit",
      ])
    })

    it("records a ?visit= with an open claim against no visit, at the balance", async () => {
      mockUnbilled = [
        withClaim("appt-claim", "2026-03-01T15:00:00Z", "1"),
        unbilled("appt-self", "2026-05-01T15:00:00Z", 12_000),
      ]
      mockSearch = new URLSearchParams("tab=billing&visit=appt-claim")
      const user = userEvent.setup()
      renderDialog(4_000)

      expect(screen.getByRole("combobox", { name: "For" })).toHaveTextContent("No specific visit")
      expect(screen.getByLabelText(/amount/i)).toHaveValue("40.00")

      await chooseMethod(user, "Cash")
      await user.click(screen.getByRole("button", { name: /record payment/i }))

      await waitFor(() => expect(mockRecordPayment).toHaveBeenCalled())
      const data = mockRecordPayment.mock.calls[0][0].data
      expect(data.amount_cents).toBe(4_000)
      expect(data.appointment_id).toBeUndefined()
    })

    it("keeps 'No specific visit' when the list arrives after the amount is typed", async () => {
      const visitsLater = mockUnbilled
      mockUnbilled = []
      const user = userEvent.setup()
      const { rerender } = renderDialog(27_000)

      const amount = screen.getByLabelText(/amount/i)
      await user.clear(amount)
      await user.type(amount, "40.00")
      mockUnbilled = visitsLater
      rerender(
        <RecordPaymentDialog
          patientId="patient-1"
          balanceCents={27_000}
          open
          onOpenChange={() => {}}
        />,
      )

      expect(screen.getByRole("combobox", { name: "For" })).toHaveTextContent("No specific visit")
      expect(amount).toHaveValue("40.00")
    })
  })
})
