// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

/**
 * Firebase implementation of the `/login` surface. Credential acquisition
 * (email/password, Google, passkey, MFA, verification) lives in the shared
 * `CredentialBlock`; this host owns what comes after a credential resolves —
 * seeding the session cookie and routing to the dashboard — plus the branded
 * chrome, forced-logout notices, and the setup-token prefill. Rendered
 * through `getAuthSurfaces().LoginScreen`; the `/login` route is a thin
 * shell that picks this per the active provider.
 */

import { useState, useEffect } from "react"
import Image from "next/image"
import { useRouter } from "next/navigation"
import type { UserCredential } from "firebase/auth"
import { getFirebaseAuth } from "@/lib/firebase"
import { clearStaleSession, postSessionSync } from "./client"
import { useAuth } from "@/lib/auth-context"
import { safeReturnTo } from "@/lib/auth/returnTo"
import {
  consumeRecoveryNotice,
  installAuthRecovery,
} from "@/lib/firebaseAuthRecovery"
import {
  AuthCard,
  AuthFooter,
  AuthHeader,
  CredentialBlock,
} from "@/components/auth"
import { LoginBrandPanelExtension } from "@/components/auth/loginBrandPanel.extensions"
import { LoginTopMessageExtension } from "@/components/auth/loginTopMessage.extensions"
import { ThemeSwitcher } from "@/components/theme/ThemeSwitcher"
import { errorCode } from "@/lib/errors/errorCode"

function getUrlParam(name: string): string {
  if (typeof window === "undefined") return ""
  const params = new URLSearchParams(window.location.search)
  return params.get(name) || ""
}

/**
 * Back to the page a forced logout interrupted, or the dashboard when there is
 * nothing to return to. Validation lives in `safeReturnTo` — shared with the
 * MFA enrolment form, which resolves the same parameter one step later.
 */
function postLoginDestination(): string {
  return safeReturnTo(getUrlParam("returnTo"))
}

const INVITE_PATH = "/invite"

// A deployment can lay out the wide-screen panel its own way; see the slot.
const BrandPanel = LoginBrandPanelExtension ?? LoginBrandPanel
// And may put a message at the top of the form, at every width; see the slot.
const TopMessage = LoginTopMessageExtension

export function FirebaseLoginScreen() {
  const router = useRouter()
  const { user, loading: authLoading } = useAuth()

  const [email, setEmail] = useState("")
  const [isSignUp, setIsSignUp] = useState(false)
  // Read once, after mount: a client-side link to /login renders this before
  // the address bar changes, and the address bar moves on before finishLogin.
  const [destination, setDestination] = useState<string | null>(null)
  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setDestination(postLoginDestination())
    // signup=1 (from an invitation) opens the create-account form; read here for the same reason.
    if (getUrlParam("signup") === "1") setIsSignUp(true)
  }, [])

  // Whether this mount was reached via a forced logout — an idle timeout, or a
  // session whose token expired/was revoked. Captured synchronously (before the
  // effect below strips the param) so the "already authenticated → /dashboard"
  // redirect can't bounce a restored-but-stale session straight back into the
  // 401 loop.
  const [forcedLogoutReason] = useState(() => getUrlParam("reason"))
  const cameFromForcedLogout =
    forcedLogoutReason === "idle_timeout" ||
    forcedLogoutReason === "session_expired" ||
    forcedLogoutReason === "account_conflict" ||
    forcedLogoutReason === "passkey_removed"

  // Message surfaced in the credential block's error slot. Seeded with the
  // forced-logout notice, which is knowable at first render.
  const [notice, setNotice] = useState(() => {
    if (!cameFromForcedLogout) return ""
    if (forcedLogoutReason === "idle_timeout") return "You were signed out due to inactivity."
    if (forcedLogoutReason === "passkey_removed") return "Passkey removed. Sign in again to continue."
    if (forcedLogoutReason === "account_conflict") {
      return "This email is already linked to a different sign-in. Contact your administrator to restore access."
    }
    // session-term-ok: the sign-in session
    return "Your session expired. Please sign in again."
  })

  // Clean up after a forced logout: strip the reason param and clear the
  // stale session. Waits for auth to finish loading: AuthProvider initializes
  // Firebase in its own effect, which React runs after this child's, so on a
  // fresh page load — exactly how a forced logout arrives — getFirebaseAuth()
  // would otherwise throw and take the whole page down.
  useEffect(() => {
    if (!cameFromForcedLogout || authLoading) return
    window.history.replaceState({}, "", "/login")
    // Backstop: the logout path already wipes the persisted session, but clear
    // again here in case that raced or was bypassed. Otherwise a session the
    // SDK re-hydrates on this page would auto-redirect to the dashboard and
    // re-trip the same 401. Forces a fresh sign-in.
    void clearStaleSession(getFirebaseAuth())
  }, [cameFromForcedLogout, authLoading])

  // Arm the Firebase Auth stuck-state recovery and surface a one-line
  // notice if the last attempt was auto-recovered. THERAPY-n1n6.
  useEffect(() => {
    installAuthRecovery()
    // The recovery flag is a consume-once external read (it clears on read),
    // so it can't move into a render-time initializer.
    if (consumeRecoveryNotice()) {
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setNotice(
        "We cleared a stuck sign-in state from a previous attempt. Please try signing in again."
      )
    }
  }, [])

  // Exchange setup token from marketing signup to pre-fill email
  useEffect(() => {
    const setupToken = getUrlParam("setup")
    if (!setupToken) return

    // Clean the URL immediately so the token isn't in browser history
    window.history.replaceState({}, "", "/login")

    fetch("/api/auth/exchange-setup-token", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token: setupToken }),
    })
      .then(res => res.json())
      .then(data => {
        if (data.email) {
          setEmail(data.email)
          setIsSignUp(true)
          // Override browser autofill by setting DOM value directly after a tick
          setTimeout(() => {
            const emailEl = document.getElementById("email") as HTMLInputElement | null
            if (emailEl) emailEl.value = data.email
            document.getElementById("password")?.focus()
          }, 200)
        }
      })
      .catch((err) => {
        // Token expired or invalid — user types email manually. Logged so
        // backend exchange failures (e.g. the tenant-isolation trigger fires
        // on /api/auth/exchange-setup-token) surface in the user's console.
        console.error("exchange-setup-token failed:", errorCode(err))
      })
  }, [])

  // Redirect to dashboard when already authenticated (but not during signup
  // flow — including its verify-email step, which keeps isSignUp true — and
  // not when we arrived here from a forced logout: that session is stale and
  // being cleared; bouncing back would re-enter the 401 loop). A genuine
  // re-login navigates via finishLogin(), not this effect.
  useEffect(() => {
    if (destination && user && !authLoading && !isSignUp && !cameFromForcedLogout) {
      router.push(destination)
    }
  }, [user, authLoading, router, isSignUp, cameFromForcedLogout, destination])

  const finishLogin = async (credential: UserCredential) => {
    const idToken = await credential.user.getIdToken()
    // The server starts the session from the refresh token, and refuses a
    // login without one. Without the cookie every gated page bounces back
    // here, so a failed sync is a failed sign-in: the block shows its error.
    const response = await postSessionSync(idToken, credential.user.refreshToken)
    if (!response.ok) throw new Error(`Session cookie sync refused: ${response.status}`)
    // Back to the page the logout interrupted, not unconditionally to the
    // dashboard. Safe even when we arrived here from a forced logout: unlike
    // the "already authenticated" effect above — which fires on a session that
    // may still be the stale one being cleared — this runs only after a
    // credential has actually resolved, so the session behind it is fresh.
    // A full load: the router can hold a redirect to /login cached before the
    // cookie existed, and Next's refresh() keeps its route entries.
    window.location.assign(destination ?? postLoginDestination())
  }

  return (
    <CredentialBlock
      onCredential={finishLogin}
      // The probe's status read would place a new account in a practice
      // before the invitation it came to accept can.
      skipPasskeyStepUp={destination === INVITE_PATH}
      // Verifying in a new tab must land on the invitation, not the dashboard,
      // whose first request would place the account first.
      verifyEmailContinuePath={destination === INVITE_PATH ? INVITE_PATH : undefined}
      email={email}
      onEmailChange={setEmail}
      showLastUsed
      showAuthReset
      notice={notice}
      signUp={isSignUp}
      onSignUpChange={setIsSignUp}
      renderShell={(form) => (
        <AuthCard brandPanel={<BrandPanel />}>
          {TopMessage && <TopMessage />}

          <div className="mb-6 flex flex-col items-center gap-2 lg:hidden">
            <div className="flex items-center gap-2.5">
              <Image src="/pablo-login.webp" alt="" width={44} height={44} className="object-contain" />
              <span className="font-display text-2xl font-bold text-primary-600">Pablo</span>
            </div>
            <span className="font-display text-sm italic text-neutral-500">Pablo&apos;s got it.</span>
          </div>

          <AuthHeader
            title={isSignUp ? "Create your account" : "Welcome back"}
            titleSize="4xl"
            titleColor="foreground"
          />

          {form}

          <AuthFooter />

          {/* Brand panel (with the theme picker) is hidden on mobile, so offer it here. */}
          <div className="mt-6 flex justify-center lg:hidden">
            <div className="flex flex-col items-center gap-2">
              <span className="text-[0.6875rem] font-semibold uppercase tracking-[0.09em] text-neutral-500">
                Theme
              </span>
              <ThemeSwitcher />
            </div>
          </div>
        </AuthCard>
      )}
    />
  )
}

/**
 * Brand, not pitch: everyone who reaches this screen already uses Pablo or has
 * just signed up from pablo.health, and self-hosted installs show it too, so
 * the selling lives on the marketing site. The panel keeps the name, the bear,
 * the tagline and the theme picker.
 */
function LoginBrandPanel() {
  return (
    <>
      <div>
        <span className="font-display text-3xl font-bold">Pablo</span>
        <p
          className="mt-3 font-display text-2xl italic"
          style={{ color: "var(--brand-panel-accent)" }}
        >
          Pablo&apos;s got it.
        </p>
        <div className="mt-8 flex flex-col gap-2">
          <span className="text-[0.6875rem] font-semibold uppercase tracking-[0.09em] text-brand-panel-muted">
            Theme
          </span>
          <ThemeSwitcher />
        </div>
      </div>
      <div className="flex flex-1 items-center justify-center py-8">
        <Image
          src="/pablo-login.webp"
          alt="Pablo, the friendly bear in a tie"
          width={240}
          height={240}
          priority
          className="drop-shadow-2xl"
        />
      </div>
    </>
  )
}
