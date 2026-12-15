// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import Link from "next/link"
import { useState } from "react"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Textarea } from "@/components/ui/textarea"
import {
  useCreatePanelApplication,
  useDeletePanelApplication,
  useUpdatePanelApplication,
} from "@/hooks/useCredentialingChecklist"
import { usePayers } from "@/hooks/useCoverage"
import { civilDate } from "@/lib/dates"
import type {
  PanelApplication,
  PanelApplicationChanges,
  PanelApplicationStatus,
} from "@/types/credentialing"
import { STATUS_LABELS } from "./panelStatus"

const PAYERS_PAGE = "/dashboard/billing/setup/payers"

const SELECT_CLASS = "h-9 w-full rounded-md border border-input bg-white px-3 text-sm"

interface PanelApplicationFormProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  /** The row being edited; absent when adding one. Only her own rows. */
  application?: PanelApplication
}

/**
 * Add or update an application she filed herself.
 *
 * The payer is picked from the practice's own list and fixed once saved; a
 * missing one is added on the payers page, not here.
 */
export function PanelApplicationForm({
  open,
  onOpenChange,
  application,
}: PanelApplicationFormProps) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-[560px]">
        {/* Remounted per open, so a reopened form starts from the row again. */}
        {open && (
          <FormBody application={application} onDone={() => onOpenChange(false)} />
        )}
      </DialogContent>
    </Dialog>
  )
}

function FormBody({
  application,
  onDone,
}: {
  application?: PanelApplication
  onDone: () => void
}) {
  const editing = application !== undefined
  const { data: payers } = usePayers()
  const create = useCreatePanelApplication()
  const update = useUpdatePanelApplication()
  const remove = useDeletePanelApplication()

  const [payerId, setPayerId] = useState("")
  const [status, setStatus] = useState<PanelApplicationStatus>(
    application?.status ?? "submitted",
  )
  const [filedOn, setFiledOn] = useState(toCivil(application?.submitted_at))
  const [followUpOn, setFollowUpOn] = useState(toCivil(application?.due_at))
  const [inNetworkOn, setInNetworkOn] = useState(toCivil(application?.effective_at))
  const [reference, setReference] = useState(application?.reference ?? "")
  const [notes, setNotes] = useState(application?.notes ?? "")
  const [confirmingRemove, setConfirmingRemove] = useState(false)

  const saving = create.isPending || update.isPending || remove.isPending
  const failed = create.isError || update.isError || remove.isError
  const payerList = payers?.data ?? []

  const onSubmit = async (event: React.FormEvent) => {
    event.preventDefault()
    const changes: PanelApplicationChanges = {
      status,
      submitted_at: toInstant(filedOn),
      due_at: toInstant(followUpOn),
      effective_at: status === "effective" ? toInstant(inNetworkOn) : null,
      reference: reference.trim() || null,
      notes: notes.trim() || null,
    }
    try {
      if (editing) {
        await update.mutateAsync({ id: application.id, changes })
      } else {
        await create.mutateAsync({ payer_id: payerId, ...changes })
      }
      onDone()
    } catch {
      // The error line below says so; the form keeps what she typed.
    }
  }

  const onRemove = async () => {
    if (!editing) return
    if (!confirmingRemove) {
      setConfirmingRemove(true)
      return
    }
    try {
      await remove.mutateAsync(application.id)
      onDone()
    } catch {
      // Shown below.
    }
  }

  return (
    <form onSubmit={onSubmit} className="space-y-4">
      <DialogHeader>
        <DialogTitle>
          {editing
            ? `Update ${application.payer_name ?? "this application"}`
            : "Add an application"}
        </DialogTitle>
      </DialogHeader>

      {!editing && (
        <div className="space-y-1">
          <Label htmlFor="panel-payer">Insurance company</Label>
          <select
            id="panel-payer"
            value={payerId}
            onChange={(e) => setPayerId(e.target.value)}
            className={SELECT_CLASS}
            required
          >
            <option value="">Choose one</option>
            {payerList.map((payer) => (
              <option key={payer.id} value={payer.id}>
                {payer.name}
              </option>
            ))}
          </select>
          <Link href={PAYERS_PAGE} className="text-sm font-medium underline">
            Not listed? Add it in your payers
          </Link>
        </div>
      )}

      <div className="space-y-1">
        <Label htmlFor="panel-status">Where it stands</Label>
        <select
          id="panel-status"
          value={status}
          onChange={(e) => setStatus(e.target.value as PanelApplicationStatus)}
          className={SELECT_CLASS}
        >
          {(Object.keys(STATUS_LABELS) as PanelApplicationStatus[]).map((value) => (
            <option key={value} value={value}>
              {STATUS_LABELS[value]}
            </option>
          ))}
        </select>
      </div>

      <div className="grid grid-cols-2 gap-3">
        <div className="space-y-1">
          <Label htmlFor="panel-filed">Date you filed</Label>
          <Input
            id="panel-filed"
            type="date"
            value={filedOn}
            onChange={(e) => setFiledOn(e.target.value)}
          />
        </div>
        <div className="space-y-1">
          <Label htmlFor="panel-follow-up">Follow up on</Label>
          <Input
            id="panel-follow-up"
            type="date"
            value={followUpOn}
            onChange={(e) => setFollowUpOn(e.target.value)}
          />
        </div>
      </div>
      <p className="-mt-2 text-sm text-muted-foreground">
        On that date it moves to the top of your list.
      </p>

      {status === "effective" && (
        <div className="space-y-1">
          <Label htmlFor="panel-in-network">In network since</Label>
          <Input
            id="panel-in-network"
            type="date"
            value={inNetworkOn}
            onChange={(e) => setInNetworkOn(e.target.value)}
          />
        </div>
      )}

      <div className="space-y-1">
        <Label htmlFor="panel-reference">
          Their reference number <span className="font-normal text-muted-foreground">(optional)</span>
        </Label>
        <Input
          id="panel-reference"
          value={reference}
          maxLength={80}
          placeholder="The number on their confirmation"
          onChange={(e) => setReference(e.target.value)}
        />
      </div>

      <div className="space-y-1">
        <Label htmlFor="panel-notes">
          Notes <span className="font-normal text-muted-foreground">(optional)</span>
        </Label>
        <Textarea
          id="panel-notes"
          rows={3}
          value={notes}
          placeholder="Who you spoke to, what they said"
          onChange={(e) => setNotes(e.target.value)}
        />
      </div>

      {failed && (
        <p role="alert" className="text-sm text-red-700">
          We couldn&rsquo;t save that just now. Try again in a moment.
        </p>
      )}

      <DialogFooter className="gap-2">
        {editing && (
          <Button
            type="button"
            variant="ghost"
            className="mr-auto"
            onClick={onRemove}
            disabled={saving}
          >
            {confirmingRemove ? "Yes, remove it" : "Remove"}
          </Button>
        )}
        <Button type="button" variant="ghost" onClick={onDone} disabled={saving}>
          Cancel
        </Button>
        <Button type="submit" disabled={saving || (!editing && !payerId)}>
          Save
        </Button>
      </DialogFooter>
    </form>
  )
}

/** An instant as the date input's "YYYY-MM-DD", on her own calendar. */
function toCivil(iso: string | null | undefined): string {
  return iso ? civilDate(new Date(iso)) : ""
}

/** The start of that day on her own calendar, or null when the input is empty. */
function toInstant(civil: string): string | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(civil)
  if (!match) return null
  const [year, month, day] = match.slice(1).map(Number)
  return new Date(year, month - 1, day).toISOString()
}
