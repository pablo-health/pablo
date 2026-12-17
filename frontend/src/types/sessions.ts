// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Session API Types
 *
 * Sessions are recording-only artifacts (audio, transcript, status). The
 * durable clinical Note lives on a separate ``notes`` table and is embedded
 * here as ``note`` for the read paths the frontend already uses. See
 * ``./notes.ts`` for the Note shape.
 */

import type { Note, NoteSummary, NoteType } from "./notes"

export type { Note, NoteType } from "./notes"

/**
 * Session status enum
 *
 * Lifecycle:
 * 1. queued - Created, waiting for processing
 * 2. processing - SOAP generation in progress
 * 3. pending_review - SOAP generated, waiting for therapist review
 * 4. finalized - Therapist has reviewed and approved
 * 5. failed - SOAP generation failed
 */
export type SessionStatus =
  | "scheduled"
  | "in_progress"
  | "recording_complete"
  | "cancelled"
  | "queued"
  | "transcribing"
  | "processing"
  | "pending_review"
  | "finalized"
  | "failed"
  // A reference copy of a note documented and signed elsewhere; never signed here.
  | "imported"

export type TranscriptFormat = "vtt" | "json" | "txt" | "google_meet"

export interface TranscriptModel {
  format: TranscriptFormat
  content: string
}

/**
 * SOAP Note model (narrative strings for display/PDF/clipboard)
 *
 * SOAP = Subjective, Objective, Assessment, Plan
 * Standard clinical documentation format for therapy sessions.
 */
export interface SOAPNoteModel {
  subjective: string
  objective: string
  assessment: string
  plan: string
}

/**
 * Polymorphic note content discriminated by `note_type`. The Note's
 * ``content`` / ``content_edited`` JSONB columns deserialize into one of
 * these shapes per the note-type registry.
 */
export type NoteContent =
  | SOAPNoteContent
  | NarrativeNoteContent
  | SchemaNoteContent

export interface SOAPNoteContent extends SOAPNoteModel {
  note_type: "soap"
}

export interface NarrativeNoteContent {
  note_type: "narrative"
  body: string
}

/** One section's field values: text, a list of lines, or structured data. */
export type SchemaSectionValues = Record<string, unknown>

/**
 * Content of any note type rendered from its catalog definition (every type
 * but SOAP and Narrative). Stored as ``{section_key: {field_key: value}}``;
 * the discriminant is the fixed ``"schema"`` rather than the registry key so
 * narrowing on ``"soap"`` / ``"narrative"`` stays exact. ``key`` carries the
 * real registry key.
 */
export interface SchemaNoteContent {
  note_type: "schema"
  key: string
  sections: Record<string, SchemaSectionValues>
}

/**
 * A single AI-generated claim with transcript provenance.
 * source_segment_ids links to TranscriptSegment indices.
 */
export interface SOAPSentence {
  text: string
  source_segment_ids: number[]
  confidence_score: number
  confidence_level: string // "high" | "medium" | "low" | "unverified"
  possible_match_segment_ids: number[]
  signal_used: string
}

/**
 * Structured sub-fields for Subjective section (with source references)
 */
export interface SubjectiveNote {
  chief_complaint: SOAPSentence
  mood_affect: SOAPSentence
  symptoms: SOAPSentence[] | null
  client_narrative: SOAPSentence
}

/**
 * Structured sub-fields for Objective section (with source references)
 */
export interface ObjectiveNote {
  appearance: SOAPSentence
  behavior: SOAPSentence
  speech: SOAPSentence
  thought_process: SOAPSentence
  affect_observed: SOAPSentence
}

/**
 * Structured sub-fields for Assessment section (with source references)
 */
export interface AssessmentNote {
  clinical_impression: SOAPSentence
  progress: SOAPSentence
  risk_assessment: SOAPSentence
  functioning_level: SOAPSentence
}

/**
 * Structured sub-fields for Plan section (with source references)
 */
export interface PlanNote {
  interventions_used: SOAPSentence[] | null
  homework_assignments: SOAPSentence[] | null
  next_steps: SOAPSentence[] | null
  next_session: SOAPSentence
}

/**
 * A single parsed transcript segment for source linking.
 */
export interface TranscriptSegment {
  index: number
  speaker: string
  text: string
  start_time: number
  end_time: number
}

/**
 * Full structured SOAP note with source references and derived narrative.
 *
 * Persisted under ``Note.content`` (and ``Note.content_edited`` when the
 * clinician edits in-place). The frontend extracts the structured tree via
 * the helpers in ``@/lib/utils/notes``.
 */
export interface StructuredSOAPNoteModel {
  subjective: SubjectiveNote
  objective: ObjectiveNote
  assessment: AssessmentNote
  plan: PlanNote
  narrative: SOAPNoteModel
}

/**
 * Session response from API.
 *
 * Recording-only metadata (audio, transcript, status). Note content (SOAP
 * body, edits, quality, export status) lives under ``note`` — frontend
 * should read ``response.note.*`` rather than legacy flat fields, which no
 * longer exist on the backend after pa-0nx.2.
 */
export interface SessionResponse {
  id: string
  user_id: string
  patient_id: string
  patient_name: string
  session_date: string
  session_number: number
  status: SessionStatus
  transcript: TranscriptModel
  created_at: string
  // Companion scheduling fields
  scheduled_at: string | null
  video_link: string | null
  video_platform: string | null
  session_type: string | null
  duration_minutes: number | null
  source: string | null
  notes: string | null
  started_at: string | null
  ended_at: string | null
  /** Seconds into the recording the client was last present; 0 = dictation only. */
  client_present_end_seconds?: number | null
  /** How long the clinician dictated after the client left, in seconds. */
  clinician_addendum_seconds?: number | null
  updated_at: string | null
  transcript_segments: TranscriptSegment[] | null
  processing_started_at: string | null
  processing_completed_at: string | null
  error: string | null
  // PII-redacted transcript variants
  redacted_transcript: string | null
  naturalized_transcript: string | null
  /** Who signed an imported note where it was written, as the document states it. */
  source_signer?: string | null
  /** The client document keeping the file an imported note was read from. */
  source_document_id?: string | null
  /** The visit this session was recorded for; set on the single-session read. */
  appointment_id?: string | null
  // Embedded note (None when this session has no generated note yet).
  note: Note | null
  /**
   * Set only on the recently-deleted listing (`include_deleted: "recent"`,
   * PABLO-ocvu). Live reads leave both null. Mirrors `PatientResponse`.
   */
  deleted_at?: string | null
  restore_deadline?: string | null
}

/**
 * A session as a list row carries it: no transcript and no note body. Open
 * the session (`getSession`) for those.
 */
export interface SessionListItem
  extends Pick<
    SessionResponse,
    | "id"
    | "user_id"
    | "patient_id"
    | "patient_name"
    | "session_date"
    | "session_number"
    | "status"
    | "created_at"
    | "updated_at"
    | "scheduled_at"
    | "video_link"
    | "video_platform"
    | "notes"
    | "session_type"
    | "duration_minutes"
    | "source"
    | "started_at"
    | "ended_at"
    | "processing_started_at"
    | "processing_completed_at"
    | "deleted_at"
    | "restore_deadline"
  > {
  has_transcript: boolean
  note: NoteSummary | null
}

/**
 * Paginated list of sessions
 */
export interface SessionListResponse {
  data: SessionListItem[]
  total: number
  page: number
  page_size: number
}

/**
 * Query parameters for the session list.
 *
 * `include_deleted: "recent"` switches the listing to sessions soft-deleted
 * on their own inside the 30-day undo window (PABLO-ocvu); `patient_id`
 * narrows either listing to one chart.
 */
export interface SessionListParams {
  patient_id?: string
  include_deleted?: "recent"
}

export interface UploadSessionRequest {
  patient_id: string
  session_date: string
  transcript: TranscriptModel
  /** Note type to draft; SOAP when omitted. */
  note_type?: string
  /** Values for that type's declared inputs. */
  note_inputs?: Record<string, string>
}

export interface FinalizeSessionRequest {
  quality_rating?: number | null
  quality_rating_reason?: string
  quality_rating_sections?: string[]
  soap_note_edited?: SOAPNoteModel
  /** Signs and locks the note in the same request. */
  signature?: { signer_name: string; signer_credentials?: string | null }
}

export interface UpdateSessionRatingRequest {
  quality_rating: number
  quality_rating_reason?: string
  quality_rating_sections?: string[]
}

/**
 * Update editable session metadata (e.g. correcting the session date on an
 * imported note). All fields optional; only provided fields are changed.
 */
export interface UpdateSessionMetadataRequest {
  session_date?: string
  scheduled_at?: string
  video_link?: string
  duration_minutes?: number
  notes?: string
}

/**
 * Clinician observation data for the Objective section.
 * Captures details the AI cannot infer from transcript alone.
 */
export interface ClinicalObservation {
  appearance: string
  eye_contact: string
  psychomotor: string
  psychomotor_notes: string
  attitude: string
  non_verbal: string
  affect_congruence: string
  affect_range: string
  affect_stability: string
  affect_notes: string
}

// --- Helpers ----------------------------------------------------------------

/**
 * Project a Note's polymorphic JSONB content into the discriminated
 * ``NoteContent`` union the editor renders against. Returns ``null`` if the
 * note has no content yet (e.g. pre-generation).
 */
export function noteContentFromNote(
  note: Pick<Note, "note_type" | "content"> | null,
): NoteContent | null {
  return note ? projectContent(note.note_type, note.content) : null
}

/**
 * Same projection for a Note's ``content_edited`` field.
 */
export function noteEditedContentFromNote(
  note: Pick<Note, "note_type" | "content_edited"> | null,
): NoteContent | null {
  return note ? projectContent(note.note_type, note.content_edited) : null
}

/**
 * Pull the ``StructuredSOAPNoteModel`` (with source references) out of a
 * SOAP note's ``content`` JSONB if present.
 */
export function structuredSoapFromNote(
  note: Pick<Note, "note_type" | "content"> | null,
): StructuredSOAPNoteModel | null {
  if (!note || note.note_type !== "soap" || !note.content) return null
  const c = note.content as Record<string, unknown>
  if (
    typeof c.subjective === "object" &&
    c.subjective !== null &&
    "chief_complaint" in (c.subjective as Record<string, unknown>)
  ) {
    return note.content as unknown as StructuredSOAPNoteModel  // the chief_complaint probe above identifies the structured shape
  }
  return null
}

function projectContent(
  noteType: NoteType,
  raw: Record<string, unknown> | null | undefined,
): NoteContent | null {
  if (!raw) return null
  if (noteType === "soap") {
    const narrative = (raw.narrative ?? raw) as Record<string, unknown>
    return {
      note_type: "soap",
      subjective: (narrative.subjective as string | undefined) ?? "",
      objective: (narrative.objective as string | undefined) ?? "",
      assessment: (narrative.assessment as string | undefined) ?? "",
      plan: (narrative.plan as string | undefined) ?? "",
    }
  }
  if (noteType === "narrative") {
    // The registry stores a narrative note as its one section, `note.body`;
    // that is what the backend writes (a drafted narrative, an archive
    // import, chat's "save as note"). Rows written by this app before it
    // followed suit carry a flat `body`, which is still read.
    const section = isPlainObject(raw.note) ? raw.note : undefined
    return {
      note_type: "narrative",
      body: (section?.body as string | undefined) ?? (raw.body as string | undefined) ?? "",
    }
  }
  const sections: Record<string, SchemaSectionValues> = {}
  for (const [sectionKey, value] of Object.entries(raw)) {
    if (isPlainObject(value)) sections[sectionKey] = value
  }
  return { note_type: "schema", key: noteType, sections }
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value)
}

/**
 * Re-shape a discriminated ``NoteContent`` value back into the JSONB shape
 * the backend expects under ``content_edited``.
 */
export function noteContentToJson(
  content: NoteContent,
): Record<string, unknown> {
  if (content.note_type === "soap") {
    const { note_type: _t, ...rest } = content
    void _t
    return { ...rest }
  }
  if (content.note_type === "schema") {
    return { ...content.sections }
  }
  // A narrative note is written the way the registry defines it, as its one
  // section, so the backend's readers (the PDF, the chart) find the body.
  return { note: { body: content.body } }
}
