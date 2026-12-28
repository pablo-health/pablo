// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { describe, it, expect } from "vitest"
import type { PracticeLocation, WeekBlock } from "@/types/availability"
import {
  OFFICE_COLORS,
  VIDEO_COLOR,
  axisOf,
  isDirty,
  mergeBlocks,
  officeVideo,
  paint,
  placeLook,
  setOfficeVideo,
  toEveryWeek,
  toTwoWeeks,
  type Brush,
} from "../paintedWeekModel"

const W: Brush = { kind: "office", locationId: "office-w" }
const M: Brush = { kind: "office", locationId: "office-m" }
const ERASE: Brush = { kind: "erase" }
const h = (hours: number) => hours * 60

function office(id: string, start: string, end: string, day = 0): WeekBlock {
  return { day_of_week: day, start, end, place: "office", location_id: id, video_from_office: true, enforcement: "hard" }
}

const spans = (blocks: WeekBlock[]) => blocks.map((b) => `${b.day_of_week} ${b.start}-${b.end} ${b.location_id ?? b.place}`)

describe("paint", () => {
  it("paints cells with a place as one block a day", () => {
    const out = paint([], [0, 2], h(9), h(12), W, null, true)
    expect(spans(out)).toEqual(["0 09:00-12:00 office-w", "2 09:00-12:00 office-w"])
    expect(out[0]).toMatchObject({ place: "office", video_from_office: true, enforcement: "hard" })
    expect(out[0].week).toBeUndefined()
  })

  it("splits another place where it is painted over", () => {
    const out = paint([office("office-w", "09:00", "17:00")], [0], h(12), h(13), M, null, true)
    expect(spans(out)).toEqual(["0 09:00-12:00 office-w", "0 12:00-13:00 office-m", "0 13:00-17:00 office-w"])
  })

  it("leaves a gap where Erase goes", () => {
    const out = paint([office("office-w", "09:00", "17:00")], [0], h(12), h(13), ERASE, null, true)
    expect(spans(out)).toEqual(["0 09:00-12:00 office-w", "0 13:00-17:00 office-w"])
  })

  it("joins cells of the same place that touch", () => {
    const morning = paint([], [0], h(9), h(12), W, null, true)
    const out = paint(morning, [0], h(12), h(13), W, null, true)
    expect(spans(out)).toEqual(["0 09:00-13:00 office-w"])
  })

  it("keeps a block's exact minutes when the day is painted elsewhere", () => {
    const odd = office("office-w", "09:15", "11:45")
    const out = paint([odd], [0], h(14), h(16), M, null, true)
    expect(out).toContainEqual(odd)
  })

  it("touches only the week being painted", () => {
    const weekB = { ...office("office-w", "09:00", "17:00"), week: "b" as const }
    const out = paint([weekB], [0], h(9), h(17), ERASE, "a", true)
    expect(out).toEqual([weekB])
    expect(paint([], [0], h(9), h(10), W, "a", true)[0].week).toBe("a")
  })

  it("does nothing for an empty stroke", () => {
    const week = [office("office-w", "09:00", "10:00")]
    expect(paint(week, [0], h(10), h(10), M, null, true)).toBe(week)
  })
})

describe("isDirty", () => {
  it("is false after a round trip", () => {
    const loaded = [office("office-w", "09:00", "12:00"), office("office-m", "13:00", "17:00")]
    const painted = paint(paint(loaded, [0], h(12), h(13), W, null, true), [0], h(12), h(13), ERASE, null, true)
    expect(isDirty(loaded, painted)).toBe(false)
  })

  it("reads a blank video answer as yes, as the server does", () => {
    const blank = { ...office("office-w", "09:00", "12:00"), video_from_office: null }
    expect(isDirty([blank], [office("office-w", "09:00", "12:00")])).toBe(false)
    expect(isDirty([blank], [{ ...blank, video_from_office: false }])).toBe(true)
  })

  it("is true for a changed minute or place", () => {
    const loaded = [office("office-w", "09:00", "12:00")]
    expect(isDirty(loaded, [office("office-w", "09:00", "12:30")])).toBe(true)
    expect(isDirty(loaded, [office("office-m", "09:00", "12:00")])).toBe(true)
  })
})

describe("mergeBlocks", () => {
  it("keeps different enforcement apart", () => {
    const soft = { ...office("office-w", "12:00", "13:00"), enforcement: "soft" as const }
    expect(mergeBlocks([office("office-w", "09:00", "12:00"), soft])).toHaveLength(2)
  })
})

describe("office video", () => {
  it("reads yes only when every office block takes video, and sets them all", () => {
    const week = [office("office-w", "09:00", "12:00"), { ...office("office-m", "13:00", "17:00"), video_from_office: false }]
    expect(officeVideo(week)).toBe(false)
    const on = setOfficeVideo(week, null, true)
    expect(officeVideo(on)).toBe(true)
    expect(on.every((b) => b.video_from_office === true)).toBe(true)
  })
})

describe("axisOf", () => {
  it("runs 6 AM to 10 PM and stretches to whole hours around a block outside it", () => {
    expect(axisOf([])).toEqual({ start: h(6), end: h(22) })
    expect(axisOf([office("office-w", "05:15", "22:30")])).toEqual({ start: h(5), end: h(23) })
  })
})

describe("placeLook", () => {
  const offices: PracticeLocation[] = [
    { id: "office-w", name: "Westside", position: 1, archived_at: null },
    { id: "office-m", name: "Midtown", position: 2, archived_at: "2026-12-01T00:00:00Z", color: "#db2777" },
  ]

  it("names the office, or In office with one open", () => {
    expect(placeLook(office("office-w", "09:00", "10:00"), offices, true).label).toBe("Westside")
    expect(placeLook(office("office-w", "09:00", "10:00"), offices, false).label).toBe("In office")
    expect(placeLook({ ...office("x", "09:00", "10:00"), location_id: null }, offices, true).label).toBe("Westside")
  })

  it("marks a closed office and says what its hours now mean", () => {
    const look = placeLook(office("office-m", "09:00", "10:00"), offices, true)
    expect(look).toEqual({
      label: "Midtown (closed)",
      color: "#db2777",
      closedNote: "Office closed: video only",
    })
    const noVideo = placeLook({ ...office("office-m", "09:00", "10:00"), video_from_office: false }, offices, true)
    expect(noVideo.closedNote).toBe("Office closed: not offered")
  })
})

/** CIE76 distance in Lab: about 2 is a just-noticeable difference. */
function labDistance(a: string, b: string): number {
  const lab = (hex: string) => {
    const [r, g, bl] = [1, 3, 5].map((i) => {
      const c = parseInt(hex.slice(i, i + 2), 16) / 255
      return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
    })
    const f = (t: number) => (t > 0.008856 ? Math.cbrt(t) : 7.787 * t + 16 / 116)
    const x = f((0.4124 * r + 0.3576 * g + 0.1805 * bl) / 0.95047)
    const y = f(0.2126 * r + 0.7152 * g + 0.0722 * bl)
    const z = f((0.0193 * r + 0.1192 * g + 0.9505 * bl) / 1.08883)
    return [116 * y - 16, 500 * (x - y), 200 * (y - z)]
  }
  const [p, q] = [lab(a), lab(b)]
  return Math.hypot(p[0] - q[0], p[1] - q[1], p[2] - q[2])
}

describe("VIDEO_COLOR", () => {
  // The old cyan sat 28 from the first office's teal and read as the same colour.
  it.each(OFFICE_COLORS)("is far from office colour %s", (office) => {
    expect(labDistance(VIDEO_COLOR, office)).toBeGreaterThanOrEqual(40)
  })
})

describe("the two-week pattern", () => {
  const every = office("office-w", "09:00", "12:00")

  it("turning it on copies every week's hours into Week A and Week B", () => {
    expect(toTwoWeeks([every])).toEqual([
      { ...every, week: "a" },
      { ...every, week: "b" },
    ])
  })

  it("turning it off keeps Week A as every week and drops Week B", () => {
    const weekB = { ...office("office-m", "13:00", "17:00", 1), week: "b" as const }
    const out = toEveryWeek([{ ...every, week: "a" }, weekB])
    expect(out).toEqual([{ ...every, week: null }])
    expect(isDirty([every], out)).toBe(false)
  })

  it("leaves Week B alone when Week A is painted", () => {
    const weeks = toTwoWeeks([every])
    const out = paint(weeks, [0], h(13), h(15), M, "a", true)
    expect(out.filter((b) => b.week === "b")).toEqual([{ ...every, week: "b" }])
    expect(spans(out.filter((b) => b.week === "a"))).toEqual(["0 09:00-12:00 office-w", "0 13:00-15:00 office-m"])
  })
})
