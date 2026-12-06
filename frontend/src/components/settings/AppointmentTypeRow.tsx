// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { Calendar, ChevronDown, ChevronUp, UserPlus } from "lucide-react"
import Link from "next/link"
import { type KeyboardEvent, useId, useState } from "react"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { SegmentedControl, SettingsBadge, Toggle } from "@/components/settings/ui"
import { BookingWindowAmount, formatAmount, HORIZON_UNITS, NOTICE_UNITS } from "@/components/settings/BookingWindowAmount"
import { SchedulingTypeExtras } from "@/components/settings/settingsSlots.extensions"
import {
  COMMON_SERVICE_CODES,
  describeServiceCode,
  normalizeServiceCode,
} from "@/lib/serviceCodes"
import { usePeopleTerm } from "@/hooks/usePeopleTerm"
import { type PeopleWords } from "@/lib/peopleTerm"
import { cn } from "@/lib/utils"
import type {
  AppointmentAudience,
  AppointmentTypeResponse,
  UpdateAppointmentTypeRequest,
} from "@/types/scheduling"

// Only the labels follow the clinician's word; the stored audience values don't.
function audienceLabels(people: PeopleWords): Record<AppointmentAudience, string> {
  return {
    new: `New ${people.many}`,
    existing: `Existing ${people.many}`,
    both: "Anyone",
  }
}

function audienceOptions(people: PeopleWords): { value: AppointmentAudience; label: string }[] {
  const labels = audienceLabels(people)
  return [
    { value: "new", label: labels.new },
    { value: "existing", label: labels.existing },
    { value: "both", label: labels.both },
  ]
}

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

export function AppointmentTypeRow({
  appointmentType,
  open,
  onToggle,
  onChange,
  onDelete,
  showSelfBook,
  showOffering,
  defaultNoticeHours,
}: {
  appointmentType: AppointmentTypeResponse
  open: boolean
  onToggle: () => void
  /** Resolves false when the save failed. */
  onChange: (patch: UpdateAppointmentTypeRequest) => Promise<boolean>
  onDelete: () => void
  /** The per-type self-book switch. Only where the practice lets clients book at all. */
  showSelfBook: boolean
  /** When Pablo may offer this type, and how much warning it needs. */
  showOffering: boolean
  defaultNoticeHours: number
}) {
  const people = usePeopleTerm()
  const name = useSavedDraft(appointmentType.name, String)
  const cpt = useSavedDraft(appointmentType.cpt, cptInputValue)
  // Fee and length save on blur: a save per keystroke raced its own refetch,
  // and the field dropped the digits typed in between.
  const feeDraft = useSavedDraft(appointmentType.default_fee_cents, feeInputValue)
  const durationDraft = useSavedDraft(appointmentType.duration_minutes, String)
  const serviceCodeListId = useId()
  const isNewPatientType = appointmentType.audience === "new"
  const notice = appointmentType.min_notice_hours ?? defaultNoticeHours
  const fee = appointmentType.default_fee_cents
  const knownCode = describeServiceCode(cpt.text)

  return (
    <li className="block p-0">
      <div className="flex items-center gap-3.5 py-3">
        <button
          type="button"
          onClick={onToggle}
          aria-expanded={open}
          className="flex min-w-0 flex-1 items-center gap-3 border-0 bg-transparent p-0 text-left [font:inherit]"
        >
          <div
            className={cn(
              "grid h-8 w-8 shrink-0 place-items-center rounded-[9px]",
              isNewPatientType ? "bg-accent-300/25 text-accent-500" : "bg-primary-500/20 text-primary-700"
            )}
          >
            {isNewPatientType ? <UserPlus className="h-4 w-4" aria-hidden="true" /> : <Calendar className="h-4 w-4" aria-hidden="true" />}
          </div>
          <div className="min-w-0">
            <div className="flex items-center gap-2 text-sm font-semibold text-foreground">
              <span>{appointmentType.name}</span>
              <span className="font-medium text-muted-foreground">
                {appointmentType.duration_minutes} min
                {fee != null && <> &middot; {fee === 0 ? "Free" : `$${fee / 100}`}</>}
              </span>
              <SettingsBadge tone={appointmentType.audience === "new" ? "sky" : appointmentType.audience === "both" ? "mute" : "honey"}>
                {audienceLabels(people)[appointmentType.audience]}
              </SettingsBadge>
            </div>
            {showOffering && (
              <small className="mt-0.5 block text-[12.5px] text-muted-foreground" data-testid="appointment-type-offering">
                Bookable from {formatAmount(notice, NOTICE_UNITS)}
                {appointmentType.min_notice_hours == null ? " (default)" : ""} to{" "}
                {formatAmount(appointmentType.horizon, HORIZON_UNITS)} ahead
              </small>
            )}
          </div>
        </button>
        <div className="flex shrink-0 items-center gap-[18px]">
          <SchedulingTypeExtras appointmentType={appointmentType} onChange={onChange} />
          {showSelfBook && (
            <label className="grid justify-items-center gap-1 text-[10.5px] font-bold uppercase tracking-[0.08em] text-muted-foreground">
              Self-book
              <Toggle
                checked={appointmentType.self_bookable}
                onChange={(v) => onChange({ self_bookable: v })}
                label={`${appointmentType.name} self-book`}
              />
            </label>
          )}
          <Button type="button" variant="ghost" size="icon-sm" onClick={onToggle} aria-label={open ? "Collapse" : "Expand"}>
            {open ? <ChevronUp className="h-4 w-4" /> : <ChevronDown className="h-4 w-4" />}
          </Button>
        </div>
      </div>

      {open && (
        <div className="ml-11 mb-3 grid gap-3.5 rounded-xl border border-border bg-foreground/[0.04] p-[18px]">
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
                placeholder="Optional"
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

          <div className="grid gap-1">
            <span className="text-[12.5px] font-semibold text-foreground">Who is this for?</span>
            <SegmentedControl
              label="Who is this for?"
              value={appointmentType.audience}
              onChange={(value) => onChange({ audience: value })}
              options={audienceOptions(people)}
            />
          </div>

          {showOffering && (
          <div className="grid gap-2 text-[12.5px] font-semibold text-foreground" data-testid="appointment-type-offering-fields">
            <div className="flex flex-wrap items-center gap-2">
              {people.Many} can book as soon as
              <BookingWindowAmount
                label="As soon as"
                value={appointmentType.min_notice_hours}
                units={NOTICE_UNITS}
                min={0}
                defaultTotal={defaultNoticeHours}
                onChange={(hours) => onChange({ min_notice_hours: hours })}
              />
              {appointmentType.min_notice_hours != null && "from now"}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              and as far ahead as
              <BookingWindowAmount
                label="As far ahead as"
                value={appointmentType.horizon}
                units={HORIZON_UNITS}
                min={1}
                onChange={(days) => onChange({ horizon: days ?? appointmentType.horizon, horizon_unit: "days" })}
              />
            </div>
          </div>
          )}

          <div className="flex items-center justify-between gap-3">
            <span className="text-[12.5px] text-muted-foreground">
              {showOffering && (
                <>
                  Which days count comes from{" "}
                  <Link href="/dashboard/settings/availability" className="underline">
                    Availability
                  </Link>
                  . This never overrides it.
                </>
              )}
            </span>
            <Button type="button" variant="destructive" size="sm" onClick={onDelete}>
              Delete type
            </Button>
          </div>
        </div>
      )}
    </li>
  )
}
