// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { describe, expect, it } from "vitest"
import { render, screen } from "@testing-library/react"
import { Textarea } from "../textarea"

describe("Textarea", () => {
  // iOS Safari zooms the page when a field under 16px takes focus.
  it("is 16px on phones and 14px from md up, like Input", () => {
    render(<Textarea aria-label="Answer" className="min-h-[7rem]" />)
    const box = screen.getByRole("textbox", { name: "Answer" })

    expect(box).toHaveClass("text-base", "md:text-sm", "min-h-[7rem]")
    expect(box).not.toHaveClass("text-sm")
  })

  // twMerge keeps md:text-sm beside a bare text-xs, so a caller sets both breakpoints.
  it("takes a caller's size only when the caller also sets it from md up", () => {
    render(
      <>
        <Textarea aria-label="Bare" className="text-xs" />
        <Textarea aria-label="Both" className="text-xs md:text-xs" />
      </>
    )

    expect(screen.getByRole("textbox", { name: "Bare" })).toHaveClass("text-xs", "md:text-sm")
    const both = screen.getByRole("textbox", { name: "Both" })
    expect(both).toHaveClass("text-xs", "md:text-xs")
    expect(both).not.toHaveClass("text-base")
    expect(both).not.toHaveClass("md:text-sm")
  })
})
