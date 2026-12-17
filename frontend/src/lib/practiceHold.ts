// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/** The code every API call answers for a member of a practice on hold. */
export const PRACTICE_ON_HOLD = "PRACTICE_ON_HOLD"

/** The page a held practice's members see instead of the app. */
export const PRACTICE_HOLD_PATH = "/on-hold"

export type MessagePart = { text: string } | { email: string }

const EMAIL = /[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}/g

/** An operator's message split so each email address in it can become a mailto link. */
export function messageParts(message: string): MessagePart[] {
  const parts: MessagePart[] = []
  let last = 0
  for (const match of message.matchAll(EMAIL)) {
    const start = match.index ?? 0
    if (start > last) parts.push({ text: message.slice(last, start) })
    parts.push({ email: match[0] })
    last = start + match[0].length
  }
  if (last < message.length) parts.push({ text: message.slice(last) })
  return parts
}
