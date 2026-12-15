// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { buildApiUrl } from "@/lib/api/client"
import { getClientAuthProvider } from "@/lib/auth/provider"
import { logoutPath } from "@/lib/auth/paths"
import type { ClientAuthProvider } from "@/lib/auth/types"

/**
 * How long the provider sign-out may take before the navigation goes ahead
 * without it. The navigation is the part that must happen: the user clicked
 * Sign out, and the page they are leaving may already be unable to reach
 * the API at all.
 */
export const HARD_SIGN_OUT_BUDGET_MS = 3000

/** How long reading the ID token may take, so a hung read never skips the local sign-out. */
const ID_TOKEN_BUDGET_MS = 1000

/** Why the user lands on /login: a reason the login screen shows a notice for. */
export type HardSignOutReason = "passkey_removed"

async function idTokenOrNull(provider: ClientAuthProvider): Promise<string | null> {
  try {
    return await Promise.race([
      provider.getIdToken(),
      new Promise<null>((resolve) => setTimeout(() => resolve(null), ID_TOKEN_BUDGET_MS)),
    ])
  } catch {
    return null
  }
}

/** Ask the API to sign the account out on every device. Best-effort. */
async function signOutEverywhere(idToken: string): Promise<void> {
  try {
    await fetch(buildApiUrl("/api/auth/sign-out"), {
      method: "POST",
      headers: { Authorization: `Bearer ${idToken}` },
      // The navigation at the end of the budget must not abort the request.
      keepalive: true,
    })
  } catch {
    // The navigation below still ends this device's session.
  }
}

/**
 * The user's own sign-out: sign the account out on every device, end the
 * client session, then navigate to the logout path, which clears the session
 * cookies and lands on /login in one response.
 *
 * A soft sign-out (provider call, then a client-side push to /login) needs
 * that call to succeed. When the session has gone stale - the cookie still
 * verifies but the backend refuses the token - the call can hang, and if the
 * cookie clear never lands the push to /login bounces straight back into the
 * dead session. Here the provider call is best-effort and bounded, and the
 * navigation does the clearing itself, so nothing a dead session can do
 * keeps the user on the page.
 *
 * The OIDC provider's sign-out ends in a navigation of its own (the identity
 * provider's end-session URL), so it keeps that; only the cookie-session
 * provider is sent through the logout path.
 */
export async function hardSignOut({
  reason,
  signOutOtherDevices = true,
}: {
  reason?: HardSignOutReason
  /** False when the API has already signed the account out everywhere. */
  signOutOtherDevices?: boolean
} = {}): Promise<void> {
  try {
    const provider = getClientAuthProvider()
    if (provider.id === "oidc") {
      await provider.signOut()
      return
    }
    const endSession = async () => {
      // Read the token before the local sign-out drops it.
      const idToken = signOutOtherDevices ? await idTokenOrNull(provider) : null
      // `wipePersisted`: the SDK must not re-hydrate the old session from
      // storage on the next load (bfcache / iOS Safari) - same reasoning as
      // the terminal-auth boot in the API client.
      await Promise.all([
        idToken ? signOutEverywhere(idToken) : null,
        provider.signOut({ wipePersisted: true }),
      ])
    }
    await Promise.race([
      endSession(),
      new Promise((resolve) => setTimeout(resolve, HARD_SIGN_OUT_BUDGET_MS)),
    ])
  } catch {
    // Provider not initialized, or sign-out failed - the navigation below
    // still clears the cookies.
  }
  window.location.assign(reason ? `${logoutPath}?reason=${reason}` : logoutPath)
}
