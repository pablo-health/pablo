// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { use } from "react"
import { ChartClinicians } from "@/components/patients/ChartClinicians"
import { ClientTasks } from "@/components/patients/ClientTasks"
import { ClientPreferences } from "@/components/patients/preferences/ClientPreferences"
import { EditPatientButton } from "@/components/patients/EditPatientButton"
import { PatientExport } from "@/components/patients/PatientExport"
import { PatientSummary } from "@/components/patients/PatientSummary"
import { PatientChartSection } from "@/components/patients/PatientChartSection"
import { PatientChatDialog } from "@/components/patients/PatientChatDialog"
import { PatientChartExtras } from "@/components/patients/PatientChartExtras"
import { RecordActivity } from "@/components/patients/RecordActivity"
import { NewNoteButton } from "@/components/notes/NewNoteButton"
import { ClientWaitlistAction } from "@/components/waitlist/ClientWaitlistAction"
import { usePatient } from "@/hooks/usePatients"
import { usePeopleTerm } from "@/hooks/usePeopleTerm"

interface PatientDetailPageProps {
  params: Promise<{
    id: string
  }>
  /** `?tab=intake` opens that section of the chart, so a link can land on the part it is about. */
  searchParams?: Promise<{ tab?: string }>
}

const NO_SEARCH = Promise.resolve({})

export default function PatientDetailPage({ params, searchParams }: PatientDetailPageProps) {
  const people = usePeopleTerm()
  const { id } = use(params)
  const { tab } = use<{ tab?: string }>(searchParams ?? NO_SEARCH)
  const { data: patient, isLoading, error } = usePatient(id)

  if (isLoading) {
    return (
      <div className="space-y-6">
        <div className="card text-center py-12">
          <p className="text-neutral-500">Loading {people.one} details...</p>
        </div>
      </div>
    )
  }

  if (error || !patient) {
    return (
      <div className="space-y-6">
        <div className="card text-center py-12">
          <p className="text-red-500">
            {error ? `Failed to load ${people.one} details.` : `${people.One} not found`}
          </p>
        </div>
      </div>
    )
  }

  return (
    <div className="space-y-6">
      {/* The way back to the list is the sidebar's chart menu. */}
      <div className="flex items-center justify-end">
        <div className="flex items-center gap-2">
          <RecordActivity patientId={patient.id} />
          <EditPatientButton patient={patient} />
          <PatientChatDialog patientId={patient.id} />
          <ClientWaitlistAction
            patientId={patient.id}
            patientName={`${patient.first_name} ${patient.last_name}`}
            shortName={patient.preferred_name || patient.first_name}
            patientStatus={patient.status}
          />
          <NewNoteButton patientId={patient.id} />
          <PatientExport
            patientId={patient.id}
            patientName={`${patient.first_name} ${patient.last_name}`}
          />
        </div>
      </div>

      <PatientSummary patient={patient} />

      <ClientPreferences
        patientId={patient.id}
        name={patient.preferred_name || patient.first_name}
        preferredName={patient.preferred_name}
        pronouns={patient.pronouns}
      />

      <ClientTasks patientId={patient.id} patientName={`${patient.first_name} ${patient.last_name}`} />

      <ChartClinicians patientId={patient.id} />

      <PatientChartSection patientId={patient.id} tab={tab} />

      <PatientChartExtras patientId={patient.id} />
    </div>
  )
}
