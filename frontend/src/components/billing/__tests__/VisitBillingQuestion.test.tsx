// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { beforeEach, describe, expect, it, vi } from "vitest"
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import type { VisitCodes } from "@/types/visitCodes"
import { VisitBillingQuestion, openQuestion } from "../VisitBillingQuestion"

const mockAnswer = vi.fn()
const state: { codes: VisitCodes | undefined } = { codes: undefined }

vi.mock("@/hooks/useVisitCodes", () => ({
  useVisitCodes: () => ({ data: state.codes }),
  useSetVisitCodes: () => ({ mutate: mockAnswer, isPending: false, error: null }),
}))

function codes(overrides: Partial<VisitCodes> = {}): VisitCodes {
  return {
    service_code: "99214",
    add_on_code: null,
    codes_source: "note",
    note_em_code: "99214",
    note_add_on_code: null,
    billing_question: "add_on_undecided",
    billing_question_codes: null,
    codes_reopened: false,
    may_choose: true,
    ...overrides,
  }
}

describe("VisitBillingQuestion", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    state.codes = codes()
  })

  it("asks about the add-on in plain words and answers it on the visit", async () => {
    render(<VisitBillingQuestion appointmentId="appt-1" />)

    expect(
      screen.getByText("Add-on not decided: the note has psychotherapy but no confirmed minutes."),
    ).toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: "90836, around 45 minutes" }))
    expect(mockAnswer).toHaveBeenCalledWith({ service_code: "99214", add_on_code: "90836" })

    await userEvent.click(screen.getByRole("button", { name: "No add-on" }))
    expect(mockAnswer).toHaveBeenLastCalledWith({ service_code: "99214", add_on_code: null })
  })

  it("offers someone who bills the code question's answers and saves the one they pick", async () => {
    state.codes = codes({
      codes_source: "note",
      billing_question: "code_undecided",
      billing_question_codes: ["99214", "99215"],
    })
    render(<VisitBillingQuestion appointmentId="appt-1" />)

    await userEvent.click(screen.getByRole("button", { name: "Bill 99215" }))
    expect(mockAnswer).toHaveBeenCalledWith({ service_code: "99215", add_on_code: null })
  })

  it("shows someone who may not set the codes the question without choices", () => {
    state.codes = codes({ may_choose: false })
    render(<VisitBillingQuestion appointmentId="appt-1" />)

    expect(screen.getByText(/Add-on not decided/)).toBeInTheDocument()
    expect(screen.queryByRole("button")).not.toBeInTheDocument()
  })

  it("asks for a signature again instead of choices on a reopened visit", () => {
    state.codes = codes({ codes_reopened: true })
    render(<VisitBillingQuestion appointmentId="appt-1" />)

    expect(screen.getByText("The note is unlocked; its codes can be set once it is signed again.")).toBeInTheDocument()
    expect(screen.queryByRole("button")).not.toBeInTheDocument()
  })

  it("renders nothing for a visit with no open question", () => {
    state.codes = codes({ billing_question: null })
    const { container } = render(<VisitBillingQuestion appointmentId="appt-1" />)
    expect(container).toBeEmptyDOMElement()
  })
})

describe("openQuestion", () => {
  it("offers the two codes of a code question, keeping the note's add-on", () => {
    const question = openQuestion(
      codes({
        billing_question: "code_undecided",
        billing_question_codes: ["99214", "99215"],
        note_add_on_code: "90836",
      }),
    )
    expect(question?.text).toBe(
      "Code not decided: the decision-making choices give 99214, but the note says 99215.",
    )
    expect(question?.choices.map((c) => c.codes)).toEqual([
      { service_code: "99214", add_on_code: "90836" },
      { service_code: "99215", add_on_code: "90836" },
    ])
  })
})
