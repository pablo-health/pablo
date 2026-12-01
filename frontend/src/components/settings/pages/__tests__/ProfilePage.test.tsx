// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/** Who sees the Clinicians card on You > Profile. The server still decides. */

import { beforeEach, describe, expect, it, vi } from "vitest"
import { render, screen } from "@testing-library/react"

import { ProfilePage } from "../ProfilePage"

const mockStatus = vi.fn()

vi.mock("../../useSettingsPreferences", () => ({
  useSettingsPreferences: () => ({ preferences: {}, save: vi.fn(), isSaving: false }),
  useSettingsUserStatus: () => mockStatus(),
}))
vi.mock("@/hooks/usePeopleTerm", () => ({ usePeopleTerm: () => ({ many: "clients" }) }))
vi.mock("../../ProfileSettings", () => ({ ProfileSettings: () => null }))
vi.mock("../../ProviderTypeSettings", () => ({ ProviderTypeSettings: () => null }))
vi.mock("../../PeopleTermSettings", () => ({ PeopleTermSettings: () => null }))
vi.mock("../../PracticeNameSettings", () => ({ PracticeNameSettings: () => null }))
vi.mock("../../PracticeAdminsCard", () => ({ PracticeAdminsCard: () => <p>admins card</p> }))
vi.mock("../../ClinicianCard", () => ({
  ClinicianCard: ({ isOwner }: { isOwner: boolean }) => <p>{`clinicians card, owner=${isOwner}`}</p>,
}))

function given(status: { is_practice_owner?: boolean; is_practice_admin?: boolean }) {
  mockStatus.mockReturnValue({ data: { practice_name: "Calm Practice", ...status } })
}

describe("ProfilePage Clinicians card", () => {
  beforeEach(() => vi.clearAllMocks())

  it("is shown to the owner, with the clinicians list", () => {
    given({ is_practice_owner: true, is_practice_admin: true })
    render(<ProfilePage />)
    expect(screen.getByText("clinicians card, owner=true")).toBeInTheDocument()
  })

  it("is shown to an admin, without the owner's list", () => {
    given({ is_practice_owner: false, is_practice_admin: true })
    render(<ProfilePage />)
    expect(screen.getByText("clinicians card, owner=false")).toBeInTheDocument()
    expect(screen.queryByText("admins card")).toBeNull()
  })

  it("is not shown to a clinician who is neither owner nor admin", () => {
    given({ is_practice_owner: false, is_practice_admin: false })
    render(<ProfilePage />)
    expect(screen.queryByText(/clinicians card/)).toBeNull()
  })

  it("is not shown before the status arrives", () => {
    mockStatus.mockReturnValue({ data: undefined })
    render(<ProfilePage />)
    expect(screen.queryByText(/clinicians card/)).toBeNull()
  })
})
