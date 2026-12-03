// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Billing setup: the checklist every therapist answers, and the promise that
 * leaving mid-way costs her nothing.
 *
 * The bug classes here are about her ANSWER being lost or misread:
 *
 * - A tick that is accepted on screen and silently not saved, so she answers,
 *   moves on, and meets the checklist again next time.
 * - "Not seeing clients yet" reading back as "has not answered". It is a real
 *   answer, and the only reason the stored shape is a list that can be empty
 *   rather than a nullable route.
 * - A clinician who answered the superseded single-select question being sent
 *   back to an empty checklist, having already told us.
 */

import { fireEvent, render, screen, waitFor } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import type { UserPreferences } from "@/lib/api/users"
import { GetPaidWizard } from "../GetPaidWizard"

const usePreferences = vi.hoisted(() => vi.fn())
const updatePreferences = vi.hoisted(() =>
  vi.fn((next: unknown) => Promise.resolve(next)),
)

// The deployment offers credentialing unless a test says otherwise.
const useFeature = vi.hoisted(() => vi.fn((_name: string | undefined) => true))
vi.mock("@/lib/featureGates", () => ({ useFeature: (name: string | undefined) => useFeature(name) }))

// The practice files claims here unless a test says otherwise.
const claims = vi.hoisted(() => ({ answer: true as boolean | undefined }))
vi.mock("@/components/billing/billingSlots.extensions", () => ({
  useFilesClaims: () => claims.answer,
}))

vi.mock("@/hooks/usePreferences", () => ({
  usePreferences: (...args: unknown[]) => usePreferences(...args),
  useUpdatePreferences: () => ({ mutateAsync: updatePreferences, isPending: false }),
}))

// Several steps mount components that fetch their own data: the settings cards
// for the billing profile and appointment types, and — now that it leads every
// route — the NPI lookup. These tests are about answering and resuming, so
// those stand in as markers; what they render is their own tests' business.
vi.mock("@/components/credentialing/NpiLookupStep", () => ({
  NpiLookupStep: () => <div>npi lookup step</div>,
}))

vi.mock("../SetupSteps", () => ({
  PracticeIdentityStep: () => <div>practice identity step</div>,
  BillingContactStep: () => <div>billing contact step</div>,
  RatesStep: () => <div>rates step</div>,
  PayersStep: () => <h2>Payers</h2>,
  CredentialingRecordStep: () => <div>credentialing record step</div>,
}))

function prefs(overrides: Partial<UserPreferences> = {}): UserPreferences {
  return {
    default_session_type: "individual",
    default_duration_minutes: 50,
    auto_transcribe: true,
    quality_preset: "balanced",
    therapist_display_name: null,
    calendar_default_view: "timeGridWeek",
    timezone: "America/New_York",
    theme: "warm-paper",
    calendar_density: "balanced",
    ...overrides,
  } as UserPreferences
}

const PLATFORM = /a service like Headway, Alma, or Rula/
const SELF_PAY = /Clients pay me directly/

beforeEach(() => {
  vi.clearAllMocks()
  useFeature.mockImplementation(() => true)
  claims.answer = true
  usePreferences.mockReturnValue({ data: prefs() })
})

describe("the checklist", () => {
  it("asks how she is paid today, not what she wants", () => {
    // Situational, not aspirational: a question about wishes invites an answer
    // about the next six months and routes her on it.
    render(<GetPaidWizard />)

    expect(screen.getByText("How do clients pay you today?")).toBeInTheDocument()
    expect(screen.queryByText(/wish|would you like/i)).not.toBeInTheDocument()
  })

  it("lets several answers be true at once", () => {
    // The whole reason for the redesign: a therapist on Headway who also sees
    // clients privately could not describe herself with a single choice.
    render(<GetPaidWizard />)

    fireEvent.click(screen.getByLabelText(PLATFORM))
    fireEvent.click(screen.getByLabelText(SELF_PAY))

    expect(screen.getByLabelText(PLATFORM)).toBeChecked()
    expect(screen.getByLabelText(SELF_PAY)).toBeChecked()
  })

  it("names the platforms, because nobody says 'I'm on a platform'", () => {
    render(<GetPaidWizard />)

    expect(screen.getByLabelText(PLATFORM)).toBeInTheDocument()
  })

  it("will not continue on no answer at all", () => {
    render(<GetPaidWizard />)

    expect(screen.getByRole("button", { name: "Continue" })).toBeDisabled()
    expect(screen.getByText(/Choose at least one option/)).toBeInTheDocument()
  })

  it("saves nothing until she continues", () => {
    // Ticking is not answering. This is the screen she is most likely to
    // change her mind on mid-thought, and a box tried and untried again should
    // leave no trace.
    render(<GetPaidWizard />)

    fireEvent.click(screen.getByLabelText(PLATFORM))

    expect(updatePreferences).not.toHaveBeenCalled()
  })

  it("saves what she ticked when she continues", () => {
    render(<GetPaidWizard />)

    fireEvent.click(screen.getByLabelText(PLATFORM))
    fireEvent.click(screen.getByLabelText(SELF_PAY))
    fireEvent.click(screen.getByRole("button", { name: "Continue" }))

    // Exactly the answer and the step: a copy of everything else she has
    // saved would put back any key another screen changed since it loaded.
    expect(updatePreferences).toHaveBeenCalledWith({
      billing_setup_state: ["platform", "self_pay"],
      billing_setup_step: "plan",
    })
  })
})

describe("not seeing clients yet", () => {
  it("is saved as an answer, not as silence", () => {
    // The empty list IS the answer. If this saved null she would be asked
    // again next time, having already told us.
    render(<GetPaidWizard />)

    fireEvent.click(screen.getByRole("button", { name: /not seeing clients yet/i }))

    expect(updatePreferences).toHaveBeenCalledWith({
      billing_setup_state: [],
      billing_setup_step: "plan",
    })
  })

  it("moves her on rather than leaving her on the question", () => {
    render(<GetPaidWizard />)

    fireEvent.click(screen.getByRole("button", { name: /not seeing clients yet/i }))

    expect(screen.getByText("What Pablo will help you set up")).toBeInTheDocument()
  })
})

describe("the plan screen", () => {
  it("is where the credentialing ask lives, unticked", () => {
    usePreferences.mockReturnValue({
      data: prefs({ billing_setup_state: ["platform"], billing_setup_step: "plan" }),
    })
    render(<GetPaidWizard />)

    expect(screen.getByTestId("wants-credentialing")).not.toBeChecked()
  })

  it("saves the ask as its own fact", () => {
    usePreferences.mockReturnValue({
      data: prefs({ billing_setup_state: ["platform"], billing_setup_step: "plan" }),
    })
    render(<GetPaidWizard />)

    fireEvent.click(screen.getByTestId("wants-credentialing"))

    expect(updatePreferences).toHaveBeenCalledWith(
      expect.objectContaining({ billing_setup_wants_credentialing: true }),
    )
  })

  it("adds the screens an application needs, and only then", () => {
    // Ticking it ADDS steps. It must not enable anything by itself.
    usePreferences.mockReturnValue({
      data: prefs({
        billing_setup_state: ["platform"],
        billing_setup_wants_credentialing: true,
        billing_setup_step: "record",
      }),
    })
    render(<GetPaidWizard />)

    expect(screen.getByText("credentialing record step")).toBeInTheDocument()
  })
})

describe("a deployment that does not offer credentialing", () => {
  // A self-hosted install has nobody to prepare applications, so the wizard
  // neither asks nor promises.
  beforeEach(() => {
    useFeature.mockImplementation((name) => name !== "credentialing")
  })

  it("does not ask on the plan screen", () => {
    usePreferences.mockReturnValue({
      data: prefs({ billing_setup_state: ["platform"], billing_setup_step: "plan" }),
    })
    render(<GetPaidWizard />)

    expect(screen.queryByTestId("wants-credentialing")).not.toBeInTheDocument()
  })

  it("adds no application screens for a choice saved while it was offered", () => {
    usePreferences.mockReturnValue({
      data: prefs({
        billing_setup_state: ["platform"],
        billing_setup_wants_credentialing: true,
        billing_setup_step: "record",
      }),
    })
    render(<GetPaidWizard />)

    expect(screen.queryByText("credentialing record step")).not.toBeInTheDocument()
  })
})

describe.each([
  ["does not file claims here", false],
  ["has no claims answer yet", undefined],
])("a practice that %s", (_label, answer) => {
  beforeEach(() => {
    claims.answer = answer
  })

  it("is not asked whether it bills insurance itself", () => {
    render(<GetPaidWizard />)

    expect(screen.getByText(SELF_PAY)).toBeInTheDocument()
    expect(screen.queryByText("I bill insurance myself")).not.toBeInTheDocument()
  })

  it("is not offered credentialing on the plan screen", () => {
    usePreferences.mockReturnValue({
      data: prefs({ billing_setup_state: ["self_pay"], billing_setup_step: "plan" }),
    })
    render(<GetPaidWizard />)

    expect(screen.queryByTestId("wants-credentialing")).not.toBeInTheDocument()
  })

  it("does not plan claims from an earlier answer", () => {
    usePreferences.mockReturnValue({
      data: prefs({
        billing_setup_state: ["self_pay", "own_insurance"],
        billing_setup_step: "plan",
      }),
    })
    render(<GetPaidWizard />)

    expect(
      screen.queryByText("Claims for contracts you already have in your own name"),
    ).not.toBeInTheDocument()
  })

  // Hidden is not deleted: a pending read must not erase an answer the
  // practice will need once it turns out to file claims.
  it("keeps an earlier answer it does not show when she continues", () => {
    usePreferences.mockReturnValue({
      data: prefs({ billing_setup_state: ["self_pay", "own_insurance"] }),
    })
    render(<GetPaidWizard />)

    fireEvent.click(screen.getByRole("button", { name: "Continue" }))

    expect(updatePreferences).toHaveBeenCalledWith(
      expect.objectContaining({ billing_setup_state: ["self_pay", "own_insurance"] }),
    )
  })
})

describe("a practice that files claims here", () => {
  it("is asked whether it bills insurance itself", () => {
    render(<GetPaidWizard />)

    expect(screen.getByText("I bill insurance myself")).toBeInTheDocument()
  })

  // Settings hides the insurance pages from a self-pay-only answer; the way
  // back is changing that answer here, so the option must stay.
  it("is still offered billing insurance itself after answering self-pay only", () => {
    usePreferences.mockReturnValue({ data: prefs({ billing_setup_state: ["self_pay"] }) })
    render(<GetPaidWizard />)

    expect(screen.getByText("I bill insurance myself")).toBeInTheDocument()
  })

  it("plans claims from its answer", () => {
    usePreferences.mockReturnValue({
      data: prefs({
        billing_setup_state: ["self_pay", "own_insurance"],
        billing_setup_step: "plan",
      }),
    })
    render(<GetPaidWizard />)

    expect(
      screen.getByText("Claims for contracts you already have in your own name"),
    ).toBeInTheDocument()
  })
})

describe("the platform clinician taking cash, end to end", () => {
  it("walks the spine and is never asked about payers", () => {
    // The case the redesign exists for. Her platform handles the insurance
    // side, so being on one adds nothing — the tick buys restraint.
    usePreferences.mockReturnValue({
      data: prefs({ billing_setup_state: ["self_pay", "platform"] }),
    })
    render(<GetPaidWizard />)

    expect(screen.queryByRole("heading", { name: "Payers" })).not.toBeInTheDocument()
  })

  it("resumes on the step she left, not at the checklist", () => {
    usePreferences.mockReturnValue({
      data: prefs({
        billing_setup_state: ["self_pay", "platform"],
        billing_setup_step: "rates",
      }),
    })
    render(<GetPaidWizard />)

    expect(screen.getByText("rates step")).toBeInTheDocument()
  })
})

describe("a clinician who answered the superseded question", () => {
  it("resumes from it rather than meeting an empty checklist", () => {
    // Her old answer is read forward by the model. She has already told us
    // she is on a platform and wants her own contracts; asking again would be
    // the product forgetting.
    usePreferences.mockReturnValue({
      data: prefs({
        billing_setup_state: ["platform"],
        billing_setup_wants_credentialing: true,
        billing_setup_step: "record",
      }),
    })
    render(<GetPaidWizard />)

    expect(screen.getByText("credentialing record step")).toBeInTheDocument()
  })
})

describe("leaving mid-way", () => {
  it("marks setup settled so the page stops opening on it", async () => {
    // A first-visit surface she cannot leave is a trap, not a wizard.
    // Leaving now commits the step first, so settling lands a tick later.
    const onSettled = vi.fn()
    render(<GetPaidWizard onSettled={onSettled} />)

    fireEvent.click(screen.getByRole("button", { name: /finish later/i }))

    await waitFor(() =>
      expect(updatePreferences).toHaveBeenCalledWith(
        expect.objectContaining({ billing_setup_complete: true }),
      ),
    )
    expect(onSettled).toHaveBeenCalled()
  })

  it("stays inert until her saved answers are in hand", () => {
    // `remember` cannot write without them, so a click landing first would be
    // accepted on screen and silently not saved.
    usePreferences.mockReturnValue({ data: undefined })
    render(<GetPaidWizard />)

    expect(screen.getByTestId("wizard-loading")).toBeInTheDocument()
  })
})
