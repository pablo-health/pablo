// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/** One message per refused change, with the app's real QueryClient and its toast. */

import { beforeEach, describe, expect, it, vi } from "vitest"
import { QueryClientProvider } from "@tanstack/react-query"
import { render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"

import { GroupSessionRun } from "../GroupSessionRun"
import { createAppQueryClient } from "@/components/providers"
import { ApiError } from "@/lib/api/client"
import { endGroupSession, fetchGroupSession, markAttendance } from "@/lib/api/groups"

vi.mock("@/lib/auth-context", () => ({ useAuth: () => ({ loading: false }) }))
vi.mock("@/lib/api/groups", async (actual) => ({
  ...(await actual<typeof import("@/lib/api/groups")>()),
  fetchGroupSession: vi.fn(),
  endGroupSession: vi.fn(),
  markAttendance: vi.fn(),
}))

const SAM = { patient_id: "p2", name: "Sam Okafor", status: null, arrived_at: null, excused_source: null }

function renderScreen() {
  const showToast = vi.fn()
  render(
    <QueryClientProvider client={createAppQueryClient(showToast)}>
      <GroupSessionRun groupId="g1" sessionId="s1" />
    </QueryClientProvider>,
  )
  return showToast
}

describe("GroupSessionRun messages", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(fetchGroupSession).mockResolvedValue({
      id: "s1",
      group_id: "g1",
      group_name: "Tuesday group",
      start_at: "2026-12-15T23:00:00Z",
      end_at: "2026-12-16T00:30:00Z",
      status: "in_progress",
      members: [SAM],
    })
  })

  it("asks for the marks on a refused End, without a toast saying it again", async () => {
    vi.mocked(endGroupSession).mockRejectedValue(
      new ApiError("ATTENDANCE_INCOMPLETE", "Mark who came before ending: Sam Okafor", {
        unmarked: [{ patient_id: "p2", name: "Sam Okafor" }],
      }),
    )
    const showToast = renderScreen()
    await userEvent.click(await screen.findByRole("button", { name: "End session" }))

    expect(await screen.findByRole("alert")).toHaveTextContent("Mark Sam Okafor to end the session.")
    expect(showToast).not.toHaveBeenCalled()
  })

  it("shows any other refusal once, as the toast", async () => {
    vi.mocked(markAttendance).mockRejectedValue(
      new ApiError("SESSION_CLOSED", "This session is ended"),
    )
    const showToast = renderScreen()
    const pills = within(await screen.findByRole("group", { name: "Attendance for Sam Okafor" }))
    await userEvent.click(pills.getByRole("button", { name: "Absent" }))

    await waitFor(() => expect(showToast).toHaveBeenCalledWith("This session is ended"))
    expect(showToast).toHaveBeenCalledTimes(1)
    expect(screen.queryByText("This session is ended")).toBeNull()
    expect(screen.queryByRole("alert")).toBeNull()
  })
})
