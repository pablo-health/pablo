// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

/**
 * The two records side by side, older on the left. A row where they differ
 * has one choice; a row where they agree shows once.
 */

import { formatDate, MEDIUM_DATE } from "@/lib/dates"
import type { MergePreview, MergeSide } from "@/lib/api/clientMerge"
import { compareRows, countsByKind } from "./mergeRows"

interface ClientMergeCompareProps {
  preview: MergePreview
  picks: Record<string, MergeSide>
  onPick: (key: string, side: MergeSide) => void
  canViewRates: boolean
}

const SIDES: MergeSide[] = ["survivor", "merged"]

export function ClientMergeCompare({ preview, picks, onPick, canViewRates }: ClientMergeCompareProps) {
  const rows = compareRows(preview)
  const moving = countsByKind(preview.counts)
  const column = { survivor: "Older record", merged: "Newer record" }

  return (
    <div className="space-y-4" data-testid="merge-compare">
      <table className="w-full text-sm">
        <thead>
          <tr className="text-left align-top">
            <th scope="col" className="w-1/4 pb-2 font-medium">
              <span className="sr-only">Field</span>
            </th>
            <th scope="col" className="pb-2 font-medium">
              {column.survivor}
              <span className="block text-xs font-normal text-neutral-600">
                Created {formatDate(preview.survivor.created_at, MEDIUM_DATE)}. Keeps this
                record&apos;s history.
                {preview.survivor.deleted_at && " Archived; merging makes it active again."}
              </span>
            </th>
            <th scope="col" className="pb-2 font-medium">
              {column.merged}
              <span className="block text-xs font-normal text-neutral-600">
                Created {formatDate(preview.merged.created_at, MEDIUM_DATE)}
              </span>
            </th>
          </tr>
        </thead>
        <tbody className="divide-y divide-neutral-200">
          {rows.map((row) => (
            <tr key={row.key} className="align-top" data-testid={`merge-row-${row.key}`}>
              <th scope="row" className="py-2 pr-3 text-left font-medium">
                {row.label}
              </th>
              {row.rule ? (
                <td colSpan={2} className="py-2 pr-3 text-neutral-700">
                  {row.rule}
                </td>
              ) : row.choosable ? (
                SIDES.map((side) => (
                  <td key={side} className="py-2 pr-3">
                    <label className="flex cursor-pointer items-start gap-2">
                      <input
                        type="radio"
                        name={`merge-${row.key}`}
                        className="mt-1"
                        checked={(picks[row.key] ?? "survivor") === side}
                        onChange={() => onPick(row.key, side)}
                        aria-label={`${row.label} from the ${column[side].toLowerCase()}`}
                      />
                      <span className="whitespace-pre-line">{row[side] || "None"}</span>
                    </label>
                  </td>
                ))
              ) : (
                <td colSpan={2} className="whitespace-pre-line py-2 pr-3">
                  {row.survivor || row.merged}
                </td>
              )}
            </tr>
          ))}
        </tbody>
      </table>

      <ul className="space-y-1 text-sm text-neutral-700" data-testid="merge-rules">
        <li>Allergies from both records are kept.</li>
        <li>Consent to email goes with the email address you keep.</li>
        {canViewRates && <li>The older record&apos;s rate is kept.</li>}
      </ul>

      <p className="text-sm text-neutral-700" data-testid="merge-moves">
        {moving
          ? `Moving to the older record: ${moving}, and the rest of the newer record's history.`
          : "Everything on the newer record moves to the older one."}
      </p>
    </div>
  )
}
