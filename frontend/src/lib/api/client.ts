// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * API Client
 *
 * Centralized HTTP client for backend API communication.
 * Handles authentication, error handling, and type-safe responses.
 */

import { getClientAuthProvider } from "@/lib/auth/provider"
import { isTokenRefreshNetworkError } from "@/lib/auth/types"
import { PRACTICE_HOLD_PATH, PRACTICE_ON_HOLD } from "@/lib/practiceHold"
import { BACKGROUND_REQUEST_HEADER, isBackgroundRequest } from "./backgroundRequests"
import { apiErrorInterceptors } from "./client.extensions"
import { forwardedClientHeaders } from "./clientForwarding"
import { waitOutPracticeSetup } from "./practiceSetup"

/**
 * Observe a failed response before its body is consumed and return a partial
 * to assign onto the thrown `ApiError` (or null to do nothing). A downstream
 * build registers these via `client.extensions.ts` — see that file. Guard on
 * `response.status` first so successful responses pay only a status check.
 */
export type ApiErrorInterceptor = (
  response: Response,
) => Promise<Record<string, unknown> | null>

/**
 * Observe every response (successful or not) after the fetch resolves and
 * before its body is parsed. Receives a `response.clone()`, so an interceptor
 * may read the body without stealing it from the request path. Return value is
 * ignored — this is an observation hook (maintenance-mode banners, telemetry),
 * not a place to mutate the response. Anything thrown is swallowed: observing a
 * response must never break the request it rode in on.
 */
export type ApiResponseInterceptor = (
  response: Response,
) => void | Promise<void>

const apiResponseInterceptors: ApiResponseInterceptor[] = []

/**
 * Register a response observer without forking the client. A deployment that
 * needs to react to response shapes — surface a maintenance banner, emit
 * telemetry — registers here instead of copying `apiClient`, so it can't drift
 * from upstream fixes. Returns a disposer that removes the interceptor again
 * (handy for tests and for teardown of short-lived observers).
 */
export function registerResponseInterceptor(fn: ApiResponseInterceptor): () => void {
  apiResponseInterceptors.push(fn)
  return () => {
    const i = apiResponseInterceptors.indexOf(fn)
    if (i !== -1) apiResponseInterceptors.splice(i, 1)
  }
}

let terminalAuthLogoutInFlight = false

// The redirect is the part that must happen: once this flow starts, every
// caller has stopped offering the user any other way out.
const TERMINAL_SIGN_OUT_BUDGET_MS = 3000

/**
 * Sign the user out and bounce to /login for an unrecoverable auth failure —
 * an idle timeout, or a session whose token is expired/revoked/disabled and
 * can't be refreshed. Without this the request just throws an ApiError and the
 * user is stranded on a logged-in-looking page that errors on every action.
 *
 * Re-entry guarded so a burst of parallel 401s (a single dashboard load fires
 * several requests at once) yields ONE sign-out + redirect, not many. ``reason``
 * is surfaced on the login screen.
 *
 * Exported so every surface that detects a dead session — the chat SSE
 * consumer, blob downloads, and the IdleTimeout controller's server peek —
 * drives the identical sign-out flow instead of growing its own.
 */
export function handleTerminalAuthLogout(reason: "idle_timeout" | "session_expired") {
  if (terminalAuthLogoutInFlight) return
  terminalAuthLogoutInFlight = true
  void (async () => {
    try {
      // Wipe the persisted SDK session, not just the in-memory one. For an idle
      // timeout the session is tombstoned server-side by its `auth_time`, which
      // survives a Firebase token refresh; for an expired/revoked session the
      // stored refresh token is itself dead. Either way, if the SDK re-hydrates
      // the old session from storage (bfcache / iOS Safari) the user loops on
      // the same 401 forever. Forcing a fresh sign-in mints a new one.
      await Promise.race([
        getClientAuthProvider().signOut({ wipePersisted: true }),
        new Promise((resolve) => setTimeout(resolve, TERMINAL_SIGN_OUT_BUDGET_MS)),
      ])
    } catch {
      // Provider not initialized — still redirect.
    }
    // eslint-disable-next-line next-eslint/no-location-assign-relative-destination -- a plain module with no router; the full load also discards the in-memory SDK user and query cache (the comment above tells the Safari story)
    window.location.assign(`/login?reason=${reason}${returnToParam()}`)
  })()
}

let dashboardStepUpInFlight = false

/**
 * Send a dashboard whose data loads are refused for want of a second factor
 * to the passkey step-up page.
 *
 * The dashboard layout gates on the server session cookie, but the page's own
 * requests carry the browser's Firebase token, and the two can disagree: a
 * returning session can pass the gate on a cookie that holds the upgraded
 * token while the browser sends one without the passkey factor. Every panel
 * then fails with `MFA_REQUIRED` and nothing on the page offers a way out.
 *
 * Only reads trigger this. A refused mutation is an action the user just took
 * — adding or removing a passkey in Settings — and that screen explains it
 * inline. Re-entry guarded so a dashboard's burst of parallel loads navigates
 * once.
 */
function handleDashboardStepUp() {
  if (typeof window === "undefined" || dashboardStepUpInFlight) return
  if (!(window.location?.pathname ?? "").startsWith("/dashboard")) return
  dashboardStepUpInFlight = true
  // eslint-disable-next-line next-eslint/no-location-assign-relative-destination -- a plain module with no router, going to a server-gated page
  window.location.assign("/mfa-step-up")
}

let practiceHoldInFlight = false

/**
 * Send a member of a practice an operator has just put on hold to the notice.
 *
 * The dashboard layout catches a hold already in place; this catches one placed
 * while a page is open, on any request. Re-entry guarded like the step-up.
 */
function handlePracticeHold() {
  if (typeof window === "undefined" || practiceHoldInFlight) return
  if ((window.location?.pathname ?? "") === PRACTICE_HOLD_PATH) return
  practiceHoldInFlight = true
  window.location.assign(PRACTICE_HOLD_PATH)
}

/**
 * The `&returnTo=` fragment that sends the user back where they were once they
 * sign in again, or "" when there is nowhere sensible to return to.
 *
 * An idle timeout is not a navigation the user asked for — it fires on a timer,
 * mid-task, from whatever page they were on. Without this the sign-in that
 * follows lands them on the dashboard, so stepping away from a half-written
 * note costs them their place with no way back but the browser's Back button.
 *
 * Only the path, query, and hash are carried, never an absolute URL: the value
 * is read back off the query string on the login screen, and a full URL there
 * would be an open redirect. `/login` itself is excluded so a boot that somehow
 * fires on the login screen can't loop back into it.
 */
export function returnToParam(): string {
  if (typeof window === "undefined") return ""
  // Each part defaulted rather than read straight off `location`: this runs
  // under test doubles that stand in a partial location object, where the raw
  // concatenation would produce NaN instead of a string.
  const loc = window.location
  const here = `${loc?.pathname ?? ""}${loc?.search ?? ""}${loc?.hash ?? ""}`
  if (!here.startsWith("/") || here.startsWith("//")) return ""
  if (here === "/" || here.startsWith("/login")) return ""
  return `&returnTo=${encodeURIComponent(here)}`
}

/**
 * Global runtime configuration
 * Set by ConfigProvider on app initialization (client-side only)
 */
let runtimeApiUrl = 'http://localhost:8000'

/**
 * Set the API URL at runtime
 * Called by ConfigProvider after fetching config from /api/config
 */
export function setApiUrl(url: string) {
  runtimeApiUrl = url
}

/**
 * Get the API URL, handling both server and client contexts
 * Server-side: uses API_URL environment variable
 * Client-side: uses runtimeApiUrl set by ConfigProvider
 */
function getApiUrl(): string {
  if (typeof window === 'undefined') {
    return process.env.API_URL || 'http://localhost:8000'
  }
  return runtimeApiUrl
}

export interface ApiErrorResponse {
  error: {
    code: string
    message: string
    details?: Record<string, unknown>
  }
}

/**
 * Pull the `{ error: { code, message, details } }` envelope out of an error
 * body, at either of the two depths the API actually emits it.
 *
 * NESTED is the one that was being missed. A route that refuses a request by
 * raising `HTTPException(detail={"error": {...}})` does not reach us in that
 * shape: `register_exception_handlers` deliberately passes `HTTPException`
 * through to FastAPI's own renderer, and that renderer wraps whatever detail
 * it was handed under a `detail` key. So the envelope arrives one level down:
 *
 *     {"detail": {"error": {"code": "IDLE_TIMEOUT", …}}}
 *
 * Reading only the top level meant every one of those raise sites resolved to
 * `UNKNOWN_ERROR`, which quietly disabled all three things downstream of the
 * code: the idle-timeout logout, the terminal-auth logout, and the
 * force-refresh retry for an expired token. Nothing errored — the codes simply
 * never matched, so a session that should have been recovered or ended cleanly
 * instead stayed half-alive and every later request failed on its own.
 *
 * FLAT is what a body written straight to a `JSONResponse` looks like, which
 * is what the `APIError` handler produces. Both shapes are real, so read both
 * rather than betting on one.
 *
 * A `detail` that is not an envelope (some sites pass a bare string) falls
 * through to the top level and then fails the `error` lookup — the same "not
 * one of ours" answer as a body with no envelope at all.
 */
function findErrorEnvelope(data: unknown): ApiErrorResponse | null {
  if (typeof data !== "object" || data === null) return null
  const top = data as Record<string, unknown>
  const detail = top.detail
  if (typeof detail === "object" && detail !== null && "error" in detail) {
    return detail as unknown as ApiErrorResponse  // parsed JSON narrowed structurally; no runtime schema validates it
  }
  return top as unknown as ApiErrorResponse  // parsed JSON narrowed structurally; no runtime schema validates it
}

/**
 * The message a route wrote itself, for the raise sites that pass a bare
 * string: `raise HTTPException(503, "The clearinghouse is not answering")`
 * renders as `{"detail": "…"}`, which carries no envelope and so no code.
 * Without this the caller sees "API request failed with status 503" and the
 * one sentence written for the person reading the screen is thrown away.
 */
function plainDetailFrom(data: unknown): string | null {
  if (typeof data !== "object" || data === null) return null
  const detail = (data as Record<string, unknown>).detail
  return typeof detail === "string" && detail !== "" ? detail : null
}

/** A refusal raised as `detail: {message, ...}`; its fields ride on `ApiError.details`. */
function objectDetailFrom(data: unknown): Record<string, unknown> | null {
  if (typeof data !== "object" || data === null) return null
  const detail = (data as Record<string, unknown>).detail
  return typeof detail === "object" && detail !== null && !Array.isArray(detail)
    ? (detail as Record<string, unknown>)
    : null
}

/** One entry of a request-validation failure: where in the body, and why. */
export interface ValidationIssue {
  loc: (string | number)[]
  msg: string
}

/**
 * The per-field problems of a request the API refused as invalid (a 422 from
 * request validation), which arrive as `{"detail": [{loc, msg, ...}]}` with no
 * envelope. Carried on `ApiError.details.validation` so a form can put each
 * message beside the field it names.
 */
function validationIssuesFrom(data: unknown): ValidationIssue[] | null {
  if (typeof data !== "object" || data === null) return null
  const detail = (data as Record<string, unknown>).detail
  if (!Array.isArray(detail)) return null
  const issues = detail.filter(
    (d): d is ValidationIssue =>
      typeof d === "object" && d !== null && Array.isArray(d.loc) && typeof d.msg === "string",
  )
  return issues.length > 0 ? issues.map(({ loc, msg }) => ({ loc, msg })) : null
}

export class ApiError extends Error {
  /**
   * Set by a registered error interceptor to mean: an explanation has
   * already been surfaced to the user (a dialog, a flash) for this failure.
   * Callers must not render their own generic error copy, and a caller that
   * is itself a modal must close so that explanation is not occluded.
   */
  public handledExternally?: boolean

  constructor(
    public code: string,
    message: string,
    public details?: Record<string, unknown>,
    public status?: number
  ) {
    super(message)
    this.name = "ApiError"
  }
}

interface FetchOptions extends RequestInit {
  token?: string
  /**
   * `"none"`: send no Authorization header and don't ask the auth provider
   * for a token. For calls that run before any session exists, such as the
   * passkey sign-in ceremony. Asking for a token waits for the provider to
   * restore the stored session, and that restore can wait on another tab of
   * the app that holds the browser's auth storage, so a call that needs no
   * session should not ask. Omitted: today's behaviour, a token when there
   * is one.
   */
  auth?: "none"
}

/**
 * Backend auth error codes that mean "the id token we sent was stale" —
 * as opposed to a real authorization failure (MFA_REQUIRED) or a
 * deliberately-terminated session (IDLE_TIMEOUT). These are recoverable
 * by minting a fresh token and retrying once; the others are not.
 *
 * Firebase's proactive token refresh lags in backgrounded / throttled
 * tabs, so a cached id token can outlive its 1h expiry and reach the
 * backend dead. ``getIdToken(true)`` force-refreshes past that.
 */
export const TOKEN_REFRESH_RETRY_CODES = new Set(["TOKEN_EXPIRED", "INVALID_TOKEN"])

/**
 * Backend 403 codes a fresh token can clear. ``EMAIL_NOT_VERIFIED`` is
 * decided from the token's ``email_verified`` claim, and a token minted
 * before the person verified keeps saying false until it is refreshed —
 * which never happens on its own when they verified in another tab or on
 * another device. One forced refresh and retry picks the new claim up.
 */
export const FORBIDDEN_REFRESH_RETRY_CODES = new Set(["EMAIL_NOT_VERIFIED"])

/**
 * Backend auth 401 codes that name a dead session — the token is expired (and
 * a refresh didn't help), malformed/invalid, revoked, the account disabled, or
 * the sign-in past its lifetime. The last three are terminal on arrival: no
 * refresh is attempted (a refresh keeps the sign-in time). The chat stream classifies its 401s against
 * this set; ``apiClient`` goes further, see ``isTerminalAuth401``.
 */
export const TERMINAL_AUTH_CODES = new Set([
  "TOKEN_EXPIRED",
  "INVALID_TOKEN",
  "TOKEN_REVOKED",
  "USER_DISABLED",
  "SESSION_EXPIRED",
])

/**
 * Whether a 401 on a client-managed request means the session is over.
 *
 * Every 401 does, except the two that carry their own flow: ``MFA_REQUIRED``
 * drives the passkey step-up inline, and ``IDLE_TIMEOUT`` boots with its own
 * reason. A 401 is the backend refusing the bearer token this client minted,
 * and no body makes that recoverable — so a 401 with no envelope at all
 * (FastAPI's plain ``{"detail": ...}``, which resolves to ``UNKNOWN_ERROR``
 * here, or an edge layer answering before the backend) counts too. That one
 * used to boot nothing: a session that had gone stale overnight kept
 * rendering the signed-in shell while every call failed with exactly that
 * shape, and nothing on the page could get the user out.
 */
function isTerminalAuth401(errorCode: string): boolean {
  return errorCode !== "MFA_REQUIRED" && errorCode !== "IDLE_TIMEOUT"
}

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

/**
 * Run every registered error interceptor over `response` and merge what they
 * return, later interceptors winning on a clash. Null when none answered.
 *
 * `apiClient` calls this on every response. A reader that bypasses
 * `apiClient` because it needs the raw body (the chat SSE stream) calls it on
 * a failed response before mapping the status, so an interceptor sees that
 * failure too, and can mark it `handledExternally`. Interceptors must clone
 * the response before reading its body; see `client.extensions.ts`.
 */
export async function runApiErrorInterceptors(
  response: Response,
): Promise<Record<string, unknown> | null> {
  let merged: Record<string, unknown> | null = null
  for (const interceptor of apiErrorInterceptors) {
    const data = await interceptor(response)
    if (data) merged = { ...(merged ?? {}), ...data }
  }
  return merged
}

export function buildApiUrl(endpoint: string): string {
  return `${getApiUrl()}${endpoint}`
}

/**
 * The commit this bundle was built from, or undefined when the build recorded
 * none (`next dev`, a build outside CI). Read per call so a test can set it;
 * Next inlines the literal `process.env.NEXT_PUBLIC_…` reference either way.
 */
export function clientBuild(): string | undefined {
  return process.env.NEXT_PUBLIC_CLIENT_BUILD || undefined
}

/** `X-Client-Build`, so a failed request maps to the build that sent it. Optional to the API. */
function clientBuildHeader(): Record<string, string> {
  const build = clientBuild()
  return build ? { "X-Client-Build": build } : {}
}

/**
 * Read the backend error ``code`` from a non-OK JSON response *without*
 * consuming its body — clones first so the caller can still read the
 * full error payload afterward. Returns null for non-JSON or unparseable
 * bodies.
 */
async function peekErrorCode(response: Response): Promise<string | null> {
  const contentType = response.headers.get("content-type")
  if (!contentType?.includes("application/json")) return null
  try {
    const data = findErrorEnvelope((await response.clone().json()) as unknown)
    return data?.error?.code ?? null
  } catch {
    return null
  }
}

/**
 * Make an authenticated API request
 *
 * Client-side: gets the token from the active auth provider
 * Server-side: token must be passed explicitly via the `token` option
 */
export async function apiClient<T>(
  endpoint: string,
  options: FetchOptions = {}
): Promise<T> {
  const { token, auth, ...fetchOptions } = options
  // Read before the first await: the background mark only lasts for the
  // synchronous part of the call that started this request.
  const background = isBackgroundRequest()

  const url = buildApiUrl(endpoint)

  const doFetch = async (forceRefresh: boolean): Promise<Response> => {
    const headers: Record<string, string> = {
      // Don't set Content-Type for FormData — browser must set it with multipart boundary
      ...(fetchOptions.body instanceof FormData
        ? {}
        : { "Content-Type": "application/json" }),
      ...clientBuildHeader(),
      ...(background ? { [BACKGROUND_REQUEST_HEADER]: "1" } : {}),
      ...(fetchOptions.headers as Record<string, string>),
      ...(auth === "none" ? {} : await getAuthHeader(token, forceRefresh)),
    }
    return fetch(url, { ...fetchOptions, headers })
  }

  try {
    let response = await doFetch(false)

    // A token-level 401 (stale/expired id token) is recoverable: force a
    // token refresh and retry the request once. Scoped to client-managed
    // tokens (no caller-supplied `token`) and to the token-error codes —
    // IDLE_TIMEOUT must stay terminal (a refresh would defeat the idle
    // control) and is handled below. A 403 EMAIL_NOT_VERIFIED gets the same
    // single retry: the claim it reads only changes in a fresh token.
    if (
      (response.status === 401 || response.status === 403) &&
      !token &&
      auth !== "none" &&
      typeof window !== "undefined"
    ) {
      const retryCode = (await peekErrorCode(response)) ?? ""
      const retryCodes =
        response.status === 401 ? TOKEN_REFRESH_RETRY_CODES : FORBIDDEN_REFRESH_RETRY_CODES
      if (retryCodes.has(retryCode)) {
        response = await doFetch(true)
      }
    }

    // A practice that is still being set up answers 503 with a Retry-After.
    // Hold the request and ask again, with the page showing a setup state,
    // rather than fail it (see `practiceSetup.ts`). Client-side and
    // client-managed tokens only: a server render cannot show the state, and
    // a caller that owns its token owns its retries.
    if (response.status === 503 && !token && auth !== "none" && typeof window !== "undefined") {
      response = await waitOutPracticeSetup(response, {
        codeOf: peekErrorCode,
        refetch: () => doFetch(false),
      })
    }

    // Response observers run on every response, before the body is consumed
    // below. Each gets a clone so it can read the body without stealing it from
    // the request path, and a throwing observer is swallowed — observation must
    // never break the request. Empty by default.
    for (const interceptor of apiResponseInterceptors) {
      try {
        await interceptor(response.clone())
      } catch {
        // An observer must not break the request path.
      }
    }

    // Error-path interceptors run before the body is consumed below. A
    // downstream build uses these to detect a condition (e.g. a maintenance
    // 503) and ride extra fields onto the thrown ApiError, so a server-side
    // caller can react without the client-only stores. Empty by default.
    const interceptorData = await runApiErrorInterceptors(response)

    if (response.ok) {
      const contentType = response.headers.get("content-type")
      if (contentType?.includes("application/json")) {
        // 204s (and some proxies' empty replies) still carry an
        // application/json content-type; .json() on an empty body throws
        // and turns a successful mutation into a phantom error.
        const text = await response.text()
        return (text ? JSON.parse(text) : undefined) as T
      }
      return (await response.text()) as unknown as T  // a non-JSON body is handed back as text for callers that ask for it
    }

    let errorData: ApiErrorResponse | null = null
    let errorBody: unknown = null
    const contentType = response.headers.get("content-type")

    if (contentType?.includes("application/json")) {
      try {
        errorBody = (await response.json()) as unknown
        errorData = findErrorEnvelope(errorBody)
      } catch {
        // Failed to parse error response
      }
    }

    const errorCode = errorData?.error?.code || "UNKNOWN_ERROR"
    const errorMessage =
      errorData?.error?.message ||
      plainDetailFrom(errorBody) ||
      `API request failed with status ${response.status}`
    const validation = validationIssuesFrom(errorBody)
    const errorDetails = errorData?.error?.details ?? (validation ? { validation } : undefined)

    // An unrecoverable 401 boots the user to /login instead of stranding them
    // on a logged-in-looking page that throws on every action. IDLE_TIMEOUT
    // mirrors the client-side IdleTimeout component. Any other 401 — a
    // token-level failure that survived the force-refresh retry above, one
    // terminal on arrival (revoked/disabled), or one with no code at all —
    // sends the user to a fresh sign-in; scoped to client-managed tokens (no
    // caller-supplied `token`), since a caller that owns its token owns its
    // own auth handling. Both paths are re-entry guarded so a parallel burst
    // of 401s fires one redirect. MFA_REQUIRED is never a logout: a refused
    // dashboard read goes to passkey step-up instead.
    if (response.status === 401 && typeof window !== "undefined") {
      if (errorCode === "IDLE_TIMEOUT") {
        handleTerminalAuthLogout("idle_timeout")
      } else if (!token && isTerminalAuth401(errorCode)) {
        handleTerminalAuthLogout("session_expired")
      }
    }
    if (
      errorCode === "MFA_REQUIRED" &&
      !token &&
      (fetchOptions.method ?? "GET").toUpperCase() === "GET"
    ) {
      handleDashboardStepUp()
    }

    if (errorCode === PRACTICE_ON_HOLD && !token) {
      handlePracticeHold()
    }

    const apiError = new ApiError(errorCode, errorMessage, errorDetails, response.status)
    if (interceptorData) Object.assign(apiError, interceptorData)
    throw apiError
  } catch (error) {
    if (error instanceof ApiError) {
      throw error
    }

    throw new ApiError(
      "NETWORK_ERROR",
      error instanceof Error ? error.message : "Network request failed"
    )
  }
}

export async function get<T>(endpoint: string, token?: string): Promise<T> {
  return apiClient<T>(endpoint, { method: "GET", token })
}

export async function post<T>(
  endpoint: string,
  data: unknown,
  token?: string
): Promise<T> {
  return apiClient<T>(endpoint, {
    method: "POST",
    body: JSON.stringify(data),
    token,
  })
}

export async function put<T>(
  endpoint: string,
  data: unknown,
  token?: string
): Promise<T> {
  return apiClient<T>(endpoint, {
    method: "PUT",
    body: JSON.stringify(data),
    token,
  })
}

export async function patch<T>(
  endpoint: string,
  data: unknown,
  token?: string
): Promise<T> {
  return apiClient<T>(endpoint, {
    method: "PATCH",
    body: JSON.stringify(data),
    token,
  })
}

export async function del<T>(
  endpoint: string,
  token?: string,
  body?: unknown,
): Promise<T> {
  return apiClient<T>(endpoint, {
    method: "DELETE",
    token,
    ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
  })
}

/**
 * POST a multipart/form-data body. apiClient() already omits the
 * Content-Type header for FormData bodies so the browser sets the
 * multipart boundary itself.
 */
export async function postForm<T>(
  endpoint: string,
  formData: FormData,
  token?: string,
): Promise<T> {
  return apiClient<T>(endpoint, { method: "POST", body: formData, token })
}

/**
 * GET a file download and return the raw response once it is known to be OK.
 * apiClient() coerces non-JSON responses to text, which corrupts binary
 * payloads, so file downloads need their own path. Error shapes mirror
 * apiClient().
 */
async function fetchDownload(
  endpoint: string,
  token?: string,
  body?: unknown,
): Promise<Response> {
  const headers = await getAuthHeader(token)
  const response = await fetch(buildApiUrl(endpoint), {
    method: body === undefined ? "GET" : "POST",
    headers: body === undefined ? headers : { ...headers, "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  if (!response.ok) {
    let errorData: ApiErrorResponse | null = null
    let errorBody: unknown = null
    if (response.headers.get("content-type")?.includes("application/json")) {
      try {
        errorBody = (await response.json()) as unknown
        errorData = findErrorEnvelope(errorBody)
      } catch {
        // Non-JSON error body — fall through to the generic message.
      }
    }
    const detail = objectDetailFrom(errorBody)
    const detailMessage = typeof detail?.message === "string" ? detail.message : null
    const errorCode = errorData?.error?.code || "UNKNOWN_ERROR"
    // Same unrecoverable-401 boot as apiClient — a dead session must not
    // strand the user on a page where downloads silently fail.
    if (response.status === 401 && typeof window !== "undefined") {
      if (errorCode === "IDLE_TIMEOUT") {
        handleTerminalAuthLogout("idle_timeout")
      } else if (!token && isTerminalAuth401(errorCode)) {
        handleTerminalAuthLogout("session_expired")
      }
    }
    throw new ApiError(
      errorCode,
      errorData?.error?.message ||
        plainDetailFrom(errorBody) ||
        detailMessage ||
        `API request failed with status ${response.status}`,
      errorData?.error?.details ?? detail ?? undefined,
      response.status,
    )
  }
  return response
}

/** GET binary content (a file download) as a Blob. */
export async function getBlob(endpoint: string, token?: string): Promise<Blob> {
  return (await fetchDownload(endpoint, token)).blob()
}

/** A downloaded file and the name the server asked for it to be saved as. */
export interface DownloadedFile {
  blob: Blob
  filename: string | null
}

/**
 * The filename in a Content-Disposition header, or null when there is none.
 *
 * Reads the quoted and the bare form of `filename=`. The routes that send an
 * attachment write the quoted form with an ASCII name, so the RFC 5987
 * `filename*=` form is not needed yet.
 */
export function filenameFromDisposition(disposition: string | null): string | null {
  const match = disposition?.match(/filename="([^"]+)"|filename=([^;]+)/i)
  const name = match?.[1] ?? match?.[2]?.trim()
  return name || null
}

/**
 * GET a file download with the filename its Content-Disposition names.
 *
 * The header is only readable cross-origin because the API lists it in the
 * CORS `expose_headers`.
 */
export async function getFile(endpoint: string, token?: string): Promise<DownloadedFile> {
  const response = await fetchDownload(endpoint, token)
  return {
    blob: await response.blob(),
    filename: filenameFromDisposition(response.headers.get("content-disposition")),
  }
}

/**
 * POST a JSON body and receive a file download, named as `getFile` names one.
 *
 * For the routes that take their options in a body rather than the query
 * string, such as the practice export.
 */
export async function postFile(
  endpoint: string,
  body: unknown,
  token?: string,
): Promise<DownloadedFile> {
  const response = await fetchDownload(endpoint, token, body ?? {})
  return {
    blob: await response.blob(),
    filename: filenameFromDisposition(response.headers.get("content-disposition")),
  }
}

// Surface any downstream-build additions (interceptors, error-readers) through
// the canonical `@/lib/api/client` path, so consumers never import the slot
// directly. Empty re-export in OSS.
export * from "./client.extensions"
