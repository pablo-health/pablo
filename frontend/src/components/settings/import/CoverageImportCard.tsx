// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { useState } from "react"
import { Loader2 } from "lucide-react"
import { SettingsCard } from "../ui"
import { PracticeAdminAccessNote, usePracticeAdminAccess } from "../practiceAdminAccess"
import { ApiError } from "@/lib/api/client"
import { downloadCoverageImportTemplate, importCoverageCsv } from "@/lib/api/coverage"
import { saveFile } from "@/lib/saveFile"
import { usePeopleTerm } from "@/hooks/usePeopleTerm"
import type { CoverageImportResponse } from "@/types/coverage"

const GENERIC_ERROR = "Something went wrong. Please try again."

function message(error: unknown): string {
  if (error instanceof ApiError && error.message) return error.message
  return GENERIC_ERROR
}

function plural(count: number, one: string, many: string): string {
  return `${count} ${count === 1 ? one : many}`
}

function Result({ result }: { result: CoverageImportResponse }) {
  const people = usePeopleTerm()
  const changed = result.created + result.updated
  return (
    <div role="status" data-testid="coverage-import-result" className="mt-4 space-y-3 text-sm">
      <p className="text-foreground">
        Insurance added or updated for {plural(changed, people.one, people.many)}.
        {result.unchanged > 0 && ` ${result.unchanged} had nothing new to add.`}
      </p>
      {result.rows.length > 0 && (
        <div className="space-y-2">
          <p className="text-foreground">
            {plural(result.rows.length, "row wasn't", "rows weren't")} imported. Fix{" "}
            {result.rows.length === 1 ? "it" : "them"} and upload the file again.
          </p>
          <table className="w-full max-w-2xl text-left text-sm" data-testid="coverage-import-rejected">
            <thead className="text-xs text-muted-foreground">
              <tr>
                <th className="py-1 pr-4 font-medium">Row</th>
                <th className="py-1 font-medium">What to fix</th>
              </tr>
            </thead>
            <tbody>
              {result.rows.map((row) => (
                <tr key={row.row_number} className="border-t border-border">
                  <td className="py-1 pr-4 tabular-nums">{row.row_number}</td>
                  <td className="py-1">{row.problem}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}

/** Practice > Import: insurance for clients already in Pablo, from a filled-in CSV template. */
export function CoverageImportCard() {
  const people = usePeopleTerm()
  const { canEdit, note } = usePracticeAdminAccess()
  const [uploading, setUploading] = useState(false)
  const [result, setResult] = useState<CoverageImportResponse | null>(null)
  const [error, setError] = useState<string | null>(null)

  async function handleTemplate() {
    setError(null)
    try {
      saveFile(await downloadCoverageImportTemplate(), "insurance-on-file-template.csv")
    } catch (e) {
      setError(message(e))
    }
  }

  async function handleFile(file: File | undefined) {
    if (!file) return
    setUploading(true)
    setResult(null)
    setError(null)
    try {
      setResult(await importCoverageCsv(file))
    } catch (e) {
      setError(message(e))
    } finally {
      setUploading(false)
    }
  }

  return (
    <SettingsCard
      title="Insurance on file"
      description={`Fill in the template with each ${people.one}'s insurance and upload it. Each row is matched by name and date of birth to one of your ${people.many} already in Pablo.`}
    >
      {note && (
        <div className="mb-3">
          <PracticeAdminAccessNote note={note} />
        </div>
      )}
      <div className="flex flex-wrap items-center gap-3">
        <button
          type="button"
          onClick={() => void handleTemplate()}
          disabled={!canEdit}
          data-testid="coverage-import-template"
          className="rounded-lg border border-border px-4 py-2 text-sm font-medium text-foreground disabled:opacity-50"
        >
          Download template
        </button>
        <label
          className={`inline-flex items-center gap-2 rounded-lg bg-primary px-4 py-2 text-sm font-medium text-primary-foreground ${canEdit ? "cursor-pointer" : "cursor-not-allowed opacity-50"}`}
        >
          {uploading && <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />}
          {uploading ? "Uploading" : "Upload insurance (.csv)"}
          <input
            type="file"
            accept=".csv,text/csv"
            className="sr-only"
            data-testid="coverage-import-input"
            disabled={uploading || !canEdit}
            onChange={(e) => {
              void handleFile(e.target.files?.[0])
              e.target.value = ""
            }}
          />
        </label>
      </div>
      {error && (
        <p role="alert" className="mt-3 text-sm text-destructive">
          {error}
        </p>
      )}
      {result && <Result result={result} />}
    </SettingsCard>
  )
}
