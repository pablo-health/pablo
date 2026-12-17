// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * NoteViewer Component
 *
 * Polymorphic clinical note viewer/editor. Branches on the Note's
 * `note_type` to render the right layout — SOAP keeps the historical
 * four-section document; Narrative renders a single free-form body; every
 * other type renders from its catalog definition (SchemaNoteView).
 *
 * Operates on a Note record from /api/notes (pa-0nx.4). What a SOAP note
 * shows, on screen and in its PDF, comes from ``displayedNote``: the
 * clinician's edit when there is one, otherwise the draft. Every type
 * exports its PDF through the one renderer in ``lib/utils/pdfExport``.
 */

"use client"

import { useState } from "react"
import { Download, Edit, X, Save } from "lucide-react"
import { cn } from "@/lib/utils"
import { useReadOnlyMode } from "@/lib/access/readOnlyMode"
import { usePeopleTerm } from "@/hooks/usePeopleTerm"
import { areAllGrounded, isTextGrounded } from "@/lib/utils/grounding"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import {
  exportNoteToPDF,
  exportSOAPToPDF,
  type PDFExportMetadata,
} from "@/lib/utils/pdfExport"
import { narrativeNotePdf } from "@/lib/notePdf"
import type {
  NarrativeNoteContent,
  NoteContent,
  SchemaNoteContent,
  SOAPNoteContent,
  SOAPNoteModel,
  SOAPSentence,
  ClinicalObservation,
  StructuredSOAPNoteModel,
} from "@/types/sessions"
import {
  noteContentFromNote,
  noteEditedContentFromNote,
} from "@/types/sessions"
import { displayedNote, type DisplayedNote } from "@/lib/displayedNote"
import type { Note } from "@/types/notes"
import {
  SubFieldEditor,
  SECTION_SUBFIELDS,
  narrativeToStructured,
  structuredToNarrative,
  type StructuredEditState,
} from "./SubFieldEditor"
import {
  ClinicalObservationForm,
  EMPTY_CLINICAL_OBSERVATION,
  formatClinicalObservation,
} from "./ClinicalObservationForm"
import { headsNextBlock, parseNarrativeBlocks } from "@/lib/utils/narrativeParser"
import { GroundingBadge } from "./GroundingBadge"
import { NothingEntered } from "./NothingEntered"
import { SourceBadge, SourceHighlight } from "./SourceBadge"
import { SchemaNoteView } from "./SchemaNoteView"
import { addToProblemListAction } from "./AddToProblemList"
import { saveNoteEdit, type NoteSaveHandler } from "./saveNoteEdit"

export interface NoteViewerProps {
  note: Note
  /** Local override for unsaved edits — takes priority over note.content_edited. */
  pendingEdited?: NoteContent | null
  readonly?: boolean
  /** Metadata used for the PDF export header. PDF button hidden when omitted. */
  pdfMetadata?: PDFExportMetadata
  onSave?: NoteSaveHandler
  onClaimClick?: (sourceSegmentIds: number[]) => void
  /**
   * Original document text for an imported note. When set, each field, of
   * whatever note type, shows whether its text was found verbatim in the
   * source ("from your note" vs "review"). Omit for recorded/generated notes.
   */
  groundingSource?: string
  className?: string
}

export function NoteViewer({
  note,
  pendingEdited,
  readonly,
  pdfMetadata,
  onSave,
  onClaimClick,
  groundingSource,
  className,
}: NoteViewerProps) {
  const { readOnly } = useReadOnlyMode()
  const noteType = note.note_type
  const baseContent = noteContentFromNote(note)
  const persistedEdited = noteEditedContentFromNote(note)
  const editedContent = pendingEdited ?? persistedEdited
  // The single gate for the whole note-editing flow: the sub-views derive
  // `canEdit` from this, so the Edit button, the blank-note auto-open, and
  // the save actions all fall away together. Export stays reachable.
  const viewOnly = readonly || readOnly

  if (noteType === "narrative") {
    return (
      <NarrativeNoteView
        note={asNarrative(baseContent)}
        noteEdited={asNarrative(editedContent)}
        imported={!!note.imported}
        readonly={viewOnly}
        pdfMetadata={pdfMetadata}
        onSave={onSave}
        className={className}
      />
    )
  }

  if (noteType !== "soap") {
    return (
      <SchemaNoteView
        noteTypeKey={noteType}
        version={note.note_type_version}
        note={asSchema(baseContent)}
        noteEdited={asSchema(editedContent)}
        newByHand={isNewByHand(note) && !pendingEdited}
        imported={!!note.imported}
        readonly={viewOnly}
        pdfMetadata={pdfMetadata}
        onSave={onSave}
        // A signed note still offers it: the chart changes, not the note. An
        // account in read-only mode changes nothing.
        diagnosisAction={readOnly ? undefined : addToProblemListAction(note.patient_id, note.id)}
        groundingSource={groundingSource}
        className={className}
      />
    )
  }

  return (
    <SOAPNoteView
      displayed={displayedNote(note, pendingEdited)}
      fromTranscript={isFromTranscript(note)}
      readonly={viewOnly}
      pdfMetadata={pdfMetadata}
      onSave={onSave}
      onClaimClick={onClaimClick}
      groundingSource={groundingSource}
      className={className}
    />
  )
}

/**
 * A note written by hand that nobody has saved since it was created. It has
 * no draft, only the clinician's copy, which may start with what Pablo filled
 * in from the chart; any save moves `updated_at` on.
 */
function isNewByHand(note: Note): boolean {
  return note.session_id === null && !note.content && note.updated_at === note.created_at
}

/**
 * A note Pablo drafted from its session's transcript: it has a draft, belongs
 * to a session, and is not a reference copy of a note written elsewhere. A
 * note written by hand has no draft, only the clinician's copy; a dictated
 * note belongs to no session.
 */
function isFromTranscript(note: Note): boolean {
  return note.session_id !== null && note.content !== null && !note.imported
}

function asSOAP(n: NoteContent | null): SOAPNoteContent | null {
  return n && n.note_type === "soap" ? n : null
}

function asNarrative(n: NoteContent | null): NarrativeNoteContent | null {
  return n && n.note_type === "narrative" ? n : null
}

function asSchema(n: NoteContent | null): SchemaNoteContent | null {
  return n && n.note_type === "schema" ? n : null
}

// --- SOAP --------------------------------------------------------------

const SOAP_SECTIONS = [
  { key: "subjective" as const, label: "Subjective" },
  { key: "objective" as const, label: "Objective" },
  { key: "assessment" as const, label: "Assessment" },
  { key: "plan" as const, label: "Plan" },
] as const

interface SOAPViewProps {
  displayed: DisplayedNote
  /**
   * The note was drafted from its session's transcript. Only then does the
   * Objective section sit under "Based on transcript"; a note written by
   * hand, dictated or imported says nothing about a transcript.
   */
  fromTranscript?: boolean
  readonly?: boolean
  pdfMetadata?: PDFExportMetadata
  onSave?: NoteSaveHandler
  onClaimClick?: (sourceSegmentIds: number[]) => void
  groundingSource?: string
  className?: string
}

const EMPTY_SOAP_NARRATIVE: SOAPNoteModel = {
  subjective: "",
  objective: "",
  assessment: "",
  plan: "",
}

function SOAPNoteView({
  displayed,
  fromTranscript = false,
  readonly = false,
  pdfMetadata,
  onSave,
  onClaimClick,
  groundingSource,
  className,
}: SOAPViewProps) {
  // When the note has no AI-generated content and no clinician edits yet
  // (the standalone "New note" path creates an empty row), open directly
  // in edit mode so the clinician can type — otherwise we'd render a
  // dead-end "not yet generated" card with no way into the editor.
  const shown = asSOAP(displayed.content)
  const isBlank = !shown
  const canEdit = !readonly && !!onSave
  const startEmptyEditing = isBlank && canEdit

  const [editMode, setEditMode] = useState(startEmptyEditing)
  const [editState, setEditState] = useState<StructuredEditState | null>(
    startEmptyEditing
      ? narrativeToStructured(EMPTY_SOAP_NARRATIVE)
      : null,
  )
  const [initialEditState, setInitialEditState] = useState<string>(
    startEmptyEditing
      ? JSON.stringify(narrativeToStructured(EMPTY_SOAP_NARRATIVE))
      : "",
  )
  const [showConfirmDialog, setShowConfirmDialog] = useState(false)
  const [clinicalObs, setClinicalObs] = useState<ClinicalObservation>(EMPTY_CLINICAL_OBSERVATION)
  const people = usePeopleTerm()

  const displayNote: SOAPNoteModel | null =
    shown ?? (startEmptyEditing ? EMPTY_SOAP_NARRATIVE : null)
  const isEdited = displayed.edited
  // Source references point at the draft's sentences, so they show only
  // while the draft is what shows.
  const structured = displayed.draft
  const isManual = isBlank

  const hasUnsavedChanges = () => {
    if (!editState) return false
    return JSON.stringify(editState) !== initialEditState
  }

  const enterEditMode = () => {
    if (!displayNote) return
    const structuredEdit = narrativeToStructured(displayNote)
    setEditState(structuredEdit)
    setInitialEditState(JSON.stringify(structuredEdit))
    setEditMode(true)
  }

  const handleSave = () => {
    if (editState) {
      const narrative = structuredToNarrative(editState)
      const obsText = formatClinicalObservation(clinicalObs)
      if (obsText !== "**Clinician Observations:**") {
        narrative.objective = narrative.objective
          ? `${narrative.objective}\n\n${obsText}`
          : obsText
      }
      saveNoteEdit(onSave, { note_type: "soap", ...narrative }, () => {
        setEditMode(false)
        setEditState(null)
      })
    }
  }

  const handleCancel = () => {
    if (hasUnsavedChanges()) {
      setShowConfirmDialog(true)
    } else {
      setEditMode(false)
      setEditState(null)
    }
  }

  const handleDiscardChanges = () => {
    setEditMode(false)
    setEditState(null)
    setShowConfirmDialog(false)
  }

  const handlePDFExport = () => {
    if (displayNote && pdfMetadata) {
      const { subjective, objective, assessment, plan } = displayNote
      exportSOAPToPDF(pdfMetadata, { subjective, objective, assessment, plan }, people)
    }
  }

  const objectiveBody =
    editMode && editState ? (
      <SubFieldEditor
        sectionKey="objective"
        data={editState.objective}
        onChange={(updated) =>
          setEditState((prev) =>
            prev ? ({ ...prev, objective: updated } as StructuredEditState) : null,
          )
        }
      />
    ) : structured ? (
      <StructuredContent
        sectionKey="objective"
        structured={structured}
        onClaimClick={onClaimClick}
      />
    ) : displayNote ? (
      <NarrativeContent text={displayNote.objective} />
    ) : null

  if (!displayNote) {
    return (
      <div className={cn("card text-center py-12", className)}>
        <p className="text-neutral-600">SOAP note not yet generated</p>
      </div>
    )
  }

  return (
    <div className={cn("card space-y-4", className)}>
      {/* Header */}
      <div className="flex justify-between items-center">
        <div className="flex items-center gap-2">
          <h3 className="text-lg font-semibold text-neutral-900">SOAP Note</h3>
          {isManual ? null : isEdited ? (
            <span className="px-2 py-1 bg-secondary-100 text-secondary-700 text-xs font-medium rounded">
              Edited
            </span>
          ) : (
            <span className="px-2 py-1 bg-primary-100 text-primary-700 text-xs font-medium rounded">
              AI Generated
            </span>
          )}
        </div>

        <div className="flex gap-2">
          {pdfMetadata && (
            <Button variant="outline" size="sm" onClick={handlePDFExport}>
              <Download className="w-4 h-4 mr-2" />
              Export PDF
            </Button>
          )}

          {canEdit && !editMode && (
            <Button size="sm" onClick={enterEditMode}>
              <Edit className="w-4 h-4 mr-2" />
              Edit
            </Button>
          )}
        </div>
      </div>

      {/* Document View — all sections rendered vertically */}
      <div className="divide-y divide-neutral-200">
        {SOAP_SECTIONS.map((section) => (
          <div key={section.key} className="py-5 first:pt-2">
            <h4 className="text-base font-semibold text-neutral-900 mb-3">
              {section.label}
            </h4>

            {section.key === "objective" ? (
              <>
                {fromTranscript ? (
                  <div className="rounded-lg border border-blue-200 bg-blue-50/50 p-4">
                    <p className="text-xs font-medium text-blue-600 mb-3 uppercase tracking-wide">
                      Based on transcript
                    </p>
                    {objectiveBody}
                  </div>
                ) : (
                  objectiveBody
                )}
                {canEdit && (
                  <ClinicalObservationForm
                    value={clinicalObs}
                    onChange={setClinicalObs}
                    readonly={readonly}
                    className="mt-4"
                  />
                )}
              </>
            ) : (
              <>
                {editMode && editState ? (
                  <SubFieldEditor
                    sectionKey={section.key}
                    data={editState[section.key]}
                    onChange={(updated) =>
                      setEditState((prev) => prev && { ...prev, [section.key]: updated })
                    }
                  />
                ) : structured ? (
                  <StructuredContent
                    sectionKey={section.key}
                    structured={structured}
                    onClaimClick={onClaimClick}
                    groundingSource={groundingSource}
                  />
                ) : (
                  <NarrativeContent text={displayNote[section.key]} />
                )}
              </>
            )}
          </div>
        ))}
      </div>

      {/* Edit Mode Actions */}
      {editMode && (
        <div className="flex justify-end gap-2 pt-4 border-t border-neutral-200">
          {!isManual && (
            <Button variant="outline" onClick={handleCancel}>
              <X className="w-4 h-4 mr-2" />
              Cancel
            </Button>
          )}
          <Button onClick={handleSave}>
            <Save className="w-4 h-4 mr-2" />
            Save Changes
          </Button>
        </div>
      )}

      {/* Unsaved Changes Dialog */}
      <Dialog open={showConfirmDialog} onOpenChange={setShowConfirmDialog}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Unsaved Changes</DialogTitle>
            <DialogDescription>
              You have unsaved changes. Are you sure you want to discard them?
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setShowConfirmDialog(false)}>
              Keep Editing
            </Button>
            <Button variant="destructive" onClick={handleDiscardChanges}>
              Discard Changes
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}

/**
 * Renders structured SOAP sub-fields with source verification indicators.
 * Uses the structured data model to show verified/unverified badges per claim.
 */
function StructuredContent({
  sectionKey,
  structured,
  onClaimClick,
  groundingSource,
}: {
  sectionKey: string
  structured: StructuredSOAPNoteModel
  onClaimClick?: (sourceSegmentIds: number[]) => void
  groundingSource?: string
}) {
  const fields = SECTION_SUBFIELDS[sectionKey]
  if (!fields) return null

  const sectionData = structured[sectionKey as keyof StructuredSOAPNoteModel]
  if (!sectionData || typeof sectionData === "string") return null

  const record = sectionData as unknown as Record<string, SOAPSentence | SOAPSentence[] | null>  // SectionData is a union of sub-field shapes; the viewer indexes it by a runtime field key
  const hasAny = fields.some((field) => {
    const value = record[field.key]
    return Array.isArray(value) ? value.length > 0 : !!value
  })
  if (!hasAny) return <NothingEntered />

  return (
    <div className="space-y-3">
      {fields.map((field) => {
        const value = record[field.key]
        if (!value) return null

        if (field.type === "list") {
          const items = value as SOAPSentence[]
          if (items.length === 0) return null
          return (
            <div key={field.key}>
              <h5 className="text-sm font-medium text-neutral-600 mb-1">
                {field.label}
                {groundingSource !== undefined && (
                  <GroundingBadge
                    grounded={areAllGrounded(
                      items.map((it) => it.text),
                      groundingSource,
                    )}
                  />
                )}
              </h5>
              <ul className="space-y-1">
                {items.map((item, i) => {
                  const isClickable = item.source_segment_ids.length > 0 && !!onClaimClick
                  return (
                    <SourceHighlight
                      key={i}
                      sourceSegmentIds={item.source_segment_ids}
                      confidenceLevel={item.confidence_level}
                    >
                      <li
                        className={cn(
                          "text-sm text-neutral-900 flex items-start gap-1",
                          isClickable && "cursor-pointer hover:bg-blue-50 rounded px-1 -mx-1 transition-colors",
                        )}
                        role={isClickable ? "button" : undefined}
                        tabIndex={isClickable ? 0 : undefined}
                        onClick={isClickable ? () => onClaimClick(item.source_segment_ids) : undefined}
                        onKeyDown={isClickable ? (e) => {
                          if (e.key === "Enter" || e.key === " ") {
                            e.preventDefault()
                            onClaimClick(item.source_segment_ids)
                          }
                        } : undefined}
                      >
                        <span className="shrink-0">-</span>
                        <span>{item.text}</span>
                        <SourceBadge
                          sourceSegmentIds={item.source_segment_ids}
                          confidenceLevel={item.confidence_level}
                          confidenceScore={item.confidence_score}
                        />
                      </li>
                    </SourceHighlight>
                  )
                })}
              </ul>
            </div>
          )
        }

        const sentence = value as SOAPSentence
        if (!sentence.text.trim()) return null
        const isClickable = sentence.source_segment_ids.length > 0 && !!onClaimClick

        return (
          <SourceHighlight
            key={field.key}
            sourceSegmentIds={sentence.source_segment_ids}
            confidenceLevel={sentence.confidence_level}
            className={cn(
              isClickable && "cursor-pointer hover:bg-blue-50 rounded transition-colors",
            )}
            onClick={isClickable ? () => onClaimClick(sentence.source_segment_ids) : undefined}
            role={isClickable ? "button" : undefined}
            tabIndex={isClickable ? 0 : undefined}
            onKeyDown={isClickable ? (e) => {
              if (e.key === "Enter" || e.key === " ") {
                e.preventDefault()
                onClaimClick(sentence.source_segment_ids)
              }
            } : undefined}
          >
            <h5 className="text-sm font-medium text-neutral-600 mb-1">
              {field.label}
              <SourceBadge
                sourceSegmentIds={sentence.source_segment_ids}
                confidenceLevel={sentence.confidence_level}
                confidenceScore={sentence.confidence_score}
              />
              {groundingSource !== undefined && (
                <GroundingBadge
                  grounded={isTextGrounded(sentence.text, groundingSource)}
                />
              )}
            </h5>
            <p className="text-sm text-neutral-900 whitespace-pre-wrap leading-relaxed">
              {sentence.text}
            </p>
          </SourceHighlight>
        )
      })}
    </div>
  )
}

/**
 * Renders narrative text with sub-field labels as proper headings.
 * Parses **Label:** markdown patterns into structured display.
 * Used as fallback when structured data is not available.
 */
function NarrativeContent({ text }: { text: string }) {
  const blocks = parseNarrativeBlocks(text)

  if (blocks.length === 0) return <NothingEntered />

  return (
    <div className="space-y-3">
      {blocks.map((block, i) => (
        <div key={i}>
          {block.label && (
            <h5 className="text-sm font-medium text-neutral-600 mb-1">
              {block.label}
            </h5>
          )}
          {block.content ? (
            <p className="text-sm text-neutral-900 whitespace-pre-wrap leading-relaxed">
              {block.content}
            </p>
          ) : (
            !headsNextBlock(blocks, i) && <NothingEntered />
          )}
        </div>
      ))}
    </div>
  )
}

// --- Narrative ---------------------------------------------------------

interface NarrativeViewProps {
  note: NarrativeNoteContent | null
  noteEdited: NarrativeNoteContent | null
  /** A reference copy from another system: nothing here drafted or edited it. */
  imported?: boolean
  readonly?: boolean
  pdfMetadata?: PDFExportMetadata
  onSave?: NoteSaveHandler
  className?: string
}

function NarrativeNoteView({
  note,
  noteEdited,
  imported = false,
  readonly = false,
  pdfMetadata,
  onSave,
  className,
}: NarrativeViewProps) {
  const people = usePeopleTerm()
  // Mirror the SOAP empty-blank-editing behavior so manually-created
  // narrative notes open straight in the editor (see SOAPNoteView).
  const isBlank = !noteEdited && !note
  const canEdit = !readonly && !!onSave
  const startEmptyEditing = isBlank && canEdit
  const isManual = isBlank

  const [editMode, setEditMode] = useState(startEmptyEditing)
  const [draft, setDraft] = useState<string>("")
  const [initialDraft, setInitialDraft] = useState<string>("")
  const [showConfirmDialog, setShowConfirmDialog] = useState(false)

  const displayNote =
    noteEdited ?? note ?? (startEmptyEditing ? { body: "" } : null)
  const isEdited = !!noteEdited

  const hasUnsavedChanges = () => draft !== initialDraft

  const enterEditMode = () => {
    if (!displayNote) return
    setDraft(displayNote.body)
    setInitialDraft(displayNote.body)
    setEditMode(true)
  }

  const handleSave = () =>
    saveNoteEdit(onSave, { note_type: "narrative", body: draft }, () => setEditMode(false))

  const handleCancel = () => {
    if (hasUnsavedChanges()) {
      setShowConfirmDialog(true)
    } else {
      setEditMode(false)
    }
  }

  const handleDiscardChanges = () => {
    setEditMode(false)
    setShowConfirmDialog(false)
  }

  const handlePDFExport = () => {
    if (displayNote && pdfMetadata) {
      exportNoteToPDF(pdfMetadata, narrativeNotePdf(displayNote.body), people)
    }
  }

  if (!displayNote) {
    return (
      <div className={cn("card text-center py-12", className)}>
        <p className="text-neutral-600">Narrative note not yet generated</p>
      </div>
    )
  }

  return (
    <div className={cn("card space-y-4", className)}>
      <div className="flex justify-between items-center">
        <div className="flex items-center gap-2">
          <h3 className="text-lg font-semibold text-neutral-900">Narrative Note</h3>
          {/* Neither badge fits a note written by hand or brought in from elsewhere. */}
          {isManual || imported ? null : isEdited ? (
            <span className="px-2 py-1 bg-secondary-100 text-secondary-700 text-xs font-medium rounded">
              Edited
            </span>
          ) : (
            <span className="px-2 py-1 bg-primary-100 text-primary-700 text-xs font-medium rounded">
              AI Generated
            </span>
          )}
        </div>

        <div className="flex gap-2">
          {pdfMetadata && !isBlank && (
            <Button variant="outline" size="sm" onClick={handlePDFExport}>
              <Download className="w-4 h-4 mr-2" />
              Export PDF
            </Button>
          )}
          {canEdit && !editMode && (
            <Button size="sm" onClick={enterEditMode}>
              <Edit className="w-4 h-4 mr-2" />
              Edit
            </Button>
          )}
        </div>
      </div>

      <div className="py-2">
        {editMode ? (
          <textarea
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            className="w-full min-h-[320px] p-3 border border-neutral-300 rounded-lg focus:outline-none focus:ring-2 focus:ring-primary-500 text-sm"
            placeholder="Enter narrative note..."
            aria-label="Narrative note body"
          />
        ) : displayNote.body.trim() ? (
          <p className="text-sm text-neutral-900 whitespace-pre-wrap leading-relaxed">
            {displayNote.body}
          </p>
        ) : (
          <NothingEntered />
        )}
      </div>

      {editMode && (
        <div className="flex justify-end gap-2 pt-4 border-t border-neutral-200">
          {!isManual && (
            <Button variant="outline" onClick={handleCancel}>
              <X className="w-4 h-4 mr-2" />
              Cancel
            </Button>
          )}
          <Button onClick={handleSave}>
            <Save className="w-4 h-4 mr-2" />
            Save Changes
          </Button>
        </div>
      )}

      <Dialog open={showConfirmDialog} onOpenChange={setShowConfirmDialog}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Unsaved Changes</DialogTitle>
            <DialogDescription>
              You have unsaved changes. Are you sure you want to discard them?
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setShowConfirmDialog(false)}>
              Keep Editing
            </Button>
            <Button variant="destructive" onClick={handleDiscardChanges}>
              Discard Changes
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}
