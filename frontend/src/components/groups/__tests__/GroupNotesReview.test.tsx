// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/** Review and sign: the count is the ticked notes, a name hit blocks signing, a held-back note stays signable. */

import { beforeEach, describe, expect, it, vi } from "vitest"
import { render, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"

import { GroupNotesReview } from "../GroupNotesReview"
import type { GroupNotes, MemberNote } from "@/lib/api/groups"

const mockNotes = vi.fn()
const mockMutate = vi.fn()
const mockRemember = vi.fn()

vi.mock("@/hooks/useGroupNotes", () => ({
  useGroupNotes: () => ({ data: mockNotes(), isLoading: false, isError: false }),
  useChangeGroupNotes: () => ({ mutate: mockMutate, isPending: false }),
}))
vi.mock("@/hooks/useGroupSession", () => ({
  useGroupSession: () => ({ data: { group_name: "Tuesday group" } }),
}))
vi.mock("@/hooks/useNoteSigning", () => ({
  useSignerDefaults: () => ({ loaded: true, name: "Dana Reyes", credentials: "LCSW" }),
  useRememberSigner: () => mockRemember,
}))
vi.mock("@/hooks/usePreferences", () => ({ useUserTimeZone: () => "America/New_York" }))

const member = (patient_id: string, name: string, extra: Partial<MemberNote> = {}): MemberNote => ({
  patient_id,
  name,
  attendance: "present",
  note_id: `n-${patient_id}`,
  participation: `${name.split(" ")[0]} shared a recent setback.`,
  response: "Engaged with the exercise.",
  plan: "Continue weekly.",
  names_found: [],
  different_person: [],
  left_for_leader: false,
  signed: false,
  ...extra,
})

const SIX = ["Alex Rivera", "Sam Okafor", "Jo Park", "Lee Chen", "Ana Diaz", "Kai Moss"].map((name, i) =>
  member(`p${i + 1}`, name),
)

function given(extra: Partial<GroupNotes> = {}) {
  mockNotes.mockReturnValue({
    group_session_id: "s1",
    note_shape: "summary_and_member_note",
    summary: {
      topics: "Coping with cravings.",
      exercises: "Urge surfing.",
      plan: "Practice daily.",
      status: "draft",
      names_found: [],
    },
    members: SIX,
    ...extra,
  })
}

const renderScreen = () => render(<GroupNotesReview groupId="g1" sessionId="s1" />)
const row = (name: string) => within(screen.getByRole("listitem", { name }))
const chip = () => screen.getByRole("status", { name: /No member is named/ })
const signButton = () => screen.getByRole("button", { name: /^Sign and lock/ })

describe("GroupNotesReview", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockMutate.mockReset()
  })

  it("signs all six notes in one click, the count on the button equal to the ticked notes", async () => {
    given()
    renderScreen()

    expect(chip()).toHaveAccessibleName("No member is named: checked")
    for (const m of SIX) {
      expect(row(m.name).getByRole("checkbox", { name: `Sign ${m.name}'s note` })).toBeChecked()
      expect(row(m.name).getByText(`Goes to ${m.name}'s chart.`)).toBeInTheDocument()
      // A draft is edited here, never on its own page, whose edits this flow would drop.
      expect(row(m.name).queryByRole("link", { name: "Open note" })).toBeNull()
    }
    expect(signButton()).toHaveTextContent("Sign and lock 6 notes")
    expect(signButton()).toHaveClass("min-h-11")

    await userEvent.click(signButton())
    expect(mockMutate).toHaveBeenCalledTimes(1)
    expect(mockMutate.mock.calls[0][0]).toEqual({
      kind: "sign",
      patientIds: ["p1", "p2", "p3", "p4", "p5", "p6"],
      signer: { signer_name: "Dana Reyes", signer_credentials: "LCSW" },
    })
  })

  it("holds back an unticked note and offers it again once the others are signed", async () => {
    given()
    mockMutate.mockImplementation((_change, options) => options?.onSuccess?.())
    const { rerender } = renderScreen()

    await userEvent.click(row("Sam Okafor").getByRole("checkbox"))
    expect(signButton()).toHaveTextContent("Sign and lock 5 notes")
    await userEvent.click(signButton())
    expect(mockMutate.mock.calls[0][0].patientIds).toEqual(["p1", "p3", "p4", "p5", "p6"])

    given({
      summary: { topics: "Coping.", exercises: "", plan: "", status: "signed", names_found: [] },
      members: SIX.map((m) => (m.patient_id === "p2" ? m : { ...m, signed: true })),
    })
    rerender(<GroupNotesReview groupId="g1" sessionId="s1" />)
    expect(screen.getByText("5 of 6 notes signed and locked.")).toBeInTheDocument()
    expect(row("Alex Rivera").queryByRole("checkbox")).toBeNull()
    expect(row("Alex Rivera").getByRole("link", { name: "Open note" })).toHaveAttribute(
      "href",
      "/dashboard/patients/p1/notes/n-p1",
    )
    expect(row("Sam Okafor").getByRole("checkbox")).toBeChecked()
    expect(signButton()).toHaveTextContent("Sign and lock 1 note")
    expect(signButton()).toBeEnabled()
  })

  it("highlights a name in a member's note with both answers and blocks signing until it is answered", async () => {
    const named = member("p1", "Alex Rivera", {
      participation: "Alex said Sam helped them stay sober.",
      names_found: ["Sam"],
    })
    given({ members: [named, ...SIX.slice(1)] })
    renderScreen()

    expect(row("Alex Rivera").getByText("Sam", { selector: "p mark" })).toBeInTheDocument()
    expect(chip()).toHaveAccessibleName("No member is named: not yet")
    expect(signButton()).toBeDisabled()
    expect(screen.getByText("Answer each highlighted name to sign.")).toBeInTheDocument()

    await userEvent.click(row("Alex Rivera").getByRole("button", { name: 'Replace with “a group member”' }))
    expect(mockMutate).toHaveBeenLastCalledWith({ kind: "name", patientId: "p1", name: "Sam", resolution: "replace" })
    await userEvent.click(row("Alex Rivera").getByRole("button", { name: "Different person" }))
    expect(mockMutate).toHaveBeenLastCalledWith({
      kind: "name",
      patientId: "p1",
      name: "Sam",
      resolution: "different_person",
    })
  })

  it("never shows the chip checked while a held-back note still names someone", async () => {
    const named = member("p1", "Alex Rivera", { participation: "Sat beside Jo.", names_found: ["Jo"] })
    given({ members: [named, ...SIX.slice(1)] })
    renderScreen()

    await userEvent.click(row("Alex Rivera").getByRole("checkbox"))
    expect(signButton()).toHaveTextContent("Sign and lock 5 notes")
    expect(signButton()).toBeEnabled()
    expect(chip()).toHaveAccessibleName("No member is named: not yet")
  })

  it("replaces a name in the summary across its three lines and blocks signing meanwhile", async () => {
    given({
      summary: {
        topics: "Kai led the check-in.",
        exercises: "Pairs; kai and Kaila.",
        plan: "Same time next week.",
        status: "draft",
        names_found: ["Kai"],
      },
    })
    renderScreen()

    expect(chip()).toHaveAccessibleName("No member is named: not yet")
    expect(signButton()).toBeDisabled()
    const summary = within(screen.getByRole("region", { name: "Shared summary" }))
    await userEvent.click(summary.getByRole("button", { name: 'Replace with “a group member”' }))
    expect(mockMutate).toHaveBeenCalledWith({
      kind: "summary",
      summary: {
        topics: "a group member led the check-in.",
        exercises: "Pairs; a group member and Kaila.",
        plan: "Same time next week.",
      },
    })
  })

  it("keeps a note left for the leader and one with no lines out of the batch", async () => {
    given({
      members: [
        member("p1", "Alex Rivera", { left_for_leader: true }),
        member("p2", "Sam Okafor", { participation: "", response: "", plan: "", note_id: null }),
        member("p3", "Jo Park"),
      ],
    })
    renderScreen()

    expect(row("Alex Rivera").getByRole("checkbox")).toBeDisabled()
    expect(row("Sam Okafor").getByRole("checkbox")).toBeDisabled()
    expect(row("Sam Okafor").getByText("No lines yet.")).toBeInTheDocument()
    expect(signButton()).toHaveTextContent("Sign and lock 1 note")

    await userEvent.click(row("Alex Rivera").getByRole("button", { name: "Keep as written" }))
    expect(mockMutate).toHaveBeenCalledWith({
      kind: "member",
      patientId: "p1",
      lines: { participation: "Alex shared a recent setback.", response: "Engaged with the exercise.", plan: "Continue weekly." },
      asWritten: true,
    })
  })

  it("lets an education member with no lines be signed with the attendance line", () => {
    given({
      note_shape: "summary_and_attendance",
      members: [member("p1", "Alex Rivera", { participation: "", response: "", plan: "", note_id: null })],
    })
    renderScreen()

    expect(row("Alex Rivera").getByRole("checkbox")).toBeChecked()
    expect(signButton()).toHaveTextContent("Sign and lock 1 note")
  })
})
