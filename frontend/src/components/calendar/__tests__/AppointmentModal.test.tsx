// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { afterEach, beforeEach, describe, it, expect, vi } from "vitest"
import { act, render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { AppointmentModal } from "../AppointmentModal"
import { SessionTypeField } from "../SessionTypeField"
import type { UserPreferences } from "@/lib/api/users"
import type { AppointmentResponse } from "@/types/scheduling"
import type { PatientListParams } from "@/types/patients"
import { ApiError } from "@/lib/api/client"

const {
  mockCreate,
  mockCreateRecurring,
  mockUpdate,
  mockCancel,
  mockEditSeries,
  mockCancelSeries,
  mockUsePatientList,
  mockCheckConflicts,
  mockDeleteRule,
  mockUpdateRule,
  mockListProviders,
  mockUpdatePreferences,
  mockGetZoomAuthUrl,
} = vi.hoisted(() => ({
  mockListProviders: vi.fn(),
  mockUpdatePreferences: vi.fn(),
  mockGetZoomAuthUrl: vi.fn(),
  mockCreate: vi.fn(),
  mockCreateRecurring: vi.fn(),
  mockUpdate: vi.fn(),
  mockCancel: vi.fn(),
  mockEditSeries: vi.fn(),
  mockCancelSeries: vi.fn(),
  mockUsePatientList: vi.fn(),
  mockCheckConflicts: vi.fn(),
  mockDeleteRule: vi.fn(),
  mockUpdateRule: vi.fn(),
}))

// p3 only turns up once a search is in flight, standing in for a patient
// past the roster's default (unfiltered) first page.
const ALL_PATIENTS = [
  { id: "p1", first_name: "Jane", last_name: "Doe" },
  { id: "p2", first_name: "John", last_name: "Smith" },
  { id: "p3", first_name: "Priya", last_name: "Nguyen" },
]

vi.mock("@/hooks/usePatients", () => ({
  usePatientList: (params?: PatientListParams) => mockUsePatientList(params),
}))

vi.mock("@/hooks/useAppointments", () => ({
  useCreateAppointment: () => ({ mutate: mockCreate, isPending: false }),
  useCreateRecurringAppointment: () => ({ mutate: mockCreateRecurring, isPending: false }),
  useUpdateAppointment: () => ({ mutate: mockUpdate, isPending: false }),
  useCancelAppointment: () => ({ mutate: mockCancel, isPending: false }),
  useEditAppointmentSeries: () => ({ mutate: mockEditSeries, isPending: false }),
  useCancelAppointmentSeries: () => ({ mutate: mockCancelSeries, isPending: false }),
}))

// The slot picker asks for free slots; the save path asks the same engine
// about the one window the therapist actually chose. Both run through this
// module, and the rule mutations are here so a test can assert the override
// path never reaches one.
vi.mock("@/hooks/useAvailability", () => ({
  useFreeSlots: () => ({ data: undefined, isLoading: false }),
  useCheckConflicts: () => ({ mutateAsync: mockCheckConflicts, isPending: false }),
  useDeleteAvailabilityRule: () => ({ mutate: mockDeleteRule, isPending: false }),
  useUpdateAvailabilityRule: () => ({ mutate: mockUpdateRule, isPending: false }),
}))

vi.mock("@/hooks/useNoteTypes", () => ({
  useNoteTypes: () => ({
    data: {
      note_types: [
        {
          key: "soap",
          label: "SOAP",
          description: "Subjective / Objective / Assessment / Plan",
          tier: "core",
          context: "session",
          sections: [],
        },
        {
          key: "narrative",
          label: "Narrative",
          description: "Free-form narrative note",
          tier: "core",
          context: "session",
          sections: [],
        },
        {
          key: "custom.interview_coach",
          label: "Interview Coach",
          description: "Practice-defined",
          tier: "extension",
          context: "session",
          sections: [],
          version: 2,
          inputs: [
            {
              key: "role",
              label: "Role",
              kind: "choice",
              options: ["Engineer", "Designer"],
              required: true,
            },
            { key: "company", label: "Company", kind: "text", options: [], required: false },
          ],
        },
        {
          key: "treatment_plan",
          label: "Treatment Plan",
          description: "Patient-level plan",
          tier: "extension",
          context: "patient",
          sections: [],
        },
      ],
    },
  }),
}))

vi.mock("@/lib/api/telehealth", () => ({
  // A test that never set an answer gets the deployment with nothing connected.
  listTelehealthProviders: () => mockListProviders() ?? Promise.resolve(NOTHING_CONNECTED),
  getZoomAuthUrl: (uri: string) => mockGetZoomAuthUrl(uri),
  ZOOM_RETURN_PATH: "/dashboard/settings/sessions",
}))

vi.mock("@/hooks/usePreferences", () => ({
  useUpdatePreferences: () => ({ mutate: mockUpdatePreferences, isPending: false }),
}))

/** What GET /telehealth/providers answers; `connected` per service id. */
function providersAnswer(
  connected: Record<string, boolean>,
  defaultProvider: string | null,
  zoomApp = false,
) {
  const names: Record<string, string> = {
    google_meet: "Google Meet",
    zoom: "Zoom",
    manual: "A link I'll paste in",
  }
  return {
    providers: Object.entries(connected).map(([id, isConnected]) => ({
      id,
      display_name: names[id] ?? id,
      connected: isConnected,
    })),
    default_provider: defaultProvider,
    room_url: null,
    zoom_room_url: null,
    zoom_app: zoomApp,
    join_window_before_minutes: 10,
  }
}

const MEET_DEFAULT = providersAnswer({ google_meet: true, zoom: true, manual: true }, "google_meet")
const NOTHING_CONNECTED = providersAnswer({ google_meet: false, manual: true }, null)

// The editor's own gates and save are tested in VisitCodesEditor.test.tsx.
vi.mock("@/components/billing/VisitCodesEditor", () => ({
  VisitCodesSection: ({ appointment }: { appointment: AppointmentResponse }) => (
    <div data-testid="visit-codes-section">{appointment.id}</div>
  ),
}))

vi.mock("@/lib/config", () => ({
  useConfig: () => ({ dataMode: "api" }),
}))

const baseAppointment: AppointmentResponse = {
  id: "a1",
  user_id: "u1",
  patient_id: "p1",
  title: "Old Title",
  start_at: "2026-03-20T10:00:00Z",
  end_at: "2026-03-20T10:50:00Z",
  duration_minutes: 50,
  status: "confirmed",
  session_type: "individual",
  video_link: null,
  video_platform: null,
  notes: null,
  note_type: "soap",
  recurrence_rule: null,
  recurring_appointment_id: null,
  recurrence_index: null,
  is_exception: false,
  google_event_id: null,
  google_sync_status: null,
  session_id: null,
  created_at: "2026-03-20T09:00:00Z",
  updated_at: null,
}

const recurringAppointment: AppointmentResponse = {
  ...baseAppointment,
  id: "a2",
  recurring_appointment_id: "series-1",
}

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

const NO_CONFLICTS = { conflicts: [], has_hard_conflicts: false, configured: true }

const HARD_FRIDAY = {
  conflicts: [
    {
      rule_type: "block_day_of_week" as const,
      enforcement: "hard" as const,
      message: "Day of week 4 is blocked",
    },
  ],
  has_hard_conflicts: true,
  configured: true,
}

const SOFT_FRIDAY = {
  conflicts: [
    {
      rule_type: "block_day_of_week" as const,
      enforcement: "soft" as const,
      message: "Day of week 4 is blocked",
    },
  ],
  has_hard_conflicts: false,
  configured: true,
}

describe("AppointmentModal", () => {
  beforeEach(() => {
    mockCheckConflicts.mockResolvedValue(NO_CONFLICTS)
    mockUsePatientList.mockImplementation((params?: PatientListParams) => {
      const search = params?.search?.toLowerCase()
      if (search) {
        const data = ALL_PATIENTS.filter((p) =>
          `${p.first_name} ${p.last_name}`.toLowerCase().includes(search),
        )
        return { data: { data, total: data.length, page: 1, page_size: data.length } }
      }
      const data = ALL_PATIENTS.slice(0, 2)
      return { data: { data, total: ALL_PATIENTS.length, page: 1, page_size: 2 } }
    })
  })

  afterEach(() => {
    vi.clearAllMocks()
  })

  it("renders the new-appointment header when no appointment provided", () => {
    render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })
    expect(screen.getByText("New appointment")).toBeInTheDocument()
  })

  it("renders the edit-appointment header when an appointment is provided", () => {
    render(<AppointmentModal open onClose={vi.fn()} appointment={baseAppointment} />, {
      wrapper: createWrapper(),
    })
    expect(screen.getByText("Edit appointment")).toBeInTheDocument()
  })

  it("renders the fast-path field labels", () => {
    render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })
    expect(screen.getByText("Client")).toBeInTheDocument()
    expect(screen.getByText("When")).toBeInTheDocument()
    expect(screen.getByText("Length")).toBeInTheDocument()
    expect(screen.getByText("Session type")).toBeInTheDocument()
  })

  it("does not render a primary Title field (title is a tucked-away caption)", () => {
    render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })
    // No patient chosen yet => no title caption either.
    expect(screen.queryByText(/^Title:/)).not.toBeInTheDocument()
  })

  it("disables the Schedule button until a patient is chosen", () => {
    render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })
    expect(screen.getByRole("button", { name: "Schedule" })).toBeDisabled()
  })

  it("offers quick-pick length chips with 45 selected by default", () => {
    render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })
    for (const min of [30, 45, 50, 60, 90]) {
      expect(screen.getByRole("button", { name: `${min} min` })).toBeInTheDocument()
    }
    expect(screen.getByRole("button", { name: "45 min" })).toHaveAttribute(
      "aria-pressed",
      "true",
    )
  })

  it("uses the preference default duration as the selected chip", () => {
    const prefs = { default_duration_minutes: 60 } as UserPreferences
    render(<AppointmentModal open onClose={vi.fn()} preferences={prefs} />, {
      wrapper: createWrapper(),
    })
    expect(screen.getByRole("button", { name: "60 min" })).toHaveAttribute(
      "aria-pressed",
      "true",
    )
  })

  it("lets the user pick a different length chip", async () => {
    const user = userEvent.setup()
    render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })
    await user.click(screen.getByRole("button", { name: "30 min" }))
    expect(screen.getByRole("button", { name: "30 min" })).toHaveAttribute(
      "aria-pressed",
      "true",
    )
  })

  it("adds a custom length chip and selects it", async () => {
    const user = userEvent.setup()
    render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })
    await user.click(screen.getByRole("button", { name: /add/i }))
    const input = screen.getByLabelText("Custom length")
    await user.type(input, "25{Enter}")
    expect(screen.getByRole("button", { name: "25 min" })).toHaveAttribute(
      "aria-pressed",
      "true",
    )
  })

  it("renders a Session type segmented control with Individual checked", () => {
    render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })
    const group = screen.getByRole("radiogroup", { name: /session type/i })
    expect(within(group).getByRole("radio", { name: "Individual" })).toHaveAttribute(
      "aria-checked",
      "true",
    )
  })

  it("sends a group to Groups instead of booking one client as a group", async () => {
    const user = userEvent.setup()
    render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })
    const types = screen.getByRole("radiogroup", { name: /session type/i })
    expect(within(types).queryByRole("radio", { name: "Group" })).not.toBeInTheDocument()
    expect(screen.getByRole("link", { name: "set it up in Groups" })).toHaveAttribute(
      "href",
      "/dashboard/groups/new",
    )

    // Couples keeps its own line in that place.
    await user.click(within(types).getByRole("radio", { name: "Couples" }))
    expect(
      screen.getByText("Book the second person as their own appointment at this time."),
    ).toBeInTheDocument()
    expect(screen.queryByRole("link", { name: "set it up in Groups" })).not.toBeInTheDocument()
  })

  it("keeps Group on an appointment booked that way before", () => {
    render(<SessionTypeField sessionType="group" onChange={vi.fn()} />)
    expect(screen.getByRole("radio", { name: "Group" })).toHaveAttribute("aria-checked", "true")
  })

  it("tucks note type and notes behind More options", async () => {
    const user = userEvent.setup()
    render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })
    expect(screen.queryByLabelText("Notes")).not.toBeInTheDocument()
    await user.click(screen.getByRole("button", { name: /more options/i }))
    expect(screen.getByRole("combobox", { name: /note type/i })).toBeInTheDocument()
    expect(screen.getByLabelText("Notes")).toBeInTheDocument()
  })

  it("auto-expands More options in edit mode when notes exist", () => {
    render(
      <AppointmentModal
        open
        onClose={vi.fn()}
        appointment={{ ...baseAppointment, notes: "prior note" }}
      />,
      { wrapper: createWrapper() },
    )
    expect(screen.getByLabelText("Notes")).toBeInTheDocument()
  })

  it("adds a non-standard edit duration to the chip list, pre-selected", () => {
    render(
      <AppointmentModal
        open
        onClose={vi.fn()}
        appointment={{ ...baseAppointment, duration_minutes: 75 }}
      />,
      { wrapper: createWrapper() },
    )
    expect(screen.getByRole("button", { name: "75 min" })).toHaveAttribute(
      "aria-pressed",
      "true",
    )
  })

  it("shows the destructive Cancel appointment action only in edit mode", () => {
    const { rerender } = render(<AppointmentModal open onClose={vi.fn()} />, {
      wrapper: createWrapper(),
    })
    expect(
      screen.queryByRole("button", { name: /cancel appointment/i }),
    ).not.toBeInTheDocument()
    rerender(<AppointmentModal open onClose={vi.fn()} appointment={baseAppointment} />)
    expect(
      screen.getByRole("button", { name: /cancel appointment/i }),
    ).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Save changes" })).toBeInTheDocument()
  })

  it("offers the visit's billing codes only on an appointment that exists", () => {
    const { rerender } = render(<AppointmentModal open onClose={vi.fn()} />, {
      wrapper: createWrapper(),
    })
    expect(screen.queryByTestId("visit-codes-section")).not.toBeInTheDocument()
    rerender(<AppointmentModal open onClose={vi.fn()} appointment={baseAppointment} />)
    expect(screen.getByTestId("visit-codes-section")).toHaveTextContent("a1")
  })

  it("calls onClose when the secondary footer button is clicked", async () => {
    const onClose = vi.fn()
    const user = userEvent.setup()
    render(<AppointmentModal open onClose={onClose} />, { wrapper: createWrapper() })
    await user.click(screen.getByRole("button", { name: "Cancel" }))
    expect(onClose).toHaveBeenCalled()
  })

  it("does not render when closed", () => {
    render(<AppointmentModal open={false} onClose={vi.fn()} />, {
      wrapper: createWrapper(),
    })
    expect(screen.queryByText("New appointment")).not.toBeInTheDocument()
  })

  describe("Auto-title caption", () => {
    it("auto-generates the title caption when a patient is selected", async () => {
      const user = userEvent.setup()
      render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })

      const patientTrigger = screen.getByRole("combobox", { name: /client/i })
      await user.click(patientTrigger)
      await user.click(screen.getByRole("option", { name: /Doe, Jane/i }))

      expect(screen.getByText("Jane Doe — Individual")).toBeInTheDocument()
    })

    it("lets the user override the title and reset it back to auto", async () => {
      const user = userEvent.setup()
      render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })

      const patientTrigger = screen.getByRole("combobox", { name: /client/i })
      await user.click(patientTrigger)
      await user.click(screen.getByRole("option", { name: /Doe, Jane/i }))

      await user.click(screen.getByRole("button", { name: "Edit" }))
      const titleInput = screen.getByLabelText("Title") as HTMLInputElement
      await user.clear(titleInput)
      await user.type(titleInput, "Custom Title")
      expect(titleInput.value).toBe("Custom Title")

      // Blur out of the inline editor to commit the override.
      await user.tab()
      expect(screen.getByText("Custom Title")).toBeInTheDocument()

      await user.click(screen.getByRole("button", { name: "reset" }))
      expect(screen.getByText("Jane Doe — Individual")).toBeInTheDocument()
    })

    it("finds and books a patient that only turns up via search, outside the first page", async () => {
      const user = userEvent.setup()
      render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })

      const patientTrigger = screen.getByRole("combobox", { name: /client/i })
      await user.click(patientTrigger)
      expect(screen.queryByRole("option", { name: /Nguyen, Priya/i })).not.toBeInTheDocument()

      await user.type(patientTrigger, "priya")
      await waitFor(() => {
        expect(screen.getByRole("option", { name: /Nguyen, Priya/i })).toBeInTheDocument()
      })
      await user.click(screen.getByRole("option", { name: /Nguyen, Priya/i }))

      expect(screen.getByText("Priya Nguyen — Individual")).toBeInTheDocument()

      await user.click(screen.getByRole("button", { name: "Schedule" }))
      expect(mockCreate).toHaveBeenCalledTimes(1)
      expect(mockCreate.mock.calls[0][0]).toMatchObject({ patient_id: "p3" })
    })
  })

  describe("Truncated roster hint", () => {
    it("shows a count hint when the roster exceeds the loaded page and the query is empty", async () => {
      const user = userEvent.setup()
      render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })

      const patientTrigger = screen.getByRole("combobox", { name: /client/i })
      await user.click(patientTrigger)

      expect(screen.getByText("Showing first 2 of 3 — type to search")).toBeInTheDocument()
      const options = screen.getAllByRole("option")
      expect(options).toHaveLength(2)
    })

    it("hides the hint once the user starts searching", async () => {
      const user = userEvent.setup()
      render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })

      const patientTrigger = screen.getByRole("combobox", { name: /client/i })
      await user.click(patientTrigger)
      await user.type(patientTrigger, "priya")

      await waitFor(() => {
        expect(screen.getByRole("option", { name: /Nguyen, Priya/i })).toBeInTheDocument()
      })
      expect(screen.queryByText(/Showing first/i)).not.toBeInTheDocument()
    })

    it("does not show the hint when the roster fits within the loaded page", async () => {
      mockUsePatientList.mockReturnValue({
        data: { data: ALL_PATIENTS, total: ALL_PATIENTS.length, page: 1, page_size: 100 },
      })
      const user = userEvent.setup()
      render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })

      const patientTrigger = screen.getByRole("combobox", { name: /client/i })
      await user.click(patientTrigger)

      expect(screen.queryByText(/Showing first/i)).not.toBeInTheDocument()
    })
  })

  describe("Note type picker", () => {
    it("defaults to SOAP and lets the user pick another", async () => {
      const user = userEvent.setup()
      render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })
      await user.click(screen.getByRole("button", { name: /more options/i }))
      const trigger = screen.getByRole("combobox", { name: /note type/i })
      expect(trigger).toHaveTextContent("SOAP")
      await user.click(trigger)
      await user.click(screen.getByRole("option", { name: /narrative/i }))
      expect(trigger).toHaveTextContent("Narrative")
    })

    it("submits the selected note type when creating an appointment", async () => {
      const user = userEvent.setup()
      render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })
      const patientTrigger = screen.getByRole("combobox", { name: /client/i })
      await user.click(patientTrigger)
      await user.click(screen.getByRole("option", { name: /Doe, Jane/i }))
      await user.click(screen.getByRole("button", { name: /more options/i }))
      await user.click(screen.getByRole("combobox", { name: /note type/i }))
      await user.click(screen.getByRole("option", { name: /narrative/i }))
      await user.click(screen.getByRole("button", { name: "Schedule" }))

      expect(mockCreate).toHaveBeenCalledTimes(1)
      expect(mockCreate.mock.calls[0][0]).toMatchObject({ note_type: "narrative" })
    })

    it("pre-selects the note type stored on the appointment when editing", async () => {
      render(
        <AppointmentModal
          open
          onClose={vi.fn()}
          appointment={{ ...baseAppointment, note_type: "narrative" }}
        />,
        { wrapper: createWrapper() },
      )
      const user = userEvent.setup()
      await user.click(screen.getByRole("button", { name: /more options/i }))
      expect(screen.getByRole("combobox", { name: /note type/i })).toHaveTextContent("Narrative")

      await user.click(screen.getByRole("button", { name: "Save changes" }))
      expect(mockUpdate).toHaveBeenCalledTimes(1)
      expect(mockUpdate.mock.calls[0][0].data).toMatchObject({ note_type: "narrative" })
    })

    it("lists only session note types", async () => {
      const user = userEvent.setup()
      render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })
      await user.click(screen.getByRole("button", { name: /more options/i }))
      await user.click(screen.getByRole("combobox", { name: /note type/i }))
      expect(screen.getByRole("option", { name: "Interview Coach" })).toBeInTheDocument()
      expect(screen.queryByRole("option", { name: "Treatment Plan" })).not.toBeInTheDocument()
    })
  })

  describe("Note inputs", () => {
    async function pickPatientAndCoachType(user: ReturnType<typeof userEvent.setup>) {
      await user.click(screen.getByRole("combobox", { name: /client/i }))
      await user.click(screen.getByRole("option", { name: /Doe, Jane/i }))
      await user.click(screen.getByRole("button", { name: /more options/i }))
      await user.click(screen.getByRole("combobox", { name: /note type/i }))
      await user.click(screen.getByRole("option", { name: "Interview Coach" }))
    }

    it("shows no inputs for a type that declares none", async () => {
      const user = userEvent.setup()
      render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })
      await user.click(screen.getByRole("button", { name: /more options/i }))
      expect(screen.queryByRole("combobox", { name: "Role" })).not.toBeInTheDocument()
    })

    it("renders the declared inputs and submits them as note_inputs", async () => {
      const user = userEvent.setup()
      render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })
      await pickPatientAndCoachType(user)

      // The required choice has to be made before the booking can be saved.
      expect(screen.getByRole("button", { name: "Schedule" })).toBeDisabled()
      await user.click(screen.getByRole("combobox", { name: "Role" }))
      expect(screen.getByRole("option", { name: "Designer" })).toBeInTheDocument()
      await user.click(screen.getByRole("option", { name: "Engineer" }))
      await user.type(screen.getByRole("textbox", { name: "Company" }), "  Acme ")
      await user.click(screen.getByRole("button", { name: "Schedule" }))

      expect(mockCreate).toHaveBeenCalledTimes(1)
      expect(mockCreate.mock.calls[0][0]).toMatchObject({
        note_type: "custom.interview_coach",
        note_inputs: { role: "Engineer", company: "Acme" },
      })
    })

    it("clears the inputs when the note type changes", async () => {
      const user = userEvent.setup()
      render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })
      await pickPatientAndCoachType(user)
      await user.type(screen.getByRole("textbox", { name: "Company" }), "Acme")

      await user.click(screen.getByRole("combobox", { name: /note type/i }))
      await user.click(screen.getByRole("option", { name: /narrative/i }))
      await user.click(screen.getByRole("combobox", { name: /note type/i }))
      await user.click(screen.getByRole("option", { name: "Interview Coach" }))
      expect(screen.getByRole("textbox", { name: "Company" })).toHaveValue("")
    })

    it("pre-fills the inputs stored on the appointment when editing", async () => {
      const user = userEvent.setup()
      render(
        <AppointmentModal
          open
          onClose={vi.fn()}
          appointment={{
            ...baseAppointment,
            note_type: "custom.interview_coach",
            note_inputs: { role: "Designer" },
          }}
        />,
        { wrapper: createWrapper() },
      )
      expect(screen.getByRole("combobox", { name: "Role" })).toHaveTextContent("Designer")

      await user.click(screen.getByRole("button", { name: "Save changes" }))
      expect(mockUpdate.mock.calls[0][0].data).toMatchObject({
        note_inputs: { role: "Designer" },
      })
    })

    it("clears stored inputs when the appointment moves to a type without any", async () => {
      const user = userEvent.setup()
      render(
        <AppointmentModal
          open
          onClose={vi.fn()}
          appointment={{
            ...baseAppointment,
            note_type: "custom.interview_coach",
            note_inputs: { role: "Designer" },
          }}
        />,
        { wrapper: createWrapper() },
      )
      await user.click(screen.getByRole("combobox", { name: /note type/i }))
      await user.click(screen.getByRole("option", { name: /narrative/i }))
      await user.click(screen.getByRole("button", { name: "Save changes" }))
      expect(mockUpdate.mock.calls[0][0].data).toMatchObject({
        note_type: "narrative",
        note_inputs: {},
      })
    })

    it("says so when the server rejects the inputs", async () => {
      mockCreate.mockImplementation((_payload, options?: { onError?: (e: Error) => void }) => {
        options?.onError?.(
          new ApiError("INVALID_NOTE_INPUTS", "'Manager' is not an option for 'role'", {}, 400),
        )
      })
      const user = userEvent.setup()
      const onClose = vi.fn()
      render(<AppointmentModal open onClose={onClose} />, { wrapper: createWrapper() })
      await pickPatientAndCoachType(user)
      await user.click(screen.getByRole("combobox", { name: "Role" }))
      await user.click(screen.getByRole("option", { name: "Engineer" }))
      await user.click(screen.getByRole("button", { name: "Schedule" }))

      expect(await screen.findByRole("alert")).toHaveTextContent(
        "These note details weren't accepted. Check them and try again.",
      )
      expect(onClose).not.toHaveBeenCalled()
    })

    it("collects no inputs, and requires none, while booking a series", async () => {
      const user = userEvent.setup()
      render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })
      await pickPatientAndCoachType(user)
      expect(screen.getByRole("combobox", { name: "Role" })).toBeInTheDocument()

      await user.click(screen.getByRole("radio", { name: "Weekly" }))
      expect(screen.queryByRole("combobox", { name: "Role" })).not.toBeInTheDocument()
      expect(
        screen.getByText("You can add note details to each session once the series is booked."),
      ).toBeInTheDocument()

      await user.click(screen.getByRole("button", { name: "Schedule" }))
      expect(mockCreateRecurring).toHaveBeenCalledTimes(1)
      expect(mockCreateRecurring.mock.calls[0][0]).not.toHaveProperty("note_inputs")
      expect(mockCreateRecurring.mock.calls[0][0]).toMatchObject({
        note_type: "custom.interview_coach",
      })
    })

    it("leaves inputs out of a whole-series edit", async () => {
      const user = userEvent.setup()
      render(
        <AppointmentModal
          open
          onClose={vi.fn()}
          appointment={{
            ...recurringAppointment,
            note_type: "custom.interview_coach",
            note_inputs: { role: "Designer" },
          }}
        />,
        { wrapper: createWrapper() },
      )
      await user.click(screen.getByRole("radio", { name: /this and future sessions/i }))
      await user.click(screen.getByRole("button", { name: "Save changes" }))
      expect(mockEditSeries).toHaveBeenCalledTimes(1)
      expect(mockEditSeries.mock.calls[0][0].data).not.toHaveProperty("note_inputs")
    })
  })

  describe("Video platform default", () => {
    it("carries the user's default video platform onto a new telehealth appointment", async () => {
      const user = userEvent.setup()
      const prefs = { default_video_platform: "google_meet" } as UserPreferences
      render(<AppointmentModal open onClose={vi.fn()} preferences={prefs} />, {
        wrapper: createWrapper(),
      })
      const patientTrigger = screen.getByRole("combobox", { name: /client/i })
      await user.click(patientTrigger)
      await user.click(screen.getByRole("option", { name: /Doe, Jane/i }))
      await user.click(screen.getByRole("radio", { name: "Video" }))
      await user.type(screen.getByLabelText("Video link"), "https://meet.example.com/abc")
      await user.click(screen.getByRole("button", { name: "Schedule" }))

      const [payload] = mockCreate.mock.calls[0]
      expect(payload).toMatchObject({ video_platform: "google_meet" })
    })

    it("leaves the video platform off a new in-person appointment", async () => {
      const user = userEvent.setup()
      const prefs = { default_video_platform: "google_meet" } as UserPreferences
      render(<AppointmentModal open onClose={vi.fn()} preferences={prefs} />, {
        wrapper: createWrapper(),
      })
      await user.click(screen.getByRole("combobox", { name: /client/i }))
      await user.click(screen.getByRole("option", { name: /Doe, Jane/i }))
      await user.click(screen.getByRole("button", { name: "Schedule" }))

      const [payload] = mockCreate.mock.calls[0]
      expect(payload).toMatchObject({ video_platform: null })
    })

    it("leaves the video platform off a new in-person series", async () => {
      const user = userEvent.setup()
      const prefs = { default_video_platform: "zoom" } as UserPreferences
      render(<AppointmentModal open onClose={vi.fn()} preferences={prefs} />, {
        wrapper: createWrapper(),
      })
      await user.click(screen.getByRole("combobox", { name: /client/i }))
      await user.click(screen.getByRole("option", { name: /Doe, Jane/i }))
      await user.click(screen.getByRole("radio", { name: "Weekly" }))
      await user.click(screen.getByRole("button", { name: "Schedule" }))

      expect(mockCreateRecurring.mock.calls[0][0]).toMatchObject({ video_platform: null })
    })

    it("gives an in-person appointment no video platform on edit", async () => {
      const user = userEvent.setup()
      const prefs = { default_video_platform: "google_meet" } as UserPreferences
      render(
        <AppointmentModal
          open
          onClose={vi.fn()}
          appointment={{ ...baseAppointment, place_of_service: "11" }}
          preferences={prefs}
        />,
        { wrapper: createWrapper() },
      )
      await user.click(screen.getByRole("button", { name: "Save changes" }))

      expect(mockUpdate.mock.calls[0][0].data).toMatchObject({ video_platform: null })
    })

    it("gives a telehealth place of service the default on edit", async () => {
      const user = userEvent.setup()
      const prefs = { default_video_platform: "google_meet" } as UserPreferences
      render(
        <AppointmentModal
          open
          onClose={vi.fn()}
          appointment={{ ...baseAppointment, place_of_service: "10" }}
          preferences={prefs}
        />,
        { wrapper: createWrapper() },
      )
      await user.click(screen.getByRole("button", { name: "Save changes" }))

      expect(mockUpdate.mock.calls[0][0].data).toMatchObject({ video_platform: "google_meet" })
    })

    it("keeps an existing appointment's video platform on edit", async () => {
      const user = userEvent.setup()
      const appointment = { ...baseAppointment, video_platform: "zoom" }
      const prefs = { default_video_platform: "google_meet" } as UserPreferences
      render(
        <AppointmentModal open onClose={vi.fn()} appointment={appointment} preferences={prefs} />,
        { wrapper: createWrapper() },
      )
      await user.click(screen.getByRole("button", { name: "Save changes" }))

      expect(mockUpdate.mock.calls[0][0].data).toMatchObject({ video_platform: "zoom" })
    })
  })

  describe("Where the session happens", () => {
    beforeEach(() => {
      mockListProviders.mockResolvedValue(NOTHING_CONNECTED)
    })
    afterEach(() => {
      mockListProviders.mockReset()
    })

    async function pickPatient(user: ReturnType<typeof userEvent.setup>) {
      await user.click(screen.getByRole("combobox", { name: /client/i }))
      await user.click(screen.getByRole("option", { name: /Doe, Jane/i }))
    }
    const where = () => screen.getByRole("radiogroup", { name: "Where" })
    const meetRoom = {
      ...baseAppointment,
      place_of_service: "02",
      provider: "google_meet",
      video_link: "https://meet.google.com/abc-defg-hij",
    }

    it("says the default service adds the link when you save", async () => {
      const user = userEvent.setup()
      mockListProviders.mockResolvedValue(MEET_DEFAULT)
      render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })
      await pickPatient(user)
      await user.click(within(where()).getByRole("radio", { name: "Video" }))

      expect(await screen.findByTestId("video-link-promise")).toHaveTextContent(
        "Google Meet link added when you save",
      )
      await user.click(screen.getByRole("button", { name: "Schedule" }))
      expect(mockCreate.mock.calls[0][0]).toMatchObject({
        place_of_service: "02",
        provider: "google_meet",
        video_link: null,
      })
    })

    it("shows the link and the service that made it on a booked appointment", async () => {
      mockListProviders.mockResolvedValue(MEET_DEFAULT)
      render(<AppointmentModal open onClose={vi.fn()} appointment={meetRoom} />, {
        wrapper: createWrapper(),
      })
      const room = await screen.findByTestId("video-room")
      await waitFor(() => expect(room).toHaveTextContent("Google Meet"))
      expect(room).toHaveTextContent("https://meet.google.com/abc-defg-hij")
    })

    it("moves one appointment to another connected service", async () => {
      const user = userEvent.setup()
      mockListProviders.mockResolvedValue(MEET_DEFAULT)
      render(<AppointmentModal open onClose={vi.fn()} appointment={meetRoom} />, {
        wrapper: createWrapper(),
      })
      await user.click(await screen.findByRole("button", { name: "Change" }))
      const list = screen.getByRole("list", { name: "Video service" })
      // Only what this clinician can use, plus pasting. No Connect Zoom:
      // this deployment has no Zoom app.
      expect(within(list).getAllByRole("button").map((b) => b.textContent)).toEqual([
        "Google Meet",
        "Zoom",
        "Paste a link",
      ])
      await user.click(within(list).getByRole("button", { name: "Zoom" }))
      expect(screen.getByTestId("video-link-promise")).toHaveTextContent(
        "Zoom link added when you save",
      )
      await user.click(screen.getByRole("button", { name: "Save changes" }))

      const data = mockUpdate.mock.calls[0][0].data
      expect(data).toMatchObject({
        provider: "zoom",
        video_link: "https://meet.google.com/abc-defg-hij",
      })
      // The place did not change, so the visit is not re-coded.
      expect(data).not.toHaveProperty("place_of_service")
    })

    it("keeps a pasted link a pasted link, with no service to move it to", async () => {
      // The server keeps a held paste whatever service is asked for, so the
      // form offers none: picking one would promise a room that never comes.
      const user = userEvent.setup()
      mockListProviders.mockResolvedValue(MEET_DEFAULT)
      const pasted = {
        ...baseAppointment,
        place_of_service: "02",
        provider: "manual",
        video_link: "https://teams.example.com/held",
      }
      render(<AppointmentModal open onClose={vi.fn()} appointment={pasted} />, {
        wrapper: createWrapper(),
      })
      await waitFor(() => expect(mockListProviders).toHaveBeenCalled())
      expect(await screen.findByLabelText("Video link")).toHaveValue(
        "https://teams.example.com/held",
      )
      expect(screen.queryByRole("button", { name: "Change" })).not.toBeInTheDocument()
      expect(screen.queryByRole("list", { name: "Video service" })).not.toBeInTheDocument()
      expect(screen.queryByTestId("video-link-promise")).not.toBeInTheDocument()

      await user.click(screen.getByRole("button", { name: "Save changes" }))
      const data = mockUpdate.mock.calls[0][0].data
      expect(data).toMatchObject({ video_link: "https://teams.example.com/held" })
      expect(data).not.toHaveProperty("provider")
    })

    it("pastes a link for one appointment", async () => {
      const user = userEvent.setup()
      mockListProviders.mockResolvedValue(MEET_DEFAULT)
      render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })
      await pickPatient(user)
      await user.click(within(where()).getByRole("radio", { name: "Video" }))
      await user.click(await screen.findByRole("button", { name: "Change" }))
      await user.click(screen.getByRole("button", { name: "Paste a link" }))
      await user.type(screen.getByLabelText("Video link"), "https://teams.example.com/x")
      await user.click(screen.getByRole("button", { name: "Schedule" }))

      const payload = mockCreate.mock.calls[0][0]
      expect(payload).toMatchObject({
        place_of_service: "02",
        video_link: "https://teams.example.com/x",
      })
      expect(payload).not.toHaveProperty("provider")
    })

    it("offers Connect Zoom only where the deployment has a Zoom app and Zoom is not connected", async () => {
      const user = userEvent.setup()
      mockListProviders.mockResolvedValue(
        providersAnswer({ google_meet: true, zoom: false, manual: true }, "google_meet", true),
      )
      mockGetZoomAuthUrl.mockRejectedValue(new Error("down"))
      render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })
      await user.click(within(where()).getByRole("radio", { name: "Video" }))
      await user.click(await screen.findByRole("button", { name: "Change" }))
      const list = screen.getByRole("list", { name: "Video service" })
      expect(within(list).getAllByRole("button").map((b) => b.textContent)).toEqual([
        "Google Meet",
        "Paste a link",
        "Connect Zoom",
      ])
      await user.click(within(list).getByRole("button", { name: "Connect Zoom" }))
      expect(mockGetZoomAuthUrl).toHaveBeenCalledWith(
        `${window.location.origin}/dashboard/settings/sessions`,
      )
      expect(await screen.findByRole("alert")).toHaveTextContent(
        "Couldn't start the Zoom connection. Try again.",
      )
    })

    it("in person shows no video row and saves no room", async () => {
      const user = userEvent.setup()
      mockListProviders.mockResolvedValue(MEET_DEFAULT)
      render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })
      await pickPatient(user)
      await user.click(within(where()).getByRole("radio", { name: "In person" }))

      expect(screen.queryByTestId("video-link-promise")).not.toBeInTheDocument()
      expect(screen.queryByLabelText("Video link")).not.toBeInTheDocument()
      await user.click(screen.getByRole("button", { name: "Schedule" }))
      const payload = mockCreate.mock.calls[0][0]
      expect(payload).toMatchObject({ place_of_service: "11", video_link: null })
      expect(payload).not.toHaveProperty("provider")
    })

    it("moving a video appointment to in person sends the office code and no link", async () => {
      const user = userEvent.setup()
      mockListProviders.mockResolvedValue(MEET_DEFAULT)
      render(<AppointmentModal open onClose={vi.fn()} appointment={meetRoom} />, {
        wrapper: createWrapper(),
      })
      await user.click(within(where()).getByRole("radio", { name: "In person" }))
      await user.click(screen.getByRole("button", { name: "Save changes" }))
      expect(mockUpdate.mock.calls[0][0].data).toMatchObject({
        place_of_service: "11",
        video_link: null,
      })
    })

    it("starts a new appointment where the clinician last booked, and keeps the exact code", async () => {
      const user = userEvent.setup()
      mockListProviders.mockResolvedValue(MEET_DEFAULT)
      const prefs = { last_place_of_service: "10" } as UserPreferences
      render(<AppointmentModal open onClose={vi.fn()} preferences={prefs} />, {
        wrapper: createWrapper(),
      })
      expect(within(where()).getByRole("radio", { name: "Video" })).toHaveAttribute(
        "aria-checked",
        "true",
      )
      await pickPatient(user)
      await user.click(screen.getByRole("button", { name: "Schedule" }))
      expect(mockCreate.mock.calls[0][0]).toMatchObject({ place_of_service: "10" })
      // Already the last choice, so there is nothing new to remember.
      act(() => mockCreate.mock.calls[0][1].onSuccess())
      expect(mockUpdatePreferences).not.toHaveBeenCalled()
    })

    it("remembers a new choice on the clinician's preferences once the save succeeds", async () => {
      const user = userEvent.setup()
      const prefs = { last_place_of_service: "02" } as UserPreferences
      render(<AppointmentModal open onClose={vi.fn()} preferences={prefs} />, {
        wrapper: createWrapper(),
      })
      await pickPatient(user)
      await user.click(within(where()).getByRole("radio", { name: "In person" }))
      await user.click(screen.getByRole("button", { name: "Schedule" }))

      expect(mockUpdatePreferences).not.toHaveBeenCalled()
      act(() => mockCreate.mock.calls[0][1].onSuccess())
      expect(mockUpdatePreferences).toHaveBeenCalledWith({ last_place_of_service: "11" })
    })

    it("picks nothing for a clinician who has never booked, and sends nothing", async () => {
      const user = userEvent.setup()
      render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })
      for (const radio of within(where()).getAllByRole("radio")) {
        expect(radio).toHaveAttribute("aria-checked", "false")
      }
      await pickPatient(user)
      await user.click(screen.getByRole("button", { name: "Schedule" }))
      expect(mockCreate.mock.calls[0][0]).not.toHaveProperty("place_of_service")
      act(() => mockCreate.mock.calls[0][1].onSuccess())
      expect(mockUpdatePreferences).not.toHaveBeenCalled()
    })

    it("with no service connected, offers pasting and the Google Calendar connection", async () => {
      const user = userEvent.setup()
      render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })
      await user.click(within(where()).getByRole("radio", { name: "Video" }))

      expect(screen.getByLabelText("Video link")).toBeInTheDocument()
      const connect = await screen.findByRole("link", { name: "Connect Google Calendar" })
      expect(connect).toHaveAttribute("href", "/dashboard/settings/calendar")
      expect(connect.parentElement).toHaveTextContent(
        "Connect Google Calendar to get Meet links automatically.",
      )
      expect(screen.queryByRole("button", { name: "Change" })).not.toBeInTheDocument()
    })

    it("adds a Meet room to an appointment that says nothing, in one tap", async () => {
      const user = userEvent.setup()
      mockListProviders.mockResolvedValue(MEET_DEFAULT)
      const onClose = vi.fn()
      render(<AppointmentModal open onClose={onClose} appointment={baseAppointment} />, {
        wrapper: createWrapper(),
      })
      await user.click(await screen.findByRole("button", { name: "Add Google Meet" }))

      expect(mockUpdate).toHaveBeenCalledTimes(1)
      const [{ appointmentId, data }, { onSuccess }] = mockUpdate.mock.calls[0]
      expect(appointmentId).toBe("a1")
      expect(data).toEqual({ place_of_service: "02", provider: "google_meet" })

      act(() => onSuccess({ ...meetRoom, video_link: "https://meet.google.com/new-room" }))
      expect(screen.getByTestId("video-room")).toHaveTextContent(
        "https://meet.google.com/new-room",
      )
      expect(mockUpdatePreferences).toHaveBeenCalledWith({ last_place_of_service: "02" })
      expect(onClose).not.toHaveBeenCalled()
    })

    it("a new series takes only a pasted link", async () => {
      const user = userEvent.setup()
      mockListProviders.mockResolvedValue(MEET_DEFAULT)
      render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })
      await pickPatient(user)
      await user.click(screen.getByRole("radio", { name: "Weekly" }))
      await user.click(within(where()).getByRole("radio", { name: "Video" }))

      expect(screen.queryByTestId("video-link-promise")).not.toBeInTheDocument()
      await user.type(screen.getByLabelText("Video link"), "https://teams.example.com/s")
      await user.click(screen.getByRole("button", { name: "Schedule" }))
      expect(mockCreateRecurring.mock.calls[0][0]).toMatchObject({
        video_link: "https://teams.example.com/s",
      })
    })
  })

  describe("Recurrence (create mode only)", () => {
    async function selectPatient(user: ReturnType<typeof userEvent.setup>) {
      const patientTrigger = screen.getByRole("combobox", { name: /client/i })
      await user.click(patientTrigger)
      await user.click(screen.getByRole("option", { name: /Doe, Jane/i }))
    }

    it("does not render a Repeats control in edit mode", () => {
      render(<AppointmentModal open onClose={vi.fn()} appointment={baseAppointment} />, {
        wrapper: createWrapper(),
      })
      expect(screen.queryByRole("radiogroup", { name: /repeats/i })).not.toBeInTheDocument()
    })

    it("submits the legacy single-create payload when Repeats is left at None", async () => {
      const user = userEvent.setup()
      render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })
      await selectPatient(user)
      await user.click(screen.getByRole("button", { name: "Schedule" }))

      expect(mockCreate).toHaveBeenCalledTimes(1)
      expect(mockCreateRecurring).not.toHaveBeenCalled()
      const [payload] = mockCreate.mock.calls[0]
      expect(payload).toMatchObject({ patient_id: "p1", session_type: "individual" })
      expect(payload).not.toHaveProperty("frequency")
    })

    it("submits the recurring payload with an IANA timezone for a weekly repeat with a session count", async () => {
      const user = userEvent.setup()
      render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })
      await selectPatient(user)

      await user.click(screen.getByRole("radio", { name: "Weekly" }))
      await user.type(screen.getByLabelText("Number of sessions"), "6")
      await user.click(screen.getByRole("button", { name: "Schedule" }))

      expect(mockCreateRecurring).toHaveBeenCalledTimes(1)
      expect(mockCreate).not.toHaveBeenCalled()
      const [payload] = mockCreateRecurring.mock.calls[0]
      expect(payload).toMatchObject({
        patient_id: "p1",
        frequency: "weekly",
        count: 6,
        end_date: null,
      })
      expect(typeof payload.timezone).toBe("string")
      expect(payload.timezone.length).toBeGreaterThan(0)
    })

    it("does not offer a Monthly option", () => {
      render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })
      expect(screen.queryByRole("radio", { name: /monthly/i })).not.toBeInTheDocument()
    })
  })

  describe("Cancelling asks first", () => {
    it("opens a dialog naming the client and day, and cancels nothing until confirmed", async () => {
      const user = userEvent.setup()
      const onClose = vi.fn()
      render(
        <AppointmentModal
          open
          onClose={onClose}
          appointment={{ ...baseAppointment, patient_name: "Sample Client" }}
        />,
        { wrapper: createWrapper() },
      )

      await user.click(screen.getByRole("button", { name: /cancel appointment/i }))
      const confirm = await screen.findByRole("dialog", {
        name: /^Cancel Sample Client's appointment on .*Mar 20\?$/,
      })
      expect(
        within(confirm).getByText(
          "Sample Client won't get a message from Pablo about this, so let them know.",
        ),
      ).toBeInTheDocument()
      expect(mockCancel).not.toHaveBeenCalled()
      expect(mockCancelSeries).not.toHaveBeenCalled()

      await user.click(within(confirm).getByRole("button", { name: "Cancel appointment" }))
      expect(mockCancel).toHaveBeenCalledTimes(1)
      expect(mockCancel).toHaveBeenCalledWith("a1", expect.anything())
    })

    it("'Keep it' closes the dialog, leaves the sheet open and cancels nothing", async () => {
      const user = userEvent.setup()
      const onClose = vi.fn()
      render(<AppointmentModal open onClose={onClose} appointment={baseAppointment} />, {
        wrapper: createWrapper(),
      })

      await user.click(screen.getByRole("button", { name: /cancel appointment/i }))
      const confirm = await screen.findByRole("dialog", { name: /appointment on/i })
      await user.click(within(confirm).getByRole("button", { name: "Keep it" }))

      await waitFor(() =>
        expect(screen.queryByRole("dialog", { name: /appointment on/i })).not.toBeInTheDocument(),
      )
      expect(screen.getByRole("button", { name: "Save changes" })).toBeInTheDocument()
      expect(onClose).not.toHaveBeenCalled()
      expect(mockCancel).not.toHaveBeenCalled()
      expect(mockCancelSeries).not.toHaveBeenCalled()
    })

    it("names the series and the first date it cancels from", async () => {
      const user = userEvent.setup()
      render(
        <AppointmentModal
          open
          onClose={vi.fn()}
          appointment={{ ...recurringAppointment, patient_name: "Sample Client" }}
        />,
        { wrapper: createWrapper() },
      )

      const group = screen.getByRole("radiogroup", { name: /applies to/i })
      await user.click(within(group).getByRole("radio", { name: /this and future sessions/i }))
      await user.click(screen.getByRole("button", { name: /cancel appointment/i }))
      const confirm = await screen.findByRole("dialog", {
        name: "Cancel this and every later session in the series?",
      })
      expect(
        within(confirm).getByText(/^Sample Client's sessions from .*Mar 20 on will be cancelled\./),
      ).toBeInTheDocument()
    })
  })

  describe("Recurring series scope (edit mode only)", () => {
    it("does not render a scope chooser for a non-recurring appointment", async () => {
      const user = userEvent.setup()
      render(<AppointmentModal open onClose={vi.fn()} appointment={baseAppointment} />, {
        wrapper: createWrapper(),
      })

      expect(screen.queryByRole("radiogroup", { name: /applies to/i })).not.toBeInTheDocument()

      await user.click(screen.getByRole("button", { name: "Save changes" }))
      expect(mockUpdate).toHaveBeenCalledTimes(1)
      expect(mockEditSeries).not.toHaveBeenCalled()

      await user.click(screen.getByRole("button", { name: /cancel appointment/i }))
      const confirm = await screen.findByRole("dialog", { name: /appointment on/i })
      await user.click(within(confirm).getByRole("button", { name: "Cancel appointment" }))
      expect(mockCancel).toHaveBeenCalledTimes(1)
      expect(mockCancelSeries).not.toHaveBeenCalled()
    })

    it("saves this occurrence only via the existing PATCH when 'Just this session' is kept", async () => {
      const user = userEvent.setup()
      render(<AppointmentModal open onClose={vi.fn()} appointment={recurringAppointment} />, {
        wrapper: createWrapper(),
      })

      const group = screen.getByRole("radiogroup", { name: /applies to/i })
      expect(within(group).getByRole("radio", { name: /just this session/i })).toHaveAttribute(
        "aria-checked",
        "true",
      )

      await user.click(screen.getByRole("button", { name: "Save changes" }))

      expect(mockUpdate).toHaveBeenCalledTimes(1)
      expect(mockUpdate.mock.calls[0][0]).toMatchObject({ appointmentId: "a2" })
      expect(mockEditSeries).not.toHaveBeenCalled()
    })

    it("saves the whole series via edit-series when 'This and future sessions' is chosen", async () => {
      const user = userEvent.setup()
      render(<AppointmentModal open onClose={vi.fn()} appointment={recurringAppointment} />, {
        wrapper: createWrapper(),
      })

      const group = screen.getByRole("radiogroup", { name: /applies to/i })
      await user.click(within(group).getByRole("radio", { name: /this and future sessions/i }))
      await user.click(screen.getByRole("button", { name: "Save changes" }))

      expect(mockEditSeries).toHaveBeenCalledTimes(1)
      expect(mockUpdate).not.toHaveBeenCalled()
      const [args] = mockEditSeries.mock.calls[0]
      expect(args).toMatchObject({ appointmentId: "a2" })
    })

    it("cancels the whole series via cancel-series when 'This and future sessions' is chosen", async () => {
      const user = userEvent.setup()
      render(<AppointmentModal open onClose={vi.fn()} appointment={recurringAppointment} />, {
        wrapper: createWrapper(),
      })

      const group = screen.getByRole("radiogroup", { name: /applies to/i })
      await user.click(within(group).getByRole("radio", { name: /this and future sessions/i }))
      await user.click(screen.getByRole("button", { name: /cancel appointment/i }))
      const confirm = await screen.findByRole("dialog", {
        name: "Cancel this and every later session in the series?",
      })
      expect(mockCancelSeries).not.toHaveBeenCalled()
      await user.click(within(confirm).getByRole("button", { name: "Cancel series" }))

      expect(mockCancelSeries).toHaveBeenCalledTimes(1)
      expect(mockCancelSeries).toHaveBeenCalledWith("a2", expect.anything())
      expect(mockCancel).not.toHaveBeenCalled()
    })
  })
})

describe("AppointmentModal — booking past an availability rule", () => {
  beforeEach(() => {
    mockCheckConflicts.mockResolvedValue(NO_CONFLICTS)
    mockUsePatientList.mockImplementation(() => ({
      data: { data: ALL_PATIENTS.slice(0, 2), total: 2, page: 1, page_size: 2 },
    }))
  })

  afterEach(() => {
    vi.clearAllMocks()
  })

  async function selectPatient(user: ReturnType<typeof userEvent.setup>) {
    await user.click(screen.getByRole("combobox", { name: /client/i }))
    await user.click(screen.getByRole("option", { name: /Doe, Jane/i }))
  }

  it("checks the chosen window once per save attempt", async () => {
    const user = userEvent.setup()
    render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })
    await selectPatient(user)

    await user.click(screen.getByRole("button", { name: "Schedule" }))

    await waitFor(() => expect(mockCheckConflicts).toHaveBeenCalledTimes(1))
    expect(mockCheckConflicts.mock.calls[0][0]).toHaveProperty("start_at")
  })

  it("saves straight away when the window is clear", async () => {
    const user = userEvent.setup()
    render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })
    await selectPatient(user)

    await user.click(screen.getByRole("button", { name: "Schedule" }))

    await waitFor(() => expect(mockCreate).toHaveBeenCalledTimes(1))
    expect(mockCreate.mock.calls[0][0]).toMatchObject({ rule_override: false })
    expect(screen.queryByRole("button", { name: "Override this event" })).not.toBeInTheDocument()
  })

  it("asks before saving when a hard rule covers the window", async () => {
    const user = userEvent.setup()
    mockCheckConflicts.mockResolvedValue(HARD_FRIDAY)
    render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })
    await selectPatient(user)

    await user.click(screen.getByRole("button", { name: "Schedule" }))

    await waitFor(() => {
      expect(screen.getByText("You've blocked that day of the week.")).toBeInTheDocument()
    })
    expect(mockCreate).not.toHaveBeenCalled()
  })

  it("asks the same question for a soft rule rather than warning afterwards", async () => {
    const user = userEvent.setup()
    mockCheckConflicts.mockResolvedValue(SOFT_FRIDAY)
    render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })
    await selectPatient(user)

    await user.click(screen.getByRole("button", { name: "Schedule" }))

    await waitFor(() => {
      expect(screen.getByText("You usually don't book that day of the week.")).toBeInTheDocument()
    })
    expect(mockCreate).not.toHaveBeenCalled()
  })

  it("saves with the override once the therapist confirms", async () => {
    const user = userEvent.setup()
    mockCheckConflicts.mockResolvedValue(HARD_FRIDAY)
    render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })
    await selectPatient(user)
    await user.click(screen.getByRole("button", { name: "Schedule" }))
    await screen.findByRole("button", { name: "Override this event" })

    await user.click(screen.getByRole("button", { name: "Override this event" }))

    await waitFor(() => expect(mockCreate).toHaveBeenCalledTimes(1))
    expect(mockCreate.mock.calls[0][0]).toMatchObject({
      patient_id: "p1",
      rule_override: true,
    })
  })

  it("writes nothing on cancel and keeps the form as it was", async () => {
    const user = userEvent.setup()
    mockCheckConflicts.mockResolvedValue(HARD_FRIDAY)
    const onClose = vi.fn()
    render(<AppointmentModal open onClose={onClose} />, { wrapper: createWrapper() })
    await selectPatient(user)
    await user.click(screen.getByRole("button", { name: "60 min" }))
    await user.click(screen.getByRole("button", { name: "Schedule" }))
    const dialogCancel = await screen.findByRole("button", { name: "Cancel" })

    await user.click(dialogCancel)

    await waitFor(() => {
      expect(screen.queryByRole("button", { name: "Override this event" })).not.toBeInTheDocument()
    })
    expect(mockCreate).not.toHaveBeenCalled()
    expect(mockCreateRecurring).not.toHaveBeenCalled()
    expect(onClose).not.toHaveBeenCalled()
    expect(screen.getByText("Jane Doe — Individual")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "60 min" })).toHaveAttribute("aria-pressed", "true")
  })

  it("asks about the whole series when the booking repeats", async () => {
    const user = userEvent.setup()
    mockCheckConflicts.mockResolvedValue(HARD_FRIDAY)
    render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })
    await selectPatient(user)
    await user.click(screen.getByRole("radio", { name: "Weekly" }))

    await user.click(screen.getByRole("button", { name: "Schedule" }))

    const confirm = await screen.findByRole("button", { name: "Override this series" })
    await user.click(confirm)

    await waitFor(() => expect(mockCreateRecurring).toHaveBeenCalledTimes(1))
    expect(mockCreateRecurring.mock.calls[0][0]).toMatchObject({ rule_override: true })
  })

  it("asks before rescheduling onto a covered window", async () => {
    const user = userEvent.setup()
    mockCheckConflicts.mockResolvedValue(HARD_FRIDAY)
    render(<AppointmentModal open onClose={vi.fn()} appointment={baseAppointment} />, {
      wrapper: createWrapper(),
    })

    await user.click(screen.getByRole("button", { name: "Save changes" }))
    const confirm = await screen.findByRole("button", { name: "Override this event" })
    await user.click(confirm)

    await waitFor(() => expect(mockUpdate).toHaveBeenCalledTimes(1))
    expect(mockUpdate.mock.calls[0][0].data).toMatchObject({ rule_override: true })
  })

  it("never reaches a rule mutation from the save path", async () => {
    const user = userEvent.setup()
    mockCheckConflicts.mockResolvedValue(HARD_FRIDAY)
    render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })
    await selectPatient(user)
    await user.click(screen.getByRole("button", { name: "Schedule" }))
    const confirm = await screen.findByRole("button", { name: "Override this event" })

    await user.click(confirm)

    await waitFor(() => expect(mockCreate).toHaveBeenCalledTimes(1))
    expect(mockDeleteRule).not.toHaveBeenCalled()
    expect(mockUpdateRule).not.toHaveBeenCalled()
  })

  it("lets the save through when the pre-check itself fails", async () => {
    const user = userEvent.setup()
    mockCheckConflicts.mockRejectedValue(new Error("network"))
    render(<AppointmentModal open onClose={vi.fn()} />, { wrapper: createWrapper() })
    await selectPatient(user)

    await user.click(screen.getByRole("button", { name: "Schedule" }))

    await waitFor(() => expect(mockCreate).toHaveBeenCalledTimes(1))
    expect(mockCreate.mock.calls[0][0]).toMatchObject({ rule_override: false })
  })
})

describe("AppointmentModal — an appointment that follows the clinician's own calendar", () => {
  const followed = {
    ...baseAppointment,
    outside_source: "google_calendar",
    outside_event_id: "ev1",
  }

  afterEach(() => {
    vi.clearAllMocks()
  })

  it("locks the time, says why, and leaves the time out of the save", async () => {
    const user = userEvent.setup()
    render(<AppointmentModal open onClose={vi.fn()} appointment={followed} />, {
      wrapper: createWrapper(),
    })

    expect(screen.getByLabelText("Date")).toBeDisabled()
    expect(screen.getByLabelText("Time")).toBeDisabled()
    expect(screen.getByText("The time follows your Google Calendar.")).toBeInTheDocument()

    await user.click(screen.getByRole("button", { name: "Save changes" }))
    expect(mockUpdate).toHaveBeenCalledTimes(1)
    const data = mockUpdate.mock.calls[0][0].data
    expect(data).not.toHaveProperty("start_at")
    expect(data).not.toHaveProperty("end_at")
    expect(data).not.toHaveProperty("duration_minutes")
  })
})
