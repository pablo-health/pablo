// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { useRef } from "react"
import Link from "next/link"
import { usePathname, useSearchParams } from "next/navigation"
import { ArrowLeft } from "lucide-react"
import {
  CHART_SECTION_GROUPS,
  CHART_SECTIONS,
  chartSectionFor,
  chartSectionHref,
  type ChartSectionKey,
} from "@/components/patients/chartSections"
import { usePatient } from "@/hooks/usePatients"
import { usePeopleTerm } from "@/hooks/usePeopleTerm"
import { usePatientNotes } from "@/hooks/useNotes"
import { usePatientDocuments } from "@/hooks/usePatientDocuments"
import { usePatientOutcomeMeasures } from "@/hooks/useOutcomeMeasures"
import { usePatientDiagnoses } from "@/hooks/useDiagnoses"
import { usePatientProblems } from "@/hooks/useProblems"
import { usePatientMedications } from "@/hooks/useMedications"
import { usePatientCharges } from "@/hooks/usePayments"
import { useScrollEdges } from "@/hooks/useScrollEdges"
import { formatDate } from "@/lib/dates"
import type { PatientResponse } from "@/types/patients"

/** Whole years from a `YYYY-MM-DD` birth date to `today`, read as calendar dates. */
export function ageOn(dateOfBirth: string, today: Date): number | null {
  const [year, month, day] = dateOfBirth.slice(0, 10).split("-").map(Number)
  if (!year || !month || !day) return null
  const hadBirthday =
    today.getMonth() + 1 > month || (today.getMonth() + 1 === month && today.getDate() >= day)
  return today.getFullYear() - year - (hadBirthday ? 0 : 1)
}

function factsLine(patient: PatientResponse, today: Date): string | null {
  const age = patient.date_of_birth ? ageOn(patient.date_of_birth, today) : null
  const next = patient.next_session_date
    ? `Next ${formatDate(patient.next_session_date, { month: "short", day: "numeric" })}`
    : null
  const parts = [age === null ? null : `Age ${age}`, next].filter(Boolean)
  return parts.length ? parts.join(" · ") : null
}

function useSectionCounts(patientId: string): Partial<Record<ChartSectionKey, number>> {
  const { data: notes } = usePatientNotes(patientId)
  const { data: documents } = usePatientDocuments(patientId)
  const { data: measures } = usePatientOutcomeMeasures(patientId)
  const { data: problems } = usePatientProblems(patientId)
  const { data: diagnoses } = usePatientDiagnoses(patientId)
  const { data: medications } = usePatientMedications(patientId)
  const { data: charges } = usePatientCharges(patientId)
  return {
    notes: notes?.total,
    documents: documents?.total,
    measures: measures?.total,
    problems: problems?.data.filter((p) => p.status === "active").length,
    diagnoses: diagnoses?.total,
    medications: medications?.data.filter((m) => m.status === "active").length,
    billing: charges?.length,
  }
}

/** The sidebar inside a client's chart: back to the list, who this is, and the chart's sections. */
export function ChartMenu({ patientId }: { patientId: string }) {
  const pathname = usePathname()
  const searchParams = useSearchParams()
  const people = usePeopleTerm()
  const { data: patient } = usePatient(patientId)
  const counts = useSectionCounts(patientId)

  const chartHref = `/dashboard/patients/${patientId}`
  // The chart's note pages belong to Notes.
  const open = pathname === chartHref ? chartSectionFor(searchParams.get("tab")) : "notes"
  const facts = patient ? factsLine(patient, new Date()) : null
  const navRef = useRef<HTMLElement>(null)
  const edges = useScrollEdges(navRef)

  return (
    <div className="relative min-h-0 flex-1">
      <nav
        ref={navRef}
        aria-label="Chart"
        className="h-full scroll-py-8 overflow-y-auto px-3 py-4"
      >
        <Link
          href="/dashboard/patients"
          className="flex items-center gap-2 rounded-lg px-3 py-2 text-sm font-medium text-neutral-700 hover:bg-neutral-100 hover:text-neutral-900"
        >
          <ArrowLeft className="h-4 w-4" />
          All {people.many}
        </Link>

        <div className="mt-3 border-b border-neutral-200 px-3 pb-3">
          <p className="min-h-6 truncate text-base font-semibold text-neutral-900">
            {patient && `${patient.first_name} ${patient.last_name}`}
          </p>
          {facts && <p className="truncate text-xs text-neutral-600">{facts}</p>}
        </div>

        {CHART_SECTION_GROUPS.map((group) => (
          <div key={group.name} className="mt-4">
            <h2 className="px-3 text-xs font-semibold uppercase tracking-wide text-neutral-500">
              {group.name}
            </h2>
            <ul className="mt-1 space-y-0.5">
              {group.sections.map((key: ChartSectionKey) => {
                const { label, icon: Icon, useMarker } = CHART_SECTIONS[key]
                const isOpen = key === open
                const count = counts[key] ?? 0
                return (
                  <li key={key}>
                    <Link
                      href={chartSectionHref(patientId, key)}
                      aria-current={isOpen ? "page" : undefined}
                      className={`flex items-center gap-3 rounded-lg px-3 py-2 text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary-500 ${
                        isOpen
                          ? "bg-primary-50 text-primary-700 shadow-sm"
                          : "text-neutral-700 hover:bg-neutral-100 hover:text-neutral-900"
                      }`}
                    >
                      <Icon className="h-4 w-4" />
                      {label}
                      {useMarker && <SectionMarker useMarker={useMarker} patientId={patientId} />}
                      {count > 0 && (
                        <span className="ml-auto rounded-full bg-neutral-200 px-1.5 py-0.5 text-xs font-medium text-neutral-700">
                          {count}
                        </span>
                      )}
                    </Link>
                  </li>
                )
              })}
            </ul>
          </div>
        ))}
      </nav>
      {/* Overlay scrollbars hide that the menu scrolls; a fade at the cut edge shows it. */}
      {edges.above && <ScrollFade edge="top" />}
      {edges.below && <ScrollFade edge="bottom" />}
    </div>
  )
}

function SectionMarker({
  useMarker,
  patientId,
}: {
  useMarker: (patientId: string) => string | null
  patientId: string
}) {
  const marker = useMarker(patientId)
  if (!marker) return null
  return (
    <span
      role="img"
      aria-label={marker}
      title={marker}
      data-testid="chart-menu-marker"
      className="ml-auto h-2 w-2 shrink-0 rounded-full bg-amber-500"
    />
  )
}

function ScrollFade({ edge }: { edge: "top" | "bottom" }) {
  const placement = edge === "top" ? "top-0 bg-gradient-to-b" : "bottom-0 bg-gradient-to-t"
  return (
    <div
      aria-hidden="true"
      data-testid={`chart-menu-fade-${edge}`}
      className={`pointer-events-none absolute inset-x-0 h-8 from-card to-transparent ${placement}`}
    />
  )
}
