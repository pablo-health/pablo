// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { redirect } from "next/navigation"
import { mockUser } from "@/lib/mockData"
import { getServerSession } from "@/lib/auth/server"
import { getCachedUserStatus } from "@/lib/api/users.server"
import { IS_DEV_MODE } from "@/lib/devMode"
import { TasksPanel } from "@/components/tasks/TasksPanel"
import { AwaitingReviewPanel } from "@/components/dashboard/AwaitingReviewPanel"
import { DashboardBanners } from "@/components/dashboard/DashboardBanners"
import { DashboardGreeting } from "@/components/dashboard/DashboardGreeting"
import { DashboardHomeSlot } from "@/components/dashboard/DashboardHomeSlot"
import { StaffLanding } from "@/components/dashboard/StaffLanding"
import { EstimatesDuePanel } from "@/components/dashboard/EstimatesDuePanel"
import { OperationalPanels } from "@/components/dashboard/OperationalPanels"
import { PracticeSection } from "@/components/dashboard/PracticeSection"
import { TodayPanel } from "@/components/dashboard/TodayPanel"
import { WeekPanel } from "@/components/dashboard/WeekPanel"
import { settingsItem, staffNavItems } from "@/components/layout/sidebarExtensions"

export default async function DashboardPage() {
  let user
  let isPlatformAdmin = false
  let isStaff = false
  let staffRoles: string[] | undefined

  if (IS_DEV_MODE) {
    user = mockUser
  } else {
    const session = await getServerSession()
    const claims = session?.claims
    user = {
      name: claims?.name || claims?.email,
      email: claims?.email,
      image: claims?.picture,
    }
    if (session?.token) {
      try {
        const status = await getCachedUserStatus(session.token)
        isPlatformAdmin = status.is_platform_admin
        isStaff = status.member_kind === "staff"
        staffRoles = status.practice_roles
        user = {
          name: status.name || user.name,
          email: status.email || user.email,
          image: claims?.picture,
        }
      } catch {
        // Layout already gates access on this call; fall through to clinician view.
      }
    }
  }

  // Home is clinical; a staff member lands on the first item their nav shows.
  if (isStaff) {
    if (staffNavItems(staffRoles).length === 0) redirect(settingsItem.href)
    return <StaffLanding />
  }

  return (
    <div className="space-y-6">
      <DashboardGreeting name={user?.name} />
      <DashboardHomeSlot />

      {isPlatformAdmin ? (
        <PlatformAdminPanel />
      ) : (
        <>
          <DashboardBanners />
          <AwaitingReviewPanel />
          <OperationalPanels>
            <TodayPanel />
            <EstimatesDuePanel />
            <PracticeSection />
            <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
              <WeekPanel />
              <TasksPanel />
            </div>
          </OperationalPanels>
        </>
      )}
    </div>
  )
}

function PlatformAdminPanel() {
  return (
    <div className="rounded-lg border border-neutral-200 bg-white p-6">
      <h2 className="text-xl font-display font-semibold text-neutral-900">
        Platform admin
      </h2>
      <p className="mt-2 text-neutral-600">
        You&rsquo;re signed in as a platform admin. Clinician panels (today,
        week, compliance) are hidden because they require BAA acceptance and
        access to clinical records. Use the admin navigation in the sidebar to
        manage users and platform settings.
      </p>
    </div>
  )
}
