// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The one-time email question in the signed-in portal: shown only when the
 * server says to ask, answered once, and "Decide later" records nothing.
 */

import { describe, it, expect, vi, beforeEach } from "vitest"
import { fireEvent, render, screen, waitFor } from "@testing-library/react"

import { EmailConsentCard } from "../EmailConsentCard"
import { PatientEmailConsentError } from "@/lib/api/patientEmailConsent"

const getAsk = vi.fn()
const answer = vi.fn()

vi.mock("@/lib/api/patientEmailConsent", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/patientEmailConsent")>()
  return {
    ...actual,
    getEmailConsentAsk: (...args: unknown[]) => getAsk(...args),
    answerEmailConsent: (...args: unknown[]) => answer(...args),
  }
})

const WORDING = {
  title: "Email communication consent",
  rendered_html: "<p>Our practice may email you about your care.</p>",
  digest: "d".repeat(64),
}

describe("EmailConsentCard", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    getAsk.mockResolvedValue({ ask: true, wording: WORDING })
    answer.mockResolvedValue({ decision: "granted" })
  })

  it("shows the practice's wording when the server asks", async () => {
    render(<EmailConsentCard sessionToken="tok" />)

    expect(await screen.findByTestId("portal-email-consent-wording")).toHaveTextContent(
      "Our practice may email you about your care.",
    )
    expect(getAsk).toHaveBeenCalledWith("tok")
  })

  it("shows nothing when the server does not ask", async () => {
    getAsk.mockResolvedValue({ ask: false, wording: null })
    render(<EmailConsentCard sessionToken="tok" />)

    await waitFor(() => expect(getAsk).toHaveBeenCalled())
    expect(screen.queryByTestId("portal-email-consent")).not.toBeInTheDocument()
  })

  it("shows nothing when the question cannot be loaded", async () => {
    getAsk.mockRejectedValue(new PatientEmailConsentError(403))
    render(<EmailConsentCard sessionToken="tok" />)

    await waitFor(() => expect(getAsk).toHaveBeenCalled())
    expect(screen.queryByTestId("portal-email-consent")).not.toBeInTheDocument()
  })

  it.each([
    ["portal-email-consent-yes", "granted"],
    ["portal-email-consent-no", "declined"],
  ])("%s sends %s with the digest of the words shown", async (button, decision) => {
    render(<EmailConsentCard sessionToken="tok" />)

    fireEvent.click(await screen.findByTestId(button))

    await screen.findByTestId("portal-email-consent-answered")
    expect(answer).toHaveBeenCalledWith("tok", decision, WORDING.digest)
  })

  it("Decide later hides the card and sends nothing", async () => {
    render(<EmailConsentCard sessionToken="tok" />)

    fireEvent.click(await screen.findByTestId("portal-email-consent-later"))

    expect(screen.queryByTestId("portal-email-consent")).not.toBeInTheDocument()
    expect(answer).not.toHaveBeenCalled()
  })

  it("a conflict hides the card: the question shown is no longer the one to answer", async () => {
    answer.mockRejectedValue(new PatientEmailConsentError(409))
    render(<EmailConsentCard sessionToken="tok" />)

    fireEvent.click(await screen.findByTestId("portal-email-consent-yes"))

    await waitFor(() =>
      expect(screen.queryByTestId("portal-email-consent")).not.toBeInTheDocument(),
    )
  })

  it("any other failure keeps the question and says so", async () => {
    answer.mockRejectedValue(new PatientEmailConsentError(500))
    render(<EmailConsentCard sessionToken="tok" />)

    fireEvent.click(await screen.findByTestId("portal-email-consent-yes"))

    expect(await screen.findByRole("alert")).toHaveTextContent("couldn't save")
    expect(screen.getByTestId("portal-email-consent-yes")).toBeEnabled()
  })
})
