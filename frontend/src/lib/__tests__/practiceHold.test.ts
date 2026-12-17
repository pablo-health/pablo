// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { describe, expect, it } from "vitest"
import { messageParts } from "../practiceHold"

describe("messageParts", () => {
  it("keeps a message with no address whole", () => {
    expect(messageParts("Paused for now.")).toEqual([{ text: "Paused for now." }])
  })

  it("splits out each address, at the start, middle and end", () => {
    expect(messageParts("a@b.co or write to c.d+e@f-g.example.org, then x@y.io")).toEqual([
      { email: "a@b.co" },
      { text: " or write to " },
      { email: "c.d+e@f-g.example.org" },
      { text: ", then " },
      { email: "x@y.io" },
    ])
  })

  it("leaves the full stop after an address out of the link", () => {
    expect(messageParts("Contact help@example.org.")).toEqual([
      { text: "Contact " },
      { email: "help@example.org" },
      { text: "." },
    ])
  })
})
