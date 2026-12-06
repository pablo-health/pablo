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

export const CHART_SECTION_GROUPS = [
  { name: "Notes", sections: ["notes"] },
  {
    name: "Clinical",
    sections: ["problems", "diagnoses", "medications", "history", "measures", "homework"],
  },
  { name: "Intake & documents", sections: ["intake", "documents"] },
  { name: "Billing", sections: ["billing"] },
] as const

export type ChartSectionKey = (typeof CHART_SECTION_GROUPS)[number]["sections"][number]

export const CHART_SECTIONS: Record<ChartSectionKey, { label: string; icon: LucideIcon }> = {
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

/**
 * Balance, Payments and Insurance were chart tabs of their own before they
 * became parts of Billing; a link naming one, or `rate`, opens Billing there.
 */
export const BILLING_SECTIONS = ["balance", "rate", "payments", "insurance"] as const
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
