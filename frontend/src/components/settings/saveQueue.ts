// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/** How long a save waits for the one before it to be answered. */
export const SAVE_WAIT_MS = 15_000

/** A save that was not sent, because the save before it has not been answered. */
export class SaveNotSentError extends Error {
  constructor() {
    super("The save before this one has not been answered")
    this.name = "SaveNotSentError"
  }
}

/**
 * Saves to one record go out one at a time, in the order they were made.
 * Two in flight can finish in either order, and the earlier one landing
 * last puts back the value the later one replaced.
 *
 * A save waits at most `waitMs` for the one before it. Then it is rejected
 * with `SaveNotSentError` and never sent: sending it anyway would bring the
 * reordering back, and holding it silently would leave a change on screen
 * that the server never got. The caller shows its save error, and the control
 * goes back to what the server has.
 */
export function createSaveQueue(waitMs: number = SAVE_WAIT_MS) {
  // Each record's last save, settled or not. These never reject.
  const last = new Map<string, Promise<unknown>>()

  return function inOrder<T>(key: string, save: () => Promise<T>): Promise<T> {
    const before = last.get(key) ?? Promise.resolve()
    let timer: ReturnType<typeof setTimeout> | undefined
    const answered = Promise.race([
      before.then(() => true),
      new Promise<boolean>((resolve) => {
        timer = setTimeout(() => resolve(false), waitMs)
      }),
    ])
    const saved = answered.then((inTime) => {
      clearTimeout(timer)
      if (!inTime) throw new SaveNotSentError()
      return save()
    })
    // A save that gave up waiting leaves the one it waited for at the front.
    last.set(
      key,
      saved.then(
        () => undefined,
        () => before,
      ),
    )
    return saved
  }
}
