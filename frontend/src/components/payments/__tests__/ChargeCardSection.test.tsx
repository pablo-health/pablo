// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * ChargeCardSection tests.
 *
 * The paths worth holding still are the ones that involve somebody's money:
 * a decline has to say why and offer a retry that is a fresh, explicit charge;
 * a client with no card must be offered one rather than shown a dead button;
 * and the figure on the button has to be the figure that gets sent. The
 * payment hooks are mocked so each state can be driven directly, and
 * `AddCardDialog` is stubbed because Stripe.js is not under test here.
 */

import { describe, it, expect, vi, beforeEach } from "vitest"
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"

import { ChargeCardSection } from "../ChargeCardSection"
import { ApiError } from "@/lib/api/client"
import type { CardOnFileResponse, ChargeResponse } from "@/types/payments"

const mockUsePatientCard = vi.fn()
const mockUseChargeAmount = vi.fn()
const mockUseCardPaymentsConfigured = vi.fn()
const mockCharge = vi.fn()
const mockUseCreateCharge = vi.fn()

vi.mock("@/hooks/usePayments", () => ({
  usePatientCard: (...args: unknown[]) => mockUsePatientCard(...args),
  useChargeAmount: (...args: unknown[]) => mockUseChargeAmount(...args),
  useCardPaymentsConfigured: () => mockUseCardPaymentsConfigured(),
  useCreateCharge: (...args: unknown[]) => mockUseCreateCharge(...args),
}))

vi.mock("../AddCardDialog", () => ({
  AddCardDialog: () => null,
}))

const CARD: CardOnFileResponse = {
  brand: "visa",
  last4: "4242",
  exp_month: 4,
  exp_year: 2030,
  chargeable: true,
}

function charge(overrides: Partial<ChargeResponse> = {}): ChargeResponse {
  return {
    id: "charge-1",
    amount_cents: 15000,
    currency: "usd",
    status: "succeeded",
    status_detail: null,
    appointment_id: null,
    kind: "session",
    claim_id: null,
    write_off_reason: null,
    note: null,
    method: "card",
    payment_reference: null,
    settled_by_charge_id: null,
    created_at: "2026-05-24T10:00:00Z",
    updated_at: "2026-05-24T10:00:01Z",
    ...overrides,
  }
}

describe("ChargeCardSection", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockUseCardPaymentsConfigured.mockReturnValue(true)
    mockUsePatientCard.mockReturnValue({ data: CARD, isLoading: false, error: null })
    mockUseChargeAmount.mockReturnValue({
      data: {
        amount_cents: 15000,
        currency: "usd",
        application_fee_bps: 0,
        application_fee_cents: 0,
      },
      isLoading: false,
      error: null,
    })
    mockCharge.mockResolvedValue(charge())
    mockUseCreateCharge.mockReturnValue({ mutateAsync: mockCharge, isPending: false })
  })

  it("offers no charge when the preview fails, since the fee is unknown", async () => {
    const refetch = vi.fn()
    mockUseChargeAmount.mockReturnValue({
      data: undefined,
      isLoading: false,
      error: new Error("503"),
      refetch,
    })
    render(<ChargeCardSection patientId="patient-1" />)

    expect(screen.getByRole("alert")).toHaveTextContent(/could not be loaded/)
    expect(screen.queryByLabelText("Amount")).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /Charge/ })).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: "Try again" }))
    expect(refetch).toHaveBeenCalled()
    expect(mockCharge).not.toHaveBeenCalled()
  })

  it("shows the card and the amount before anything is charged", () => {
    render(<ChargeCardSection patientId="patient-1" />)

    expect(screen.getByText("Visa •••• 4242")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Charge $150.00" })).toBeInTheDocument()
  })

  it("charges the resolved amount and reports what was charged", async () => {
    const user = userEvent.setup()
    render(<ChargeCardSection patientId="patient-1" />)

    await user.click(screen.getByRole("button", { name: "Charge $150.00" }))

    // No amount is sent: the backend resolves the same rate it previewed, and
    // echoing it back would let the two drift.
    expect(mockCharge).toHaveBeenCalledWith({ patientId: "patient-1", data: {} })
    expect(await screen.findByText(/Charged \$150\.00 to Visa •••• 4242\./)).toBeInTheDocument()
  })

  it("shows the processor's reason for a decline and offers an explicit retry", async () => {
    const user = userEvent.setup()
    mockCharge.mockResolvedValue(
      charge({ status: "failed", status_detail: "insufficient_funds" }),
    )
    render(<ChargeCardSection patientId="patient-1" />)

    await user.click(screen.getByRole("button", { name: "Charge $150.00" }))

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The card has insufficient funds.",
    )
    // A retry is a new charge the clinician asks for — nothing re-fires on
    // its own.
    const retry = await screen.findByRole("button", { name: "Try again" })
    expect(mockCharge).toHaveBeenCalledTimes(1)

    mockCharge.mockResolvedValue(charge())
    await user.click(retry)

    await waitFor(() => expect(mockCharge).toHaveBeenCalledTimes(2))
    expect(await screen.findByText(/Charged \$150\.00/)).toBeInTheDocument()
  })

  it("renders an unrecognised decline code rather than inventing copy", async () => {
    const user = userEvent.setup()
    mockCharge.mockResolvedValue(
      charge({ status: "failed", status_detail: "some_new_code" }),
    )
    render(<ChargeCardSection patientId="patient-1" />)

    await user.click(screen.getByRole("button", { name: "Charge $150.00" }))

    expect(await screen.findByRole("alert")).toHaveTextContent("some_new_code")
  })

  it("offers to add a card instead of dead-ending when there is none", () => {
    mockUsePatientCard.mockReturnValue({ data: null, isLoading: false, error: null })
    render(<ChargeCardSection patientId="patient-1" />)

    expect(screen.getByText("No card on file for this client.")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: /add a card/i })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /^Charge/ })).not.toBeInTheDocument()
  })

  it("asks for an amount when no rate is set, and sends what was typed", async () => {
    const user = userEvent.setup()
    mockUseChargeAmount.mockReturnValue({
      data: {
        amount_cents: null,
        currency: "usd",
        application_fee_bps: 0,
        application_fee_cents: null,
      },
      isLoading: false,
      error: null,
    })
    render(<ChargeCardSection patientId="patient-1" />)

    const button = screen.getByRole("button", { name: "Charge card" })
    expect(button).toBeDisabled()

    await user.type(screen.getByLabelText("Amount"), "160.10")
    await user.click(screen.getByRole("button", { name: "Charge $160.10" }))

    expect(mockCharge).toHaveBeenCalledWith({
      patientId: "patient-1",
      data: { amount_cents: 16010 },
    })
  })

  it("says nothing about a fee when there is none", () => {
    render(<ChargeCardSection patientId="patient-1" />)

    expect(screen.queryByText(/platform fee/)).not.toBeInTheDocument()
  })

  it("shows the fee on the resolved amount before charging", () => {
    mockUseChargeAmount.mockReturnValue({
      data: {
        amount_cents: 15000,
        currency: "usd",
        application_fee_bps: 20,
        application_fee_cents: 30,
      },
      isLoading: false,
      error: null,
    })
    render(<ChargeCardSection patientId="patient-1" />)

    expect(
      screen.getByText("A 0.2% platform fee ($0.30) comes out of this payment."),
    ).toBeInTheDocument()
  })

  it("works the fee out for an amount the clinician types", async () => {
    const user = userEvent.setup()
    mockUseChargeAmount.mockReturnValue({
      data: {
        amount_cents: null,
        currency: "usd",
        application_fee_bps: 20,
        application_fee_cents: null,
      },
      isLoading: false,
      error: null,
    })
    render(<ChargeCardSection patientId="patient-1" />)

    expect(screen.queryByText(/platform fee/)).not.toBeInTheDocument()
    await user.type(screen.getByLabelText("Amount"), "123.45")

    expect(
      screen.getByText("A 0.2% platform fee ($0.25) comes out of this payment."),
    ).toBeInTheDocument()
  })

  it("renders nothing when the practice takes no cards", () => {
    mockUseCardPaymentsConfigured.mockReturnValue(false)

    const { container } = render(<ChargeCardSection patientId="patient-1" />)

    expect(container).toBeEmptyDOMElement()
  })

  it("renders nothing until it is known whether the practice takes cards", () => {
    mockUseCardPaymentsConfigured.mockReturnValue(undefined)
    // A disabled query is not loading, so this is what the card read looks like.
    mockUsePatientCard.mockReturnValue({ data: undefined, isLoading: false, error: null })

    const { container } = render(<ChargeCardSection patientId="patient-1" />)

    expect(container).toBeEmptyDOMElement()
  })

  it("asks a role that does not see the rate for the amount, saying why", async () => {
    const user = userEvent.setup()
    mockUseChargeAmount.mockReturnValue({
      data: {
        amount_cents: null,
        currency: "usd",
        application_fee_bps: 0,
        application_fee_cents: null,
        rate_hidden: true,
      },
      isLoading: false,
      error: null,
    })
    render(<ChargeCardSection patientId="patient-1" />)

    expect(screen.getByText(/doesn't show their rate/)).toBeInTheDocument()
    expect(screen.queryByText(/No rate is set/)).not.toBeInTheDocument()
    await user.type(screen.getByLabelText("Amount"), "40")
    await user.click(screen.getByRole("button", { name: "Charge $40.00" }))
    expect(mockCharge).toHaveBeenCalledWith({
      patientId: "patient-1",
      data: { amount_cents: 4000 },
    })
  })

  it("charges against the session's visit, previewing that visit's rate", async () => {
    const user = userEvent.setup()
    mockCharge.mockResolvedValueOnce(
      charge({ status: "failed", status_detail: "insufficient_funds" }),
    )
    render(<ChargeCardSection patientId="patient-1" appointmentId="visit-1" />)

    expect(mockUseChargeAmount).toHaveBeenCalledWith("patient-1", "visit-1")
    await user.click(screen.getByRole("button", { name: "Charge $150.00" }))
    await user.click(await screen.findByRole("button", { name: "Try again" }))

    // The decline and the retry both name the visit, so the ledger holds one bill for it.
    await waitFor(() => expect(mockCharge).toHaveBeenCalledTimes(2))
    for (const call of mockCharge.mock.calls) {
      expect(call[0]).toEqual({ patientId: "patient-1", data: { appointment_id: "visit-1" } })
    }
  })

  it.each([
    [false, { amount_cents: 9000, appointment_id: "visit-1" }],
    // The visit may have a rate this role cannot see, which a typed amount would not match.
    [true, { amount_cents: 9000 }],
  ])("sends a typed amount with the visit unless the rate is hidden (%s)", async (hidden, data) => {
    const user = userEvent.setup()
    mockUseChargeAmount.mockReturnValue({
      data: {
        amount_cents: null,
        currency: "usd",
        application_fee_bps: 0,
        application_fee_cents: null,
        rate_hidden: hidden,
      },
      isLoading: false,
      error: null,
    })
    render(<ChargeCardSection patientId="patient-1" appointmentId="visit-1" />)

    await user.type(screen.getByLabelText("Amount"), "90")
    await user.click(screen.getByRole("button", { name: "Charge $90.00" }))

    expect(mockCharge).toHaveBeenCalledWith({ patientId: "patient-1", data })
  })

  it("says why a visit with a claim open is refused", async () => {
    const user = userEvent.setup()
    mockCharge.mockRejectedValue(
      new ApiError(
        "CONFLICT",
        "This visit has an insurance claim open. Charge the copay instead.",
        undefined,
        409,
      ),
    )
    render(<ChargeCardSection patientId="patient-1" appointmentId="visit-1" />)

    await user.click(screen.getByRole("button", { name: "Charge $150.00" }))

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "This visit has an insurance claim open. Charge the copay instead.",
    )
  })
})
