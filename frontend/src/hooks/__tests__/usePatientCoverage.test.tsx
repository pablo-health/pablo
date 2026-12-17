// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The chart asks for a client's coverage only when the client's own read does
 * not say "no plan on file". Real QueryClient, mocked API modules.
 */

import { beforeEach, describe, expect, it, vi } from "vitest"
import { act, renderHook, waitFor } from "@testing-library/react"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"

import { useCreateCoverage, usePatientCoverage } from "../useCoverage"
import * as coverageApi from "@/lib/api/coverage"
import * as patientsApi from "@/lib/api/patients"
import type { CoverageResponse } from "@/types/coverage"
import { createMockPatient } from "@/test/factories"

vi.mock("@/lib/api/coverage")
vi.mock("@/lib/api/patients")

const PLAN = { id: "cov-1", payer: { name: "Aetna" } } as unknown as CoverageResponse

function wrapper() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  function Wrapper({ children }: { children: React.ReactNode }) {
    return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  }
  return Wrapper
}

function clientWith(has_active_coverage: boolean | null | undefined) {
  return createMockPatient({ id: "patient-1", has_active_coverage })
}

describe("usePatientCoverage", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(coverageApi.fetchCoverage).mockResolvedValue(PLAN)
  })

  it("makes no coverage request for a client with no plan on file", async () => {
    vi.mocked(patientsApi.getPatient).mockResolvedValue(clientWith(false))

    const { result } = renderHook(() => usePatientCoverage("patient-1"), { wrapper: wrapper() })

    await waitFor(() => expect(result.current.isLoading).toBe(false))
    expect(result.current.data).toBeNull()
    expect(patientsApi.getPatient).toHaveBeenCalledWith("patient-1", undefined)
    expect(coverageApi.fetchCoverage).not.toHaveBeenCalled()
  })

  it("is loading, and asks nothing, until the client's read is in", () => {
    vi.mocked(patientsApi.getPatient).mockReturnValue(new Promise(() => {}))

    const { result } = renderHook(() => usePatientCoverage("patient-1"), { wrapper: wrapper() })

    expect(result.current.isLoading).toBe(true)
    expect(coverageApi.fetchCoverage).not.toHaveBeenCalled()
  })

  it.each([
    ["has a plan", true],
    ["is from a server that does not say", null],
    ["leaves the field out", undefined],
  ])("fetches the plan when the client's read %s", async (_label, flag) => {
    vi.mocked(patientsApi.getPatient).mockResolvedValue(clientWith(flag))

    const { result } = renderHook(() => usePatientCoverage("patient-1"), { wrapper: wrapper() })

    await waitFor(() => expect(result.current.data).toEqual(PLAN))
    expect(coverageApi.fetchCoverage).toHaveBeenCalledWith("patient-1", undefined)
  })

  it("shows a plan added on the chart without a reload", async () => {
    vi.mocked(patientsApi.getPatient).mockResolvedValue(clientWith(false))
    vi.mocked(coverageApi.createCoverage).mockResolvedValue(PLAN)

    const { result } = renderHook(
      () => ({ coverage: usePatientCoverage("patient-1"), create: useCreateCoverage() }),
      { wrapper: wrapper() },
    )
    await waitFor(() => expect(result.current.coverage.isLoading).toBe(false))
    expect(result.current.coverage.data).toBeNull()

    vi.mocked(patientsApi.getPatient).mockResolvedValue(clientWith(true))
    await act(() =>
      result.current.create.mutateAsync({
        patientId: "patient-1",
        data: {} as Parameters<typeof coverageApi.createCoverage>[1],
      }),
    )

    await waitFor(() => expect(result.current.coverage.data).toEqual(PLAN))
    expect(patientsApi.getPatient).toHaveBeenCalledTimes(2)
  })
})
