// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { render, screen } from "@testing-library/react"
import { Palette, ClipboardCheck } from "lucide-react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { peopleWords } from "@/lib/peopleTerm"

const claims = vi.hoisted(() => ({ answer: true as boolean | undefined }))
const setup = vi.hoisted(() => ({ state: null as string[] | null, wants: false }))

vi.mock("next/navigation", () => ({ usePathname: () => "/dashboard/settings/appearance" }))
vi.mock("@/lib/featureGates", () => ({ useFeaturePredicate: () => () => true }))
vi.mock("@/hooks/usePeopleTerm", () => ({ usePeopleTerm: () => peopleWords("clients") }))
vi.mock("@/components/billing/billingSlots.extensions", () => ({
  useFilesClaims: () => claims.answer,
}))
vi.mock("@/hooks/usePreferences", () => ({
  usePreferences: () => ({
    data: { billing_setup_state: setup.state, billing_setup_wants_credentialing: setup.wants },
  }),
}))
vi.mock("../registry", () => {
  return {
    settingsGroups: [
      {
        id: "practice",
        label: "Practice",
        items: [
          { id: "appearance", label: "Appearance", icon: Palette, desc: "", page: () => null },
          {
            id: "credentialing",
            label: "Credentialing",
            icon: ClipboardCheck,
            desc: "",
            page: () => null,
            claimsOnly: true,
          },
          { id: "insurance", label: "Insurance payers", icon: ClipboardCheck, desc: "", page: () => null, claimsOnly: true },
          { id: "billing-contact", label: "Billing contact", icon: ClipboardCheck, desc: "", page: () => null, claimsOnly: true },
          { id: "billing-profile", label: "Practice identity", icon: ClipboardCheck, desc: "", page: () => null },
        ],
      },
    ],
  }
})

import { SettingsNav } from "../SettingsNav"

describe("a claims-only settings item in the nav", () => {
  beforeEach(() => {
    claims.answer = true
    setup.state = null
    setup.wants = false
  })

  it("is listed for a practice that files claims", () => {
    render(<SettingsNav />)

    expect(screen.getByRole("link", { name: "Credentialing" })).toBeInTheDocument()
    expect(screen.getByRole("link", { name: "Insurance payers" })).toBeInTheDocument()
    expect(screen.getByRole("link", { name: "Billing contact" })).toBeInTheDocument()
  })

  it("is not listed for a practice that answered self-pay only", () => {
    setup.state = ["self_pay"]
    render(<SettingsNav />)

    expect(screen.queryByRole("link", { name: "Credentialing" })).not.toBeInTheDocument()
    expect(screen.queryByRole("link", { name: "Insurance payers" })).not.toBeInTheDocument()
    expect(screen.queryByRole("link", { name: "Billing contact" })).not.toBeInTheDocument()
    expect(screen.getByRole("link", { name: "Practice identity" })).toBeInTheDocument()
  })

  it("is listed for a self-pay-only practice that asked for credentialing", () => {
    setup.state = ["self_pay"]
    setup.wants = true
    render(<SettingsNav />)

    expect(screen.getByRole("link", { name: "Credentialing" })).toBeInTheDocument()
    expect(screen.getByRole("link", { name: "Insurance payers" })).toBeInTheDocument()
  })

  it.each([
    ["does not file claims", false],
    ["has no answer yet, or the read failed", undefined],
  ])("is not listed for a practice that %s", (_label, answer) => {
    claims.answer = answer
    render(<SettingsNav />)

    expect(screen.queryByRole("link", { name: "Credentialing" })).not.toBeInTheDocument()
    expect(screen.queryByRole("link", { name: "Insurance payers" })).not.toBeInTheDocument()
    expect(screen.queryByRole("link", { name: "Billing contact" })).not.toBeInTheDocument()
    expect(screen.getByRole("link", { name: "Appearance" })).toBeInTheDocument()
  })
})
