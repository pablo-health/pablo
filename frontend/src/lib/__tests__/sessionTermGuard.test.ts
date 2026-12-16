// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Fails on a hard-coded "session(s)" a clinician or client would read.
 *
 * A practice that says clients has sessions; one that says patients has
 * appointments. So the word comes from `useSessionWords()` or a `{session}`
 * placeholder (see `src/lib/peopleTerm.ts`), not the source. The scan
 * (`termGuard.ts`) reads only copy, so "session" stays in code and URLs.
 *
 * A string that means something else (a sign-in session, a billing code's
 * descriptor) keeps the word with `session-term-ok: <reason>` in a comment on
 * that line or the line above.
 */

import path from "node:path"
import { describe, expect, it } from "vitest"
import { findHardCodedWords, findInTree } from "./termGuard"

const ROOT = path.resolve(__dirname, "../../..")
const SESSION = { word: /\bsessions?\b/i, path: /\/sessions?\b/, allow: "session-term-ok" }

/** Demo fixtures: transcripts and notes, not interface copy. */
const NOT_INTERFACE = ["src/lib/mockData.ts"]

describe("session term guard", () => {
  it("finds no hard-coded session wording outside useSessionWords()", () => {
    const hits = findInTree(ROOT, ["src", "app"], NOT_INTERFACE, SESSION)
    expect(hits, "Use useSessionWords() for these (see src/lib/peopleTerm.ts):").toEqual([])
  })

  it("flags visible wording and leaves code alone", () => {
    const source = [
      'import { Session } from "@/types/sessions"',
      'const url = `/dashboard/sessions/${id}`',
      'if (kind === "session") {}',
      "const label = <p>Start session</p>",
      'const title = "Sessions"',
      "// session-term-ok: the sign-in session",
      'const expired = "Your session expired."',
      'const help = "Book {aSession} or see your {sessions}"',
    ].join("\n")
    expect(findHardCodedWords("x.tsx", source, SESSION)).toEqual(["x.tsx:4: Start session", "x.tsx:5: Sessions"])
  })
})
