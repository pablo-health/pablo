// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { describe, it, expect, vi } from "vitest"

import { createSaveQueue, SaveNotSentError } from "../saveQueue"

function held<T>() {
  let answer: (value: T) => void = () => {}
  const promise = new Promise<T>((resolve) => (answer = resolve))
  return { promise, answer }
}

const soon = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms))

describe("createSaveQueue", () => {
  it("sends the second save to a record only after the first has answered", async () => {
    const inOrder = createSaveQueue()
    const first = held<string>()
    const second = vi.fn().mockResolvedValue("second")

    const a = inOrder("record", () => first.promise)
    const b = inOrder("record", second)
    await soon(10)
    expect(second).not.toHaveBeenCalled()

    first.answer("first")
    await expect(a).resolves.toBe("first")
    await expect(b).resolves.toBe("second")
  })

  it("keeps two records independent", async () => {
    const inOrder = createSaveQueue()
    const other = vi.fn().mockResolvedValue("other")

    void inOrder("one", () => held().promise)
    await expect(inOrder("two", other)).resolves.toBe("other")
  })

  it("sends the next save after one has failed", async () => {
    const inOrder = createSaveQueue()

    await expect(inOrder("record", () => Promise.reject(new Error("failed")))).rejects.toThrow("failed")
    await expect(inOrder("record", () => Promise.resolve("next"))).resolves.toBe("next")
  })

  it("gives up on a save whose turn does not come, and never sends it", async () => {
    const inOrder = createSaveQueue(30)
    const stuck = held<string>()
    const second = vi.fn().mockResolvedValue("second")
    const third = vi.fn().mockResolvedValue("third")

    void inOrder("record", () => stuck.promise)
    await expect(inOrder("record", second)).rejects.toBeInstanceOf(SaveNotSentError)
    // The stuck save is still at the front: the next one waits for it too.
    await expect(inOrder("record", third)).rejects.toBeInstanceOf(SaveNotSentError)
    expect(second).not.toHaveBeenCalled()
    expect(third).not.toHaveBeenCalled()

    // Once it answers, saves go out again, and the abandoned ones stay unsent.
    stuck.answer("late")
    await expect(inOrder("record", () => Promise.resolve("after"))).resolves.toBe("after")
    expect(second).not.toHaveBeenCalled()
  })
})
