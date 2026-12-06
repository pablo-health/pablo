// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The way into billing setup from the billing page.
 *
 * The behaviour worth guarding is the silence: it must not prompt a clinician
 * about something the record already answers, which is the promise the whole
 * intake rests on and the easiest one to break on a screen she sees every day.
 *
 * It deliberately asks nothing itself. The question lives on the wizard's
 * first screen, where the answer is also recorded.
 */

import { fireEvent, render, screen } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import type { ChecklistField, ChecklistSurface } from "@/types/credentialing"
import { CredentialingPrompt } from "../CredentialingPrompt"

const useChecklist = vi.hoisted(() => vi.fn())
const usePreferences = vi.hoisted(() => vi.fn())
const useFilesClaims = vi.hoisted(() => vi.fn())

vi.mock("@/hooks/useCredentialingChecklist", () => ({
  useChecklist: (...args: unknown[]) => useChecklist(...args),
}))

vi.mock("../billingSlots.extensions", () => ({
  useFilesClaims: () => useFilesClaims(),
}))

vi.mock("@/hooks/usePreferences", () => ({
  usePreferences: (...args: unknown[]) => usePreferences(...args),
}))

function panelsField(answered: boolean): ChecklistField {
  return {
    key: "payer_participation",
    label: "Which payers are you already in network with?",
    section: "practice_locations",
    tier: "tier_1_claims_ready",
    kind: "collection",
    required: true,
    applies_to: "all",
    source: null,
    help_text: null,
    current_value: null,
    choices: [],
    answered,
  }
}

function surface(fields: ChecklistField[]): ChecklistSurface {
  return {
    supervised: false,
    prescriber: false,
    claims_ready: false,
    progress: [],
    fields,
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  useFilesClaims.mockReturnValue(true)
  useChecklist.mockReturnValue({ data: surface([panelsField(false)]) })
  usePreferences.mockReturnValue({ data: { billing_setup_complete: false } })
})

describe("CredentialingPrompt", () => {
  it("offers setup when the record has nothing on file", () => {
    render(<CredentialingPrompt />)

    expect(screen.getByText("Set up how you get paid.")).toBeInTheDocument()
  })

  it("says nothing once the record answers it", () => {
    // The promise the intake rests on: never ask for what we can already read.
    useChecklist.mockReturnValue({ data: surface([panelsField(true)]) })

    const { container } = render(<CredentialingPrompt />)

    expect(container).toBeEmptyDOMElement()
  })

  it("says nothing once she has been through the wizard, payers or not", () => {
    // A practice paid in cash answers "nobody" and there is no payer row to
    // write that on, so the checklist never reads as answered. Gating on the
    // payer record alone left this card on the Billing page permanently — she
    // finished setup, came back, and was invited to do it again.
    useChecklist.mockReturnValue({ data: surface([panelsField(false)]) })
    usePreferences.mockReturnValue({ data: { billing_setup_complete: true } })

    const { container } = render(<CredentialingPrompt />)

    expect(container).toBeEmptyDOMElement()
  })

  it("says nothing while the answer is still unknown", () => {
    useChecklist.mockReturnValue({ data: undefined })

    const { container } = render(<CredentialingPrompt />)

    expect(container).toBeEmptyDOMElement()
  })

  it("leads to the wizard rather than asking here", () => {
    // Two surfaces asking the same question in different words is how they
    // drift apart. The wizard asks it, and records the answer.
    render(<CredentialingPrompt />)

    expect(screen.getByRole("link", { name: "Set up billing" })).toHaveAttribute(
      "href",
      "/dashboard/billing/setup",
    )
    expect(screen.getAllByRole("link")).toHaveLength(1)
  })

  it("says what setup asks, in words that fit a practice filing no claims", () => {
    render(<CredentialingPrompt />)

    expect(
      screen.getByText("A few questions about your practice and your rates."),
    ).toBeInTheDocument()
    expect(screen.queryByText(/claim|superbill|insur/i)).not.toBeInTheDocument()
  })

  it("does not put a gender on the client", () => {
    // Second person carries the sentence; a client has no stated pronoun and
    // guessing one in a billing prompt is the kind of wrong that gets noticed.
    render(<CredentialingPrompt />)

    expect(
      screen.queryByText(/\b(she|her|hers|herself|he|him|his|himself)\b/i),
    ).not.toBeInTheDocument()
  })

  it("can be put away for the visit without going through setup", () => {
    // She came here to bill. The card is an offer, not a gate.
    render(<CredentialingPrompt />)

    fireEvent.click(screen.getByRole("button", { name: /dismiss/i }))

    expect(
      screen.queryByText("Set up how you get paid."),
    ).not.toBeInTheDocument()
  })

  it("fetches the checklist for a practice that files claims", () => {
    render(<CredentialingPrompt />)

    expect(useChecklist).toHaveBeenCalledWith(undefined, undefined, {
      enabled: true,
    })
  })
})

describe("CredentialingPrompt, for a practice that files no claims", () => {
  // The checklist is refused to this practice, so asking for it is a 403 on
  // every visit to Billing. Setup having run is the only test.
  beforeEach(() => {
    useFilesClaims.mockReturnValue(false)
    useChecklist.mockReturnValue({ data: undefined })
  })

  it("offers setup without asking for the checklist", () => {
    render(<CredentialingPrompt />)

    expect(screen.getByText("Set up how you get paid.")).toBeInTheDocument()
    expect(useChecklist).toHaveBeenCalledWith(undefined, undefined, {
      enabled: false,
    })
  })

  it("says nothing once setup has run", () => {
    usePreferences.mockReturnValue({ data: { billing_setup_complete: true } })

    const { container } = render(<CredentialingPrompt />)

    expect(container).toBeEmptyDOMElement()
  })

  it("says nothing until preferences have loaded", () => {
    usePreferences.mockReturnValue({ data: undefined })

    const { container } = render(<CredentialingPrompt />)

    expect(container).toBeEmptyDOMElement()
  })
})

describe("CredentialingPrompt, before the practice's billing is known", () => {
  it("says nothing and asks for nothing", () => {
    useFilesClaims.mockReturnValue(undefined)

    const { container } = render(<CredentialingPrompt />)

    expect(container).toBeEmptyDOMElement()
    expect(useChecklist).toHaveBeenCalledWith(undefined, undefined, {
      enabled: false,
    })
  })
})
