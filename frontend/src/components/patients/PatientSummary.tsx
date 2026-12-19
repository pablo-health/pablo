// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import type { ReactNode } from "react"
import { Calendar, ChevronDown, Phone, Mail } from "lucide-react"
import { Button } from "@/components/ui/button"
import { EligibilityBadge } from "@/components/insurance/EligibilityBadge"
import { AiConsentLine } from "@/components/patients/AiConsentLine"
import { AllergiesFact, ChartFacts } from "@/components/patients/ChartFacts"
import { useChartDetailsOpen } from "@/components/patients/chartDetailsPreference"
import { ImportOriginLine } from "@/components/patients/ImportOriginLine"
import { useAiConsent } from "@/hooks/useAiConsent"
import { usePatientCoverage } from "@/hooks/useCoverage"
import { usePatientBalance } from "@/hooks/usePayments"
import { formatBalanceLine } from "@/lib/paymentDisplay"
import type { PatientResponse } from "@/types/patients"
import { NUMERIC_DATE, formatCivilDate, formatDate } from "@/lib/dates"
import { useSessionWords } from "@/hooks/usePeopleTerm"

interface PatientSummaryProps {
  patient: PatientResponse
  /** The chart's actions, at the end of the pinned line. */
  actions?: ReactNode
  /** The rest of the overview, shown under the details card when it is open. */
  children?: ReactNode
}

const STATUS_BADGE_STYLES: Record<string, string> = {
  active: "bg-secondary-100 text-secondary-700",
  inactive: "bg-neutral-100 text-neutral-700",
  on_hold: "bg-yellow-100 text-yellow-700",
}

function formatSummaryDate(dateString: string | null): string {
  return dateString ? formatDate(dateString, NUMERIC_DATE) : "N/A"
}

function StatusBadge({ status }: { status: string }) {
  const style = STATUS_BADGE_STYLES[status] ?? STATUS_BADGE_STYLES.inactive
  return (
    <span className={`inline-flex px-3 py-1 text-sm font-medium rounded-full ${style}`}>
      {status.replace("_", " ")}
    </span>
  )
}

/** A chart with no first or no last name yet, such as one added from a
 * calendar event before the name was known. Editing the name clears it. */
export function NeedsNameBadge({ className = "" }: { className?: string }) {
  return (
    <span
      data-testid="needs-name"
      className={`inline-flex px-3 py-1 text-sm font-medium rounded-full border border-dashed border-neutral-300 text-neutral-600 ${className}`}
    >
      Needs full name
    </span>
  )
}

function BalanceBadge({ line }: { line: string }) {
  const owed = line.startsWith("Owes")
  return (
    <span
      data-testid="chart-balance"
      className={`inline-flex px-3 py-1 text-sm font-medium rounded-full ${
        owed ? "bg-amber-100 text-amber-800" : "bg-secondary-100 text-secondary-700"
      }`}
    >
      {line}
    </span>
  )
}

export function PatientSummary({ patient, actions, children }: PatientSummaryProps) {
  // The plan's last eligibility answer is on the chart itself, not only on the
  // Insurance tab. Nothing on file renders nothing: no plan is not a status.
  const { data: coverage } = usePatientCoverage(patient.id)
  const visit = useSessionWords()

  // What the client owes, for the same reason. A settled client shows no line;
  // `formatBalanceLine` also words the floor when the payer settles elsewhere.
  const { data: balance } = usePatientBalance(patient.id)
  const balanceLine = balance
    ? formatBalanceLine(balance.balance_cents, "usd", balance.outcome_known)
    : null

  // A decline goes on the pinned line: the session dialog's "Open chart" link
  // lands here folded, and the reason the session was refused must be in view.
  const { data: aiConsent } = useAiConsent(patient.id)
  const aiNotesDeclined = aiConsent?.current?.decision === "declined"

  const [open, toggleOpen] = useChartDetailsOpen()

  return (
    <>
      {/* Pinned while the section scrolls, so the client's name never leaves the screen.
          -top-6 cancels main's p-6: sticky top counts from the padding edge. */}
      <div className="sticky -top-6 z-20 -mx-6 bg-neutral-50 px-6 py-1" data-testid="chart-pinned">
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 rounded-xl border border-border bg-card px-4 py-1.5 text-sm text-neutral-700 shadow-sm">
          <h1 className="text-xl font-display font-bold text-neutral-900">
            {patient.first_name} {patient.last_name}
          </h1>
          <StatusBadge status={patient.status} />
          {patient.needs_name ? <NeedsNameBadge /> : null}
          <AllergiesFact patient={patient} />
          {aiNotesDeclined && <AiConsentLine patientId={patient.id} />}
          {patient.emergency_contact && (
            <div className="flex items-center gap-2" data-testid="chart-emergency-contact">
              <Phone className="w-4 h-4" />
              <span>
                <span className="font-semibold">Emergency contact:</span> {patient.emergency_contact}
              </span>
            </div>
          )}
          <Button
            variant="ghost"
            size="sm"
            className="ml-auto"
            aria-expanded={open}
            aria-controls="chart-details"
            onClick={toggleOpen}
            data-testid="chart-details-toggle"
          >
            Details
            <ChevronDown className={`h-4 w-4 transition-transform ${open ? "rotate-180" : ""}`} />
          </Button>
          {actions && (
            <div className="flex flex-wrap items-center gap-2" data-testid="chart-actions">
              {actions}
            </div>
          )}
        </div>
      </div>

      {open && (
        <div id="chart-details" className="space-y-6" data-testid="chart-details">
          <div className="card">
            <div className="mb-4 flex flex-wrap items-center gap-4">
              {coverage && <EligibilityBadge summary={coverage.eligibility} />}
              {balanceLine && <BalanceBadge line={balanceLine} />}
              {!aiNotesDeclined && <AiConsentLine patientId={patient.id} />}
            </div>
            {(patient.preferred_name || patient.pronouns) && (
              <p className="mb-4 text-neutral-700" data-testid="chart-name-and-pronouns">
                {[
                  patient.preferred_name ? `Goes by ${patient.preferred_name}` : null,
                  patient.pronouns,
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </p>
            )}

            <div className="grid grid-cols-1 md:grid-cols-2 gap-4 text-neutral-600">
              <div className="flex items-center gap-2">
                <Mail className="w-4 h-4" />
                <span>{patient.email || "No email provided"}</span>
              </div>
              <div className="flex items-center gap-2">
                <Phone className="w-4 h-4" />
                <span>{patient.phone || "No phone provided"}</span>
              </div>
              <div className="flex items-center gap-2">
                <Calendar className="w-4 h-4" />
                <span>
                  DOB: {patient.date_of_birth ? formatCivilDate(patient.date_of_birth, NUMERIC_DATE) : "N/A"}
                </span>
              </div>
              <div className="flex items-center gap-2">
                <Calendar className="w-4 h-4" />
                <span>Total {visit.Many}: {patient.session_count}</span>
              </div>
              <ChartFacts patient={patient} />
              {patient.last_session_date && (
                <div className="flex items-center gap-2">
                  <Calendar className="w-4 h-4" />
                  <span>Last {visit.One}: {formatSummaryDate(patient.last_session_date)}</span>
                </div>
              )}
              <ImportOriginLine patientId={patient.id} />
              {patient.next_session_date && (
                <div className="flex items-center gap-2">
                  <Calendar className="w-4 h-4" />
                  <span>Next {visit.One}: {formatSummaryDate(patient.next_session_date)}</span>
                </div>
              )}
            </div>
          </div>
          {children}
        </div>
      )}
    </>
  )
}
