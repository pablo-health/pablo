// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import { peopleWords } from "@/lib/peopleTerm"

vi.mock("next/navigation", () => ({ usePathname: () => "/dashboard/settings/profile" }))
vi.mock("@/lib/featureGates", () => ({ useFeaturePredicate: () => () => true }))
vi.mock("@/hooks/usePeopleTerm", () => ({ usePeopleTerm: () => peopleWords("clients") }))
vi.mock("@/components/billing/billingSlots.extensions", () => ({ useFilesClaims: () => false }))
vi.mock("@/hooks/usePreferences", () => ({ usePreferences: () => ({ data: {} }) }))

import { SettingsNav } from "../SettingsNav"

describe("searching the settings nav", () => {
  it.each(["fee", "rates"])("finds Scheduling for %s", async (query) => {
    const user = userEvent.setup()
    render(<SettingsNav />)

    await user.type(screen.getByLabelText("Find a setting"), query)

    expect(screen.getByRole("link", { name: "Scheduling" })).toHaveAttribute("href", "/dashboard/settings/scheduling")
  })

  it("lists Superbills under its own name", () => {
    render(<SettingsNav />)

    expect(screen.getByRole("link", { name: "Superbills" })).toHaveAttribute("href", "/dashboard/settings/superbills")
  })
})
