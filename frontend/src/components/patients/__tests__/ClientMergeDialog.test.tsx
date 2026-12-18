// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { beforeEach, describe, expect, it, vi } from "vitest"
import { render, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { ClientMergeDialog } from "../merge/ClientMergeDialog"
import * as mergeApi from "@/lib/api/clientMerge"
import { ApiError } from "@/lib/api/client"
import { mergePreview } from "./clientMergeFixture"

const mockPush = vi.fn()
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: mockPush }) }))
vi.mock("@/lib/auth-context", () => ({ useAuth: () => ({ loading: false }) }))
vi.mock("@/lib/api/clientMerge")

function renderDialog({ canViewRates = true, preview = mergePreview() } = {}) {
  vi.mocked(mergeApi.fetchMergePreview).mockResolvedValue(preview)
  const onOpenChange = vi.fn()
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  render(
    <QueryClientProvider client={queryClient}>
      <ClientMergeDialog
        patientId="newer"
        otherId="older"
        open
        onOpenChange={onOpenChange}
        canViewRates={canViewRates}
      />
    </QueryClientProvider>,
  )
  return onOpenChange
}

const row = (key: string) => screen.getByTestId(`merge-row-${key}`)

describe("ClientMergeDialog compare screen", () => {
  beforeEach(() => vi.clearAllMocks())

  it("takes email and phone from the newer record and the rest from the older", async () => {
    renderDialog()
    await screen.findByTestId("merge-compare")
    expect(within(row("email")).getByRole("radio", { name: /newer record/ })).toBeChecked()
    expect(within(row("phone")).getByRole("radio", { name: /newer record/ })).toBeChecked()
    expect(within(row("name")).getByRole("radio", { name: /older record/ })).toBeChecked()
    expect(within(row("address")).getByRole("radio", { name: /older record/ })).toBeChecked()
  })

  it("shows a row both records agree on once, with no choice", async () => {
    renderDialog()
    await screen.findByTestId("merge-compare")
    const dob = row("date_of_birth")
    expect(within(dob).queryAllByRole("radio")).toHaveLength(0)
    expect(within(dob).getAllByText(/1990/)).toHaveLength(1)
  })

  it("states the allergy and email-consent rules as lines, not choices", async () => {
    renderDialog()
    const rules = await screen.findByTestId("merge-rules")
    expect(rules).toHaveTextContent("Allergies from both records are kept.")
    expect(rules).toHaveTextContent("Consent to email goes with the email address you keep.")
    expect(screen.queryByRole("radio", { name: /allerg|consent/i })).toBeNull()
  })

  it("leaves out the rate line for a viewer who may not see rates", async () => {
    renderDialog({ canViewRates: false })
    const rules = await screen.findByTestId("merge-rules")
    expect(rules).not.toHaveTextContent(/rate/i)
  })

  it("says what moves, by kind", async () => {
    renderDialog()
    expect(await screen.findByTestId("merge-moves")).toHaveTextContent(
      "Moving to the older record: 12 notes, 3 appointments, 1 claim, and the rest",
    )
  })

  it("offers a choice of card and insurance only when both records have one", async () => {
    renderDialog({
      preview: mergePreview({
        cards: { older: { brand: "visa", last4: "4242" }, newer: { brand: "visa", last4: "1881" } },
        coverage: {
          older: [{ id: "c1", payer_id: "P1", member_id: "M1", plan_name: "Aetna", active: true }],
          newer: [],
        },
        conflicts: { card: true, coverage: false, chart_history: [] },
      }),
    })
    await screen.findByTestId("merge-compare")
    expect(within(row("card")).getByText("Visa ending 1881")).toBeInTheDocument()
    expect(within(row("card")).getAllByRole("radio")).toHaveLength(2)
    expect(within(row("coverage")).queryAllByRole("radio")).toHaveLength(0)
    expect(within(row("coverage")).getByText("Aetna, member ID M1")).toBeInTheDocument()
  })
})

describe("ClientMergeDialog confirmations", () => {
  beforeEach(() => vi.clearAllMocks())

  async function toTyping(user: ReturnType<typeof userEvent.setup>) {
    await screen.findByTestId("merge-compare")
    await user.click(within(row("email")).getByRole("radio", { name: /older record/ }))
    await user.click(screen.getByRole("button", { name: "Continue" }))
    expect(screen.getByRole("heading", { name: "Are these the same person?" })).toBeInTheDocument()
    expect(screen.getByTestId("merge-same-person")).toHaveTextContent("Robin Ames")
    expect(screen.getByTestId("merge-same-person")).toHaveTextContent("Robin Ames-Lee")
    await user.click(screen.getByRole("button", { name: "Yes, same person" }))
  }

  it("says under the field what is missing and does not call the server", async () => {
    const user = userEvent.setup()
    renderDialog()
    await toTyping(user)

    const merge = screen.getByRole("button", { name: "Merge records" })
    expect(merge).toBeEnabled()
    await user.click(merge)
    expect(screen.getByRole("alert")).toHaveTextContent("Type Ames to merge.")

    await user.type(screen.getByLabelText("Last name"), "Amos")
    await user.click(merge)
    expect(screen.getByRole("alert")).toHaveTextContent("That doesn't match. Type Ames.")
    expect(mergeApi.mergeClients).not.toHaveBeenCalled()
  })

  it("merges with the choices made and opens the older record's chart", async () => {
    vi.mocked(mergeApi.mergeClients).mockResolvedValue({
      merge_id: "m1",
      survivor_id: "older",
      merged_id: "newer",
      moved: {},
    })
    const user = userEvent.setup()
    const onOpenChange = renderDialog()
    await toTyping(user)

    await user.type(screen.getByLabelText("Last name"), " ames ")
    await user.click(screen.getByRole("button", { name: "Merge records" }))

    expect(mergeApi.mergeClients).toHaveBeenCalledWith(
      "older",
      "newer",
      expect.objectContaining({
        fields: expect.objectContaining({ email: "survivor", phone: "merged", last_name: "survivor" }),
      }),
      " ames ",
    )
    expect(mockPush).toHaveBeenCalledWith("/dashboard/patients/older")
    expect(onOpenChange).toHaveBeenCalledWith(false)
  })

  it("shows the server's refusal of the last name under the field", async () => {
    vi.mocked(mergeApi.mergeClients).mockRejectedValue(
      new ApiError("UNPROCESSABLE_ENTITY", "Type the last name", { field: "confirm_last_name" }, 422),
    )
    const user = userEvent.setup()
    renderDialog()
    await toTyping(user)
    await user.type(screen.getByLabelText("Last name"), "Ames")
    await user.click(screen.getByRole("button", { name: "Merge records" }))
    expect(await screen.findByRole("alert")).toHaveTextContent("That doesn't match. Type Ames.")
    expect(mockPush).not.toHaveBeenCalled()
  })

  it("gives one short line for a refusal", async () => {
    vi.mocked(mergeApi.mergeClients).mockRejectedValue(
      new ApiError("MERGE_PENDING_PAYMENT", "x", { reason: "pending_payment" }, 409),
    )
    const user = userEvent.setup()
    renderDialog()
    await toTyping(user)
    await user.type(screen.getByLabelText("Last name"), "Ames")
    await user.click(screen.getByRole("button", { name: "Merge records" }))
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "A payment is still processing. Try again once it settles.",
    )
  })
})
