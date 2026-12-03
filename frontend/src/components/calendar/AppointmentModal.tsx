// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { useEffect, useMemo, useRef, useState } from "react"
import { useQuery } from "@tanstack/react-query"
import * as DialogPrimitive from "@radix-ui/react-dialog"
import { Check, ChevronRight, Plus, X } from "lucide-react"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Textarea } from "@/components/ui/textarea"
import { usePatientList } from "@/hooks/usePatients"
import { usePeopleTerm } from "@/hooks/usePeopleTerm"
import {
  useCreateAppointment,
  useCreateRecurringAppointment,
  useUpdateAppointment,
  useCancelAppointment,
  useEditAppointmentSeries,
  useCancelAppointmentSeries,
} from "@/hooks/useAppointments"
import { useNoteTypes } from "@/hooks/useNoteTypes"
import { useCheckConflicts } from "@/hooks/useAvailability"
import { useUpdatePreferences } from "@/hooks/usePreferences"
import { getZoomAuthUrl, listTelehealthProviders, ZOOM_RETURN_PATH } from "@/lib/api/telehealth"
import { TELEHEALTH_PROVIDERS_QUERY_KEY } from "./connect/VideoDefaultLine"
import {
  holdsPastedLink,
  IN_PERSON_CODE,
  linkServices,
  MANUAL,
  placeOfAppointment,
  placeOfCode,
  VIDEO_CODE,
  VisitPlaceField,
  type ExistingRoom,
  type PlaceCode,
  type VisitPlace,
} from "./VisitPlaceField"
import { AvailabilitySlotPicker } from "./AvailabilitySlotPicker"
import { RuleOverrideDialog } from "./RuleOverrideDialog"
import type { ConflictResponse } from "@/types/availability"
import type {
  AppointmentResponse,
  RecurrenceFrequency,
  SessionType,
} from "@/types/scheduling"
import type { PatientResponse } from "@/types/patients"
import type { UserPreferences } from "@/lib/api/users"
import { DEFAULT_NOTE_TYPE } from "@/types/noteTypes"
import { NoteInputFields } from "@/components/notes/NoteInputFields"
import { ApiError } from "@/lib/api/client"
import { isReviewInput } from "@/lib/mdm"
import { filledInputs } from "@/lib/noteInputs"
import { browserTimeZone, formatTime } from "@/lib/dates"
import type { EditorialTheme } from "./editorial/EditorialSidebar"
import "./editorial/editorial.css"

const SESSION_TYPES: { value: SessionType; label: string }[] = [
  { value: "individual", label: "Individual" },
  { value: "couples", label: "Couples" },
  { value: "group", label: "Group" },
]
const SESSION_TYPE_LABELS: Record<string, string> = Object.fromEntries(
  SESSION_TYPES.map((s) => [s.value, s.label]),
)
// One appointment holds one person today, so a shared session is booked per person.
const SESSION_TYPE_HINTS: Record<string, string> = {
  couples: "Book the second person as their own appointment at this time.",
  group: "Book each member as their own appointment at this time.",
}
const QUICK_LENGTHS = [45, 50, 30, 60, 90]

// Monthly is supported by the backend but deliberately not exposed yet.
type RepeatOption = "none" | Extract<RecurrenceFrequency, "weekly" | "biweekly">
const REPEAT_OPTIONS: { value: RepeatOption; label: string }[] = [
  { value: "none", label: "None" },
  { value: "weekly", label: "Weekly" },
  { value: "biweekly", label: "Biweekly" },
]
type SeriesEndMode = "count" | "date"

type SeriesScope = "this" | "series"
const SCOPE_OPTIONS: { value: SeriesScope; label: string }[] = [
  { value: "this", label: "Just this session" },
  { value: "series", label: "This and future sessions" },
]

function buildTitle(patientName: string | undefined, sessionType: string): string {
  if (!patientName) return ""
  const label = SESSION_TYPE_LABELS[sessionType] ?? sessionType
  return `${patientName} — ${label}`
}

const PATIENT_SEARCH_DEBOUNCE_MS = 250

function patientLabel(p: PatientResponse): string {
  return `${p.last_name}, ${p.first_name}`
}

function PatientCombobox({
  patients,
  patientId,
  fallbackLabel,
  onSelect,
  query,
  onQueryChange,
  total,
}: {
  patients: PatientResponse[]
  patientId: string
  fallbackLabel: string
  onSelect: (patient: PatientResponse) => void
  query: string
  onQueryChange: (query: string) => void
  total: number
}) {
  const people = usePeopleTerm()
  const [open, setOpen] = useState(false)
  const selected = patients.find((p) => p.id === patientId)
  // While the field isn't focused, show the selected patient's name even if
  // a search would no longer surface them (e.g. editing an appointment for
  // someone outside the default roster page).
  const displayValue = open ? query : selected ? patientLabel(selected) : fallbackLabel

  return (
    <div className="relative">
      <input
        id="patient"
        role="combobox"
        aria-label={people.One}
        aria-required="true"
        aria-expanded={open}
        aria-controls="patient-listbox"
        aria-autocomplete="list"
        autoComplete="off"
        placeholder={`Select ${people.one}…`}
        className={FIELD_CLASS}
        style={fieldStyle()}
        value={displayValue}
        onFocus={() => setOpen(true)}
        onChange={(e) => {
          onQueryChange(e.target.value)
          setOpen(true)
        }}
        onKeyDown={(e) => {
          if (e.key === "Escape") setOpen(false)
        }}
        onBlur={() => setOpen(false)}
      />
      {open && (
        <ul
          id="patient-listbox"
          role="listbox"
          aria-label={people.Many}
          className="absolute z-10 mt-1 max-h-56 w-full overflow-y-auto rounded-[10px] border py-1 shadow-lg"
          style={{
            backgroundColor: "var(--ed-canvas-elev)",
            borderColor: "var(--ed-hairline-strong)",
          }}
        >
          {patients.length === 0 ? (
            <li className="px-3 py-2 text-[13px]" style={{ color: "var(--ed-ink-soft)" }}>
              No {people.many} found
            </li>
          ) : (
            patients.map((p) => (
              <li
                key={p.id}
                role="option"
                aria-selected={p.id === patientId}
                // Fires before the input's blur so the selection lands
                // instead of being pre-empted by the dropdown closing.
                onMouseDown={(e) => {
                  e.preventDefault()
                  onSelect(p)
                  setOpen(false)
                }}
                className="cursor-pointer px-3 py-2 text-[13.5px]"
                style={{
                  color: "var(--ed-ink)",
                  backgroundColor: p.id === patientId ? "var(--ed-field-bg)" : "transparent",
                }}
              >
                {patientLabel(p)}
              </li>
            ))
          )}
          {!query && total > patients.length && (
            <li className="px-3 py-2 text-[13px]" style={{ color: "var(--ed-ink-soft)" }}>
              Showing first {patients.length} of {total} — type to search
            </li>
          )}
        </ul>
      )}
    </div>
  )
}

function toDateInput(d: Date): string {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(
    d.getDate(),
  ).padStart(2, "0")}`
}

function toTimeInput(d: Date): string {
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`
}

function fromInputs(dateStr: string, timeStr: string): Date {
  const [y, mo, da] = dateStr.split("-").map(Number)
  const [h, mi] = timeStr.split(":").map(Number)
  return new Date(y, mo - 1, da, h, mi, 0, 0)
}

function formatDay(d: Date): string {
  return d.toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric" })
}

function CancelAppointmentDialog({
  open,
  appointment,
  wholeSeries,
  pending,
  onKeep,
  onConfirm,
}: {
  open: boolean
  appointment: AppointmentResponse
  wholeSeries: boolean
  pending: boolean
  onKeep: () => void
  onConfirm: () => void
}) {
  const people = usePeopleTerm()
  const who = appointment.patient_name ?? `your ${people.one}`
  const Who = appointment.patient_name ?? `Your ${people.one}`
  const day = formatDay(new Date(appointment.start_at))
  return (
    <Dialog open={open} onOpenChange={(isOpen) => !isOpen && !pending && onKeep()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>
            {wholeSeries
              ? "Cancel this and every later session in the series?"
              : `Cancel ${who}'s appointment on ${day}?`}
          </DialogTitle>
          <DialogDescription>
            {wholeSeries && `${Who}'s sessions from ${day} on will be cancelled. `}
            {/* The clinician cancel routes send the client nothing; change this if they ever do. */}
            {Who} won&apos;t get a message from Pablo about this, so let them know.
          </DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button variant="outline" onClick={onKeep} disabled={pending}>
            Keep it
          </Button>
          <Button variant="destructive" onClick={onConfirm} disabled={pending}>
            {pending ? "Cancelling…" : wholeSeries ? "Cancel series" : "Cancel appointment"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

type Layout = "dialog" | "sheet"

interface AppointmentModalProps {
  open: boolean
  onClose: () => void
  defaultStart?: string
  appointment?: AppointmentResponse | null
  preferences?: UserPreferences
  layout?: Layout
  theme?: EditorialTheme
}

function formKey(
  appointment: AppointmentResponse | null | undefined,
  defaultStart?: string,
): string {
  if (appointment) return `edit-${appointment.id}-${appointment.updated_at}`
  return `new-${defaultStart ?? "empty"}`
}

export function AppointmentModal({
  open,
  onClose,
  defaultStart,
  appointment,
  preferences,
  layout = "dialog",
  theme = "light",
}: AppointmentModalProps) {
  const isSheet = layout === "sheet"
  return (
    <DialogPrimitive.Root open={open} onOpenChange={(isOpen) => !isOpen && onClose()}>
      <DialogPrimitive.Portal>
        <DialogPrimitive.Overlay
          className="fixed inset-0 z-50 bg-[rgba(28,18,12,0.34)] backdrop-blur-[2px] data-[state=open]:animate-in data-[state=open]:fade-in-0"
        />
        <DialogPrimitive.Content
          data-editorial-theme={theme}
          aria-describedby={undefined}
          className={
            isSheet
              ? "ed-sheet-in fixed inset-y-0 right-0 z-50 flex h-full w-[420px] max-w-full flex-col overflow-hidden border-l outline-none"
              : "ed-dialog-in fixed left-1/2 top-1/2 z-50 flex w-[460px] max-w-[calc(100%-2rem)] max-h-[94%] -translate-x-1/2 -translate-y-1/2 flex-col overflow-hidden border outline-none"
          }
          style={{
            backgroundColor: "var(--ed-canvas-elev)",
            color: "var(--ed-ink)",
            boxShadow: "var(--ed-shadow-modal)",
            borderColor: "var(--ed-hairline-strong)",
            borderRadius: isSheet ? 0 : "calc(var(--radius) + 8px)",
          }}
        >
          <AppointmentForm
            key={formKey(appointment, defaultStart)}
            appointment={appointment ?? null}
            defaultStart={defaultStart}
            onClose={onClose}
            preferences={preferences}
          />
        </DialogPrimitive.Content>
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  )
}

function FieldLabel({ children, hint }: { children: React.ReactNode; hint?: string }) {
  return (
    <div className="mb-1.5 flex items-baseline justify-between">
      <span
        className="whitespace-nowrap text-[11px] font-semibold uppercase tracking-[0.13em]"
        style={{ color: "var(--ed-ink-soft)" }}
      >
        {children}
      </span>
      {hint && (
        <span className="text-[11.5px]" style={{ color: "var(--ed-ink-soft)" }}>
          {hint}
        </span>
      )}
    </div>
  )
}

const FIELD_CLASS =
  "w-full box-border rounded-[10px] border bg-transparent px-3 py-2.5 text-sm outline-none"

function fieldStyle(): React.CSSProperties {
  return {
    borderColor: "var(--ed-field-border)",
    backgroundColor: "var(--ed-field-bg)",
    color: "var(--ed-ink)",
  }
}

function AppointmentForm({
  appointment,
  defaultStart,
  onClose,
  preferences,
}: {
  appointment: AppointmentResponse | null
  defaultStart?: string
  onClose: () => void
  preferences?: UserPreferences
}) {
  const people = usePeopleTerm()
  const [patientQuery, setPatientQuery] = useState(appointment?.patient_name ?? "")
  const [debouncedPatientQuery, setDebouncedPatientQuery] = useState(patientQuery)
  useEffect(() => {
    const timer = setTimeout(
      () => setDebouncedPatientQuery(patientQuery),
      PATIENT_SEARCH_DEBOUNCE_MS,
    )
    return () => clearTimeout(timer)
  }, [patientQuery])
  // With no search text, this is the roster's first page at the server's
  // cap — unchanged for practices small enough not to need search. Typing
  // hands the query to the endpoint's own server-side search instead of
  // scanning a locally-truncated page.
  const { data: patientData } = usePatientList({
    page_size: 100,
    search: debouncedPatientQuery || undefined,
  })
  const patients = patientData?.data ?? []
  const patientTotal = patientData?.total ?? patients.length
  const { data: noteTypesData } = useNoteTypes()
  // Only session notes are written from an appointment. The type already on
  // the appointment stays listed so editing never shows a blank picker.
  const noteTypes = (noteTypesData?.note_types ?? []).filter(
    (t) => t.context === "session" || t.key === appointment?.note_type,
  )

  const createMutation = useCreateAppointment()
  const createRecurringMutation = useCreateRecurringAppointment()
  const updateMutation = useUpdateAppointment()
  const cancelMutation = useCancelAppointment()
  const editSeriesMutation = useEditAppointmentSeries()
  const cancelSeriesMutation = useCancelAppointmentSeries()
  const checkConflictsMutation = useCheckConflicts()

  // Non-empty while the therapist is being asked about the rules this
  // window runs into. Nothing is written until they answer.
  const [pendingConflicts, setPendingConflicts] = useState<ConflictResponse[]>([])

  const isEditing = !!appointment
  const isRecurring = !!appointment?.recurring_appointment_id
  // Brought in from the clinician's own calendar: its time is whatever that
  // event says, so it is not edited here.
  const followsOutside = !!appointment?.outside_event_id
  const [scope, setScope] = useState<SeriesScope>("this")

  const defaultDuration =
    appointment?.duration_minutes ?? preferences?.default_duration_minutes ?? 45
  const defaultSessionType =
    appointment?.session_type ?? preferences?.default_session_type ?? "individual"

  const start0 = useMemo(() => {
    if (appointment) return new Date(appointment.start_at)
    if (defaultStart) return new Date(defaultStart)
    const d = new Date()
    d.setMinutes(0, 0, 0)
    d.setHours(d.getHours() + 1)
    return d
  }, [appointment, defaultStart])

  const [patientId, setPatientId] = useState(appointment?.patient_id ?? "")
  const [dateStr, setDateStr] = useState(toDateInput(start0))
  const [timeStr, setTimeStr] = useState(toTimeInput(start0))
  const [duration, setDuration] = useState(defaultDuration)
  const [sessionType, setSessionType] = useState(defaultSessionType)

  const [repeat, setRepeat] = useState<RepeatOption>("none")
  const [seriesEndMode, setSeriesEndMode] = useState<SeriesEndMode>("count")
  const [seriesCount, setSeriesCount] = useState("")
  const [seriesEndDate, setSeriesEndDate] = useState("")

  const [lengths, setLengths] = useState<number[]>(() => {
    const base = [...QUICK_LENGTHS]
    if (appointment && !base.includes(appointment.duration_minutes)) {
      base.push(appointment.duration_minutes)
    }
    return base.sort((a, b) => a - b)
  })
  const [addingLen, setAddingLen] = useState(false)
  const [newLen, setNewLen] = useState("")

  // null = title tracks patient/type automatically; a string = user override.
  const [titleOverride, setTitleOverride] = useState<string | null>(
    appointment?.title ?? null,
  )
  const [editingTitle, setEditingTitle] = useState(false)

  const [moreOpen, setMoreOpen] = useState(
    isEditing &&
      (!!appointment.notes || Object.keys(appointment.note_inputs ?? {}).length > 0),
  )
  const [videoLink, setVideoLink] = useState(appointment?.video_link ?? "")

  // Where the session happens. An appointment says so itself; a new one
  // starts where the clinician last booked (kept on the server, so every
  // device agrees), and otherwise says nothing until the clinician picks.
  const initialPlace = appointment
    ? placeOfAppointment(appointment)
    : placeOfCode(preferences?.last_place_of_service)
  const [place, setPlace] = useState<VisitPlace | null>(initialPlace)
  // The exact telehealth code is kept: a clinician who codes 10 keeps 10.
  const knownVideoCode = [appointment?.place_of_service, preferences?.last_place_of_service].find(
    (code): code is PlaceCode => placeOfCode(code) === "video",
  )
  const videoCode = knownVideoCode ?? VIDEO_CODE
  const [room, setRoom] = useState<ExistingRoom | null>(
    appointment?.video_link && !holdsPastedLink(appointment)
      ? { link: appointment.video_link, provider: appointment.provider ?? null }
      : null,
  )
  // A video service picked for this appointment only; null keeps the default.
  const [chosenService, setChosenService] = useState<string | null>(null)
  const [pasting, setPasting] = useState(!!appointment && holdsPastedLink(appointment))
  const [changeOpen, setChangeOpen] = useState(false)
  const { data: providers } = useQuery({
    queryKey: TELEHEALTH_PROVIDERS_QUERY_KEY,
    queryFn: listTelehealthProviders,
  })
  const updatePreferences = useUpdatePreferences()
  const [noteType, setNoteType] = useState<string>(appointment?.note_type ?? DEFAULT_NOTE_TYPE)
  const [noteInputs, setNoteInputs] = useState<Record<string, string>>(
    appointment?.note_inputs ?? {},
  )
  const [noteInputsRejected, setNoteInputsRejected] = useState(false)
  // The medical decision making choices are made at review, beside the note.
  const declaredInputs = (noteTypes.find((t) => t.key === noteType)?.inputs ?? []).filter(
    (input) => !isReviewInput(input.key),
  )
  // Creating a series has no field for inputs, so nothing is collected (or
  // required) there; each occurrence can take them once it's booked.
  const bookingSeries = !isEditing && repeat !== "none"
  const collectedInputs = bookingSeries ? [] : declaredInputs

  // Neither series endpoint makes rooms, so a series only takes a pasted link.
  // Nor does an appointment that already holds a pasted link: the server keeps
  // a held paste whatever service is asked for, so offering one would promise
  // a room that never arrives.
  const holdsPaste = !!appointment && holdsPastedLink(appointment)
  const pasteOnly = bookingSeries || (isRecurring && scope === "series") || holdsPaste
  const services = linkServices(providers)
  const defaultService = services.find((p) => p.id === providers?.default_provider) ?? null
  const askedService = services.find((p) => p.id === chosenService) ?? null
  // The service this save asks for a room. A room the appointment already
  // has is kept unless another service was picked for it.
  const linkService = pasteOnly || pasting ? null : (askedService ?? (room ? null : defaultService))
  const shownRoom = pasteOnly || pasting || askedService ? null : room
  const showPaste = pasteOnly || pasting || (!shownRoom && !linkService)
  const [zoomError, setZoomError] = useState<string | null>(null)

  const changePlace = (next: VisitPlace) => {
    setPlace(next)
    setChangeOpen(false)
  }
  const chooseService = (providerId: string) => {
    setChosenService(providerId === room?.provider ? null : providerId)
    setPasting(false)
    setChangeOpen(false)
  }
  const choosePaste = () => {
    // A link a service made is not one to edit by hand; start from empty.
    if (room && videoLink === room.link) setVideoLink("")
    setChosenService(null)
    setPasting(true)
    setChangeOpen(false)
  }
  const connectZoom = async () => {
    setZoomError(null)
    try {
      const { auth_url } = await getZoomAuthUrl(`${window.location.origin}${ZOOM_RETURN_PATH}`)
      window.location.assign(auth_url)
    } catch {
      setZoomError("Couldn't start the Zoom connection. Try again.")
    }
  }

  // The next new appointment starts where this one was booked.
  const rememberPlace = (code: PlaceCode | undefined) => {
    if (code && code !== preferences?.last_place_of_service) {
      updatePreferences.mutate({ last_place_of_service: code })
    }
  }

  // What one appointment's save says about where it happens and its link.
  // An edit sends the place only when it changed, so an unchanged visit is
  // neither re-coded nor given a room it was not asked for.
  const placeChanged = place !== initialPlace
  const visitFields = (): {
    place_of_service?: PlaceCode
    video_link: string | null
    provider?: string
  } => {
    if (place === "in_person") {
      return {
        video_link: null,
        ...(isEditing && !placeChanged ? {} : { place_of_service: IN_PERSON_CODE }),
      }
    }
    if (place === "video") {
      const where = isEditing && !placeChanged ? {} : { place_of_service: videoCode }
      if (showPaste) {
        // An empty paste asks for no room rather than the default service's.
        return { ...where, video_link: videoLink || null, ...(videoLink ? {} : { provider: MANUAL }) }
      }
      return {
        ...where,
        video_link: room?.link ?? null,
        ...(linkService ? { provider: linkService.id } : {}),
      }
    }
    return { video_link: videoLink || null }
  }

  // One tap on an appointment that says nothing about where: it becomes a
  // video session and gets its room now, which also teaches its type.
  const addRoom = () => {
    if (!appointment) return
    if (!defaultService) {
      setPlace("video")
      setPasting(true)
      return
    }
    updateMutation.mutate(
      {
        appointmentId: appointment.id,
        data: { place_of_service: videoCode, provider: defaultService.id },
      },
      {
        onSuccess: (saved) => {
          setPlace("video")
          if (saved.video_link) {
            setRoom({ link: saved.video_link, provider: saved.provider ?? defaultService.id })
            setVideoLink(saved.video_link)
          }
          rememberPlace(videoCode)
        },
      },
    )
  }
  const [notes, setNotes] = useState(appointment?.notes ?? "")

  // Inputs belong to one note type; a different type starts with none.
  const changeNoteType = (next: string) => {
    setNoteType(next)
    setNoteInputs({})
    setNoteInputsRejected(false)
  }
  const changeNoteInput = (key: string, value: string) => {
    setNoteInputs((prev) => ({ ...prev, [key]: value }))
    setNoteInputsRejected(false)
  }

  const newLenRef = useRef<HTMLInputElement>(null)

  // The list-driven name is authoritative when the patient is in the
  // current (possibly search-filtered) results; otherwise fall back to the
  // name captured at selection time (or, in edit mode, the server-resolved
  // name on the appointment) so the title still renders correctly for a
  // patient outside the active result set.
  const [selectedPatientName, setSelectedPatientName] = useState(appointment?.patient_name ?? "")
  const patientFromList = patients.find((p) => p.id === patientId)
  const patientDisplayName = patientFromList
    ? `${patientFromList.first_name} ${patientFromList.last_name}`
    : selectedPatientName
  const start = fromInputs(dateStr, timeStr)
  const end = new Date(start.getTime() + duration * 60000)
  const computedTitle = buildTitle(patientDisplayName || undefined, sessionType)
  // An empty/whitespace override means "no override" — the caption and the
  // submitted payload fall back to the auto title.
  const title = titleOverride?.trim() ? titleOverride : computedTitle
  // The inline editor binds to the raw override so it can be cleared and
  // retyped; a null override (auto mode) seeds it with the computed title.
  const titleInputValue = titleOverride ?? computedTitle

  const addLength = () => {
    const v = parseInt(newLen, 10)
    if (v && v > 0 && !lengths.includes(v)) {
      setLengths((prev) => [...prev, v].sort((a, b) => a - b))
      setDuration(v)
    }
    setNewLen("")
    setAddingLen(false)
  }

  const filledNoteInputs = filledInputs(collectedInputs, noteInputs)
  const canSave =
    !!patientId && collectedInputs.every((i) => !i.required || !!filledNoteInputs[i.key])
  const isSubmitting =
    createMutation.isPending ||
    createRecurringMutation.isPending ||
    updateMutation.isPending ||
    editSeriesMutation.isPending ||
    checkConflictsMutation.isPending

  const save = (ruleOverride: boolean) => {
    // The default video platform belongs to telehealth visits only; an
    // in-person visit stamped with one would read as a video session.
    const telehealth = place === "video" || (place === null && !!videoLink)
    const videoPlatform =
      appointment?.video_platform ??
      (telehealth ? (preferences?.default_video_platform ?? null) : null)
    const seriesLink = place === "in_person" ? null : videoLink || null
    const visit = visitFields()
    const saved = () => {
      rememberPlace(visit.place_of_service)
      onClose()
    }
    const payload = {
      patient_id: patientId,
      title,
      start_at: start.toISOString(),
      end_at: end.toISOString(),
      duration_minutes: duration,
      session_type: sessionType,
      video_link: seriesLink,
      video_platform: videoPlatform,
      notes: notes || null,
      note_type: noteType,
      rule_override: ruleOverride,
    }
    // The backend answers INVALID_NOTE_INPUTS when a value doesn't fit the
    // type (a choice no longer offered, say). Shown beside the inputs.
    const onError = (err: Error) => {
      if (err instanceof ApiError && err.code === "INVALID_NOTE_INPUTS") {
        setNoteInputsRejected(true)
        setMoreOpen(true)
      }
    }
    if (isEditing && appointment) {
      if (isRecurring && scope === "series") {
        // The edit-series endpoint only accepts this subset of fields —
        // it has no notion of a per-occurrence start/end time.
        editSeriesMutation.mutate(
          {
            appointmentId: appointment.id,
            data: {
              title,
              session_type: sessionType,
              video_link: seriesLink,
              notes: notes || null,
              note_type: noteType,
            },
          },
          { onSuccess: onClose },
        )
        return
      }
      // An empty object clears inputs left over from the appointment's
      // previous note type; omitted when there is nothing to set or clear.
      const hadInputs = Object.keys(appointment.note_inputs ?? {}).length > 0
      // A followed appointment's time comes from its calendar event, so the
      // update leaves it out rather than sending it back unchanged.
      const { start_at, end_at, duration_minutes, ...untimed } = payload
      const timing = followsOutside ? {} : { start_at, end_at, duration_minutes }
      updateMutation.mutate(
        {
          appointmentId: appointment.id,
          data: {
            ...untimed,
            ...visit,
            ...timing,
            ...(declaredInputs.length > 0 || hadInputs
              ? { note_inputs: filledNoteInputs }
              : {}),
          },
        },
        { onSuccess: saved, onError },
      )
      return
    }
    if (repeat !== "none") {
      const count = seriesEndMode === "count" && seriesCount ? parseInt(seriesCount, 10) : null
      const endDate = seriesEndMode === "date" && seriesEndDate ? seriesEndDate : null
      createRecurringMutation.mutate(
        {
          ...payload,
          frequency: repeat,
          timezone: browserTimeZone(),
          count,
          end_date: endDate,
        },
        { onSuccess: onClose },
      )
      return
    }
    createMutation.mutate(
      {
        ...payload,
        ...visit,
        ...(declaredInputs.length > 0 ? { note_inputs: filledNoteInputs } : {}),
      },
      { onSuccess: saved, onError },
    )
  }

  // The save-time engine check is the only authoritative answer — the slot
  // picker and the shaded grid are approximations of it. A check that fails
  // outright doesn't block the booking: the write path asks the same
  // question, and its refusal is the one that gets surfaced.
  const handleSubmit = async () => {
    let conflicts: ConflictResponse[] = []
    try {
      const result = await checkConflictsMutation.mutateAsync({
        start_at: start.toISOString(),
        end_at: end.toISOString(),
      })
      conflicts = result.conflicts
    } catch {
      save(false)
      return
    }
    if (conflicts.length === 0) {
      save(false)
      return
    }
    setPendingConflicts(conflicts)
  }

  const [confirmingCancel, setConfirmingCancel] = useState(false)
  const cancelsSeries = isRecurring && scope === "series"

  const handleCancelAppt = () => {
    if (!appointment) return
    if (cancelsSeries) {
      cancelSeriesMutation.mutate(appointment.id, { onSuccess: onClose })
      return
    }
    cancelMutation.mutate(appointment.id, { onSuccess: onClose })
  }

  const headerHint = `${formatDay(start)} · ${formatTime(start, { locale: "en-US" })}`

  return (
    <>
      <RuleOverrideDialog
        open={pendingConflicts.length > 0}
        conflicts={pendingConflicts}
        recurring={!isEditing && repeat !== "none"}
        onOverride={() => {
          setPendingConflicts([])
          save(true)
        }}
        onCancel={() => setPendingConflicts([])}
      />
      {appointment && (
        <CancelAppointmentDialog
          open={confirmingCancel}
          appointment={appointment}
          wholeSeries={cancelsSeries}
          pending={cancelMutation.isPending || cancelSeriesMutation.isPending}
          onKeep={() => setConfirmingCancel(false)}
          onConfirm={handleCancelAppt}
        />
      )}
      {/* Header */}
      <div
        className="flex items-center justify-between px-[22px] pb-3.5 pt-[18px]"
        style={{ borderBottom: "1px solid var(--ed-hairline)" }}
      >
        <div>
          <DialogPrimitive.Title
            className="font-display m-0 text-[21px] font-semibold tracking-[-0.01em]"
            style={{ color: "var(--ed-ink)" }}
          >
            {isEditing ? "Edit appointment" : "New appointment"}
          </DialogPrimitive.Title>
          <p className="mt-0.5 text-[13px]" style={{ color: "var(--ed-ink-soft)" }}>
            {headerHint}
          </p>
        </div>
        <button
          type="button"
          className="ed-iconbtn p-[7px]"
          onClick={onClose}
          aria-label="Close"
          style={{ color: "var(--ed-ink-muted)" }}
        >
          <X size={18} />
        </button>
      </div>

      {/* Body */}
      <div className="flex flex-1 flex-col gap-5 overflow-y-auto px-[22px] py-[18px]">
        {/* Patient */}
        <div>
          <FieldLabel>{people.One}</FieldLabel>
          <PatientCombobox
            patients={patients}
            patientId={patientId}
            fallbackLabel={selectedPatientName}
            query={patientQuery}
            onQueryChange={setPatientQuery}
            total={patientTotal}
            onSelect={(p) => {
              setPatientId(p.id)
              setSelectedPatientName(`${p.first_name} ${p.last_name}`)
              setPatientQuery("")
            }}
          />

          {/* Auto title — subtle, editable caption */}
          {patientDisplayName && (
            <div className="mt-2 flex items-center gap-2 text-[12.5px]">
              {editingTitle ? (
                <Input
                  autoFocus
                  value={titleInputValue}
                  aria-label="Title"
                  onChange={(e) => setTitleOverride(e.target.value)}
                  onBlur={() => setEditingTitle(false)}
                  className="h-auto py-1.5 text-[13px]"
                />
              ) : (
                <>
                  <span style={{ color: "var(--ed-ink-soft)" }}>
                    Title:{" "}
                    <span className="font-medium" style={{ color: "var(--ed-ink-muted)" }}>
                      {title}
                    </span>
                  </span>
                  <button
                    type="button"
                    onClick={() => setEditingTitle(true)}
                    className="cursor-pointer border-none bg-transparent p-0 text-[12.5px] font-semibold"
                    style={{ color: "var(--ed-accent)" }}
                  >
                    Edit
                  </button>
                  {titleOverride != null && (
                    <button
                      type="button"
                      onClick={() => setTitleOverride(null)}
                      className="cursor-pointer border-none bg-transparent p-0 text-[12.5px]"
                      style={{ color: "var(--ed-ink-soft)" }}
                    >
                      reset
                    </button>
                  )}
                </>
              )}
            </div>
          )}
        </div>

        {/* When */}
        <div>
          <FieldLabel hint={`Ends ${formatTime(end, { locale: "en-US" })}`}>When</FieldLabel>
          <div className="flex gap-2">
            <input
              type="date"
              aria-label="Date"
              disabled={followsOutside}
              value={dateStr}
              onChange={(e) => setDateStr(e.target.value)}
              className={`${FIELD_CLASS} flex-[1.4]`}
              style={fieldStyle()}
            />
            <input
              type="time"
              aria-label="Time"
              step={900}
              disabled={followsOutside}
              value={timeStr}
              onChange={(e) => setTimeStr(e.target.value)}
              className={`${FIELD_CLASS} flex-1`}
              style={fieldStyle()}
            />
          </div>
          {followsOutside && (
            <p className="mt-1.5 text-[12.5px]" style={{ color: "var(--ed-ink-soft)" }}>
              {appointment?.outside_source === "google_calendar"
                ? "The time follows your Google Calendar."
                : "The time follows the calendar this came from."}
            </p>
          )}
          {!isEditing && (
            <AvailabilitySlotPicker
              date={dateStr}
              duration={duration}
              selectedTime={timeStr}
              onSelect={setTimeStr}
            />
          )}
        </div>

        {/* Where — in person or video, and which link */}
        <div>
          <FieldLabel>Where</FieldLabel>
          <VisitPlaceField
            place={place}
            onPlaceChange={changePlace}
            providers={providers}
            service={linkService}
            room={shownRoom}
            pasting={showPaste}
            videoLink={videoLink}
            onVideoLinkChange={setVideoLink}
            onChooseService={chooseService}
            onChoosePaste={choosePaste}
            onConnectZoom={connectZoom}
            pasteOnly={pasteOnly}
            onAddRoom={isEditing && !pasteOnly ? addRoom : undefined}
            addingRoom={updateMutation.isPending}
            changeOpen={changeOpen}
            onToggleChange={() => setChangeOpen((v) => !v)}
            fieldClass={FIELD_CLASS}
            fieldStyle={fieldStyle()}
          />
          {zoomError && (
            <p role="alert" className="mt-1.5 text-[12.5px]" style={{ color: "var(--ed-status-noshow-fg)" }}>
              {zoomError}
            </p>
          )}
        </div>

        {/* Length — quick-pick chips */}
        <div hidden={followsOutside}>
          <FieldLabel>Length</FieldLabel>
          <div className="flex flex-wrap gap-[7px]">
            {lengths.map((m) => {
              const active = duration === m
              return (
                <button
                  key={m}
                  type="button"
                  aria-pressed={active}
                  onClick={() => setDuration(m)}
                  className="inline-flex cursor-pointer items-baseline gap-[3px] rounded-full border px-3.5 py-[7px] text-[13.5px] font-semibold"
                  style={{
                    borderColor: active ? "var(--ed-cta-bg)" : "var(--ed-field-border)",
                    backgroundColor: active ? "var(--ed-cta-bg)" : "transparent",
                    color: active ? "var(--ed-cta-fg)" : "var(--ed-ink-muted)",
                  }}
                >
                  {m}
                  <span className="text-[11px] font-medium opacity-75">min</span>
                </button>
              )
            })}
            {addingLen ? (
              <span
                className="inline-flex items-center gap-1 rounded-full py-[3px] pl-3 pr-1"
                style={{ border: "1px solid var(--ed-cta-bg)" }}
              >
                <input
                  ref={newLenRef}
                  autoFocus
                  type="number"
                  min={5}
                  max={240}
                  value={newLen}
                  placeholder="min"
                  aria-label="Custom length"
                  onChange={(e) => setNewLen(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") addLength()
                    if (e.key === "Escape") {
                      setAddingLen(false)
                      setNewLen("")
                    }
                  }}
                  className="w-[46px] border-none bg-transparent text-[13.5px] font-semibold outline-none"
                  style={{ color: "var(--ed-ink)" }}
                />
                <button
                  type="button"
                  onClick={addLength}
                  className="ed-iconbtn p-[5px]"
                  aria-label="Add length"
                  style={{
                    backgroundColor: "var(--ed-cta-bg)",
                    color: "var(--ed-cta-fg)",
                  }}
                >
                  <Check size={13} strokeWidth={3} />
                </button>
              </span>
            ) : (
              <button
                type="button"
                onClick={() => setAddingLen(true)}
                title="Add a custom length"
                className="inline-flex cursor-pointer items-center gap-1 rounded-full border border-dashed bg-transparent px-[13px] py-[7px] text-[13.5px] font-semibold"
                style={{ borderColor: "var(--ed-field-border)", color: "var(--ed-ink-soft)" }}
              >
                <Plus size={13} strokeWidth={2.6} /> Add
              </button>
            )}
          </div>
        </div>

        {/* Session type — segmented control */}
        <div>
          <FieldLabel>Session type</FieldLabel>
          <div
            className="inline-flex gap-0.5 rounded-[10px] border p-[3px]"
            role="radiogroup"
            aria-label="Session type"
            style={{
              borderColor: "var(--ed-field-border)",
              backgroundColor: "var(--ed-field-bg)",
            }}
          >
            {SESSION_TYPES.map((s) => {
              const active = sessionType === s.value
              return (
                <button
                  key={s.value}
                  type="button"
                  role="radio"
                  aria-checked={active}
                  onClick={() => setSessionType(s.value)}
                  className="cursor-pointer rounded-[7px] border-none px-4 py-[7px] text-[13.5px] font-semibold"
                  style={{
                    backgroundColor: active ? "var(--ed-cta-bg)" : "transparent",
                    color: active ? "var(--ed-cta-fg)" : "var(--ed-ink-muted)",
                  }}
                >
                  {s.label}
                </button>
              )
            })}
          </div>
          {SESSION_TYPE_HINTS[sessionType] && (
            <p className="mt-1.5 text-[12px]" style={{ color: "var(--ed-ink-soft)" }}>
              {SESSION_TYPE_HINTS[sessionType]}
            </p>
          )}
        </div>

        {/* Scope chooser — recurring appointments in edit mode only */}
        {isEditing && isRecurring && (
          <div>
            <FieldLabel>Applies to</FieldLabel>
            <div
              className="inline-flex gap-0.5 rounded-[10px] border p-[3px]"
              role="radiogroup"
              aria-label="Applies to"
              style={{
                borderColor: "var(--ed-field-border)",
                backgroundColor: "var(--ed-field-bg)",
              }}
            >
              {SCOPE_OPTIONS.map((s) => {
                const active = scope === s.value
                return (
                  <button
                    key={s.value}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    onClick={() => setScope(s.value)}
                    className="cursor-pointer rounded-[7px] border-none px-4 py-[7px] text-[13.5px] font-semibold"
                    style={{
                      backgroundColor: active ? "var(--ed-cta-bg)" : "transparent",
                      color: active ? "var(--ed-cta-fg)" : "var(--ed-ink-muted)",
                    }}
                  >
                    {s.label}
                  </button>
                )
              })}
            </div>
          </div>
        )}

        {/* Repeats — create mode only */}
        {!isEditing && (
          <div>
            <FieldLabel>Repeats</FieldLabel>
            <div
              className="inline-flex gap-0.5 rounded-[10px] border p-[3px]"
              role="radiogroup"
              aria-label="Repeats"
              style={{
                borderColor: "var(--ed-field-border)",
                backgroundColor: "var(--ed-field-bg)",
              }}
            >
              {REPEAT_OPTIONS.map((r) => {
                const active = repeat === r.value
                return (
                  <button
                    key={r.value}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    onClick={() => setRepeat(r.value)}
                    className="cursor-pointer rounded-[7px] border-none px-4 py-[7px] text-[13.5px] font-semibold"
                    style={{
                      backgroundColor: active ? "var(--ed-cta-bg)" : "transparent",
                      color: active ? "var(--ed-cta-fg)" : "var(--ed-ink-muted)",
                    }}
                  >
                    {r.label}
                  </button>
                )
              })}
            </div>

            {repeat !== "none" && (
              <div className="ed-fade-in mt-3 flex flex-col gap-2">
                <div
                  className="inline-flex w-fit gap-0.5 rounded-[10px] border p-[3px]"
                  role="radiogroup"
                  aria-label="Ends"
                  style={{
                    borderColor: "var(--ed-field-border)",
                    backgroundColor: "var(--ed-field-bg)",
                  }}
                >
                  {(
                    [
                      { value: "count", label: "For N sessions" },
                      { value: "date", label: "Until date" },
                    ] as const
                  ).map((o) => {
                    const active = seriesEndMode === o.value
                    return (
                      <button
                        key={o.value}
                        type="button"
                        role="radio"
                        aria-checked={active}
                        onClick={() => setSeriesEndMode(o.value)}
                        className="cursor-pointer rounded-[7px] border-none px-3 py-[6px] text-[12.5px] font-semibold"
                        style={{
                          backgroundColor: active ? "var(--ed-cta-bg)" : "transparent",
                          color: active ? "var(--ed-cta-fg)" : "var(--ed-ink-muted)",
                        }}
                      >
                        {o.label}
                      </button>
                    )
                  })}
                </div>
                {seriesEndMode === "count" ? (
                  <input
                    type="number"
                    min={1}
                    max={104}
                    value={seriesCount}
                    onChange={(e) => setSeriesCount(e.target.value)}
                    aria-label="Number of sessions"
                    placeholder="Default: ~6 months"
                    className={FIELD_CLASS}
                    style={fieldStyle()}
                  />
                ) : (
                  <input
                    type="date"
                    value={seriesEndDate}
                    onChange={(e) => setSeriesEndDate(e.target.value)}
                    aria-label="Repeat until"
                    className={FIELD_CLASS}
                    style={fieldStyle()}
                  />
                )}
              </div>
            )}
          </div>
        )}

        {/* More options */}
        <div className="pt-3.5" style={{ borderTop: "1px solid var(--ed-hairline)" }}>
          <button
            type="button"
            onClick={() => setMoreOpen((v) => !v)}
            aria-expanded={moreOpen}
            className="flex cursor-pointer items-center gap-1.5 border-none bg-transparent p-0 text-[13px] font-semibold"
            style={{ color: "var(--ed-ink-muted)" }}
          >
            <ChevronRight
              size={15}
              className="transition-transform duration-150"
              style={{ transform: moreOpen ? "rotate(90deg)" : "none" }}
            />
            More options
            <span className="text-[12px] font-medium" style={{ color: "var(--ed-ink-soft)" }}>
              · note type, notes
            </span>
          </button>

          {moreOpen && (
            <div className="ed-fade-in mt-4 flex flex-col gap-[18px]">
              <div>
                <FieldLabel hint="Used when you start the session">Note type</FieldLabel>
                <Select value={noteType} onValueChange={changeNoteType}>
                  <SelectTrigger id="note-type" aria-label="Note type" className="w-full">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {noteTypes.length === 0 ? (
                      <SelectItem value={DEFAULT_NOTE_TYPE}>SOAP</SelectItem>
                    ) : (
                      noteTypes.map((nt) => (
                        <SelectItem key={nt.key} value={nt.key}>
                          {nt.label}
                        </SelectItem>
                      ))
                    )}
                  </SelectContent>
                </Select>
              </div>
              {collectedInputs.length > 0 && (
                <NoteInputFields
                  inputs={collectedInputs}
                  values={noteInputs}
                  onChange={changeNoteInput}
                  renderField={(input, control) => (
                    <div>
                      <FieldLabel hint={input.required ? "Required" : undefined}>
                        {input.label}
                      </FieldLabel>
                      {control}
                    </div>
                  )}
                  textClassName={FIELD_CLASS}
                  textStyle={fieldStyle()}
                />
              )}
              {bookingSeries && declaredInputs.length > 0 && (
                <p className="-mt-2 text-[12.5px]" style={{ color: "var(--ed-ink-soft)" }}>
                  You can add note details to each session once the series is booked.
                </p>
              )}
              {noteInputsRejected && (
                <p role="alert" className="-mt-2 text-[12.5px]" style={{ color: "var(--ed-status-noshow-fg)" }}>
                  These note details weren&apos;t accepted. Check them and try again.
                </p>
              )}
              <div>
                <FieldLabel>Notes</FieldLabel>
                <Textarea
                  value={notes}
                  aria-label="Notes"
                  onChange={(e) => setNotes(e.target.value)}
                  rows={3}
                  className="resize-y leading-relaxed"
                  style={fieldStyle()}
                />
              </div>
            </div>
          )}
        </div>
      </div>

      {/* Footer */}
      <div
        className="flex items-center justify-end gap-2.5 px-[22px] py-3.5"
        style={{ borderTop: "1px solid var(--ed-hairline)" }}
      >
        {isEditing && appointment.status !== "cancelled" && (
          <button
            type="button"
            onClick={() => setConfirmingCancel(true)}
            disabled={cancelMutation.isPending || cancelSeriesMutation.isPending}
            className="mr-auto cursor-pointer rounded-full border bg-transparent px-4 py-[9px] text-[13px] font-semibold disabled:opacity-50"
            style={{
              borderColor: "var(--ed-status-noshow-fg)",
              color: "var(--ed-status-noshow-fg)",
            }}
          >
            Cancel appointment
          </button>
        )}
        <button
          type="button"
          onClick={onClose}
          className="cursor-pointer rounded-full border bg-transparent px-[18px] py-[9px] text-[13.5px] font-semibold"
          style={{ borderColor: "var(--ed-field-border)", color: "var(--ed-ink-muted)" }}
        >
          {isEditing ? "Close" : "Cancel"}
        </button>
        <button
          type="button"
          disabled={!canSave || isSubmitting}
          onClick={() => void handleSubmit()}
          className="cursor-pointer rounded-full border-none px-[22px] py-[9px] text-[13.5px] font-bold disabled:cursor-not-allowed disabled:opacity-50"
          style={{ backgroundColor: "var(--ed-cta-bg)", color: "var(--ed-cta-fg)" }}
        >
          {isEditing ? "Save changes" : "Schedule"}
        </button>
      </div>
    </>
  )
}
