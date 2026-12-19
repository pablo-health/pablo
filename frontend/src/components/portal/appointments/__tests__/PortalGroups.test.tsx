// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/** The client's groups under Appointments: next meetings, leaders, "I can't make it", own marks. */

import { beforeEach, describe, expect, it, vi } from "vitest"
import { render, screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import type { PortalGroup } from "@/lib/api/patientAppointments"
import * as api from "@/lib/api/patientAppointments"
import { PortalGroups } from "../PortalGroups"
import { CANT_MAKE_IT, EXCUSED } from "../appointmentsCopy"

vi.mock("@/lib/api/patientAppointments")

const NOW = new Date("2026-09-20T12:00:00Z")
const TZ = "America/New_York"

const GROUP: PortalGroup = {
  group_id: "g1",
  name: "Tuesday group",
  place: "in_person",
  room: "Room 2",
  video_link: null,
  leaders: ["Avery Ashworth", "Blake Bose"],
  upcoming: [
    {
      start_at: "2026-09-22T22:00:00Z",
      end_at: "2026-09-22T23:30:00Z",
      excused: false,
      can_excuse: true,
    },
    {
      start_at: "2026-09-29T22:00:00Z",
      end_at: "2026-09-29T23:30:00Z",
      excused: true,
      can_excuse: false,
    },
  ],
  attendance: [
    { start_at: "2026-09-08T22:00:00Z", status: "present" },
    { start_at: "2026-09-15T22:00:00Z", status: "absent" },
  ],
}

function renderIt(group: PortalGroup = GROUP) {
  vi.mocked(api.getPatientGroups).mockResolvedValue({ ok: true, data: [group] })
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <PortalGroups token="t" timeZone={TZ} now={NOW} />
    </QueryClientProvider>,
  )
}

describe("PortalGroups", () => {
  beforeEach(() => vi.clearAllMocks())

  it("shows the group, its place and leaders, the next meetings and the client's own marks", async () => {
    renderIt()

    expect(await screen.findByText("Tuesday group")).toBeInTheDocument()
    expect(screen.getByText("In person, Room 2 · Led by Avery Ashworth and Blake Bose")).toBeInTheDocument()
    const meetings = screen.getAllByTestId("group-meeting")
    expect(meetings).toHaveLength(2)
    expect(within(meetings[0]).getByRole("button", { name: CANT_MAKE_IT })).toBeInTheDocument()
    expect(within(meetings[1]).getByText(EXCUSED)).toBeInTheDocument()
    expect(within(meetings[1]).queryByRole("button")).toBeNull()
    expect(screen.getByText("Missed the last one")).toBeInTheDocument()
  })

  it("sends the meeting's start, then asks again", async () => {
    vi.mocked(api.excuseFromGroupSession).mockResolvedValue({ ok: true, data: undefined })
    renderIt()

    await userEvent.click(await screen.findByRole("button", { name: CANT_MAKE_IT }))

    expect(api.excuseFromGroupSession).toHaveBeenCalledWith({
      token: "t",
      groupId: "g1",
      startAt: "2026-09-22T22:00:00Z",
    })
    expect(api.getPatientGroups).toHaveBeenCalledTimes(2)
  })

  it("says so when the excuse is refused", async () => {
    vi.mocked(api.excuseFromGroupSession).mockResolvedValue({
      ok: false,
      status: 409,
      code: "SESSION_STARTED",
      message: "This session has started",
    })
    renderIt()

    await userEvent.click(await screen.findByRole("button", { name: CANT_MAKE_IT }))

    expect(await screen.findByTestId("portal-groups-error")).toHaveTextContent(
      "That didn't go through. Try again.",
    )
  })

  it("offers the video link only inside the join window", async () => {
    renderIt({
      ...GROUP,
      place: "video",
      room: null,
      video_link: "https://meet.example.test/g1",
      upcoming: [
        { ...GROUP.upcoming[0], start_at: "2026-09-20T12:10:00Z", end_at: "2026-09-20T13:00:00Z" },
        GROUP.upcoming[0],
      ],
    })

    const meetings = await screen.findAllByTestId("group-meeting")
    expect(within(meetings[0]).getByRole("link", { name: "Join" })).toHaveAttribute(
      "href",
      "https://meet.example.test/g1",
    )
    expect(within(meetings[1]).queryByRole("link")).toBeNull()
    expect(screen.getByText(/^Online · Led by/)).toBeInTheDocument()
  })

  it("renders nothing for a client in no group", () => {
    vi.mocked(api.getPatientGroups).mockResolvedValue({ ok: true, data: [] })
    const client = new QueryClient()
    const { container } = render(
      <QueryClientProvider client={client}>
        <PortalGroups token="t" timeZone={TZ} now={NOW} />
      </QueryClientProvider>,
    )
    expect(container).toBeEmptyDOMElement()
  })
})
