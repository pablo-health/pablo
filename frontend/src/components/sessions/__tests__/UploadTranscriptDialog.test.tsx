// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * UploadTranscriptDialog Component Tests
 *
 * Comprehensive tests for file upload dialog with drag & drop, validation, and form submission.
 */

import { describe, it, expect, vi, beforeEach, beforeAll } from "vitest"
import { render, screen, fireEvent, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { UploadTranscriptDialog } from "../UploadTranscriptDialog"
import { ApiError } from "@/lib/api/client"
import * as patientsApi from "@/lib/api/patients"
import * as sessionsApi from "@/lib/api/sessions"
import { createMockPatient, createMockSession, listItemOf } from "@/test/factories"
import type { NoteTypeSchema } from "@/types/noteTypes"

// Mock pointer capture for Radix UI Select component
beforeAll(() => {
  Element.prototype.hasPointerCapture = vi.fn()
  Element.prototype.releasePointerCapture = vi.fn()
})

vi.mock("@/lib/api/patients")
vi.mock("@/lib/api/sessions")
vi.mock("@/lib/config", () => ({
  useConfig: () => ({ dataMode: "api" }),
}))
vi.mock("next/image", () => ({
  default: ({ src, alt, ...props }: { src: string; alt: string; [k: string]: unknown }) => (
    // eslint-disable-next-line @next/next/no-img-element
    <img src={src} alt={alt} {...props} />
  ),
}))

const mockShowToast = vi.fn()
vi.mock("@/components/ui/Toast", () => ({
  useToast: () => ({ showToast: mockShowToast }),
}))

const noteType = (extra: Partial<NoteTypeSchema> & { key: string; label: string }) =>
  ({ description: "", context: "session", inputs: [], is_locked: false, ...extra }) as NoteTypeSchema

const mockCatalog = {
  note_types: [
    noteType({ key: "soap", label: "SOAP" }),
    noteType({
      key: "psychiatric_follow_up",
      label: "Psychiatric follow-up",
      inputs: [
        {
          key: "place_of_service",
          label: "Place of service",
          kind: "choice",
          options: ["Telehealth", "In office"],
          required: true,
        },
        { key: "mdm_risk", label: "Risk", kind: "choice", options: ["Low"], required: false },
      ],
    }),
    noteType({ key: "dap", label: "DAP", is_locked: true }),
    noteType({ key: "psychotherapy", label: "Psychotherapy note", restricted: true }),
    noteType({ key: "safety_plan", label: "Safety plan", context: "patient" }),
  ],
}
vi.mock("@/hooks/useNoteTypes", () => ({
  useNoteTypes: () => ({ data: mockCatalog, isLoading: false }),
}))

const mockPush = vi.fn()
vi.mock("next/navigation", () => ({
  useRouter: () => ({
    push: mockPush,
  }),
}))

const createWrapper = () => {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  })

  const Wrapper = ({ children }: { children: React.ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  )
  Wrapper.displayName = "TestQueryClientWrapper"
  return Wrapper
}

const mockPatients = [
  createMockPatient({
    id: "patient-1",
    first_name: "Jane",
    last_name: "Doe",
    created_at: "2024-01-01T00:00:00Z",
    updated_at: "2024-01-01T00:00:00Z",
  }),
  createMockPatient({
    id: "patient-2",
    first_name: "John",
    last_name: "Smith",
    created_at: "2024-01-01T00:00:00Z",
    updated_at: "2024-01-01T00:00:00Z",
  }),
]

const mockSession = createMockSession({
  patient_id: "patient-1",
  transcript: { format: "vtt", content: "Test" },
})

describe("UploadTranscriptDialog", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockPush.mockClear()

    vi.mocked(patientsApi.listPatients).mockResolvedValue({
      data: mockPatients,
      total: 2,
      page: 1,
      page_size: 50,
    })

    // Default: session list is empty (overlay will not find an in-flight session)
    vi.mocked(sessionsApi.listSessions).mockResolvedValue({
      data: [],
      total: 0,
      page: 1,
      page_size: 50,
    })
  })

  describe("Dialog Behavior", () => {
    it("renders trigger button by default", () => {
      render(<UploadTranscriptDialog />, { wrapper: createWrapper() })

      expect(screen.getByText("Upload Session")).toBeInTheDocument()
    })

    it("renders custom trigger when provided", () => {
      render(
        <UploadTranscriptDialog trigger={<button>Custom Trigger</button>} />,
        { wrapper: createWrapper() }
      )

      expect(screen.getByText("Custom Trigger")).toBeInTheDocument()
      expect(screen.queryByText("Upload Session")).not.toBeInTheDocument()
    })

    it("opens dialog when trigger is clicked", async () => {
      const user = userEvent.setup()
      render(<UploadTranscriptDialog />, { wrapper: createWrapper() })

      await user.click(screen.getByText("Upload Session"))

      await waitFor(() => {
        expect(screen.getByText("Upload Session Transcript")).toBeInTheDocument()
      })
    })

    it("closes dialog when Cancel button is clicked", async () => {
      const user = userEvent.setup()
      render(<UploadTranscriptDialog />, { wrapper: createWrapper() })

      await user.click(screen.getByText("Upload Session"))

      await waitFor(() => {
        expect(screen.getByText("Cancel")).toBeInTheDocument()
      })

      await user.click(screen.getByText("Cancel"))

      await waitFor(() => {
        expect(screen.queryByText("Upload Session Transcript")).not.toBeInTheDocument()
      })
    })

    it("resets form when dialog is closed", async () => {
      const user = userEvent.setup()
      render(<UploadTranscriptDialog />, { wrapper: createWrapper() })

      await user.click(screen.getByText("Upload Session"))

      await waitFor(() => {
        expect(screen.getByLabelText(/Session Date/)).toBeInTheDocument()
      })

      // Fill in date
      const dateInput = screen.getByLabelText(/Session Date/)
      await user.type(dateInput, "2024-01-15T14:30")

      // Close dialog
      await user.click(screen.getByText("Cancel"))

      // Reopen dialog
      await user.click(screen.getByText("Upload Session"))

      await waitFor(() => {
        const newDateInput = screen.getByLabelText(/Session Date/)
        expect(newDateInput).toHaveValue("")
      })
    })
  })

  describe("Patient Selection", () => {
    it("loads and displays patients in dropdown", async () => {
      const user = userEvent.setup()
      render(<UploadTranscriptDialog />, { wrapper: createWrapper() })

      await user.click(screen.getByText("Upload Session"))

      await waitFor(() => {
        expect(screen.getByText("Select a client...")).toBeInTheDocument()
      })

      const selectTrigger = screen.getByRole("combobox", { name: /Client/ })
      await user.click(selectTrigger)

      // Wait for options to appear (multiple elements with same text due to Radix UI rendering)
      const doeJaneOptions = await screen.findAllByText("Doe, Jane")
      expect(doeJaneOptions.length).toBeGreaterThan(0)

      const smithJohnOptions = screen.getAllByText("Smith, John")
      expect(smithJohnOptions.length).toBeGreaterThan(0)
    })

    it("shows validation error when patient is not selected", async () => {
      const user = userEvent.setup()
      render(<UploadTranscriptDialog />, { wrapper: createWrapper() })

      await user.click(screen.getByText("Upload Session"))

      // Wait for form to be ready
      const submitButton = await screen.findByText("Upload & Draft Note")
      expect(submitButton).toBeInTheDocument()

      await user.click(submitButton)

      await waitFor(() => {
        expect(screen.getByText("Client is required")).toBeInTheDocument()
      })
    })

    it("disables patient dropdown while loading", () => {
      vi.mocked(patientsApi.listPatients).mockImplementation(
        () => new Promise(() => {}) // Never resolves
      )

      render(<UploadTranscriptDialog />, { wrapper: createWrapper() })

      fireEvent.click(screen.getByText("Upload Session"))

      waitFor(() => {
        const selectTrigger = screen.getByRole("combobox", { name: /Client/ })
        expect(selectTrigger).toBeDisabled()
      })
    })
  })

  describe("Session Date", () => {
    it("shows validation error when date is not provided", async () => {
      const user = userEvent.setup()
      render(<UploadTranscriptDialog />, { wrapper: createWrapper() })

      await user.click(screen.getByText("Upload Session"))

      await waitFor(() => {
        expect(screen.getByText("Upload & Draft Note")).toBeInTheDocument()
      })

      await user.click(screen.getByText("Upload & Draft Note"))

      await waitFor(() => {
        expect(screen.getByText("Session date is required")).toBeInTheDocument()
      })
    })

    it("accepts valid datetime input", async () => {
      const user = userEvent.setup()
      render(<UploadTranscriptDialog />, { wrapper: createWrapper() })

      await user.click(screen.getByText("Upload Session"))

      await waitFor(() => {
        expect(screen.getByLabelText(/Session Date/)).toBeInTheDocument()
      })

      const dateInput = screen.getByLabelText(/Session Date/)
      await user.type(dateInput, "2024-01-15T14:30")

      expect(dateInput).toHaveValue("2024-01-15T14:30")
    })
  })

  describe("File Upload - Click", () => {
    it("accepts file via file input click", async () => {
      const user = userEvent.setup()
      render(<UploadTranscriptDialog />, { wrapper: createWrapper() })

      await user.click(screen.getByText("Upload Session"))

      await waitFor(() => {
        expect(screen.getByText(/Drag & drop a file/)).toBeInTheDocument()
      })

      const file = new File(["test content"], "transcript.vtt", {
        type: "text/vtt",
      })

      const input = screen.getByLabelText(/Transcript File/)
      await user.upload(input, file)

      await waitFor(() => {
        expect(screen.getByText("transcript.vtt")).toBeInTheDocument()
      })
    })

    it("displays file size", async () => {
      const user = userEvent.setup()
      render(<UploadTranscriptDialog />, { wrapper: createWrapper() })

      await user.click(screen.getByText("Upload Session"))

      const file = new File(["test content"], "transcript.vtt", {
        type: "text/vtt",
      })

      const input = screen.getByLabelText(/Transcript File/)
      await user.upload(input, file)

      await waitFor(() => {
        expect(screen.getByText(/Bytes/)).toBeInTheDocument()
      })
    })

    it("displays format badge for selected file", async () => {
      const user = userEvent.setup()
      render(<UploadTranscriptDialog />, { wrapper: createWrapper() })

      await user.click(screen.getByText("Upload Session"))

      const file = new File(["test content"], "transcript.vtt", {
        type: "text/vtt",
      })

      const input = screen.getByLabelText(/Transcript File/)
      await user.upload(input, file)

      await waitFor(() => {
        expect(screen.getByText("VTT")).toBeInTheDocument()
      })
    })

    it("allows removing selected file", async () => {
      const user = userEvent.setup()
      render(<UploadTranscriptDialog />, { wrapper: createWrapper() })

      await user.click(screen.getByText("Upload Session"))

      const file = new File(["test content"], "transcript.vtt", {
        type: "text/vtt",
      })

      const input = screen.getByLabelText(/Transcript File/)
      await user.upload(input, file)

      await waitFor(() => {
        expect(screen.getByText("transcript.vtt")).toBeInTheDocument()
      })

      const removeButtons = screen.getAllByRole("button")
      const removeButton = removeButtons.find((btn) =>
        btn.querySelector("svg")?.classList.contains("lucide-x")
      )
      expect(removeButton).toBeDefined()

      if (removeButton) {
        await user.click(removeButton)

        await waitFor(() => {
          expect(screen.queryByText("transcript.vtt")).not.toBeInTheDocument()
        })
      }
    })
  })

  describe("File Upload - Drag & Drop", () => {
    it("handles file drop", async () => {
      render(<UploadTranscriptDialog />, { wrapper: createWrapper() })

      fireEvent.click(screen.getByText("Upload Session"))

      await waitFor(() => {
        expect(screen.getByText(/Drag & drop a file/)).toBeInTheDocument()
      })

      const dropZone = screen.getByText(/Drag & drop a file/).parentElement
      expect(dropZone).toBeTruthy()

      const file = new File(["test content"], "transcript.json", {
        type: "application/json",
      })

      if (dropZone) {
        fireEvent.drop(dropZone, {
          dataTransfer: {
            files: [file],
          },
        })

        await waitFor(() => {
          expect(screen.getByText("transcript.json")).toBeInTheDocument()
        })
      }
    })

    it("shows dragging state when file is dragged over", () => {
      render(<UploadTranscriptDialog />, { wrapper: createWrapper() })

      fireEvent.click(screen.getByText("Upload Session"))

      waitFor(() => {
        const dropZone = screen.getByText(/Drag & drop a file/).parentElement

        if (dropZone) {
          fireEvent.dragEnter(dropZone)

          expect(screen.getByText("Drop file here")).toBeInTheDocument()

          fireEvent.dragLeave(dropZone)

          expect(screen.queryByText("Drop file here")).not.toBeInTheDocument()
        }
      })
    })
  })

  describe("File Validation", () => {
    it("rejects files that are too large", async () => {
      const user = userEvent.setup()
      render(<UploadTranscriptDialog />, { wrapper: createWrapper() })

      await user.click(screen.getByText("Upload Session"))

      const largeContent = new Array(11 * 1024 * 1024).fill("a").join("")
      const file = new File([largeContent], "large.vtt", {
        type: "text/vtt",
      })

      const input = screen.getByLabelText(/Transcript File/)
      await user.upload(input, file)

      await waitFor(() => {
        expect(screen.getByText(/File size exceeds/)).toBeInTheDocument()
      })
    })

    it("rejects invalid file formats", async () => {
      const user = userEvent.setup()
      render(<UploadTranscriptDialog />, { wrapper: createWrapper() })

      await user.click(screen.getByText("Upload Session"))

      const file = new File(["test content"], "document.pdf", {
        type: "application/pdf",
      })

      // Bypass userEvent.upload — it doesn't reliably populate
      // input.files in jsdom even with applyAccept: false (the input
      // declares accept=".vtt,.json,.txt"). Drive the change directly so
      // the test exercises the in-component validation that catches files
      // sneaking past the browser filter (drag-drop, programmatic set).
      const input = screen.getByLabelText(/Transcript File/) as HTMLInputElement
      Object.defineProperty(input, "files", { value: [file], configurable: true })
      fireEvent.change(input)

      expect(await screen.findByText(/Invalid file format/)).toBeInTheDocument()
    })

    it("rejects empty files", async () => {
      const user = userEvent.setup()
      render(<UploadTranscriptDialog />, { wrapper: createWrapper() })

      await user.click(screen.getByText("Upload Session"))

      const file = new File([], "empty.vtt", { type: "text/vtt" })

      const input = screen.getByLabelText(/Transcript File/)
      await user.upload(input, file)

      await waitFor(() => {
        expect(screen.getByText("File is empty")).toBeInTheDocument()
      })
    })

    it("accepts VTT files", async () => {
      const user = userEvent.setup()
      render(<UploadTranscriptDialog />, { wrapper: createWrapper() })

      await user.click(screen.getByText("Upload Session"))

      const file = new File(["WEBVTT\n\n00:00:00.000 --> 00:00:05.000\nTest"], "transcript.vtt", {
        type: "text/vtt",
      })

      const input = screen.getByLabelText(/Transcript File/)
      await user.upload(input, file)

      await waitFor(() => {
        expect(screen.getByText("transcript.vtt")).toBeInTheDocument()
        expect(screen.queryByText(/Invalid file format/)).not.toBeInTheDocument()
      })
    })

    it("accepts JSON files", async () => {
      const user = userEvent.setup()
      render(<UploadTranscriptDialog />, { wrapper: createWrapper() })

      await user.click(screen.getByText("Upload Session"))

      const file = new File(['{"text": "test"}'], "transcript.json", {
        type: "application/json",
      })

      const input = screen.getByLabelText(/Transcript File/)
      await user.upload(input, file)

      await waitFor(() => {
        expect(screen.getByText("transcript.json")).toBeInTheDocument()
        expect(screen.queryByText(/Invalid file format/)).not.toBeInTheDocument()
      })
    })

    it("accepts TXT files", async () => {
      const user = userEvent.setup()
      render(<UploadTranscriptDialog />, { wrapper: createWrapper() })

      await user.click(screen.getByText("Upload Session"))

      const file = new File(["Plain text content"], "transcript.txt", {
        type: "text/plain",
      })

      const input = screen.getByLabelText(/Transcript File/)
      await user.upload(input, file)

      await waitFor(() => {
        expect(screen.getByText("transcript.txt")).toBeInTheDocument()
        expect(screen.queryByText(/Invalid file format/)).not.toBeInTheDocument()
      })
    })
  })

  describe("Form Submission", () => {
    it("shows validation errors when form is incomplete", async () => {
      const user = userEvent.setup()
      render(<UploadTranscriptDialog />, { wrapper: createWrapper() })

      await user.click(screen.getByText("Upload Session"))

      await waitFor(() => {
        expect(screen.getByText("Upload & Draft Note")).toBeInTheDocument()
      })

      await user.click(screen.getByText("Upload & Draft Note"))

      await waitFor(() => {
        expect(screen.getByText("Client is required")).toBeInTheDocument()
        expect(screen.getByText("Session date is required")).toBeInTheDocument()
        expect(screen.getByText("File is required")).toBeInTheDocument()
      })
    })

    it("submits form with valid data", async () => {
      const user = userEvent.setup()
      const onSuccess = vi.fn()

      vi.mocked(sessionsApi.uploadSession).mockResolvedValue(mockSession)

      render(<UploadTranscriptDialog onSuccess={onSuccess} />, {
        wrapper: createWrapper(),
      })

      await user.click(screen.getByText("Upload Session"))

      await waitFor(() => {
        expect(screen.getByText("Select a client...")).toBeInTheDocument()
      })

      // Select patient
      const selectTrigger = screen.getByRole("combobox", { name: /Client/ })
      await user.click(selectTrigger)

      const doeJaneOptions = await screen.findAllByText("Doe, Jane")
      expect(doeJaneOptions.length).toBeGreaterThan(0)

      await user.click(doeJaneOptions[doeJaneOptions.length - 1])

      // Fill date
      const dateInput = screen.getByLabelText(/Session Date/)
      await user.type(dateInput, "2024-01-15T14:30")

      // Upload file
      const file = new File(["WEBVTT\n\nTest content"], "transcript.vtt", {
        type: "text/vtt",
      })

      const fileInput = screen.getByLabelText(/Transcript File/)
      await user.upload(fileInput, file)

      await waitFor(() => {
        expect(screen.getByText("transcript.vtt")).toBeInTheDocument()
      })

      // Submit
      await user.click(screen.getByText("Upload & Draft Note"))

      await waitFor(() => {
        expect(sessionsApi.uploadSession).toHaveBeenCalledWith(
          "patient-1",
          {
            patient_id: "patient-1",
            session_date: "2024-01-15T14:30",
            transcript: {
              format: "vtt",
              content: expect.any(String),
            },
          },
          undefined
        )
      })

      await waitFor(() => {
        expect(onSuccess).toHaveBeenCalledWith(mockSession)
      })
    })

    it("shows the generating overlay on success by default", async () => {
      const user = userEvent.setup()

      // Upload returns the session right away (in tests the POST resolves quickly)
      vi.mocked(sessionsApi.uploadSession).mockResolvedValue(mockSession)
      // Overlay polls the list and finds the processing session
      vi.mocked(sessionsApi.listSessions).mockResolvedValue({
        data: [{ ...mockSession, status: "processing" }].map(listItemOf),
        total: 1,
        page: 1,
        page_size: 50,
      })

      render(<UploadTranscriptDialog />, { wrapper: createWrapper() })

      await user.click(screen.getByText("Upload Session"))

      await waitFor(() => {
        expect(screen.getByText("Select a client...")).toBeInTheDocument()
      })

      // Select patient
      const selectTrigger = screen.getByRole("combobox", { name: /Client/ })
      await user.click(selectTrigger)
      const doeJaneOptions = await screen.findAllByText("Doe, Jane")
      await user.click(doeJaneOptions[doeJaneOptions.length - 1])

      // Fill date
      const dateInput = screen.getByLabelText(/Session Date/)
      await user.type(dateInput, "2024-01-15T14:30")

      // Upload file
      const file = new File(["Test content"], "transcript.txt", {
        type: "text/plain",
      })

      const fileInput = screen.getByLabelText(/Transcript File/)
      await user.upload(fileInput, file)

      await waitFor(() => {
        expect(screen.getByText("transcript.txt")).toBeInTheDocument()
      })

      // Submit — dialog closes immediately and overlay appears
      await user.click(screen.getByText("Upload & Draft Note"))

      await waitFor(() => {
        expect(screen.queryByText("Upload Session Transcript")).not.toBeInTheDocument()
        expect(screen.getByText("Pablo is writing your note")).toBeInTheDocument()
      })
    })

    it("navigates to session detail once note is ready (overlay polling)", async () => {
      const user = userEvent.setup()

      vi.mocked(sessionsApi.uploadSession).mockResolvedValue(mockSession)
      // List returns processing session so overlay finds the id
      vi.mocked(sessionsApi.listSessions).mockResolvedValue({
        data: [{ ...mockSession, patient_id: "patient-1", status: "processing" }].map(listItemOf),
        total: 1,
        page: 1,
        page_size: 50,
      })
      // Detail immediately returns pending_review — triggers navigation
      vi.mocked(sessionsApi.getSession).mockResolvedValue({
        ...mockSession,
        patient_id: "patient-1",
        status: "pending_review",
      })

      render(<UploadTranscriptDialog />, { wrapper: createWrapper() })

      await user.click(screen.getByText("Upload Session"))

      await waitFor(() => {
        expect(screen.getByText("Select a client...")).toBeInTheDocument()
      })

      const selectTrigger = screen.getByRole("combobox", { name: /Client/ })
      await user.click(selectTrigger)
      const doeJaneOptions = await screen.findAllByText("Doe, Jane")
      await user.click(doeJaneOptions[doeJaneOptions.length - 1])

      const dateInput = screen.getByLabelText(/Session Date/)
      await user.type(dateInput, "2024-01-15T14:30")

      const file = new File(["Test content"], "transcript.txt", {
        type: "text/plain",
      })
      const fileInput = screen.getByLabelText(/Transcript File/)
      await user.upload(fileInput, file)

      await user.click(screen.getByText("Upload & Draft Note"))

      await waitFor(() => {
        expect(mockPush).toHaveBeenCalledWith("/dashboard/sessions/session-123")
      })
    })

    it("shows the generating overlay while upload is in flight", async () => {
      const user = userEvent.setup()

      // Upload never resolves — simulates the slow server-side generation
      vi.mocked(sessionsApi.uploadSession).mockImplementation(
        () => new Promise(() => {}),
      )

      render(<UploadTranscriptDialog />, { wrapper: createWrapper() })

      await user.click(screen.getByText("Upload Session"))

      await waitFor(() => {
        expect(screen.getByText("Select a client...")).toBeInTheDocument()
      })

      // Select patient
      const selectTrigger = screen.getByRole("combobox", { name: /Client/ })
      await user.click(selectTrigger)
      const doeJaneOptions = await screen.findAllByText("Doe, Jane")
      await user.click(doeJaneOptions[doeJaneOptions.length - 1])

      // Fill date
      const dateInput = screen.getByLabelText(/Session Date/)
      await user.type(dateInput, "2024-01-15T14:30")

      // Upload file
      const file = new File(["Test"], "transcript.txt", { type: "text/plain" })

      const fileInput = screen.getByLabelText(/Transcript File/)
      await user.upload(fileInput, file)

      // Submit — dialog closes immediately; overlay is shown
      await user.click(screen.getByText("Upload & Draft Note"))

      await waitFor(() => {
        expect(screen.queryByText("Upload Session Transcript")).not.toBeInTheDocument()
        expect(screen.getByText("Pablo is writing your note")).toBeInTheDocument()
      })
    })

    it("shows loading state during upload (onSuccess path)", async () => {
      const user = userEvent.setup()
      const onSuccess = vi.fn()

      vi.mocked(sessionsApi.uploadSession).mockImplementation(
        () => new Promise(() => {}), // Never resolves
      )

      render(<UploadTranscriptDialog onSuccess={onSuccess} />, { wrapper: createWrapper() })

      await user.click(screen.getByText("Upload Session"))

      await waitFor(() => {
        expect(screen.getByText("Select a client...")).toBeInTheDocument()
      })

      // Select patient
      const selectTrigger = screen.getByRole("combobox", { name: /Client/ })
      await user.click(selectTrigger)
      const doeJaneOptions = await screen.findAllByText("Doe, Jane")
      await user.click(doeJaneOptions[doeJaneOptions.length - 1])

      // Fill date
      const dateInput = screen.getByLabelText(/Session Date/)
      await user.type(dateInput, "2024-01-15T14:30")

      // Upload file
      const file = new File(["Test"], "transcript.txt", { type: "text/plain" })

      const fileInput = screen.getByLabelText(/Transcript File/)
      await user.upload(fileInput, file)

      // Submit
      await user.click(screen.getByText("Upload & Draft Note"))

      await waitFor(() => {
        expect(screen.getByText("Uploading...")).toBeInTheDocument()
      })
    })

    it("displays error message when upload fails (onSuccess path)", async () => {
      const user = userEvent.setup()
      const onSuccess = vi.fn()

      vi.mocked(sessionsApi.uploadSession).mockRejectedValue(
        new Error("Upload failed"),
      )

      render(<UploadTranscriptDialog onSuccess={onSuccess} />, { wrapper: createWrapper() })

      await user.click(screen.getByText("Upload Session"))

      await waitFor(() => {
        expect(screen.getByText("Select a client...")).toBeInTheDocument()
      })

      // Select patient
      const selectTrigger = screen.getByRole("combobox", { name: /Client/ })
      await user.click(selectTrigger)
      const doeJaneOptions = await screen.findAllByText("Doe, Jane")
      await user.click(doeJaneOptions[doeJaneOptions.length - 1])

      // Fill date
      const dateInput = screen.getByLabelText(/Session Date/)
      await user.type(dateInput, "2024-01-15T14:30")

      // Upload file
      const file = new File(["Test"], "transcript.txt", { type: "text/plain" })

      const fileInput = screen.getByLabelText(/Transcript File/)
      await user.upload(fileInput, file)

      // Submit
      await user.click(screen.getByText("Upload & Draft Note"))

      await waitFor(() => {
        expect(screen.getByText("Upload failed")).toBeInTheDocument()
      })
    })

    it("clears overlay and re-opens dialog with error when fire-and-forget upload fails", async () => {
      const user = userEvent.setup()

      // No onSuccess — uses fire-and-forget path
      vi.mocked(sessionsApi.uploadSession).mockRejectedValue(
        new Error("Network error"),
      )

      render(<UploadTranscriptDialog />, { wrapper: createWrapper() })

      await user.click(screen.getByText("Upload Session"))

      await waitFor(() => {
        expect(screen.getByText("Select a client...")).toBeInTheDocument()
      })

      // Select patient
      const selectTrigger = screen.getByRole("combobox", { name: /Client/ })
      await user.click(selectTrigger)
      const doeJaneOptions = await screen.findAllByText("Doe, Jane")
      await user.click(doeJaneOptions[doeJaneOptions.length - 1])

      // Fill date
      const dateInput = screen.getByLabelText(/Session Date/)
      await user.type(dateInput, "2024-01-15T14:30")

      // Upload file
      const file = new File(["Test content"], "transcript.txt", {
        type: "text/plain",
      })
      const fileInput = screen.getByLabelText(/Transcript File/)
      await user.upload(fileInput, file)

      // Submit — dialog closes immediately, overlay mounts
      await user.click(screen.getByText("Upload & Draft Note"))

      // After the upload rejects, overlay should disappear and dialog re-open
      // with the error message surfaced
      await waitFor(() => {
        expect(screen.queryByText("Pablo is writing your note")).not.toBeInTheDocument()
        expect(screen.getByText("Network error")).toBeInTheDocument()
      })

      // Dialog is open again
      expect(screen.getByText("Upload Session Transcript")).toBeInTheDocument()
    })

    it("allows retry after error (onSuccess path)", async () => {
      const user = userEvent.setup()
      const onSuccess = vi.fn()

      vi.mocked(sessionsApi.uploadSession)
        .mockRejectedValueOnce(new Error("Upload failed"))
        .mockResolvedValue(mockSession)

      render(<UploadTranscriptDialog onSuccess={onSuccess} />, { wrapper: createWrapper() })

      await user.click(screen.getByText("Upload Session"))

      await waitFor(() => {
        expect(screen.getByText("Select a client...")).toBeInTheDocument()
      })

      // Select patient
      const selectTrigger = screen.getByRole("combobox", { name: /Client/ })
      await user.click(selectTrigger)
      const doeJaneOptions = await screen.findAllByText("Doe, Jane")
      await user.click(doeJaneOptions[doeJaneOptions.length - 1])

      // Fill date
      const dateInput = screen.getByLabelText(/Session Date/)
      await user.type(dateInput, "2024-01-15T14:30")

      // Upload file
      const file = new File(["Test"], "transcript.txt", { type: "text/plain" })

      const fileInput = screen.getByLabelText(/Transcript File/)
      await user.upload(fileInput, file)

      // Submit (fails)
      await user.click(screen.getByText("Upload & Draft Note"))

      await waitFor(() => {
        expect(screen.getByText("Upload failed")).toBeInTheDocument()
      })

      // Retry
      await user.click(screen.getByText("Upload & Draft Note"))

      await waitFor(() => {
        expect(onSuccess).toHaveBeenCalledWith(mockSession)
      })
    })

    it("closes the dialog and shows no inline error when the failure was already handled externally", async () => {
      const user = userEvent.setup()
      const onSuccess = vi.fn()

      const handledError = new ApiError("BLOCKED", "Blocked")
      handledError.handledExternally = true
      vi.mocked(sessionsApi.uploadSession).mockRejectedValue(handledError)

      render(<UploadTranscriptDialog onSuccess={onSuccess} />, { wrapper: createWrapper() })

      await user.click(screen.getByText("Upload Session"))

      await waitFor(() => {
        expect(screen.getByText("Select a client...")).toBeInTheDocument()
      })

      const selectTrigger = screen.getByRole("combobox", { name: /Client/ })
      await user.click(selectTrigger)
      const doeJaneOptions = await screen.findAllByText("Doe, Jane")
      await user.click(doeJaneOptions[doeJaneOptions.length - 1])

      const dateInput = screen.getByLabelText(/Session Date/)
      await user.type(dateInput, "2024-01-15T14:30")

      const file = new File(["Test"], "transcript.txt", { type: "text/plain" })
      const fileInput = screen.getByLabelText(/Transcript File/)
      await user.upload(fileInput, file)

      await user.click(screen.getByText("Upload & Draft Note"))

      await waitFor(() => {
        expect(screen.queryByText("Upload Session Transcript")).not.toBeInTheDocument()
      })

      expect(screen.queryByText("Blocked")).not.toBeInTheDocument()
    })

    it("leaves the dialog closed with no inline error when a fire-and-forget upload fails after external handling", async () => {
      const user = userEvent.setup()

      const handledError = new ApiError("BLOCKED", "Blocked")
      handledError.handledExternally = true
      vi.mocked(sessionsApi.uploadSession).mockRejectedValue(handledError)

      render(<UploadTranscriptDialog />, { wrapper: createWrapper() })

      await user.click(screen.getByText("Upload Session"))

      await waitFor(() => {
        expect(screen.getByText("Select a client...")).toBeInTheDocument()
      })

      const selectTrigger = screen.getByRole("combobox", { name: /Client/ })
      await user.click(selectTrigger)
      const doeJaneOptions = await screen.findAllByText("Doe, Jane")
      await user.click(doeJaneOptions[doeJaneOptions.length - 1])

      const dateInput = screen.getByLabelText(/Session Date/)
      await user.type(dateInput, "2024-01-15T14:30")

      const file = new File(["Test content"], "transcript.txt", {
        type: "text/plain",
      })
      const fileInput = screen.getByLabelText(/Transcript File/)
      await user.upload(fileInput, file)

      // Submit — dialog closes immediately, overlay mounts
      await user.click(screen.getByText("Upload & Draft Note"))

      await waitFor(() => {
        expect(screen.queryByText("Pablo is writing your note")).not.toBeInTheDocument()
      })

      // Unlike an unhandled failure, the dialog must not re-open with error copy
      expect(screen.queryByText("Upload Session Transcript")).not.toBeInTheDocument()
      expect(screen.queryByText("Blocked")).not.toBeInTheDocument()
    })
  })

  describe("Edge Cases", () => {
    it("handles missing patients data gracefully", async () => {
      vi.mocked(patientsApi.listPatients).mockResolvedValue({
        data: [],
        total: 0,
        page: 1,
        page_size: 50,
      })

      const user = userEvent.setup()
      render(<UploadTranscriptDialog />, { wrapper: createWrapper() })

      await user.click(screen.getByText("Upload Session"))

      await waitFor(() => {
        expect(screen.getByText("Select a client...")).toBeInTheDocument()
      })

      const selectTrigger = screen.getByRole("combobox", { name: /Client/ })
      await user.click(selectTrigger)

      await waitFor(() => {
        const options = screen.queryAllByRole("option")
        expect(options).toHaveLength(0)
      })
    })

    it("applies custom className to dialog content", async () => {
      render(
        <UploadTranscriptDialog className="custom-test-class" />,
        { wrapper: createWrapper() }
      )

      fireEvent.click(screen.getByText("Upload Session"))

      await waitFor(() => {
        const content = document.querySelector(".custom-test-class")
        expect(content).toBeInTheDocument()
      })
    })

    it("parses VTT file correctly", async () => {
      const user = userEvent.setup()
      const onSuccess = vi.fn()

      vi.mocked(sessionsApi.uploadSession).mockResolvedValue(mockSession)

      render(<UploadTranscriptDialog onSuccess={onSuccess} />, {
        wrapper: createWrapper(),
      })

      await user.click(screen.getByText("Upload Session"))

      // Fill form
      const selectTrigger = screen.getByRole("combobox", { name: /Client/ })
      await user.click(selectTrigger)
      const doeJaneOptions = await screen.findAllByText("Doe, Jane")
      await user.click(doeJaneOptions[doeJaneOptions.length - 1])

      const dateInput = screen.getByLabelText(/Session Date/)
      await user.type(dateInput, "2024-01-15T14:30")

      // Upload VTT file
      const file = new File(
        ["WEBVTT\n\n00:00:00.000 --> 00:00:05.000\nTest content"],
        "transcript.vtt",
        { type: "text/vtt" }
      )

      const fileInput = screen.getByLabelText(/Transcript File/)
      await user.upload(fileInput, file)

      await user.click(screen.getByText("Upload & Draft Note"))

      await waitFor(() => {
        expect(sessionsApi.uploadSession).toHaveBeenCalledWith(
          "patient-1",
          expect.objectContaining({
            transcript: expect.objectContaining({
              format: "vtt",
            }),
          }),
          undefined
        )
      })
    })
  })

  describe("Patient-locked (chart context)", () => {
    it("hides the patient picker when patientId is provided", () => {
      render(
        <UploadTranscriptDialog patientId="patient-1" open onOpenChange={() => {}} />,
        { wrapper: createWrapper() }
      )

      expect(screen.getByText("Upload Session Transcript")).toBeInTheDocument()
      expect(screen.queryByRole("combobox", { name: /Client/ })).not.toBeInTheDocument()
    })

    it("renders no default trigger when controlled", () => {
      render(
        <UploadTranscriptDialog
          patientId="patient-1"
          open={false}
          onOpenChange={() => {}}
        />,
        { wrapper: createWrapper() }
      )

      expect(screen.queryByText("Upload Session")).not.toBeInTheDocument()
    })

    it("uploads against the pre-filled patient without picking one", async () => {
      const user = userEvent.setup()
      vi.mocked(sessionsApi.uploadSession).mockResolvedValue(mockSession)

      render(
        <UploadTranscriptDialog patientId="patient-1" open onOpenChange={() => {}} />,
        { wrapper: createWrapper() }
      )

      const dateInput = screen.getByLabelText(/Session Date/)
      await user.type(dateInput, "2024-01-15T14:30")

      const file = new File(
        ["WEBVTT\n\n00:00:00.000 --> 00:00:05.000\nTest content"],
        "transcript.vtt",
        { type: "text/vtt" }
      )
      const fileInput = screen.getByLabelText(/Transcript File/)
      await user.upload(fileInput, file)

      await user.click(screen.getByText("Upload & Draft Note"))

      await waitFor(() => {
        expect(sessionsApi.uploadSession).toHaveBeenCalledWith(
          "patient-1",
          expect.objectContaining({ patient_id: "patient-1" }),
          undefined
        )
      })
    })
  })

  describe("Note type", () => {
    const fillForm = async (user: ReturnType<typeof userEvent.setup>) => {
      await user.type(screen.getByLabelText(/Session Date/), "2024-01-15T14:30")
      const file = new File(["WEBVTT\n\nTest content"], "transcript.vtt", { type: "text/vtt" })
      await user.upload(screen.getByLabelText(/Transcript File/), file)
    }

    const renderInChart = () =>
      render(
        <UploadTranscriptDialog
          patientId="patient-1"
          open
          onOpenChange={() => {}}
          onSuccess={() => {}}
        />,
        { wrapper: createWrapper() },
      )

    const pickType = async (user: ReturnType<typeof userEvent.setup>, label: string) => {
      await user.click(screen.getByRole("combobox", { name: "Note type" }))
      await user.click(await screen.findByRole("option", { name: label }))
    }

    it("defaults to SOAP and offers only types a transcript can be drafted as", async () => {
      // Catches the picker offering a hand-written or patient-level type that
      // the server refuses, or starting on something other than SOAP.
      const user = userEvent.setup()
      renderInChart()

      const picker = screen.getByRole("combobox", { name: "Note type" })
      expect(picker).toHaveTextContent("SOAP")
      await user.click(picker)
      const options = (await screen.findAllByRole("option")).map((o) => o.textContent)
      expect(options).toEqual(["SOAP", "Psychiatric follow-up", "DAP"])
    })

    it("sends the chosen type with its inputs, and asks for a required one first", async () => {
      // Catches the choice never reaching the upload (every transcript drafts
      // SOAP), and a follow-up being sent without its place of service.
      const user = userEvent.setup()
      vi.mocked(sessionsApi.uploadSession).mockResolvedValue(mockSession)
      renderInChart()
      await fillForm(user)

      await pickType(user, "Psychiatric follow-up")
      // The MDM choices are made at review, beside the note.
      expect(screen.queryByRole("combobox", { name: "Risk" })).not.toBeInTheDocument()

      await user.click(screen.getByText("Upload & Draft Note"))
      expect(await screen.findByText("Place of service is required")).toBeInTheDocument()
      expect(sessionsApi.uploadSession).not.toHaveBeenCalled()

      await user.click(screen.getByRole("combobox", { name: "Place of service" }))
      await user.click(await screen.findByRole("option", { name: "In office" }))
      await user.click(screen.getByText("Upload & Draft Note"))

      await waitFor(() => {
        expect(sessionsApi.uploadSession).toHaveBeenCalledWith(
          "patient-1",
          expect.objectContaining({
            note_type: "psychiatric_follow_up",
            note_inputs: { place_of_service: "In office" },
          }),
          undefined,
        )
      })
    })

    it("sends no type when SOAP is left as is", async () => {
      // Catches the default changing the request every existing caller sends.
      const user = userEvent.setup()
      vi.mocked(sessionsApi.uploadSession).mockResolvedValue(mockSession)
      renderInChart()
      await fillForm(user)

      await user.click(screen.getByText("Upload & Draft Note"))

      await waitFor(() => expect(sessionsApi.uploadSession).toHaveBeenCalled())
      const sent = vi.mocked(sessionsApi.uploadSession).mock.calls[0][1]
      expect(sent).not.toHaveProperty("note_type")
      expect(sent).not.toHaveProperty("note_inputs")
    })

    it("explains a locked type instead of choosing it", async () => {
      // Catches a locked type being selected and refused by the server after
      // the upload, as the blank-note path already avoids.
      const user = userEvent.setup()
      renderInChart()

      await pickType(user, "DAP")

      expect(mockShowToast).toHaveBeenCalledWith(
        "DAP is a Practice tier note format. Upgrade your subscription to enable it.",
        "info",
      )
      expect(screen.getByRole("combobox", { name: "Note type" })).toHaveTextContent("SOAP")
    })
  })
})
