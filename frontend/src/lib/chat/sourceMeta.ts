// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Static UI metadata for each ``SourceKey``. The chip rail, the
 * manifest disclosure, and the "add source" menu all read from here so
 * the visual treatment + copy stay consistent.
 *
 * Labels are intentionally clinician-friendly and noun-form
 * ("Progress notes", not "Recent session notes from the past two
 * weeks"); detail belongs in the popover, not the chip.
 */

import {
  ClipboardList,
  FileText,
  Files,
  HeartPulse,
  Notebook,
  Pill,
  ShieldAlert,
  Stethoscope,
  TestTube,
  Type,
  type LucideIcon,
} from "lucide-react"

import { sayPeople, sessionWords, type PeopleWords } from "@/lib/peopleTerm"

import type { SourceFamily, SourceKey } from "./types"

/**
 * Source keys the UI surfaces today — the ones with a live data path
 * (PABLO-6x5.9). The others stay registered in SOURCE_META + the backend
 * loaders (forward-compatible for when their note types ship) but get no
 * chip, so the rail reads honestly and every visible source works:
 *
 * - progress_notes_recent — soap/narrative notes (the registered types)
 * - patient_documents — uploaded chart documents (all, or a picked subset)
 * - pasted_text — free text for this conversation
 *
 * Deliberately excludes progress_notes_explicit ('Selected sessions'),
 * which needs a note-multiselect to supply note_ids and errored on a
 * bare toggle, and the always-empty note-backed sources.
 */
export const SUPPORTED_SOURCE_KEYS: readonly SourceKey[] = [
  "progress_notes_recent",
  "patient_documents",
  "pasted_text",
]

interface SourceMeta {
  /** Display label for the chip + manifest; may hold `{sessions}`, read it through `sourceLabel`. */
  label: string
  /**
   * Slightly longer description for the popover header / add-source menu.
   * A function when it names the people the clinician sees; read it through
   * `sourceDescription`.
   */
  description: string | ((people: PeopleWords) => string)
  /** Family drives the chip's left-edge color band per §13.2. */
  family: SourceFamily
  icon: LucideIcon
}

export const SOURCE_META: Record<SourceKey, SourceMeta> = {
  pasted_text: {
    label: "Pasted text",
    description: "Free-text you paste in for this conversation only.",
    family: "manual",
    icon: Type,
  },
  current_medications: {
    label: "Medications",
    description: (people) => `Current medication list from the ${people.one}'s chart.`,
    family: "documents",
    icon: Pill,
  },
  most_recent_intake: {
    label: "Intake",
    description: "Most recent intake / biopsychosocial note.",
    family: "documents",
    icon: ClipboardList,
  },
  progress_notes_recent: {
    label: "Progress notes",
    description: (people) => `Most recent ${sessionWords(people.term).one} notes.`,
    family: "sessions",
    icon: Notebook,
  },
  progress_notes_explicit: {
    label: "Selected {sessions}",
    description: (people) =>
      `Specific ${sessionWords(people.term).one} notes you've pinned to this conversation.`,
    family: "sessions",
    icon: FileText,
  },
  patient_documents: {
    label: "Uploaded documents",
    description: (people) =>
      `PDFs you've uploaded to this ${people.one}'s chart (prior-provider records, intake packets, labs).`,
    family: "documents",
    icon: Files,
  },
  treatment_plan_active: {
    label: "Treatment plan",
    description: "Active treatment plan.",
    family: "documents",
    icon: Stethoscope,
  },
  safety_plan_active: {
    label: "Safety plan",
    description: "Active safety plan.",
    family: "documents",
    icon: ShieldAlert,
  },
  lab_values_recent: {
    label: "Labs",
    description: "Recent lab values.",
    family: "documents",
    icon: TestTube,
  },
  vitals_recent: {
    label: "Vitals",
    description: "Recent vitals.",
    family: "documents",
    icon: HeartPulse,
  },
}

/** A source's chip label, with any `{sessions}`-style placeholder filled in. */
export function sourceLabel(key: SourceKey, people: PeopleWords): string {
  return sayPeople(SOURCE_META[key].label, people)
}

/** A source's longer description, in the clinician's own word for the people they see. */
export function sourceDescription(key: SourceKey, people: PeopleWords): string {
  const description = SOURCE_META[key].description
  return typeof description === "function" ? description(people) : description
}

/**
 * Tailwind class fragments for each family. The chip composes its own
 * className from ``cn()`` so these are intentionally bare snippets, not
 * full class strings.
 */
export const FAMILY_STYLES: Record<
  SourceFamily,
  { border: string; activeBg: string; activeText: string; inactiveText: string }
> = {
  sessions: {
    border: "border-l-secondary-500",
    activeBg: "bg-secondary-100",
    activeText: "text-secondary-900",
    inactiveText: "text-secondary-700",
  },
  documents: {
    border: "border-l-primary-500",
    activeBg: "bg-primary-100",
    activeText: "text-neutral-900",
    inactiveText: "text-neutral-700",
  },
  manual: {
    border: "border-l-neutral-500",
    activeBg: "bg-neutral-100",
    activeText: "text-neutral-900",
    inactiveText: "text-neutral-600",
  },
}
