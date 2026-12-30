// @vitest-environment node
// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Lint refuses a bare `refetchInterval` anywhere but pollingOptions, so a new
 * poller cannot quietly send polls that count as activity and keep an idle
 * session signed in. Runs Oxlint with the project's real config over fixtures.
 */
import { execFileSync } from "node:child_process"
import fs from "node:fs"
import { createRequire } from "node:module"
import os from "node:os"
import path from "node:path"
import { describe, expect, it } from "vitest"

const FRONTEND_ROOT = path.resolve(__dirname, "../../../..")
const OXLINT = path.join(FRONTEND_ROOT, "node_modules", ".bin", "oxlint")
const RULE = "house(bare-refetch-interval)"

type PluginEntry = string | { name: string; specifier: string }

/**
 * Oxlint lints files, not text, and reads overrides relative to its config.
 * So each fixture is written at its path under a scratch root that holds a
 * copy of the real config, plugins pointed back at the frontend.
 */
function pollingErrors(code: string, filePath: string): string[] {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "polling-lint-"))
  try {
    const config = JSON.parse(fs.readFileSync(path.join(FRONTEND_ROOT, ".oxlintrc.json"), "utf8"))
    const resolve = createRequire(path.join(FRONTEND_ROOT, "package.json")).resolve
    const absolute = (specifier: string) =>
      specifier.startsWith(".") ? path.join(FRONTEND_ROOT, specifier) : resolve(specifier)
    config.jsPlugins = (config.jsPlugins as PluginEntry[]).map((entry) =>
      typeof entry === "string" ? absolute(entry) : { ...entry, specifier: absolute(entry.specifier) },
    )
    delete config.$schema
    fs.writeFileSync(path.join(root, ".oxlintrc.json"), JSON.stringify(config))
    fs.mkdirSync(path.dirname(path.join(root, filePath)), { recursive: true })
    fs.writeFileSync(path.join(root, filePath), code)

    let output: string
    try {
      output = execFileSync(OXLINT, ["-c", ".oxlintrc.json", "-f", "json", filePath], {
        cwd: root,
        encoding: "utf8",
      })
    } catch (err) {
      // Exit 1 means it found problems; the report is still on stdout.
      output = (err as { stdout: string }).stdout
    }
    const report = JSON.parse(output) as { diagnostics: { code: string; message: string }[] }
    return report.diagnostics.filter((d) => d.code === RULE).map((d) => d.message)
  } finally {
    fs.rmSync(root, { recursive: true, force: true })
  }
}

const BARE = `export const options = { queryKey: ["k"], refetchInterval: 60_000 }\n`
const QUOTED = `export const options = { queryKey: ["k"], "refetchInterval": 60_000 }\n`
const SHORTHAND = `const refetchInterval = 1000\nexport const options = { refetchInterval }\n`
const WRAPPED = [
  `import { pollingOptions } from "@/lib/query/polling"`,
  `export const options = pollingOptions({ queryKey: ["k"], queryFn: () => 1 }, 60_000)`,
  ``,
].join("\n")

describe("lint: polling goes through pollingOptions", () => {
  it.each([
    ["a hook", "src/hooks/useExample.ts", BARE],
    ["a page", "app/(dashboard)/dashboard/example/page.tsx", BARE],
    ["src/lib", "src/lib/example.ts", BARE],
    ["a test", "src/hooks/__tests__/example.test.ts", BARE],
    ["a quoted key", "src/hooks/useExample.ts", QUOTED],
    ["shorthand", "src/hooks/useExample.ts", SHORTHAND],
  ])("rejects a bare refetchInterval in %s", (_where, filePath, code) => {
    expect(pollingErrors(code, filePath)).toHaveLength(1)
  }, 30_000)

  it("accepts pollingOptions", () => {
    expect(pollingErrors(WRAPPED, "src/hooks/useExample.ts")).toEqual([])
  }, 30_000)

  it("allows refetchInterval inside pollingOptions itself", () => {
    expect(pollingErrors(BARE, "src/lib/query/polling.ts")).toEqual([])
  }, 30_000)
})
