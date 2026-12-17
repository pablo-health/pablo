// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The parts of a client's chart, in the groups the chart menu shows them in.
 * `?tab=<key>` on the chart opens one; the sidebar and the chart both read it
 * through `chartSectionFor` so they always agree on which one is open.
 */

import {
  Activity,
  ClipboardCheck,
  ClipboardList,
  CreditCard,
  FileText,
  Folder,
  History as HistoryIcon,
  ListChecks,
  Pill,
  Stethoscope,
} from "lucide-react"
import type { LucideIcon } from "lucide-react"
import { chartSectionExtensions } from "./chartSections.extensions"

const BASE_SECTION_GROUPS = [
  { name: "Notes", sections: ["notes"] },
  {
    name: "Clinical",
    sections: ["problems", "diagnoses", "medications", "history", "measures", "homework"],
  },
  { name: "Intake & documents", sections: ["intake", "documents"] },
  { name: "Billing", sections: ["billing"] },
] as const

type BaseChartSectionKey = (typeof BASE_SECTION_GROUPS)[number]["sections"][number]
export type ChartGroupName = (typeof BASE_SECTION_GROUPS)[number]["name"]
/** A base section, or one a deployment adds through `chartSections.extensions.ts`. */
export type ChartSectionKey = BaseChartSectionKey | (string & {})

export interface ChartSection {
  label: string
  icon: LucideIcon
  /**
   * A hook the chart menu calls with the client's id: a short note it shows as
   * a marker on the item (a setting worth finding), or null for none.
   */
  useMarker?: (patientId: string) => string | null
}

/** A section a deployment adds to the end of one of the base groups. */
export interface ChartSectionExtension extends ChartSection {
  key: string
  group: ChartGroupName
}

const BASE_SECTIONS: Record<BaseChartSectionKey, ChartSection> = {
  notes: { label: "Notes", icon: FileText },
  problems: { label: "Problems", icon: ListChecks },
  diagnoses: { label: "Diagnoses", icon: Stethoscope },
  medications: { label: "Medications", icon: Pill },
  history: { label: "History", icon: HistoryIcon },
  measures: { label: "Measures", icon: Activity },
  homework: { label: "Homework", icon: ClipboardCheck },
  intake: { label: "Intake", icon: ClipboardList },
  documents: { label: "Documents", icon: Folder },
  billing: { label: "Billing", icon: CreditCard },
}

// A deployment adds sections; it cannot replace a base one.
const EXTRA_SECTIONS = chartSectionExtensions.filter((extra) => !Object.hasOwn(BASE_SECTIONS, extra.key))

export const CHART_SECTION_GROUPS: { name: ChartGroupName; sections: ChartSectionKey[] }[] =
  BASE_SECTION_GROUPS.map((group) => ({
    name: group.name,
    sections: [
      ...group.sections,
      ...EXTRA_SECTIONS.filter((extra) => extra.group === group.name).map((extra) => extra.key),
    ],
  }))

export const CHART_SECTIONS: Record<ChartSectionKey, ChartSection> = {
  ...BASE_SECTIONS,
  ...Object.fromEntries(EXTRA_SECTIONS.map((extra) => [extra.key, extra])),
}

/**
 * Balance, Payments and Insurance were chart tabs of their own before they
 * became parts of Billing; a link naming one, `rate` or `estimate` opens Billing there.
 */
export const BILLING_SECTIONS = ["balance", "rate", "payments", "insurance", "estimate"] as const
export type BillingSectionKey = (typeof BILLING_SECTIONS)[number]

const isChartSection = (tab: string): tab is ChartSectionKey => Object.hasOwn(CHART_SECTIONS, tab)

/** The section a `?tab=` value opens: anything unknown opens Notes. */
export function chartSectionFor(tab: string | null | undefined): ChartSectionKey {
  if (!tab) return "notes"
  if (BILLING_SECTIONS.some((section) => section === tab)) return "billing"
  return isChartSection(tab) ? tab : "notes"
}

export function chartSectionHref(patientId: string, section: ChartSectionKey): string {
  return `/dashboard/patients/${patientId}?tab=${section}`
}

const CHART_ROUTE = /^\/dashboard\/patients\/([^/]+)(\/.*)?$/

/** The client whose chart `pathname` is inside (the chart or its notes), or null. */
export function chartPatientId(pathname: string | null): string | null {
  const match = pathname ? CHART_ROUTE.exec(pathname) : null
  return match ? decodeURIComponent(match[1]) : null
}
