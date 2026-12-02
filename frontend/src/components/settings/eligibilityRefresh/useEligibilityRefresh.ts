// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

/**
 * The newest refresh run, polled while it is open, and its report once it
 * has settled.
 */

import { useAuthMutation, useAuthQuery } from "@/hooks/useAuthQuery"
import { pollingOptions } from "@/lib/query/polling"
import {
  getLatestRefreshRun,
  getRefreshReport,
  isRunOpen,
  startRefreshRun,
  type RefreshReport,
  type RefreshRun,
} from "@/lib/api/eligibilityRefresh"

export const refreshKeys = {
  latest: ["eligibilityRefresh", "latest"] as const,
  report: (runId: string) => ["eligibilityRefresh", "report", runId] as const,
}

/** Passes take minutes to hours; a poll every 30 s, for at most 2 hours on one page. */
const POLL_MS = 30_000
const POLL_LIMIT = 240

export function useLatestRefreshRun(enabled = true) {
  return useAuthQuery<RefreshRun | null>(
    pollingOptions(
      { queryKey: refreshKeys.latest, queryFn: () => getLatestRefreshRun(), enabled },
      (query) =>
        isRunOpen(query.state.data) && query.state.dataUpdateCount <= POLL_LIMIT ? POLL_MS : false,
    ),
  )
}

export function useRefreshReport(run: RefreshRun | null | undefined) {
  const ready = !!run && !isRunOpen(run)
  return useAuthQuery<RefreshReport>({
    queryKey: refreshKeys.report(run?.id ?? "none"),
    queryFn: () => getRefreshReport(run!.id),
    enabled: ready,
  })
}

export function useStartRefreshRun() {
  return useAuthMutation<RefreshRun>({
    mutationFn: () => startRefreshRun(),
    onSuccess: (run, _vars, queryClient) => queryClient.setQueryData(refreshKeys.latest, run),
  })
}
