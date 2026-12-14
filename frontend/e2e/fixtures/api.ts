// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Bearer-token client for "given X" setup calls, plus the two emulator REST
 * calls a test user needs: create the account and mint an id token for it.
 *
 * The emulator's REST surface is the production one at a local host; the
 * `key` query parameter is required by shape and ignored by value.
 */

import { AUTH_EMULATOR_URL, BACKEND_URL, FIREBASE_PROJECT_ID } from "./stack"

const IDENTITY_TOOLKIT = `${AUTH_EMULATOR_URL}/identitytoolkit.googleapis.com/v1`

interface SignUpResponse {
  localId: string
  idToken: string
}

interface SignInResponse {
  idToken: string
  refreshToken: string
}

async function identityToolkit<T>(
  method: string,
  body: Record<string, unknown>,
  headers: Record<string, string> = {},
): Promise<T> {
  const response = await fetch(`${IDENTITY_TOOLKIT}/${method}?key=e2e`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...headers },
    body: JSON.stringify(body),
  })
  if (!response.ok) {
    throw new Error(`emulator ${method} failed: ${response.status} ${await response.text()}`)
  }
  return (await response.json()) as T
}

/** Create a verified email/password user on the emulator. */
export async function createEmulatorUser(email: string, password: string): Promise<{ uid: string }> {
  const created = await identityToolkit<SignUpResponse>("accounts:signUp", {
    email,
    password,
    returnSecureToken: true,
  })
  // `Bearer owner` is the emulator's stand-in for an admin credential; a
  // verified address keeps every "please verify your email" branch out of
  // the way so the suite exercises sign-in, not mail.
  await identityToolkit(
    "accounts:update",
    { localId: created.localId, emailVerified: true },
    { Authorization: "Bearer owner" },
  )
  return { uid: created.localId }
}

/**
 * Create the user, or accept that it is already there.
 *
 * For the generated per-worker addresses `createEmulatorUser` is enough, since
 * each is new. A FIXED address needs this: Playwright starts a fresh worker
 * process after a failing test, every worker-scoped fixture runs again, and the
 * emulator still holds the account from the first attempt — so the second
 * attempt dies with EMAIL_EXISTS and turns one red test into a whole red file.
 */
export async function ensureEmulatorUser(
  email: string,
  password: string,
): Promise<{ uid: string }> {
  try {
    return await createEmulatorUser(email, password)
  } catch (error) {
    if (!(error instanceof Error) || !error.message.includes("EMAIL_EXISTS")) throw error
    const signedIn = await identityToolkit<SignUpResponse>("accounts:signInWithPassword", {
      email,
      password,
      returnSecureToken: true,
    })
    return { uid: signedIn.localId }
  }
}

/** An id token for an existing emulator user, for direct API calls. */
export async function signInWithPassword(email: string, password: string): Promise<string> {
  return (await signInTokens(email, password)).idToken
}

/** The id and refresh tokens a password sign-in gives the browser's SDK. */
export async function signInTokens(email: string, password: string): Promise<SignInResponse> {
  return identityToolkit<SignInResponse>("accounts:signInWithPassword", {
    email,
    password,
    returnSecureToken: true,
  })
}

/**
 * Delete an emulator account, leaving its already-minted id token valid.
 *
 * That combination is the point: the token is well-formed and unexpired, but
 * no longer refers to anyone. Verification fetches the user record (the
 * backend verifies with revocation checking on) and finds nothing.
 */
export async function deleteEmulatorUser(idToken: string): Promise<void> {
  await identityToolkit<Record<string, never>>("accounts:delete", { idToken })
}

/**
 * Change an emulator account's address, as a user changing it with the
 * provider would. The account keeps its uid; tokens minted after this carry
 * the new address.
 */
export async function changeEmulatorEmail(uid: string, email: string): Promise<void> {
  await identityToolkit(
    "accounts:update",
    { localId: uid, email, emailVerified: true },
    { Authorization: "Bearer owner" },
  )
}

/**
 * The app's own page for the newest verification email sent to *email*: the
 * `/auth/action` path the mail's link would open, with the code and the
 * continue URL the app asked for.
 */
export async function verifyEmailActionPath(email: string): Promise<string> {
  const response = await fetch(
    `${AUTH_EMULATOR_URL}/emulator/v1/projects/${FIREBASE_PROJECT_ID}/oobCodes`,
  )
  if (!response.ok) throw new Error(`emulator oobCodes failed: ${response.status}`)
  const { oobCodes } = (await response.json()) as {
    oobCodes: { email: string; requestType: string; oobLink: string }[]
  }
  const sent = oobCodes.filter((c) => c.email === email && c.requestType === "VERIFY_EMAIL").at(-1)
  if (!sent) throw new Error(`no verification email for ${email}`)
  const link = new URL(sent.oobLink).searchParams
  const action = new URLSearchParams({
    mode: "verifyEmail",
    oobCode: link.get("oobCode") ?? "",
    continueUrl: link.get("continueUrl") ?? "",
  })
  return `/auth/action?${action}`
}

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly method: string,
    readonly path: string,
    readonly body: string,
  ) {
    super(`${method} ${path} → ${status}: ${body}`)
  }
}

/**
 * Minimal JSON client against the API, authenticated as one test user.
 * Used by the scenario helpers to put the practice into a known state
 * before a spec drives the browser.
 */
export class ApiClient {
  constructor(
    private readonly token: string,
    readonly baseUrl: string = BACKEND_URL,
  ) {}

  static async forUser(email: string, password: string): Promise<ApiClient> {
    return new ApiClient(await signInWithPassword(email, password))
  }

  async request<T>(method: string, path: string, body?: unknown): Promise<T> {
    const response = await fetch(`${this.baseUrl}${path}`, {
      method,
      headers: {
        Authorization: `Bearer ${this.token}`,
        ...(body === undefined ? {} : { "Content-Type": "application/json" }),
      },
      body: body === undefined ? undefined : JSON.stringify(body),
    })
    if (!response.ok) {
      throw new ApiError(response.status, method, path, await response.text())
    }
    if (response.status === 204) return undefined as T
    return (await response.json()) as T
  }

  /** POST a multipart form; fetch sets the boundary from the FormData. */
  async postForm<T>(path: string, form: FormData): Promise<T> {
    const response = await fetch(`${this.baseUrl}${path}`, {
      method: "POST",
      headers: { Authorization: `Bearer ${this.token}` },
      body: form,
    })
    if (!response.ok) {
      throw new ApiError(response.status, "POST", path, await response.text())
    }
    return (await response.json()) as T
  }

  get<T>(path: string): Promise<T> {
    return this.request<T>("GET", path)
  }

  /** GET a file the API renders, such as a PDF, as its raw bytes. */
  async getBytes(path: string): Promise<Buffer> {
    const response = await fetch(`${this.baseUrl}${path}`, {
      headers: { Authorization: `Bearer ${this.token}` },
    })
    if (!response.ok) {
      throw new ApiError(response.status, "GET", path, await response.text())
    }
    return Buffer.from(await response.arrayBuffer())
  }

  post<T>(path: string, body?: unknown): Promise<T> {
    return this.request<T>("POST", path, body)
  }

  patch<T>(path: string, body: unknown): Promise<T> {
    return this.request<T>("PATCH", path, body)
  }

  put<T>(path: string, body: unknown): Promise<T> {
    return this.request<T>("PUT", path, body)
  }

  delete(path: string): Promise<void> {
    return this.request<void>("DELETE", path)
  }
}
