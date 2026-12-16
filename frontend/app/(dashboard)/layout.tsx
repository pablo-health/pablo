// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { Sidebar } from "@/components/layout/Sidebar"
import { redirect } from "next/navigation"
import { mockUser } from "@/lib/mockData"
import { ApiError } from "@/lib/api/client"
import { getBAAStatus } from "@/lib/api/users"
import { getCachedUserStatus } from "@/lib/api/users.server"
import { getServerSession } from "@/lib/auth/server"
import { needsEmailVerification, VERIFY_EMAIL_PATH } from "@/lib/auth/emailVerification"
import { IS_DEV_MODE } from "@/lib/devMode"
import { getOnboardingSurface } from "@/lib/onboarding/surface"
import { firstIncompleteRequiredStep } from "@/lib/onboarding/types"
import { DashboardErrorBoundary } from "@/components/DashboardErrorBoundary"
import { IdleTimeout } from "@/components/IdleTimeout"
import { ThemeSync } from "@/components/theme/ThemeSync"
import { DraftNotices } from "@/components/sessions/DraftNotices"
import { UpdateNotice } from "@/components/layout/UpdateNotice"
import { errorCode } from "@/lib/errors/errorCode"
import { PRACTICE_HOLD_PATH, PRACTICE_ON_HOLD } from "@/lib/practiceHold"
import { PeopleTermProvider } from "@/hooks/usePeopleTerm"
import type { PeopleTerm } from "@/lib/peopleTerm"

export const dynamic = "force-dynamic"

const IS_OSS_EDITION = (process.env.PABLO_EDITION || "core") === "core"

export default async function DashboardLayout({
  children,
}: {
  children: React.ReactNode
}) {
  let user
  let token: string | undefined
  let isAdmin = false
  let isPracticeAdmin = false
  let peopleTerm: PeopleTerm | undefined

  if (IS_DEV_MODE) {
    user = mockUser
    isAdmin = true
  } else {
    const session = await getServerSession()
    if (!session) {
      redirect("/login")
    }

    const { claims } = session
    token = session.token

    // The API will not tie an unverified email to a practice, so every
    // practice request would fail and the dashboard would render empty.
    if (needsEmailVerification(claims)) {
      redirect(VERIFY_EMAIL_PATH)
    }

    // Check user status and MFA enrollment
    // Uses /api/users/me/status which does NOT require MFA (pre-enrollment check)
    // SECURITY: Fail-closed — any error blocks access
    // NOTE: redirect() throws NEXT_REDIRECT — must re-throw to avoid catch swallowing it
    try {
      const userStatus = await getCachedUserStatus(token)

      // Use backend user data for display (token claims may be stripped by auth edge)
      user = {
        name: userStatus.name || claims.name || claims.email,
        email: userStatus.email || claims.email,
        image: claims.picture,
      }
      isAdmin = userStatus.is_platform_admin
      isPracticeAdmin = userStatus.is_practice_admin === true
      peopleTerm = userStatus.people_term

      // Disabled users cannot access the platform
      if (userStatus.status === "disabled") {
        redirect("/login?error=account_disabled")
      }

      // Onboarding gate — route to the active surface's first incomplete
      // required step before the MFA safety-net below. For the default
      // surface this only fires when passkeys are enabled (its sole
      // required step); otherwise the surface is empty and vanilla
      // deployments fall straight through to /mfa-enrollment.
      if (firstIncompleteRequiredStep(getOnboardingSurface(), userStatus) !== null) {
        redirect("/onboarding")
      }

      // Enrollment history does not prove that the current session satisfied
      // MFA. Backend authorization remains the authoritative control.
      if (process.env.REQUIRE_MFA !== "false" && !userStatus.session_mfa_satisfied) {
        if (userStatus.has_passkey) {
          redirect("/mfa-step-up")
        }
        // No stored passkey is available for step-up.
        redirect("/mfa-enrollment")
      }
    } catch (error) {
      if (error && typeof error === "object" && "digest" in error) throw error
      console.error("Failed to check user status — blocking access:", errorCode(error))
      // A dead session (backend idle timeout / revoked token) must land on
      // /login carrying a reason: the auth cookie is still cryptographically
      // valid at this point (an RSC redirect can't clear it), and without
      // the reason param the middleware's "authenticated user on /login"
      // handling bounces the request straight back to /dashboard — an
      // endless valid-cookie/dead-session loop that looks like a logged-in
      // page. The login screen clears the stale client session itself.
      if (error instanceof ApiError && error.status === 401) {
        redirect(
          error.code === "IDLE_TIMEOUT"
            ? "/login?reason=idle_timeout"
            : "/login?reason=session_expired",
        )
      }
      // Same loop, different cause: the sign-in is valid but its email
      // already belongs to another account. Retrying cannot fix it, so land
      // on /login with the reason the login screen explains.
      if (error instanceof ApiError && error.code === "ACCOUNT_CONFLICT") {
        redirect("/login?reason=account_conflict")
      }
      // The API refused an unverified email that the session claims did not
      // flag (a cookie from before they carried it, or an issuer that omits
      // it). /login would bounce straight back here; verifying is the way out.
      if (error instanceof ApiError && error.code === "EMAIL_NOT_VERIFIED") {
        redirect(VERIFY_EMAIL_PATH)
      }
      // An operator has put the practice on hold: every API call answers so
      // until it is released, and the notice is the only page left to show.
      if (error instanceof ApiError && error.code === PRACTICE_ON_HOLD) {
        redirect(PRACTICE_HOLD_PATH)
      }
      redirect("/login")
    }

    // Check BAA acceptance status (managed editions only).
    // OSS self-hosters sign the BAA directly with Google Cloud, not in-app.
    // SECURITY: This is fail-closed - any error blocks access
    if (!IS_OSS_EDITION) {
      try {
        const baaStatus = await getBAAStatus(token)
        if (!baaStatus.accepted || baaStatus.version !== baaStatus.current_version) {
          redirect("/baa-acceptance")
        }
      } catch (error) {
        if (error && typeof error === "object" && "digest" in error) throw error
        console.error("Failed to check BAA status — blocking access:", errorCode(error))
        redirect("/baa-acceptance")
      }
    }
  }

  return (
    <PeopleTermProvider initialTerm={peopleTerm}>
      <div className="flex h-screen">
        <a
          href="#main-content"
          className="sr-only focus:not-sr-only focus:absolute focus:z-50 focus:top-4 focus:left-4 focus:bg-white focus:px-4 focus:py-2 focus:rounded-lg focus:shadow-lg focus:text-primary-700 focus:font-medium"
        >
          Skip to main content
        </a>
        <Sidebar isAdmin={isAdmin} user={user} />
        <div className="flex min-w-72 flex-1 flex-col">
          <main id="main-content" className="flex-1 overflow-y-auto p-6 bg-neutral-50">
            <UpdateNotice isPracticeAdmin={isPracticeAdmin} />
            <DashboardErrorBoundary>{children}</DashboardErrorBoundary>
          </main>
        </div>
        <IdleTimeout />
        <ThemeSync />
        <DraftNotices />
      </div>
    </PeopleTermProvider>
  )
}
