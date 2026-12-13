// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/** The group session screen: one primary button per state, one-tap pills, and End asking for marks. */

import { beforeEach, describe, expect, it, vi } from "vitest"
import { render, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"

import { GroupSessionRun } from "../GroupSessionRun"
import { ApiError } from "@/lib/api/client"
import type { GroupSessionRun as Run, SessionMember } from "@/lib/api/groups"

const mockRun = vi.fn()
const mockMutate = vi.fn()

vi.mock("@/hooks/useGroupSession", () => ({
  useGroupSession: () => ({ data: mockRun(), isLoading: false, isError: false }),
  useChangeGroupSession: () => ({ mutate: mockMutate, isPending: false, error: null }),
}))

const member = (patient_id: string, name: string, extra: Partial<SessionMember> = {}) => ({
  patient_id,
  name,
  status: null,
  arrived_at: null,
  excused_source: null,
  ...extra,
})

const ALEX = member("p1", "Alex Rivera")
const SAM = member("p2", "Sam Okafor")
const JO = member("p3", "Jo Park", { status: "excused", excused_source: "portal" })

function given(run: Partial<Run>) {
  mockRun.mockReturnValue({
    id: "s1",
    group_id: "g1",
    group_name: "Tuesday group",
    start_at: "2026-12-15T23:00:00Z",
    end_at: "2026-12-16T00:30:00Z",
    status: "in_progress",
    members: [ALEX, SAM, JO],
    ...run,
  })
}

const pills = (name: string) => within(screen.getByRole("group", { name: `Attendance for ${name}` }))

describe("GroupSessionRun", () => {
  beforeEach(() => vi.clearAllMocks())

  it("offers only Start session before the session starts", async () => {
    given({ status: "scheduled" })
    render(<GroupSessionRun groupId="g1" sessionId="s1" />)

    expect(screen.queryByRole("button", { name: "End session" })).toBeNull()
    expect(screen.queryByRole("link", { name: "Review notes" })).toBeNull()
    await userEvent.click(screen.getByRole("button", { name: "Start session" }))
    expect(mockMutate).toHaveBeenCalledWith({ kind: "start" })
  })

  it("shows four pills per member, each at least 44px, and marks with one tap", async () => {
    given({})
    render(<GroupSessionRun groupId="g1" sessionId="s1" />)

    expect(screen.queryByRole("button", { name: "Start session" })).toBeNull()
    expect(screen.getByRole("button", { name: "End session" })).toHaveClass("min-h-11")
    for (const name of ["Alex Rivera", "Sam Okafor", "Jo Park"]) {
      const row = pills(name).getAllByRole("button")
      expect(row.map((b) => b.textContent)).toEqual(["Present", "Late", "Absent", "Excused"])
      row.forEach((b) => expect(b).toHaveClass("min-h-11"))
    }
    await userEvent.click(pills("Sam Okafor").getByRole("button", { name: "Absent" }))
    expect(mockMutate).toHaveBeenCalledWith({ kind: "mark", patientId: "p2", status: "absent" })
  })

  it("shows a member excused in the portal as already marked", async () => {
    given({})
    render(<GroupSessionRun groupId="g1" sessionId="s1" />)

    const excused = pills("Jo Park").getByRole("button", { name: "Excused" })
    expect(excused).toHaveAttribute("aria-pressed", "true")
    expect(screen.getByText("Excused in the portal")).toBeInTheDocument()
    await userEvent.click(excused)
    expect(mockMutate).not.toHaveBeenCalled()
  })

  it("fills in the rest with Everyone is here, and hides it once nobody is unmarked", async () => {
    given({})
    const { rerender } = render(<GroupSessionRun groupId="g1" sessionId="s1" />)
    await userEvent.click(screen.getByRole("button", { name: "Everyone is here" }))
    expect(mockMutate).toHaveBeenCalledWith({ kind: "everyone-here" })

    given({ members: [{ ...ALEX, status: "present" }, { ...SAM, status: "absent" }, JO] })
    rerender(<GroupSessionRun groupId="g1" sessionId="s1" />)
    expect(screen.queryByRole("button", { name: "Everyone is here" })).toBeNull()
  })

  it("asks for the missing marks when End is refused, until they are made", async () => {
    given({ members: [{ ...ALEX, status: "present" }, SAM, JO] })
    mockMutate.mockImplementation((_change, options) =>
      options?.onError?.(
        new ApiError("ATTENDANCE_INCOMPLETE", "Mark who came before ending: Sam Okafor", {
          unmarked: [{ patient_id: "p2", name: "Sam Okafor" }],
        }),
      ),
    )
    const { rerender } = render(<GroupSessionRun groupId="g1" sessionId="s1" />)
    await userEvent.click(screen.getByRole("button", { name: "End session" }))
    expect(mockMutate).toHaveBeenCalledWith({ kind: "end" }, expect.anything())
    expect(screen.getByRole("alert")).toHaveTextContent("Mark Sam Okafor to end the session.")

    given({ members: [{ ...ALEX, status: "present" }, { ...SAM, status: "late" }, JO] })
    rerender(<GroupSessionRun groupId="g1" sessionId="s1" />)
    expect(screen.queryByRole("alert")).toBeNull()
  })

  it("offers Review notes once ended, with the marks fixed", () => {
    given({ status: "ended", members: [{ ...ALEX, status: "present" }, JO] })
    render(<GroupSessionRun groupId="g1" sessionId="s1" />)

    expect(screen.getByRole("link", { name: "Review notes" })).toHaveAttribute(
      "href",
      "/dashboard/groups/g1/sessions/s1/notes",
    )
    expect(screen.queryByRole("button", { name: "End session" })).toBeNull()
    expect(screen.queryByRole("button", { name: "Everyone is here" })).toBeNull()
    pills("Alex Rivera").getAllByRole("button").forEach((b) => expect(b).toBeDisabled())
  })
})
