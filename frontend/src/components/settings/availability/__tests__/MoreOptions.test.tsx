// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { describe, it, expect, vi } from "vitest"
import { render, screen } from "@testing-library/react"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import type { AvailabilityRule } from "@/types/availability"
import { MoreOptions } from "../MoreOptions"

const weeklyCap: AvailabilityRule = {
  id: "weekly",
  user_id: "u",
  rule_type: "max_per_week",
  enforcement: "hard",
  params: { max: 20 },
  created_at: null,
  updated_at: null,
}

vi.mock("@/hooks/useAvailability", () => ({
  useAvailabilityRules: () => ({ data: { data: [weeklyCap], total: 1 }, isLoading: false, error: null }),
  useCreateAvailabilityRule: () => ({ mutate: vi.fn(), isPending: false }),
  useUpdateAvailabilityRule: () => ({ mutate: vi.fn(), isPending: false }),
  useDeleteAvailabilityRule: () => ({ mutate: vi.fn(), isPending: false }),
}))

describe("MoreOptions", () => {
  it("names its cards in the page's words: limits and breaks", () => {
    const client = new QueryClient()
    render(
      <QueryClientProvider client={client}>
        <MoreOptions />
      </QueryClientProvider>,
    )

    expect(screen.getByText("Limits & breaks")).toBeInTheDocument()
    expect(screen.getByText("Weekly limits and breaks before sessions.")).toBeInTheDocument()
    expect(screen.queryByText(/buffer/i)).toBeNull()
  })
})
