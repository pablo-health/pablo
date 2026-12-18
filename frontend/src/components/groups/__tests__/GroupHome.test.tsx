// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The group's home: each member's last marks read as shapes AND words, and
 * removing a member shows the first waiting client move up from the answer
 * itself, with no second read of the group.
 */

import { useState, type ReactNode } from "react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { QueryClientProvider } from "@tanstack/react-query"
import { createAppQueryClient } from "@/components/providers"
import { ToastProvider, useToast } from "@/components/ui/Toast"
import { useGroup } from "@/hooks/useGroups"
import { ApiError } from "@/lib/api/client"
import { renderWithProviders } from "@/test/renderWithProviders"
import type { AttendanceStatus, GroupDetail } from "@/types/groups"
import { GroupHome } from "../GroupHome"

const getGroup = vi.fn()
const removeGroupMember = vi.fn()
const updateGroup = vi.fn()
const confirm = vi.fn()

vi.mock("@/lib/api/groups", () => ({
  getGroup: (id: string) => getGroup(id),
  removeGroupMember: (id: string, patientId: string) => removeGroupMember(id, patientId),
  listGroups: vi.fn(),
  createGroup: vi.fn(),
  updateGroup: (id: string, data: unknown) => updateGroup(id, data),
  endGroup: vi.fn(),
  addGroupMember: vi.fn(),
}))

vi.mock("@/hooks/usePatients", () => ({
  usePatientList: () => ({ data: undefined }),
}))

vi.mock("@/hooks/useAppointmentTypes", () => ({
  useAppointmentTypes: () => ({ data: undefined }),
}))

const marks = (...statuses: AttendanceStatus[]) =>
  statuses.map((status, i) => ({ start_at: `2026-10-${10 + i}T22:00:00Z`, status }))

function detail(overrides: Partial<GroupDetail> = {}): GroupDetail {
  return {
    id: "g1",
    name: "Tuesday group",
    kind: "therapy",
    note_shape: "summary_and_member_note",
    status: "active",
    capacity: 2,
    fee_cents: 6000,
    place: "in_person",
    room: "Room 2",
    video_link: null,
    weekday: 1,
    start_time: "18:00:00",
    time_zone: "America/New_York",
    duration_minutes: 90,
    starts_on: "2026-10-01",
    ends_on: null,
    leaders: [{ user_id: "u1", name: "Dr. Lee", role: "lead" }],
    active_count: 2,
    waitlist_count: 1,
    roster: [
      {
        patient_id: "c1",
        name: "Ana Reyes",
        joined_at: "2026-10-01T00:00:00Z",
        recent: marks(...Array<AttendanceStatus>(8).fill("present")),
      },
      {
        patient_id: "c2",
        name: "Ben Okafor",
        joined_at: "2026-10-01T00:00:00Z",
        recent: marks("present", "late", "excused", "absent", "absent"),
      },
    ],
    waitlist: [{ patient_id: "c3", name: "Cy Moss", position: 1 }],
    notes_to_sign: [],
    past_sessions: [],
    ...overrides,
  }
}

function Home() {
  const { data } = useGroup("g1")
  return data ? <GroupHome group={data} /> : null
}

/** The app's own query client, so a failed write toasts the way it does in the app. */
function AppQueries({ children }: { children: ReactNode }) {
  const { showToast } = useToast()
  const [client] = useState(() => createAppQueryClient((m) => showToast(m, "error")))
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>
}

describe("GroupHome", () => {
  beforeEach(() => {
    getGroup.mockReset().mockResolvedValue(detail())
    removeGroupMember.mockReset()
    updateGroup.mockReset()
    confirm.mockReset().mockReturnValue(true)
    vi.stubGlobal("confirm", confirm)
  })
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it("shows each member's last marks as shapes with a label in words", async () => {
    renderWithProviders(<Home />)
    const rows = await screen.findAllByTestId("roster-member")

    expect(within(rows[0]).getByTestId("attendance-label")).toHaveTextContent("8 in a row")
    expect(within(rows[1]).getByTestId("attendance-label")).toHaveTextContent("Missed the last 3")

    const shapes = within(rows[1]).getAllByRole("img")
    expect(shapes.map((s) => s.getAttribute("aria-label")?.split(": ")[1])).toEqual([
      "Came",
      "Came late",
      "Excused",
      "Missed",
      "Missed",
    ])
    // A different shape per status, not only a different color.
    const drawn = shapes.map((s) => s.innerHTML.replace(/class="[^"]*"/g, ""))
    expect(new Set(drawn).size).toBe(4)
  })

  it("moves the first waiting client up when a member is removed, without a reload", async () => {
    removeGroupMember.mockResolvedValue(
      detail({
        roster: [detail().roster[0], { ...detail().roster[1], patient_id: "c3", name: "Cy Moss", recent: [] }],
        waitlist: [],
        waitlist_count: 0,
      }),
    )
    renderWithProviders(<Home />)
    await screen.findByText("Ben Okafor")
    expect(screen.getByTestId("waitlist-member")).toHaveTextContent("Cy Moss")

    fireEvent.click(screen.getByRole("button", { name: "Remove Ben Okafor" }))

    expect(confirm).toHaveBeenCalledWith("Remove Ben Okafor from Tuesday group?")
    await waitFor(() => expect(screen.queryByText("Ben Okafor")).not.toBeInTheDocument())
    expect(removeGroupMember).toHaveBeenCalledWith("g1", "c2")
    const names = screen.getAllByTestId("roster-member").map((r) => r.textContent)
    expect(names[1]).toContain("Cy Moss")
    expect(screen.queryByTestId("waitlist-member")).not.toBeInTheDocument()
    expect(getGroup).toHaveBeenCalledTimes(1)
  })

  it("says why leaders keep access to a client who left before the notes were signed", async () => {
    getGroup.mockResolvedValue(
      detail({
        notes_to_sign: [
          { patient_id: "c4", name: "Dee Park", meetings: 1 },
          { patient_id: "c5", name: "Eli Shaw", meetings: 2 },
        ],
      }),
    )
    renderWithProviders(<Home />)
    const rows = await screen.findAllByTestId("left-member")
    expect(rows.map((r) => r.textContent)).toEqual([
      "Dee ParkThe group's leaders keep access to this chart until the notes from 1 session are signed.",
      "Eli ShawThe group's leaders keep access to this chart until the notes from 2 sessions are signed.",
    ])
  })

  it("shows no one as left when every note is signed", async () => {
    renderWithProviders(<Home />)
    await screen.findByText("Ben Okafor")
    expect(screen.queryByText("Left, with notes to sign")).not.toBeInTheDocument()
  })

  it("offers the edit form with the group's own values", async () => {
    renderWithProviders(<Home />)
    fireEvent.click(await screen.findByRole("button", { name: "Edit group" }))
    expect(screen.getByLabelText("Name")).toHaveValue("Tuesday group")
    expect(screen.getByLabelText("Size")).toHaveValue(2)
    expect(screen.getByLabelText("Fee per session")).toHaveValue("60.00")
  })

  it("removes no one when the clinician does not confirm", async () => {
    confirm.mockReturnValue(false)
    renderWithProviders(<Home />)
    fireEvent.click(await screen.findByRole("button", { name: "Remove Cy Moss" }))
    expect(confirm).toHaveBeenCalledWith("Remove Cy Moss from Tuesday group?")
    expect(removeGroupMember).not.toHaveBeenCalled()
  })

  it("shows the server's reason once when a write is refused", async () => {
    const reason =
      "Only the client's primary clinician or a practice admin can give another leader access to this client."
    removeGroupMember.mockRejectedValue(
      new ApiError("GROUP_ACCESS_NOT_ALLOWED", reason, undefined, 403),
    )
    render(
      <ToastProvider>
        <AppQueries>
          <Home />
        </AppQueries>
      </ToastProvider>,
    )
    fireEvent.click(await screen.findByRole("button", { name: "Remove Ben Okafor" }))

    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent(reason))
    expect(screen.getAllByRole("alert")).toHaveLength(1)
    expect(screen.getByText("Ben Okafor")).toBeInTheDocument()
  })

  it("sends only the fields that changed, so a rename does not move the time", async () => {
    updateGroup.mockResolvedValue(detail({ name: "Tuesday evening group" }))
    renderWithProviders(<Home />)
    fireEvent.click(await screen.findByRole("button", { name: "Edit group" }))
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Tuesday evening group" } })
    fireEvent.click(screen.getByRole("button", { name: "Save" }))

    await waitFor(() => expect(updateGroup).toHaveBeenCalledTimes(1))
    expect(updateGroup).toHaveBeenCalledWith("g1", { name: "Tuesday evening group" })
  })
})
