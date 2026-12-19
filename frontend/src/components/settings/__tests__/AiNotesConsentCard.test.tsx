// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Settings > Sessions & recording: whether the practice asks clients about
 * AI-assisted notes, and whether it also takes a spoken answer. The owner
 * turns each on and off; anyone else sees them and cannot change them.
 */

import { beforeEach, describe, expect, it, vi } from "vitest"
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"

import { AiNotesConsentCard } from "../AiNotesConsentCard"
import type { AiNotesConsentSetting } from "@/types/aiConsent"

const mockSetting = vi.fn()
const mockMutate = vi.fn()

vi.mock("@/hooks/useAiConsent", () => ({
  useAiNotesConsentSetting: () => mockSetting(),
  useUpdateAiNotesConsentSetting: () => ({ mutate: mockMutate, isPending: false, isError: false }),
}))

function given(setting: Omit<AiNotesConsentSetting, "accept_verbal_ai_notes_consent"> & { accept_verbal_ai_notes_consent?: boolean }) {
  mockSetting.mockReturnValue({ data: { accept_verbal_ai_notes_consent: false, ...setting } })
}

const LABEL = "Ask clients to agree to AI-assisted notes"
const VERBAL = "I also take verbal consent at the start of a session"

describe("AiNotesConsentCard", () => {
  beforeEach(() => vi.clearAllMocks())

  it("shows the setting on, and the owner turns it off", async () => {
    given({ ask_clients_about_ai_notes: true, audio_retention_days: 365, can_change: true })

    render(<AiNotesConsentCard />)
    const toggle = screen.getByRole("switch", { name: LABEL })
    expect(toggle).toHaveAttribute("aria-checked", "true")

    await userEvent.click(toggle)
    expect(mockMutate).toHaveBeenCalledWith({ ask_clients_about_ai_notes: false }, expect.anything())
  })

  it("the owner turns it back on", async () => {
    given({ ask_clients_about_ai_notes: false, audio_retention_days: 365, can_change: true })

    render(<AiNotesConsentCard />)
    const toggle = screen.getByRole("switch", { name: LABEL })
    expect(toggle).toHaveAttribute("aria-checked", "false")

    await userEvent.click(toggle)
    expect(mockMutate).toHaveBeenCalledWith({ ask_clients_about_ai_notes: true }, expect.anything())
  })

  it("someone other than the owner cannot change it", () => {
    given({ ask_clients_about_ai_notes: true, audio_retention_days: 365, can_change: false })

    render(<AiNotesConsentCard />)

    expect(screen.getByRole("switch", { name: LABEL })).toBeDisabled()
    expect(screen.getByRole("switch", { name: VERBAL })).toBeDisabled()
    expect(screen.getAllByText("Only the practice owner can change this.")).toHaveLength(2)
  })

  it("verbal consent is off by default, and the owner turns it on", async () => {
    given({ ask_clients_about_ai_notes: true, audio_retention_days: 365, can_change: true })

    render(<AiNotesConsentCard />)
    const toggle = screen.getByRole("switch", { name: VERBAL })
    expect(toggle).toHaveAttribute("aria-checked", "false")

    await userEvent.click(toggle)
    expect(mockMutate).toHaveBeenCalledWith({ accept_verbal_ai_notes_consent: true }, expect.anything())
  })

  it("the owner turns verbal consent off", async () => {
    given({
      ask_clients_about_ai_notes: true,
      accept_verbal_ai_notes_consent: true,
      audio_retention_days: 365,
      can_change: true,
    })

    render(<AiNotesConsentCard />)
    await userEvent.click(screen.getByRole("switch", { name: VERBAL }))

    expect(mockMutate).toHaveBeenCalledWith({ accept_verbal_ai_notes_consent: false }, expect.anything())
  })

  it("verbal consent is hidden while the practice does not ask", () => {
    given({ ask_clients_about_ai_notes: false, audio_retention_days: 365, can_change: true })

    render(<AiNotesConsentCard />)

    expect(screen.queryByRole("switch", { name: VERBAL })).not.toBeInTheDocument()
  })
})
