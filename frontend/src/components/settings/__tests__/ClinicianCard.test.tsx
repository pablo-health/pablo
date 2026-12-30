// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Practice > Team: the Invite card. The API client is faked at the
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

const ROLES = {
  members: [],
  roles: [
    { key: "biller", label: "Biller" },
    { key: "front_desk", label: "Front desk" },
  ],
}

let pending: PracticeInvite[]

function invite(id: string, email: string): PracticeInvite {
  return {
    id,
    email,
    kind: "clinician",
    roles: [],
    invited_by: "owner",
    created_at: "2026-11-20T15:00:00Z",
    expires_at: "2026-12-04T15:00:00Z",
  }
}

function renderCard() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <ClinicianCard />
    </QueryClientProvider>,
  )
}

const form = () => screen.getByRole("textbox", { name: "Email" })
const pendingList = () => screen.getByRole("region", { name: "Pending invitations" })

beforeEach(() => {
  vi.clearAllMocks()
  pending = [invite("i1", "riley@example.com")]
  api.get.mockImplementation(async (path: string) => {
    if (path === "/api/practice/roles") return ROLES
    if (path === "/api/practice/calendar-visibility") return { clinicians: [] }
    if (path === "/api/practice/invites") return { invites: [...pending] }
    throw new Error(`unexpected GET ${path}`)
  })
  api.post.mockImplementation(async (path: string, body: { email: string }) => {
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
  it("shows the pending invitations and the invite form", async () => {
    renderCard()

    expect(await screen.findByText("riley@example.com")).toBeInTheDocument()
    expect(within(pendingList()).getByText(/^Clinician · Sent /)).toBeInTheDocument()
    expect(form()).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Invite" })).toBeInTheDocument()
  })

  it("invites an address and lists the new invitation", async () => {
    renderCard()
    await screen.findByText("riley@example.com")

    await userEvent.type(form(), "  sam@example.com ")
    await userEvent.click(screen.getByRole("button", { name: "Invite" }))

    expect(api.post).toHaveBeenCalledWith(
      "/api/practice/invites",
      { email: "sam@example.com", kind: "clinician", roles: [] },
      undefined,
    )
    expect(await within(pendingList()).findByText("sam@example.com")).toBeInTheDocument()
    expect(screen.getByRole("status")).toHaveTextContent("Invitation sent to sam@example.com.")
    expect(form()).toHaveValue("")
  })

  it("invites a staff member with the roles ticked", async () => {
    renderCard()
    await screen.findByText("riley@example.com")

    expect(screen.queryByRole("checkbox", { name: "Biller" })).toBeNull()
    await userEvent.click(screen.getByRole("radio", { name: "Staff member" }))
    expect(screen.getByText("Staff members don't see client charts.")).toBeInTheDocument()
    await userEvent.click(await screen.findByRole("checkbox", { name: "Biller" }))
    await userEvent.type(form(), "bo@example.com")
    await userEvent.click(screen.getByRole("button", { name: "Invite" }))

    expect(api.post).toHaveBeenCalledWith(
      "/api/practice/invites",
      { email: "bo@example.com", kind: "staff", roles: ["biller"] },
      undefined,
    )
    // The form starts over as a clinician invite.
    await waitFor(() => expect(screen.getByRole("radio", { name: "Clinician" })).toBeChecked())
  })

  it("sends no roles when the invite went back to a clinician", async () => {
    renderCard()
    await userEvent.click(screen.getByRole("radio", { name: "Staff member" }))
    await userEvent.click(await screen.findByRole("checkbox", { name: "Front desk" }))
    await userEvent.click(screen.getByRole("radio", { name: "Clinician" }))
    await userEvent.type(form(), "cam@example.com")
    await userEvent.click(screen.getByRole("button", { name: "Invite" }))

    expect(api.post).toHaveBeenCalledWith(
      "/api/practice/invites",
      { email: "cam@example.com", kind: "clinician", roles: [] },
      undefined,
    )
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
})

describe("ClinicianCardExtras", () => {
  it("renders nothing in this build", () => {
    expect(ClinicianCardExtras()).toBeNull()
  })
})
