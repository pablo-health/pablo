// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { getClientAuthProvider } from "@/lib/auth/provider"
import { isTokenRefreshNetworkError } from "@/lib/auth/types"
import { forwardedClientHeaders } from "./clientForwarding"

/**
 * Resolve the bearer token for an authenticated request.
 *
 * Client-side: prefers the supplied token, else asks the active auth
 * provider for the current user's id token. Server-side: returns the
 * supplied token or null, and with a token, also the end user's IP and agent
 * for the backend's audit records (see `clientForwarding.ts`). Shared by ``apiClient`` and the SSE consumer so
 * SSE calls land with the same auth posture as regular API calls without
 * going through the JSON fetch wrapper.
 *
 * ``forceRefresh`` bypasses the provider's cached token — used by the
 * retry path after a token-level 401. The provider owns any token-restore
 * races (e.g. Firebase's IndexedDB restoration window).
 */
export async function getAuthHeader(
  token?: string,
  forceRefresh = false,
): Promise<Record<string, string>> {
  let authToken = token
  if (!authToken && typeof window !== "undefined") {
    try {
      authToken = (await getClientAuthProvider().getIdToken(forceRefresh)) ?? undefined
    } catch (error) {
      // The sign-in service could not be reached to refresh the token. Fail
      // this request: sent with no token it would be answered 401, and a 401
      // signs the person out of a session that is still good.
      if (isTokenRefreshNetworkError(error)) throw error
      // Provider not initialized or no current user — proceed without token.
    }
  }
  if (!authToken) return {}
  const auth = { Authorization: `Bearer ${authToken}` }
  // A page rendered on the server calls the backend from the server, so pass
  // along whose request it is rendering. Only for calls made on someone's
  // behalf (a token), which are always inside a request.
  if (typeof window === "undefined") {
    return { ...(await forwardedClientHeaders()), ...auth }
  }
  return auth
}
