// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Who treats this client, on the chart. The practice owner, an admin or the
 * primary clinician can add a co-treating clinician, remove one, or transfer
 * the client; everyone else treating them sees the list. Hidden when the
 * caller treats the client alone and there is nobody to add.
 */

"use client"

import { useState } from "react"
import { Button } from "@/components/ui/button"
import { useChangePatientClinicians, usePatientClinicians } from "@/hooks/usePatientClinicians"
import { usePeopleTerm } from "@/hooks/usePeopleTerm"
import type { ClinicianRole } from "@/lib/api/patientClinicians"

const ROLE_LABEL: Record<ClinicianRole, string> = {
  primary: "Primary",
  co_treating: "Co-treating",
  supervisor: "Supervisor",
  covering: "Covering",
}

const SELECT = "h-9 rounded-md border border-neutral-300 px-2 text-sm"

type Open = "add" | "transfer" | null

export function ChartClinicians({ patientId }: { patientId: string }) {
  const people = usePeopleTerm()
  const { data } = usePatientClinicians(patientId)
  const change = useChangePatientClinicians(patientId)
  const [open, setOpen] = useState<Open>(null)
  const [chosen, setChosen] = useState("")
  const [keepPrevious, setKeepPrevious] = useState(true)

  if (!data) return null
  const granted = new Set(data.clinicians.map((c) => c.user_id))
  const primary = data.clinicians.find((c) => c.role === "primary")
  const addable = data.options.filter((o) => !granted.has(o.user_id))
  const receivers = data.options.filter((o) => o.user_id !== primary?.user_id)
  if (data.clinicians.length <= 1 && addable.length === 0) return null

  const choices = open === "add" ? addable : receivers
  const show = (next: Open) => {
    setOpen(next)
    setChosen("")
  }
  const submit = () => {
    if (!chosen || !open) return
    const done = { onSuccess: () => show(null) }
    if (open === "add") change.mutate({ kind: "add", userId: chosen }, done)
    else change.mutate({ kind: "transfer", userId: chosen, keepPrevious }, done)
  }

  return (
    <section aria-label="Clinicians" className="card" data-testid="chart-clinicians">
      <div className="flex items-center justify-between gap-2">
        <h2 className="text-lg font-display font-semibold text-neutral-900">Clinicians</h2>
        {data.can_manage && (
          <div className="flex gap-2">
            {addable.length > 0 && (
              <Button variant="outline" size="sm" onClick={() => show("add")}>
                Add a clinician
              </Button>
            )}
            {receivers.length > 0 && (
              <Button variant="outline" size="sm" onClick={() => show("transfer")}>
                Transfer
              </Button>
            )}
          </div>
        )}
      </div>
      <ul className="mt-3 space-y-1.5" role="list">
        {data.clinicians.map((c) => (
          <li key={c.user_id} className="flex items-center justify-between gap-2 text-sm">
            <span>
              {c.name ?? "Unnamed clinician"}
              <span className="ml-2 text-neutral-500">{ROLE_LABEL[c.role]}</span>
            </span>
            {data.can_manage && c.role !== "primary" && (
              <Button
                variant="ghost"
                size="sm"
                disabled={change.isPending}
                onClick={() => change.mutate({ kind: "remove", userId: c.user_id })}
              >
                Remove
              </Button>
            )}
          </li>
        ))}
      </ul>
      {open && (
        <form
          className="mt-3 flex flex-wrap items-center gap-2"
          onSubmit={(e) => {
            e.preventDefault()
            submit()
          }}
        >
          <label htmlFor="chart-clinician-choice" className="text-sm">
            {open === "add" ? "Co-treating clinician" : "New primary clinician"}
          </label>
          <select
            id="chart-clinician-choice"
            value={chosen}
            onChange={(e) => setChosen(e.target.value)}
            className={SELECT}
          >
            <option value="">Choose…</option>
            {choices.map((o) => (
              <option key={o.user_id} value={o.user_id}>
                {o.name}
              </option>
            ))}
          </select>
          {open === "transfer" && primary && (
            <label className="flex items-center gap-1.5 text-sm">
              <input
                type="checkbox"
                checked={keepPrevious}
                onChange={(e) => setKeepPrevious(e.target.checked)}
              />
              Keep {primary.name ?? "the current primary clinician"} on as co-treating
            </label>
          )}
          <Button type="submit" size="sm" disabled={!chosen || change.isPending}>
            {open === "add" ? "Add" : `Transfer this ${people.one}`}
          </Button>
          <Button type="button" variant="ghost" size="sm" onClick={() => show(null)}>
            Cancel
          </Button>
        </form>
      )}
      {change.isError && (
        <p role="alert" className="mt-2 text-sm text-red-600">
          That didn&apos;t save. Try again.
        </p>
      )}
    </section>
  )
}
