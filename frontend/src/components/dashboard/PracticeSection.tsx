// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import Link from "next/link"
import { usePracticeSummary } from "@/hooks/usePracticeSummary"
import type { ClinicianSummary } from "@/lib/api/practiceOverview"
import { useSessionWords } from "@/hooks/usePeopleTerm"

/**
 * Each clinician's open work, for the practice owner and admins.
 *
 * Shown only when the summary loads: the server answers 403 to everyone else,
 * so there is no role check here. A practice of one is the solo desk already.
 */
export function PracticeSection() {
  const { data } = usePracticeSummary()
  const visit = useSessionWords()
  if (!data || data.clinicians.length < 2) return null

  return (
    <section className="card" aria-labelledby="practice-section-heading">
      <h2
        id="practice-section-heading"
        className="text-xl font-display font-semibold text-neutral-900 mb-4"
      >
        Your practice
      </h2>
      <table className="w-full text-sm">
        <thead>
          <tr className="text-left text-neutral-600">
            <th scope="col" className="py-1 pr-4 font-medium">Clinician</th>
            <th scope="col" className="py-1 pr-4 font-medium text-right">{visit.Many} this month</th>
            <th scope="col" className="py-1 pr-4 font-medium text-right">Notes unsigned after 3 days</th>
            <th scope="col" className="py-1 font-medium text-right">Open claims</th>
          </tr>
        </thead>
        <tbody>
          {data.clinicians.map((row) => (
            <ClinicianRow key={row.clinician_id} row={row} />
          ))}
        </tbody>
      </table>
      <Link href="/dashboard/practice/calendar" className="inline-block mt-4 text-sm text-primary-700 underline">
        See the practice calendar
      </Link>
    </section>
  )
}

function ClinicianRow({ row }: { row: ClinicianSummary }) {
  return (
    <tr className="border-t border-neutral-200">
      <th scope="row" className="py-2 pr-4 text-left font-normal text-neutral-900">
        {row.name || "Unnamed clinician"}
      </th>
      <td className="py-2 pr-4 text-right">{row.sessions}</td>
      <td
        className={`py-2 pr-4 text-right ${row.unfinalized_notes > 0 ? "text-primary-700 font-semibold" : ""}`}
      >
        {row.unfinalized_notes}
      </td>
      <td className="py-2 text-right">
        {row.open_claims}
        {row.denied_claims > 0 && (
          <span className="ml-2 text-red-700">{row.denied_claims} denied</span>
        )}
      </td>
    </tr>
  )
}
