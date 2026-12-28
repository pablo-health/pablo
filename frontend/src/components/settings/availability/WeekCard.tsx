// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { useState } from "react"
import type { AvailabilityRule, WeekBand, WeekBlock, WeekRepeats as Repeats } from "@/types/availability"
import { Button } from "@/components/ui/button"
import { Label } from "@/components/ui/label"
import { Skeleton } from "@/components/ui/skeleton"
import { ApiError } from "@/lib/api/client"
import { todayCivilDate } from "@/lib/dates"
import { mondayOf, type WeekLetter } from "@/lib/weekLetter"
import { minutesOf } from "@/lib/workingHours"
import { usePracticeLocations, useAvailabilityWeek, useSaveAvailabilityWeek } from "@/hooks/useAvailabilityWeek"
import { usePreferences, useUpdatePreferences } from "@/hooks/usePreferences"
import { useSessionWords } from "@/hooks/usePeopleTerm"
import { summarize } from "../availabilitySummary"
import { TimezoneSelect } from "../TimezoneSelect"
import { SegmentedControl } from "../ui"
import { DayHoursEditor } from "./DayHoursEditor"
import { DAY_NAMES, PaintedWeek } from "./PaintedWeek"
import { PlacePalette, brushOptions } from "./PlacePalette"
import { WeekRepeats } from "./WeekRepeats"
import {
  axisOf,
  clockOf,
  brokenBlock,
  isDirty,
  officeVideo,
  paint,
  setDay,
  setOfficeVideo,
  toEveryWeek,
  toTwoWeeks,
} from "./paintedWeekModel"

const WEEKDAYS = [0, 1, 2, 3, 4]

function bandRule(band: WeekBand): AvailabilityRule {
  return {
    id: band.rule_id,
    user_id: "",
    rule_type: "floating_block",
    enforcement: "hard",
    params: {
      label: band.label,
      duration_minutes: band.duration_minutes,
      window_start: band.window_start,
      window_end: band.window_end,
      days_of_week: band.days_of_week,
    },
    created_at: null,
    updated_at: null,
  }
}

interface Draft {
  repeats: Repeats
  weekAStart: string | null
  blocks: WeekBlock[]
}

/**
 * A clinician's week (a colleague's when `userId` is set): paint hours with a
 * place, then save the whole week at once. Nothing reaches the calendar or a
 * client until "Save week".
 */
export function WeekCard({ userId = null }: { userId?: string | null }) {
  const visit = useSessionWords()
  const officeVideoQuestion = `Take video ${visit.many} during office hours?`
  const { data: week, isLoading, error } = useAvailabilityWeek(userId)
  const { data: officeList } = usePracticeLocations()
  const save = useSaveAvailabilityWeek(userId)
  const { data: preferences } = usePreferences()
  const updatePreferences = useUpdatePreferences()

  const [draft, setDraft] = useState<Draft | null>(null)
  const [tab, setTab] = useState<WeekLetter>("a")
  const [brushKey, setBrushKey] = useState<string | null>(null)
  const [message, setMessage] = useState<{ text: string; error: boolean } | null>(null)

  if (isLoading) return <Skeleton className="h-64 w-full" />
  if (error || !week) {
    return (
      <p role="alert" className="text-sm text-red-600">
        {userId ? "This week" : "Your week"} didn&apos;t load. Refresh the page to try again.
      </p>
    )
  }

  const saved: Draft = { repeats: week.repeats, weekAStart: week.week_a_start, blocks: week.blocks }
  const { repeats, weekAStart, blocks } = draft ?? saved
  const offices = officeList?.data ?? []
  const chooseOffice = officeList?.choose_office ?? false
  const options = brushOptions(offices, chooseOffice)
  const brush = (options.find((o) => o.key === brushKey) ?? options[0]).brush
  // Hours added by the day editor while Erase is chosen go in the first place.
  const placeBrush = brush.kind === "erase" ? options[0].brush : brush
  const shown = repeats === "two_weeks" ? tab : null
  const visible = blocks.filter((b) => (b.week ?? null) === shown)
  const dirty =
    draft !== null &&
    (repeats !== saved.repeats || weekAStart !== saved.weekAStart || isDirty(saved.blocks, blocks))
  const hasOffice = visible.some((b) => b.place === "office")
  const videoFromOffice = officeVideo(visible)
  const editable = week.can_edit

  function change(next: WeekBlock[]) {
    setDraft({ repeats, weekAStart, blocks: next })
    setMessage(null)
  }

  function changeRepeats(next: Repeats) {
    if (next === repeats) return
    if (next === "two_weeks") {
      setDraft({ repeats: next, weekAStart: weekAStart ?? mondayOf(todayCivilDate()), blocks: toTwoWeeks(blocks) })
      setTab("a")
    } else {
      if (!window.confirm("Keep Week A and remove Week B?")) return
      setDraft({ repeats: next, weekAStart: null, blocks: toEveryWeek(blocks) })
    }
    setMessage(null)
  }

  function newBlock(day: number): WeekBlock {
    const mine = visible.filter((b) => b.day_of_week === day)
    const start = mine.length ? Math.max(...mine.map((b) => minutesOf(b.end))) : 9 * 60
    const end = mine.length ? Math.min(start + 60, 23 * 60 + 59) : 17 * 60
    return {
      day_of_week: day,
      start: clockOf(Math.min(start, 23 * 60)),
      end: clockOf(end),
      place: placeBrush.kind === "video" ? "video" : "office",
      ...(placeBrush.kind === "office"
        ? { location_id: placeBrush.locationId, video_from_office: videoFromOffice }
        : {}),
      ...(shown ? { week: shown } : {}),
      enforcement: "hard",
    }
  }

  function handleSave() {
    if (repeats === "two_weeks" && !weekAStart) {
      setMessage({ text: "Week A starts: pick a date.", error: true })
      return
    }
    const broken = brokenBlock(blocks)
    if (broken) {
      const problem = broken.problem === "missing" ? "enter a start and an end time." : "the end time has to be after the start."
      setMessage({ text: `${DAY_NAMES[broken.day]}: ${problem}`, error: true })
      return
    }
    save.mutate(
      { repeats, week_a_start: weekAStart, blocks },
      {
        onSuccess: () => {
          setDraft(null)
          setMessage({ text: "Saved.", error: false })
        },
        onError: (err) =>
          setMessage({
            text: err instanceof ApiError || err instanceof Error ? err.message : "That didn't save. Try again.",
            error: true,
          }),
      },
    )
  }

  return (
    <div className="space-y-4">
      <WeekRepeats
        repeats={repeats}
        weekAStart={weekAStart}
        shown={tab}
        editable={editable}
        onRepeats={changeRepeats}
        onWeekAStart={(date) => {
          setDraft({ repeats, weekAStart: date, blocks })
          setMessage(null)
        }}
        onShow={setTab}
      />

      {editable && (
        <PlacePalette options={options} selected={brushKey ?? options[0].key} onSelect={setBrushKey} />
      )}

      {visible.length === 0 && (
        <div className="flex flex-wrap items-center gap-3 text-sm text-muted-foreground">
          <span>No hours yet.</span>
          {editable && (
            <Button
              size="sm"
              variant="outline"
              onClick={() => change(paint(blocks, WEEKDAYS, 9 * 60, 17 * 60, options[0].brush, shown, videoFromOffice))}
            >
              Set Monday to Friday, 9 to 5
            </Button>
          )}
        </div>
      )}

      <PaintedWeek
        blocks={visible}
        bands={week.bands}
        bandTitle={(band) => summarize(bandRule(band), visit)}
        axis={axisOf(visible)}
        offices={offices}
        chooseOffice={chooseOffice}
        editable={editable}
        onPaint={(days, start, end) => change(paint(blocks, days, start, end, brush, shown, videoFromOffice))}
      />

      {hasOffice && editable && (
        <div className="flex flex-wrap items-center gap-3">
          <span className="text-sm">{officeVideoQuestion}</span>
          <SegmentedControl
            label={officeVideoQuestion}
            value={videoFromOffice ? "yes" : "no"}
            options={[
              { value: "yes", label: "Yes" },
              { value: "no", label: "No" },
            ]}
            onChange={(value) => change(setOfficeVideo(blocks, shown, value === "yes"))}
          />
        </div>
      )}

      <DayHoursEditor
        blocks={visible}
        offices={offices}
        chooseOffice={chooseOffice}
        editable={editable}
        newBlock={newBlock}
        onChangeDay={(day, next) => change(setDay(blocks, day, shown, next))}
      />

      {editable && (dirty || message) && (
        <div className="flex flex-wrap items-center gap-3" aria-live="polite">
          {dirty && <span className="text-sm">You have changes that aren&apos;t saved.</span>}
          {message && (
            <span role={message.error ? "alert" : undefined} className={message.error ? "text-sm text-red-600" : "text-sm text-muted-foreground"}>
              {message.text}
            </span>
          )}
          {dirty && (
            <>
              <Button size="sm" onClick={handleSave}>
                {save.isPending ? "Saving..." : "Save week"}
              </Button>
              <Button
                size="sm"
                variant="outline"
                onClick={() => {
                  setDraft(null)
                  setMessage(null)
                }}
              >
                Discard
              </Button>
            </>
          )}
        </div>
      )}

      {userId ? (
        <p className="text-sm text-muted-foreground">{`Times are in ${week.timezone.replace(/_/g, " ")}.`}</p>
      ) : preferences && (
        <div className="flex flex-wrap items-center gap-3">
          <Label htmlFor="week-timezone">Time zone</Label>
          <TimezoneSelect
            id="week-timezone"
            value={preferences.timezone}
            onChange={(timezone) => updatePreferences.mutate({ timezone })}
            disabled={updatePreferences.isPending}
          />
        </div>
      )}
    </div>
  )
}
