// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * An owner or admin acting on a colleague's week or time off: every request
 * names the colleague, and the caller's own requests name nobody.
 */

import { beforeEach, describe, expect, it, vi } from "vitest"
import {
  createAvailabilityRule,
  deleteAvailabilityRule,
  listAvailabilityRules,
} from "../availability"
import { getAvailabilityWeek, saveAvailabilityWeek } from "../availabilityWeek"
import { queryKeys } from "../queryKeys"
import type { CreateAvailabilityRuleRequest, SaveWeekRequest } from "@/types/availability"

const client = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  put: vi.fn(),
  patch: vi.fn(),
  del: vi.fn(),
}))
vi.mock("../client", () => client)

const RULE = {} as CreateAvailabilityRuleRequest
const WEEK = {} as SaveWeekRequest

function pathOf(fn: ReturnType<typeof vi.fn>): string {
  return fn.mock.calls.at(-1)![0] as string
}

beforeEach(() => {
  for (const fn of Object.values(client)) fn.mockReset()
})

describe("a colleague's requests carry ?user_id=", () => {
  it.each([
    ["list time off", () => listAvailabilityRules(undefined, "ana b"), client.get, "/api/availability/rules?user_id=ana%20b"],
    ["add time off", () => createAvailabilityRule(RULE, undefined, "ana b"), client.post, "/api/availability/rules?user_id=ana%20b"],
    ["remove time off", () => deleteAvailabilityRule("r1", undefined, "ana b"), client.del, "/api/availability/rules/r1?user_id=ana%20b"],
    ["read the week", () => getAvailabilityWeek("ana b"), client.get, "/api/availability/week?user_id=ana%20b"],
    ["save the week", () => saveAvailabilityWeek(WEEK, "ana b"), client.put, "/api/availability/week?user_id=ana%20b"],
  ])("%s", async (_name, call, fn, path) => {
    await call()
    expect(pathOf(fn)).toBe(path)
  })
})

describe("the caller's own requests name nobody", () => {
  it.each([
    ["list time off", () => listAvailabilityRules(undefined, null), client.get, "/api/availability/rules"],
    ["add time off", () => createAvailabilityRule(RULE), client.post, "/api/availability/rules"],
    ["remove time off", () => deleteAvailabilityRule("r1"), client.del, "/api/availability/rules/r1"],
    ["read the week", () => getAvailabilityWeek(null), client.get, "/api/availability/week"],
    ["save the week", () => saveAvailabilityWeek(WEEK), client.put, "/api/availability/week"],
  ])("%s", async (_name, call, fn, path) => {
    await call()
    expect(pathOf(fn)).toBe(path)
  })
})

describe("a colleague's cache is not the caller's", () => {
  it.each([
    ["week", queryKeys.availability.week],
    ["rules", queryKeys.availability.rules],
  ] as const)("%s", (_name, key) => {
    expect(key("ana")).not.toEqual(key())
    expect(key("ana")).not.toEqual(key("bo"))
    expect(key(null)).toEqual(key())
  })
})
