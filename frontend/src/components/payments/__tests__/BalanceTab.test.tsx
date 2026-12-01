// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * BalanceTab tests — the chart's "what do they owe, and why" surface.
 *
 * Covers the states a practice actually meets: a balance with the rows
 * behind it grouped by visit, a settled account, a credit the practice owes,
 * the charge action appearing only when there is something to charge and a
 * card to charge it to, a decline that keeps its reason, and a deployment
 * with no card processing at all — where the balance still totals, because
 * the money is owed either way.
 */

import { describe, it, expect, vi, beforeEach } from "vitest"
import { render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"

import { BalanceTab } from "../BalanceTab"
import type {
  BalanceResponse,
  CardOnFileResponse,
  ChargeResponse,
  VisitBalanceResponse,
} from "@/types/payments"

const mockUsePatientBalance = vi.fn()
const mockUsePatientCharges = vi.fn()
const mockUsePatientCard = vi.fn()
const mockUseCardPaymentsConfigured = vi.fn()
const mockUseChargeAmount = vi.fn()
const mockChargeBalance = vi.fn()
const mockFetchStatement = vi.fn()
const mockCreateWriteOff = vi.fn()
const mockRecordPayment = vi.fn()

vi.mock("@/hooks/usePayments", () => ({
  usePatientBalance: (...args: unknown[]) => mockUsePatientBalance(...args),
  usePatientCharges: (...args: unknown[]) => mockUsePatientCharges(...args),
  usePatientCard: (...args: unknown[]) => mockUsePatientCard(...args),
  useCardPaymentsConfigured: () => mockUseCardPaymentsConfigured(),
  useChargeAmount: (...args: unknown[]) => mockUseChargeAmount(...args),
  useChargeBalance: () => ({
    mutateAsync: mockChargeBalance,
    isPending: false,
  }),
  useCreateWriteOff: () => ({
    mutate: mockCreateWriteOff,
    isPending: false,
  }),
  useRecordPayment: () => ({
    mutate: mockRecordPayment,
    isPending: false,
  }),
}))

// The superbill dialog reads the client's diagnosis setting off the chart.
vi.mock("@/hooks/usePatients", () => ({
  usePatient: () => ({ data: { superbill_includes_diagnosis: false } }),
  useUpdatePatient: () => ({ mutateAsync: vi.fn(), isPending: false }),
}))

vi.mock("@/lib/access/readOnlyMode", () => ({
  useReadOnlyMode: () => ({ readOnly: false }),
}))

vi.mock("@/lib/api/payments", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/payments")>()
  return { ...actual, fetchStatement: (...args: unknown[]) => mockFetchStatement(...args) }
})

const VISIT = "visit-1"

const CARD: CardOnFileResponse = {
  brand: "visa",
  last4: "4242",
  exp_month: 4,
  exp_year: 2030,
  chargeable: true,
}

function visit(overrides: Partial<VisitBalanceResponse> = {}): VisitBalanceResponse {
  return {
    appointment_id: VISIT,
    owed_cents: 0,
    collected_cents: 0,
    written_off_cents: 0,
    adjusted_cents: 0,
    credited_cents: 0,
    balance_cents: 0,
    ...overrides,
  }
}

function balance(overrides: Partial<BalanceResponse> = {}): BalanceResponse {
  return {
    owed_cents: 0,
    collected_cents: 0,
    written_off_cents: 0,
    adjusted_cents: 0,
    credited_cents: 0,
    balance_cents: 0,
    outcome_known: true,
    by_visit: [],
    ...overrides,
  }
}

function charge(overrides: Partial<ChargeResponse> = {}): ChargeResponse {
  return {
    id: "charge-1",
    amount_cents: 6200,
    currency: "usd",
    status: "pending",
    status_detail: null,
    appointment_id: VISIT,
    kind: "patient_resp",
    claim_id: null,
    write_off_reason: null,
    note: null,
    method: "card",
    payment_reference: null,
    settled_by_charge_id: null,
    created_at: "2026-05-24T10:00:00Z",
    updated_at: null,
    ...overrides,
  }
}

function setup({
  balanceData = balance(),
  charges = [] as ChargeResponse[],
  card = CARD as CardOnFileResponse | null,
  takesCards = true as boolean | undefined,
  feeBps = 0 as number | null,
  feeError = null as Error | null,
  refetchFee = vi.fn(),
} = {}) {
  mockUseCardPaymentsConfigured.mockReturnValue(takesCards)
  mockUseChargeAmount.mockReturnValue({
    data:
      feeBps === null
        ? undefined
        : { amount_cents: null, currency: "usd", application_fee_bps: feeBps, application_fee_cents: null },
    isLoading: feeBps === null && feeError === null,
    error: feeError,
    refetch: refetchFee,
  })
  mockUsePatientBalance.mockReturnValue({ data: balanceData, isLoading: false, error: null })
  mockUsePatientCharges.mockReturnValue({ data: charges, isLoading: false, error: null })
  mockUsePatientCard.mockReturnValue({ data: card, isLoading: false, error: null })
  render(<BalanceTab patientId="patient-1" />)
}

describe("BalanceTab", () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  describe("the total", () => {
    it("says what the client owes", () => {
      setup({ balanceData: balance({ owed_cents: 6200, balance_cents: 6200 }) })

      expect(screen.getByTestId("balance-total")).toHaveTextContent("Owes $62.00")
    })

    it("says Credit when the practice owes the client", () => {
      setup({ balanceData: balance({ credited_cents: 1000, balance_cents: -1000 }) })

      expect(screen.getByTestId("balance-total")).toHaveTextContent("Credit $10.00")
    })

    it("says nothing is owed on a settled account", () => {
      setup()

      expect(screen.getByTestId("balance-total")).toHaveTextContent("Nothing owed")
    })
  })

  describe("the rows behind it", () => {
    it("names what each row is and links a claim-written row to its claim", () => {
      setup({
        balanceData: balance({
          owed_cents: 6200,
          balance_cents: 6200,
          by_visit: [visit({ owed_cents: 6200, balance_cents: 6200 })],
        }),
        charges: [charge({ claim_id: "claim-1" })],
      })

      expect(screen.getByText("Client responsibility")).toBeInTheDocument()
      expect(screen.getByRole("link", { name: "View claim" })).toHaveAttribute(
        "href",
        "/dashboard/billing/claims/claim-1",
      )
    })

    it("collects the rows that belong to no visit under one heading", () => {
      setup({
        balanceData: balance({
          owed_cents: 5000,
          balance_cents: 5000,
          by_visit: [visit({ appointment_id: null, owed_cents: 5000, balance_cents: 5000 })],
        }),
        charges: [charge({ appointment_id: null, kind: "session" })],
      })

      expect(screen.getByText("Other charges")).toBeInTheDocument()
    })

    it("keeps a declined row and its reason", () => {
      setup({
        balanceData: balance({
          owed_cents: 6200,
          balance_cents: 6200,
          by_visit: [visit({ owed_cents: 6200, balance_cents: 6200 })],
        }),
        charges: [
          charge({ kind: "session", status: "failed", status_detail: "insufficient_funds" }),
        ],
      })

      expect(screen.getByText("The card has insufficient funds.")).toBeInTheDocument()
    })

    it("says so when there are no charges at all", () => {
      setup()

      expect(screen.getByText("No charges yet.")).toBeInTheDocument()
    })
  })

  describe("charging the balance", () => {
    it("offers the action with the amount on it", () => {
      setup({ balanceData: balance({ owed_cents: 6200, balance_cents: 6200 }) })

      expect(
        screen.getByRole("button", { name: /Charge balance \(\$62\.00\)/ }),
      ).toBeEnabled()
    })

    it("is not offered when nothing is owed", () => {
      setup()

      expect(screen.queryByRole("button", { name: /Charge balance/ })).not.toBeInTheDocument()
    })

    it("is not offered on a credit balance", () => {
      setup({ balanceData: balance({ credited_cents: 1000, balance_cents: -1000 }) })

      expect(screen.queryByRole("button", { name: /Charge balance/ })).not.toBeInTheDocument()
    })

    it("says why it cannot charge when there is no card on file", () => {
      setup({ balanceData: balance({ owed_cents: 6200, balance_cents: 6200 }), card: null })

      expect(screen.getByRole("button", { name: /Charge balance/ })).toBeDisabled()
      expect(screen.getByText(/No card on file for this client/)).toBeInTheDocument()
    })

    it("shows the platform fee on the balance before charging it", () => {
      setup({ balanceData: balance({ owed_cents: 15000, balance_cents: 15000 }), feeBps: 20 })

      expect(
        screen.getByText("A 0.2% platform fee ($0.30) comes out of this payment."),
      ).toBeInTheDocument()
      expect(screen.getByRole("button", { name: /Charge balance/ })).toBeEnabled()
    })

    it("says nothing about a fee when there is none", () => {
      setup({ balanceData: balance({ owed_cents: 15000, balance_cents: 15000 }) })

      expect(screen.queryByText(/platform fee/)).not.toBeInTheDocument()
    })

    it("waits to charge until the fee is known", () => {
      setup({
        balanceData: balance({ owed_cents: 15000, balance_cents: 15000 }),
        feeBps: null,
      })

      expect(screen.getByRole("button", { name: /Charge balance/ })).toBeDisabled()
    })

    it("says why it cannot charge when the fee could not be loaded", async () => {
      const refetch = vi.fn()
      setup({
        balanceData: balance({ owed_cents: 15000, balance_cents: 15000 }),
        feeBps: null,
        feeError: new Error("503"),
        refetchFee: refetch,
      })

      expect(screen.getByRole("button", { name: /Charge balance/ })).toBeDisabled()
      expect(screen.getByRole("alert")).toHaveTextContent(/could not be loaded/)
      await userEvent.click(screen.getByRole("button", { name: "Try again" }))
      expect(refetch).toHaveBeenCalled()
    })

    it("charges without sending an amount, so the server reads the current one", async () => {
      mockChargeBalance.mockResolvedValue(charge({ status: "succeeded", kind: "payment" }))
      setup({ balanceData: balance({ owed_cents: 6200, balance_cents: 6200 }) })

      await userEvent.click(screen.getByRole("button", { name: /Charge balance/ }))

      expect(mockChargeBalance).toHaveBeenCalledWith({ patientId: "patient-1" })
      expect(await screen.findByText(/Charged \$62\.00/)).toBeInTheDocument()
    })

    it("shows the processor's reason on a decline", async () => {
      mockChargeBalance.mockResolvedValue(
        charge({ status: "failed", status_detail: "expired_card", kind: "payment" }),
      )
      setup({ balanceData: balance({ owed_cents: 6200, balance_cents: 6200 }) })

      await userEvent.click(screen.getByRole("button", { name: /Charge balance/ }))

      expect(await screen.findByRole("alert")).toHaveTextContent("The card has expired.")
    })

    it("points at the ledger when the attempt never completed", async () => {
      mockChargeBalance.mockRejectedValue(new Error("network"))
      setup({ balanceData: balance({ owed_cents: 6200, balance_cents: 6200 }) })

      await userEvent.click(screen.getByRole("button", { name: /Charge balance/ }))

      expect(await screen.findByRole("alert")).toHaveTextContent(
        /Check this client's charges before retrying/,
      )
    })
  })

  describe("a deployment that takes no cards", () => {
    it("still totals the balance and simply drops the charge action", () => {
      setup({
        balanceData: balance({ owed_cents: 4000, balance_cents: 4000 }),
        card: null,
        takesCards: false,
      })

      expect(screen.getByTestId("balance-total")).toHaveTextContent("Owes $40.00")
      expect(screen.queryByRole("button", { name: /Charge balance/ })).not.toBeInTheDocument()
      expect(screen.queryByText(/No card on file/)).not.toBeInTheDocument()
    })
  })

  describe("writing off a balance", () => {
    it("offers the action only when something is owed", () => {
      setup({ balanceData: balance({ owed_cents: 6200, balance_cents: 6200 }) })

      expect(screen.getByRole("button", { name: /Write off/ })).toBeInTheDocument()
    })

    it("is not offered on a settled account", () => {
      setup()

      expect(screen.queryByRole("button", { name: /Write off/ })).not.toBeInTheDocument()
    })

    it("opens the dialog pre-filled with the current balance", async () => {
      setup({ balanceData: balance({ owed_cents: 6200, balance_cents: 6200 }) })

      await userEvent.click(screen.getByRole("button", { name: /Write off/ }))

      expect(screen.getByRole("dialog", { name: "Write off balance" })).toBeInTheDocument()
      expect(screen.getByLabelText("Amount")).toHaveValue("62.00")
    })

    it("submits the chosen amount and reason", async () => {
      mockCreateWriteOff.mockImplementation((_vars, options) => options?.onSuccess?.())
      setup({ balanceData: balance({ owed_cents: 6200, balance_cents: 6200 }) })

      await userEvent.click(screen.getByRole("button", { name: /Write off/ }))
      const dialog = screen.getByRole("dialog", { name: "Write off balance" })
      await userEvent.click(within(dialog).getByRole("combobox", { name: "Reason" }))
      await userEvent.click(screen.getByRole("option", { name: "Financial hardship" }))
      await userEvent.click(within(dialog).getByRole("button", { name: "Write off" }))

      expect(mockCreateWriteOff).toHaveBeenCalledWith(
        {
          patientId: "patient-1",
          data: { amount_cents: 6200, reason: "hardship", note: undefined },
        },
        expect.anything(),
      )
    })
  })

  describe("the statement", () => {
    it("is offered whether or not anything is owed", () => {
      setup()

      expect(screen.getByRole("button", { name: /Statement/ })).toBeEnabled()
    })

    it("says so when the document could not be produced", async () => {
      mockFetchStatement.mockRejectedValue(new Error("boom"))
      setup({ balanceData: balance({ owed_cents: 6200, balance_cents: 6200 }) })

      await userEvent.click(screen.getByRole("button", { name: /Statement/ }))

      await waitFor(() =>
        expect(screen.getByRole("alert")).toHaveTextContent(
          "The statement could not be generated.",
        ),
      )
    })
  })

  describe("the superbill", () => {
    it("opens with the diagnosis left off", async () => {
      setup()

      await userEvent.click(screen.getByRole("button", { name: /Superbill/ }))

      expect(screen.getByRole("dialog")).toBeInTheDocument()
      expect(screen.getByLabelText("Include the diagnosis")).not.toBeChecked()
    })
  })
})

describe("BalanceTab when the payer settles somewhere else", () => {
  /**
   * The tab with the "Charge balance" button on it. What the plan paid
   * reaches a billing service and never becomes a row here, so the figure
   * beside that button can only be short — which is worth saying before
   * somebody presses it.
   */
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it("says what the total is missing, under the total", () => {
    setup({ balanceData: balance({ balance_cents: 6200, outcome_known: false }) })

    expect(screen.getByTestId("balance-total")).toHaveTextContent("Owes at least $62.00")
    expect(
      screen.getByText(/remittances go to your billing service/i),
    ).toBeInTheDocument()
  })

  it("says nothing extra when the remittances come to us", () => {
    setup({ balanceData: balance({ balance_cents: 6200 }) })

    expect(screen.getByTestId("balance-total")).toHaveTextContent("Owes $62.00")
    expect(screen.queryByText(/billing service/i)).not.toBeInTheDocument()
  })
})
