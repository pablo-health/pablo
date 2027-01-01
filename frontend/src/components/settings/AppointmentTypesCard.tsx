// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { ChevronDown, ChevronUp, Plus } from "lucide-react"
import { useRef, useState } from "react"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { SettingsCard, SettingsRow } from "@/components/settings/ui"
import { AppointmentTypeRow } from "./AppointmentTypeRow"
import { ServiceOwnLimits } from "./services/ServiceOwnLimits"
import { ServiceWhen } from "./services/ServiceWhen"
import { BookingWindowAmount, NOTICE_UNITS } from "./BookingWindowAmount"
import { PracticeAdminAccessNote, usePracticeAdminAccess } from "./practiceAdminAccess"
import { ApiError } from "@/lib/api/client"
import {
  useAppointmentTypes,
  useCreateAppointmentType,
  useDeleteAppointmentType,
  useUpdateAppointmentType,
} from "@/hooks/useAppointmentTypes"
import { usePeopleTerm } from "@/hooks/usePeopleTerm"
import { useSchedulingPolicy, useUpdateSchedulingPolicy } from "@/hooks/useSchedulingPolicy"
import type { AppointmentTypeResponse, UpdateAppointmentTypeRequest } from "@/types/scheduling"

const CANCEL_OPTIONS = [
  { value: "24", label: "A day before" },
  { value: "48", label: "2 days before" },
  { value: "72", label: "3 days before" },
]

const RESCHEDULE_OPTIONS = [
  { value: "12", label: "12 hours before" },
  { value: "24", label: "A day before" },
  { value: "48", label: "2 days before" },
]

/** Defaults a brand-new service is created with: a standard session. */
const NEW_TYPE_DEFAULTS = {
  name: "New service",
  duration_minutes: 50,
  audience: "existing" as const,
  horizon: 10,
  horizon_unit: "days" as const,
}

/** Names are unique per clinician; the server answers a collision with 409. */
const NAME_TAKEN = "A service with that name already exists."
const SAVE_FAILED = "Couldn't save that change. Please try again."

function saveErrorMessage(err: unknown): string {
  return err instanceof ApiError && err.status === 409 ? NAME_TAKEN : SAVE_FAILED
}

/** "New service", or "New service 2", 3, ... so a second click does not collide. */
function unusedNewTypeName(types: AppointmentTypeResponse[]): string {
  const taken = new Set(types.map((t) => t.name))
  let name = NEW_TYPE_DEFAULTS.name
  for (let n = 2; taken.has(name); n++) name = `${NEW_TYPE_DEFAULTS.name} ${n}`
  return name
}

/**
 * The practice's services (appointment types), in Settings > Services and in the
 * billing setup wizard.
 *
 * `purpose` decides what each row shows, because the two places ask
 * different questions of the same records. Billing needs a name, a length, a
 * fee and a code; when Pablo may offer a type is scheduling's business, so
 * the wizard leaves it out. And the per-type self-book switch, plus the
 * patients' cancel and reschedule cutoffs, only mean anything once the
 * practice lets clients book — until then they are hidden rather than shown
 * disabled. Hidden settings keep their stored values.
 */
export function AppointmentTypesCard({
  purpose = "scheduling",
}: {
  purpose?: "scheduling" | "billing"
} = {}) {
  const people = usePeopleTerm()
  const { data: typesData } = useAppointmentTypes()
  const { data: policy } = useSchedulingPolicy()
  const createType = useCreateAppointmentType()
  const updateType = useUpdateAppointmentType()
  const deleteType = useDeleteAppointmentType()
  const updatePolicy = useUpdateSchedulingPolicy()
  // The defaults are the practice's scheduling policy: owner or admin only.
  const { canEdit, note } = usePracticeAdminAccess()

  const [openId, setOpenId] = useState<string | null>(null)
  const [defaultsOpen, setDefaultsOpen] = useState(false)
  const [deleteTarget, setDeleteTarget] = useState<AppointmentTypeResponse | null>(null)
  const [saveError, setSaveError] = useState<string | null>(null)

  const types = typesData?.data ?? []
  const selfBookOn = Boolean(policy?.self_book_existing || policy?.self_book_new)
  const forScheduling = purpose === "scheduling"
  const defaultNoticeHours = policy?.min_notice_hours ?? 24

  function handleAdd() {
    setSaveError(null)
    createType.mutate(
      { ...NEW_TYPE_DEFAULTS, name: unusedNewTypeName(types) },
      {
        onSuccess: (created) => setOpenId(created.id),
        onError: (err) => setSaveError(saveErrorMessage(err)),
      },
    )
  }

  // Saves to one record go out one at a time, in the order they were made.
  // Two in flight can finish in either order, and the earlier one landing
  // last puts back the value the later one replaced.
  const saves = useRef(new Map<string, Promise<unknown>>())
  function inOrder<T>(key: string, save: () => Promise<T>): Promise<T> {
    const saved = (saves.current.get(key) ?? Promise.resolve()).then(save)
    saves.current.set(
      key,
      saved.catch(() => undefined),
    )
    return saved
  }

  function handleChange(id: string, patch: UpdateAppointmentTypeRequest): Promise<boolean> {
    setSaveError(null)
    return inOrder(id, () => updateType.mutateAsync({ id, data: patch })).then(
      () => true,
      (err: unknown) => {
        setSaveError(saveErrorMessage(err))
        return false
      },
    )
  }

  function handleConfirmDelete() {
    if (!deleteTarget) return
    deleteType.mutate(deleteTarget.id, {
      onSuccess: () => {
        if (openId === deleteTarget.id) setOpenId(null)
        setDeleteTarget(null)
      },
    })
  }

  return (
    <>
      <SettingsCard
        title="Services"
        description={typesData?.migrated ? `Consultation and Intake were added for new ${people.many}; your existing services are unchanged.` : undefined}
        flush
      >
        <div className="px-[22px] pt-1.5 pb-5">
          <ul className="m-0 list-none p-0">
            {types.map((t) => (
              <AppointmentTypeRow
                key={t.id}
                appointmentType={t}
                open={openId === t.id}
                onToggle={() => setOpenId(openId === t.id ? null : t.id)}
                onChange={(patch) => handleChange(t.id, patch)}
                onDelete={() => setDeleteTarget(t)}
                showSelfBook={forScheduling && selfBookOn}
                showOffering={forScheduling}
                defaultNoticeHours={defaultNoticeHours}
              >
                {forScheduling && (
                  <>
                    <ServiceWhen appointmentTypeId={t.id} serviceName={t.name} />
                    <ServiceOwnLimits appointmentTypeId={t.id} />
                  </>
                )}
              </AppointmentTypeRow>
            ))}
          </ul>
          {saveError && (
            <p role="alert" className="mt-2 text-sm text-red-600">
              {saveError}
            </p>
          )}
          <div className="mt-2 flex items-center justify-between gap-3">
            <Button type="button" size="sm" onClick={handleAdd} disabled={createType.isPending}>
              <Plus className="h-4 w-4" />
              Add a service
            </Button>
            {forScheduling && (
              <button
                type="button"
                onClick={() => setDefaultsOpen(!defaultsOpen)}
                className="inline-flex items-center gap-1 border-0 bg-transparent text-[13px] font-semibold text-muted-foreground"
              >
                Defaults for all services
                {defaultsOpen ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
              </button>
            )}
          </div>
        </div>

        {forScheduling && defaultsOpen && policy && (
          <div className="border-t border-border bg-foreground/[0.025]">
            {note && (
              <div className="px-[22px] pt-3">
                <PracticeAdminAccessNote note={note} />
              </div>
            )}
            <SettingsRow
              nested
              label="How much warning before any new booking"
              description="A service can ask for more in its own details."
            >
              <BookingWindowAmount
                label="Default notice"
                value={policy.min_notice_hours}
                units={NOTICE_UNITS}
                min={0}
                disabled={!canEdit}
                onChange={(hours) =>
                  inOrder("policy", () =>
                    updatePolicy.mutateAsync({ min_notice_hours: hours ?? policy.min_notice_hours }),
                  ).then(
                    () => true,
                    () => false,
                  )
                }
              />
            </SettingsRow>
            {/* Cutoffs for the patients' own changes: only once they can book. */}
            {selfBookOn && (
            <>
            <SettingsRow nested label={`${people.Many} may cancel until`} description="Later than this, they have to message you.">
              <Select
                value={String(policy.cancel_cutoff_hours)}
                onValueChange={(v) => updatePolicy.mutate({ cancel_cutoff_hours: Number(v) })}
                disabled={!canEdit}
              >
                <SelectTrigger aria-label="Cancel cutoff">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {CANCEL_OPTIONS.map((o) => (
                    <SelectItem key={o.value} value={o.value}>
                      {o.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </SettingsRow>
            <SettingsRow nested label={`${people.Many} may reschedule until`}>
              <Select
                value={String(policy.reschedule_cutoff_hours)}
                onValueChange={(v) => updatePolicy.mutate({ reschedule_cutoff_hours: Number(v) })}
                disabled={!canEdit}
              >
                <SelectTrigger aria-label="Reschedule cutoff">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {RESCHEDULE_OPTIONS.map((o) => (
                    <SelectItem key={o.value} value={o.value}>
                      {o.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </SettingsRow>
            </>
            )}
          </div>
        )}
      </SettingsCard>

      <Dialog open={deleteTarget != null} onOpenChange={(open) => !open && setDeleteTarget(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Delete {deleteTarget?.name}?</DialogTitle>
            <DialogDescription>
              Appointments already booked as this service keep their time and label. New ones can no longer be
              offered or booked as it.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => setDeleteTarget(null)} disabled={deleteType.isPending}>
              Cancel
            </Button>
            <Button type="button" variant="destructive" onClick={handleConfirmDelete} disabled={deleteType.isPending}>
              Delete service
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  )
}
