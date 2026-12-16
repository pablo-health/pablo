// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { Plus } from "lucide-react"
import { useState } from "react"
import { Button } from "@/components/ui/button"
import { usePanelApplications } from "@/hooks/useCredentialingChecklist"
import { usePreferences } from "@/hooks/usePreferences"
import { formatDate } from "@/lib/dates"
import type { PanelApplication, PanelApplicationStatus } from "@/types/credentialing"
import { PanelApplicationForm } from "./PanelApplicationForm"
import { RequestReceived } from "./RequestReceived"
import { STATUS_LABELS, isSettled } from "./panelStatus"

/**
 * Her insurance applications, grouped by whose move it is.
 *
 * What needs her leads: a payer's request on a row filed for her, or her own
 * follow-up date arriving. Then the ones she is tracking, then the ones Pablo
 * is carrying, then the finished ones. Which rows "need you" is the API's
 * call (`needs_you`), so the count and the groups cannot disagree.
 *
 * Only rows she filed have an Update control. A row filed for her is
 * read-only: she is not the source of what it records.
 */
export function PanelApplications() {
  const { data, isLoading, isError } = usePanelApplications()
  // Whether she ASKED for help, the only way to tell an empty board apart
  // from one belonging to someone who has not begun.
  const { data: preferences } = usePreferences()
  const [editing, setEditing] = useState<PanelApplication | "new" | null>(null)

  if (isLoading) {
    return <p className="text-sm text-muted-foreground">Loading…</p>
  }

  // A failure has to say so rather than render as "nothing to do" — the two
  // look identical and only one of them means she can stop thinking about it.
  if (isError || !data) {
    return (
      <p className="text-sm text-muted-foreground">
        We couldn&rsquo;t load your applications just now. Nothing is lost; try
        again in a moment.
      </p>
    )
  }

  // Undefined is not "she never asked": wait rather than show the wrong card.
  if (data.data.length === 0 && preferences === undefined) return null

  const form = (
    <PanelApplicationForm
      open={editing !== null}
      onOpenChange={(open) => !open && setEditing(null)}
      application={editing === "new" || editing === null ? undefined : editing}
    />
  )
  const addButton = (
    <Button type="button" onClick={() => setEditing("new")}>
      <Plus aria-hidden="true" />
      Add an application
    </Button>
  )

  if (data.data.length === 0 && !preferences?.billing_setup_wants_credentialing) {
    return (
      <section className="space-y-3 rounded-xl border border-border bg-card p-6">
        <h3 className="font-display text-lg font-semibold text-neutral-900">
          Applied to a panel already?
        </h3>
        <p className="max-w-xl text-sm text-neutral-600">
          Add it here with a follow-up date, and it comes back to the top of
          your list when it&rsquo;s time to check in.
        </p>
        {addButton}
        {form}
      </section>
    )
  }

  // The API has already ordered the rows; this only splits them, and never
  // reorders within a group.
  const needsYou = data.data.filter((app) => app.needs_you)
  const rest = data.data.filter((app) => !app.needs_you)
  const tracking = rest.filter((app) => app.filed_by === "clinician" && !isSettled(app.status))
  const carrying = rest.filter((app) => app.filed_by === "operator" && !isSettled(app.status))
  const finished = rest.filter((app) => isSettled(app.status))
  const onEdit = (app: PanelApplication) => setEditing(app)

  return (
    <div className="space-y-8">
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div className="space-y-1">
          <h2 className="font-display text-xl font-semibold text-neutral-900">
            Your insurance applications
          </h2>
          <p className="text-sm text-neutral-600">
            Everything you&rsquo;ve applied for, and whose move it is.
          </p>
        </div>
        {addButton}
      </header>

      {data.data.length === 0 ? (
        <RequestReceived />
      ) : (
        <>
          <section className="space-y-3">
            <h3 className="font-display text-lg font-semibold text-neutral-900">
              {data.needs_you === 0
                ? "Nothing needs you right now"
                : `${data.needs_you} ${data.needs_you === 1 ? "thing needs" : "things need"} you`}
            </h3>
            {needsYou.length === 0
              ? carrying.length > 0 && (
                  <p className="text-sm text-neutral-600">
                    We&rsquo;ll come to you when a payer asks for something only
                    you can give &mdash; a signature, a document, a date. Until
                    then there is nothing here for you to do.
                  </p>
                )
              : (
                <ApplicationList applications={needsYou} highlight onEdit={onEdit} />
              )}
          </section>
          <Group title="What you’re tracking" applications={tracking} onEdit={onEdit} />
          <Group title="What Pablo is carrying" applications={carrying} onEdit={onEdit} />
          <Group title="Finished" applications={finished} onEdit={onEdit} />
        </>
      )}
      {form}
    </div>
  )
}

function Group({
  title,
  applications,
  onEdit,
}: {
  title: string
  applications: PanelApplication[]
  onEdit: (app: PanelApplication) => void
}) {
  if (applications.length === 0) return null
  return (
    <section className="space-y-3">
      <h3 className="font-display text-lg font-semibold text-neutral-900">{title}</h3>
      <ApplicationList applications={applications} onEdit={onEdit} />
    </section>
  )
}

function ApplicationList({
  applications,
  highlight = false,
  onEdit,
}: {
  applications: PanelApplication[]
  highlight?: boolean
  onEdit: (app: PanelApplication) => void
}) {
  return (
    <ul className="space-y-3">
      {applications.map((app) => (
        <ApplicationRow key={app.id} application={app} highlight={highlight} onEdit={onEdit} />
      ))}
    </ul>
  )
}

function ApplicationRow({
  application,
  highlight,
  onEdit,
}: {
  application: PanelApplication
  highlight: boolean
  onEdit: (app: PanelApplication) => void
}) {
  const hers = application.filed_by === "clinician"
  const payer = application.payer_name ?? "An insurer no longer in your payers"
  const message = rowMessage(application, payer)
  return (
    <li
      className={`rounded-lg border p-4 ${
        highlight ? "border-honey-300 bg-honey-50/50" : "border-border"
      }`}
    >
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <span className="font-medium text-neutral-900">{payer}</span>
        <span className="text-sm text-muted-foreground">{statusLine(application)}</span>
      </div>

      {message && <p className="mt-2 text-sm text-neutral-700">{message}</p>}

      <div className="mt-2 flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
        <p className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
          {detailParts(application).map((part) => (
            <span key={part}>{part}</span>
          ))}
        </p>
        {hers && (
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() => onEdit(application)}
            aria-label={`Update ${payer}`}
          >
            Update
          </Button>
        )}
      </div>
    </li>
  )
}

function statusLine(application: PanelApplication): string {
  if (application.status === "effective" && application.effective_at) {
    return `In network since ${formatDate(application.effective_at, SHORT_DATE)}`
  }
  return STATUS_LABELS[application.status]
}

/**
 * The sentence under the name, when there is one worth saying.
 *
 * On a row filed for her, `awaiting` is written for her and shown verbatim.
 * On her own row, it is her follow-up date once it has arrived.
 */
function rowMessage(application: PanelApplication, payer: string): string | null {
  if (application.filed_by === "operator") {
    return application.needs_you ? application.awaiting : null
  }
  if (application.needs_you && application.due_at) {
    return `Your follow-up date was ${formatDate(application.due_at, SHORT_DATE)}. Time to check in with ${payer}.`
  }
  return null
}

/**
 * Who filed it, their reference, how long it has been with them, and on her
 * own rows the follow-up date still to come.
 *
 * A deadline on a row filed for her leads the line: an unanswered payer
 * request kills an application when its window closes.
 */
function detailParts(application: PanelApplication): string[] {
  const settled = isSettled(application.status)
  const parts: string[] = []
  if (application.filed_by === "operator" && application.due_at && !settled) {
    parts.push(`Needed by ${formatDate(application.due_at)}`)
  }
  parts.push(application.filed_by === "clinician" ? "You filed this" : "Filed by Pablo")
  if (application.reference) parts.push(`Reference ${application.reference}`)
  const filed = settled ? null : filedLine(application)
  if (filed) parts.push(filed)
  if (
    application.filed_by === "clinician" &&
    application.due_at &&
    !application.needs_you &&
    !settled
  ) {
    parts.push(`Follow up ${formatDate(application.due_at, SHORT_DATE)}`)
  }
  return parts
}

/** Null when the status says filed but no past filing date was given. */
function filedLine(application: PanelApplication): string | null {
  const days = application.days_since_submitted
  if (days === null) return UNFILED.has(application.status) ? "Not filed yet" : null
  if (days < 0) return null
  if (days < 1) return "Filed today"
  return `Filed ${days} ${days === 1 ? "day" : "days"} ago`
}

const UNFILED: ReadonlySet<PanelApplicationStatus> = new Set(["researching", "caqh_ready"])

const SHORT_DATE: Intl.DateTimeFormatOptions = { month: "short", day: "numeric" }
