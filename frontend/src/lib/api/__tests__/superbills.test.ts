// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/** The warnings a superbill download carries in its header. */

import { describe, expect, it } from "vitest"

import { superbillWarnings } from "../superbills"

const WARNING = {
  severity: "warning",
  code: "new_patient_seen_before",
  message: "This client was seen in this practice on 10/14/2025. If that visit was in the same specialty, a payer may not pay new-patient code 99203.",
  field: "lines[0].cpt",
}

describe("superbillWarnings", () => {
  it("reads the findings the route sent", () => {
    const headers = new Headers({ "X-Superbill-Warnings": JSON.stringify([WARNING]) })
    expect(superbillWarnings(headers)).toEqual([WARNING])
  })

  it("is empty when the header is absent, unreadable or not a list", () => {
    expect(superbillWarnings(new Headers())).toEqual([])
    expect(superbillWarnings(new Headers({ "X-Superbill-Warnings": "{" }))).toEqual([])
    expect(superbillWarnings(new Headers({ "X-Superbill-Warnings": "{}" }))).toEqual([])
  })
})
