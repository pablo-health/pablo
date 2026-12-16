// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Settings > Profile: the people term. Choosing it also picks "sessions" or
 * "appointments", and both selects say so.
 */

import { describe, expect, it, vi } from "vitest"
import { render, screen } from "@testing-library/react"

import { PeopleTermSettings } from "../PeopleTermSettings"

const mockState = vi.fn()
const mutation = { mutate: vi.fn(), isPending: false, isError: false }

vi.mock("@/hooks/usePeopleTerm", () => ({
  usePeopleTermState: () => mockState(),
  useSetPeopleTerm: () => mutation,
  useSetPracticePeopleTerm: () => mutation,
}))

const VISIT_LINE = /also names a visit: sessions with clients, appointments with patients/

describe("PeopleTermSettings", () => {
  it("tells a clinician the choice also names a visit", () => {
    mockState.mockReturnValue({
      data: { people_term: "clients", practice_default: null, can_set_practice_default: false },
    })
    render(<PeopleTermSettings />)
    expect(screen.getAllByText(VISIT_LINE)).toHaveLength(1)
  })

  it("tells the owner the practice default does too", () => {
    mockState.mockReturnValue({
      data: { people_term: "patients", practice_default: "patients", can_set_practice_default: true },
    })
    render(<PeopleTermSettings />)
    expect(screen.getAllByText(VISIT_LINE)).toHaveLength(2)
  })
})
