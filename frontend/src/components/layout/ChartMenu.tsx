// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { usePathname, useSearchParams } from "next/navigation"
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
import { formatDate } from "@/lib/dates"
import type { PatientResponse } from "@/types/patients"
import { SectionMenu } from "./SectionMenu"
import { useNow } from "@/hooks/useNow"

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
  const now = useNow()
  const facts = patient ? factsLine(patient, now) : null

  const groups = CHART_SECTION_GROUPS.map((group) => ({
    name: group.name,
    items: group.sections.map((key: ChartSectionKey) => {
      const { label, icon, useMarker } = CHART_SECTIONS[key]
      return {
        key,
        label,
        icon,
        href: chartSectionHref(patientId, key),
        count: counts[key],
        extra: useMarker && <SectionMarker useMarker={useMarker} patientId={patientId} />,
      }
    }),
  }))

  return (
    <SectionMenu
      label="Chart"
      testId="chart-menu"
      back={{ href: "/dashboard/patients", label: `All ${people.many}` }}
      header={
        <>
          <p className="min-h-6 truncate text-base font-semibold text-neutral-900">
            {patient && `${patient.first_name} ${patient.last_name}`}
          </p>
          {facts && <p className="truncate text-xs text-neutral-600">{facts}</p>}
        </>
      }
      groups={groups}
      open={open}
    />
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
