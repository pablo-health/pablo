// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { describe, it, expect } from "vitest"
import { act, render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"

import { BookingWindowAmount, NOTICE_UNITS } from "../BookingWindowAmount"

const number = () => screen.getByRole("spinbutton", { name: "Notice: number" })

async function typeNumber(user: ReturnType<typeof userEvent.setup>, text: string) {
  await user.clear(number())
  await user.type(number(), `${text}{Enter}`)
}

describe("BookingWindowAmount while its saves are out", () => {
  it("shows what the server has once a save that was out a long time lands after a later one was dropped", async () => {
    const answers: Array<(ok: boolean) => void> = []
    const onChange = () => new Promise<boolean>((resolve) => answers.push(resolve))
    const user = userEvent.setup({ delay: null })
    const view = (value: number) => (
      <BookingWindowAmount label="Notice" value={value} units={NOTICE_UNITS} min={0} onChange={onChange} />
    )
    const { rerender } = render(view(2))

    await typeNumber(user, "3")
    await typeNumber(user, "4")
    expect(number()).toHaveValue(4)

    // The later save is dropped unsent: the field falls back to the server's 2.
    await act(async () => answers[1](false))
    expect(number()).toHaveValue(2)

    // The first save lands at last, and the fetch after it brings 3.
    rerender(view(3))
    expect(number()).toHaveValue(2)
    await act(async () => answers[0](true))
    expect(number()).toHaveValue(3)
  })

  it("goes back to the server's value when its only save fails", async () => {
    let answer: (ok: boolean) => void = () => {}
    const onChange = () => new Promise<boolean>((resolve) => (answer = resolve))
    const user = userEvent.setup({ delay: null })
    render(<BookingWindowAmount label="Notice" value={2} units={NOTICE_UNITS} min={0} onChange={onChange} />)

    await typeNumber(user, "5")
    expect(number()).toHaveValue(5)
    await act(async () => answer(false))
    expect(number()).toHaveValue(2)
  })
})
