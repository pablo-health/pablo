// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The compare screen's rows, built from the merge preview: what each record
 * holds, which one each row takes by default, and the choices to send.
 */

import { formatCivilDate, NUMERIC_DATE } from "@/lib/dates"
import { formatCard } from "@/lib/paymentDisplay"
import type {
  MergeChoices,
  MergeCoverage,
  MergeDemographics,
  MergeField,
  MergePreview,
  MergeSide,
} from "@/lib/api/clientMerge"

export interface CompareRow {
  /** The choice key: a row of fields, "card", "coverage" or "history:<key>". */
  key: string
  label: string
  survivor: string
  merged: string
  /** False when both records read the same, so the row shows once with no choice. */
  choosable: boolean
  /** In place of both values: what the merge keeps, for a row the viewer may not read. */
  rule?: string
}

/** Rows of demographic fields; a row of several fields is one choice. */
const FIELD_ROWS: { key: string; label: string; fields: MergeField[] }[] = [
  { key: "name", label: "Name", fields: ["first_name", "last_name"] },
  { key: "preferred_name", label: "Preferred name", fields: ["preferred_name"] },
  { key: "date_of_birth", label: "Date of birth", fields: ["date_of_birth"] },
  { key: "sex", label: "Sex on insurance card", fields: ["sex"] },
  { key: "pronouns", label: "Pronouns", fields: ["pronouns"] },
  { key: "email", label: "Email", fields: ["email"] },
  { key: "phone", label: "Phone", fields: ["phone"] },
  {
    key: "address",
    label: "Address",
    fields: ["address_line1", "address_line2", "city", "state", "postal_code"],
  },
  { key: "emergency_contact", label: "Emergency contact", fields: ["emergency_contact"] },
]

const SEX = { M: "Male", F: "Female", U: "Unknown" } as Record<string, string>

function shown(row: MergeDemographics, key: string, fields: MergeField[]): string {
  if (key === "date_of_birth") return row.date_of_birth ? formatCivilDate(row.date_of_birth, NUMERIC_DATE) : ""
  if (key === "sex") return row.sex ? (SEX[row.sex] ?? row.sex) : ""
  if (key === "address") {
    const cityLine = [row.city, [row.state, row.postal_code].filter(Boolean).join(" ")]
      .filter(Boolean)
      .join(", ")
    return [row.address_line1, row.address_line2, cityLine].filter(Boolean).join(", ")
  }
  return fields
    .map((f) => row[f])
    .filter(Boolean)
    .join(" ")
}

function coverageText(list: MergeCoverage[] | undefined): string {
  const active = list?.find((c) => c.active)
  if (!active) return ""
  const payer = active.plan_name || active.payer_id || "Insurance"
  return active.member_id ? `${payer}, member ID ${active.member_id}` : payer
}

function cardText(card: { brand: string | null; last4: string | null } | null | undefined): string {
  return card ? formatCard(card) : ""
}

const OLDER_KEPT = "The older record's entry is kept."

export function compareRows(preview: MergePreview): CompareRow[] {
  const rows: CompareRow[] = FIELD_ROWS.map(({ key, label, fields }) => {
    const survivor = shown(preview.survivor, key, fields)
    const merged = shown(preview.merged, key, fields)
    return { key, label, survivor, merged, choosable: survivor !== merged }
  })
  const { survivor_id: s, merged_id: m } = preview
  rows.push({
    key: "coverage",
    label: "Active insurance",
    survivor: coverageText(preview.coverage[s]),
    merged: coverageText(preview.coverage[m]),
    choosable: preview.conflicts.coverage,
  })
  const cardsShown = s in preview.cards && m in preview.cards
  rows.push({
    key: "card",
    label: "Saved card",
    survivor: cardText(preview.cards[s]),
    merged: cardText(preview.cards[m]),
    choosable: preview.conflicts.card && cardsShown,
    rule: preview.conflicts.card && !cardsShown ? "The older record's card is kept." : undefined,
  })
  for (const field of preview.conflicts.chart_history) {
    const shownBoth = "survivor" in field && "merged" in field
    const survivor = field.survivor ?? ""
    const merged = field.merged ?? ""
    rows.push({
      key: `history:${field.key}`,
      label: field.label,
      survivor,
      merged,
      choosable: shownBoth && survivor !== merged,
      rule: shownBoth ? undefined : OLDER_KEPT,
    })
  }
  // A row neither record has anything in says nothing.
  return rows.filter((row) => row.rule || row.survivor || row.merged)
}

/**
 * Which record each row takes when nobody chooses: the server's default, except
 * that a row empty on the older record takes the newer one's value.
 */
export function defaultPicks(preview: MergePreview): Record<string, MergeSide> {
  const picks: Record<string, MergeSide> = {}
  for (const { key, fields } of FIELD_ROWS) {
    const emptyOnOlder = !shown(preview.survivor, key, fields) && !!shown(preview.merged, key, fields)
    picks[key] = emptyOnOlder ? "merged" : (preview.default_sources[fields[0]] ?? "survivor")
  }
  return picks
}

/** The request's choices from the picks shown on screen. */
export function choicesFrom(picks: Record<string, MergeSide>): MergeChoices {
  const choices: MergeChoices = { fields: {}, card: "survivor", coverage: "survivor", chart_history: {} }
  for (const { key, fields } of FIELD_ROWS) {
    for (const field of fields) choices.fields[field] = picks[key] ?? "survivor"
  }
  choices.card = picks.card ?? "survivor"
  choices.coverage = picks.coverage ?? "survivor"
  for (const [key, side] of Object.entries(picks)) {
    if (key.startsWith("history:")) choices.chart_history[key.slice("history:".length)] = side
  }
  return choices
}

/** A name as the server compares it: inner spaces collapsed, case folded (ß matches ss). */
export function foldedName(name: string): string {
  return name.split(/\s+/).filter(Boolean).join(" ").toUpperCase().toLowerCase()
}

/** The last name the merged record will carry, which the person merging types. */
export function chosenLastName(preview: MergePreview, picks: Record<string, MergeSide>): string {
  const from = picks.name === "merged" ? preview.merged : preview.survivor
  return (from.last_name ?? "").trim()
}

/** The full name and date of birth each record will be confirmed by. */
export function identity(row: MergeDemographics): { name: string; dob: string } {
  return {
    name: [row.first_name, row.last_name].filter(Boolean).join(" "),
    dob: row.date_of_birth ? formatCivilDate(row.date_of_birth, NUMERIC_DATE) : "No date of birth",
  }
}

const KINDS: Record<string, [string, string]> = {
  notes: ["note", "notes"],
  appointments: ["appointment", "appointments"],
  patient_intake_assignments: ["form", "forms"],
  patient_messages: ["message", "messages"],
  claims: ["claim", "claims"],
  patient_charges: ["charge", "charges"],
}

/** "12 notes, 3 appointments" from table counts; tables without a plain name are left out. */
export function countsByKind(counts: Record<string, number>): string {
  return Object.entries(KINDS)
    .filter(([table]) => (counts[table] ?? 0) > 0)
    .map(([table, [one, many]]) => `${counts[table]} ${counts[table] === 1 ? one : many}`)
    .join(", ")
}

const FIELD_LABELS: Record<string, string> = Object.fromEntries(
  FIELD_ROWS.flatMap(({ label, fields }) => fields.map((f) => [f, label.toLowerCase()])),
)

/** Field names edited since the merge, as a reader would call them, once each. */
export function editedFieldNames(fields: string[]): string {
  const names = fields.map((f) => FIELD_LABELS[f] ?? f.replaceAll("_", " "))
  return [...new Set(names)].join(", ")
}
