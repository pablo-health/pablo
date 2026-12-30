// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The painted week as plain data: paint, erase and merge blocks of hours.
 *
 * Blocks keep their exact minutes; only what a paint covers is changed, so a
 * 9:15 start elsewhere on the day survives. Every operation takes the week a
 * block belongs to (Week A, Week B or every week) and leaves the others alone.
 */

import type { PracticeLocation, WeekBlock } from "@/types/availability"
import { minutesOf } from "@/lib/workingHours"

export const SLOT_MINUTES = 30
export const AXIS_START_MINUTES = 6 * 60
export const AXIS_END_MINUTES = 22 * 60

export type WeekTag = "a" | "b" | null

/** What a drag paints with: a place, or nothing (Erase). */
export type Brush =
  | { kind: "office"; locationId: string | null }
  | { kind: "video" }
  | { kind: "erase" }

/** "HH:MM" for minutes since midnight. */
export function clockOf(minutes: number): string {
  return `${String(Math.floor(minutes / 60)).padStart(2, "0")}:${String(minutes % 60).padStart(2, "0")}`
}

function tagOf(block: WeekBlock): WeekTag {
  return block.week ?? null
}

/** Two blocks that may be joined into one when they touch. */
function samePlace(a: WeekBlock, b: WeekBlock): boolean {
  return (
    a.day_of_week === b.day_of_week &&
    a.place === b.place &&
    (a.location_id ?? null) === (b.location_id ?? null) &&
    (a.video_from_office ?? null) === (b.video_from_office ?? null) &&
    tagOf(a) === tagOf(b) &&
    (a.enforcement ?? "hard") === (b.enforcement ?? "hard")
  )
}

function byDayThenStart(a: WeekBlock, b: WeekBlock): number {
  return a.day_of_week - b.day_of_week || minutesOf(a.start) - minutesOf(b.start)
}

/** Join touching or overlapping blocks of the same place; the result is sorted. */
export function mergeBlocks(blocks: WeekBlock[]): WeekBlock[] {
  const merged: WeekBlock[] = []
  for (const block of [...blocks].sort(byDayThenStart)) {
    const into = merged.find(
      (m) => samePlace(m, block) && minutesOf(block.start) <= minutesOf(m.end) && minutesOf(block.end) >= minutesOf(m.start),
    )
    if (!into) {
      merged.push({ ...block })
      continue
    }
    if (minutesOf(block.end) > minutesOf(into.end)) into.end = block.end
  }
  return merged.sort(byDayThenStart)
}

/** The block with [start, end) cut out of it: zero, one or two pieces. */
function cut(block: WeekBlock, start: number, end: number): WeekBlock[] {
  const from = minutesOf(block.start)
  const to = minutesOf(block.end)
  if (end <= from || start >= to) return [block]
  const pieces: WeekBlock[] = []
  if (start > from) pieces.push({ ...block, end: clockOf(start) })
  if (end < to) pieces.push({ ...block, start: clockOf(end) })
  return pieces
}

/**
 * Paint [start, end) minutes on the given days of one week. What was there is
 * replaced; an office block takes `videoFromOffice`.
 */
export function paint(
  blocks: WeekBlock[],
  days: number[],
  start: number,
  end: number,
  brush: Brush,
  week: WeekTag,
  videoFromOffice: boolean,
): WeekBlock[] {
  if (end <= start) return blocks
  const kept = blocks.flatMap((block) =>
    days.includes(block.day_of_week) && tagOf(block) === week ? cut(block, start, end) : [block],
  )
  if (brush.kind === "erase") return mergeBlocks(kept)
  const added: WeekBlock[] = days.map((day) => ({
    day_of_week: day,
    start: clockOf(start),
    end: clockOf(end),
    place: brush.kind,
    ...(brush.kind === "office"
      ? { location_id: brush.locationId, video_from_office: videoFromOffice }
      : {}),
    ...(week ? { week } : {}),
    enforcement: "hard",
  }))
  return mergeBlocks([...kept, ...added])
}

/** The blocks of one week on one day, in order. */
export function dayBlocks(blocks: WeekBlock[], day: number, week: WeekTag): WeekBlock[] {
  return blocks.filter((b) => b.day_of_week === day && tagOf(b) === week).sort(byDayThenStart)
}

/** Replace one day of one week with the given blocks (the day editor's write). */
export function setDay(blocks: WeekBlock[], day: number, week: WeekTag, next: WeekBlock[]): WeekBlock[] {
  const others = blocks.filter((b) => !(b.day_of_week === day && tagOf(b) === week))
  return [...others, ...next]
}

/** "Yes" when every office block also takes video; a stored blank reads as yes. */
export function officeVideo(blocks: WeekBlock[]): boolean {
  return blocks.filter((b) => b.place === "office").every((b) => b.video_from_office !== false)
}

/** Sets the answer on the office blocks of one week; the other week's blocks keep theirs. */
export function setOfficeVideo(blocks: WeekBlock[], week: WeekTag, on: boolean): WeekBlock[] {
  return mergeBlocks(
    blocks.map((b) => (b.place === "office" && tagOf(b) === week ? { ...b, video_from_office: on } : b)),
  )
}

/** Turning the two-week pattern on: every-week hours become the same hours in Week A and Week B. */
export function toTwoWeeks(blocks: WeekBlock[]): WeekBlock[] {
  return blocks.flatMap((b) => (tagOf(b) ? [b] : [{ ...b, week: "a" as const }, { ...b, week: "b" as const }]))
}

/** Turning it off: Week A's hours become every week's, and Week B's go. */
export function toEveryWeek(blocks: WeekBlock[]): WeekBlock[] {
  return blocks.filter((b) => tagOf(b) !== "b").map((b) => ({ ...b, week: null }))
}

function canonical(blocks: WeekBlock[]): string {
  return JSON.stringify(
    mergeBlocks(blocks).map((b) => [
      b.day_of_week,
      b.start,
      b.end,
      b.place,
      b.location_id ?? null,
      b.place === "office" ? b.video_from_office !== false : null,
      tagOf(b),
      b.enforcement ?? "hard",
    ]),
  )
}

/** True when saving `draft` would change what `saved` holds. */
export function isDirty(saved: WeekBlock[], draft: WeekBlock[]): boolean {
  return canonical(saved) !== canonical(draft)
}

const CLOCK = /^\d{2}:\d{2}$/

/** Both times are filled in and the end is after the start. */
export function isWhole(block: WeekBlock): boolean {
  return CLOCK.test(block.start) && CLOCK.test(block.end) && minutesOf(block.end) > minutesOf(block.start)
}

/** The grid's time axis: 6 AM to 10 PM, stretched to whole hours to hold any block outside it. */
export function axisOf(blocks: WeekBlock[]): { start: number; end: number } {
  let start = AXIS_START_MINUTES
  let end = AXIS_END_MINUTES
  for (const block of blocks.filter(isWhole)) {
    start = Math.min(start, Math.floor(minutesOf(block.start) / 60) * 60)
    end = Math.max(end, Math.ceil(minutesOf(block.end) / 60) * 60)
  }
  return { start, end }
}

/** What is wrong with the first block that is not whole, or null when every block is. */
export function brokenBlock(blocks: WeekBlock[]): { day: number; problem: "missing" | "backwards" } | null {
  const broken = blocks.find((b) => !isWhole(b))
  if (!broken) return null
  const missing = !CLOCK.test(broken.start) || !CLOCK.test(broken.end)
  return { day: broken.day_of_week, problem: missing ? "missing" : "backwards" }
}

/** Office colours by position; Video has its own, outside that list. */
export const OFFICE_COLORS = [
  "#0d9488",
  "#2563eb",
  "#7c3aed",
  "#db2777",
  "#dc2626",
  "#d97706",
  "#16a34a",
  "#475569",
] as const
/** Plum: far from every office colour (and the backend's OfficeColor list), so Video never reads as an office. */
export const VIDEO_COLOR = "#701a75"

export function officeColor(office: PracticeLocation | undefined, index: number): string {
  return office?.color ?? OFFICE_COLORS[index % OFFICE_COLORS.length]
}

export interface PlaceLook {
  label: string
  color: string
  /** Set for an archived office: what the block now means, shown on the day's line. */
  closedNote: string | null
}

/**
 * How a block's place reads on the week. An office block with no office id is
 * the first office; with one office open, every office block reads "In office".
 */
export function placeLook(block: WeekBlock, offices: PracticeLocation[], chooseOffice: boolean): PlaceLook {
  if (block.place === "video") return { label: "Video", color: VIDEO_COLOR, closedNote: null }
  const index = block.location_id ? offices.findIndex((o) => o.id === block.location_id) : 0
  const office = index >= 0 ? offices[index] : undefined
  const color = officeColor(office, Math.max(index, 0))
  if (office?.archived_at) {
    return {
      label: `${office.name} (closed)`,
      color,
      closedNote:
        block.video_from_office === false
          ? "Office closed: not offered"
          : "Office closed: video only",
    }
  }
  return { label: chooseOffice && office ? office.name : "In office", color, closedNote: null }
}
