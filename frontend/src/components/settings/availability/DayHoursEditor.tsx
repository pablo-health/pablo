// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { useState } from "react"
import type { PracticeLocation, WeekBlock } from "@/types/availability"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { formatClockTime } from "@/lib/workingHours"
import { DAY_NAMES } from "./PaintedWeek"
import { placeLook } from "./paintedWeekModel"

const SELECT_CLASS = "h-8 rounded-md border border-input bg-background px-2 text-xs"

function placeValue(block: WeekBlock): string {
  return block.place === "video" ? "video" : `office:${block.location_id ?? ""}`
}

interface DayHoursEditorProps {
  /** The blocks of the week shown, every day. */
  blocks: WeekBlock[]
  offices: PracticeLocation[]
  chooseOffice: boolean
  editable: boolean
  /** A new office block's place and video answer, as the palette would paint it. */
  newBlock: (day: number) => WeekBlock
  onChangeDay: (day: number, next: WeekBlock[]) => void
}

/**
 * A line per day, and an editor for exact times: the keyboard and phone path
 * to the same week the grid paints.
 */
export function DayHoursEditor({ blocks, offices, chooseOffice, editable, newBlock, onChangeDay }: DayHoursEditorProps) {
  const [open, setOpen] = useState<number | null>(null)
  const placeOptions = [
    ...(chooseOffice
      ? offices.map((o) => ({
          value: `office:${o.id}`,
          label: o.archived_at ? `${o.name} (closed)` : o.name,
          closed: !!o.archived_at,
        }))
      : [{ value: `office:${offices.find((o) => !o.archived_at)?.id ?? ""}`, label: "In office", closed: false }]),
    { value: "video", label: "Video", closed: false },
  ]

  return (
    <ul className="space-y-1.5">
      {DAY_NAMES.map((name, day) => {
        const mine = blocks.filter((b) => b.day_of_week === day)
        const summary = mine.length
          ? mine
              .map((b) => `${formatClockTime(b.start)} – ${formatClockTime(b.end)} ${placeLook(b, offices, chooseOffice).label}`)
              .join(", ")
          : "off"
        const closedNotes = [...new Set(mine.map((b) => placeLook(b, offices, chooseOffice).closedNote).filter(Boolean))]
        const update = (index: number, change: Partial<WeekBlock>) =>
          onChangeDay(day, mine.map((b, i) => (i === index ? { ...b, ...change } : b)))
        const setPlace = (index: number, value: string) => {
          if (value === "video") {
            update(index, { place: "video", location_id: undefined, video_from_office: undefined })
            return
          }
          const current = mine[index]
          update(index, {
            place: "office",
            location_id: value.slice("office:".length) || null,
            video_from_office: current.place === "office" ? current.video_from_office : newBlock(day).video_from_office,
          })
        }
        return (
          <li key={name} data-testid={`day-line-${day}`} className="text-[13px]">
            <div className="flex flex-wrap items-center gap-2">
              <span>
                <span className="font-medium">{name}:</span> <span className="text-muted-foreground">{summary}</span>
                {closedNotes.map((note) => (
                  <span key={note} className="text-muted-foreground">
                    {" · "}
                    {note}
                  </span>
                ))}
              </span>
              {editable && (
                <Button
                  size="sm"
                  variant="ghost"
                  aria-expanded={open === day}
                  aria-label={`Edit ${name}`}
                  onClick={() => setOpen(open === day ? null : day)}
                >
                  {open === day ? "Done" : "Edit"}
                </Button>
              )}
            </div>
            {open === day && (
              <div className="mt-1.5 space-y-1.5 pl-3">
                {mine.map((block, index) => {
                  const look = placeLook(block, offices, chooseOffice)
                  const options = placeOptions.some((o) => o.value === placeValue(block))
                    ? placeOptions
                    : [...placeOptions, { value: placeValue(block), label: look.label, closed: true }]
                  return (
                    <div key={index} className="flex flex-wrap items-center gap-1.5">
                      <Input
                        type="time"
                        aria-label={`${name} hours ${index + 1} start`}
                        value={block.start}
                        onChange={(e) => update(index, { start: e.target.value })}
                        className="h-8 w-[7.5rem] text-xs"
                      />
                      <span className="text-xs text-muted-foreground">to</span>
                      <Input
                        type="time"
                        aria-label={`${name} hours ${index + 1} end`}
                        value={block.end}
                        onChange={(e) => update(index, { end: e.target.value })}
                        className="h-8 w-[7.5rem] text-xs"
                      />
                      <select
                        aria-label={`${name} hours ${index + 1} place`}
                        value={placeValue(block)}
                        onChange={(e) => setPlace(index, e.target.value)}
                        className={SELECT_CLASS}
                      >
                        {options
                          .filter((o) => !o.closed || o.value === placeValue(block))
                          .map((o) => (
                            <option key={o.value} value={o.value}>
                              {o.label}
                            </option>
                          ))}
                      </select>
                      <Button
                        size="sm"
                        variant="ghost"
                        aria-label={`Remove ${name} hours ${index + 1}`}
                        onClick={() => onChangeDay(day, mine.filter((_, i) => i !== index))}
                      >
                        Remove
                      </Button>
                    </div>
                  )
                })}
                <Button size="sm" variant="outline" onClick={() => onChangeDay(day, [...mine, newBlock(day)])}>
                  Add hours
                </Button>
              </div>
            )}
          </li>
        )
      })}
    </ul>
  )
}
