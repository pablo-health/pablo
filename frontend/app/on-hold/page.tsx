// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Practice on hold.
 *
 * While an operator holds a practice, its members' API calls answer 403
 * `PRACTICE_ON_HOLD`, and the dashboard layout and the API client send them
 * here. Outside the dashboard layout for the same reason as /verify-email:
 * the layout redirects here, so nesting it there would loop.
 */

import { redirect } from "next/navigation"
import { ApiError } from "@/lib/api/client"
import { fetchPracticeHold } from "@/lib/api/practiceHold"
import { getServerSession } from "@/lib/auth/server"
import { IS_DEV_MODE } from "@/lib/devMode"
import { PracticeHoldNotice } from "@/components/practiceHold/PracticeHoldNotice"

export const dynamic = "force-dynamic"

export default async function PracticeHoldPage() {
  if (IS_DEV_MODE) {
    redirect("/dashboard")
  }
  const session = await getServerSession()
  if (!session) {
    redirect("/login")
  }

  let hold
  try {
    hold = await fetchPracticeHold(session.token)
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      redirect("/login?reason=session_expired")
    }
    // Not back to the dashboard: its layout would send this session here again.
    throw error
  }
  const message = hold.on_hold ? hold.message : null
  if (message === null) {
    redirect("/dashboard")
  }

  return (
    <div className="min-h-screen bg-gradient-to-br from-primary-50 via-neutral-50 to-secondary-50 p-6">
      <div className="mx-auto max-w-md pt-16">
        <PracticeHoldNotice message={message} verification={hold.verification} />
      </div>
    </div>
  )
}
