// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The calendar asks for floating blocks on the days it shows, once the
 * practice has such a rule, and the band's menu writes through the hooks.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest"
import { fireEvent, render, screen } from "@testing-library/react"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { addDays, format, startOfWeek } from "date-fns"
import { EditorialCalendar } from "../EditorialCalendar"
import { ToastProvider } from "@/components/ui/Toast"
import type { AvailabilityRule, FloatingBlock } from "@/types/availability"

const RULES: AvailabilityRule[] = []
const BLOCKS: FloatingBlock[] = []
const askedFor = vi.fn()
const setMutate = vi.fn()
const clearMutate = vi.fn()

vi.mock("@/hooks/useAvailability", () => ({
  useAvailabilityRules: () => ({ data: { data: RULES, total: RULES.length } }),
}))

vi.mock("@/hooks/useFloatingBlocks", () => ({
  useFloatingBlocksForDates: (dates: string[], enabled: boolean) => {
    askedFor(dates, enabled)
    return enabled ? BLOCKS : []
  },
  useSetFloatingBlockException: () => ({ mutate: setMutate, isPending: false }),
  useClearFloatingBlockException: () => ({ mutate: clearMutate, isPending: false }),
}))

vi.mock("@/hooks/useAppointments", () => ({
  useAppointmentList: () => ({ data: { data: [] } }),
  useUpdateAppointment: () => ({ mutate: vi.fn() }),
}))

vi.mock("@/hooks/usePatients", () => ({
  usePatientList: () => ({ data: { data: [] } }),
}))

vi.mock("@/lib/config", () => ({
  useConfig: () => ({ dataMode: "api" }),
}))

const readOnlyMode = { readOnly: false }
vi.mock("@/lib/access/readOnlyMode", () => ({
  useReadOnlyMode: () => readOnlyMode,
}))

function wrap() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const Wrapper = ({ children }: { children: React.ReactNode }) => (
    <QueryClientProvider client={qc}>
      <ToastProvider>{children}</ToastProvider>
    </QueryClientProvider>
  )
  Wrapper.displayName = "TestQueryClientWrapper"
  return Wrapper
}

function defaults() {
  return {
    theme: "light" as const,
    onSelectSlot: vi.fn(),
    onSelectAppointment: vi.fn(),
    onCreateNew: vi.fn(),
  }
}

const LUNCH_RULE: AvailabilityRule = {
  id: "rule-lunch",
  user_id: "u1",
  rule_type: "floating_block",
  enforcement: "hard",
  params: {
    duration_minutes: 60,
    window_start: "11:30",
    window_end: "14:00",
    days_of_week: [0, 1, 2, 3, 4],
    label: "Lunch",
  },
  created_at: null,
  updated_at: null,
}

function weekDates(): string[] {
  const start = startOfWeek(new Date(), { weekStartsOn: 0 })
  return Array.from({ length: 7 }, (_, i) => format(addDays(start, i), "yyyy-MM-dd"))
}

// A Wednesday morning, so the visible week has a day after today. A past
// date's band has no menu (the server refuses the write), so a test that
// opens the menu needs a later day, and a real clock has none on a Saturday.
const NOW = new Date(2026, 9, 21, 9, 0, 0)

/** Tomorrow: in the visible week, not today (so its label is fixed), not past. */
function notToday(): Date {
  const tomorrow = addDays(new Date(), 1)
  tomorrow.setHours(0, 0, 0, 0)
  return tomorrow
}

function lunchOn(day: Date): FloatingBlock {
  const start = new Date(day)
  start.setHours(12, 15, 0, 0)
  const end = new Date(day)
  end.setHours(13, 15, 0, 0)
  return {
    rule_id: "rule-lunch",
    label: "Lunch",
    date: format(day, "yyyy-MM-dd"),
    state: "floating",
    duration_minutes: 60,
    window_start: "11:30",
    window_end: "14:00",
    start: start.toISOString(),
    end: end.toISOString(),
  }
}

afterEach(() => {
  vi.useRealTimers()
})

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] })
  vi.setSystemTime(NOW)
  RULES.length = 0
  BLOCKS.length = 0
  askedFor.mockReset()
  setMutate.mockReset()
  clearMutate.mockReset()
  readOnlyMode.readOnly = false
})

describe("EditorialCalendar floating blocks", () => {
  it("asks for nothing while the practice has no floating block", () => {
    render(<EditorialCalendar {...defaults()} />, { wrapper: wrap() })
    expect(askedFor).toHaveBeenLastCalledWith(weekDates(), false)
  })

  it("asks for each day of the week and draws the band", () => {
    RULES.push(LUNCH_RULE)
    BLOCKS.push(lunchOn(notToday()))
    render(<EditorialCalendar {...defaults()} />, { wrapper: wrap() })
    expect(askedFor).toHaveBeenLastCalledWith(weekDates(), true)
    expect(screen.getByTestId("floating-block")).toHaveTextContent("Lunch")
  })

  it("skips that date through the exception write", () => {
    RULES.push(LUNCH_RULE)
    const day = notToday()
    BLOCKS.push(lunchOn(day))
    render(<EditorialCalendar {...defaults()} />, { wrapper: wrap() })
    fireEvent.click(screen.getByTestId("floating-block"))
    fireEvent.click(screen.getByRole("button", { name: "Skip this day" }))
    expect(setMutate).toHaveBeenCalledWith(
      { ruleId: "rule-lunch", date: format(day, "yyyy-MM-dd"), exception: { skip: true } },
      expect.anything(),
    )
  })

  it("asks for the one day in day view", () => {
    RULES.push(LUNCH_RULE)
    render(<EditorialCalendar {...defaults()} />, { wrapper: wrap() })
    fireEvent.click(screen.getByRole("tab", { name: /day/i }))
    expect(askedFor).toHaveBeenLastCalledWith([format(new Date(), "yyyy-MM-dd")], true)
  })

  it("asks for nothing in month view", () => {
    RULES.push(LUNCH_RULE)
    render(<EditorialCalendar {...defaults()} />, { wrapper: wrap() })
    fireEvent.click(screen.getByRole("tab", { name: /month/i }))
    expect(askedFor).toHaveBeenLastCalledWith([], true)
  })
})

describe("EditorialCalendar floating blocks in read-only mode", () => {
  function skip() {
    fireEvent.click(screen.getByRole("button", { name: "Skip this day" }))
  }

  function moveToOne() {
    fireEvent.change(screen.getByLabelText("Move to"), { target: { value: "13:00" } })
    fireEvent.click(screen.getByRole("button", { name: "Move" }))
  }

  function putBack() {
    fireEvent.click(screen.getByRole("button", { name: "Put back" }))
  }

  const GESTURES = [
    ["skip", skip],
    ["move", moveToOne],
    ["put back", putBack],
  ] as const

  function openPinnedLunch() {
    RULES.push(LUNCH_RULE)
    BLOCKS.push({ ...lunchOn(notToday()), state: "pinned" })
    render(<EditorialCalendar {...defaults()} />, { wrapper: wrap() })
    fireEvent.click(screen.getByTestId("floating-block"))
  }

  it.each(GESTURES)("sends no write for %s", (_name, gesture) => {
    readOnlyMode.readOnly = true
    openPinnedLunch()

    gesture()

    expect(setMutate).not.toHaveBeenCalled()
    expect(clearMutate).not.toHaveBeenCalled()
  })

  it.each(GESTURES)("still sends one write for %s when writable", (_name, gesture) => {
    openPinnedLunch()

    gesture()

    expect(setMutate.mock.calls.length + clearMutate.mock.calls.length).toBe(1)
  })
})
