// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { render, screen } from "@testing-library/react"
import { Palette, ClipboardCheck } from "lucide-react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { peopleWords } from "@/lib/peopleTerm"

const claims = vi.hoisted(() => ({ answer: true as boolean | undefined }))

vi.mock("next/navigation", () => ({ usePathname: () => "/dashboard/settings/appearance" }))
vi.mock("@/lib/featureGates", () => ({ useFeaturePredicate: () => () => true }))
vi.mock("@/hooks/usePeopleTerm", () => ({ usePeopleTerm: () => peopleWords("clients") }))
vi.mock("@/components/billing/billingSlots.extensions", () => ({
  useFilesClaims: () => claims.answer,
}))
vi.mock("../registry", async (importOriginal) => {
  const { findSettingsItem } = await importOriginal<typeof import("../registry")>()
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
          // The real item, so a lost claimsOnly flag fails here.
          findSettingsItem("insurance"),
        ],
      },
    ],
  }
})

import { SettingsNav } from "../SettingsNav"

describe("a claims-only settings item in the nav", () => {
  beforeEach(() => {
    claims.answer = true
  })

  it("is listed for a practice that files claims", () => {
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
    expect(screen.getByRole("link", { name: "Appearance" })).toBeInTheDocument()
  })
})
