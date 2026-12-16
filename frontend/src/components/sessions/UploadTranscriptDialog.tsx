// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * UploadTranscriptDialog Component
 *
 * File upload dialog with drag & drop, patient selection, date picker and
 * note type. Validates file format/size and uploads the transcript to be
 * drafted as the chosen note type (SOAP unless another is picked).
 */

"use client"

import { useState, useCallback } from "react"
import { useRouter } from "next/navigation"
import { useForm } from "react-hook-form"
import { zodResolver } from "@hookform/resolvers/zod"
import { z } from "zod"
import { Upload, X, FileText, AlertCircle } from "lucide-react"
import { cn } from "@/lib/utils"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { ApiError } from "@/lib/api/client"
import { usePatientList } from "@/hooks/usePatients"
import { useUploadSession } from "@/hooks/useSessions"
import { useNoteTypes } from "@/hooks/useNoteTypes"
import { usePeopleTerm, useSessionWords } from "@/hooks/usePeopleTerm"
import { sessionWords, type PeopleWords } from "@/lib/peopleTerm"
import { parseTranscriptFile } from "@/lib/utils/transcriptParser"
import {
  validateTranscriptFile,
  getFileExtension,
  formatFileSize,
} from "@/lib/utils/fileValidation"
import { SessionGeneratingOverlay } from "./SessionGeneratingOverlay"
import {
  DEFAULT_TRANSCRIPT_NOTE_TYPE,
  TranscriptNoteType,
  draftInputs,
  missingInputs,
  noteTypeFields,
  transcriptNoteTypes,
  type TranscriptNoteTypeChoice,
} from "./TranscriptNoteType"
import type { SessionResponse, TranscriptFormat } from "@/types/sessions"

export interface UploadTranscriptDialogProps {
  trigger?: React.ReactNode
  onSuccess?: (session: SessionResponse) => void
  className?: string
  /**
   * When set, the patient is locked to this id and the picker is hidden —
   * used by the patient-chart "New note" flow where the patient is already
   * in context.
   */
  patientId?: string
  /** Controlled open state. When provided, the parent owns visibility. */
  open?: boolean
  onOpenChange?: (open: boolean) => void
}

// Zod v4 uses `error` (not v3's `required_error`) for the missing-field
// message. Without it, an empty submit shows the generic
// "Invalid input: expected string, received undefined" — confusing to a
// therapist who just clicked Upload. Set both the type-level message and
// the min(1) message so the user sees the same friendly text whether the
// field is missing entirely or just empty.
const uploadSchema = (people: PeopleWords) => {
  const visit = sessionWords(people.term)
  return z.object({
    patient_id: z
      .string({ error: `${people.One} is required` })
      .min(1, `${people.One} is required`),
    session_date: z
      .string({ error: `${visit.One} date is required` })
      .min(1, `${visit.One} date is required`),
    transcript_file: z.custom<File>(
      (val) => val instanceof File,
      "File is required",
    ),
  })
}

type UploadFormData = z.infer<ReturnType<typeof uploadSchema>>

export function UploadTranscriptDialog({
  trigger,
  onSuccess,
  className,
  patientId,
  open: controlledOpen,
  onOpenChange,
}: UploadTranscriptDialogProps) {
  const router = useRouter()
  const people = usePeopleTerm()
  const visit = useSessionWords()
  const isControlled = controlledOpen !== undefined
  const [internalOpen, setInternalOpen] = useState(false)
  const open = controlledOpen ?? internalOpen
  const setOpen = (next: boolean) => {
    if (onOpenChange) onOpenChange(next)
    else setInternalOpen(next)
  }
  const lockedPatient = patientId != null
  const [isDragging, setIsDragging] = useState(false)
  const [selectedFile, setSelectedFile] = useState<File | null>(null)
  const [fileError, setFileError] = useState<string | null>(null)
  const [uploadError, setUploadError] = useState<string | null>(null)
  // The patient id whose session is currently being generated (overlay active).
  const [generatingPatientId, setGeneratingPatientId] = useState<string | null>(null)

  const { data: patientsData, isLoading: isLoadingPatients } = usePatientList()
  const uploadMutation = useUploadSession()
  const { data: catalog } = useNoteTypes()
  const noteTypes = transcriptNoteTypes(catalog?.note_types ?? [])
  const [noteTypeChoice, setNoteTypeChoice] =
    useState<TranscriptNoteTypeChoice>(DEFAULT_TRANSCRIPT_NOTE_TYPE)
  const [showMissingInputs, setShowMissingInputs] = useState(false)
  const typeInputs = draftInputs(noteTypes.find((t) => t.key === noteTypeChoice.noteType))

  const resetNoteType = () => {
    setNoteTypeChoice(DEFAULT_TRANSCRIPT_NOTE_TYPE)
    setShowMissingInputs(false)
  }

  const {
    register,
    handleSubmit,
    setValue,
    resetField,
    watch,
    reset,
    formState: { errors },
  } = useForm<UploadFormData>({
    resolver: zodResolver(uploadSchema(people)),
    defaultValues: { patient_id: patientId ?? "" },
  })

  // eslint-disable-next-line react-hooks/incompatible-library -- React Hook Form's watch() is designed for this usage
  const watchedPatientId = watch("patient_id")

  const handleFileSelect = (file: File | null) => {
    if (!file) {
      setSelectedFile(null)
      setFileError(null)
      resetField("transcript_file")
      return
    }

    const validation = validateTranscriptFile(file)
    if (!validation.valid) {
      setFileError(validation.error!)
      setSelectedFile(null)
      resetField("transcript_file")
      return
    }

    setSelectedFile(file)
    setFileError(null)
    setValue("transcript_file", file)
  }

  const handleDragEnter = (e: React.DragEvent) => {
    e.preventDefault()
    e.stopPropagation()
    setIsDragging(true)
  }

  const handleDragLeave = (e: React.DragEvent) => {
    e.preventDefault()
    e.stopPropagation()
    setIsDragging(false)
  }

  const handleDragOver = (e: React.DragEvent) => {
    e.preventDefault()
    e.stopPropagation()
  }

  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault()
    e.stopPropagation()
    setIsDragging(false)

    const files = e.dataTransfer.files
    if (files && files.length > 0) {
      handleFileSelect(files[0])
    }
  }

  const handleFileInputChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const files = e.target.files
    if (files && files.length > 0) {
      handleFileSelect(files[0])
    }
  }

  const onSubmit = async (data: UploadFormData) => {
    setUploadError(null)
    if (missingInputs(typeInputs, noteTypeChoice.inputs).length > 0) {
      setShowMissingInputs(true)
      return
    }
    const typeFields = noteTypeFields(noteTypeChoice, typeInputs)

    let transcript: Awaited<ReturnType<typeof parseTranscriptFile>>
    try {
      transcript = await parseTranscriptFile(data.transcript_file)
    } catch (error: unknown) {
      const message =
        error instanceof Error ? error.message : "Failed to read transcript file"
      setUploadError(message)
      return
    }

    if (onSuccess) {
      // Caller owns the post-upload experience — keep the dialog open while
      // the mutation is in flight so "Uploading..." is visible, then close on
      // success (or surface the error in-dialog on failure).
      try {
        const session = await uploadMutation.mutateAsync({
          patientId: data.patient_id,
          data: {
            patient_id: data.patient_id,
            session_date: data.session_date,
            transcript,
            ...typeFields,
          },
        })
        setOpen(false)
        reset()
        resetNoteType()
        setSelectedFile(null)
        setFileError(null)
        onSuccess(session)
      } catch (error: unknown) {
        if (error instanceof ApiError && error.handledExternally) {
          handleOpenChange(false)
          return
        }
        const message =
          error instanceof Error ? error.message : `Failed to upload ${visit.one}`
        setUploadError(message)
      }
      return
    }

    // Default path: close the dialog immediately so the clinician is not
    // blocked, then fire-and-forget the upload.  The overlay polls until the
    // note reaches pending_review, then navigates.
    setOpen(false)
    reset()
    resetNoteType()
    setSelectedFile(null)
    setFileError(null)
    setGeneratingPatientId(data.patient_id)
    uploadMutation.mutate(
      {
        patientId: data.patient_id,
        data: {
          patient_id: data.patient_id,
          session_date: data.session_date,
          transcript,
          ...typeFields,
        },
      },
      {
        onError: (error: unknown) => {
          setGeneratingPatientId(null)
          if (error instanceof ApiError && error.handledExternally) {
            handleOpenChange(false)
            return
          }
          const message =
            error instanceof Error ? error.message : `Failed to upload ${visit.one}`
          setUploadError(message)
          setOpen(true)
        },
      },
    )
  }

  const handleOverlayDone = useCallback(() => {
    setGeneratingPatientId(null)
  }, [])

  const handleOpenChange = (newOpen: boolean) => {
    if (!newOpen) {
      // Reset form when closing
      reset()
      resetNoteType()
      setSelectedFile(null)
      setFileError(null)
      setUploadError(null)
    }
    setOpen(newOpen)
  }

  const getFormatBadge = () => {
    if (!selectedFile) return null
    const ext = getFileExtension(selectedFile.name).replace(".", "").toUpperCase()
    return (
      <span className="px-2 py-1 bg-primary-100 text-primary-700 text-xs font-medium rounded">
        {ext}
      </span>
    )
  }

  return (
    <>
    {generatingPatientId !== null && (
      <SessionGeneratingOverlay
        patientId={generatingPatientId}
        onDone={handleOverlayDone}
      />
    )}
    <Dialog open={open} onOpenChange={handleOpenChange}>
      {trigger ? (
        <DialogTrigger asChild>{trigger}</DialogTrigger>
      ) : (
        !isControlled && (
          <DialogTrigger asChild>
            <Button>
              <Upload className="w-4 h-4 mr-2" />
              Upload {visit.One}
            </Button>
          </DialogTrigger>
        )
      )}

      <DialogContent className={cn("sm:max-w-[600px]", className)}>
        <DialogHeader>
          <DialogTitle>Upload {visit.One} Transcript</DialogTitle>
          <DialogDescription>
            Upload a transcript to draft a note. Accepted formats: VTT, JSON, TXT
          </DialogDescription>
        </DialogHeader>

        <form
          onSubmit={handleSubmit(onSubmit, () => setShowMissingInputs(true))}
          className="space-y-6"
        >
          {/* Patient Selection — hidden when the patient is already in context */}
          {!lockedPatient && (
            <div className="space-y-2">
              <Label htmlFor="patient_id">
                {people.One} <span className="text-destructive">*</span>
              </Label>
              <Select
                value={watchedPatientId || ""}
                onValueChange={(value) => setValue("patient_id", value)}
                disabled={isLoadingPatients}
              >
                <SelectTrigger
                  id="patient_id"
                  className={cn(errors.patient_id && "border-destructive")}
                >
                  <SelectValue placeholder={`Select a ${people.one}...`} />
                </SelectTrigger>
                <SelectContent>
                  {patientsData?.data.map((patient) => (
                    <SelectItem key={patient.id} value={patient.id}>
                      {patient.last_name}, {patient.first_name}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              {errors.patient_id && (
                <p className="text-sm text-destructive">
                  {errors.patient_id.message}
                </p>
              )}
            </div>
          )}

          {/* Session Date */}
          <div className="space-y-2">
            <Label htmlFor="session_date">
              {visit.One} Date & Time <span className="text-destructive">*</span>
            </Label>
            <Input
              id="session_date"
              type="datetime-local"
              {...register("session_date")}
              className={cn(errors.session_date && "border-destructive")}
            />
            {errors.session_date && (
              <p className="text-sm text-destructive">{errors.session_date.message}</p>
            )}
          </div>

          <TranscriptNoteType
            types={noteTypes}
            value={noteTypeChoice}
            onChange={setNoteTypeChoice}
            showMissing={showMissingInputs}
          />

          {/* File Upload */}
          <div className="space-y-2">
            <Label htmlFor="transcript_file">
              Transcript File <span className="text-destructive">*</span>
            </Label>

            {/* Drag & Drop Zone */}
            <div
              onDragEnter={handleDragEnter}
              onDragOver={handleDragOver}
              onDragLeave={handleDragLeave}
              onDrop={handleDrop}
              className={cn(
                "relative border-2 border-dashed rounded-lg p-8 text-center transition-colors",
                isDragging && "border-primary bg-primary-50",
                !isDragging && !fileError && "border-neutral-300 hover:border-neutral-400",
                fileError && "border-destructive bg-destructive-50"
              )}
            >
              <input
                type="file"
                id="transcript_file"
                accept=".vtt,.json,.txt"
                onChange={handleFileInputChange}
                className="absolute inset-0 w-full h-full opacity-0 cursor-pointer"
              />

              {selectedFile ? (
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-3">
                    <FileText className="w-8 h-8 text-primary-600" />
                    <div className="text-left">
                      <div className="flex items-center gap-2">
                        <p className="text-sm font-medium text-neutral-900">
                          {selectedFile.name}
                        </p>
                        {getFormatBadge()}
                      </div>
                      <p className="text-xs text-neutral-600">
                        {formatFileSize(selectedFile.size)}
                      </p>
                    </div>
                  </div>
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    onClick={(e) => {
                      e.stopPropagation()
                      handleFileSelect(null)
                    }}
                  >
                    <X className="w-4 h-4" />
                  </Button>
                </div>
              ) : (
                <div>
                  <Upload
                    className={cn(
                      "w-12 h-12 mx-auto mb-4",
                      fileError ? "text-destructive" : "text-neutral-400"
                    )}
                  />
                  <p className="text-sm font-medium text-neutral-700">
                    {isDragging ? "Drop file here" : "Drag & drop a file or click to browse"}
                  </p>
                  <p className="text-xs text-neutral-500 mt-1">
                    Accepted formats: .vtt, .json, .txt (max 10MB)
                  </p>
                </div>
              )}
            </div>

            {fileError && (
              <div className="flex items-center gap-2 text-sm text-destructive">
                <AlertCircle className="w-4 h-4" />
                <span>{fileError}</span>
              </div>
            )}
            {errors.transcript_file && (
              <p className="text-sm text-destructive">{errors.transcript_file.message}</p>
            )}
          </div>

          {/* Upload Error */}
          {uploadError && (
            <div className="flex items-center gap-2 p-3 text-sm text-destructive bg-destructive-50 border border-destructive rounded-md">
              <AlertCircle className="w-4 h-4" />
              <span>{uploadError}</span>
            </div>
          )}

          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => handleOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={uploadMutation.isPending}>
              {uploadMutation.isPending ? "Uploading..." : "Upload & Draft Note"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
    </>
  )
}
