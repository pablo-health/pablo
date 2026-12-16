// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Finding a member's name the server flagged, to highlight or replace it.
 * Mirrors `app/groups/names.py`: whole words, any case, any script.
 */

export const REPLACEMENT = "a group member"

const WORD = "[\\p{L}\\p{N}_]"

function pattern(name: string): RegExp {
  const words = name
    .split(/\s+/)
    .filter(Boolean)
    .map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"))
  return new RegExp(`(?<!${WORD})(${words.join("\\s+")})(?!${WORD})`, "giu")
}

/** *text* cut into pieces, each piece one of *names* or the text between them. */
export function splitOnNames(text: string, names: string[]): { text: string; name: boolean }[] {
  const wanted = names.filter((n) => n.trim())
  if (wanted.length === 0) return [{ text, name: false }]
  const longestFirst = [...wanted].sort((a, b) => b.length - a.length)
  const any = new RegExp(longestFirst.map((n) => pattern(n).source).join("|"), "giu")
  const pieces: { text: string; name: boolean }[] = []
  let at = 0
  for (const match of text.matchAll(any)) {
    if (match.index > at) pieces.push({ text: text.slice(at, match.index), name: false })
    pieces.push({ text: match[0], name: true })
    at = match.index + match[0].length
  }
  if (at < text.length) pieces.push({ text: text.slice(at), name: false })
  return pieces
}

/** *text* with every whole-word *name* replaced by "a group member", run together once. */
export function replaceName(text: string, name: string): string {
  const repeated = new RegExp(`${REPLACEMENT}(?:\\s+${REPLACEMENT})+`, "gi")
  return text.replace(pattern(name), REPLACEMENT).replace(repeated, REPLACEMENT)
}
