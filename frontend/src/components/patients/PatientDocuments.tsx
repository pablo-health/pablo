// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { ChangeEvent, useEffect, useRef, useState } from "react"
import {
  AlertCircle,
  Download,
  Eye,
  FileText,
  Loader2,
  Lock,
  Trash2,
  Upload,
} from "lucide-react"
import { useQueryClient } from "@tanstack/react-query"

import { useReadOnlyMode } from "@/lib/access/readOnlyMode"
import { ApiError } from "@/lib/api/client"
import { getPatientDocumentDownloadUrl } from "@/lib/api/patientDocuments"
import { queryKeys } from "@/lib/api/queryKeys"
import type { PeopleWords } from "@/lib/peopleTerm"
import { formatCompactFileSize } from "@/lib/utils/fileValidation"
import { DocumentViewerSheet } from "@/components/patients/DocumentViewerSheet"
import { ScanBadge } from "@/components/patients/ScanBadge"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import {
  EXTRACTION_POLL_TIMEOUT_TICKS,
  useDeletePatientDocument,
  usePatientDocument,
  usePatientDocuments,
  useUploadPatientDocument,
} from "@/hooks/usePatientDocuments"
import { usePeopleTerm } from "@/hooks/usePeopleTerm"
import {
  ALLOWED_DOCUMENT_MIME_TYPES,
  type DocumentCategory,
  type PatientDocumentResponse,
} from "@/types/patientDocuments"

function categoryOptions(
  people: PeopleWords,
): { value: DocumentCategory; label: string; hint: string }[] {
  return [
    {
      value: "chart",
      label: `${people.One} chart`,
      hint: `Shared with co-treating clinicians. Releasable to the ${people.one} via standard records request.`,
    },
    {
      value: "consent",
      label: "Consent",
      hint: `Signed consent or authorization form. Part of the ${people.one} record, same as ${people.one} chart.`,
    },
    {
      value: "therapist_private",
      label: "Therapist private",
      hint: `Only visible to you. Working material kept out of the ${people.one} record.`,
    },
    {
      value: "psychotherapy_notes",
      label: "Psychotherapy notes",
      // people-term-ok: "patient right of access" is the HIPAA term for this right
      hint: "Only visible to you. HIPAA §164.501 — requires separate authorization to release; not subject to patient right-of-access.",
    },
  ]
}

function categoryBadge(category: DocumentCategory): string | null {
  if (category === "therapist_private") return "therapist private"
  if (category === "psychotherapy_notes") return "psychotherapy notes"
  if (category === "message") return "sent in a message"
  return null
}

/**
 * The two categories only their uploader can see.
 *
 * The padlock used to go on anything that was not `chart`, which was the
 * same set until the chart grew categories that co-treaters DO see —
 * consent forms, what a patient sends in before a first visit, and a file
 * sent on a message. Those would have carried a lock labelled "only you
 * can see this", which is the opposite of true.
 */
function isUploaderOnly(category: DocumentCategory): boolean {
  return category === "therapist_private" || category === "psychotherapy_notes"
}

/**
 * Patient document upload + list (THERAPY-ak6m.2).
 *
 * Scope per the ak6m.2 bead: single-file upload via signed URL, list,
 * download, delete. Drag-and-drop and preview thumbnails are explicitly
 * deferred to ak6m.2.1 — keep this component minimal so the polish
 * pass has a clean baseline to build on.
 */

interface PatientDocumentsProps {
  patientId: string
}

const ACCEPT = ALLOWED_DOCUMENT_MIME_TYPES.join(",")

function formatDate(iso: string): string {
  try {
    return new Date(iso).toLocaleString()
  } catch {
    return iso
  }
}

export function PatientDocuments({ patientId }: PatientDocumentsProps) {
  const { readOnly } = useReadOnlyMode()
  const people = usePeopleTerm()
  const categoryChoices = categoryOptions(people)
  const fileInputRef = useRef<HTMLInputElement>(null)
  const [uploadError, setUploadError] = useState<string | null>(null)
  const [downloadError, setDownloadError] = useState<string | null>(null)
  const [downloadingId, setDownloadingId] = useState<string | null>(null)
  const [viewerDoc, setViewerDoc] = useState<PatientDocumentResponse | null>(null)
  const [docToDelete, setDocToDelete] = useState<PatientDocumentResponse | null>(null)
  const [category, setCategory] = useState<DocumentCategory>("chart")
  // Set once finalize returns a document still mid-extraction; it counts as
  // extracting until usePatientDocument observes a terminal status below.
  const [extractingDocumentId, setExtractingDocumentId] = useState<string | null>(null)

  const queryClient = useQueryClient()
  const { data, isLoading, error: listError } = usePatientDocuments(patientId)
  const upload = useUploadPatientDocument(patientId)
  const remove = useDeletePatientDocument(patientId)
  const extractingDocument = usePatientDocument(extractingDocumentId)

  const documents = data?.data ?? []

  const extractionStatus = extractingDocument.data?.extraction_status
  const reachedTerminalStatus =
    extractionStatus !== undefined && extractionStatus !== "pending"
  // usePatientDocument's refetchInterval stops polling after
  // EXTRACTION_POLL_TIMEOUT_TICKS, but the last-seen data is still
  // "pending" — pollCount is how we tell "gave up" from "still
  // waiting for the first poll".
  const gaveUpPolling =
    extractingDocument.pollCount > EXTRACTION_POLL_TIMEOUT_TICKS
  const extracting =
    extractingDocumentId !== null && !reachedTerminalStatus && !gaveUpPolling

  useEffect(() => {
    if (!extractingDocumentId || extracting) return
    // Extraction reached complete/failed (or timed out) — let the list
    // re-fetch pick up the final extraction_status/text_extraction_failed.
    if (patientId) {
      queryClient.invalidateQueries({
        queryKey: queryKeys.patientDocuments.byPatient(patientId),
      })
    }
  }, [extracting, extractingDocumentId, patientId, queryClient])

  const handleFile = (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0]
    if (!file) return
    setUploadError(null)
    upload.mutate(
      { file, category },
      {
        onSuccess: (document) => {
          if (document.extraction_status === "pending") {
            setExtractingDocumentId(document.id)
          }
        },
        onError: (err) => {
          if (err instanceof ApiError) {
            setUploadError(err.message)
          } else if (err instanceof Error) {
            setUploadError(err.message)
          } else {
            setUploadError("Upload failed")
          }
        },
        onSettled: () => {
          if (fileInputRef.current) {
            fileInputRef.current.value = ""
          }
        },
      },
    )
  }

  const handleDownload = async (doc: PatientDocumentResponse) => {
    setDownloadError(null)
    setDownloadingId(doc.id)
    // Open the tab synchronously within the click gesture; awaiting the
    // signed-URL fetch first would lose the gesture and trip popup
    // blockers (Safari). Null the opener to avoid reverse-tabnabbing.
    const tab = window.open("about:blank", "_blank")
    if (tab) tab.opener = null
    try {
      const url = await getPatientDocumentDownloadUrl(doc.id)
      if (tab) {
        tab.location.href = url
      } else {
        window.location.assign(url)
      }
    } catch (err) {
      tab?.close()
      setDownloadError(
        err instanceof ApiError || err instanceof Error
          ? err.message
          : "Download failed",
      )
    } finally {
      setDownloadingId(null)
    }
  }

  const handleConfirmDelete = () => {
    if (!docToDelete) return
    remove.mutate(
      { documentId: docToDelete.id },
      { onSuccess: () => setDocToDelete(null) },
    )
  }

  const stageLabel = (() => {
    switch (upload.stage) {
      case "init":
        return "Preparing upload…"
      case "uploading":
        return "Uploading to storage…"
      case "finalize":
        return "Extracting text…"
      default:
        // The finalize POST itself resolves quickly (202, pending); the
        // heavy work runs on a worker and `extracting` keeps this
        // label up until usePatientDocument observes a terminal status.
        return extracting ? "Extracting text…" : null
    }
  })()

  return (
    <div>
      <div className="flex items-end justify-between gap-3 mb-4">
        <p className="text-sm text-neutral-500">
          {readOnly
            ? `Documents attached to this ${people.one}'s chart.`
            : `Upload PDFs, PNGs, or JPEGs to attach to this ${people.one}'s chart.`}
        </p>
        {!readOnly && (
          <div className="flex items-end gap-3">
            <label className="inline-flex flex-col gap-0.5 text-sm text-neutral-600">
              <span className="text-xs text-neutral-500">Visibility</span>
              <select
                value={category}
                onChange={(e) => setCategory(e.target.value as DocumentCategory)}
                disabled={upload.isPending}
                className="rounded border border-neutral-300 px-2 py-1 text-sm"
                data-testid="patient-document-category-select"
                title={
                  categoryChoices.find((o) => o.value === category)?.hint ?? ""
                }
              >
                {categoryChoices.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </label>
            <input
              ref={fileInputRef}
              type="file"
              accept={ACCEPT}
              onChange={handleFile}
              disabled={upload.isPending}
              className="hidden"
              data-testid="patient-document-file-input"
            />
            <Button
              type="button"
              onClick={() => fileInputRef.current?.click()}
              disabled={upload.isPending}
            >
              {upload.isPending ? (
                <Loader2 className="w-4 h-4 animate-spin" />
              ) : (
                <Upload className="w-4 h-4" />
              )}
              <span>Upload document</span>
            </Button>
          </div>
        )}
      </div>

      {stageLabel && (
        <p className="text-sm text-neutral-500 mb-3">{stageLabel}</p>
      )}

      {uploadError && (
        <div className="mb-4 rounded-md border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">
          {uploadError}
        </div>
      )}

      {downloadError && (
        <div className="mb-4 rounded-md border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">
          {downloadError}
        </div>
      )}

      {isLoading ? (
        <p className="text-neutral-500 text-sm">Loading documents…</p>
      ) : listError ? (
        <p className="text-red-500 text-sm">Failed to load documents.</p>
      ) : documents.length === 0 ? (
        <p className="text-neutral-500 text-sm">
          No documents uploaded yet.
        </p>
      ) : (
        <ul className="divide-y divide-neutral-100">
          {documents.map((doc) => (
            <li
              key={doc.id}
              className="flex items-center justify-between py-3"
            >
              <div className="flex items-start gap-3 min-w-0">
                <FileText className="w-5 h-5 text-neutral-500 flex-shrink-0 mt-0.5" />
                <div className="min-w-0">
                  <p className="font-medium text-neutral-900 truncate inline-flex items-center gap-1.5">
                    {doc.filename}
                    {isUploaderOnly(doc.category) && (
                      <Lock
                        className="w-3.5 h-3.5 text-neutral-500"
                        aria-label={
                          doc.category === "psychotherapy_notes"
                            ? "Psychotherapy notes (only you can see this)"
                            : "Therapist private (only you can see this)"
                        }
                      />
                    )}
                  </p>
                  <p className="text-xs text-neutral-500">
                    {formatCompactFileSize(doc.size_bytes)} · uploaded{" "}
                    {formatDate(doc.created_at)}
                    {categoryBadge(doc.category) && ` · ${categoryBadge(doc.category)}`}
                  </p>
                  {/*
                    Marked, not linked. The response carries the thread id
                    (``message_thread_id``) and this is where the link
                    belongs — but the clinician's own thread view is not
                    built yet, and an anchor to a route that does not exist
                    is worse than the badge above, which is at least true.
                  */}
                  {doc.message_thread_id && (
                    <span
                      data-testid={`patient-document-thread-${doc.id}`}
                      className="sr-only"
                    >
                      Sent on a message thread
                    </span>
                  )}
                  {doc.extraction_status === "pending" && (
                    <span className="mt-1 inline-flex items-center gap-1 rounded-full bg-neutral-100 px-2 py-0.5 text-xs text-neutral-600">
                      <Loader2 className="w-3 h-3 animate-spin" />
                      Extracting text…
                    </span>
                  )}
                  <ScanBadge status={doc.scan_status} testId={`patient-document-scan-${doc.id}`} />
                  {doc.text_extraction_failed && (
                    <span className="mt-1 inline-flex items-center gap-1 rounded-full bg-yellow-100 px-2 py-0.5 text-xs text-yellow-700">
                      <AlertCircle className="w-3 h-3" />
                      Text extraction failed
                    </span>
                  )}
                </div>
              </div>
              <div className="flex items-center gap-2 flex-shrink-0">
                <button
                  type="button"
                  className="btn-secondary inline-flex items-center gap-1 text-sm"
                  onClick={() => setViewerDoc(doc)}
                >
                  <Eye className="w-4 h-4" />
                  View
                </button>
                <button
                  type="button"
                  className="btn-secondary inline-flex items-center gap-1 text-sm"
                  onClick={() => handleDownload(doc)}
                  disabled={downloadingId === doc.id}
                >
                  {downloadingId === doc.id ? (
                    <Loader2 className="w-4 h-4 animate-spin" />
                  ) : (
                    <Download className="w-4 h-4" />
                  )}
                  Download
                </button>
                {!readOnly && (
                  <button
                    type="button"
                    className="btn-secondary inline-flex items-center gap-1 text-sm text-red-600 hover:text-red-700"
                    onClick={() => {
                      remove.reset()
                      setDocToDelete(doc)
                    }}
                    disabled={
                      remove.isPending && remove.variables?.documentId === doc.id
                    }
                  >
                    <Trash2 className="w-4 h-4" />
                    Delete
                  </button>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}

      <Dialog
        open={docToDelete !== null}
        onOpenChange={(open) => {
          if (!open && !remove.isPending) setDocToDelete(null)
        }}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Delete this file?</DialogTitle>
            <DialogDescription>
              <strong>{docToDelete?.filename}</strong> will be removed from the
              chart. This can&apos;t be undone.
            </DialogDescription>
          </DialogHeader>
          {remove.isError && (
            <p className="text-sm text-red-600">
              The file wasn&apos;t deleted. Try again.
            </p>
          )}
          <DialogFooter>
            <Button
              variant="outline"
              onClick={() => setDocToDelete(null)}
              disabled={remove.isPending}
            >
              Cancel
            </Button>
            <Button
              variant="destructive"
              onClick={handleConfirmDelete}
              disabled={remove.isPending}
            >
              {remove.isPending ? "Deleting…" : "Delete"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <DocumentViewerSheet
        document={viewerDoc}
        open={viewerDoc !== null}
        onOpenChange={(open) => {
          if (!open) setViewerDoc(null)
        }}
      />
    </div>
  )
}
