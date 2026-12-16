// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import Link from "next/link"
import { useState } from "react"
import { useMutation, useQueryClient } from "@tanstack/react-query"
import { useAuthQuery } from "@/hooks/useAuthQuery"
import { AlertCircle, Check } from "lucide-react"
import { Button } from "@/components/ui/button"
import { disconnectGoogleCalendar, getGoogleCalendarStatus } from "@/lib/api/scheduling"
import { DisconnectCalendarDialog } from "@/components/calendar/connect/DisconnectCalendarDialog"
import { CalendarReadProblem } from "@/components/calendar/CalendarReadProblem"
import { formatLastRead } from "@/components/calendar/calendarReadTime"
import { needsReconnect } from "@/hooks/useGoogleCalendarStatus"
import { useSessionWords } from "@/hooks/usePeopleTerm"
import { FollowCalendarSetting } from "./FollowCalendarSetting"
import { useBooksSessionsNamedInTitle } from "./NameBookingSetting"

const STATUS_QUERY_KEY = ["google-calendar", "status"]

/** Summary row in settings; the connect flow itself lives in the wizard. */
export function GoogleCalendarSettings() {
  const queryClient = useQueryClient()
  const visit = useSessionWords()
  const [disconnectError, setDisconnectError] = useState<string | null>(null)
  const [confirmingDisconnect, setConfirmingDisconnect] = useState(false)
  // Waits for sign-in, so a full page load of Settings never asks with no
  // token and shows "Not connected" for a connection that is there.
  const { data: status } = useAuthQuery({
    queryKey: STATUS_QUERY_KEY,
    queryFn: getGoogleCalendarStatus,
  })

  const booksNamedSessions = useBooksSessionsNamedInTitle()

  const disconnect = useMutation({
    mutationFn: disconnectGoogleCalendar,
    onMutate: () => setDisconnectError(null),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: STATUS_QUERY_KEY }),
    onError: (err) => setDisconnectError(err instanceof Error ? err.message : "Could not disconnect."),
  })

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between gap-4">
        <div className="text-sm">
          {status?.connected ? (
            <>
              <p className="flex items-center gap-2 font-medium text-neutral-900">
                <Check className="h-4 w-4 text-secondary-600" />
                {status.calendar_name ?? status.calendar_id ?? "Connected"}
              </p>
              <p className="mt-0.5 text-xs text-muted-foreground">
                {status.write_target === "primary"
                  ? "Your main calendar"
                  : `A separate calendar for Pablo ${visit.many}`}
              </p>
              {status.last_synced_at && (
                <p data-testid="calendar-last-read" className="mt-0.5 text-xs text-muted-foreground">
                  Last checked {formatLastRead(status.last_synced_at)}
                </p>
              )}
            </>
          ) : (
            <p className="text-muted-foreground">Not connected.</p>
          )}
        </div>
        <div className="flex items-center gap-2">
          <Link href="/dashboard/settings/calendar">
            <Button variant="outline" size="sm">
              {status?.connected ? "Manage" : "Set up"}
            </Button>
          </Link>
          {status?.connected && (
            <Button
              variant="ghost"
              size="sm"
              onClick={() => setConfirmingDisconnect(true)}
              disabled={disconnect.isPending}
            >
              {disconnect.isPending ? "Disconnecting..." : "Disconnect"}
            </Button>
          )}
        </div>
      </div>
      {/* A gone followed calendar is the follow setting's own line, with its
          picker; only a connection that needs connecting again is said here. */}
      {status?.connected && <CalendarReadProblem reconnectOnly />}
      {/* Hidden while the connection needs connecting again: its calendar
          list would fail for the same cause and say so a second time. */}
      {status?.connected && !needsReconnect(status) && (
        <FollowCalendarSetting
          followedCalendarId={status.follow_calendar_id ?? null}
          importGranted={Boolean(status.import_granted)}
          booksNamedSessions={booksNamedSessions}
          onChanged={() => queryClient.invalidateQueries({ queryKey: STATUS_QUERY_KEY })}
        />
      )}
      <DisconnectCalendarDialog
        open={confirmingDisconnect}
        onOpenChange={setConfirmingDisconnect}
        onConfirm={() => disconnect.mutate()}
      />
      {disconnectError && (
        <p className="flex items-center gap-1.5 text-xs text-red-600">
          <AlertCircle className="h-4 w-4" />
          {disconnectError}
        </p>
      )}
    </div>
  )
}
