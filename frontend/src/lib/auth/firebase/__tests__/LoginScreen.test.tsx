// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { useLayoutEffect } from "react"
import { act, render } from "@testing-library/react"

// A forced logout arrives on /login as a fresh page load. AuthProvider
// initializes Firebase in its own effect, and React runs this screen's
// effects first — so the stale-session cleanup must wait for auth loading
// to finish, or getFirebaseAuth() throws and the error boundary replaces
// the login screen.

const { authState, getFirebaseAuth, clearStaleSession, push, blockProps } = vi.hoisted(() => ({
  authState: { user: null as { uid: string } | null, loading: true },
  getFirebaseAuth: vi.fn(),
  clearStaleSession: vi.fn(),
  push: vi.fn(),
  blockProps: {} as Record<string, unknown>,
}))

vi.mock("next/navigation", () => ({ useRouter: () => ({ replace: vi.fn(), push }) }))
vi.mock("next/image", () => ({ default: () => null }))
vi.mock("@/lib/firebase", () => ({ getFirebaseAuth }))
vi.mock("../client", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../client")>()),
  clearStaleSession,
}))
vi.mock("@/lib/auth-context", () => ({ useAuth: () => authState }))
vi.mock("@/lib/firebaseAuthRecovery", () => ({
  installAuthRecovery: vi.fn(),
  consumeRecoveryNotice: () => false,
}))
vi.mock("@/components/auth", () => ({
  AuthCard: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  AuthFooter: () => null,
  AuthHeader: () => null,
  CredentialBlock: (props: { notice?: string }) => {
    Object.assign(blockProps, props)
    return <p>{props.notice}</p>
  },
}))
vi.mock("@/components/theme/ThemeSwitcher", () => ({ ThemeSwitcher: () => null }))

import { FirebaseLoginScreen } from "../LoginScreen"

const FIREBASE_AUTH = {}

describe("FirebaseLoginScreen forced-logout arrival", () => {
  beforeEach(() => {
    window.history.replaceState({}, "", "/login?reason=idle_timeout")
    authState.loading = true
    getFirebaseAuth.mockReset().mockImplementation(() => {
      throw new Error("Firebase not initialized.")
    })
    clearStaleSession.mockReset().mockResolvedValue(undefined)
  })

  afterEach(() => {
    window.history.replaceState({}, "", "/")
  })

  it("waits for Firebase to initialize before clearing the stale session", () => {
    const { rerender } = render(<FirebaseLoginScreen />)
    expect(clearStaleSession).not.toHaveBeenCalled()

    getFirebaseAuth.mockReturnValue(FIREBASE_AUTH)
    authState.loading = false
    rerender(<FirebaseLoginScreen />)

    expect(clearStaleSession).toHaveBeenCalledOnce()
    expect(clearStaleSession).toHaveBeenCalledWith(FIREBASE_AUTH)
    expect(window.location.pathname + window.location.search).toBe("/login")
  })

  // The dashboard sends a sign-in whose email belongs to another account here.
  // Without clearing the session, the still-valid sign-in bounces straight
  // back to the dashboard and loops.
  it("explains an account conflict and clears the session", () => {
    window.history.replaceState({}, "", "/login?reason=account_conflict")
    getFirebaseAuth.mockReturnValue(FIREBASE_AUTH)
    authState.loading = false

    const { getByText } = render(<FirebaseLoginScreen />)

    expect(getByText(/already linked to a different sign-in/)).toBeTruthy()
    expect(clearStaleSession).toHaveBeenCalledWith(FIREBASE_AUTH)
  })

  it("says a removed passkey signed the user out", () => {
    window.history.replaceState({}, "", "/login?reason=passkey_removed")
    getFirebaseAuth.mockReturnValue(FIREBASE_AUTH)
    authState.loading = false

    const { getByText } = render(<FirebaseLoginScreen />)

    expect(getByText("Passkey removed. Sign in again to continue.")).toBeTruthy()
    expect(clearStaleSession).toHaveBeenCalledWith(FIREBASE_AUTH)
  })
})

/** Stub `window.location` at the address it holds now, so `assign` can be observed. */
function stubLocation() {
  const assign = vi.fn()
  vi.stubGlobal("location", { ...window.location, assign })
  return assign
}

describe("FirebaseLoginScreen destination", () => {
  beforeEach(() => {
    authState.loading = false
    authState.user = null
    push.mockReset()
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(null)))
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    window.history.replaceState({}, "", "/")
  })

  const credential = {
    user: { getIdToken: vi.fn().mockResolvedValue("id-token"), refreshToken: "r" },
  }

  // Next renders the page a Link opens before it updates the address bar.
  function ArriveByLink({ to }: { to: string }) {
    useLayoutEffect(() => window.history.replaceState({}, "", to), [to])
    return null
  }

  it("goes where returnTo said when a link opened it and the address bar has since moved", async () => {
    window.history.replaceState({}, "", "/invite")
    render(
      <>
        <ArriveByLink to="/login?returnTo=%2Finvite" />
        <FirebaseLoginScreen />
      </>,
    )
    expect(blockProps.skipPasskeyStepUp).toBe(true)
    window.history.replaceState({}, "", "/invite")
    const assign = stubLocation()

    await (blockProps.onCredential as (c: unknown) => Promise<void>)(credential)

    expect(fetch).toHaveBeenCalledWith("/api/login", {
      method: "POST",
      headers: { Authorization: "Bearer id-token", "X-Firebase-Refresh-Token": "r" },
    })
    expect(assign).toHaveBeenLastCalledWith("/invite")
  })

  // The auth listener's own sync can fail first and surface the user anyway,
  // so the effect pushes a gated page with no cookie and lands back here.
  it("still reaches the destination after a dropped sync, past the effect's cookie-less push", async () => {
    window.history.replaceState({}, "", "/login")
    const fetchMock = vi
      .fn()
      .mockRejectedValueOnce(new TypeError("Failed to fetch"))
      .mockResolvedValueOnce(new Response(null))
    vi.stubGlobal("fetch", fetchMock)
    const assign = stubLocation()
    authState.user = { uid: "u1" }
    render(<FirebaseLoginScreen />)
    expect(push).toHaveBeenCalledWith("/dashboard")

    await act(() => (blockProps.onCredential as (c: unknown) => Promise<void>)(credential))

    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(assign).toHaveBeenCalledOnce()
    expect(assign).toHaveBeenCalledWith("/dashboard")
    expect(assign.mock.invocationCallOrder[0]).toBeGreaterThan(fetchMock.mock.invocationCallOrder[1])
  })

  it.each([
    ["gets no answer twice", () => vi.fn().mockRejectedValue(new TypeError("Failed to fetch"))],
    ["is refused", () => vi.fn().mockResolvedValue(new Response(null, { status: 401 }))],
  ])("fails the sign-in, going nowhere, when the cookie sync %s", async (_label, makeFetch) => {
    window.history.replaceState({}, "", "/login")
    vi.stubGlobal("fetch", makeFetch())
    const assign = stubLocation()
    render(<FirebaseLoginScreen />)

    await expect(
      (blockProps.onCredential as (c: unknown) => Promise<void>)(credential),
    ).rejects.toThrow()

    expect(assign).not.toHaveBeenCalled()
    expect(push).not.toHaveBeenCalled()
  })

  it("skips the passkey probe only on the way to an invitation", () => {
    window.history.replaceState({}, "", "/login?returnTo=%2Finvite")
    const { unmount } = render(<FirebaseLoginScreen />)
    expect(blockProps.skipPasskeyStepUp).toBe(true)
    unmount()

    window.history.replaceState({}, "", "/login?returnTo=%2Fclients")
    render(<FirebaseLoginScreen />)
    expect(blockProps.skipPasskeyStepUp).toBe(false)
  })

  it("opens in create-account mode when the link says signup=1", () => {
    render(
      <>
        <ArriveByLink to="/login?returnTo=%2Finvite&signup=1" />
        <FirebaseLoginScreen />
      </>,
    )
    expect(blockProps.signUp).toBe(true)
  })

  it("opens in sign-in mode without signup=1", () => {
    window.history.replaceState({}, "", "/login?returnTo=%2Finvite")
    render(<FirebaseLoginScreen />)
    expect(blockProps.signUp).toBe(false)
  })

  it("sends a sign-up's verification email to the invitation only on the way to one", () => {
    window.history.replaceState({}, "", "/login?returnTo=%2Finvite")
    const { unmount } = render(<FirebaseLoginScreen />)
    expect(blockProps.verifyEmailContinuePath).toBe("/invite")
    unmount()

    window.history.replaceState({}, "", "/login?returnTo=%2Fclients")
    render(<FirebaseLoginScreen />)
    expect(blockProps.verifyEmailContinuePath).toBeUndefined()
  })
})
