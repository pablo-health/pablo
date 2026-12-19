// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { useState } from "react"
import { Pencil } from "lucide-react"
import { Button } from "@/components/ui/button"
import { useReadOnlyMode } from "@/lib/access/readOnlyMode"
import type { PatientResponse } from "@/types/patients"
import { ArchivePatientDialog } from "./ArchivePatientDialog"
import { ClientMergeDialog } from "./merge/ClientMergeDialog"
import { PatientForm } from "./PatientForm"

interface EditPatientButtonProps {
  patient: PatientResponse
}

export function EditPatientButton({ patient }: EditPatientButtonProps) {
  const { readOnly } = useReadOnlyMode()
  const [open, setOpen] = useState(false)
  const [archiveOpen, setArchiveOpen] = useState(false)
  const [mergeOpen, setMergeOpen] = useState(false)
  const mayMerge = patient.abilities?.includes("merge") === true

  if (readOnly) return null

  return (
    <>
      <Button variant="outline" size="sm" onClick={() => setOpen(true)}>
        <Pencil className="h-4 w-4" />
        Edit
      </Button>
      <PatientForm
        mode="edit"
        patient={patient}
        open={open}
        onOpenChange={setOpen}
        onArchive={() => {
          setOpen(false)
          setArchiveOpen(true)
        }}
        onMerge={
          mayMerge
            ? () => {
                setOpen(false)
                setMergeOpen(true)
              }
            : undefined
        }
      />
      <ArchivePatientDialog patient={patient} open={archiveOpen} onOpenChange={setArchiveOpen} />
      <ClientMergeDialog
        patientId={patient.id}
        open={mergeOpen}
        onOpenChange={setMergeOpen}
        canViewRates={patient.abilities?.includes("view_rates") === true}
      />
    </>
  )
}
