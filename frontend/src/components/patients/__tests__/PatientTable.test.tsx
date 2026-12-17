// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * PatientTable Component Tests
 *
 * Tests table rendering, search/debounce, CRUD operations, and UI states.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest"
import { render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { CLIENTS_PAGE_SIZE, PatientTable } from "../PatientTable"
import * as patientsApi from "@/lib/api/patients"
import { ToastProvider } from "@/components/ui/Toast"
import { createMockPatient } from "@/test/factories"
import type { PatientResponse } from "@/types/patients"

// Mock Next.js router; replace() writes the query string the next render reads.
const mockPush = vi.fn()
let mockQuery = ""
const mockReplace = vi.fn((href: string) => {
  mockQuery = href.includes("?") ? href.slice(href.indexOf("?") + 1) : ""
})
vi.mock("next/navigation", () => ({
  useRouter: () => ({
    push: mockPush,
    replace: mockReplace,
  }),
  usePathname: () => "/dashboard/patients",
  useSearchParams: () => new URLSearchParams(mockQuery),
}))

vi.mock("@/lib/api/patients")
vi.mock("@/lib/featureGates", () => ({ useFeature: () => false }))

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
  Wrapper.displayName = "QueryWrapper"
  return { Wrapper, queryClient }
}

const mockPatients: PatientResponse[] = [
  {
    id: "patient-1",
    first_name: "Jane",
    last_name: "Doe",
    email: "jane.doe@example.com",
    phone: "(555) 123-4567",
    status: "active",
    date_of_birth: "1985-03-15",
    diagnosis: "Anxiety",
    session_count: 5,
    last_session_date: "2024-01-01T00:00:00Z",
    next_session_date: "2024-02-01T00:00:00Z",
    created_at: "2024-01-01T00:00:00Z",
    updated_at: "2024-01-01T00:00:00Z",
    deleted_at: null,
    address_line1: null,
    address_line2: null,
    city: null,
    state: null,
    postal_code: null,
    sex: null,
  },
  {
    id: "patient-2",
    first_name: "John",
    last_name: "Smith",
    email: null,
    phone: null,
    status: "inactive",
    date_of_birth: null,
    diagnosis: null,
    session_count: 0,
    last_session_date: null,
    next_session_date: null,
    created_at: "2024-01-01T00:00:00Z",
    updated_at: "2024-01-01T00:00:00Z",
    deleted_at: null,
    address_line1: null,
    address_line2: null,
    city: null,
    state: null,
    postal_code: null,
    sex: null,
  },
  {
    id: "patient-3",
    first_name: "Alice",
    last_name: "Johnson",
    email: "alice.johnson@example.com",
    phone: "(555) 987-6543",
    status: "on_hold",
    date_of_birth: "1990-07-22",
    diagnosis: "Depression",
    session_count: 12,
    last_session_date: "2024-01-15T00:00:00Z",
    next_session_date: null,
    created_at: "2024-01-01T00:00:00Z",
    updated_at: "2024-01-01T00:00:00Z",
    deleted_at: null,
    address_line1: null,
    address_line2: null,
    city: null,
    state: null,
    postal_code: null,
    sex: null,
  },
]

describe("PatientTable", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockPush.mockClear()
    mockQuery = ""
  })

  afterEach(() => {
    vi.clearAllTimers()
  })

  describe("Rendering", () => {
    it("renders patient table with data", async () => {
      const { Wrapper } = createWrapper()

      vi.mocked(patientsApi.listPatients).mockResolvedValue({
        data: mockPatients,
        total: 3,
        page: 1,
        page_size: 50,
      })

      render(<PatientTable />, { wrapper: Wrapper })

      // Wait for data to load
      await waitFor(() => {
        expect(screen.getByText("Jane Doe")).toBeInTheDocument()
      })

      expect(screen.getByText("John Smith")).toBeInTheDocument()
      expect(screen.getByText("Alice Johnson")).toBeInTheDocument()
    })

    it("marks a chart that still needs its full name, and no other", async () => {
      const { Wrapper } = createWrapper()

      vi.mocked(patientsApi.listPatients).mockResolvedValue({
        data: [{ ...mockPatients[0], first_name: "K.M.", last_name: "", needs_name: true }],
        total: 1,
        page: 1,
        page_size: 50,
      })

      render(<PatientTable />, { wrapper: Wrapper })

      const flag = await screen.findByTestId("needs-name")
      expect(flag).toHaveTextContent("Needs full name")
      expect(screen.getAllByTestId("needs-name")).toHaveLength(1)
    })

    it("displays patient email or N/A", async () => {
      const { Wrapper } = createWrapper()

      vi.mocked(patientsApi.listPatients).mockResolvedValue({
        data: mockPatients,
        total: 3,
        page: 1,
        page_size: 50,
      })

      render(<PatientTable />, { wrapper: Wrapper })

      await waitFor(() => {
        expect(screen.getByText("jane.doe@example.com")).toBeInTheDocument()
      })

      // John Smith has null email
      expect(screen.getAllByText("N/A").length).toBeGreaterThan(0)
    })

    it("displays patient phone or N/A", async () => {
      const { Wrapper } = createWrapper()

      vi.mocked(patientsApi.listPatients).mockResolvedValue({
        data: mockPatients,
        total: 3,
        page: 1,
        page_size: 50,
      })

      render(<PatientTable />, { wrapper: Wrapper })

      await waitFor(() => {
        expect(screen.getByText("(555) 123-4567")).toBeInTheDocument()
      })

      expect(screen.getByText("(555) 987-6543")).toBeInTheDocument()
    })

    it("displays status badges with correct styling", async () => {
      const { Wrapper } = createWrapper()

      vi.mocked(patientsApi.listPatients).mockResolvedValue({
        data: mockPatients,
        total: 3,
        page: 1,
        page_size: 50,
      })

      render(<PatientTable />, { wrapper: Wrapper })

      await waitFor(() => {
        expect(screen.getByText("active")).toBeInTheDocument()
      })

      expect(screen.getByText("inactive")).toBeInTheDocument()
      expect(screen.getByText("on hold")).toBeInTheDocument()
    })

    it("displays session count", async () => {
      const { Wrapper } = createWrapper()

      vi.mocked(patientsApi.listPatients).mockResolvedValue({
        data: mockPatients,
        total: 3,
        page: 1,
        page_size: 50,
      })

      render(<PatientTable />, { wrapper: Wrapper })

      await waitFor(() => {
        expect(screen.getByText("5")).toBeInTheDocument()
      })

      expect(screen.getByText("0")).toBeInTheDocument()
      expect(screen.getByText("12")).toBeInTheDocument()
    })

  })

  describe("Loading State", () => {
    it("shows loading message while fetching patients", () => {
      const { Wrapper } = createWrapper()

      vi.mocked(patientsApi.listPatients).mockImplementation(
        () => new Promise(() => {}) // Never resolves
      )

      render(<PatientTable />, { wrapper: Wrapper })

      expect(screen.getByText(/loading clients/i)).toBeInTheDocument()
    })
  })

  describe("Error State", () => {
    it("shows error message when API fails", async () => {
      const { Wrapper } = createWrapper()

      vi.mocked(patientsApi.listPatients).mockRejectedValue(new Error("API Error"))

      render(<PatientTable />, { wrapper: Wrapper })

      await waitFor(() => {
        expect(screen.getByText(/failed to load clients/i)).toBeInTheDocument()
      })
    })
  })

  describe("Empty State", () => {
    it("shows empty state when no patients exist", async () => {
      const { Wrapper } = createWrapper()

      vi.mocked(patientsApi.listPatients).mockResolvedValue({
        data: [],
        total: 0,
        page: 1,
        page_size: 50,
      })

      render(<PatientTable />, { wrapper: Wrapper })

      await waitFor(() => {
        expect(
          screen.getByText(/no clients yet.*click.*add client.*to get started/i)
        ).toBeInTheDocument()
      })
    })

    it("shows no results message when search returns empty", async () => {
      const user = userEvent.setup()
      const { Wrapper } = createWrapper()

      // Initial load with data
      vi.mocked(patientsApi.listPatients).mockResolvedValue({
        data: mockPatients,
        total: 3,
        page: 1,
        page_size: 50,
      })

      render(<PatientTable />, { wrapper: Wrapper })

      await waitFor(() => {
        expect(screen.getByText("Jane Doe")).toBeInTheDocument()
      })

      // Search returns no results
      vi.mocked(patientsApi.listPatients).mockResolvedValue({
        data: [],
        total: 0,
        page: 1,
        page_size: 50,
      })

      const searchInput = screen.getByPlaceholderText(/search clients/i)
      await user.type(searchInput, "NonexistentName")

      // Wait for debounce (500ms) + API call
      await waitFor(
        () => {
          expect(
            screen.getByText(/no clients found matching your search/i)
          ).toBeInTheDocument()
        },
        { timeout: 1000 }
      )
    })
  })

  describe("Search Functionality", () => {
    it("renders search input", async () => {
      const { Wrapper } = createWrapper()

      vi.mocked(patientsApi.listPatients).mockResolvedValue({
        data: mockPatients,
        total: 3,
        page: 1,
        page_size: 50,
      })

      render(<PatientTable />, { wrapper: Wrapper })

      expect(screen.getByPlaceholderText(/search clients/i)).toBeInTheDocument()
    })

    it("shows the total count", async () => {
      const { Wrapper } = createWrapper()
      vi.mocked(patientsApi.listPatients).mockResolvedValue({
        data: mockPatients,
        total: 3,
        page: 1,
        page_size: CLIENTS_PAGE_SIZE,
      })

      render(<PatientTable />, { wrapper: Wrapper })

      expect(await screen.findByText("3 clients")).toBeInTheDocument()
      expect(screen.queryByRole("button", { name: "Next" })).not.toBeInTheDocument()
    })
  })

  describe("Paging", () => {
    it("asks for 25 a page and moves with Next and Previous", async () => {
      const user = userEvent.setup()
      const { Wrapper } = createWrapper()
      vi.mocked(patientsApi.listPatients).mockImplementation(async (params) => ({
        data: params?.page === 2 ? [mockPatients[2]] : mockPatients.slice(0, 2),
        total: 30,
        page: params?.page ?? 1,
        page_size: CLIENTS_PAGE_SIZE,
      }))

      render(<PatientTable />, { wrapper: Wrapper })

      expect(await screen.findByText("Showing 1–2 of 30 clients")).toBeInTheDocument()
      expect(CLIENTS_PAGE_SIZE).toBe(25)
      expect(patientsApi.listPatients).toHaveBeenLastCalledWith(
        expect.objectContaining({ page: 1, page_size: 25 }),
        undefined,
      )

      await user.click(screen.getByRole("button", { name: "Next" }))
      expect(await screen.findByText("Showing 26–26 of 30 clients")).toBeInTheDocument()
      expect(patientsApi.listPatients).toHaveBeenLastCalledWith(
        expect.objectContaining({ page: 2, page_size: 25 }),
        undefined,
      )
      expect(screen.getByText("Alice Johnson")).toBeInTheDocument()

      await user.click(screen.getByRole("button", { name: "Previous" }))
      expect(await screen.findByText("Showing 1–2 of 30 clients")).toBeInTheDocument()
    })

    it("goes back to the first page on a new search", async () => {
      const user = userEvent.setup()
      const { Wrapper } = createWrapper()
      vi.mocked(patientsApi.listPatients).mockResolvedValue({
        data: mockPatients,
        total: 30,
        page: 1,
        page_size: CLIENTS_PAGE_SIZE,
      })

      render(<PatientTable />, { wrapper: Wrapper })
      await user.click(await screen.findByRole("button", { name: "Next" }))
      await waitFor(() =>
        expect(patientsApi.listPatients).toHaveBeenLastCalledWith(
          expect.objectContaining({ page: 2 }),
          undefined,
        ),
      )

      await user.type(screen.getByPlaceholderText(/search clients/i), "Doe")
      await waitFor(
        () =>
          expect(patientsApi.listPatients).toHaveBeenLastCalledWith(
            expect.objectContaining({ search: "Doe", page: 1 }),
            undefined,
          ),
        { timeout: 2000 },
      )
    })
    it("goes back to the first page on a switch to Archived and back", async () => {
      const user = userEvent.setup()
      const { Wrapper } = createWrapper()
      vi.mocked(patientsApi.listPatients).mockImplementation(async (params) => ({
        data: params?.page === 2 ? [mockPatients[2]] : mockPatients.slice(0, 2),
        total: 30,
        page: params?.page ?? 1,
        page_size: CLIENTS_PAGE_SIZE,
      }))

      const { rerender } = render(<PatientTable />, { wrapper: Wrapper })
      await user.click(await screen.findByRole("button", { name: "Next" }))
      expect(await screen.findByText("Showing 26–26 of 30 clients")).toBeInTheDocument()

      await user.click(screen.getByRole("tab", { name: "Archived" }))
      rerender(<PatientTable />)
      await user.click(screen.getByRole("tab", { name: "Active" }))
      rerender(<PatientTable />)

      expect(await screen.findByText("Showing 1–2 of 30 clients")).toBeInTheDocument()
    })
  })

  describe("Active and Archived", () => {
    const archivedDoe = createMockPatient({
      id: "patient-archived",
      first_name: "Rae",
      last_name: "Doe",
      deleted_at: "2024-03-01T00:00:00Z",
      archived: true,
    })

    it("shows Active by default and keeps Archived in the URL", async () => {
      const user = userEvent.setup()
      const { Wrapper } = createWrapper()
      vi.mocked(patientsApi.listPatients).mockImplementation(async (params) => ({
        data: params?.include_deleted === "recent" ? [archivedDoe] : mockPatients,
        total: params?.include_deleted === "recent" ? 1 : 3,
        page: 1,
        page_size: CLIENTS_PAGE_SIZE,
      }))

      const { rerender } = render(<PatientTable />, { wrapper: Wrapper })

      expect(screen.getByRole("tab", { name: "Active" })).toHaveAttribute("aria-selected", "true")
      expect(await screen.findByText("Jane Doe")).toBeInTheDocument()
      expect(patientsApi.listPatients).not.toHaveBeenCalledWith(
        expect.objectContaining({ include_deleted: "recent" }),
        undefined,
      )

      await user.click(screen.getByRole("tab", { name: "Archived" }))
      expect(mockReplace).toHaveBeenLastCalledWith("/dashboard/patients?view=archived")
      rerender(<PatientTable />)
      expect(screen.getByRole("tab", { name: "Archived" })).toHaveAttribute("aria-selected", "true")
      expect(
        await screen.findByRole("button", { name: "Reactivate client Rae Doe" }),
      ).toBeInTheDocument()
      expect(screen.queryByText("Jane Doe")).not.toBeInTheDocument()

      await user.click(screen.getByRole("tab", { name: "Active" }))
      expect(mockReplace).toHaveBeenLastCalledWith("/dashboard/patients")
      rerender(<PatientTable />)
      expect(await screen.findByText("Jane Doe")).toBeInTheDocument()
    })

    it("opens on Archived when the URL says so", async () => {
      mockQuery = "view=archived"
      const { Wrapper } = createWrapper()
      vi.mocked(patientsApi.listPatients).mockResolvedValue({
        data: [archivedDoe],
        total: 1,
        page: 1,
        page_size: 50,
      })

      render(<PatientTable />, { wrapper: Wrapper })

      expect(screen.getByRole("tab", { name: "Archived" })).toHaveAttribute("aria-selected", "true")
      expect(
        await screen.findByRole("button", { name: "Reactivate client Rae Doe" }),
      ).toBeInTheDocument()
    })

    it.each(["", "view=archived"])(
      "a search finds archived clients too, badged, from either view (%s)",
      async (query) => {
        mockQuery = query
        const user = userEvent.setup()
        const { Wrapper } = createWrapper()
        vi.mocked(patientsApi.listPatients).mockImplementation(async (params) => ({
          data: params?.search ? [mockPatients[0], archivedDoe] : [],
          total: params?.search ? 2 : 0,
          page: 1,
          page_size: CLIENTS_PAGE_SIZE,
        }))

        render(<PatientTable />, { wrapper: Wrapper })
        await user.type(screen.getByPlaceholderText(/search clients/i), "Doe")

        const archivedRow = (await screen.findByText("Rae Doe", {}, { timeout: 2000 })).closest(
          "tr",
        )!
        expect(within(archivedRow).getByTestId("archived-badge")).toHaveTextContent("Archived")
        expect(
          within(archivedRow).getByRole("button", { name: "Reactivate client Rae Doe" }),
        ).toBeInTheDocument()
        const liveRow = screen.getByText("Jane Doe").closest("tr")!
        expect(within(liveRow).queryByTestId("archived-badge")).not.toBeInTheDocument()
        expect(patientsApi.listPatients).toHaveBeenLastCalledWith(
          expect.objectContaining({ search: "Doe", include_archived: true, page_size: 25 }),
          undefined,
        )

        await user.click(archivedRow)
        expect(mockPush).not.toHaveBeenCalled()
      },
    )

    it("reactivates an archived match from the search results", async () => {
      const user = userEvent.setup()
      const { Wrapper } = createWrapper()
      vi.mocked(patientsApi.listPatients).mockImplementation(async (params) => ({
        data: params?.search ? [archivedDoe] : [],
        total: params?.search ? 1 : 0,
        page: 1,
        page_size: CLIENTS_PAGE_SIZE,
      }))
      vi.mocked(patientsApi.restorePatient).mockResolvedValue({
        ...archivedDoe,
        deleted_at: null,
        archived: false,
      })

      render(<PatientTable />, { wrapper: Wrapper })
      await user.type(screen.getByPlaceholderText(/search clients/i), "Doe")
      await user.click(
        await screen.findByRole(
          "button",
          { name: "Reactivate client Rae Doe" },
          { timeout: 2000 },
        ),
      )

      expect(patientsApi.restorePatient).toHaveBeenCalledWith("patient-archived", undefined)
      expect(await screen.findByText("Reactivated Rae Doe.")).toBeInTheDocument()
    })
  })

  describe("Archive is not on the list", () => {
    it("offers no Delete or Archive on a row, nor in the row's Edit form", async () => {
      const user = userEvent.setup()
      const { Wrapper } = createWrapper()
      vi.mocked(patientsApi.listPatients).mockResolvedValue({
        data: mockPatients,
        total: 3,
        page: 1,
        page_size: 50,
      })
      render(<PatientTable />, { wrapper: Wrapper })
      await waitFor(() => {
        expect(screen.getByText("Jane Doe")).toBeInTheDocument()
      })

      expect(screen.queryByRole("button", { name: /delete|archive/i })).not.toBeInTheDocument()

      await user.click(screen.getByRole("button", { name: /edit client jane doe/i }))
      const dialog = await screen.findByRole("dialog")
      expect(within(dialog).getByRole("button", { name: /update client/i })).toBeInTheDocument()
      expect(within(dialog).queryByRole("button", { name: /archive/i })).not.toBeInTheDocument()
    })
  })

  describe("read-only deployment mode", () => {
    afterEach(() => {
      vi.unstubAllEnvs()
    })

    it("hides the Add Patient button and the Actions column when read-only", async () => {
      vi.stubEnv("NEXT_PUBLIC_READ_ONLY", "true")
      const { Wrapper } = createWrapper()
      vi.mocked(patientsApi.listPatients).mockResolvedValue({
        data: mockPatients,
        total: 3,
        page: 1,
        page_size: 50,
      })

      render(<PatientTable />, { wrapper: Wrapper })

      await waitFor(() => {
        expect(screen.getByText("Jane Doe")).toBeInTheDocument()
      })

      expect(
        screen.queryByRole("button", { name: /^add client$/i }),
      ).not.toBeInTheDocument()
      expect(screen.queryByText("Actions")).not.toBeInTheDocument()
      expect(
        screen.queryByRole("button", { name: /edit client jane doe/i }),
      ).not.toBeInTheDocument()
    })

    it("shows the Add Patient button and per-row actions when the flag is unset", async () => {
      const { Wrapper } = createWrapper()
      vi.mocked(patientsApi.listPatients).mockResolvedValue({
        data: mockPatients,
        total: 3,
        page: 1,
        page_size: 50,
      })

      render(<PatientTable />, { wrapper: Wrapper })

      await waitFor(() => {
        expect(screen.getByText("Jane Doe")).toBeInTheDocument()
      })

      expect(
        screen.getByRole("button", { name: /^add client$/i }),
      ).toBeInTheDocument()
      expect(screen.getByText("Actions")).toBeInTheDocument()
      expect(
        screen.getByRole("button", { name: /edit client jane doe/i }),
      ).toBeInTheDocument()
    })
  })
})
