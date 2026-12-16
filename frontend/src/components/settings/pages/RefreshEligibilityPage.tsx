// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

/**
 * Billing > Refresh eligibility. Checks every active client's plan at once,
 * then lists who to contact, grouped by what to do. The report appears only
 * once every pass of the run is done; until then the page shows each pass's
 * progress. In-app only: the report is not exported, printed or sent.
 */

import Link from "next/link"
import { Loader2 } from "lucide-react"
import { useQueryClient } from "@tanstack/react-query"
import { Button } from "@/components/ui/button"
import { ApiError } from "@/lib/api/client"
import {
  isRunOpen,
  type RefreshReport,
  type RefreshReportPayer,
  type RefreshReportGroup,
  type RefreshRun,
} from "@/lib/api/eligibilityRefresh"
import { usePeopleTerm } from "@/hooks/usePeopleTerm"
import { sayPeople } from "@/lib/peopleTerm"
import { SettingsCard } from "../ui"
import { PracticeAdminAccessNote, usePracticeAdminAccess } from "../practiceAdminAccess"
import {
  GROUP_HEADINGS,
  PASS_LABELS,
  actionText,
  alsoText,
  answeredByText,
  payerFacts,
} from "../eligibilityRefresh/reportCopy"
import {
  refreshKeys,
  useLatestRefreshRun,
  useRefreshReport,
  useStartRefreshRun,
} from "../eligibilityRefresh/useEligibilityRefresh"

const GROUPS = Object.keys(GROUP_HEADINGS) as RefreshReportGroup[]

function day(iso: string): string {
  return new Date(iso).toLocaleDateString()
}

function Progress({ run }: { run: RefreshRun }) {
  return (
    <div role="status" data-testid="refresh-progress" className="space-y-1 text-sm">
      <p className="flex items-center gap-2 text-foreground">
        <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
        Checking plans. The report appears when every check is back. You can leave this page.
      </p>
      <ul className="text-muted-foreground">
        {run.passes.map((p) => (
          <li key={p.ordinal}>
            {PASS_LABELS[p.pass_kind]}: {p.check_count - p.pending} of {p.check_count} answered
          </li>
        ))}
      </ul>
    </div>
  )
}

function PayerPanel({ payer }: { payer: RefreshReportPayer }) {
  if (!payer.profile) return null
  return (
    <section data-testid="payer-profile" className="rounded-md border border-border p-3">
      <h4 className="text-sm font-semibold text-foreground">
        What we know about this payer: {payer.name}
      </h4>
      <ul className="mt-1 space-y-0.5 text-xs text-muted-foreground">
        {payerFacts(payer.profile).map((fact) => (
          <li key={fact}>{fact}</li>
        ))}
      </ul>
    </section>
  )
}

function Report({ report, stopped }: { report: RefreshReport; stopped: boolean }) {
  const people = usePeopleTerm()
  return (
    <div data-testid="refresh-report" className="space-y-5">
      <p className="text-sm text-foreground">
        Started {day(report.started_at)}. {report.clients_checked}{" "}
        {report.clients_checked === 1 ? people.one : people.many} checked, {report.check_count}{" "}
        {report.check_count === 1 ? "check" : "checks"} sent. {report.needs_action} to contact.
      </p>
      {stopped && (
        <p className="text-sm text-muted-foreground">
          This refresh stopped before every check came back.
        </p>
      )}
      {GROUPS.map((group) => {
        const rows = report.rows.filter((r) => r.group === group)
        if (!rows.length) return null
        return (
          <section key={group} data-testid={`refresh-group-${group}`}>
            <h3 className="text-sm font-semibold text-foreground">
              {GROUP_HEADINGS[group]} ({rows.length})
            </h3>
            <ul className="mt-1 divide-y divide-border">
              {rows.map((row) => (
                <li key={row.patient_id} className="py-2 text-sm" data-testid="refresh-row">
                  <Link
                    href={`/dashboard/patients/${row.patient_id}`}
                    className="font-medium text-foreground underline underline-offset-2"
                  >
                    {row.first_name} {row.last_name}
                  </Link>
                  <p className="text-foreground">{sayPeople(actionText(row), people)}</p>
                  {[answeredByText(row), alsoText(row)].filter(Boolean).map((line) => (
                    <p key={line} className="text-xs text-muted-foreground">
                      {line}
                    </p>
                  ))}
                </li>
              ))}
            </ul>
          </section>
        )
      })}
      {report.payers.map((payer) => (
        <PayerPanel key={payer.payer_id} payer={payer} />
      ))}
    </div>
  )
}

export function RefreshEligibilityPage() {
  const people = usePeopleTerm()
  const queryClient = useQueryClient()
  const { canEdit, note } = usePracticeAdminAccess()
  const latest = useLatestRefreshRun(canEdit)
  const run = latest.data
  const report = useRefreshReport(run)
  const start = useStartRefreshRun()
  const open = isRunOpen(run)

  function handleStart() {
    start.mutate(undefined, {
      // A run another admin started is the usual 409; show it.
      onError: () => void queryClient.invalidateQueries({ queryKey: refreshKeys.latest }),
    })
  }

  const error =
    start.error instanceof ApiError && start.error.message
      ? start.error.message
      : start.error
        ? "Something went wrong. Please try again."
        : null

  return (
    <SettingsCard
      title="Refresh eligibility"
      description={`Check the plan on file for every active ${people.one} at once, then see who to contact. A check tells you what the payer knew when it was asked; it is not a promise to pay.`}
    >
      {note ? (
        <PracticeAdminAccessNote note={note} />
      ) : (
        <div className="space-y-4">
          <Button onClick={handleStart} disabled={!canEdit || open || start.isPending}>
            {start.isPending && <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />}
            Refresh eligibility
          </Button>
          {error && (
            <p role="alert" className="text-sm text-destructive">
              {error}
            </p>
          )}
          {run && open && <Progress run={run} />}
          {report.data && !open && (
            <Report report={report.data} stopped={run?.status === "failed"} />
          )}
        </div>
      )}
    </SettingsCard>
  )
}
