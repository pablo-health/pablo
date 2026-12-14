// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * ArchivedPatients: the listing, paging, the empty state, and
 * Reactivate -> API -> toast.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest"
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { ARCHIVED_PAGE_SIZE, ArchivedPatients } from "../ArchivedPatients"
import * as patientsApi from "@/lib/api/patients"
import { ToastProvider } from "@/components/ui/Toast"
import { createMockPatient } from "@/test/factories"

vi.mock("@/lib/api/patients")

const createWrapper = () => {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  })

  const Wrapper = ({ children }: { children: React.ReactNode }) => (
    <QueryClientProvider client={queryClient}>
      <ToastProvider>{children}</ToastProvider>
    </QueryClientProvider>
  )
  Wrapper.displayName = "ArchivedWrapper"
  return { Wrapper, queryClient }
}

/** An archived patient whose `deleted_at` is `daysAgo` days before now. */
function buildSoftDeleted(
  overrides: { id?: string; first_name?: string; last_name?: string; daysAgo?: number } = {}
) {
  const daysAgo = overrides.daysAgo ?? 5
  const deletedAt = new Date(Date.now() - daysAgo * 24 * 60 * 60 * 1000)
  return createMockPatient({
    id: overrides.id ?? "patient-deleted-1",
    first_name: overrides.first_name ?? "Jane",
    last_name: overrides.last_name ?? "Doe",
    deleted_at: deletedAt.toISOString(),
  })
}

describe("ArchivedPatients", () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it("lists a client archived long ago, with no countdown", async () => {
    const { Wrapper } = createWrapper()
    vi.mocked(patientsApi.listPatients).mockResolvedValue({
      data: [
        buildSoftDeleted({ id: "p1", first_name: "Jane", last_name: "Doe", daysAgo: 90 }),
      ],
      total: 1,
      page: 1,
      page_size: 1,
    })

    render(<ArchivedPatients />, { wrapper: Wrapper })

    await waitFor(() => {
      expect(screen.getByText("Jane Doe")).toBeInTheDocument()
    })
    expect(screen.queryByText(/remaining/i)).not.toBeInTheDocument()
    expect(screen.getByRole("button", { name: /reactivate client jane doe/i })).toBeInTheDocument()
  })

  it("asks for the archived listing a page at a time", async () => {
    const { Wrapper } = createWrapper()
    vi.mocked(patientsApi.listPatients).mockResolvedValue({
      data: [],
      total: 0,
      page: 1,
      page_size: 0,
    })

    render(<ArchivedPatients />, { wrapper: Wrapper })

    await waitFor(() => {
      expect(patientsApi.listPatients).toHaveBeenCalledWith(
        { include_deleted: "recent", page: 1, page_size: ARCHIVED_PAGE_SIZE },
        undefined,
      )
    })
  })

  it("shows an empty-state message when no client is archived", async () => {
    const { Wrapper } = createWrapper()
    vi.mocked(patientsApi.listPatients).mockResolvedValue({
      data: [],
      total: 0,
      page: 1,
      page_size: 0,
    })

    render(<ArchivedPatients />, { wrapper: Wrapper })

    await waitFor(() => {
      expect(
        screen.getByText(
          "No archived clients. Archived charts are kept, and you can reactivate one at any time.",
        ),
      ).toBeInTheDocument()
    })
  })

  it("pages through more archived clients than fit on one page", async () => {
    const user = userEvent.setup()
    const { Wrapper } = createWrapper()
    vi.mocked(patientsApi.listPatients).mockImplementation(async (params) => ({
      data: [
        buildSoftDeleted({
          id: `p${params?.page}`,
          first_name: "Page",
          last_name: String(params?.page),
        }),
      ],
      total: ARCHIVED_PAGE_SIZE + 1,
      page: params?.page ?? 1,
      page_size: ARCHIVED_PAGE_SIZE,
    }))

    render(<ArchivedPatients />, { wrapper: Wrapper })

    await waitFor(() => {
      expect(screen.getByText("Page 1 of 2")).toBeInTheDocument()
    })
    expect(screen.getByRole("button", { name: "Previous" })).toBeDisabled()
    await user.click(screen.getByRole("button", { name: "Next" }))

    await waitFor(() => {
      expect(screen.getByText("Page 2")).toBeInTheDocument()
    })
    expect(screen.getByText("Page 2 of 2")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled()
  })

  it("steps back a page when reactivating empties the last one", async () => {
    const user = userEvent.setup()
    const { Wrapper } = createWrapper()
    vi.mocked(patientsApi.listPatients).mockImplementation(async (params) => ({
      data:
        params?.page === 2
          ? [buildSoftDeleted({ id: "last", first_name: "Last", last_name: "One" })]
          : [buildSoftDeleted({ id: "first", first_name: "First", last_name: "One" })],
      total: ARCHIVED_PAGE_SIZE + 1,
      page: params?.page ?? 1,
      page_size: ARCHIVED_PAGE_SIZE,
    }))
    vi.mocked(patientsApi.restorePatient).mockResolvedValue(
      buildSoftDeleted({ id: "last", first_name: "Last", last_name: "One" }),
    )

    render(<ArchivedPatients />, { wrapper: Wrapper })
    await user.click(await screen.findByRole("button", { name: "Next" }))
    await user.click(await screen.findByRole("button", { name: /reactivate client last one/i }))

    await waitFor(() => {
      expect(screen.getByText("First One")).toBeInTheDocument()
    })
  })

  it("reactivates on click and surfaces a success toast", async () => {
    const user = userEvent.setup()
    const { Wrapper } = createWrapper()
    const deleted = buildSoftDeleted({
      id: "p1",
      first_name: "Jane",
      last_name: "Doe",
      daysAgo: 1,
    })
    vi.mocked(patientsApi.listPatients).mockResolvedValue({
      data: [deleted],
      total: 1,
      page: 1,
      page_size: 1,
    })
    vi.mocked(patientsApi.restorePatient).mockResolvedValue({
      ...deleted,
      deleted_at: null,
    })

    render(<ArchivedPatients />, { wrapper: Wrapper })

    await waitFor(() => {
      expect(screen.getByText("Jane Doe")).toBeInTheDocument()
    })

    const restoreButton = screen.getByRole("button", {
      name: /reactivate client jane doe/i,
    })
    await user.click(restoreButton)

    await waitFor(() => {
      expect(patientsApi.restorePatient).toHaveBeenCalledWith("p1", undefined)
    })
    await waitFor(() => {
      expect(screen.getByText("Reactivated Jane Doe.")).toBeInTheDocument()
    })
  })

  it("shows an error toast when reactivating fails", async () => {
    const user = userEvent.setup()
    const { Wrapper } = createWrapper()
    const deleted = buildSoftDeleted({ id: "p1", first_name: "Jane", last_name: "Doe" })
    vi.mocked(patientsApi.listPatients).mockResolvedValue({
      data: [deleted],
      total: 1,
      page: 1,
      page_size: 1,
    })
    vi.mocked(patientsApi.restorePatient).mockRejectedValue(new Error("boom"))

    render(<ArchivedPatients />, { wrapper: Wrapper })

    await waitFor(() => {
      expect(screen.getByText("Jane Doe")).toBeInTheDocument()
    })

    await user.click(
      screen.getByRole("button", { name: /reactivate client jane doe/i }),
    )

    await waitFor(() => {
      expect(screen.getByText(/could not reactivate this client/i)).toBeInTheDocument()
    })
  })

  describe("read-only deployment mode", () => {
    afterEach(() => {
      vi.unstubAllEnvs()
    })

    it("hides Reactivate and the Actions column when read-only", async () => {
      vi.stubEnv("NEXT_PUBLIC_READ_ONLY", "true")
      const { Wrapper } = createWrapper()
      const deleted = buildSoftDeleted({
        id: "p1",
        first_name: "Jane",
        last_name: "Doe",
        daysAgo: 5,
      })
      vi.mocked(patientsApi.listPatients).mockResolvedValue({
        data: [deleted],
        total: 1,
        page: 1,
        page_size: 1,
      })

      render(<ArchivedPatients />, { wrapper: Wrapper })

      await waitFor(() => {
        expect(screen.getByText("Jane Doe")).toBeInTheDocument()
      })
      expect(screen.queryByText("Actions")).not.toBeInTheDocument()
      expect(
        screen.queryByRole("button", { name: /reactivate client jane doe/i }),
      ).not.toBeInTheDocument()
    })

    it("shows Reactivate when the flag is unset", async () => {
      const { Wrapper } = createWrapper()
      const deleted = buildSoftDeleted({
        id: "p1",
        first_name: "Jane",
        last_name: "Doe",
        daysAgo: 5,
      })
      vi.mocked(patientsApi.listPatients).mockResolvedValue({
        data: [deleted],
        total: 1,
        page: 1,
        page_size: 1,
      })

      render(<ArchivedPatients />, { wrapper: Wrapper })

      await waitFor(() => {
        expect(screen.getByText("Jane Doe")).toBeInTheDocument()
      })
      expect(
        screen.getByRole("button", { name: /reactivate client jane doe/i }),
      ).toBeInTheDocument()
    })
  })
})
