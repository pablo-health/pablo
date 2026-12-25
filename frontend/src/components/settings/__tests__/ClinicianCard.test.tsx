// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Settings > Profile: the Clinicians card. The API client is faked at the
 * get/post/del layer, so each case also proves the route and method it uses.
 */

import { beforeEach, describe, expect, it, vi } from "vitest"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"

import { ApiError } from "@/lib/api/client"
import type { PracticeInvite } from "@/lib/api/practiceInvites"
import { ClinicianCard } from "../ClinicianCard"
import { ClinicianCardExtras } from "../settingsSlots.extensions"

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), del: vi.fn() }))

vi.mock("@/lib/api/client", async (importActual) => ({
  ...(await importActual<typeof import("@/lib/api/client")>()),
  ...api,
}))

vi.mock("@/lib/auth-context", () => ({
  useAuth: () => ({ user: { uid: "u1" }, loading: false, getIdToken: async () => "token" }),
}))

const CLINICIANS = [
  { user_id: "owner", name: "Olive Owner", email: "olive@example.com", is_owner: true, is_admin: true },
  { user_id: "c", name: "Casey Colleague", email: "casey@example.com", is_owner: false, is_admin: false },
]

const LEAVER_CLIENTS = {
  clients: [
    { patient_id: "p1", first_name: "Xan", last_name: "Client" },
    { patient_id: "p2", first_name: "Yara", last_name: "Client" },
  ],
  groups: [{ group_id: "g1", name: "Tuesday group" }],
  receivers: [
    { user_id: "owner", name: "Olive Owner" },
    { user_id: "d", name: "Devon Diaz" },
  ],
}

let pending: PracticeInvite[]

function invite(id: string, email: string): PracticeInvite {
  return {
    id,
    email,
    invited_by: "owner",
    created_at: "2026-11-20T15:00:00Z",
    expires_at: "2026-12-04T15:00:00Z",
  }
}

function renderCard(isOwner = true) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <ClinicianCard isOwner={isOwner} />
    </QueryClientProvider>,
  )
}

const form = () => screen.getByRole("textbox", { name: "Email" })
const pendingList = () => screen.getByRole("region", { name: "Pending invitations" })

beforeEach(() => {
  vi.clearAllMocks()
  pending = [invite("i1", "riley@example.com")]
  api.get.mockImplementation(async (path: string) => {
    if (path === "/api/practice/admins") return { clinicians: CLINICIANS }
    if (path === "/api/practice/calendar-visibility") return { clinicians: [] }
    if (path === "/api/practice/invites") return { invites: [...pending] }
    if (path === "/api/practice/members/c/clients") return LEAVER_CLIENTS
    throw new Error(`unexpected GET ${path}`)
  })
  api.post.mockImplementation(async (path: string, body: { email: string }) => {
    if (path === "/api/practice/members/c/remove") return { clients_handed_over: 2 }
    if (path !== "/api/practice/invites") throw new Error(`unexpected POST ${path}`)
    const created = invite("i2", body.email)
    pending = [created, ...pending]
    return { ...created, email_sent: true }
  })
  api.del.mockImplementation(async (path: string) => {
    pending = pending.filter((i) => `/api/practice/invites/${i.id}` !== path)
  })
})

describe("ClinicianCard", () => {
  it("shows the owner the clinicians, the pending invitations and the invite form", async () => {
    renderCard()

    const clinicians = await screen.findByRole("region", { name: "Clinicians in your practice" })
    expect(within(clinicians).getByText("Olive Owner")).toBeInTheDocument()
    expect(within(clinicians).getByText("Casey Colleague")).toBeInTheDocument()
    expect(await screen.findByText("riley@example.com")).toBeInTheDocument()
    expect(within(pendingList()).getByText(/^Sent /)).toBeInTheDocument()
    expect(form()).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Invite" })).toBeInTheDocument()
  })

  it("invites an address and lists the new invitation", async () => {
    renderCard()
    await screen.findByText("riley@example.com")

    await userEvent.type(form(), "  sam@example.com ")
    await userEvent.click(screen.getByRole("button", { name: "Invite" }))

    expect(api.post).toHaveBeenCalledWith("/api/practice/invites", { email: "sam@example.com" }, undefined)
    expect(await within(pendingList()).findByText("sam@example.com")).toBeInTheDocument()
    expect(screen.getByRole("status")).toHaveTextContent("Invitation sent to sam@example.com.")
    expect(form()).toHaveValue("")
  })

  it("does not say the email went when it did not", async () => {
    api.post.mockResolvedValueOnce({ ...invite("i2", "sam@example.com"), email_sent: false })
    renderCard()

    await userEvent.type(form(), "sam@example.com")
    await userEvent.click(screen.getByRole("button", { name: "Invite" }))

    expect(await screen.findByRole("status")).toHaveTextContent(
      "The invitation to sam@example.com is saved, but the email didn't send.",
    )
    expect(screen.getByRole("status")).not.toHaveTextContent(/Invitation sent|Revoke/)
  })

  it("revokes an invitation and removes it", async () => {
    renderCard()

    await userEvent.click(
      await screen.findByRole("button", { name: "Revoke the invitation to riley@example.com" }),
    )

    expect(api.del).toHaveBeenCalledWith("/api/practice/invites/i1", undefined)
    await waitFor(() => expect(screen.queryByText("riley@example.com")).toBeNull())
  })

  it("says in plain words when the address is refused", async () => {
    api.post.mockRejectedValueOnce(new ApiError("VALIDATION_ERROR", "value_error", undefined, 422))
    renderCard()

    await userEvent.type(form(), "sam@example")
    await userEvent.click(screen.getByRole("button", { name: "Invite" }))

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "That doesn't look like an email address. Check it and try again.",
    )
  })

  it("says in plain words when the invitation was already accepted", async () => {
    api.del.mockRejectedValueOnce(
      new ApiError("INVITE_REDEEMED", "This invitation has already been accepted", undefined, 409),
    )
    renderCard()

    await userEvent.click(
      await screen.findByRole("button", { name: "Revoke the invitation to riley@example.com" }),
    )

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "That invitation has already been accepted.",
    )
  })

  it("adds nothing when an interceptor has already explained the failure", async () => {
    const refused = new ApiError("SUBSCRIPTION_REQUIRED", "inactive", undefined, 402)
    refused.handledExternally = true
    api.post.mockRejectedValueOnce(refused)
    renderCard()

    await userEvent.type(form(), "sam@example.com")
    await userEvent.click(screen.getByRole("button", { name: "Invite" }))

    await waitFor(() => expect(api.post).toHaveBeenCalled())
    await waitFor(() => expect(screen.getByRole("button", { name: "Invite" })).toBeEnabled())
    expect(screen.queryByRole("alert")).toBeNull()
  })

  it("removes a clinician once every client has someone to take them over", async () => {
    renderCard()

    expect(
      screen.queryByRole("button", { name: "Remove Olive Owner from the practice" }),
    ).toBeNull()
    await userEvent.click(
      await screen.findByRole("button", { name: "Remove Casey Colleague from the practice" }),
    )
    const dialog = await screen.findByRole("dialog")
    expect(await within(dialog).findByText("Xan Client")).toBeInTheDocument()
    const confirm = within(dialog).getByRole("button", { name: "Remove Casey Colleague" })
    expect(confirm).toBeDisabled()

    await userEvent.selectOptions(
      within(dialog).getByRole("combobox", { name: "Who takes over Xan Client" }),
      "d",
    )
    expect(confirm).toBeDisabled()
    await userEvent.selectOptions(within(dialog).getByLabelText(/Hand their/), "owner")
    // The group Casey leads alone still has nobody.
    expect(confirm).toBeDisabled()
    await userEvent.selectOptions(
      within(dialog).getByRole("combobox", { name: "Who leads Tuesday group" }),
      "d",
    )
    expect(confirm).toBeEnabled()
    await userEvent.click(confirm)

    expect(api.post).toHaveBeenCalledWith(
      "/api/practice/members/c/remove",
      { default_receiver_id: "owner", overrides: { p1: "d" }, group_leaders: { g1: "d" } },
      undefined,
    )
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())
  })

  it("says why when an admin may not remove another admin", async () => {
    api.post.mockRejectedValueOnce(
      new ApiError("NOT_PRACTICE_OWNER", "owner only", undefined, 403),
    )
    renderCard()

    await userEvent.click(
      await screen.findByRole("button", { name: "Remove Casey Colleague from the practice" }),
    )
    const dialog = await screen.findByRole("dialog")
    await within(dialog).findByText("Xan Client")
    await userEvent.selectOptions(within(dialog).getByLabelText(/Hand their/), "d")
    await userEvent.selectOptions(within(dialog).getByLabelText("Who leads Tuesday group"), "d")
    await userEvent.click(within(dialog).getByRole("button", { name: "Remove Casey Colleague" }))

    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "Only the practice owner can remove a practice admin.",
    )
  })

  it("says when the new leader is booked over a meeting of the group", async () => {
    const booked = "A leader has an appointment on Tuesday 5 January 2027 at 6:00 PM"
    api.post.mockRejectedValueOnce(new ApiError("LEADER_BOOKED", booked, undefined, 409))
    renderCard()

    await userEvent.click(
      await screen.findByRole("button", { name: "Remove Casey Colleague from the practice" }),
    )
    const dialog = await screen.findByRole("dialog")
    expect(dialog).toHaveTextContent(
      "Choose who takes over their clients and the groups only they lead.",
    )
    await userEvent.selectOptions(within(dialog).getByLabelText(/Hand their/), "d")
    await userEvent.selectOptions(within(dialog).getByLabelText("Who leads Tuesday group"), "d")
    await userEvent.click(within(dialog).getByRole("button", { name: "Remove Casey Colleague" }))

    expect(await within(dialog).findByRole("alert")).toHaveTextContent(booked)
  })

  it("shows an admin the invitations but not the owner-only clinicians list", async () => {
    renderCard(false)

    expect(await screen.findByText("riley@example.com")).toBeInTheDocument()
    expect(api.get).not.toHaveBeenCalledWith("/api/practice/admins", undefined)
    expect(screen.queryByRole("region", { name: "Clinicians in your practice" })).toBeNull()
  })
})

describe("ClinicianCardExtras", () => {
  it("renders nothing in this build", () => {
    expect(ClinicianCardExtras()).toBeNull()
  })
})
