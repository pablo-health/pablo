// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { NextRequest } from "next/server"

// The dev-mode branch answers before Auth.js runs, so its config is never read.
vi.mock("../config", () => ({ auth: () => () => undefined }))

function namedDirective(csp: string, name: string): string {
  const directive = csp.split(";").find((d) => d.trim().startsWith(`${name} `))
  if (!directive) throw new Error(`${name} directive not found in CSP`)
  return directive.trim()
}

async function policy(): Promise<string> {
  const { default: oidcAuthMiddleware } = await import("../middleware")
  const response = await oidcAuthMiddleware(new NextRequest("https://app.example.com/"))
  return response.headers.get("Content-Security-Policy")!
}

describe("oidc middleware CSP", () => {
  beforeEach(() => {
    vi.resetModules()
    vi.stubEnv("DEV_MODE", "true")
  })

  afterEach(() => {
    vi.unstubAllEnvs()
  })

  it("refuses to be framed, which default-src does not cover", async () => {
    expect(namedDirective(await policy(), "frame-ancestors")).toBe("frame-ancestors 'none'")
  })

  it("names no wildcard host in script-src", async () => {
    const scriptSrc = namedDirective(await policy(), "script-src")
    expect(scriptSrc).toContain("https://js.stripe.com")
    expect(scriptSrc).not.toContain("*")
  })
})
