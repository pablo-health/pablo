// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { describe, expect, it, vi } from "vitest"
import { render, screen } from "@testing-library/react"

import { ProfilePage } from "../ProfilePage"

vi.mock("../../useSettingsPreferences", () => ({
  useSettingsPreferences: () => ({ preferences: {}, save: vi.fn(), isSaving: false }),
  useSettingsUserStatus: () => ({
    data: { practice_name: "Calm Practice", is_practice_owner: true, is_practice_admin: true },
  }),
}))
vi.mock("../../ProfileSettings", () => ({ ProfileSettings: () => null }))
vi.mock("../../ProviderTypeSettings", () => ({ ProviderTypeSettings: () => null }))
vi.mock("../../PeopleTermSettings", () => ({ PeopleTermSettings: () => null }))

describe("ProfilePage", () => {
  it("leaves the practice name, clinicians and admins to the Team page, even for the owner", () => {
    render(<ProfilePage />)
    expect(screen.getByText("Clinician type")).toBeInTheDocument()
    expect(screen.queryByText("Practice")).toBeNull()
    expect(screen.queryByText("Clinicians")).toBeNull()
  })
})
