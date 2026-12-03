// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { describe, it, expect, vi, beforeEach } from "vitest"
import { render, screen } from "@testing-library/react"

const routeParams = vi.hoisted(() => ({ section: "appearance" }))
const gate = vi.hoisted(() => ({ allow: true as boolean | null }))

const notFound = vi.hoisted(() =>
  vi.fn(() => {
    throw new Error("NEXT_NOT_FOUND")
  })
)

const redirect = vi.hoisted(() =>
  vi.fn((href: string) => {
    throw new Error(`NEXT_REDIRECT ${href}`)
  })
)
const search = vi.hoisted(() => ({ current: new URLSearchParams() }))
const claims = vi.hoisted(() => ({ answer: true as boolean | undefined }))
const setup = vi.hoisted(() => ({ prefs: { billing_setup_state: null } as object | undefined }))

vi.mock("next/navigation", () => ({
  notFound,
  redirect,
  useParams: () => routeParams,
  useSearchParams: () => search.current,
}))

vi.mock("@/lib/featureGates", () => ({
  useFeature: () => gate.allow === true,
  useSettledFeature: (name: string | undefined) => (name ? gate.allow : true),
  useFeaturePredicate: () => () => gate.allow === true,
}))

vi.mock("@/components/billing/billingSlots.extensions", () => ({
  useFilesClaims: () => claims.answer,
}))

vi.mock("@/hooks/usePreferences", () => ({ usePreferences: () => ({ data: setup.prefs }) }))

vi.mock("@/components/settings/registry", async (importOriginal) => {
  const { findSettingsItem: realItem } =
    await importOriginal<typeof import("@/components/settings/registry")>()
  // The real Insurance payers flags, so this file fails if the item loses claimsOnly.
  const insurance = { ...realItem("insurance")!, page: () => <div data-testid="insurance-page" /> }
  return {
    findSettingsItem: (id: string) =>
      ({
        insurance,
        appearance: { id: "appearance", page: () => <div data-testid="appearance-page" /> },
        portal: {
          id: "portal",
          feature: "patient_portal",
          page: () => <div data-testid="portal-page" />,
        },
        credentialing: {
          id: "credentialing",
          claimsOnly: true,
          page: () => <div data-testid="credentialing-page" />,
        },
      })[id],
    movedSettingsHref: (section: string, params: URLSearchParams) =>
      section === "compliance" ? `/dashboard/settings/tasks?${params.toString()}` : null,
  }
})

import SettingsSectionPage from "../page"

/**
 * A settings URL is guessable, bookmarkable and shareable, so hiding the nav
 * link is not enough — the route has to refuse on its own. Same posture as the
 * calendar setup route.
 */
describe("SettingsSectionPage", () => {
  beforeEach(() => {
    routeParams.section = "appearance"
    gate.allow = true
    claims.answer = true
    setup.prefs = { billing_setup_state: null }
    search.current = new URLSearchParams()
    notFound.mockClear()
    redirect.mockClear()
  })

  it("renders the page for a known, allowed item", () => {
    render(<SettingsSectionPage />)

    expect(screen.getByTestId("appearance-page")).toBeInTheDocument()
    expect(notFound).not.toHaveBeenCalled()
  })

  it("404s for a section that is not in the registry", () => {
    routeParams.section = "not-a-section"

    expect(() => render(<SettingsSectionPage />)).toThrow("NEXT_NOT_FOUND")
    expect(notFound).toHaveBeenCalled()
  })

  it("404s for a gated item this account may not see, even by direct URL", () => {
    routeParams.section = "portal"
    gate.allow = false

    expect(() => render(<SettingsSectionPage />)).toThrow("NEXT_NOT_FOUND")
    expect(notFound).toHaveBeenCalled()
  })

  it("waits for the account's answer before refusing a gated item", () => {
    // A direct load of a page this account was given: the deployment says no
    // until the per-account answer lands, and a 404 there is final.
    routeParams.section = "portal"
    gate.allow = null

    const { container } = render(<SettingsSectionPage />)

    expect(notFound).not.toHaveBeenCalled()
    expect(container).toBeEmptyDOMElement()
  })

  it("renders a claims-only item for a practice that files claims", () => {
    routeParams.section = "credentialing"

    render(<SettingsSectionPage />)

    expect(screen.getByTestId("credentialing-page")).toBeInTheDocument()
  })

  it("404s a claims-only item for a practice that does not file claims", () => {
    routeParams.section = "credentialing"
    claims.answer = false

    expect(() => render(<SettingsSectionPage />)).toThrow("NEXT_NOT_FOUND")
  })

  it("renders nothing for a claims-only item until the answer is known", () => {
    routeParams.section = "credentialing"
    claims.answer = undefined

    const { container } = render(<SettingsSectionPage />)

    expect(notFound).not.toHaveBeenCalled()
    expect(container).toBeEmptyDOMElement()
  })

  it.each([
    ["files claims", "renders", true],
    ["does not file claims", "404s", false],
    ["has no answer yet", "renders nothing", undefined],
  ])("Insurance payers for a practice that %s: %s", (_label, outcome, answer) => {
    routeParams.section = "insurance"
    claims.answer = answer

    if (outcome === "404s") {
      expect(() => render(<SettingsSectionPage />)).toThrow("NEXT_NOT_FOUND")
      return
    }
    const { container } = render(<SettingsSectionPage />)
    if (outcome === "renders") {
      expect(screen.getByTestId("insurance-page")).toBeInTheDocument()
    } else {
      expect(container).toBeEmptyDOMElement()
    }
    expect(notFound).not.toHaveBeenCalled()
  })

  it("404s a claims-only item for a practice that answered self-pay only", () => {
    routeParams.section = "insurance"
    setup.prefs = { billing_setup_state: ["self_pay"] }

    expect(() => render(<SettingsSectionPage />)).toThrow("NEXT_NOT_FOUND")
  })

  it("renders a claims-only item for a self-pay-only practice that asked for credentialing", () => {
    routeParams.section = "credentialing"
    setup.prefs = { billing_setup_state: ["self_pay"], billing_setup_wants_credentialing: true }

    render(<SettingsSectionPage />)

    expect(screen.getByTestId("credentialing-page")).toBeInTheDocument()
    expect(notFound).not.toHaveBeenCalled()
  })

  it("renders nothing for a claims-only item while preferences load", () => {
    routeParams.section = "insurance"
    setup.prefs = undefined

    const { container } = render(<SettingsSectionPage />)

    expect(notFound).not.toHaveBeenCalled()
    expect(container).toBeEmptyDOMElement()
  })

  it("sends a section that moved on to its new address, query and all", () => {
    routeParams.section = "compliance"
    search.current = new URLSearchParams("item=abc")

    expect(() => render(<SettingsSectionPage />)).toThrow(
      "NEXT_REDIRECT /dashboard/settings/tasks?item=abc",
    )
    expect(redirect).toHaveBeenCalled()
    expect(notFound).not.toHaveBeenCalled()
  })
})
