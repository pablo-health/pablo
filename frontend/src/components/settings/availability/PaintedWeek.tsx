// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { useEffect, useState } from "react"
import type { PracticeLocation, WeekBand, WeekBlock } from "@/types/availability"
import { minutesOf } from "@/lib/workingHours"
import { cn } from "@/lib/utils"
import { SLOT_MINUTES, isWhole, placeLook } from "./paintedWeek"

export const DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"] as const

const ROW_PX = 14

/** Flexible breaks are hatched over their window, lighter than the hours. */
export const FLOATING_BAND_CLASS =
  "rounded-sm border border-dashed border-primary-600/60 bg-[repeating-linear-gradient(135deg,var(--color-primary-200)_0_3px,transparent_3px_6px)]"

interface Cell {
  day: number
  minute: number
}

interface PaintedWeekProps {
  blocks: WeekBlock[]
  bands: WeekBand[]
  bandTitle: (band: WeekBand) => string
  axis: { start: number; end: number }
  offices: PracticeLocation[]
  chooseOffice: boolean
  editable: boolean
  onPaint: (days: number[], start: number, end: number) => void
}

function hourLabel(minute: number): string {
  const h = Math.floor(minute / 60)
  return `${h % 12 === 0 ? 12 : h % 12} ${h >= 12 ? "PM" : "AM"}`
}

function between(a: number, b: number): number[] {
  const out: number[] = []
  for (let i = Math.min(a, b); i <= Math.max(a, b); i += 1) out.push(i)
  return out
}

/**
 * The week as a grid: a column per day, a row per half hour. Blocks sit at
 * their true times; dragging across cells paints the rectangle it covers.
 */
export function PaintedWeek({
  blocks,
  bands,
  bandTitle,
  axis,
  offices,
  chooseOffice,
  editable,
  onPaint,
}: PaintedWeekProps) {
  const [anchor, setAnchor] = useState<Cell | null>(null)
  const [hover, setHover] = useState<Cell | null>(null)
  const rows = (axis.end - axis.start) / SLOT_MINUTES
  const top = (minute: number) => ((minute - axis.start) / SLOT_MINUTES) * ROW_PX

  useEffect(() => {
    if (!anchor) return
    const finish = () => {
      const last = hover ?? anchor
      const minutes = [anchor.minute, last.minute]
      onPaint(between(anchor.day, last.day), Math.min(...minutes), Math.max(...minutes) + SLOT_MINUTES)
      setAnchor(null)
      setHover(null)
    }
    window.addEventListener("pointerup", finish)
    return () => window.removeEventListener("pointerup", finish)
  }, [anchor, hover, onPaint])

  const selected = (cell: Cell) => {
    if (!anchor) return false
    const last = hover ?? anchor
    return (
      between(anchor.day, last.day).includes(cell.day) &&
      cell.minute >= Math.min(anchor.minute, last.minute) &&
      cell.minute <= Math.max(anchor.minute, last.minute)
    )
  }

  const hours: number[] = []
  for (let m = axis.start; m <= axis.end; m += 60) hours.push(m)

  return (
    <div data-testid="painted-week" className="grid grid-cols-[3rem_repeat(7,minmax(0,1fr))] gap-x-1 select-none">
      <span />
      {DAY_NAMES.map((name) => (
        <span key={name} className="pb-1 text-center text-[11px] font-medium text-muted-foreground">
          {name.slice(0, 3)}
        </span>
      ))}
      <div aria-hidden="true" className="relative" style={{ height: rows * ROW_PX }}>
        {hours.map((m) => (
          <span key={m} className="absolute right-1 -translate-y-1/2 text-[10px] text-muted-foreground" style={{ top: top(m) }}>
            {hourLabel(m)}
          </span>
        ))}
      </div>
      {DAY_NAMES.map((name, day) => (
        <div
          key={name}
          data-testid={`painted-day-${day}`}
          className="relative rounded-sm bg-foreground/[0.03]"
          style={{ height: rows * ROW_PX }}
        >
          <div className={cn("absolute inset-0", editable ? "pointer-events-none sm:pointer-events-auto" : "pointer-events-none")}>
            {Array.from({ length: rows }, (_, i) => {
              const cell = { day, minute: axis.start + i * SLOT_MINUTES }
              return (
                <div
                  key={cell.minute}
                  data-testid={`cell-${day}-${cell.minute}`}
                  className={cn(
                    "border-b border-foreground/[0.05]",
                    editable && "cursor-crosshair",
                    selected(cell) && "bg-foreground/15",
                  )}
                  style={{ height: ROW_PX }}
                  onPointerDown={(e) => {
                    e.preventDefault()
                    setAnchor(cell)
                  }}
                  onPointerEnter={() => anchor && setHover(cell)}
                />
              )
            })}
          </div>
          {blocks
            .filter((b) => b.day_of_week === day && isWhole(b))
            .map((block) => {
              const look = placeLook(block, offices, chooseOffice)
              const height = top(minutesOf(block.end)) - top(minutesOf(block.start))
              return (
                <div
                  key={`${block.start}-${block.place}-${block.location_id ?? ""}`}
                  data-testid="painted-block"
                  data-start={block.start}
                  data-end={block.end}
                  title={look.closedNote ?? undefined}
                  className={cn(
                    "pointer-events-none absolute inset-x-0.5 overflow-hidden rounded-sm px-1 text-[10px] leading-tight text-white",
                    look.closedNote && "opacity-50",
                  )}
                  style={{ top: top(minutesOf(block.start)), height, backgroundColor: look.color }}
                >
                  {height >= ROW_PX ? look.label : null}
                </div>
              )
            })}
          {bands
            .filter((band) => band.days_of_week.includes(day))
            .map((band) => {
              const start = minutesOf(band.window_start)
              const end = minutesOf(band.window_end)
              const title = bandTitle(band)
              return (
                <div
                  key={band.rule_id}
                  data-testid="painted-band"
                  className={cn("pointer-events-none absolute inset-x-0", FLOATING_BAND_CLASS)}
                  style={{ top: top(start), height: top(end) - top(start) }}
                >
                  <span
                    tabIndex={0}
                    title={title}
                    aria-label={title}
                    className="pointer-events-auto m-0.5 inline-block rounded-sm bg-background/90 px-1 text-[10px] text-foreground"
                  >
                    {`${band.label}, ${band.duration_minutes} min`}
                  </span>
                </div>
              )
            })}
        </div>
      ))}
    </div>
  )
}
