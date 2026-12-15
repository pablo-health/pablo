// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * What she owes, and what we are carrying.
 *
 * Bug classes covered:
 *   * a payer's request buried under everything Pablo is already doing. The
 *     split into two sections is the product promise made legible, and a
 *     regression that merged them would look fine in a screenshot.
 *   * "nothing needs you" rendering as an empty box. Zero is the answer she is
 *     paying for and the screen has to say it out loud.
 *   * a failed fetch rendering as "nothing to do". The two are indistinguish-
 *     able to a reader and only one means she can stop thinking about it.
 *   * a raw status vocabulary reaching her. "in_review" is the payer's word
 *     and says nothing about who has it.
 *   * the screen re-sorting what the API ordered. Two opinions about what she
 *     should look at first is how the two drift.
 */

import { describe, expect, it, vi, beforeEach } from "vitest"
import { fireEvent, render, screen, within } from "@testing-library/react"
import { PanelApplications } from "../PanelApplications"
import type { PanelApplication } from "@/types/credentialing"

const usePanelApplications = vi.hoisted(() => vi.fn())
const usePreferences = vi.hoisted(() => vi.fn())

vi.mock("@/hooks/useCredentialingChecklist", () => ({
  usePanelApplications: () => usePanelApplications(),
}))

vi.mock("@/hooks/usePreferences", () => ({
  usePreferences: () => usePreferences(),
}))

// The form has its own tests; here only which row it was opened for matters.
vi.mock("../PanelApplicationForm", () => ({
  PanelApplicationForm: ({
    open,
    application,
  }: {
    open: boolean
    application?: PanelApplication
  }) =>
    open ? (
      <div data-testid="panel-form">{application ? application.payer_name : "new"}</div>
    ) : null,
}))

/** Whether she ticked the credentialing box in the billing setup wizard. */
function asked(wants: boolean) {
  usePreferences.mockReturnValue({
    data: { billing_setup_wants_credentialing: wants },
  })
}

function application(overrides: Partial<PanelApplication> = {}): PanelApplication {
  return {
    id: crypto.randomUUID(),
    payer_name: "Aetna",
    status: "in_review",
    action_owner: "pablo",
    filed_by: "operator",
    needs_you: false,
    awaiting: null,
    due_at: null,
    reference: null,
    submitted_at: null,
    effective_at: null,
    notes: null,
    days_since_submitted: 30,
    ...overrides,
  }
}

/** An operator's row that is waiting on her, as the API marks it. */
function hersToAct(overrides: Partial<PanelApplication> = {}): PanelApplication {
  return application({ action_owner: "therapist", needs_you: true, ...overrides })
}

function loaded(data: PanelApplication[], needsYou?: number) {
  usePanelApplications.mockReturnValue({
    data: {
      data,
      needs_you: needsYou ?? data.filter((app) => app.needs_you).length,
    },
    isLoading: false,
    isError: false,
  })
}

beforeEach(() => {
  usePanelApplications.mockReset()
  usePreferences.mockReset()
  // Default to somebody who never asked, so a test that cares has to say so.
  asked(false)
})

describe("before the answer arrives", () => {
  it("says it is loading rather than that there is nothing", () => {
    usePanelApplications.mockReturnValue({
      data: undefined,
      isLoading: true,
      isError: false,
    })

    render(<PanelApplications />)

    expect(screen.getByText(/loading/i)).toBeInTheDocument()
  })

  it("a failure says so, instead of looking like nothing to do", () => {
    usePanelApplications.mockReturnValue({
      data: undefined,
      isLoading: false,
      isError: true,
    })

    render(<PanelApplications />)

    expect(screen.getByText(/couldn’t load your applications/i)).toBeInTheDocument()
    expect(screen.queryByText(/nothing needs you/i)).not.toBeInTheDocument()
  })
})

describe("a clinician who has not started and never asked for help", () => {
  it("is offered the add action with one plain line", () => {
    loaded([])

    render(<PanelApplications />)

    expect(screen.getByText(/applied to a panel already\?/i)).toBeInTheDocument()
    expect(screen.getByText(/comes back to the top of your list/i)).toBeInTheDocument()
    expect(screen.queryByText(/nothing needs you/i)).not.toBeInTheDocument()
    expect(screen.queryByTestId("credentialing-request-received")).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole("button", { name: /add an application/i }))
    expect(screen.getByTestId("panel-form")).toHaveTextContent("new")
  })
})

/**
 * The gap between asking and an operator filing the first application, which
 * is a human act and may be days later. An empty board is the right answer for
 * somebody who never asked and the wrong one for somebody who did.
 */
describe("a clinician who asked and is waiting for the first application", () => {
  it("is told the request reached us, rather than shown nothing", () => {
    loaded([])
    asked(true)

    render(<PanelApplications />)

    expect(
      screen.getByTestId("credentialing-request-received"),
    ).toBeInTheDocument()
    expect(screen.getByText(/request is with us/i)).toBeInTheDocument()
  })

  it("is promised no date, because the payer owns the clock", () => {
    loaded([])
    asked(true)

    const { container } = render(<PanelApplications />)

    // Any duration at all would be a promise we cannot keep — she would start
    // measuring us against it the day she read it.
    expect(container.textContent).not.toMatch(/\d+\s*(day|week|month|business)/i)
    expect(container.textContent).not.toMatch(/within|by the end of|turnaround/i)
  })

  it("does not claim an update will be sent, because nothing sends one yet", () => {
    loaded([])
    asked(true)

    const { container } = render(<PanelApplications />)

    expect(container.textContent).not.toMatch(/keep you (updated|posted)|we.ll email|notify you/i)
  })

  it("gives way to the real board the moment there is one", () => {
    loaded([application({ payer_name: "Aetna" })])
    asked(true)

    render(<PanelApplications />)

    // One surface, not two competing ones.
    expect(
      screen.queryByTestId("credentialing-request-received"),
    ).not.toBeInTheDocument()
    expect(screen.getByText("Aetna")).toBeInTheDocument()
  })

  it("can still add one she filed herself", () => {
    loaded([])
    asked(true)

    render(<PanelApplications />)

    fireEvent.click(screen.getByRole("button", { name: /add an application/i }))
    expect(screen.getByTestId("panel-form")).toHaveTextContent("new")
  })

  it("survives preferences not having loaded yet", () => {
    loaded([])
    usePreferences.mockReturnValue({ data: undefined })

    const { container } = render(<PanelApplications />)

    // Undefined is not "she asked". Showing an acknowledgement to someone who
    // never asked is worse than showing nothing for one render.
    expect(container).toBeEmptyDOMElement()
  })
})

describe("when nothing is hers to act on", () => {
  it("says so out loud rather than showing an empty section", () => {
    loaded([application({ payer_name: "Aetna" })])

    render(<PanelApplications />)

    expect(screen.getByText(/nothing needs you right now/i)).toBeInTheDocument()
    expect(screen.getByText(/only you can give/i)).toBeInTheDocument()
  })

  it("still shows what Pablo is carrying, so the silence is accounted for", () => {
    loaded([application({ payer_name: "Aetna" })])

    render(<PanelApplications />)

    expect(screen.getByText(/what pablo is carrying/i)).toBeInTheDocument()
    expect(screen.getByText("Aetna")).toBeInTheDocument()
  })
})

describe("when a payer needs something from her", () => {
  it("counts it in the heading, in words rather than a badge", () => {
    loaded([
      hersToAct({ payer_name: "Cigna" }),
      application({ payer_name: "Aetna" }),
    ])

    render(<PanelApplications />)

    expect(screen.getByText(/1 thing needs you/i)).toBeInTheDocument()
  })

  it("pluralises rather than saying '2 thing needs you'", () => {
    loaded([
      hersToAct({ payer_name: "Cigna" }),
      hersToAct({ payer_name: "United" }),
    ])

    render(<PanelApplications />)

    expect(screen.getByText(/2 things need you/i)).toBeInTheDocument()
  })

  it("keeps it out of the section Pablo is carrying", () => {
    loaded([
      hersToAct({ payer_name: "Cigna" }),
      application({ payer_name: "Aetna" }),
    ])

    render(<PanelApplications />)

    const ours = screen.getByText(/what pablo is carrying/i).closest("section")
    expect(within(ours as HTMLElement).queryByText("Cigna")).not.toBeInTheDocument()
    expect(within(ours as HTMLElement).getByText("Aetna")).toBeInTheDocument()
  })

  it("shows what it is waiting for in the words it was written in", () => {
    loaded([
      hersToAct({
        payer_name: "Cigna",
        status: "info_requested",
        awaiting: "Sign and return the W-9 they sent on the 3rd.",
      }),
    ])

    render(<PanelApplications />)

    expect(
      screen.getByText("Sign and return the W-9 they sent on the 3rd."),
    ).toBeInTheDocument()
  })

  it("leads the row with the deadline, not with how long it has waited", () => {
    loaded([
      hersToAct({
        payer_name: "Cigna",
        status: "info_requested",
        due_at: "2026-10-01T00:00:00Z",
        days_since_submitted: 60,
      }),
    ])

    render(<PanelApplications />)

    const row = screen.getByText("Cigna").closest("li") as HTMLElement
    expect(row.textContent).toMatch(/^Cigna.*Needed by/)
  })
})

describe("a settled application", () => {
  it("does not count as something she owes, even marked hers", () => {
    loaded(
      [
        application({
          payer_name: "Aetna",
          action_owner: "therapist",
          status: "effective",
          effective_at: "2026-08-01T00:00:00Z",
        }),
      ],
      0,
    )

    render(<PanelApplications />)

    expect(screen.getByText(/nothing needs you right now/i)).toBeInTheDocument()
    const finished = screen.getByText(/^finished$/i).closest("section")
    expect(within(finished as HTMLElement).getByText("Aetna")).toBeInTheDocument()
    expect(screen.getByText(/in network since/i)).toBeInTheDocument()
  })
})

describe("the words on a row", () => {
  it("never shows the payer's own status vocabulary", () => {
    loaded([application({ status: "in_review" })])

    render(<PanelApplications />)

    expect(screen.queryByText("in_review")).not.toBeInTheDocument()
    expect(screen.getByText(/with the payer/i)).toBeInTheDocument()
  })

  it("says how long it has been with the payer, in days", () => {
    loaded([application({ days_since_submitted: 41 })])

    render(<PanelApplications />)

    expect(screen.getByText("Filed 41 days ago")).toBeInTheDocument()
  })

  it("says an unfiled application is unfiled rather than filed today", () => {
    loaded([application({ status: "researching", days_since_submitted: null })])

    render(<PanelApplications />)

    expect(screen.getByText(/not filed yet/i)).toBeInTheDocument()
  })

  it("does not call a filed application unfiled when it has no filing date", () => {
    loaded([
      application({
        filed_by: "clinician",
        action_owner: "therapist",
        status: "submitted",
        days_since_submitted: null,
      }),
    ])

    render(<PanelApplications />)

    expect(screen.queryByText(/not filed yet/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/filed today/i)).not.toBeInTheDocument()
  })

  it("does not call a filing date still to come today", () => {
    loaded([application({ days_since_submitted: -3 })])

    render(<PanelApplications />)

    expect(screen.queryByText(/filed today/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/filed -3/i)).not.toBeInTheDocument()
  })

  it("says who filed it", () => {
    loaded([
      application({ payer_name: "Aetna" }),
      application({ payer_name: "Optum", filed_by: "clinician", action_owner: "therapist" }),
    ])

    render(<PanelApplications />)

    const row = (name: string) => screen.getByText(name).closest("li") as HTMLElement
    expect(within(row("Aetna")).getByText("Filed by Pablo")).toBeInTheDocument()
    expect(within(row("Optum")).getByText("You filed this")).toBeInTheDocument()
  })

  it("still shows a row whose payer has been removed", () => {
    loaded([application({ payer_name: null, filed_by: "clinician" })])

    render(<PanelApplications />)

    expect(screen.getByText(/no longer in your payers/i)).toBeInTheDocument()
  })
})

describe("the order", () => {
  it("is the API's, and the screen does not re-sort within a section", () => {
    loaded([
      application({ payer_name: "Second", action_owner: "pablo" }),
      application({ payer_name: "First", action_owner: "pablo" }),
    ])

    render(<PanelApplications />)

    const ours = screen.getByText(/what pablo is carrying/i).closest("section")
    const names = within(ours as HTMLElement)
      .getAllByRole("listitem")
      .map((item) => item.textContent)

    expect(names[0]).toContain("Second")
    expect(names[1]).toContain("First")
  })
})


describe("rows she filed herself", () => {
  const optum = (overrides: Partial<PanelApplication> = {}) =>
    application({
      payer_name: "Optum",
      filed_by: "clinician",
      action_owner: "therapist",
      status: "submitted",
      ...overrides,
    })

  it("sit under what she is tracking, with the follow-up date still to come", () => {
    loaded([optum({ due_at: "2027-01-10T12:00:00Z" }), application({ payer_name: "Aetna" })])

    render(<PanelApplications />)

    const tracking = screen.getByText(/what you’re tracking/i).closest("section") as HTMLElement
    expect(within(tracking).getByText("Optum")).toBeInTheDocument()
    expect(within(tracking).queryByText("Aetna")).not.toBeInTheDocument()
    expect(within(tracking).getByText(/follow up jan 10/i)).toBeInTheDocument()
  })

  it("move to the top when the follow-up date arrives", () => {
    loaded([optum({ needs_you: true, due_at: "2026-12-12T12:00:00Z" })])

    render(<PanelApplications />)

    expect(screen.getByText(/1 thing needs you/i)).toBeInTheDocument()
    expect(
      screen.getByText("Your follow-up date was Dec 12. Time to check in with Optum."),
    ).toBeInTheDocument()
    expect(screen.queryByText(/what you’re tracking/i)).not.toBeInTheDocument()
  })

  it("have an Update control, and rows filed for her do not", () => {
    loaded([
      optum(),
      application({ payer_name: "Aetna" }),
      hersToAct({ payer_name: "Cigna" }),
    ])

    render(<PanelApplications />)

    expect(screen.getAllByRole("button", { name: /^update/i })).toHaveLength(1)
    const aetna = screen.getByText("Aetna").closest("li") as HTMLElement
    const cigna = screen.getByText("Cigna").closest("li") as HTMLElement
    expect(within(aetna).queryByRole("button")).not.toBeInTheDocument()
    expect(within(cigna).queryByRole("button")).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole("button", { name: "Update Optum" }))
    expect(screen.getByTestId("panel-form")).toHaveTextContent("Optum")
  })

  it("do not promise that someone will come to her when nobody runs them", () => {
    loaded([optum()])

    render(<PanelApplications />)

    expect(screen.getByText(/nothing needs you right now/i)).toBeInTheDocument()
    expect(screen.queryByText(/we’ll come to you/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/what pablo is carrying/i)).not.toBeInTheDocument()
  })
})
