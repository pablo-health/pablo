// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

/**
 * Archived clients: every soft-deleted client, a page at a time, each with
 * Reactivate. There is no window; a client stays here until the retention
 * purge. Reactivating brings back the sessions and notes archived with them.
 */

import { useState } from "react"
import { Undo2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import { useToast } from "@/components/ui/Toast"
import { usePatientList, useRestorePatient } from "@/hooks/usePatients"
import { useReadOnlyMode } from "@/lib/access/readOnlyMode"
import { usePeopleTerm, useSessionWords } from "@/hooks/usePeopleTerm"
import type { PatientResponse } from "@/types/patients"

export const ARCHIVED_PAGE_SIZE = 50

function formatArchivedAt(deletedAtIso: string | null): string {
  if (!deletedAtIso) return "—"
  try {
    return new Date(deletedAtIso).toLocaleDateString()
  } catch {
    return "—"
  }
}

export function ArchivedPatients() {
  const people = usePeopleTerm()
  const visit = useSessionWords()
  const { showToast } = useToast()
  const { readOnly } = useReadOnlyMode()
  const [page, setPage] = useState(1)
  const { data, isLoading, error } = usePatientList({
    include_deleted: "recent",
    page,
    page_size: ARCHIVED_PAGE_SIZE,
  })
  const reactivate = useRestorePatient()

  const patients: PatientResponse[] = data?.data ?? []
  const total = data?.total ?? 0
  const pageCount = Math.max(1, Math.ceil(total / ARCHIVED_PAGE_SIZE))

  const handleReactivate = async (patient: PatientResponse) => {
    try {
      await reactivate.mutateAsync(patient.id)
      // The last row on a later page leaves it empty: step back a page.
      if (patients.length === 1 && page > 1) setPage(page - 1)
      showToast(`Reactivated ${patient.first_name} ${patient.last_name}.`, "success")
    } catch {
      showToast(`Could not reactivate this ${people.one}. Please try again.`, "error")
    }
  }

  if (error) {
    return (
      <div className="card text-center py-12">
        <p className="text-red-500">
          Failed to load archived {people.many}. Please try again.
        </p>
      </div>
    )
  }

  if (isLoading) {
    return (
      <div className="card text-center py-12">
        <p className="text-neutral-500">Loading archived {people.many}...</p>
      </div>
    )
  }

  if (patients.length === 0 && page === 1) {
    return (
      <div className="card text-center py-12">
        <p className="text-neutral-500">
          No archived {people.many}. Archived charts are kept, and you can reactivate one
          at any time.
        </p>
      </div>
    )
  }

  return (
    <div className="card">
      <div className="overflow-x-auto">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Name</TableHead>
              <TableHead>{visit.Many}</TableHead>
              <TableHead>Archived</TableHead>
              {!readOnly && (
                <TableHead className="text-right">Actions</TableHead>
              )}
            </TableRow>
          </TableHeader>
          <TableBody>
            {patients.map((patient) => (
              <TableRow key={patient.id}>
                <TableCell className="font-medium">
                  {patient.first_name} {patient.last_name}
                </TableCell>
                <TableCell>{patient.session_count}</TableCell>
                <TableCell>{formatArchivedAt(patient.deleted_at)}</TableCell>
                {!readOnly && (
                  <TableCell className="text-right">
                    <Button
                      variant="ghost"
                      size="sm"
                      aria-label={`Reactivate ${people.one} ${patient.first_name} ${patient.last_name}`}
                      disabled={reactivate.isPending}
                      onClick={() => handleReactivate(patient)}
                    >
                      <Undo2 className="w-4 h-4 mr-2" />
                      Reactivate
                    </Button>
                  </TableCell>
                )}
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
      {pageCount > 1 && (
        <div className="mt-3 flex items-center justify-end gap-3 text-sm text-neutral-500">
          <span>
            Page {page} of {pageCount}
          </span>
          <Button
            variant="outline"
            size="sm"
            disabled={page <= 1}
            onClick={() => setPage((p) => p - 1)}
          >
            Previous
          </Button>
          <Button
            variant="outline"
            size="sm"
            disabled={page >= pageCount}
            onClick={() => setPage((p) => p + 1)}
          >
            Next
          </Button>
        </div>
      )}
    </div>
  )
}
