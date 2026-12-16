// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { describe, expect, it, vi } from "vitest"
import { render, screen } from "@testing-library/react"
import { PeopleTermProvider, usePeopleTerm, useSessionWords } from "../usePeopleTerm"

let stored: string | undefined
vi.mock("../useAuthQuery", () => ({
  useAuthQuery: () => ({ data: stored ? { people_term: stored } : undefined }),
  useAuthMutation: vi.fn(),
}))

function Words() {
  const people = usePeopleTerm()
  const visit = useSessionWords()
  return <p>{`${people.Many} have ${visit.many}; book ${visit.aOne}`}</p>
}

describe("useSessionWords", () => {
  it("follows the people term, so one setting changes both words", () => {
    stored = undefined
    const { rerender } = render(
      <PeopleTermProvider initialTerm="patients">
        <Words />
      </PeopleTermProvider>,
    )
    expect(screen.getByText("Patients have appointments; book an appointment")).toBeTruthy()

    stored = "clients"
    rerender(
      <PeopleTermProvider initialTerm="patients">
        <Words />
      </PeopleTermProvider>,
    )
    expect(screen.getByText("Clients have sessions; book a session")).toBeTruthy()
  })

  it("says session outside a provider", () => {
    render(<Words />)
    expect(screen.getByText("Clients have sessions; book a session")).toBeTruthy()
  })
})
