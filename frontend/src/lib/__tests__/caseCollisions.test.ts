/**
 * On a case-insensitive disk (macOS by default) "./Foo" can resolve to foo.ts
 * beside Foo.tsx, and tsc fails there only. Within one folder, two file names
 * (extension dropped) may not differ only in case.
 */
import { readdirSync } from "fs"
import path from "path"
import { describe, expect, it } from "vitest"

const SRC = path.resolve(__dirname, "../..")

function caseCollisions(dir: string): string[] {
  const found: string[] = []
  const seen = new Map<string, string>()
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    if (entry.isDirectory()) {
      found.push(...caseCollisions(path.join(dir, entry.name)))
      continue
    }
    const stem = entry.name.replace(/\.[^.]+$/, "")
    const other = seen.get(stem.toLowerCase())
    if (other !== undefined && other.replace(/\.[^.]+$/, "") !== stem) {
      found.push(`${path.relative(SRC, dir)}: ${other} / ${entry.name}`)
    }
    seen.set(stem.toLowerCase(), entry.name)
  }
  return found
}

describe("module names under src", () => {
  it("never differ only in case within one folder", () => {
    expect(caseCollisions(SRC)).toEqual([])
  })
})
