// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * NoteViewer Component Tests
 *
 * Covers SOAP rendering parity with the legacy SOAPViewer (document
 * layout, structured sub-field editing, clinician observation form,
 * save/cancel flows, PDF export, source verification, claim clicks)
 * plus the new Narrative path (single-textarea editor + save flow).
 */

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest"
import { act, render, screen, fireEvent, waitFor, within } from "@testing-library/react"
import { NoteViewer } from "../NoteViewer"
import { peopleWords } from "@/lib/peopleTerm"
import type {
  NoteContent,
  SessionStatus,
  SOAPNoteModel,
  StructuredSOAPNoteModel,
} from "@/types/sessions"
import { noteContentToJson } from "@/types/sessions"
import { displayedNote } from "@/lib/displayedNote"
import type { Note, NoteType } from "@/types/notes"
import {
  createMockNote,
  createMockSOAPNote,
  createMockStructuredSOAPNote,
} from "@/test/factories"
import {
  SECTION_SUBFIELDS,
  narrativeToStructured,
  structuredToNarrative,
} from "../SubFieldEditor"

vi.mock("@/lib/utils/pdfExport", () => ({
  exportSOAPToPDF: vi.fn(),
}))

vi.mock("@/lib/config", () => ({
  useConfig: () => ({ showVerificationBadges: true }),
}))

// Narrative with **Label:** sub-field format (matches backend to_narrative output)
const structuredNarrative: SOAPNoteModel = createMockSOAPNote({
  subjective:
    "**Chief Complaint:** Anxiety about work\n\n**Mood/Affect:** Anxious but hopeful\n\n**Symptoms:**\n- Insomnia\n- Racing thoughts\n\n**Client Narrative:** Describes stress at work",
  objective:
    "**Appearance:** Well-groomed\n\n**Behavior:** Cooperative\n\n**Speech:** Normal rate\n\n**Thought Process:** Linear\n\n**Affect Observed:** Congruent",
  assessment:
    "**Clinical Impression:** Improving\n\n**Progress:** Moderate\n\n**Risk Assessment:** No concerns\n\n**Functioning Level:** Good",
  plan:
    "**Interventions Used:**\n- CBT restructuring\n\n**Homework Assignments:**\n- Daily mindfulness\n\n**Next Steps:**\n- Review next session\n\n**Next Session:** One week",
})

// Simple flat narrative (no **Label:** markers)
const plainNarrative: SOAPNoteModel = createMockSOAPNote({
  subjective: "Patient reports feeling better",
  objective: "Patient appears calm",
  assessment: "Continued progress",
  plan: "Continue weekly sessions",
})

const PDF_META = {
  patient_name: "Doe, Jane",
  session_number: 1,
  session_date: "2024-01-15T14:30:00Z",
}

const TOTAL_SUBFIELDS = Object.values(SECTION_SUBFIELDS)
  .reduce((sum, fields) => sum + fields.length, 0)

// ClinicalObservationForm adds 2 textareas + 4 text inputs (appearance, eye contact, psychomotor notes, attitude)
const CLINICAL_OBS_TEXTBOXES = 6

function asSoapContent(note: SOAPNoteModel | null): NoteContent | null {
  return note ? { note_type: "soap", ...note } : null
}

interface LegacyRenderOpts {
  note?: NoteContent | null
  noteEdited?: NoteContent | null
  status?: SessionStatus
  noteType?: NoteType
  structured?: StructuredSOAPNoteModel | null
  readonly?: boolean
  onSave?: (edited: NoteContent) => void
  onClaimClick?: (ids: number[]) => void
}

function buildNoteForTest(opts: LegacyRenderOpts): Note {
  const noteType = opts.noteType ?? opts.note?.note_type ?? "soap"
  const content: Record<string, unknown> | null = opts.structured
    ? (opts.structured as unknown as Record<string, unknown>)
    : opts.note
      ? noteContentToJson(opts.note)
      : null
  return createMockNote({
    note_type: noteType,
    content,
    finalized_at: opts.status === "finalized" ? "2024-01-15T15:00:00Z" : null,
  })
}

const EDITABLE_STATUSES: ReadonlySet<SessionStatus> = new Set(["pending_review"])

function renderViewer(overrides: LegacyRenderOpts = {}) {
  const status = overrides.status ?? "pending_review"
  const noteContent = "note" in overrides
    ? overrides.note
    : asSoapContent(structuredNarrative)
  const note = buildNoteForTest({ ...overrides, note: noteContent, status })
  const effectiveReadonly =
    overrides.readonly === true || !EDITABLE_STATUSES.has(status)
  return render(
    <NoteViewer
      note={note}
      pendingEdited={overrides.noteEdited ?? null}
      readonly={effectiveReadonly}
      pdfMetadata={PDF_META}
      onSave={overrides.onSave ?? (() => {})}
      onClaimClick={overrides.onClaimClick}
    />,
  )
}

describe("NoteViewer (SOAP)", () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  describe("Document View", () => {
    it("renders all four SOAP section headers simultaneously", () => {
      renderViewer()

      expect(screen.getByText("Subjective")).toBeInTheDocument()
      expect(screen.getByText("Objective")).toBeInTheDocument()
      expect(screen.getByText("Assessment")).toBeInTheDocument()
      expect(screen.getByText("Plan")).toBeInTheDocument()
    })

    it("renders sections in S-O-A-P order", () => {
      const { container } = renderViewer()

      const headings = container.querySelectorAll("h4")
      const labels = Array.from(headings).map((h) => h.textContent)
      expect(labels).toEqual(["Subjective", "Objective", "Assessment", "Plan"])
    })

    it("displays all section content simultaneously without tab switching", () => {
      renderViewer()

      expect(screen.getByText("Anxiety about work")).toBeInTheDocument()
      expect(screen.getByText("Well-groomed")).toBeInTheDocument()
      expect(screen.getByText("Improving")).toBeInTheDocument()
      expect(screen.getByText("One week")).toBeInTheDocument()
    })

    it("renders sub-field labels as headings from narrative format", () => {
      renderViewer()

      expect(screen.getByText("Chief Complaint")).toBeInTheDocument()
      expect(screen.getByText("Mood/Affect")).toBeInTheDocument()
      expect(screen.getByText("Clinical Impression")).toBeInTheDocument()
      expect(screen.getByText("Risk Assessment")).toBeInTheDocument()
    })

    it("renders plain text without sub-field headings", () => {
      renderViewer({ note: asSoapContent(plainNarrative) })

      expect(screen.getByText("Patient reports feeling better")).toBeInTheDocument()
      expect(screen.queryByText("Chief Complaint")).not.toBeInTheDocument()
    })

    it("opens an empty editable SOAP form when no content yet and the user can edit", () => {
      renderViewer({ note: null })

      // No dead-end card.
      expect(screen.queryByText("SOAP note not yet generated")).not.toBeInTheDocument()
      // Edit-mode actions are present so the clinician can type and save.
      expect(screen.getByRole("button", { name: /save changes/i })).toBeInTheDocument()
      // Manual-mode hides the AI Generated badge.
      expect(screen.queryByText("AI Generated")).not.toBeInTheDocument()
    })

    it("still shows the empty state when the viewer is read-only", () => {
      renderViewer({ note: null, status: "finalized" })

      expect(screen.getByText("SOAP note not yet generated")).toBeInTheDocument()
    })

    it("displays AI Generated badge when no edited version", () => {
      renderViewer()

      expect(screen.getByText("AI Generated")).toBeInTheDocument()
    })

    it("displays Edited badge when edited version exists", () => {
      renderViewer({
        noteEdited: asSoapContent(structuredNarrative),
        status: "finalized",
      })

      expect(screen.getByText("Edited")).toBeInTheDocument()
    })

    it("displays edited version when both original and edited exist", () => {
      const edited = createMockSOAPNote({ subjective: "Edited subjective" })
      renderViewer({ noteEdited: asSoapContent(edited) })

      expect(screen.getByText("Edited subjective")).toBeInTheDocument()
    })

    it("shows 'Based on transcript' zone in the Objective section of a drafted note", () => {
      renderViewer()

      expect(screen.getByText("Based on transcript")).toBeInTheDocument()
    })

    it("keeps the zone once the clinician edits a drafted note", () => {
      renderViewer({ noteEdited: asSoapContent(plainNarrative) })

      expect(screen.getByText("Based on transcript")).toBeInTheDocument()
    })

    it("renders ClinicalObservationForm alongside the transcript zone", () => {
      renderViewer()

      expect(screen.getByText("Based on transcript")).toBeInTheDocument()
      expect(screen.getByText("Clinician Observations")).toBeInTheDocument()
    })

    describe("a note not drafted from a session transcript", () => {
      const handWritten = noteContentToJson(asSoapContent(plainNarrative)!)

      it.each([
        ["written by hand on a session", { content: null, content_edited: handWritten }],
        ["written by hand with no session", { session_id: null, content: null, content_edited: handWritten }],
        ["dictated, with no session", { session_id: null, content: handWritten }],
        ["imported", { content: handWritten, imported: true }],
      ])("%s shows its Objective with no 'Based on transcript' label", (_case, fields) => {
        render(
          <NoteViewer
            note={createMockNote({ ...fields, finalized_at: "2024-01-15T15:00:00Z" })}
            readonly
          />,
        )

        expect(screen.getByText("Objective")).toBeInTheDocument()
        expect(screen.getByText("Patient appears calm")).toBeInTheDocument()
        expect(screen.queryByText("Based on transcript")).not.toBeInTheDocument()
      })
    })
  })

  describe("Sub-Field Editing", () => {
    it("shows sub-field textareas when entering edit mode", () => {
      renderViewer()
      fireEvent.click(screen.getByText("Edit"))

      const textareas = screen.getAllByRole("textbox")
      expect(textareas).toHaveLength(TOTAL_SUBFIELDS + CLINICAL_OBS_TEXTBOXES)
    })

    it("shows labeled sub-fields for each SOAP section", () => {
      renderViewer()
      fireEvent.click(screen.getByText("Edit"))

      // Subjective sub-fields
      expect(screen.getByText("Chief Complaint")).toBeInTheDocument()
      expect(screen.getByText("Mood/Affect")).toBeInTheDocument()
      expect(screen.getByText("Symptoms")).toBeInTheDocument()
      expect(screen.getByText("Client Narrative")).toBeInTheDocument()

      // Objective sub-fields (Appearance appears twice: SubFieldEditor + ClinicalObsForm)
      expect(screen.getAllByText("Appearance").length).toBeGreaterThanOrEqual(1)
      expect(screen.getByText("Behavior")).toBeInTheDocument()
      expect(screen.getByText("Thought Process")).toBeInTheDocument()

      // Assessment sub-fields
      expect(screen.getByText("Clinical Impression")).toBeInTheDocument()
      expect(screen.getByText("Risk Assessment")).toBeInTheDocument()
      expect(screen.getByText("Functioning Level")).toBeInTheDocument()

      // Plan sub-fields
      expect(screen.getByText("Interventions Used")).toBeInTheDocument()
      expect(screen.getByText("Homework Assignments")).toBeInTheDocument()
      expect(screen.getByText("Next Steps")).toBeInTheDocument()
      expect(screen.getByText("Next Session")).toBeInTheDocument()
    })

    it("associates sub-field labels with editable textareas", () => {
      renderViewer()
      fireEvent.click(screen.getByText("Edit"))

      expect(screen.getByRole("textbox", { name: "Chief Complaint" })).toHaveValue(
        "Anxiety about work",
      )
      expect(screen.getByRole("textbox", { name: "Symptoms" })).toHaveValue(
        "Insomnia\nRacing thoughts",
      )
      expect(screen.getByRole("textbox", { name: "Clinical Impression" })).toHaveValue(
        "Improving",
      )
      expect(screen.getByRole("textbox", { name: "Next Session" })).toHaveValue(
        "One week",
      )
    })

    it("populates sub-fields from narrative **Label:** text", () => {
      renderViewer()
      fireEvent.click(screen.getByText("Edit"))

      const textareas = screen.getAllByRole("textbox")
      // chief_complaint is first sub-field of subjective
      expect(textareas[0]).toHaveValue("Anxiety about work")
      // mood_affect is second
      expect(textareas[1]).toHaveValue("Anxious but hopeful")
    })

    it("renders list fields as one item per line", () => {
      renderViewer()
      fireEvent.click(screen.getByText("Edit"))

      const textareas = screen.getAllByRole("textbox")
      // symptoms is 3rd sub-field of subjective (index 2)
      expect(textareas[2]).toHaveValue("Insomnia\nRacing thoughts")
    })

    it("populates plain text into catch-all sub-field", () => {
      renderViewer({ note: asSoapContent(plainNarrative) })
      fireEvent.click(screen.getByText("Edit"))

      const textareas = screen.getAllByRole("textbox")
      // Plain subjective text falls back to client_narrative (index 3)
      expect(textareas[3]).toHaveValue("Patient reports feeling better")
    })

    it("produces correct narrative output on save", () => {
      const mockOnSave = vi.fn()
      renderViewer({ onSave: mockOnSave })

      fireEvent.click(screen.getByText("Edit"))
      fireEvent.click(screen.getByText("Save Changes"))

      expect(mockOnSave).toHaveBeenCalledTimes(1)
      const saved = mockOnSave.mock.calls[0][0] as NoteContent
      expect(saved.note_type).toBe("soap")
      if (saved.note_type !== "soap") return
      expect(saved.subjective).toContain("**Chief Complaint:** Anxiety about work")
      expect(saved.subjective).toContain("**Symptoms:**\n- Insomnia\n- Racing thoughts")
      expect(saved.objective).toContain("**Behavior:** Cooperative")
      expect(saved.assessment).toContain("**Risk Assessment:** No concerns")
      expect(saved.plan).toContain("**Next Session:** One week")
    })

    it("preserves content through narrative-to-structured round-trip", () => {
      const structured = narrativeToStructured(structuredNarrative)
      const roundTripped = structuredToNarrative(structured)

      expect(roundTripped.subjective).toContain("Anxiety about work")
      expect(roundTripped.subjective).toContain("Insomnia")
      expect(roundTripped.subjective).toContain("Racing thoughts")
      expect(roundTripped.objective).toContain("Well-groomed")
      expect(roundTripped.assessment).toContain("No concerns")
      expect(roundTripped.plan).toContain("One week")
    })

    it("reflects edits in saved output", () => {
      const mockOnSave = vi.fn()
      renderViewer({ onSave: mockOnSave })

      fireEvent.click(screen.getByText("Edit"))

      // Change the chief complaint (first textarea)
      const textareas = screen.getAllByRole("textbox")
      fireEvent.change(textareas[0], { target: { value: "Depression symptoms" } })

      fireEvent.click(screen.getByText("Save Changes"))

      const saved = mockOnSave.mock.calls[0][0] as NoteContent
      if (saved.note_type !== "soap") throw new Error("expected soap")
      expect(saved.subjective).toContain("**Chief Complaint:** Depression symptoms")
    })

    it("exits edit mode after saving", () => {
      renderViewer()

      fireEvent.click(screen.getByText("Edit"))
      expect(screen.getByText("Save Changes")).toBeInTheDocument()

      fireEvent.click(screen.getByText("Save Changes"))
      expect(screen.queryByText("Save Changes")).not.toBeInTheDocument()
    })

    it("stays in edit mode with the edit when the save is refused", async () => {
      renderViewer({ onSave: () => Promise.reject(new Error("refused")) })

      fireEvent.click(screen.getByText("Edit"))
      fireEvent.change(screen.getAllByRole("textbox")[0], {
        target: { value: "Depression symptoms" },
      })
      fireEvent.click(screen.getByText("Save Changes"))

      await act(() => Promise.resolve())
      expect(screen.getByRole("button", { name: "Save Changes" })).toBeEnabled()
      expect(screen.getAllByRole("textbox")[0]).toHaveValue("Depression symptoms")
      expect(screen.getAllByRole("textbox")[0]).toBeEnabled()
    })

    it("locks the editor while the save is in flight and closes it once the save lands", async () => {
      let land = () => {}
      const onSave = vi.fn(() => new Promise<void>((resolve) => (land = resolve)))
      renderViewer({ onSave })

      fireEvent.click(screen.getByText("Edit"))
      fireEvent.click(screen.getByText("Save Changes"))

      const saving = screen.getByRole("button", { name: "Saving…" })
      expect(saving).toBeDisabled()
      expect(screen.getByRole("button", { name: "Cancel" })).toBeDisabled()
      for (const field of screen.getAllByRole("textbox")) expect(field).toBeDisabled()
      fireEvent.click(saving)
      expect(onSave).toHaveBeenCalledTimes(1)

      await act(async () => land())
      expect(screen.queryByRole("button", { name: /saving|save changes/i })).not.toBeInTheDocument()
      fireEvent.click(screen.getByText("Edit"))
      expect(screen.getByRole("button", { name: "Save Changes" })).toBeEnabled()
    })
  })

  describe("Clinician Observations", () => {
    it("renders form in Objective section for pending_review", () => {
      renderViewer()

      expect(screen.getByText("Clinician Observations")).toBeInTheDocument()
    })

    it("hides form when status is finalized", () => {
      renderViewer({ status: "finalized" })

      expect(screen.queryByText("Clinician Observations")).not.toBeInTheDocument()
    })

    it("hides form when readonly", () => {
      renderViewer({ readonly: true })

      expect(screen.queryByText("Clinician Observations")).not.toBeInTheDocument()
    })

    it("renders form in both view and edit modes", () => {
      renderViewer()
      expect(screen.getByText("Clinician Observations")).toBeInTheDocument()

      fireEvent.click(screen.getByText("Edit"))
      expect(screen.getByText("Clinician Observations")).toBeInTheDocument()
    })
  })

  describe("Save & Cancel", () => {
    it("shows Save Changes and Cancel buttons in edit mode", () => {
      renderViewer()

      fireEvent.click(screen.getByText("Edit"))

      expect(screen.getByText("Save Changes")).toBeInTheDocument()
      expect(screen.getByText("Cancel")).toBeInTheDocument()
    })

    it("cancels without dialog when no changes made", () => {
      renderViewer()

      fireEvent.click(screen.getByText("Edit"))
      fireEvent.click(screen.getByText("Cancel"))

      expect(screen.queryByText("Unsaved Changes")).not.toBeInTheDocument()
      expect(screen.queryByText("Save Changes")).not.toBeInTheDocument()
    })

    it("shows confirmation dialog when canceling with changes", async () => {
      renderViewer()

      fireEvent.click(screen.getByText("Edit"))

      const textarea = screen.getAllByRole("textbox")[0]
      fireEvent.change(textarea, { target: { value: "Changed" } })

      fireEvent.click(screen.getByText("Cancel"))

      await waitFor(() => {
        expect(screen.getByText("Unsaved Changes")).toBeInTheDocument()
      })
    })

    it("returns to edit mode when Keep Editing clicked", async () => {
      renderViewer()

      fireEvent.click(screen.getByText("Edit"))

      const textarea = screen.getAllByRole("textbox")[0]
      fireEvent.change(textarea, { target: { value: "Changed" } })

      fireEvent.click(screen.getByText("Cancel"))

      await waitFor(() => {
        expect(screen.getByText("Keep Editing")).toBeInTheDocument()
      })

      fireEvent.click(screen.getByText("Keep Editing"))

      await waitFor(() => {
        expect(screen.queryByText("Unsaved Changes")).not.toBeInTheDocument()
      })
      expect(screen.getByText("Save Changes")).toBeInTheDocument()
    })

    it("discards changes and exits edit mode when confirmed", async () => {
      renderViewer()

      fireEvent.click(screen.getByText("Edit"))

      const textarea = screen.getAllByRole("textbox")[0]
      fireEvent.change(textarea, { target: { value: "Changed" } })

      fireEvent.click(screen.getByText("Cancel"))

      await waitFor(() => {
        expect(screen.getByText("Discard Changes")).toBeInTheDocument()
      })

      fireEvent.click(screen.getByText("Discard Changes"))

      await waitFor(() => {
        expect(screen.queryByText("Save Changes")).not.toBeInTheDocument()
      })
    })
  })

  describe("PDF Export", () => {
    it("calls exportSOAPToPDF with metadata and note", async () => {
      const { exportSOAPToPDF } = await import("@/lib/utils/pdfExport")
      renderViewer()

      fireEvent.click(screen.getByText("Export PDF"))

      expect(exportSOAPToPDF).toHaveBeenCalledWith(PDF_META, structuredNarrative, peopleWords("clients"))
    })

    it("uses edited note for export when available", async () => {
      const { exportSOAPToPDF } = await import("@/lib/utils/pdfExport")
      const edited = createMockSOAPNote({ subjective: "Edited" })
      renderViewer({ noteEdited: asSoapContent(edited) })

      fireEvent.click(screen.getByText("Export PDF"))

      expect(exportSOAPToPDF).toHaveBeenCalledWith(PDF_META, edited, peopleWords("clients"))
    })

    it("shows Export PDF button regardless of status", () => {
      renderViewer({ status: "finalized" })

      expect(screen.getByText("Export PDF")).toBeInTheDocument()
    })
  })

  describe("Readonly & Status", () => {
    it("shows Edit button for pending_review status", () => {
      renderViewer({ status: "pending_review" })

      expect(screen.getByText("Edit")).toBeInTheDocument()
    })

    it("hides Edit button for finalized status", () => {
      renderViewer({ status: "finalized" })

      expect(screen.queryByText("Edit")).not.toBeInTheDocument()
    })

    it("hides Edit button in readonly mode", () => {
      renderViewer({ readonly: true })

      expect(screen.queryByText("Edit")).not.toBeInTheDocument()
    })

    const nonEditableStatuses = ["queued", "processing", "failed"] as const
    nonEditableStatuses.forEach((status) => {
      it(`hides Edit button for ${status} status`, () => {
        renderViewer({ status })

        expect(screen.queryByText("Edit")).not.toBeInTheDocument()
      })
    })
  })

  describe("Source Verification Indicators", () => {
    const structuredNote = createMockStructuredSOAPNote()

    function renderStructuredViewer(overrides: LegacyRenderOpts = {}) {
      return renderViewer({
        structured: structuredNote,
        ...overrides,
      })
    }

    it("shows '(unverified)' for claims with no source references", () => {
      renderStructuredViewer()

      const unverifiedBadges = screen.getAllByText("(unverified)")
      expect(unverifiedBadges.length).toBeGreaterThan(0)
    })

    it("shows 'sourced' for claims with source references", () => {
      renderStructuredViewer()

      const sourcedBadges = screen.getAllByText("sourced")
      expect(sourcedBadges.length).toBeGreaterThan(0)
    })

    it("shows unverified indicator for objective.appearance (no sources)", () => {
      renderStructuredViewer()

      // appearance has no source_segment_ids in the factory
      expect(screen.getByText("Well-groomed, appropriately dressed.")).toBeInTheDocument()
      const unverifiedBadges = screen.getAllByText("(unverified)")
      expect(unverifiedBadges.length).toBeGreaterThan(0)
    })

    it("shows sourced indicator for subjective.chief_complaint (has sources)", () => {
      renderStructuredViewer()

      // chief_complaint has source_segment_ids [0, 1] in the factory
      expect(screen.getByText("Patient reports feeling anxious.")).toBeInTheDocument()
      const sourcedBadges = screen.getAllByText("sourced")
      expect(sourcedBadges.length).toBeGreaterThan(0)
    })

    it("does not show source indicators in edit mode", () => {
      renderStructuredViewer()

      fireEvent.click(screen.getByText("Edit"))

      expect(screen.queryByText("(unverified)")).not.toBeInTheDocument()
      expect(screen.queryByText("sourced")).not.toBeInTheDocument()
    })

    it("marks an empty section and an empty sub-field quietly rather than as note content", () => {
      renderViewer({
        note: asSoapContent(
          createMockSOAPNote({
            subjective: "**Mood/Affect:** Brighter\n\n**Sleep:**",
            objective: "Calm",
            assessment: "",
            plan: "Not stated.",
          }),
        ),
      })

      const assessment = screen.getByRole("heading", { name: "Assessment" }).parentElement!
      expect(within(assessment).getByText("Nothing entered")).toHaveClass("select-none")
      const sleep = screen.getByRole("heading", { name: "Sleep" }).parentElement!
      expect(within(sleep).getByText("Nothing entered")).toBeInTheDocument()
      expect(screen.getAllByText("Nothing entered")).toHaveLength(2)
      expect(screen.queryByText("No content")).not.toBeInTheDocument()
      expect(screen.getByText("Not stated.")).toBeInTheDocument()
    })

    it("falls back to NarrativeContent when no structured data", () => {
      // Default mockSession has soap_note_structured: null
      renderViewer()

      // Should render via NarrativeContent — no source indicators
      expect(screen.queryByText("(unverified)")).not.toBeInTheDocument()
      expect(screen.queryByText("sourced")).not.toBeInTheDocument()
      // But content still renders from narrative
      expect(screen.getByText("Anxiety about work")).toBeInTheDocument()
    })

    it("applies yellow highlight styling to unverified claims", () => {
      const { container } = renderStructuredViewer()

      const highlighted = container.querySelectorAll(".border-yellow-400")
      expect(highlighted.length).toBeGreaterThan(0)
    })

    it("does not apply yellow highlight to verified claims", () => {
      const { container } = renderStructuredViewer()

      // Verified claims should not have yellow border
      // chief_complaint is verified — check its content is not in a yellow highlight
      const allHighlighted = container.querySelectorAll(".border-yellow-400")
      const highlightedTexts = Array.from(allHighlighted).map((el) => el.textContent)
      const verifiedText = "Patient reports feeling anxious."
      const hasVerifiedInHighlight = highlightedTexts.some((t) => t?.includes(verifiedText))
      expect(hasVerifiedInHighlight).toBe(false)
    })
  })

  describe("Claim Click Handlers", () => {
    const structuredNote = createMockStructuredSOAPNote()

    function renderClickableViewer(overrides: LegacyRenderOpts = {}) {
      return renderViewer({
        structured: structuredNote,
        ...overrides,
      })
    }

    it("calls onClaimClick with source_segment_ids when verified claim is clicked", () => {
      const mockOnClaimClick = vi.fn()
      renderClickableViewer({ onClaimClick: mockOnClaimClick })

      // chief_complaint has source_segment_ids [0, 1]
      const claimText = screen.getByText("Patient reports feeling anxious.")
      const clickable = claimText.closest("[role='button']")
      expect(clickable).not.toBeNull()
      fireEvent.click(clickable!)

      expect(mockOnClaimClick).toHaveBeenCalledWith([0, 1])
    })

    it("does not make unverified claims clickable", () => {
      const mockOnClaimClick = vi.fn()
      renderClickableViewer({ onClaimClick: mockOnClaimClick })

      // appearance has no source_segment_ids — should not be clickable
      const unverifiedText = screen.getByText("Well-groomed, appropriately dressed.")
      const wrapper = unverifiedText.closest("[role='button']")
      expect(wrapper).toBeNull()
    })

    it("does not render click handlers when onClaimClick is not provided", () => {
      const { container } = renderClickableViewer()

      // No role="button" on any claims since no onClaimClick
      const buttons = container.querySelectorAll("[role='button']")
      expect(buttons).toHaveLength(0)
    })

    it("does not render click handlers in edit mode", () => {
      const mockOnClaimClick = vi.fn()
      renderClickableViewer({ onClaimClick: mockOnClaimClick })

      fireEvent.click(screen.getByText("Edit"))

      const buttons = screen.queryAllByRole("button")
      // Only real buttons (Save, Cancel, Export PDF), not claim buttons
      const claimButtons = buttons.filter(
        (b) => !b.textContent?.match(/Save|Cancel|Export|Edit/)
      )
      expect(claimButtons).toHaveLength(0)
    })

    it("supports keyboard activation on verified claims", () => {
      const mockOnClaimClick = vi.fn()
      renderClickableViewer({ onClaimClick: mockOnClaimClick })

      const claimText = screen.getByText("Patient reports feeling anxious.")
      const clickable = claimText.closest("[role='button']")
      expect(clickable).not.toBeNull()

      fireEvent.keyDown(clickable!, { key: "Enter" })
      expect(mockOnClaimClick).toHaveBeenCalledWith([0, 1])

      mockOnClaimClick.mockClear()
      fireEvent.keyDown(clickable!, { key: " " })
      expect(mockOnClaimClick).toHaveBeenCalledWith([0, 1])
    })
  })
})

describe("NoteViewer (Narrative)", () => {
  const narrativeContent: NoteContent = {
    note_type: "narrative",
    body: "Met with client to review progress on coping strategies; client reports steady improvement.",
  }

  function renderNarrative(overrides: LegacyRenderOpts = {}) {
    const status = overrides.status ?? "pending_review"
    const noteContent = "note" in overrides ? overrides.note : narrativeContent
    const note = buildNoteForTest({
      ...overrides,
      note: noteContent,
      noteType: "narrative",
      status,
    })
    const effectiveReadonly =
      overrides.readonly === true || !EDITABLE_STATUSES.has(status)
    return render(
      <NoteViewer
        note={note}
        pendingEdited={overrides.noteEdited ?? null}
        readonly={effectiveReadonly}
        onSave={overrides.onSave ?? (() => {})}
      />,
    )
  }

  beforeEach(() => {
    vi.clearAllMocks()
  })

  it("renders the narrative body in view mode", () => {
    renderNarrative()

    expect(screen.getByText(/Met with client to review progress/)).toBeInTheDocument()
  })

  it("marks an empty body quietly rather than as note content", () => {
    renderNarrative({ note: { note_type: "narrative", body: "  " } })

    expect(screen.getByText("Nothing entered")).toHaveClass("select-none")
    expect(screen.queryByText("No content")).not.toBeInTheDocument()
  })

  it("does not render SOAP section headers", () => {
    renderNarrative()

    expect(screen.queryByText("Subjective")).not.toBeInTheDocument()
    expect(screen.queryByText("Objective")).not.toBeInTheDocument()
    expect(screen.queryByText("Assessment")).not.toBeInTheDocument()
    expect(screen.queryByText("Plan")).not.toBeInTheDocument()
  })

  it("opens an empty editable textarea when no content yet and the user can edit", () => {
    renderNarrative({ note: null })

    expect(screen.queryByText("Narrative note not yet generated")).not.toBeInTheDocument()
    expect(screen.getByRole("textbox", { name: /narrative note body/i })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: /save changes/i })).toBeInTheDocument()
    expect(screen.queryByText("AI Generated")).not.toBeInTheDocument()
  })

  it("still shows the empty state when the viewer is read-only", () => {
    renderNarrative({ note: null, status: "finalized" })

    expect(screen.getByText("Narrative note not yet generated")).toBeInTheDocument()
  })

  it("uses the edited body when provided", () => {
    const edited: NoteContent = { note_type: "narrative", body: "Edited narrative body." }
    renderNarrative({ noteEdited: edited })

    expect(screen.getByText("Edited narrative body.")).toBeInTheDocument()
    expect(screen.getByText("Edited")).toBeInTheDocument()
  })

  it("shows AI Generated badge when no edited version", () => {
    renderNarrative()

    expect(screen.getByText("AI Generated")).toBeInTheDocument()
  })

  it("shows a single textarea in edit mode pre-filled with the body", () => {
    renderNarrative()

    fireEvent.click(screen.getByText("Edit"))

    const textareas = screen.getAllByRole("textbox")
    expect(textareas).toHaveLength(1)
    expect(textareas[0]).toHaveValue(narrativeContent.body)
  })

  it("locks the body while the save is in flight", async () => {
    let land = () => {}
    const onSave = vi.fn(() => new Promise<void>((resolve) => (land = resolve)))
    renderNarrative({ onSave })

    fireEvent.click(screen.getByText("Edit"))
    fireEvent.click(screen.getByText("Save Changes"))

    expect(screen.getByRole("textbox", { name: /narrative note body/i })).toBeDisabled()
    expect(screen.getByRole("button", { name: "Saving…" })).toBeDisabled()
    await act(async () => land())
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument()
  })

  it("calls onSave with the edited body on save", () => {
    const onSave = vi.fn()
    renderNarrative({ onSave })

    fireEvent.click(screen.getByText("Edit"))
    const textarea = screen.getByRole("textbox")
    fireEvent.change(textarea, { target: { value: "New body text" } })
    fireEvent.click(screen.getByText("Save Changes"))

    expect(onSave).toHaveBeenCalledTimes(1)
    expect(onSave).toHaveBeenCalledWith({ note_type: "narrative", body: "New body text" })
  })

  it("exits edit mode after saving", () => {
    renderNarrative()

    fireEvent.click(screen.getByText("Edit"))
    fireEvent.click(screen.getByText("Save Changes"))

    expect(screen.queryByText("Save Changes")).not.toBeInTheDocument()
  })

  it("hides Edit button when status is finalized", () => {
    renderNarrative({ status: "finalized" })

    expect(screen.queryByText("Edit")).not.toBeInTheDocument()
  })

  it("hides Edit button when readonly", () => {
    renderNarrative({ readonly: true })

    expect(screen.queryByText("Edit")).not.toBeInTheDocument()
  })

  it("prompts to discard when canceling with unsaved changes", async () => {
    renderNarrative()

    fireEvent.click(screen.getByText("Edit"))
    const textarea = screen.getByRole("textbox")
    fireEvent.change(textarea, { target: { value: "Modified" } })
    fireEvent.click(screen.getByText("Cancel"))

    await waitFor(() => {
      expect(screen.getByText("Unsaved Changes")).toBeInTheDocument()
    })
  })

  it("cancels cleanly when no edits made", () => {
    renderNarrative()

    fireEvent.click(screen.getByText("Edit"))
    fireEvent.click(screen.getByText("Cancel"))

    expect(screen.queryByText("Unsaved Changes")).not.toBeInTheDocument()
    expect(screen.queryByText("Save Changes")).not.toBeInTheDocument()
  })
})

describe("read-only deployment mode", () => {
  afterEach(() => vi.unstubAllEnvs())

  describe("SOAP notes", () => {
    it("hides the Edit button but still renders note content when the deployment flag is set", () => {
      vi.stubEnv("NEXT_PUBLIC_READ_ONLY", "true")
      renderViewer()

      expect(screen.queryByText("Edit")).not.toBeInTheDocument()
      expect(screen.getByText("Anxiety about work")).toBeInTheDocument()
    })

    it("shows the Edit button when the deployment flag is unset", () => {
      renderViewer()

      expect(screen.getByText("Edit")).toBeInTheDocument()
    })

    it("does not auto-open a blank note into edit mode when the deployment flag is set", () => {
      vi.stubEnv("NEXT_PUBLIC_READ_ONLY", "true")
      renderViewer({ note: null })

      expect(screen.getByText("SOAP note not yet generated")).toBeInTheDocument()
      expect(screen.queryAllByRole("textbox")).toHaveLength(0)
    })
  })

  describe("Narrative notes", () => {
    // renderNarrative() is scoped inside the "NoteViewer (Narrative)" describe
    // above, so this block builds its own narrative note via the module-level
    // buildNoteForTest() instead of reaching into that closure.
    const narrativeReadOnlyContent: NoteContent = {
      note_type: "narrative",
      body: "Met with client to review progress on coping strategies.",
    }

    function renderNarrativeForReadOnlyTests(overrides: LegacyRenderOpts = {}) {
      const status = overrides.status ?? "pending_review"
      const noteContent = "note" in overrides ? overrides.note : narrativeReadOnlyContent
      const note = buildNoteForTest({
        ...overrides,
        note: noteContent,
        noteType: "narrative",
        status,
      })
      return render(
        <NoteViewer
          note={note}
          pendingEdited={overrides.noteEdited ?? null}
          readonly={overrides.readonly === true ? true : false}
          onSave={overrides.onSave ?? (() => {})}
        />,
      )
    }

    it("hides the Edit button but still renders note content when the deployment flag is set", () => {
      vi.stubEnv("NEXT_PUBLIC_READ_ONLY", "true")
      renderNarrativeForReadOnlyTests()

      expect(screen.queryByText("Edit")).not.toBeInTheDocument()
      expect(screen.getByText(/Met with client to review progress/)).toBeInTheDocument()
    })

    it("shows the Edit button when the deployment flag is unset", () => {
      renderNarrativeForReadOnlyTests()

      expect(screen.getByText("Edit")).toBeInTheDocument()
    })

    it("does not auto-open a blank note into edit mode when the deployment flag is set", () => {
      vi.stubEnv("NEXT_PUBLIC_READ_ONLY", "true")
      renderNarrativeForReadOnlyTests({ note: null })

      expect(screen.getByText("Narrative note not yet generated")).toBeInTheDocument()
      expect(screen.queryAllByRole("textbox")).toHaveLength(0)
    })
  })
})

describe("a drafted SOAP note stored structured only", () => {
  // Generation stores the four structured sections and no narrative beside
  // them, which is what the editor opens from.
  function draftedNote(): Note {
    const { narrative: _omitted, ...sections } = createMockStructuredSOAPNote()
    return createMockNote({ content: sections as unknown as Record<string, unknown> })
  }

  it("opens in the editor with each field filled from the draft", () => {
    const note = draftedNote()
    render(<NoteViewer note={note} onSave={() => {}} />)
    fireEvent.click(screen.getByText("Edit"))
    expect(screen.getByLabelText("Chief Complaint")).toHaveValue(
      (note.content as { subjective: { chief_complaint: { text: string } } }).subjective
        .chief_complaint.text,
    )
  })

  it("shows the saved edit after a reload, not the draft", async () => {
    const onSave = vi.fn()
    const note = draftedNote()
    const { unmount } = render(<NoteViewer note={note} onSave={onSave} />)
    fireEvent.click(screen.getByText("Edit"))
    fireEvent.change(screen.getByLabelText("Next Steps"), {
      target: { value: "Practice paced breathing" },
    })
    fireEvent.click(screen.getByText("Save Changes"))
    unmount()

    // What the server returns on reload: the draft untouched, the edit beside it.
    const saved = { ...note, content_edited: noteContentToJson(onSave.mock.calls[0][0]) }
    render(<NoteViewer note={saved} onSave={onSave} />)

    expect(screen.getByText("Edited")).toBeInTheDocument()
    expect(screen.getByText(/Practice paced breathing/)).toBeInTheDocument()
    expect(screen.queryByText("Review progress next session")).not.toBeInTheDocument()
    // The draft's source references do not attach to the clinician's text.
    expect(screen.queryByText("(unverified)")).not.toBeInTheDocument()
  })

  it("exports to PDF exactly what it shows", async () => {
    const { exportSOAPToPDF } = await import("@/lib/utils/pdfExport")
    const note = createMockNote({
      ...draftedNote(),
      content_edited: { ...createMockSOAPNote({ plan: "Practice paced breathing" }) },
    })
    render(<NoteViewer note={note} pdfMetadata={PDF_META} />)

    fireEvent.click(screen.getByText("Export PDF"))

    const { note_type: _type, ...shown } = displayedNote(note).content as NoteContent & {
      note_type: "soap"
    }
    expect(exportSOAPToPDF).toHaveBeenCalledWith(PDF_META, shown, peopleWords("clients"))
    expect(shown.plan).toBe("Practice paced breathing")
    expect(screen.getByText(/Practice paced breathing/)).toBeInTheDocument()
  })
})
