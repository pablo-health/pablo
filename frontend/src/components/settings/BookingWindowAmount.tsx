// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { type KeyboardEvent, useState } from "react"
import { Input } from "@/components/ui/input"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"

export interface WindowUnit {
  value: string
  one: string
  many: string
  /** How many stored units (hours or days) one of these is. */
  size: number
  /** The largest count the API accepts in this unit (a year of notice, two years ahead). */
  max: number
}

export const NOTICE_UNITS: WindowUnit[] = [
  { value: "hours", one: "hour", many: "hours", size: 1, max: 8760 },
  { value: "days", one: "day", many: "days", size: 24, max: 365 },
  { value: "weeks", one: "week", many: "weeks", size: 168, max: 52 },
]

export const HORIZON_UNITS: WindowUnit[] = [
  { value: "days", one: "day", many: "days", size: 1, max: 730 },
  { value: "weeks", one: "week", many: "weeks", size: 7, max: 104 },
  { value: "months", one: "month", many: "months", size: 30, max: 24 },
]

/** The largest unit that divides `total` evenly: 60 days is 2 months, 10 is 10 days. */
export function splitAmount(total: number, units: WindowUnit[]): { count: number; unit: WindowUnit } {
  const unit = [...units].reverse().find((u) => total > 0 && total % u.size === 0) ?? units[0]
  return { count: total / unit.size, unit }
}

export function formatAmount(total: number, units: WindowUnit[]): string {
  const { count, unit } = splitAmount(total, units)
  return `${count} ${count === 1 ? unit.one : unit.many}`
}

// Radix `Select.Item` rejects an empty value, so "use the default" needs its own.
const DEFAULT = "default"

/**
 * A number and a unit, stored as a total of the smallest unit. The number
 * saves on blur or Enter; the unit saves when picked.
 */
export function BookingWindowAmount({
  label,
  value,
  units,
  min,
  onChange,
  defaultTotal,
  disabled = false,
}: {
  label: string
  /** `null` follows the default, offered only when `defaultTotal` is given. */
  value: number | null
  units: WindowUnit[]
  min: number
  /** Resolves false when the save failed. */
  onChange: (total: number | null) => Promise<boolean>
  defaultTotal?: number
  disabled?: boolean
}) {
  // `shown` is the last value sent, so the fields show a change before the
  // save returns. While one of this control's own saves is unanswered, a new
  // `value` is noted and not shown: it can be an earlier save's, fetched
  // while a later one waits its turn, and showing it would undo the change on
  // screen. A save that fails while it is the one on screen shows `seen`, the
  // value the server last gave; so does the last answer to come in, unless
  // it is the value on screen and it was saved.
  const [state, setState] = useState({ shown: value, seen: value, unanswered: 0 })
  const [text, setText] = useState<string | null>(null)
  if (value !== state.seen) {
    setState({ ...state, seen: value, shown: state.unanswered > 0 ? state.shown : value })
  }
  const shown = state.shown
  const split = shown == null ? null : splitAmount(shown, units)

  function send(next: number | null) {
    if (next === shown) return
    setState((cur) => ({ ...cur, shown: next, unanswered: cur.unanswered + 1 }))
    void onChange(next).then((ok) => {
      setState((cur) => {
        const onScreen = cur.shown === next
        const last = cur.unanswered === 1
        const keep = last ? ok && onScreen : ok || !onScreen
        return { ...cur, unanswered: cur.unanswered - 1, shown: keep ? cur.shown : cur.seen }
      })
    })
  }

  function typedCount(max = Infinity): number | undefined {
    const count = Number(text)
    const valid = text != null && text.trim() !== "" && Number.isInteger(count)
    return valid && count >= min && count <= max ? count : undefined
  }

  function commitText() {
    const count = typedCount(split?.unit.max)
    setText(null)
    if (split && count !== undefined) send(count * split.unit.size)
  }

  function pickUnit(next: string) {
    if (next === DEFAULT) return send(null)
    const unit = units.find((u) => u.value === next) ?? units[0]
    // The number stays and the unit changes; from the default, its number.
    const count = typedCount() ?? (split ?? splitAmount(defaultTotal ?? 1, units)).count
    setText(null)
    // 50 days becomes 24 months, not 50, rather than a save the API refuses.
    send(Math.min(count, unit.max) * unit.size)
  }

  return (
    <div className="flex gap-2">
      {split && (
        <Input
          type="number"
          inputMode="numeric"
          min={min}
          max={split.unit.max}
          className="w-20"
          aria-label={`${label}: number`}
          value={text ?? String(split.count)}
          disabled={disabled}
          onChange={(e) => setText(e.target.value)}
          onBlur={commitText}
          onKeyDown={(e: KeyboardEvent<HTMLInputElement>) => {
            if (e.key === "Enter") e.currentTarget.blur()
          }}
        />
      )}
      <Select value={split ? split.unit.value : DEFAULT} onValueChange={pickUnit} disabled={disabled}>
        <SelectTrigger aria-label={`${label}: unit`} className={split ? "w-28" : undefined}>
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {defaultTotal != null && (
            <SelectItem value={DEFAULT}>Practice default ({formatAmount(defaultTotal, units)})</SelectItem>
          )}
          {units.map((u) => (
            <SelectItem key={u.value} value={u.value}>
              {split && split.count === 1 ? u.one : u.many}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  )
}
