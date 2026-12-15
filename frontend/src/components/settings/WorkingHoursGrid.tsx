// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { Fragment } from "react"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { useSessionWords } from "@/hooks/usePeopleTerm"
import { Button } from "@/components/ui/button"
import { Label } from "@/components/ui/label"
import { Skeleton } from "@/components/ui/skeleton"
import {
  useAvailabilityRules,
  useCreateAvailabilityRule,
  useUpdateAvailabilityRule,
  useDeleteAvailabilityRule,
} from "@/hooks/useAvailability"
import { usePreferences, useUpdatePreferences } from "@/hooks/usePreferences"
import { isPracticeWide, type AvailabilityRule } from "@/types/availability"
import { deriveWorkingHoursWindow, formatClockTime } from "@/lib/workingHours"
import { weekdayFloatingWindows, weekdayRanges } from "@/components/calendar/editorial/schedule"
import { summarize } from "./AvailabilitySettings"
import { TimezoneSelect } from "./TimezoneSelect"
import { Toggle } from "./ui"
import { cn } from "@/lib/utils"

const DAYS = [
  { dayOfWeek: 0, label: "Monday" },
  { dayOfWeek: 1, label: "Tuesday" },
  { dayOfWeek: 2, label: "Wednesday" },
  { dayOfWeek: 3, label: "Thursday" },
  { dayOfWeek: 4, label: "Friday" },
  { dayOfWeek: 5, label: "Saturday" },
  { dayOfWeek: 6, label: "Sunday" },
] as const

const AXIS_START_HOUR = 6
const AXIS_END_HOUR = 22

/** Every half hour from 6 AM to 10 PM, the grid's axis. */
const TIME_OPTIONS = Array.from({ length: (AXIS_END_HOUR - AXIS_START_HOUR) * 2 + 1 }, (_, i) => {
  const totalMinutes = AXIS_START_HOUR * 60 + i * 30
  const h = Math.floor(totalMinutes / 60)
  const m = totalMinutes % 60
  return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}`
})

const DEFAULT_START = "09:00"
const DEFAULT_END = "17:00"

/**
 * Each time select sizes to its label instead of a fixed width, with a floor
 * that fits the longest one ("12:30 PM") plus padding and the chevron, so
 * start and end line up whatever time is chosen. A fixed width clipped
 * "9:00 AM" to "9:00 AI" once the labels gained minutes.
 */
const TIME_TRIGGER_CLASS = "h-8 w-fit min-w-[calc(9ch+3rem)] text-xs"

/** Floating blocks are hatched over their window, lighter than the hours. */
const FLOATING_BAND_CLASS =
  "rounded-sm border border-dashed border-primary-600/60 bg-[repeating-linear-gradient(135deg,var(--color-primary-200)_0_3px,transparent_3px_6px)]"

function barPercent(minute: number): number {
  const hours = minute / 60
  return Math.max(0, Math.min(100, ((hours - AXIS_START_HOUR) / (AXIS_END_HOUR - AXIS_START_HOUR)) * 100))
}

interface DayRuleMap {
  [dayOfWeek: number]: AvailabilityRule
}

/**
 * Practice > Availability's "Working hours" card: a seven-row week grid
 * backed directly by `working_hours` availability rules — one rule per
 * enabled day. Toggling a day off deletes its rule; toggling on creates one
 * with the default 9-5 times. This is the friendly path for the one rule
 * type common to every practice; every other rule type still goes through
 * the generic rules engine and `RuleForm`.
 */
export function WorkingHoursGrid() {
  const visit = useSessionWords()
  const { data, isLoading } = useAvailabilityRules()
  const { data: preferences } = usePreferences()
  const updatePreferences = useUpdatePreferences()
  const createMutation = useCreateAvailabilityRule()
  const updateMutation = useUpdateAvailabilityRule()
  const deleteMutation = useDeleteAvailabilityRule()

  const rules = data?.data ?? []
  // Practice-wide hours only: a window scoped to one appointment type is
  // listed on its own card, and toggling a day here must never delete it.
  const workingHoursRules = rules.filter(
    (r) => r.rule_type === "working_hours" && isPracticeWide(r)
  )
  const ruleByDay: DayRuleMap = {}
  for (const rule of workingHoursRules) {
    const day = Number(rule.params.day_of_week)
    ruleByDay[day] = rule
  }
  const isSaving = createMutation.isPending || updateMutation.isPending || deleteMutation.isPending
  const window = deriveWorkingHoursWindow(rules)
  const floatingRules = rules.filter((r) => r.rule_type === "floating_block" && isPracticeWide(r))

  function handleToggle(dayOfWeek: number, on: boolean) {
    const existing = ruleByDay[dayOfWeek]
    if (on) {
      if (existing) return
      createMutation.mutate({
        rule_type: "working_hours",
        enforcement: "hard",
        params: { day_of_week: dayOfWeek, start: DEFAULT_START, end: DEFAULT_END },
      })
    } else {
      if (!existing) return
      deleteMutation.mutate(existing.id)
    }
  }

  function handleTimeChange(dayOfWeek: number, field: "start" | "end", value: string) {
    const existing = ruleByDay[dayOfWeek]
    if (!existing) return
    const start = field === "start" ? value : String(existing.params.start)
    const end = field === "end" ? value : String(existing.params.end)
    if (end <= start) return
    updateMutation.mutate({ ruleId: existing.id, data: { params: { day_of_week: dayOfWeek, start, end } } })
  }

  function handleSeedWeekdays() {
    for (const { dayOfWeek } of DAYS) {
      if (dayOfWeek > 4) continue
      if (ruleByDay[dayOfWeek]) continue
      createMutation.mutate({
        rule_type: "working_hours",
        enforcement: "hard",
        params: { day_of_week: dayOfWeek, start: DEFAULT_START, end: DEFAULT_END },
      })
    }
  }

  if (isLoading) {
    return (
      <div className="space-y-2">
        <Skeleton className="h-40 w-full" />
      </div>
    )
  }

  return (
    <div className="space-y-3">
      {workingHoursRules.length === 0 && (
        <Button size="sm" variant="outline" onClick={handleSeedWeekdays} disabled={isSaving}>
          Set Monday to Friday, 9 to 5
        </Button>
      )}

      {/* One grid for every row, so the time column is as wide as its widest
          row and the bars stay aligned. Below sm the times drop to their own
          line rather than squeezing the bar to nothing. */}
      <div
        data-testid="working-hours-grid"
        className="grid grid-cols-[5rem_auto_minmax(0,1fr)] items-center gap-x-3 gap-y-2 sm:grid-cols-[5rem_auto_minmax(0,1fr)_auto]"
      >
        {DAYS.map(({ dayOfWeek, label }) => {
          const rule = ruleByDay[dayOfWeek]
          const on = !!rule
          const start = rule ? String(rule.params.start) : DEFAULT_START
          const end = rule ? String(rule.params.end) : DEFAULT_END
          // Drawn from the same ranges as the calendar, so blocked time shows here too.
          const ranges = on ? weekdayRanges(rules, dayOfWeek) : []
          const blockedAllDay = on && ranges.length === 0
          const floating = on && !blockedAllDay ? weekdayFloatingWindows(rules, dayOfWeek) : []

          return (
            <Fragment key={dayOfWeek}>
              <span className={cn("text-sm font-medium", !on && "text-muted-foreground")}>
                {label}
              </span>
              <Toggle
                checked={on}
                onChange={(next) => handleToggle(dayOfWeek, next)}
                label={`${label} on`}
                disabled={isSaving}
              />
              {blockedAllDay ? (
                <span data-testid="working-hours-day-blocked" className="text-xs text-muted-foreground">
                  Blocked all day
                </span>
              ) : (
                <div
                  data-testid={`working-hours-bar-${dayOfWeek}`}
                  className={cn("relative h-2 rounded-full", on ? "bg-foreground/10" : "bg-foreground/5")}
                >
                  {ranges.map((range) => (
                    <span
                      key={range.startMin}
                      aria-hidden="true"
                      data-testid="working-hours-segment"
                      data-start-min={range.startMin}
                      data-end-min={range.endMin}
                      className="absolute inset-y-0 rounded-full bg-primary-400"
                      style={{
                        left: `${barPercent(range.startMin)}%`,
                        width: `${barPercent(range.endMin) - barPercent(range.startMin)}%`,
                      }}
                    />
                  ))}
                  {floating.map(({ rule: block, window: band }) => (
                    <span
                      key={block.id}
                      role="img"
                      aria-label={summarize(block, visit)}
                      title={summarize(block, visit)}
                      data-testid="working-hours-floating"
                      className={cn("absolute -inset-y-1", FLOATING_BAND_CLASS)}
                      style={{
                        left: `${barPercent(band.startMin)}%`,
                        width: `${barPercent(band.endMin) - barPercent(band.startMin)}%`,
                      }}
                    />
                  ))}
                </div>
              )}
              {on ? (
                <div className="col-span-full flex flex-wrap items-center gap-1.5 sm:col-span-1">
                  <Select
                    value={start}
                    onValueChange={(v) => handleTimeChange(dayOfWeek, "start", v)}
                    disabled={isSaving}
                  >
                    <SelectTrigger aria-label={`${label} start`} className={TIME_TRIGGER_CLASS}>
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {TIME_OPTIONS.map((t) => (
                        <SelectItem key={t} value={t}>
                          {formatClockTime(t)}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  <span className="text-xs text-muted-foreground">to</span>
                  <Select
                    value={end}
                    onValueChange={(v) => handleTimeChange(dayOfWeek, "end", v)}
                    disabled={isSaving}
                  >
                    <SelectTrigger aria-label={`${label} end`} className={TIME_TRIGGER_CLASS}>
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {TIME_OPTIONS.map((t) => (
                        <SelectItem key={t} value={t}>
                          {formatClockTime(t)}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
              ) : (
                <span className="col-span-full text-xs text-muted-foreground sm:col-span-1">
                  Not available
                </span>
              )}
            </Fragment>
          )
        })}

        <div
          aria-hidden="true"
          className="col-start-3 flex justify-between text-[10px] text-muted-foreground"
        >
          <span>6 AM</span>
          <span>10 AM</span>
          <span>2 PM</span>
          <span>6 PM</span>
          <span>10 PM</span>
        </div>
      </div>

      {floatingRules.length > 0 && (
        <ul className="space-y-1 text-[13px] text-muted-foreground">
          {floatingRules.map((block) => (
            <li key={block.id} className="flex items-center gap-2">
              <span aria-hidden="true" className={cn("inline-block h-3 w-5 shrink-0", FLOATING_BAND_CLASS)} />
              {summarize(block, visit)}
            </li>
          ))}
        </ul>
      )}

      <p data-testid="working-hours-footer" className="text-[13px] text-muted-foreground">
        {window ? (
          <>
            Calendar shows{" "}
            <span className="font-semibold text-foreground">
              {formatClockTime(window.earliestStart)} – {formatClockTime(window.latestEnd)}
            </span>
            .
          </>
        ) : (
          <>No working hours set yet.</>
        )}
      </p>

      {preferences && (
        <div className="flex flex-wrap items-center gap-3">
          <Label htmlFor="working-hours-timezone">Time zone</Label>
          <TimezoneSelect
            id="working-hours-timezone"
            value={preferences.timezone}
            onChange={(timezone) => updatePreferences.mutate({ timezone })}
            disabled={updatePreferences.isPending}
          />
        </div>
      )}
    </div>
  )
}
