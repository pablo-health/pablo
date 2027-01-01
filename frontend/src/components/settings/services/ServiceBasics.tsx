// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { type KeyboardEvent, useId, useState } from "react"
import { Input } from "@/components/ui/input"
import {
  COMMON_SERVICE_CODES,
  describeServiceCode,
  normalizeServiceCode,
} from "@/lib/serviceCodes"
import type { AppointmentTypeResponse, UpdateAppointmentTypeRequest } from "@/types/scheduling"

/** Whole-dollar fee input <-> stored cents. `null` (unset) is distinct from 0 (free). */
function feeInputValue(cents: number | null): string {
  return cents == null ? "" : String(cents / 100)
}

/** `undefined` when the text is not a fee, so the caller keeps the saved one. */
function parseFeeInput(raw: string): number | null | undefined {
  if (raw.trim() === "") return null
  const dollars = Number(raw)
  if (!Number.isFinite(dollars) || dollars < 0) return undefined
  return Math.round(dollars * 100)
}

function parseDurationInput(raw: string): number | undefined {
  const minutes = Number(raw)
  return raw.trim() !== "" && Number.isInteger(minutes) && minutes >= 5 && minutes <= 480 ? minutes : undefined
}

// A field's text, saved on blur. It follows the saved value until someone types,
// and a commit is compared with what was last saved, so a stale prop never wins.
function useSavedDraft<T>(saved: T, format: (value: T) => string) {
  const [text, setText] = useState(() => format(saved))
  const [dirty, setDirty] = useState(false)
  const [seen, setSeen] = useState(saved)
  const [sent, setSent] = useState(saved)
  if (saved !== seen) {
    setSeen(saved)
    setSent(saved)
    if (!dirty) setText(format(saved))
  }
  /** Shows `next`, or the last saved value for `undefined`; true when it is a change to save. */
  function commit(parsed: T | undefined): parsed is T {
    // Skip no-op updates: React keeps them queued, and a later render's resync would be undone.
    const shown = format(parsed === undefined ? sent : parsed)
    if (shown !== text) setText(shown)
    if (dirty) setDirty(false)
    if (parsed === undefined || parsed === sent) return false
    setSent(parsed)
    return true
  }
  return {
    text,
    edit(next: string) {
      setText(next)
      setDirty(true)
    },
    /** Commits, then sends a change. A failed send shows the last saved value again, so a retry goes out. */
    save(parsed: T | undefined, send: (value: T) => Promise<boolean>) {
      if (!commit(parsed)) return
      // The value the server last confirmed, not `sent`: that may be an earlier save still in flight.
      const before = saved
      void send(parsed).then((ok) => {
        if (ok) return
        setSent((cur) => (cur === parsed ? before : cur))
        setText((cur) => (cur === format(parsed) ? format(before) : cur))
      })
    },
  }
}

const cptInputValue = (cpt: string | null) => cpt ?? ""

// Enter commits a draft the same way leaving the field does.
function blurOnEnter(e: KeyboardEvent<HTMLInputElement>) {
  if (e.key === "Enter") e.currentTarget.blur()
}

/** A service's name, length, fee and service code, each saved when the field is left. */
export function ServiceBasics({
  appointmentType,
  onChange,
  varies = [],
}: {
  appointmentType: AppointmentTypeResponse
  /** Resolves false when the save failed. */
  onChange: (patch: UpdateAppointmentTypeRequest) => Promise<boolean>
  /** Fields whose copies differ across clinicians: shown empty, with "Varies". */
  varies?: readonly string[]
}) {
  const name = useSavedDraft(appointmentType.name, String)
  const cpt = useSavedDraft(appointmentType.cpt, cptInputValue)
  // Fee and length save on blur: a save per keystroke raced its own refetch,
  // and the field dropped the digits typed in between.
  const feeDraft = useSavedDraft(appointmentType.default_fee_cents, feeInputValue)
  const durationDraft = useSavedDraft(appointmentType.duration_minutes, String)
  const serviceCodeListId = useId()
  const knownCode = describeServiceCode(cpt.text)

  return (
    <div className="grid grid-cols-[1.4fr_0.8fr_0.8fr_1.1fr] gap-3">
      <label className="grid gap-1 text-[12.5px] font-semibold text-foreground">
        Name
        <Input
          value={name.text}
          onChange={(e) => name.edit(e.target.value)}
          onKeyDown={blurOnEnter}
          onBlur={() => name.save(name.text.trim() ? name.text : undefined, (next) => onChange({ name: next }))}
        />
      </label>
      <label className="grid gap-1 text-[12.5px] font-semibold text-foreground">
        Length
        <span className="flex items-center gap-1.5">
          <Input
            type="number"
            step={5}
            min={5}
            max={480}
            value={durationDraft.text}
            onChange={(e) => durationDraft.edit(e.target.value)}
            onKeyDown={blurOnEnter}
            onBlur={(e) => {
              const next = e.currentTarget.validity.badInput ? undefined : parseDurationInput(durationDraft.text)
              durationDraft.save(next, (minutes) => onChange({ duration_minutes: minutes }))
            }}
          />
          <span className="font-normal text-muted-foreground">min</span>
        </span>
      </label>
      <label className="grid gap-1 text-[12.5px] font-semibold text-foreground">
        Fee
        <span className="flex items-center gap-1.5">
          <span className="font-normal text-muted-foreground">$</span>
          <Input
            type="number"
            min={0}
            placeholder={varies.includes("default_fee_cents") ? "Varies" : undefined}
            value={feeDraft.text}
            onChange={(e) => feeDraft.edit(e.target.value)}
            onKeyDown={blurOnEnter}
            onBlur={(e) => {
              // A number input reports "" for text it can't parse; that is not an emptied fee.
              const next = e.currentTarget.validity.badInput ? undefined : parseFeeInput(feeDraft.text)
              feeDraft.save(next, (cents) => onChange({ default_fee_cents: cents }))
            }}
          />
        </span>
      </label>
      <label className="grid gap-1 text-[12.5px] font-semibold text-foreground">
        Service code
        <Input
          list={serviceCodeListId}
          value={cpt.text}
          placeholder={varies.includes("cpt") ? "Varies" : "Optional"}
          maxLength={10}
          onChange={(e) => cpt.edit(e.target.value)}
          onBlur={() => {
            // Only on a real change: tabbing through a settings field
            // should not write to the chart's billing setup.
            const next = normalizeServiceCode(cpt.text)
            cpt.save(next, (code) => onChange({ cpt: code }))
          }}
        />
        {/* A datalist rather than a select: the common codes are there to
            be picked, but a payer that wants something else must not be a
            reason to come and ask us for it. */}
        <datalist id={serviceCodeListId}>
          {COMMON_SERVICE_CODES.map((c) => (
            <option key={c.code} value={c.code}>
              {c.description}
            </option>
          ))}
        </datalist>
        <small className="text-[11.5px] font-normal text-muted-foreground">
          {knownCode ?? "Leave it blank until you need it."}
        </small>
      </label>
    </div>
  )
}
