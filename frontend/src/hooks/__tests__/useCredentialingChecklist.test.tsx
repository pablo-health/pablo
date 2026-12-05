// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { describe, it, expect, vi, beforeEach } from "vitest"
import { renderHook, waitFor } from "@testing-library/react"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { useChecklist } from "../useCredentialingChecklist"
import * as credentialingApi from "@/lib/api/credentialing"
import type { ChecklistSurface } from "@/types/credentialing"

vi.mock("@/lib/api/credentialing")
vi.mock("@/lib/auth-context", () => ({
  useAuth: () => ({ loading: false }),
}))

function createWrapper() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  const Wrapper = ({ children }: { children: React.ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  )
  Wrapper.displayName = "TestQueryClientWrapper"
  return Wrapper
}

describe("useChecklist", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(credentialingApi.getChecklist).mockResolvedValue(
      {} as ChecklistSurface,
    )
  })

  it("asks for nothing when disabled", async () => {
    const { result } = renderHook(
      () => useChecklist(undefined, undefined, { enabled: false }),
      { wrapper: createWrapper() },
    )

    // Let a would-be fetch settle before asserting it never happened.
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(result.current.fetchStatus).toBe("idle")
    expect(credentialingApi.getChecklist).not.toHaveBeenCalled()
  })

  it("fetches by default, as the wizard calls it", async () => {
    const branch = { supervised: true }
    const { result } = renderHook(() => useChecklist(branch), {
      wrapper: createWrapper(),
    })

    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(credentialingApi.getChecklist).toHaveBeenCalledWith(branch, undefined)
  })
})
