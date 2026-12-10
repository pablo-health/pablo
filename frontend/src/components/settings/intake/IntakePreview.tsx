// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * The form builder's Preview: the draft, walked with the portal's own
 * screens, in a panel over the builder.
 *
 * Nothing here writes. Answers live in the walk's state and go when the
 * panel closes; the send button is inert. Questions that would call a route
 * of their own (signing, uploads) are drawn read-only with a note, and a
 * consent document shows the published wording the draft points at. A
 * measure shows its questions when the practice may ask it, else a note.
 */

"use client"

import { useMemo, useState } from "react"
import { PacketWalk, type WalkPreview } from "@/components/portal/forms/PacketWalk"
import { FALLBACK_PROMPT } from "@/components/portal/forms/renderers/ReasonItem"
import type { ReadOnlySource } from "@/components/portal/forms/renderers/types"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { useInstrumentWording } from "@/hooks/useInstruments"
import { usePeopleTerm } from "@/hooks/usePeopleTerm"
import { getIntakeDocument, listPublishedVersions } from "@/lib/api/intakeDocuments"
import type { IntakeAssignmentItem, IntakeForm } from "@/lib/api/patientIntake"
import { sayPeople } from "@/lib/peopleTerm"
import type { IntakeItemInput } from "@/types/intakePackets"
import {
  PREVIEW_BUTTON,
  PREVIEW_DESCRIPTION,
  PREVIEW_DESKTOP,
  PREVIEW_MEASURE_OFF,
  PREVIEW_PHONE,
  PREVIEW_SEND_OFF,
  PREVIEW_SIGNING_OFF,
  PREVIEW_TITLE,
  PREVIEW_UPLOAD_OFF,
} from "./intakeCopy"

/** A consent question with no version chosen asks for the newest published one. */
const NEWEST = "newest:"

/** The engine's wording with a sample name; the measures' wording is read in. */
const PREVIEW_FORM: IntakeForm = {
  identity: { first_name: "Alex", last_name: "Sample", date_of_birth: null },
  reason_prompt: FALLBACK_PROMPT,
  instruments: [],
}

const NOTHING_WRITES = async () => {}

const PREVIEW_SOURCE: ReadOnlySource = {
  signatures: [],
  loadDocument: async (pinned) => {
    if (!pinned.startsWith(NEWEST)) return getIntakeDocument(pinned)
    const [newest] = await listPublishedVersions(pinned.slice(NEWEST.length))
    if (newest === undefined) throw new Error("No published version")
    return newest
  },
  filenames: {},
  openFile: NOTHING_WRITES,
}

/** The draft's questions in the shape the walk reads; the key stands in for an id. */
export function previewItems(items: IntakeItemInput[]): IntakeAssignmentItem[] {
  return items.map((item, position) => ({
    id: item.key,
    key: item.key,
    position,
    item_type: item.item_type,
    required: item.required,
    label: item.label,
    help_text: item.help_text,
    config: item.item_type === "consent_document" ? pinnedConfig(item.config) : item.config,
    value: null,
  }))
}

/** The version a consent question reads: pinned on publish, chosen in a draft, else the newest. */
function pinnedConfig(config: IntakeItemInput["config"]): IntakeItemInput["config"] {
  const pinned = config.document_version_id ?? config.chosen_version_id
  if (typeof pinned === "string" && pinned !== "") return { ...config, document_version_id: pinned }
  const key = config.document_key
  return typeof key === "string" && key !== ""
    ? { ...config, document_version_id: `${NEWEST}${key}` }
    : config
}

/** The measures the draft asks, each once, in form order. */
function measureCodes(items: IntakeAssignmentItem[]): string[] {
  const codes = items.flatMap((item) =>
    item.item_type === "instrument" && typeof item.config.code === "string" ? [item.config.code] : [],
  )
  return [...new Set(codes)]
}

type Frame = "phone" | "desktop"

export function IntakePreviewButton({ items }: { items: IntakeItemInput[] }) {
  const [open, setOpen] = useState(false)
  return (
    <>
      <Button
        type="button"
        variant="outline"
        data-testid="intake-preview-open"
        onClick={() => setOpen(true)}
      >
        {PREVIEW_BUTTON}
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent data-testid="intake-preview" className="sm:max-w-4xl">
          {/* Mounted only while open, so closing drops every answer. */}
          {open && <PreviewPanel items={items} />}
        </DialogContent>
      </Dialog>
    </>
  )
}

function PreviewPanel({ items }: { items: IntakeItemInput[] }) {
  const people = usePeopleTerm()
  const [frame, setFrame] = useState<Frame>("phone")
  const [walked] = useState(() => previewItems(items))
  const [codes] = useState(() => measureCodes(walked))
  const { data: instruments } = useInstrumentWording(codes)
  const form = useMemo<IntakeForm>(
    () => ({ ...PREVIEW_FORM, instruments: instruments ?? [] }),
    [instruments],
  )
  const worded = new Set(form.instruments.map((instrument) => instrument.code))

  const preview: WalkPreview = {
    readOnly: PREVIEW_SOURCE,
    sendOff: PREVIEW_SEND_OFF,
    offline: (item) => {
      if (item.item_type === "consent_document") return PREVIEW_SIGNING_OFF
      if (item.item_type === "insurance_card" || item.item_type === "document_request") {
        return PREVIEW_UPLOAD_OFF
      }
      if (item.item_type === "instrument" && !worded.has(String(item.config.code))) {
        return sayPeople(PREVIEW_MEASURE_OFF, people)
      }
      return null
    },
  }

  return (
    <>
      <DialogHeader>
        <DialogTitle>{PREVIEW_TITLE}</DialogTitle>
        <DialogDescription>{sayPeople(PREVIEW_DESCRIPTION, people)}</DialogDescription>
      </DialogHeader>
      <div className="flex gap-2" role="group">
        {(
          [
            ["phone", PREVIEW_PHONE],
            ["desktop", PREVIEW_DESKTOP],
          ] as const
        ).map(([value, label]) => (
          <Button
            key={value}
            type="button"
            size="sm"
            variant={frame === value ? "default" : "outline"}
            aria-pressed={frame === value}
            data-testid={`intake-preview-${value}`}
            onClick={() => setFrame(value)}
          >
            {label}
          </Button>
        ))}
      </div>
      <div
        data-testid="intake-preview-frame"
        data-frame={frame}
        className={
          frame === "phone"
            ? "mx-auto h-[640px] w-[390px] max-w-full overflow-y-auto rounded-[2rem] border-8 border-neutral-800 bg-white p-4"
            : "mx-auto h-[640px] w-full max-w-3xl overflow-y-auto rounded-lg border border-neutral-200 bg-white p-6"
        }
      >
        <PacketWalk
          items={walked}
          artifacts={[]}
          correction={null}
          outstanding={walked.map((item) => item.id)}
          form={form}
          assignmentId=""
          sessionToken=""
          onSessionLost={NOTHING_WRITES}
          onClose={NOTHING_WRITES}
          onWrote={NOTHING_WRITES}
          save={NOTHING_WRITES}
          saving={false}
          submit={() => Promise.reject(new Error(PREVIEW_SEND_OFF))}
          submitting={false}
          preview={preview}
        />
      </div>
    </>
  )
}
