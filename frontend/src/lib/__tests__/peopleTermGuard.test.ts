// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Fails on a hard-coded "client(s)" or "patient(s)" a clinician would read.
 *
 * Therapists say clients and prescribers say patients, so the word comes from
 * `usePeopleTerm()` (see `src/lib/peopleTerm.ts`) rather than the source. The
 * scan (`termGuard.ts`) reads only copy, which is why "patient" can stay in
 * the code.
 *
 * When a string genuinely must keep the word (a billing code's official
 * descriptor, a field name stored on a clinical note), put
 * `people-term-ok: <reason>` in a comment on that line or the line above.
 */

import path from "node:path"
import { describe, expect, it } from "vitest"
import { findHardCodedWords, findInTree } from "./termGuard"

const ROOT = path.resolve(__dirname, "../../..")
const SCANNED = ["src", "app"]
const PEOPLE = { word: /\b(patients?|clients?)\b/i, path: /\/patients?\b/, allow: "people-term-ok" }

/** Pages a client reads. They speak to the client as "you" and are not clinician copy. */
const CLIENT_FACING = [
  "app/portal/",
  "app/book/",
  "src/components/portal/",
  "src/components/portal-shell/",
  "src/components/booking/",
  "src/lib/portal-shell/",
  "src/lib/portal-host/",
  "src/lib/booking/",
]

/** Demo fixtures: transcripts and notes, not interface copy. */
const NOT_INTERFACE = ["src/lib/mockData.ts"]

const SKIPPED = [...CLIENT_FACING, ...NOT_INTERFACE]

export function findHardCodedPeopleWords(file: string, source: string): string[] {
  return findHardCodedWords(file, source, PEOPLE)
}

describe("people term guard", () => {
  it("finds no hard-coded client/patient wording outside usePeopleTerm()", () => {
    const hits = findInTree(ROOT, SCANNED, SKIPPED, PEOPLE)
    expect(hits, "Use usePeopleTerm() for these (see src/lib/peopleTerm.ts):").toEqual([])
  })

  it("flags visible wording and leaves code alone", () => {
    const source = [
      'import { Patient } from "@/types/patients"',
      'const url = `/patients/${id}`',
      'if (kind === "patient") {}',
      "const label = <p>Add a client</p>",
      'const title = "Patients"',
      '// people-term-ok: official code descriptor',
      'const code = "Family session — patient present"',
    ].join("\n")
    expect(findHardCodedPeopleWords("x.tsx", source)).toEqual([
      "x.tsx:4: Add a client",
      "x.tsx:5: Patients",
    ])
  })
})
