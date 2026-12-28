// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import type { WeekRepeats as Repeats } from "@/types/availability"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { formatCivilDate } from "@/lib/dates"
import { mondayOf, type WeekLetter } from "@/lib/weekLetter"
import { cn } from "@/lib/utils"
import { SegmentedControl } from "../ui"

interface WeekRepeatsProps {
  repeats: Repeats
  weekAStart: string | null
  shown: WeekLetter
  editable: boolean
  onRepeats: (next: Repeats) => void
  onWeekAStart: (date: string | null) => void
  onShow: (week: WeekLetter) => void
}

const WEEKS: { letter: WeekLetter; label: string }[] = [
  { letter: "a", label: "Week A" },
  { letter: "b", label: "Week B" },
]

/** "Repeats" every week or on a two-week pattern, and which of the two weeks is on the grid. */
export function WeekRepeats({ repeats, weekAStart, shown, editable, onRepeats, onWeekAStart, onShow }: WeekRepeatsProps) {
  return (
    <div className="space-y-3">
      {editable && (
        <div className="flex flex-wrap items-center gap-3">
          <span className="text-sm">Repeats</span>
          <SegmentedControl
            label="Repeats"
            value={repeats}
            options={[
              { value: "every_week", label: "Every week" },
              { value: "two_weeks", label: "Two-week pattern" },
            ]}
            onChange={onRepeats}
          />
        </div>
      )}

      {repeats === "two_weeks" && (
        <div className="flex flex-wrap items-center gap-4">
          <div role="tablist" aria-label="Which week" className="inline-flex gap-1">
            {WEEKS.map(({ letter, label }) => (
              <button
                key={letter}
                type="button"
                role="tab"
                aria-selected={shown === letter}
                className={cn(
                  "rounded-md px-3 py-1 text-sm",
                  shown === letter ? "bg-foreground text-background" : "bg-foreground/[0.06] text-foreground",
                )}
                onClick={() => onShow(letter)}
              >
                {label}
              </button>
            ))}
          </div>
          {editable && (
            <div className="flex items-center gap-2">
              <Label htmlFor="week-a-starts">Week A starts</Label>
              <Input
                id="week-a-starts"
                type="date"
                className="w-40"
                value={weekAStart ?? ""}
                onChange={(e) => onWeekAStart(e.target.value || null)}
              />
            </div>
          )}
          {weekAStart && (
            <span className="text-sm text-muted-foreground" data-testid="week-a-starts">
              {`Week A starts ${formatCivilDate(mondayOf(weekAStart), { weekday: "short", month: "short", day: "numeric" }).replace(",", "")}.`}
            </span>
          )}
        </div>
      )}
    </div>
  )
}
