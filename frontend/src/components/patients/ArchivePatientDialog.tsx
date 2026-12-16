// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

/**
 * Archive a client from inside their chart. Archiving hides the chart from
 * the client list and keeps it; it can be reactivated from Archived at any
 * time. The confirm asks for the retention acknowledgement and the typed
 * last name, and says what is missing on click rather than disabling.
 */

import { useState } from "react"
import { useRouter } from "next/navigation"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { useToast } from "@/components/ui/Toast"
import { useDeletePatient } from "@/hooks/usePatients"
import { usePeopleTerm, useSessionWords } from "@/hooks/usePeopleTerm"
import type { PatientResponse } from "@/types/patients"

interface ArchivePatientDialogProps {
  patient: PatientResponse
  open: boolean
  onOpenChange: (open: boolean) => void
}

export function ArchivePatientDialog({ patient, open, onOpenChange }: ArchivePatientDialogProps) {
  const router = useRouter()
  const people = usePeopleTerm()
  const visit = useSessionWords()
  const { showToast } = useToast()
  const archive = useDeletePatient()
  const [acknowledged, setAcknowledged] = useState(false)
  const [typedName, setTypedName] = useState("")
  const [problems, setProblems] = useState<string[]>([])

  // A chart may not have a last name yet; then the first name confirms.
  const confirmName = patient.last_name.trim() || patient.first_name.trim()
  const fullName = `${patient.first_name} ${patient.last_name}`.trim()

  const handleOpenChange = (next: boolean) => {
    if (!next) {
      setAcknowledged(false)
      setTypedName("")
      setProblems([])
    }
    onOpenChange(next)
  }

  const handleArchive = async () => {
    const missing: string[] = []
    if (!acknowledged) {
      missing.push("Check the box to confirm your retention obligations.")
    }
    if (typedName.trim().toLowerCase() !== confirmName.toLowerCase()) {
      missing.push(
        typedName.trim()
          ? `The name you typed doesn't match. Type ${confirmName} to confirm.`
          : `Type ${confirmName} to confirm.`,
      )
    }
    setProblems(missing)
    if (missing.length > 0) return

    try {
      await archive.mutateAsync({ patientId: patient.id, acknowledgedRetentionObligation: true })
      showToast(`Archived ${fullName}.`, "success")
      handleOpenChange(false)
      router.push("/dashboard/patients")
    } catch {
      showToast(`Could not archive this ${people.one}. Please try again.`, "error")
    }
  }

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Archive {people.One}</DialogTitle>
          <DialogDescription>
            Archive <strong>{fullName}</strong>? Their chart, {visit.many} and notes are kept, and you
            can reactivate them from Archived at any time.
          </DialogDescription>
        </DialogHeader>
        <div className="flex items-start gap-3 rounded-md border border-neutral-200 bg-neutral-50 p-3">
          <Checkbox
            id="retention-acknowledged"
            checked={acknowledged}
            onCheckedChange={(checked) => setAcknowledged(checked === true)}
            disabled={archive.isPending}
            className="mt-0.5"
          />
          <Label
            htmlFor="retention-acknowledged"
            className="text-sm font-normal leading-relaxed cursor-pointer"
          >
            I confirm I have met my professional retention obligations for this{" "}
            {people.one}&apos;s record.
          </Label>
        </div>
        <div className="space-y-2">
          <Label htmlFor="archive-confirm-name">
            Type <strong>{confirmName}</strong> to confirm
          </Label>
          <Input
            id="archive-confirm-name"
            autoComplete="off"
            value={typedName}
            onChange={(e) => setTypedName(e.target.value)}
            disabled={archive.isPending}
          />
        </div>
        {problems.length > 0 && (
          <div role="alert" className="space-y-1 text-sm text-red-600">
            {problems.map((problem) => (
              <p key={problem}>{problem}</p>
            ))}
          </div>
        )}
        <DialogFooter>
          <Button
            variant="outline"
            onClick={() => handleOpenChange(false)}
            disabled={archive.isPending}
          >
            Cancel
          </Button>
          <Button onClick={handleArchive} disabled={archive.isPending}>
            {archive.isPending ? "Archiving..." : "Archive"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
