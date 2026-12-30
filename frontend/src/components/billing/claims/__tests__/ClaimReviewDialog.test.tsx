// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The review step: opening builds a draft from the visit, "Review and
 * file" validates it into a queued claim, and a refusal lists the blocking
 * findings and keeps the button disabled.
 */

import { beforeEach, describe, expect, it, vi } from "vitest"
import { act, render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { ApiError } from "@/lib/api/client"
import { ClaimReviewDialog } from "../ClaimReviewDialog"
import { claimDetail, line } from "./claimFixtures"

const mockBuild = vi.fn()
const mockValidate = vi.fn()
const mockUseClaim = vi.fn()

vi.mock("@/hooks/useClaims", () => ({
  useBuildClaim: () => ({ mutateAsync: mockBuild, isPending: false }),
  useValidateClaim: () => ({ mutateAsync: mockValidate, isPending: false }),
  useClaim: (...args: unknown[]) => mockUseClaim(...args),
}))

const mockUseAppointment = vi.fn()
vi.mock("@/hooks/useAppointments", () => ({
  useAppointment: (...args: unknown[]) => mockUseAppointment(...args),
}))
// The editor's gates and save are its own (VisitCodesEditor.test.tsx); here it saves on a click.
vi.mock("../../VisitCodesEditor", () => ({
  VisitCodesSection: ({ appointment, onSaved }: { appointment: { id: string }; onSaved: () => void }) => (
    <button type="button" onClick={onSaved}>
      Save codes on {appointment.id}
    </button>
  ),
}))

const mockUsePatientCoverage = vi.fn()
vi.mock("@/hooks/useCoverage", () => ({
  usePatientCoverage: (...args: unknown[]) => mockUsePatientCoverage(...args),
}))

const NO_SERVICE_CODE = {
  severity: "blocking",
  code: "missing_field",
  message: "Line 1 has no service code.",
  field: "lines[0].cpt",
} as const

describe("ClaimReviewDialog", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockBuild.mockResolvedValue({ id: "claim-1" })
    mockUseClaim.mockImplementation((claimId: string | undefined) => ({
      data: claimId ? claimDetail() : undefined,
      isLoading: false,
    }))
    mockUseAppointment.mockReturnValue({ data: { id: "appt-1" } })
    mockUsePatientCoverage.mockReturnValue({ data: undefined })
  })

  function renderOpen(props: Partial<React.ComponentProps<typeof ClaimReviewDialog>> = {}) {
    return render(
      <ClaimReviewDialog
        open
        onOpenChange={() => {}}
        appointmentId="appt-1"
        patientName="Ada Early"
        {...props}
      />,
    )
  }

  it("builds a draft from the visit when opened and shows it", async () => {
    renderOpen()
    await waitFor(() => expect(mockBuild).toHaveBeenCalledWith({ appointmentId: "appt-1" }))
    expect(await screen.findByText("Claim 88659891")).toBeInTheDocument()
    expect(screen.getByText("Nothing stops this claim from being filed.")).toBeInTheDocument()
    expect(screen.getByTestId("review-and-file")).toBeEnabled()
  })

  it("shows each line as built: the visit's code and its psychotherapy add-on", async () => {
    mockUseClaim.mockReturnValue({
      data: claimDetail({
        total_charge_cents: 24000,
        lines: [
          line({ cpt: "99214" }),
          line({ id: "line-2", line_number: 2, cpt: "90836", charge_cents: 9000 }),
        ],
      }),
      isLoading: false,
    })
    renderOpen()
    const lines = await screen.findAllByRole("listitem")
    expect(lines.map((item) => item.textContent)).toEqual([
      expect.stringMatching(/^99214 95.*\$150\.00$/),
      expect.stringMatching(/^90836 95.*\$90\.00$/),
    ])
    expect(screen.getByText("$240.00")).toBeInTheDocument()
  })

  it("reviews the draft already on the visit instead of building another", async () => {
    renderOpen({ claimId: "claim-1" })
    expect(await screen.findByText("Claim 88659891")).toBeInTheDocument()
    expect(mockBuild).not.toHaveBeenCalled()
  })

  it("still shows the claim when the queue hands it the draft mid-build", async () => {
    // The build invalidates the queue, whose refetched row carries the new
    // draft's id back into the dialog before the build's own answer lands.
    let answer: (built: { id: string }) => void = () => {}
    mockBuild.mockReturnValue(new Promise((resolve) => (answer = resolve)))
    const { rerender } = renderOpen()
    await waitFor(() => expect(mockBuild).toHaveBeenCalledTimes(1))
    rerender(
      <ClaimReviewDialog
        open
        onOpenChange={() => {}}
        appointmentId="appt-1"
        patientName="Ada Early"
        claimId="claim-1"
      />,
    )
    await act(async () => answer({ id: "claim-1" }))
    expect(await screen.findByText("Claim 88659891")).toBeInTheDocument()
    expect(screen.getByTestId("review-and-file")).toBeEnabled()
    expect(mockBuild).toHaveBeenCalledTimes(1)
  })

  it("files the claim and reads Queued to send, never Sent", async () => {
    mockValidate.mockResolvedValue({ claim: claimDetail({ state: "validated" }), findings: [] })
    renderOpen()
    await userEvent.click(await screen.findByTestId("review-and-file"))
    await waitFor(() => expect(mockValidate).toHaveBeenCalledWith({ claimId: "claim-1" }))
    expect(screen.getByTestId("claim-state")).toHaveTextContent("Queued to send")
    expect(screen.getByRole("dialog").textContent).not.toMatch(/\bSent\b/)
    expect(screen.queryByTestId("review-and-file")).not.toBeInTheDocument()
  })

  it("lists the blocking findings on a refusal and disables filing", async () => {
    mockValidate.mockRejectedValue(
      new ApiError(
        "CLAIM_VALIDATION_FAILED",
        "The claim has blocking findings and stays a draft.",
        {
          findings: [
            {
              severity: "blocking",
              code: "dx_not_specific",
              message: "Diagnosis 1 is not a billable code.",
              field: "diagnosis_codes[0]",
            },
          ],
        },
        422,
      ),
    )
    renderOpen()
    await userEvent.click(await screen.findByTestId("review-and-file"))
    expect(await screen.findByText("Diagnosis 1 is not a billable code.")).toBeInTheDocument()
    expect(screen.getByRole("alert")).toHaveTextContent("One thing stops this claim")
    expect(screen.getByTestId("review-and-file")).toBeDisabled()
  })

  it("links to the practice profile when a profile field is what is missing", async () => {
    mockValidate.mockRejectedValue(
      new ApiError(
        "CLAIM_VALIDATION_FAILED",
        "The claim has blocking findings and stays a draft.",
        {
          findings: [
            {
              severity: "blocking",
              code: "missing_field",
              message: "billing_provider.tax_id_last4 is required.",
              field: "billing_provider.tax_id_last4",
            },
          ],
        },
        422,
      ),
    )
    renderOpen()
    await userEvent.click(await screen.findByTestId("review-and-file"))
    expect(await screen.findByText("billing_provider.tax_id_last4 is required.")).toBeInTheDocument()
    expect(screen.getByRole("link", { name: "practice profile" })).toHaveAttribute(
      "href",
      "/dashboard/billing/setup/identity",
    )
  })

  it("offers no profile link when the finding is about the visit", async () => {
    renderOpen({ claimId: "claim-1" })
    await screen.findByText("Claim 88659891")
    expect(screen.queryByTestId("fix-profile-link")).not.toBeInTheDocument()
  })

  it("offers the visit's codes where the claim has no service code, and rebuilds once they are saved", async () => {
    mockBuild.mockResolvedValueOnce({ id: "claim-1" }).mockResolvedValueOnce({ id: "claim-2" })
    mockUseClaim.mockImplementation((claimId: string | undefined) => ({
      data:
        claimId === "claim-1"
          ? claimDetail({ findings: [NO_SERVICE_CODE] })
          : claimId
            ? claimDetail({ id: claimId })
            : undefined,
      isLoading: false,
    }))
    renderOpen()
    expect(await screen.findByText("Line 1 has no service code.")).toBeInTheDocument()
    expect(mockUseAppointment).toHaveBeenCalledWith("appt-1")
    expect(screen.getByTestId("review-and-file")).toBeDisabled()

    await userEvent.click(screen.getByRole("button", { name: "Save codes on appt-1" }))

    await waitFor(() => expect(mockBuild).toHaveBeenCalledTimes(2))
    expect(mockBuild).toHaveBeenLastCalledWith({ appointmentId: "appt-1" })
    await waitFor(() => expect(screen.getByTestId("review-and-file")).toBeEnabled())
    expect(screen.queryByRole("button", { name: /Save codes/ })).not.toBeInTheDocument()
  })

  it("keeps File disabled after a refusal until the rebuilt claim is in, then files that one", async () => {
    let finishBuild: (built: { id: string }) => void = () => {}
    mockBuild.mockReturnValueOnce(
      new Promise((resolve) => {
        finishBuild = resolve
      }),
    )
    mockValidate.mockRejectedValueOnce(
      new ApiError(
        "CLAIM_VALIDATION_FAILED",
        "The claim has blocking findings and stays a draft.",
        { findings: [NO_SERVICE_CODE] },
        422,
      ),
    )
    renderOpen({ claimId: "claim-1" })
    const file = await screen.findByTestId("review-and-file")
    await userEvent.click(file)
    await userEvent.click(await screen.findByRole("button", { name: "Save codes on appt-1" }))

    expect(mockBuild).toHaveBeenCalledWith({ appointmentId: "appt-1" })
    expect(file).toBeDisabled()

    await act(async () => finishBuild({ id: "claim-2" }))
    await waitFor(() => expect(file).toBeEnabled())
    await userEvent.click(file)
    expect(mockValidate).toHaveBeenLastCalledWith({ claimId: "claim-2" })
  })

  it.each(["diagnosis_codes", "diagnosis_codes[0]", "lines[0].dx_pointers", "lines[1].units"])(
    "offers the visit's codes for a blocking finding on %s",
    async (field) => {
      mockUseClaim.mockReturnValue({
        data: claimDetail({ findings: [{ ...NO_SERVICE_CODE, field }] }),
        isLoading: false,
      })
      renderOpen({ claimId: "claim-1" })
      expect(await screen.findByRole("button", { name: /Save codes/ })).toBeInTheDocument()
    },
  )

  it.each([
    { field: "lines[0].modifiers", severity: "warning" as const },
    { field: "place_of_service", severity: "blocking" as const },
    { field: "billing_provider.npi", severity: "blocking" as const },
  ])("does not offer the visit's codes for $severity on $field", async (finding) => {
    mockUseClaim.mockReturnValue({
      data: claimDetail({ findings: [{ ...NO_SERVICE_CODE, ...finding }] }),
      isLoading: false,
    })
    renderOpen({ claimId: "claim-1" })
    await screen.findByText("Claim 88659891")
    expect(screen.queryByRole("button", { name: /Save codes/ })).not.toBeInTheDocument()
  })

  it("says so when the claim cannot be built", async () => {
    mockBuild.mockRejectedValue(
      new ApiError("UNPROCESSABLE_ENTITY", "The client has no active coverage on file.", {}, 422),
    )
    renderOpen()
    expect(
      await screen.findByText("The client has no active coverage on file."),
    ).toBeInTheDocument()
    expect(screen.getByTestId("review-and-file")).toBeDisabled()
  })

  it("says when the payer last answered about the plan the claim is built on", async () => {
    mockUsePatientCoverage.mockReturnValue({
      data: { id: "cov-1", verified_at: "2027-01-04T15:00:00Z" },
    })
    renderOpen()
    expect(await screen.findByText("Coverage checked")).toBeInTheDocument()
    expect(screen.getByText("Jan 4, 2027")).toBeInTheDocument()
    expect(mockUsePatientCoverage).toHaveBeenCalledWith("patient-1")
  })

  it("says a plan never checked is not checked yet", async () => {
    mockUsePatientCoverage.mockReturnValue({ data: { id: "cov-1", verified_at: null } })
    renderOpen()
    expect(await screen.findByText("Not yet")).toBeInTheDocument()
  })

  it("leaves the line off when the plan on file is not the one the claim used", async () => {
    mockUsePatientCoverage.mockReturnValue({
      data: { id: "cov-2", verified_at: "2027-01-04T15:00:00Z" },
    })
    renderOpen()
    expect(await screen.findByText("Claim 88659891")).toBeInTheDocument()
    expect(screen.queryByText("Coverage checked")).not.toBeInTheDocument()
  })
})
