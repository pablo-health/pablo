// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { useEffect, type ReactNode } from "react"
import Link from "next/link"
import { FileText } from "lucide-react"
import { ChartUpdatesWaiting } from "@/components/notes/chartUpdates/ChartUpdatesWaiting"
import { Skeleton } from "@/components/ui/skeleton"
import { NewNoteButton } from "@/components/notes/NewNoteButton"
import { OnlyYouBadge } from "@/components/notes/OnlyYouBadge"
import { PatientDocuments } from "@/components/patients/PatientDocuments"
import { OutcomeMeasuresTab } from "@/components/outcomeMeasures/OutcomeMeasuresTab"
import { DiagnosesTab } from "@/components/diagnoses/DiagnosesTab"
import { HomeworkTab } from "@/components/homework/HomeworkTab"
import { ProblemListTab } from "@/components/problems/ProblemListTab"
import { ChartHistoryTab } from "@/components/chartHistory/ChartHistoryTab"
import { MedicationsTab } from "@/components/medications/MedicationsTab"
import { PaymentsTab } from "@/components/payments/PaymentsTab"
import { BalanceTab } from "@/components/payments/BalanceTab"
import { PaysWithoutInsurance } from "@/components/payments/PaysWithoutInsurance"
import { ClientRateSection } from "@/components/payments/ClientRateSection"
import { EstimateSection } from "@/components/payments/EstimateSection"
import { InsuranceCard } from "@/components/insurance/InsuranceCard"
import { IntakeCard } from "@/components/patients/IntakeCard"
import { PatientChartExtras } from "@/components/patients/PatientChartExtras"
import { RecentlyDeletedSessions } from "@/components/sessions/RecentlyDeletedSessions"
import { usePatientNotes } from "@/hooks/useNotes"
import { useNoteTypeLabel } from "@/hooks/useNoteTypes"
import { usePeopleTerm, useSessionWords } from "@/hooks/usePeopleTerm"
import { useShowsClaimsWork } from "@/hooks/useShowsClaimsWork"
import { useFilesClaims } from "@/components/billing/billingSlots.extensions"
import { usePatient, usePatientAbility } from "@/hooks/usePatients"
import {
  BILLING_SECTIONS,
  CHART_SECTIONS,
  chartSectionFor,
  type BillingSectionKey,
} from "@/components/patients/chartSections"
import {
  formatNoteDateTime,
  noteHref,
  noteListDate,
  noteOrigin,
  noteStatus,
} from "@/lib/noteDisplay"

const PREVIEW_LIMIT = 3

interface PatientChartSectionProps {
  patientId: string
  /** The `?tab=` value; see `chartSectionFor`. */
  tab?: string
}

const billingSectionId = (section: BillingSectionKey) => `billing-${section}`

function BillingSection({
  section,
  title,
  children,
}: {
  section: BillingSectionKey
  title: string
  children: ReactNode
}) {
  const id = billingSectionId(section)
  return (
    <section id={id} aria-labelledby={`${id}-heading`} className="scroll-mt-4">
      <h3 id={`${id}-heading`} className="mb-3 text-base font-semibold text-neutral-900">
        {title}
      </h3>
      {children}
    </section>
  )
}

function NotesTab({ patientId }: { patientId: string }) {
  const { data, isPending, error } = usePatientNotes(patientId)
  const noteTypeLabel = useNoteTypeLabel()
  const people = usePeopleTerm()
  const visit = useSessionWords()

  // isPending, not isLoading: the query is disabled until sign-in resolves,
  // and a disabled query is not "loading" yet has no data. Reading that as
  // "no notes" showed the empty state early, then swapped it for the
  // skeleton once the fetch began — unmounting its New note button and
  // closing a dialog the clinician had just opened.
  if (isPending) {
    return (
      <div className="space-y-2">
        {Array.from({ length: PREVIEW_LIMIT }).map((_, i) => (
          <Skeleton key={i} className="h-12 w-full" />
        ))}
      </div>
    )
  }

  if (error) {
    return (
      <p className="text-sm text-red-500">
        {error instanceof Error ? error.message : "Failed to load notes."}
      </p>
    )
  }

  if (!data || data.total === 0) {
    return (
      <div className="flex flex-col items-center gap-3 py-8 text-center">
        <FileText className="h-8 w-8 text-neutral-300" />
        <p className="text-sm text-neutral-600">No notes yet for this {people.one}.</p>
        <NewNoteButton patientId={patientId} />
      </div>
    )
  }

  const recent = data.data.slice(0, PREVIEW_LIMIT)

  return (
    <div className="space-y-3">
      <ul className="space-y-2">
        {recent.map((note) => {
          const status = noteStatus(note)
          return (
            <li key={note.id}>
              <Link
                href={noteHref(patientId, note)}
                className="flex items-center justify-between gap-3 rounded-lg border border-neutral-100 px-3 py-2.5 transition-colors hover:border-primary-200 hover:bg-primary-50/40"
              >
                <span className="flex min-w-0 items-center gap-2">
                  <span className="inline-flex items-center rounded bg-neutral-100 px-2 py-0.5 text-xs font-medium capitalize text-neutral-700">
                    {noteTypeLabel(note.note_type)}
                  </span>
                  {note.restricted && <OnlyYouBadge />}
                  <span className="text-xs text-neutral-500">{noteOrigin(note, visit)}</span>
                </span>
                <span className="flex shrink-0 items-center gap-3">
                  <span className="text-xs text-neutral-500">
                    {formatNoteDateTime(noteListDate(note))}
                  </span>
                  <span
                    className={`inline-flex rounded px-2 py-0.5 text-xs font-medium ${status.className}`}
                  >
                    {status.label}
                  </span>
                </span>
              </Link>
            </li>
          )
        })}
      </ul>
      <div className="flex items-center justify-between pt-1">
        <Link
          href={`/dashboard/patients/${patientId}/notes`}
          className="inline-flex items-center gap-1 text-sm text-primary-700 transition-colors hover:text-primary-900"
        >
          <FileText className="h-4 w-4" />
          View all notes
        </Link>
        <NewNoteButton patientId={patientId} />
      </div>
    </div>
  )
}

/** The open section of a client's chart; the sidebar's chart menu moves between them. */
export function PatientChartSection({ patientId, tab }: PatientChartSectionProps) {
  const section = chartSectionFor(tab)
  const openSection = BILLING_SECTIONS.find((key) => key === tab)
  // Hidden only for a claims-filing build whose practice answered self-pay
  // only; a practice that files no claims keeps the section.
  const showsClaims = useShowsClaimsWork()
  const seesRate = usePatientAbility(patientId, "view_rates")
  const filesClaims = useFilesClaims()
  const showsInsurance = showsClaims !== false || filesClaims === false
  const { data: patient } = usePatient(patientId, undefined, { enabled: !!patientId })
  const selfPay = patient?.pays_without_insurance === true

  // A newly chosen section starts at its top; main scrolls, not the window. Runs
  // before the billing jump below, so a billing deep link still lands on its part.
  useEffect(() => {
    document.getElementById("main-content")?.scrollTo?.({ top: 0 })
  }, [section])

  useEffect(() => {
    if (!openSection) return
    document.getElementById(billingSectionId(openSection))?.scrollIntoView?.({ block: "start" })
  }, [openSection])

  // Beside coverage; with no Insurance part, under the rate.
  const paysControl = seesRate && <PaysWithoutInsurance patientId={patientId} />

  // First for a client who pays without insurance, where it matters most; last otherwise.
  const estimate = (
    <BillingSection section="estimate" title="Estimate">
      <EstimateSection patientId={patientId} selfPay={selfPay} />
    </BillingSection>
  )

  return (
    <section className="card" aria-labelledby="chart-section-heading">
      <h2 id="chart-section-heading" className="mb-4 text-xl font-display font-bold text-neutral-900">
        {CHART_SECTIONS[section].label}
      </h2>
      {/* What the client's notes and intake forms would change on the chart, decided here
          before the next visit; nothing when nothing is waiting. */}
      <ChartUpdatesWaiting patientId={patientId} />
      {section === "notes" && (
        <>
          <NotesTab patientId={patientId} />
          {/* Outside NotesTab so a chart whose only session was deleted
              shows the undo beneath the empty state too. */}
          <RecentlyDeletedSessions patientId={patientId} />
        </>
      )}
      {section === "intake" && <IntakeCard patientId={patientId} />}
      {section === "documents" && <PatientDocuments patientId={patientId} />}
      {section === "measures" && <OutcomeMeasuresTab patientId={patientId} />}
      {section === "homework" && <HomeworkTab patientId={patientId} />}
      {section === "problems" && <ProblemListTab patientId={patientId} />}
      {section === "history" && <ChartHistoryTab patientId={patientId} />}
      {section === "diagnoses" && <DiagnosesTab patientId={patientId} />}
      {section === "medications" && <MedicationsTab patientId={patientId} />}
      {section === "billing" && (
        <div className="space-y-8">
          {seesRate && selfPay && estimate}
          {seesRate && (
            <>
              <BillingSection section="balance" title="Balance">
                <BalanceTab patientId={patientId} />
              </BillingSection>
              <BillingSection section="rate" title="Rate">
                <ClientRateSection patientId={patientId} />
                {!showsInsurance && <div className="mt-4">{paysControl}</div>}
              </BillingSection>
            </>
          )}
          <BillingSection section="payments" title="Payments">
            <PaymentsTab patientId={patientId} showsCharges={seesRate} />
          </BillingSection>
          {showsInsurance && (
            <BillingSection section="insurance" title="Insurance">
              {paysControl}
              <InsuranceCard patientId={patientId} />
            </BillingSection>
          )}
          {seesRate && !selfPay && estimate}
        </div>
      )}
      <PatientChartExtras patientId={patientId} section={section} />
    </section>
  )
}
