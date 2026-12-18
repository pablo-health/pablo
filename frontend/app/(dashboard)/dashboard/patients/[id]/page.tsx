// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { use, useEffect } from "react"
import { useRouter } from "next/navigation"
import { ChartClinicians } from "@/components/patients/ChartClinicians"
import { ChartGroups } from "@/components/patients/ChartGroups"
import { ClientTasks } from "@/components/patients/ClientTasks"
import { ClientPreferences } from "@/components/patients/preferences/ClientPreferences"
import { EditPatientButton } from "@/components/patients/EditPatientButton"
import { PatientExport } from "@/components/patients/PatientExport"
import { PatientSummary } from "@/components/patients/PatientSummary"
import { PatientChartSection } from "@/components/patients/PatientChartSection"
import { PatientChatDialog } from "@/components/patients/PatientChatDialog"
import { RecordActivity } from "@/components/patients/RecordActivity"
import { NewNoteButton } from "@/components/notes/NewNoteButton"
import { ClientMergeBanner } from "@/components/patients/merge/ClientMergeBanner"
import { useSettingsUserStatus } from "@/components/settings/useSettingsPreferences"
import { ClientWaitlistAction } from "@/components/waitlist/ClientWaitlistAction"
import { ApiError } from "@/lib/api/client"
import { usePatient } from "@/hooks/usePatients"
import { usePeopleTerm } from "@/hooks/usePeopleTerm"

interface PatientDetailPageProps {
  params: Promise<{
    id: string
  }>
  /**
   * `?tab=intake` opens that section of the chart, so a link can land on the part it is about.
   * `?merged=1` marks arriving from a record that was merged into this one.
   */
  searchParams?: Promise<{ tab?: string; merged?: string }>
}

const NO_SEARCH = Promise.resolve({})

export default function PatientDetailPage({ params, searchParams }: PatientDetailPageProps) {
  const people = usePeopleTerm()
  const { id } = use(params)
  const { tab, merged } = use<{ tab?: string; merged?: string }>(searchParams ?? NO_SEARCH)
  const { data: patient, isLoading, error } = usePatient(id)
  const { data: userStatus } = useSettingsUserStatus()
  const router = useRouter()
  const mergedInto =
    error instanceof ApiError && typeof error.details?.merged_into_id === "string"
      ? error.details.merged_into_id
      : null
  useEffect(() => {
    if (mergedInto) router.replace(`/dashboard/patients/${mergedInto}?merged=1`)
  }, [mergedInto, router])

  if (isLoading) {
    return (
      <div className="space-y-6">
        <div className="card text-center py-12">
          <p className="text-neutral-500">Loading {people.one} details...</p>
        </div>
      </div>
    )
  }

  if (mergedInto) {
    return (
      <div className="card text-center py-12">
        <p className="text-neutral-500">This record was merged. Opening the merged chart...</p>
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

  const fullName = `${patient.first_name} ${patient.last_name}`
  return (
    <div className="space-y-6">
      <ClientMergeBanner
        patientId={patient.id}
        isOwner={userStatus?.is_practice_owner === true}
        arrivedFromMerged={merged === "1"}
      />
      {/* One overview strip over whichever section is open; the sidebar's chart menu picks it. */}
      <PatientSummary
        patient={patient}
        actions={
          <>
            <RecordActivity patientId={patient.id} />
            <EditPatientButton patient={patient} />
            <PatientChatDialog patientId={patient.id} />
            <ClientWaitlistAction
              patientId={patient.id}
              patientName={fullName}
              shortName={patient.preferred_name || patient.first_name}
              patientStatus={patient.status}
            />
            <NewNoteButton patientId={patient.id} />
            <PatientExport patientId={patient.id} patientName={fullName} />
          </>
        }
      >
        <ClientPreferences
          patientId={patient.id}
          name={patient.preferred_name || patient.first_name}
          preferredName={patient.preferred_name}
          pronouns={patient.pronouns}
        />
        <ClientTasks patientId={patient.id} patientName={fullName} />
        <ChartClinicians patientId={patient.id} />
        <ChartGroups patientId={patient.id} />
      </PatientSummary>

      <PatientChartSection patientId={patient.id} tab={tab} />
    </div>
  )
}
