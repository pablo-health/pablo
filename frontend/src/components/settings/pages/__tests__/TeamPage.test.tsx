// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/** Which cards each role sees on Practice > Team. The server still decides. */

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
vi.mock("../../PracticeAdminsCard", () => ({ PracticeAdminsCard: () => <p>admins card</p> }))
vi.mock("../../ClinicianCard", () => ({
  ClinicianCard: ({ isOwner }: { isOwner: boolean }) => <p>{`clinicians card, owner=${isOwner}`}</p>,
}))

function given(status: { is_practice_owner?: boolean; is_practice_admin?: boolean }) {
  mockStatus.mockReturnValue({ data: { practice_name: "Calm Practice", ...status } })
}

describe("TeamPage", () => {
  beforeEach(() => vi.clearAllMocks())

  it("shows the owner all three cards", () => {
    given({ is_practice_owner: true, is_practice_admin: true })
    render(<TeamPage />)
    expect(screen.getByText("name card, canEdit=true")).toBeInTheDocument()
    expect(screen.getByText("clinicians card, owner=true")).toBeInTheDocument()
    expect(screen.getByText("admins card")).toBeInTheDocument()
  })

  it("shows an admin the editable name and the clinicians, not the admins card", () => {
    given({ is_practice_owner: false, is_practice_admin: true })
    render(<TeamPage />)
    expect(screen.getByText("name card, canEdit=true")).toBeInTheDocument()
    expect(screen.getByText("clinicians card, owner=false")).toBeInTheDocument()
    expect(screen.queryByText("admins card")).toBeNull()
  })

  it("shows a clinician who is neither owner nor admin only the read-only name", () => {
    given({ is_practice_owner: false, is_practice_admin: false })
    render(<TeamPage />)
    expect(screen.getByText("name card, canEdit=false")).toBeInTheDocument()
    expect(screen.queryByText(/clinicians card/)).toBeNull()
    expect(screen.queryByText("admins card")).toBeNull()
  })

  it("shows nothing before the status arrives", () => {
    mockStatus.mockReturnValue({ data: undefined })
    const { container } = render(<TeamPage />)
    expect(container).toBeEmptyDOMElement()
  })
})
