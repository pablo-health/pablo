// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { Suspense } from "react"
import { PatientTable } from "@/components/patients/PatientTable"
import { usePeopleTerm } from "@/hooks/usePeopleTerm"

export default function PatientsPage() {
  const people = usePeopleTerm()
  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-3xl font-display font-bold text-neutral-900">
          {people.Many}
        </h1>
        <p className="text-neutral-600 mt-2">
          Manage your {people.one} information
        </p>
      </div>

      <Suspense fallback={null}>
        <PatientTable />
      </Suspense>
    </div>
  )
}
