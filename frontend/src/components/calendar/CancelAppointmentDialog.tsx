// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { usePeopleTerm, useSessionWords } from "@/hooks/usePeopleTerm"
import type { AppointmentResponse } from "@/types/scheduling"

export function CancelAppointmentDialog({
  open,
  appointment,
  day,
  wholeSeries,
  pending,
  onKeep,
  onConfirm,
}: {
  open: boolean
  appointment: AppointmentResponse
  day: string
  wholeSeries: boolean
  pending: boolean
  onKeep: () => void
  onConfirm: () => void
}) {
  const people = usePeopleTerm()
  const visit = useSessionWords()
  const who = appointment.patient_name ?? `your ${people.one}`
  const Who = appointment.patient_name ?? `Your ${people.one}`
  return (
    <Dialog open={open} onOpenChange={(isOpen) => !isOpen && !pending && onKeep()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>
            {wholeSeries
              ? `Cancel this and every later ${visit.one} in the series?`
              : `Cancel ${who}'s appointment on ${day}?`}
          </DialogTitle>
          <DialogDescription>
            {wholeSeries && `${Who}'s ${visit.many} from ${day} on will be cancelled. `}
            {/* The clinician cancel routes send the client nothing; change this if they ever do. */}
            {Who} won&apos;t get a message from Pablo about this, so let them know.
          </DialogDescription>
        </DialogHeader>
        <DialogFooter>
          <Button variant="outline" onClick={onKeep} disabled={pending}>
            Keep it
          </Button>
          <Button variant="destructive" onClick={onConfirm} disabled={pending}>
            {pending ? "Cancelling…" : wholeSeries ? "Cancel series" : "Cancel appointment"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
