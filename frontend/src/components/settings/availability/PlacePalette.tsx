// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import type { PracticeLocation } from "@/types/availability"
import { cn } from "@/lib/utils"
import { type Brush, VIDEO_COLOR, officeColor } from "./paintedWeekModel"

export interface BrushOption {
  key: string
  label: string
  brush: Brush
  color: string | null
}

/** One option per open office (or one "In office"), then Video, then Erase. */
export function brushOptions(offices: PracticeLocation[], chooseOffice: boolean): BrushOption[] {
  const open = offices
    .map((office, index) => ({ office, index }))
    .filter(({ office }) => !office.archived_at)
  const officeOptions: BrushOption[] = chooseOffice
    ? open.map(({ office, index }) => ({
        key: office.id,
        label: office.name,
        brush: { kind: "office", locationId: office.id },
        color: officeColor(office, index),
      }))
    : [
        {
          key: "office",
          label: "In office",
          brush: { kind: "office", locationId: open[0]?.office.id ?? null },
          color: officeColor(open[0]?.office, open[0]?.index ?? 0),
        },
      ]
  return [
    ...officeOptions,
    { key: "video", label: "Video", brush: { kind: "video" }, color: VIDEO_COLOR },
    { key: "erase", label: "Erase", brush: { kind: "erase" }, color: null },
  ]
}

interface PlacePaletteProps {
  options: BrushOption[]
  selected: string
  onSelect: (key: string) => void
}

export function PlacePalette({ options, selected, onSelect }: PlacePaletteProps) {
  return (
    <div role="radiogroup" aria-label="Paint with" className="flex flex-wrap items-center gap-1.5">
      <span className="mr-1 text-xs font-medium text-muted-foreground">Paint with</span>
      {options.map((option) => (
        <button
          key={option.key}
          type="button"
          role="radio"
          aria-checked={selected === option.key}
          onClick={() => onSelect(option.key)}
          className={cn(
            "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs",
            selected === option.key
              ? "border-foreground bg-foreground/5 font-semibold"
              : "border-border text-muted-foreground",
          )}
        >
          <span
            aria-hidden="true"
            className={cn("inline-block h-2.5 w-2.5 rounded-full", !option.color && "border border-dashed border-foreground/50")}
            style={option.color ? { backgroundColor: option.color } : undefined}
          />
          {option.label}
        </button>
      ))}
    </div>
  )
}
