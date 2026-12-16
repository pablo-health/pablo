// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import Link from "next/link"
import { PanelLoadError } from "@/components/support/PanelLoadError"
import { useDashboardSummary } from "@/hooks/useDashboard"
import { useSessionWords } from "@/hooks/usePeopleTerm"

export function WeekPanel() {
  const { data, isLoading: sessionsLoading, isError, refetch } = useDashboardSummary()
  const visit = useSessionWords()

  const stats = {
    notesPending: data?.notes_pending_count ?? 0,
    transcriptionPending: data?.transcription_pending_count ?? 0,
    upcoming: data?.week_confirmed_count ?? 0,
  }

  return (
    <div className="card">
      <h2 className="text-xl font-display font-semibold text-neutral-900">
        This week
      </h2>
      <p className="text-sm text-neutral-600 mt-1 mb-4">
        Loose ends to tie before the weekend.
      </p>

      {isError && !data ? (
        // Without this a failed load showed every count as 0.
        <PanelLoadError
          message="This week’s numbers didn’t load."
          onRetry={() => void refetch()}
        />
      ) : (
        <ul className="space-y-2">
          <StatRow
            label="Notes awaiting your review"
            value={stats.notesPending}
            loading={sessionsLoading}
            href="/dashboard/sessions"
            urgent={stats.notesPending > 0}
          />
          <StatRow
            label="Transcripts still processing"
            value={stats.transcriptionPending}
            loading={sessionsLoading}
            href="/dashboard/sessions"
          />
          <StatRow
            label={`Upcoming ${visit.many}`}
            value={stats.upcoming}
            loading={false}
            href="/dashboard/calendar"
          />
        </ul>
      )}
    </div>
  )
}

interface StatRowProps {
  label: string
  value: number
  loading: boolean
  href: string
  urgent?: boolean
}

function StatRow({ label, value, loading, href, urgent }: StatRowProps) {
  const valueCls = urgent
    ? "text-primary-700 font-semibold"
    : "text-neutral-700 font-medium"
  return (
    <li>
      <Link
        href={href}
        className="flex items-center justify-between rounded-md px-3 py-2 -mx-3 hover:bg-neutral-50 transition-colors"
      >
        <span className="text-sm text-neutral-700">{label}</span>
        <span className={`text-lg ${valueCls}`}>
          {loading ? "—" : value}
        </span>
      </Link>
    </li>
  )
}
