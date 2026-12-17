// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/** Entering the notes: the summary and each member's three lines, saved before review. */

import { beforeEach, describe, expect, it, vi } from "vitest"
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"

import { GroupNotesEntry } from "../GroupNotesEntry"
import type { GroupNotes, MemberNote } from "@/lib/api/groups"

const mockNotes = vi.fn()
const mockMutateAsync = vi.fn()
const mockPush = vi.fn()
let mockPending = false

vi.mock("@/hooks/useGroupNotes", () => ({
  useGroupNotes: () => ({ data: mockNotes(), isLoading: false, isError: false }),
  useChangeGroupNotes: () => ({ mutateAsync: mockMutateAsync, isPending: mockPending }),
}))
vi.mock("@/hooks/useGroupSession", () => ({
  useGroupSession: () => ({ data: { group_name: "Tuesday group" } }),
}))
vi.mock("next/navigation", () => ({ useRouter: () => ({ push: mockPush }) }))

const member = (patient_id: string, name: string, extra: Partial<MemberNote> = {}): MemberNote => ({
  patient_id,
  name,
  attendance: "present",
  note_id: null,
  participation: "",
  response: "",
  plan: "",
  names_found: [],
  different_person: [],
  left_for_leader: false,
  signed: false,
  ...extra,
})

function given(extra: Partial<GroupNotes> = {}) {
  mockNotes.mockReturnValue({
    group_session_id: "s1",
    note_shape: "summary_and_member_note",
    summary: { topics: "", exercises: "", plan: "", status: "draft", names_found: [] },
    members: [member("p1", "Alex Rivera"), member("p2", "Sam Okafor", { attendance: "late" })],
    ...extra,
  })
}

const renderScreen = () => render(<GroupNotesEntry groupId="g1" sessionId="s1" />)
const block = (name: string) => within(screen.getByRole("region", { name }))

describe("GroupNotesEntry", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockPending = false
    mockMutateAsync.mockResolvedValue({})
  })

  it("shows the summary and three lines for each member who came", () => {
    given()
    renderScreen()

    const summary = block("Shared summary")
    for (const label of ["Topics", "Exercises", "Plan"]) {
      expect(summary.getByRole("textbox", { name: label })).toBeInTheDocument()
    }
    for (const name of ["Alex Rivera", "Sam Okafor"]) {
      for (const label of ["Took part", "Response", "Plan"]) {
        expect(block(name).getByRole("textbox", { name: `${label}, ${name}` })).toBeInTheDocument()
      }
    }
    expect(block("Sam Okafor").getByText("Arrived late.")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Review and sign" })).toHaveClass("min-h-11")
  })

  it("saves what was typed, and only that, then opens the review", async () => {
    given()
    renderScreen()

    await userEvent.type(block("Shared summary").getByRole("textbox", { name: "Topics" }), "Cravings")
    await userEvent.type(block("Alex Rivera").getByRole("textbox", { name: "Took part, Alex Rivera" }), "Shared")
    await userEvent.click(screen.getByRole("button", { name: "Review and sign" }))

    const sent = mockMutateAsync.mock.calls.map(([change]) => change)
    expect(sent).toContainEqual({
      kind: "summary",
      summary: { topics: "Cravings", exercises: "", plan: "" },
    })
    expect(sent).toContainEqual({
      kind: "member",
      patientId: "p1",
      lines: { participation: "Shared", response: "", plan: "" },
    })
    expect(sent.filter((c) => c.kind === "member" && c.patientId === "p2")).toEqual([])
    // Saved once each: on leaving the block, not again on Review.
    expect(sent.filter((c) => c.kind === "summary")).toHaveLength(1)
    expect(mockPush).toHaveBeenCalledWith("/dashboard/groups/g1/sessions/s1/notes/review")
  })

  it("saves a block when focus leaves it", async () => {
    given()
    renderScreen()

    const field = block("Sam Okafor").getByRole("textbox", { name: "Plan, Sam Okafor" })
    await userEvent.type(field, "Next week")
    fireEvent.blur(field, { relatedTarget: document.body })
    expect(mockMutateAsync).toHaveBeenCalledWith({
      kind: "member",
      patientId: "p2",
      lines: { participation: "", response: "", plan: "Next week" },
    })
  })

  it("opens the review on the first click while the last block's blur save is still going", async () => {
    given()
    let finish = () => {}
    mockMutateAsync.mockImplementation(
      () =>
        new Promise((resolve) => {
          mockPending = true
          finish = () => {
            mockPending = false
            resolve({})
          }
        }),
    )
    const { rerender } = renderScreen()

    const field = block("Alex Rivera").getByRole("textbox", { name: "Plan, Alex Rivera" })
    await userEvent.type(field, "Next week")
    fireEvent.blur(field, { relatedTarget: document.body })
    rerender(<GroupNotesEntry groupId="g1" sessionId="s1" />)
    const button = screen.getByRole("button", { name: "Review and sign" })
    expect(button).toBeEnabled()

    await userEvent.click(button)
    finish()
    await waitFor(() => expect(mockPush).toHaveBeenCalledTimes(1))
    // The blur save and Review shared one PUT.
    expect(mockMutateAsync).toHaveBeenCalledTimes(1)
  })

  it("stays on the screen when a save is refused", async () => {
    given()
    mockMutateAsync.mockRejectedValue(new Error("refused"))
    renderScreen()

    await userEvent.type(block("Shared summary").getByRole("textbox", { name: "Plan" }), "x")
    await userEvent.click(screen.getByRole("button", { name: "Review and sign" }))
    expect(mockPush).not.toHaveBeenCalled()
  })

  it("keeps a member's typed lines when their save is refused, and sends them again", async () => {
    given()
    mockMutateAsync.mockRejectedValueOnce(new Error("This note changed while yours was being drafted."))
    renderScreen()

    const field = block("Alex Rivera").getByRole("textbox", { name: "Plan, Alex Rivera" })
    await userEvent.type(field, "Keep practising")
    fireEvent.blur(field, { relatedTarget: document.body })
    await waitFor(() => expect(mockMutateAsync).toHaveBeenCalledTimes(1))
    expect(field).toHaveValue("Keep practising")

    fireEvent.blur(field, { relatedTarget: document.body })
    await waitFor(() => expect(mockMutateAsync).toHaveBeenCalledTimes(2))
    expect(mockMutateAsync).toHaveBeenLastCalledWith({
      kind: "member",
      patientId: "p1",
      lines: { participation: "", response: "", plan: "Keep practising" },
    })
  })

  it("shows a signed member's lines read-only and says an education member's lines are optional", () => {
    given({
      note_shape: "summary_and_attendance",
      members: [member("p1", "Alex Rivera", { signed: true, participation: "Shared." }), member("p2", "Sam Okafor")],
    })
    renderScreen()

    expect(block("Alex Rivera").getByRole("textbox", { name: "Took part, Alex Rivera" })).toHaveAttribute("readonly")
    expect(block("Sam Okafor").getByText(/Optional/)).toBeInTheDocument()
  })
})
