// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { useState } from "react"
import { X } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { SegmentedControl } from "@/components/settings/ui"
import { useSaveServiceWhen, useServiceWhen } from "@/hooks/useAppointmentTypes"
import { formatClockTime, minutesOf } from "@/lib/workingHours"
import type { WhenDay, WhenRange } from "@/types/scheduling"

const DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

const DAY_OPTIONS: { value: WhenDay["offered"]; label: string }[] = [
  { value: "any", label: "Any time" },
  { value: "none", label: "Not offered" },
  { value: "times", label: "Set times" },
]

function toTime(minutes: number): string {
  const capped = Math.min(minutes, 23 * 60 + 30)
  return `${String(Math.floor(capped / 60)).padStart(2, "0")}:${String(capped % 60).padStart(2, "0")}`
}

/** Every half hour from 6 AM to 10 PM, and any saved time off that grid. */
function timeOptions(saved: string): string[] {
  const grid = Array.from({ length: 33 }, (_, i) => toTime(6 * 60 + i * 30))
  return grid.includes(saved) ? grid : [...grid, saved].sort()
}

function newRange(after: WhenRange | undefined): WhenRange {
  const start = after ? minutesOf(after.end) : 9 * 60
  const end = after ? start + 60 : 17 * 60
  return { start: toTime(start), end: toTime(end), only_this_service: false, enforcement: "hard" }
}

function TimeSelect({ label, value, onChange }: { label: string; value: string; onChange: (v: string) => void }) {
  return (
    <Select value={value} onValueChange={onChange}>
      <SelectTrigger aria-label={label} className="h-8 w-fit min-w-[calc(9ch+3rem)] text-xs">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {timeOptions(value).map((t) => (
          <SelectItem key={t} value={t}>
            {formatClockTime(t)}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  )
}

/** "When it's offered" on one of the caller's own services. */
export function ServiceWhen({ appointmentTypeId, serviceName }: { appointmentTypeId: string; serviceName: string }) {
  const { data, isError } = useServiceWhen(appointmentTypeId)
  const save = useSaveServiceWhen(appointmentTypeId)
  if (!data) {
    return isError ? <p className="text-sm text-red-600">When this service is offered could not be loaded.</p> : null
  }
  return (
    <WhenEditor
      saved={data.days}
      oneClinician={data.one_clinician}
      serviceName={serviceName}
      save={(days) => save.mutateAsync(days).then((r) => r.warnings)}
    />
  )
}

/**
 * The week editor, saved on each change. `save` resolves to the warnings to show.
 * With `unsaved`, the week shown is a starting point, so choosing "whenever" saves too.
 */
export function WhenEditor({
  saved,
  oneClinician,
  serviceName,
  save,
  unsaved = false,
}: {
  saved: WhenDay[]
  oneClinician: boolean
  serviceName: string
  save: (days: WhenDay[]) => Promise<string[]>
  unsaved?: boolean
}) {
  const [draft, setDraft] = useState<WhenDay[] | null>(null)
  const [certain, setCertain] = useState(false)
  const [problem, setProblem] = useState<string | null>(null)
  const [warnings, setWarnings] = useState<string[]>([])

  const days = draft ?? saved
  const onlyCertain = certain || days.some((d) => d.offered !== "any")

  function commit(next: WhenDay[]) {
    setDraft(next)
    const bad = next.find((d) => d.ranges.some((r) => minutesOf(r.end) <= minutesOf(r.start)))
    if (bad) {
      setProblem(`On ${DAY_NAMES[bad.day_of_week]}, each time has to end after it starts.`)
      return
    }
    setProblem(null)
    save(next).then(
      (returned) => {
        setWarnings(returned)
        setDraft((cur) => (cur === next ? null : cur))
      },
      () => {
        setDraft((cur) => (cur === next ? null : cur))
        setProblem("That change could not be saved. Try again.")
      },
    )
  }

  function changeDay(dayOfWeek: number, change: (day: WhenDay) => WhenDay) {
    commit(days.map((d) => (d.day_of_week === dayOfWeek ? change(d) : d)))
  }

  function chooseOffered(day: WhenDay, offered: WhenDay["offered"]) {
    if (offered === day.offered) return
    changeDay(day.day_of_week, () => ({
      day_of_week: day.day_of_week,
      offered,
      ranges: offered === "times" ? (day.ranges.length ? day.ranges : [newRange(undefined)]) : [],
    }))
  }

  function changeRange(day: WhenDay, index: number, patch: Partial<WhenRange>) {
    changeDay(day.day_of_week, (d) => ({
      ...d,
      ranges: d.ranges.map((r, i) => (i === index ? { ...r, ...patch } : r)),
    }))
  }

  function removeRange(day: WhenDay, index: number) {
    const ranges = day.ranges.filter((_, i) => i !== index)
    changeDay(day.day_of_week, (d) => ({ ...d, offered: ranges.length ? "times" : "any", ranges }))
  }

  function chooseWhenever(whenever: boolean) {
    setCertain(!whenever)
    if (whenever && (unsaved || days.some((d) => d.offered !== "any"))) {
      commit(days.map((d) => ({ day_of_week: d.day_of_week, offered: "any", ranges: [] })))
    }
  }

  const whenever = oneClinician ? "Whenever you're working" : "Whenever the clinician is working"

  return (
    <div className="grid gap-2" data-testid="service-when">
      <span className="text-[12.5px] font-semibold text-foreground">When it&apos;s offered</span>
      <SegmentedControl
        label="When it's offered"
        value={onlyCertain ? "certain" : "whenever"}
        onChange={(v) => chooseWhenever(v === "whenever")}
        options={[
          { value: "whenever", label: whenever },
          { value: "certain", label: "Only at certain times" },
        ]}
      />
      {onlyCertain && (
        <ul className="grid gap-2">
          {days.map((day) => {
            const name = DAY_NAMES[day.day_of_week]
            return (
              <li key={day.day_of_week} className="grid gap-1.5" data-testid={`service-when-${name}`}>
                <div className="flex flex-wrap items-center gap-3">
                  <span className="w-24 text-[12.5px] font-semibold text-foreground">{name}</span>
                  <SegmentedControl
                    label={name}
                    value={day.offered}
                    onChange={(v) => chooseOffered(day, v)}
                    options={DAY_OPTIONS}
                  />
                </div>
                {day.offered === "times" &&
                  day.ranges.map((range, i) => {
                    const n = i === 0 ? "" : ` (${i + 1})`
                    return (
                      <div key={i} className="ml-[108px] flex flex-wrap items-center gap-1.5">
                        <TimeSelect label={`${name} from${n}`} value={range.start} onChange={(v) => changeRange(day, i, { start: v })} />
                        <span className="text-xs text-muted-foreground">to</span>
                        <TimeSelect label={`${name} to${n}`} value={range.end} onChange={(v) => changeRange(day, i, { end: v })} />
                        <label className="ml-2 flex items-center gap-1.5 text-[12.5px] text-foreground">
                          <input
                            type="checkbox"
                            checked={range.only_this_service}
                            onChange={(e) => changeRange(day, i, { only_this_service: e.target.checked })}
                          />
                          Keep this time for {serviceName} only
                        </label>
                        <Button type="button" variant="ghost" size="icon-sm" aria-label={`Remove ${name} time${n}`} onClick={() => removeRange(day, i)}>
                          <X className="h-4 w-4" />
                        </Button>
                      </div>
                    )
                  })}
                {day.offered === "times" && (
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    className="ml-[108px] w-fit"
                    onClick={() => changeDay(day.day_of_week, (d) => ({ ...d, ranges: [...d.ranges, newRange(d.ranges.at(-1))] }))}
                  >
                    Add a time
                  </Button>
                )}
              </li>
            )
          })}
        </ul>
      )}
      {problem && (
        <p role="alert" className="text-sm text-red-600">
          {problem}
        </p>
      )}
      {!draft &&
        warnings.map((warning) => (
          <p key={warning} role="status" className="text-[12.5px] text-amber-800">
            {warning}
          </p>
        ))}
    </div>
  )
}
