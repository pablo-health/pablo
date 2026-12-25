// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Settings > Clinicians: how much of colleagues' calendars each clinician sees.
 * The API client is faked at the get/put layer, so each case also proves the
 * route it uses.
 */

import { beforeEach, describe, expect, it, vi } from "vitest"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"

import { ApiError } from "@/lib/api/client"
import type { ClinicianCalendarVisibility } from "@/lib/api/calendarVisibility"
import { CalendarVisibilitySection } from "../CalendarVisibilitySection"

const api = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn() }))

vi.mock("@/lib/api/client", async (importActual) => ({
  ...(await importActual<typeof import("@/lib/api/client")>()),
  ...api,
}))

vi.mock("@/lib/auth-context", () => ({
  useAuth: () => ({ user: { uid: "u1" }, loading: false, getIdToken: async () => "token" }),
}))

let rows: ClinicianCalendarVisibility[]

function renderSection() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <CalendarVisibilitySection />
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  vi.clearAllMocks()
  rows = [
    {
      user_id: "owner",
      name: "Olive Owner",
      email: "olive@example.com",
      level: "availability",
      sees_whole_practice: true,
    },
    {
      user_id: "c",
      name: "Casey Colleague",
      email: "casey@example.com",
      level: "availability",
      sees_whole_practice: false,
    },
  ]
  api.get.mockImplementation(async (path: string) => {
    if (path === "/api/practice/calendar-visibility") return { clinicians: rows }
    throw new Error(`unexpected GET ${path}`)
  })
  api.put.mockImplementation(async (path: string, body: { level: string }) => {
    rows = rows.map((r) =>
      `/api/practice/calendar-visibility/${r.user_id}` === path
        ? { ...r, level: body.level as ClinicianCalendarVisibility["level"] }
        : r,
    )
    return { clinicians: rows }
  })
})

describe("CalendarVisibilitySection", () => {
  it("lets the owner or an admin set a clinician's level", async () => {
    renderSection()
    const select = await screen.findByRole("combobox", {
      name: "What Casey Colleague sees of colleagues' calendars",
    })
    expect(select).toHaveValue("availability")

    await userEvent.selectOptions(select, "full")

    await waitFor(() => expect(api.put).toHaveBeenCalled())
    expect(api.put.mock.calls[0].slice(0, 2)).toEqual([
      "/api/practice/calendar-visibility/c",
      { level: "full" },
    ])
    await waitFor(() => expect(select).toHaveValue("full"))
  })

  it("shows the owner and admins as seeing the whole practice, with no control", async () => {
    renderSection()
    expect(await screen.findByText("Sees the whole practice")).toBeInTheDocument()
    expect(screen.getAllByRole("combobox")).toHaveLength(1)
  })

  it("shows nothing to a clinician, for whom the list is a 403", async () => {
    api.get.mockRejectedValue(new ApiError("NOT_PRACTICE_ADMIN", "Only…", undefined, 403))
    renderSection()
    await waitFor(() => expect(api.get).toHaveBeenCalled())
    expect(screen.queryByRole("region", { name: "Colleagues' calendars" })).toBeNull()
    expect(screen.queryByRole("combobox")).toBeNull()
  })
})
