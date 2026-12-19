// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Adding or removing a passkey signs the account out on its other devices.
 * Adding keeps this device signed in through the token the enrolment returns;
 * removing signs this device out too, with a notice on /login.
 */
import { describe, it, expect, vi, beforeEach } from "vitest"
import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"

import { PasskeySettings } from "../PasskeySettings"
import * as passkeyApi from "@/lib/api/passkey"
import { hardSignOut } from "@/lib/auth/hardSignOut"
import { upgradeSessionWithFactorToken } from "@/components/auth/upgradeSessionWithFactorToken"

vi.mock("@/lib/api/passkey", () => ({
  beginRegistration: vi.fn(),
  finishRegistration: vi.fn(),
  listPasskeys: vi.fn(),
  revokePasskey: vi.fn(),
}))
vi.mock("@simplewebauthn/browser", () => ({
  startRegistration: vi.fn().mockResolvedValue({ id: "attestation" }),
  WebAuthnError: class WebAuthnError extends Error {},
}))
vi.mock("@/lib/auth/hardSignOut", () => ({ hardSignOut: vi.fn() }))
vi.mock("@/components/auth/upgradeSessionWithFactorToken", () => ({
  upgradeSessionWithFactorToken: vi.fn(),
}))

const PASSKEY = {
  credential_id: "cred-1",
  device_label: "MacBook",
  created_at: "2026-12-01T00:00:00Z",
  last_used_at: null,
}

function renderIt() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  return render(
    <QueryClientProvider client={queryClient}>
      <PasskeySettings />
    </QueryClientProvider>,
  )
}

describe("PasskeySettings", () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(passkeyApi.listPasskeys).mockResolvedValue([PASSKEY] as never)
  })

  it("keeps this device signed in with the token a new passkey returns", async () => {
    vi.mocked(passkeyApi.beginRegistration).mockResolvedValue({} as never)
    vi.mocked(passkeyApi.finishRegistration).mockResolvedValue({
      credential_id: "cred-2",
      created_at: "2026-12-15T00:00:00Z",
      custom_token: "factor-token",
    } as never)
    renderIt()

    await userEvent.click(await screen.findByRole("button", { name: "Add a passkey" }))

    await waitFor(() =>
      expect(upgradeSessionWithFactorToken).toHaveBeenCalledWith("factor-token"),
    )
    expect(hardSignOut).not.toHaveBeenCalled()
  })

  it("signs this device out with a notice once a passkey is removed", async () => {
    vi.mocked(passkeyApi.revokePasskey).mockResolvedValue(undefined)
    renderIt()

    await userEvent.click(await screen.findByRole("button", { name: "Remove MacBook" }))

    await waitFor(() =>
      expect(hardSignOut).toHaveBeenCalledWith({
        reason: "passkey_removed",
        signOutOtherDevices: false,
      }),
    )
  })

  it("stays signed in when the removal is refused", async () => {
    vi.mocked(passkeyApi.revokePasskey).mockRejectedValue(new Error("refused"))
    renderIt()

    await userEvent.click(await screen.findByRole("button", { name: "Remove MacBook" }))

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Could not remove the passkey. Please try again.",
    )
    expect(hardSignOut).not.toHaveBeenCalled()
  })
})
