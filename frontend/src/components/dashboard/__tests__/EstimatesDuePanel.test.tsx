// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { beforeEach, describe, expect, it, vi } from "vitest"
import { act, render, renderHook, screen, waitFor } from "@testing-library/react"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import type { ReactNode } from "react"

import { EstimatesDuePanel } from "../EstimatesDuePanel"
import { useIssueEstimate } from "@/hooks/useGoodFaithEstimates"
import * as estimatesApi from "@/lib/api/goodFaithEstimates"
import type { GoodFaithEstimate } from "@/types/goodFaithEstimates"

vi.mock("@/lib/auth-context", () => ({
  useAuth: () => ({ user: null, loading: false, getIdToken: async () => null }),
}))
vi.mock("@/lib/api/goodFaithEstimates")
vi.mock("@/lib/saveFile", () => ({ saveFile: vi.fn() }))

function draft(fields: Partial<GoodFaithEstimate>): GoodFaithEstimate {
  return {
    id: "d1",
    patient_id: "p1",
    status: "draft",
    trigger: "scheduled",
    delivered_via: null,
    due_by: "2026-12-04",
    overdue: false,
    period_start: "2026-12-08",
    period_end: "2027-12-07",
    line_items: [],
    diagnosis_codes: [],
    total_cents: null,
    issued_at: null,
    supersedes_id: null,
    created_at: "2026-12-01T15:00:00Z",
    reissue_reason: null,
    acknowledged_at: null,
    billed_cents: null,
    over_by_300: false,
    patient_name: "Avery Lane",
    ...fields,
  }
}

let drafts: GoodFaithEstimate[] = []
let client: QueryClient

beforeEach(() => {
  vi.clearAllMocks()
  // The app's default: without the invalidation a reread would wait out a minute.
  client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 60_000 } } })
  vi.mocked(estimatesApi.listDraftEstimates).mockImplementation(async () => ({ data: [...drafts] }))
})

function wrapper({ children }: { children: ReactNode }) {
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>
}

describe("EstimatesDuePanel", () => {
  it("renders nothing when no estimate is waiting", async () => {
    drafts = []
    const { container } = render(<EstimatesDuePanel />, { wrapper })
    await waitFor(() => expect(estimatesApi.listDraftEstimates).toHaveBeenCalled())
    await act(async () => {})
    expect(container).toBeEmptyDOMElement()
  })

  it("counts the drafts, flags the overdue ones and links each to its client's Estimate part", async () => {
    drafts = [
      draft({ id: "d1", patient_id: "p1", due_by: "2026-12-02", overdue: true }),
      draft({ id: "d2", patient_id: "p2", patient_name: "Jo Okafor", due_by: "2026-12-09" }),
    ]
    render(<EstimatesDuePanel />, { wrapper })

    expect(await screen.findByRole("heading", { name: "Estimates to issue" })).toBeInTheDocument()
    expect(screen.getByTestId("estimates-due-count")).toHaveTextContent("2 · 1 overdue")
    const late = screen.getByRole("link", { name: /Avery Lane/ })
    expect(late).toHaveAttribute("href", "/dashboard/patients/p1?tab=estimate")
    expect(late).toHaveTextContent("Overdue, was due Dec 2")
    const next = screen.getByRole("link", { name: /Jo Okafor/ })
    expect(next).toHaveAttribute("href", "/dashboard/patients/p2?tab=estimate")
    expect(next).toHaveTextContent("Due Dec 9")
    expect(next).not.toHaveTextContent("Overdue")
  })

  it("shows no overdue count when none is late", async () => {
    drafts = [draft({})]
    render(<EstimatesDuePanel />, { wrapper })
    expect(await screen.findByTestId("estimates-due-count")).toHaveTextContent(/^1$/)
  })

  it("names an unnamed client generically", async () => {
    drafts = [draft({ patient_name: null })]
    render(<EstimatesDuePanel />, { wrapper })
    expect(await screen.findByRole("link", { name: /Unnamed client/ })).toBeInTheDocument()
  })

  it("leaves once the last draft is issued", async () => {
    drafts = [draft({})]
    vi.mocked(estimatesApi.issueEstimate).mockImplementation(async () => {
      drafts = []
      return { blob: new Blob(["%PDF"]), filename: "estimate.pdf" }
    })
    vi.mocked(estimatesApi.getEstimate).mockResolvedValue(draft({ status: "issued" }))
    const { container } = render(<EstimatesDuePanel />, { wrapper })
    await screen.findByRole("heading", { name: "Estimates to issue" })

    const issue = renderHook(() => useIssueEstimate(), { wrapper })
    await act(() => issue.result.current.mutateAsync({ patientId: "p1", estimateId: "d1" }))

    await waitFor(() => expect(container).toBeEmptyDOMElement())
  })
})
