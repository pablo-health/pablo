// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { fireEvent, render, screen } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import { peopleWords } from "@/lib/peopleTerm"

vi.mock("next/navigation", () => ({ usePathname: () => "/dashboard/settings/profile" }))
vi.mock("@/lib/featureGates", () => ({ useFeaturePredicate: () => () => true }))
vi.mock("@/hooks/usePeopleTerm", () => ({ usePeopleTerm: () => peopleWords("clients") }))
vi.mock("@/components/billing/billingSlots.extensions", () => ({ useFilesClaims: () => true }))
vi.mock("@/hooks/usePreferences", () => ({ usePreferences: () => ({ data: { billing_setup_state: null } }) }))

import { SettingsNav } from "../SettingsNav"

describe("settings search", () => {
  it.each(["invite", "team", "staff", "colleague", "admin"])("finds Team for %s", (word) => {
    render(<SettingsNav />)
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: word } })

    expect(screen.getByRole("link", { name: "Team" })).toBeInTheDocument()
  })

  it.each(["fee", "rates", "scheduling", "appointment types"])("finds Services for %s", (query) => {
    render(<SettingsNav />)
    fireEvent.change(screen.getByLabelText("Find a setting"), { target: { value: query } })

    expect(screen.getByRole("link", { name: "Services" })).toHaveAttribute("href", "/dashboard/settings/services")
  })

  it.each(["timezone", "time zone"])("finds Availability, where the time zone is set, for %s", (query) => {
    render(<SettingsNav />)
    fireEvent.change(screen.getByLabelText("Find a setting"), { target: { value: query } })

    expect(screen.getByRole("link", { name: "Availability" })).toHaveAttribute(
      "href",
      "/dashboard/settings/availability",
    )
  })

  it("lists Superbills under its own name", () => {
    render(<SettingsNav />)

    expect(screen.getByRole("link", { name: "Superbills" })).toHaveAttribute("href", "/dashboard/settings/superbills")
  })
})
