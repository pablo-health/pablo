// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Tests for the Notes to sign page
 */

import { describe, it, expect, vi } from "vitest"
import { render, screen } from "@testing-library/react"

import NotesToSignPage from "../page"
import type { SessionResponse } from "@/types/sessions"

// Capture the props the page hands to SessionsTable so we can assert on the
// review-status filter without standing up the real data layer.
let capturedFilter: ((s: SessionResponse) => boolean) | undefined

vi.mock("@/components/sessions/SessionsTable", () => ({
  SessionsTable: ({ filter }: { filter?: (s: SessionResponse) => boolean }) => {
    capturedFilter = filter
    return <div data-testid="sessions-table">Sessions Table Component</div>
  },
}))

function sessionWithStatus(status: SessionResponse["status"]): SessionResponse {
  return { status } as SessionResponse
}

describe("NotesToSignPage", () => {
  describe("Page Structure", () => {
    it("renders the Notes to sign heading", () => {
      render(<NotesToSignPage />)

      const heading = screen.getByRole("heading", { name: "Notes to sign" })
      expect(heading).toBeInTheDocument()
      expect(heading.tagName).toBe("H1")
    })

    it("describes the worklist purpose", () => {
      render(<NotesToSignPage />)

      expect(
        screen.getByText("Notes waiting for your signature."),
      ).toBeInTheDocument()
    })

    it("renders SessionsTable", () => {
      render(<NotesToSignPage />)

      expect(screen.getByTestId("sessions-table")).toBeInTheDocument()
    })
  })

  describe("Review filter", () => {
    it("keeps sessions that still need attention", () => {
      render(<NotesToSignPage />)

      expect(capturedFilter).toBeDefined()
      expect(capturedFilter!(sessionWithStatus("pending_review"))).toBe(true)
      expect(capturedFilter!(sessionWithStatus("processing"))).toBe(true)
      expect(capturedFilter!(sessionWithStatus("queued"))).toBe(true)
      expect(capturedFilter!(sessionWithStatus("failed"))).toBe(true)
    })

    it("excludes terminal and not-yet-recorded sessions", () => {
      render(<NotesToSignPage />)

      expect(capturedFilter!(sessionWithStatus("finalized"))).toBe(false)
      expect(capturedFilter!(sessionWithStatus("cancelled"))).toBe(false)
      expect(capturedFilter!(sessionWithStatus("scheduled"))).toBe(false)
    })

    it("excludes a note that is never signed, such as a meeting summary", () => {
      render(<NotesToSignPage />)

      const meeting = {
        status: "pending_review",
        note: { requires_signature: false },
      } as SessionResponse
      const soap = {
        status: "pending_review",
        note: { requires_signature: true },
      } as SessionResponse
      expect(capturedFilter!(meeting)).toBe(false)
      expect(capturedFilter!(soap)).toBe(true)
    })
  })
})
