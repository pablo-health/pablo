// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/** Which cards, and which powers, each role gets on Practice > Team. The server still decides. */

import { beforeEach, describe, expect, it, vi } from "vitest"
import { render, screen } from "@testing-library/react"

import { TeamPage } from "../TeamPage"

const mockStatus = vi.fn()

vi.mock("../../useSettingsPreferences", () => ({
  useSettingsUserStatus: () => mockStatus(),
}))
vi.mock("@/hooks/usePeopleTerm", () => ({ usePeopleTerm: () => ({ many: "clients" }) }))
vi.mock("../../PracticeNameSettings", () => ({
  PracticeNameSettings: ({ canEdit }: { canEdit: boolean }) => <p>{`name card, canEdit=${canEdit}`}</p>,
}))
vi.mock("../../TeamMembersCard", () => ({
  TeamMembersCard: ({ canManage, isOwner }: { canManage: boolean; isOwner: boolean }) => (
    <p>{`members card, canManage=${canManage}, owner=${isOwner}`}</p>
  ),
}))
vi.mock("../../ClinicianCard", () => ({ ClinicianCard: () => <p>invite card</p> }))

function given(status: { is_practice_owner?: boolean; is_practice_admin?: boolean }) {
  mockStatus.mockReturnValue({
    data: { practice_id: "p1", practice_name: "Calm Practice", ...status },
  })
}

describe("TeamPage", () => {
  beforeEach(() => vi.clearAllMocks())

  it("lets the owner change everything and invite", () => {
    given({ is_practice_owner: true, is_practice_admin: true })
    render(<TeamPage />)
    expect(screen.getByText("name card, canEdit=true")).toBeInTheDocument()
    expect(screen.getByText("members card, canManage=true, owner=true")).toBeInTheDocument()
    expect(screen.getByText("invite card")).toBeInTheDocument()
  })

  it("lets an admin manage members and invite, without the owner's powers", () => {
    given({ is_practice_owner: false, is_practice_admin: true })
    render(<TeamPage />)
    expect(screen.getByText("name card, canEdit=true")).toBeInTheDocument()
    expect(screen.getByText("members card, canManage=true, owner=false")).toBeInTheDocument()
    expect(screen.getByText("invite card")).toBeInTheDocument()
  })

  it("shows a clinician who is neither owner nor admin the name and members read-only", () => {
    given({ is_practice_owner: false, is_practice_admin: false })
    render(<TeamPage />)
    expect(screen.getByText("name card, canEdit=false")).toBeInTheDocument()
    expect(screen.getByText("members card, canManage=false, owner=false")).toBeInTheDocument()
    expect(screen.queryByText("invite card")).toBeNull()
  })

  it("shows nothing before the status arrives", () => {
    mockStatus.mockReturnValue({ data: undefined })
    const { container } = render(<TeamPage />)
    expect(container).toBeEmptyDOMElement()
  })
})
