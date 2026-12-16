// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import Image from "next/image"
import Link from "next/link"
import { useMemo, useState } from "react"
import { AiNotesConsentScriptButton } from "@/components/sessions/AiNotesConsentScript"
import { PanelLoadError } from "@/components/support/PanelLoadError"
import { Button } from "@/components/ui/button"
import { useCompanionDevices } from "@/hooks/useCompanionDevices"
import { useDashboardSummary } from "@/hooks/useDashboard"
import { useUserTimeZone } from "@/hooks/usePreferences"
import { appointmentBadge } from "@/lib/appointmentBadge"
import { isCompanionAvailable } from "@/lib/companion"
import { formatTime } from "@/lib/dates"
import { useCompanionAccess } from "@/lib/companion.extensions"
import type { AppointmentResponse } from "@/types/scheduling"
import { ChartUpdatesWaitingLink, PeopleWithChartUpdates } from "./ChartUpdatesLinks"
import { CompanionGetDialog } from "./CompanionGetDialog"
import { StartSessionButton } from "./StartSessionButton"
import { TodayGroupRow } from "./TodayGroupRow"
import { useSessionWords } from "@/hooks/usePeopleTerm"

export function TodayPanel() {
  const timeZone = useUserTimeZone()
  const visit = useSessionWords()
  const { data, isLoading, isError, refetch } = useDashboardSummary()
  const [companionDialogOpen, setCompanionDialogOpen] = useState(false)
  // Smart detection: only consider the companion handoff on a platform that
  // can route the deep link, and only treat the user as "set up" once the
  // backend reports at least one enrolled install. An empty list (or a
  // backend without the endpoint) falls back to the Download affordance.
  // Per-account dimension folded in beside the platform one: a deployment
  // may configure recording per practice (companion.extensions.ts), and an
  // account without it should see no companion affordances at all.
  const companionAccess = useCompanionAccess()
  const platformSupported = isCompanionAvailable() && companionAccess
  const {
    data: devices,
    isError: devicesUnknown,
    refetch: refetchDevices,
  } = useCompanionDevices()
  const companionEnrolled = platformSupported && (devices?.length ?? 0) > 0
  // When the device check fails we cannot tell whether the app is installed,
  // so rows show neither Start nor Download; the footer offers a retry.
  const offerDownload = platformSupported && !devicesUnknown

  const lastVisitByPatient = useMemo(() => {
    const m = new Map<string, string | null>()
    for (const [pid, last] of Object.entries(data?.last_visit_by_patient ?? {})) {
      m.set(pid, last)
    }
    return m
  }, [data])

  // Appointments and group meetings in one list, in time order.
  const rows = useMemo(() => {
    const appointments = (data?.today_appointments ?? []).map((a) => ({
      key: a.id,
      at: new Date(a.start_at).getTime(),
      appointment: a,
    }))
    const groups = (data?.today_group_sessions ?? []).map((g) => ({
      key: g.id,
      at: new Date(g.start_at).getTime(),
      group: g,
    }))
    return [...appointments, ...groups].sort((a, b) => a.at - b.at)
  }, [data])

  return (
    <div className="card">
      <div className="flex items-start justify-between mb-4">
        <div>
          <h2 className="text-xl font-display font-semibold text-neutral-900">
            Today
          </h2>
          <p className="text-sm text-neutral-600 mt-1">
            {visit.Many} scheduled for {todayLabel(timeZone)}.
          </p>
          <PeopleWithChartUpdates count={data?.pending_chart_updates_total ?? 0} />
        </div>
        <div className="flex items-center gap-4">
          {/* Before recording is where the script is needed, and Today is
              where a session starts. Not for an account that cannot record. */}
          {companionAccess && <AiNotesConsentScriptButton />}
          <Link
            href="/dashboard/calendar"
            className="text-sm text-primary-700 hover:underline"
          >
            Open calendar
          </Link>
        </div>
      </div>

      {isLoading ? (
        <p className="text-sm text-neutral-500 py-6 text-center">Loading…</p>
      ) : isError && !data ? (
        // Without this a failed load fell through to "No sessions today".
        <PanelLoadError
          message={`Today’s ${visit.many} didn’t load.`}
          onRetry={() => void refetch()}
        />
      ) : rows.length === 0 ? (
        <EmptyDay />
      ) : (
        <>
          <ul className="divide-y divide-neutral-100">
            {rows.map((row) =>
              "group" in row ? (
                <TodayGroupRow key={row.key} session={row.group} timeZone={timeZone} />
              ) : (
                <AppointmentRow
                  key={row.key}
                  appointment={row.appointment}
                  lastVisit={lastVisitByPatient.get(row.appointment.patient_id) ?? null}
                  chartUpdates={
                    data?.pending_chart_updates_by_patient?.[row.appointment.patient_id] ?? 0
                  }
                  timeZone={timeZone}
                  companionEnrolled={companionEnrolled}
                  platformSupported={offerDownload}
                  onGetApp={() => setCompanionDialogOpen(true)}
                />
              ),
            )}
          </ul>
          {/* The footer shows on every PLATFORM (non-mac users get the
              "coming soon" dialog), but not to an account whose deployment
              policy says recording isn't theirs to set up. */}
          {companionAccess &&
            (devicesUnknown ? (
              <DeviceCheckFailedFooter onRetry={() => void refetchDevices()} />
            ) : (
              <CompanionFooter onGetApp={() => setCompanionDialogOpen(true)} />
            ))}
          <CompanionGetDialog
            open={companionDialogOpen}
            onOpenChange={setCompanionDialogOpen}
          />
        </>
      )}
    </div>
  )
}

interface AppointmentRowProps {
  appointment: AppointmentResponse
  lastVisit: string | null
  /** Chart updates waiting on this client's chart; 0 shows nothing. */
  chartUpdates: number
  timeZone: string
  /** The user has at least one enrolled companion install on a supported OS. */
  companionEnrolled: boolean
  /** This OS can route the handoff (gates the Download CTA visibility). */
  platformSupported: boolean
  onGetApp: () => void
}

function AppointmentRow({
  appointment,
  lastVisit,
  chartUpdates,
  timeZone,
  companionEnrolled,
  platformSupported,
  onGetApp,
}: AppointmentRowProps) {
  const start = new Date(appointment.start_at)
  const time = formatTime(start, { locale: "en-US", timeZone })
  const visit = useSessionWords()
  const badge = appointmentBadge(appointment, visit)
  // Only confirmed, not-yet-recorded appointments are launchable.
  const launchable =
    appointment.status === "confirmed" && !appointment.session_id
  const lastVisitLabel = formatLastVisit(lastVisit, appointment.start_at)

  return (
    <li className="flex items-center gap-3 py-3">
      <div className="w-20 shrink-0 font-mono text-sm text-neutral-700">
        {time}
      </div>
      <div className="flex-1 min-w-0">
        <p className="font-medium text-neutral-900 truncate">
          {appointment.title}
        </p>
        <p className="text-xs text-neutral-500 truncate">
          {appointment.duration_minutes} min · {appointment.session_type}
          {appointment.video_platform ? ` · ${appointment.video_platform}` : ""}
          {lastVisitLabel ? ` · ${lastVisitLabel}` : ""}
        </p>
        <ChartUpdatesWaitingLink patientId={appointment.patient_id} count={chartUpdates} />
      </div>
      {badge && (
        <span className={`text-xs px-2 py-0.5 rounded-full ${badge.cls}`}>
          {badge.label}
        </span>
      )}
      {appointment.session_id ? (
        <Button asChild size="sm" variant="outline">
          <Link href={`/dashboard/sessions/${appointment.session_id}`}>
            Open
          </Link>
        </Button>
      ) : launchable && companionEnrolled ? (
        <StartSessionButton
          appointmentId={appointment.id}
          patientId={appointment.patient_id}
        />
      ) : launchable && platformSupported ? (
        <Button size="sm" variant="outline" onClick={onGetApp}>
          Download Pablo Companion
        </Button>
      ) : null}
    </li>
  )
}

function CompanionFooter({ onGetApp }: { onGetApp: () => void }) {
  return (
    <p className="text-xs text-neutral-500 mt-3 pt-3 border-t border-neutral-100 text-center">
      Recording happens in the Pablo desktop app.{" "}
      <button
        type="button"
        onClick={onGetApp}
        className="text-primary-700 hover:underline"
      >
        Don&apos;t have it yet?
      </button>
    </p>
  )
}

function DeviceCheckFailedFooter({ onRetry }: { onRetry: () => void }) {
  return (
    <p className="text-xs text-neutral-500 mt-3 pt-3 border-t border-neutral-100 text-center">
      Couldn&apos;t check for the Pablo desktop app.{" "}
      <button
        type="button"
        onClick={onRetry}
        className="text-primary-700 hover:underline"
      >
        Try again
      </button>
    </p>
  )
}

function EmptyDay() {
  const visit = useSessionWords()
  return (
    <div className="flex flex-col items-center text-center py-6">
      <Image src="/pablo-rest.webp" alt="Pablo bear" width={72} height={72} />
      <p className="text-sm text-neutral-700 mt-3">
        No {visit.many} today. Enjoy the breathing room.
      </p>
    </div>
  )
}

// The query window is the browser's local day. Day *labels* and times
// follow the user's timezone preference (see todayLabel / AppointmentRow);
// these line up whenever the preference matches the browser zone, which is
// the default. A tz-aware window would only matter for a clinician viewing
// the dashboard from a different zone than their preference near midnight.
// "last visit 4w ago" — coarse-grained on purpose; therapists don't need
// exact day counts, just "is this someone I just saw or haven't seen in a
// while." Falls back to null when there's no prior visit (first session)
// or when the appointment is in the past relative to last_session_date
// (e.g. data churn after a cancellation).
export function formatLastVisit(
  lastSessionDate: string | null,
  appointmentStart: string,
): string | null {
  if (!lastSessionDate) return null
  const last = new Date(lastSessionDate).getTime()
  const ref = new Date(appointmentStart).getTime()
  const diffMs = ref - last
  if (diffMs <= 0) return null
  const days = Math.round(diffMs / (1000 * 60 * 60 * 24))
  if (days <= 1) return "last visit yesterday"
  if (days < 7) return `last visit ${days}d ago`
  const weeks = Math.round(days / 7)
  if (weeks < 8) return `last visit ${weeks}w ago`
  const months = Math.round(days / 30)
  return `last visit ${months}mo ago`
}

function todayLabel(timeZone: string): string {
  return new Date().toLocaleDateString("en-US", {
    weekday: "long",
    month: "long",
    day: "numeric",
    timeZone,
  })
}
