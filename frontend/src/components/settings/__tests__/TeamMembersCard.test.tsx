// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Practice > Team: the Members card. The API client is faked at the
 * get/put/del/post layer, so each case also proves the route and method it uses.
 */

import { beforeEach, describe, expect, it, vi } from "vitest"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"

import { ApiError } from "@/lib/api/client"
import type { RemovedAppointmentsResponse } from "@/lib/api/practiceMembers"
import type { PracticeMember, PracticeMembersResponse } from "@/lib/api/practiceRoles"
import { TeamMembersCard } from "../TeamMembersCard"

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), put: vi.fn(), del: vi.fn() }))

vi.mock("@/lib/api/client", async (importActual) => ({
  ...(await importActual<typeof import("@/lib/api/client")>()),
  ...api,
}))

vi.mock("@/lib/auth-context", () => ({
  useAuth: () => ({ user: { uid: "u1" }, loading: false, getIdToken: async () => "token" }),
}))

function member(over: Partial<PracticeMember> & { user_id: string; name: string }): PracticeMember {
  return {
    email: `${over.user_id}@example.com`,
    kind: "clinician",
    roles: [],
    is_admin: false,
    is_owner: false,
    ...over,
  }
}

const ROLES = [
  { key: "biller", label: "Biller" },
  { key: "front_desk", label: "Front desk" },
]

let state: PracticeMembersResponse

const REMOVED_PATH = "/api/practice/members/removed-appointments"
// What Casey's removal leaves on the calendar.
const LEFT_BEHIND: RemovedAppointmentsResponse = {
  appointments: [
    {
      id: "a1",
      start_at: "2026-12-30T15:00:00Z",
      end_at: "2026-12-30T15:50:00Z",
      status: "confirmed",
      clinician_id: "c",
      clinician_name: "Casey Colleague",
      appointment_type: "Intake",
      recurring: false,
      client_name: "Xan Client",
      primary_clinician_id: "owner",
      clinician_options: ["owner"],
    },
  ],
  clinicians: [{ user_id: "owner", name: "Olive Owner" }],
}
let removed: RemovedAppointmentsResponse

const LEAVER_CLIENTS = {
  clients: [{ patient_id: "p1", first_name: "Xan", last_name: "Client" }],
  groups: [],
  receivers: [{ user_id: "owner", name: "Olive Owner" }],
}

beforeEach(() => {
  vi.clearAllMocks()
  removed = { appointments: [], clinicians: [] }
  state = {
    members: [
      member({ user_id: "owner", name: "Olive Owner", is_owner: true, is_admin: true }),
      member({ user_id: "c", name: "Casey Colleague", is_admin: true }),
      member({ user_id: "s", name: "Sam Staff", kind: "staff", roles: ["front_desk", "auditor"] }),
    ],
    roles: ROLES,
  }
  api.get.mockImplementation(async (path: string) => {
    if (path === "/api/practice/roles") return state
    if (path === "/api/practice/members/c/clients") return LEAVER_CLIENTS
    if (path === REMOVED_PATH) return removed
    throw new Error(`unexpected GET ${path}`)
  })
  api.put.mockImplementation(async (path: string) => {
    const [, userId, role] = path.match(/^\/api\/practice\/roles\/([^/]+)\/([^/]+)$/) ?? []
    if (!userId) throw new Error(`unexpected PUT ${path}`)
    state = {
      ...state,
      members: state.members.map((m) =>
        m.user_id === userId ? { ...m, roles: [...m.roles, role].sort() } : m,
      ),
    }
    return state
  })
  api.post.mockImplementation(async (path: string) => {
    if (path === "/api/practice/members/c/remove") {
      removed = LEFT_BEHIND
      return { clients_handed_over: 1 }
    }
    throw new Error(`unexpected POST ${path}`)
  })
})

function renderCard(viewer: "owner" | "admin" | "clinician") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <TeamMembersCard canManage={viewer !== "clinician"} isOwner={viewer === "owner"} />
    </QueryClientProvider>,
  )
}

const row = async (name: string) =>
  (await screen.findByText(name)).closest("li") as HTMLElement

describe("TeamMembersCard", () => {
  it("shows every member with their kind and chips", async () => {
    renderCard("owner")

    const owner = await row("Olive Owner")
    expect(within(owner).getByText("Owner")).toBeInTheDocument()
    expect(within(owner).queryByText("Admin")).toBeNull()
    expect(within(owner).getByText("owner@example.com · Clinician")).toBeInTheDocument()
    expect(within(await row("Casey Colleague")).getByText("Admin")).toBeInTheDocument()
    const staff = await row("Sam Staff")
    expect(within(staff).getByText("s@example.com · Staff")).toBeInTheDocument()
    expect(within(staff).getByText("Front desk")).toBeInTheDocument()
    // A role this deployment does not register shows its key.
    expect(within(staff).getByText("auditor")).toBeInTheDocument()
  })

  it("lets the owner grant Biller, and the chip appears", async () => {
    renderCard("owner")

    expect(screen.queryByRole("button", { name: "Change Olive Owner's type and roles" })).toBeNull()
    await userEvent.click(
      await screen.findByRole("button", { name: "Change Sam Staff's type and roles" }),
    )
    expect(screen.getByRole("checkbox", { name: "Sam Staff is an admin" })).not.toBeChecked()
    await userEvent.click(screen.getByRole("checkbox", { name: "Sam Staff has the Biller role" }))

    expect(api.put).toHaveBeenCalledWith("/api/practice/roles/s/biller", {}, undefined)
    await waitFor(async () =>
      expect(within(await row("Sam Staff")).getByText("Biller")).toBeInTheDocument(),
    )
  })

  it("takes a role away with DELETE", async () => {
    api.del.mockImplementation(async () => state)
    renderCard("admin")

    await userEvent.click(
      await screen.findByRole("button", { name: "Change Sam Staff's type and roles" }),
    )
    await userEvent.click(screen.getByRole("checkbox", { name: "Sam Staff has the Front desk role" }))

    expect(api.del).toHaveBeenCalledWith("/api/practice/roles/s/front_desk", undefined)
  })

  it("does not offer an admin the admin switch or Remove", async () => {
    renderCard("admin")

    await userEvent.click(
      await screen.findByRole("button", { name: "Change Casey Colleague's type and roles" }),
    )
    expect(screen.queryByRole("checkbox", { name: "Casey Colleague is an admin" })).toBeNull()
    expect(screen.queryByRole("button", { name: /^Remove / })).toBeNull()
  })

  it("shows a clinician who is not owner or admin the list read-only", async () => {
    renderCard("clinician")

    expect(await screen.findByText("Sam Staff")).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /Change|Remove/ })).toBeNull()
  })

  it("says why a clinician who still holds clients cannot become staff", async () => {
    const message = "Hand this member's clients and future visits to a colleague first"
    api.put.mockRejectedValueOnce(new ApiError("HOLDS_CLIENTS", message, undefined, 409))
    renderCard("owner")

    await userEvent.click(
      await screen.findByRole("button", { name: "Change Casey Colleague's type and roles" }),
    )
    await userEvent.click(screen.getByRole("radio", { name: "Staff" }))

    expect(api.put).toHaveBeenCalledWith("/api/practice/roles/c/kind", { kind: "staff" }, undefined)
    expect(await screen.findByRole("alert")).toHaveTextContent(message)
  })

  it("lets the owner remove a member once their clients have someone", async () => {
    renderCard("owner")

    await userEvent.click(
      await screen.findByRole("button", { name: "Remove Casey Colleague from the practice" }),
    )
    const dialog = await screen.findByRole("dialog")
    await within(dialog).findByText("Xan Client")
    await userEvent.selectOptions(within(dialog).getByLabelText(/Hand their/), "owner")
    await userEvent.click(within(dialog).getByRole("button", { name: "Remove Casey Colleague" }))

    expect(api.post).toHaveBeenCalledWith(
      "/api/practice/members/c/remove",
      { default_receiver_id: "owner", overrides: {}, group_leaders: {} },
      undefined,
    )
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
  })

  it("lists the removed clinician's upcoming appointments under the members", async () => {
    renderCard("owner")
    expect(await screen.findByText("Sam Staff")).toBeInTheDocument()
    expect(screen.queryByRole("region", { name: "Appointments to rearrange" })).toBeNull()

    await userEvent.click(
      await screen.findByRole("button", { name: "Remove Casey Colleague from the practice" }),
    )
    const dialog = await screen.findByRole("dialog")
    await userEvent.selectOptions(await within(dialog).findByLabelText(/Hand their/), "owner")
    await userEvent.click(within(dialog).getByRole("button", { name: "Remove Casey Colleague" }))

    const left = await screen.findByRole("region", { name: "Appointments to rearrange" })
    expect(within(left).getByText("Xan Client")).toBeInTheDocument()
    expect(within(left).getByRole("button", { name: "Reassign" })).toBeInTheDocument()
  })

  it("shows an admin the appointments to rearrange", async () => {
    removed = LEFT_BEHIND
    renderCard("admin")

    const left = await screen.findByRole("region", { name: "Appointments to rearrange" })
    expect(within(left).getByText("Xan Client")).toBeInTheDocument()
  })

  it("does not ask for the appointments to rearrange for a member who cannot change them", async () => {
    removed = LEFT_BEHIND
    renderCard("clinician")

    expect(await screen.findByText("Sam Staff")).toBeInTheDocument()
    expect(screen.queryByRole("region", { name: "Appointments to rearrange" })).toBeNull()
    expect(api.get).not.toHaveBeenCalledWith(REMOVED_PATH, undefined)
  })

  it("says why an admin may not remove another admin", async () => {
    api.post.mockRejectedValueOnce(new ApiError("NOT_PRACTICE_OWNER", "owner only", undefined, 403))
    renderCard("owner")

    await userEvent.click(
      await screen.findByRole("button", { name: "Remove Casey Colleague from the practice" }),
    )
    const dialog = await screen.findByRole("dialog")
    await within(dialog).findByText("Xan Client")
    await userEvent.selectOptions(within(dialog).getByLabelText(/Hand their/), "owner")
    await userEvent.click(within(dialog).getByRole("button", { name: "Remove Casey Colleague" }))

    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "Only the practice owner can remove a practice admin.",
    )
  })
})
