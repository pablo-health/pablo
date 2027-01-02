// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { useState } from "react"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { AppointmentTypeRow } from "@/components/settings/AppointmentTypeRow"
import { ServiceOwnLimits } from "./ServiceOwnLimits"
import { WhenEditor } from "./ServiceWhen"
import { ApiError } from "@/lib/api/client"
import { formatCents } from "@/lib/money"
import {
  setPracticeServiceClinicians,
  setPracticeServiceWhen,
  updatePracticeService,
  type ServiceKey,
} from "@/lib/api/practiceServices"
import { usePracticeServiceWrite } from "@/hooks/usePracticeServices"
import { cn } from "@/lib/utils"
import type {
  AppointmentTypeResponse,
  PracticeService,
  PracticeServicesResponse,
  UpdateAppointmentTypeRequest,
  WhenDay,
} from "@/types/scheduling"

type Clinician = PracticeServicesResponse["clinicians"][number]

export const serviceKey = (s: PracticeService): ServiceKey => ({ name: s.name, minutes: s.duration_minutes })

/** One string per service, for a list key or which row is open. */
export const serviceId = (s: PracticeService): string => `${s.name}\n${s.duration_minutes}`

/** The number of upcoming appointments a 409 `UPCOMING_APPOINTMENTS` names, or null for any other error. */
export function upcomingCount(err: unknown): number | null {
  return err instanceof ApiError && err.code === "UPCOMING_APPOINTMENTS" ? Number(err.details?.count ?? 0) : null
}

/** "{who} has 3 upcoming Intake appointments. They stay booked, ..." */
export function upcomingLine(who: string, count: number, serviceName = ""): string {
  const what = [serviceName, count === 1 ? "appointment" : "appointments"].filter(Boolean).join(" ")
  const stay = count === 1 ? "It stays booked, with its time and label." : "They stay booked, with their time and label."
  return `${who} has ${count} upcoming ${what}. ${stay}`
}

/** The question a fee or code edit asks when clinicians' fees or codes differ. */
function sameValueQuestion(serviceName: string, patch: UpdateAppointmentTypeRequest) {
  if ("cpt" in patch) {
    return {
      title: `Use one service code for ${serviceName}?`,
      body: patch.cpt ? `Everyone who offers it will use ${patch.cpt}.` : "Everyone who offers it will have no service code.",
      action: "Use this code",
    }
  }
  const cents = patch.default_fee_cents
  let body = "Everyone who offers it will have no fee set."
  if (cents === 0) body = "Everyone who offers it will offer it free."
  else if (cents != null) body = `Everyone who offers it will charge ${formatCents(cents)}.`
  return {
    title: `Set one fee for ${serviceName}?`,
    body,
    action: "Use this fee",
  }
}

/** The row's shape. A field in `varies` holds a stand-in the row does not show. */
function asRowType(s: PracticeService): AppointmentTypeResponse {
  return {
    id: serviceId(s),
    user_id: "",
    name: s.name,
    duration_minutes: s.duration_minutes,
    default_fee_cents: s.default_fee_cents,
    cpt: s.cpt,
    audience: s.audience ?? "existing",
    min_notice_hours: s.min_notice_hours,
    earliest_offer_business_days: s.earliest_offer_business_days ?? 0,
    horizon: s.horizon ?? 10,
    horizon_unit: s.horizon_unit ?? "days",
    self_bookable: s.self_bookable ?? false,
    offerable: s.offerable ?? false,
    where_offered: s.where_offered ?? "either",
    created_at: null,
    updated_at: null,
  }
}

const WEEK_OF_ANY: WhenDay[] = Array.from({ length: 7 }, (_, day) => ({ day_of_week: day, offered: "any", ranges: [] }))

/** "Who offers it": one chip per clinician. The last one offering it cannot be turned off. */
export function ServiceWho({
  service,
  clinicians,
  onError,
}: {
  service: PracticeService
  clinicians: Clinician[]
  onError: (err: unknown) => void
}) {
  const write = usePracticeServiceWrite()
  const [stopping, setStopping] = useState<Clinician | null>(null)
  const [upcoming, setUpcoming] = useState<number | null>(null)
  const offered = new Set(service.offered_by)

  function send(userIds: string[], keep?: "keep") {
    return write.mutateAsync(() => setPracticeServiceClinicians(serviceKey(service), userIds, keep))
  }

  function close() {
    setStopping(null)
    setUpcoming(null)
  }

  function stop() {
    if (!stopping) return
    const rest = service.offered_by.filter((id) => id !== stopping.user_id)
    send(rest, upcoming === null ? undefined : "keep").then(close, (err: unknown) => {
      const count = upcomingCount(err)
      if (count !== null) return setUpcoming(count)
      close()
      onError(err)
    })
  }

  return (
    <div className="grid gap-1.5" data-testid="service-who">
      <span className="text-[12.5px] font-semibold text-foreground">Who offers it</span>
      <div className="flex flex-wrap gap-1.5">
        {clinicians.map((c) => {
          const on = offered.has(c.user_id)
          return (
            <button
              key={c.user_id}
              type="button"
              aria-pressed={on}
              disabled={write.isPending || (on && offered.size === 1)}
              onClick={() => (on ? setStopping(c) : send([...service.offered_by, c.user_id]).catch(onError))}
              className={cn(
                "rounded-full border px-3 py-1 text-[12.5px] font-semibold transition-colors disabled:cursor-default",
                on ? "border-primary-500 bg-primary-500/15 text-foreground" : "border-border text-muted-foreground"
              )}
            >
              {c.name}
            </button>
          )
        })}
      </div>

      <Dialog open={stopping != null} onOpenChange={(open) => !open && close()}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>
              Stop offering {service.name} with {stopping?.name}?
            </DialogTitle>
            <DialogDescription>
              {upcoming === null
                ? "Appointments already booked keep their time and label."
                : upcomingLine(stopping?.name ?? "", upcoming, service.name)}
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={close} disabled={write.isPending}>
              Cancel
            </Button>
            <Button type="button" variant="destructive" onClick={stop} disabled={write.isPending}>
              Stop offering
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}

/** "When it's offered" for everyone who offers the service. */
function PracticeWhen({ service }: { service: PracticeService }) {
  const write = usePracticeServiceWrite()
  const [settingForEveryone, setSettingForEveryone] = useState(false)

  if (service.when_varies && !settingForEveryone) {
    return (
      <div className="grid gap-1.5" data-testid="service-when">
        <span className="text-[12.5px] font-semibold text-foreground">When it&apos;s offered</span>
        <div className="flex flex-wrap items-center gap-3 text-[12.5px] text-muted-foreground">
          Different for each clinician.
          <Button type="button" variant="outline" size="sm" onClick={() => setSettingForEveryone(true)}>
            Set for everyone
          </Button>
        </div>
      </div>
    )
  }
  return (
    <WhenEditor
      saved={service.when ?? WEEK_OF_ANY}
      whenever="Whenever each clinician is working"
      serviceName={service.name}
      unsaved={service.when_varies}
      save={(days) => write.mutateAsync(() => setPracticeServiceWhen(serviceKey(service), days)).then(() => [])}
    />
  )
}

/**
 * The practice's services, for the owner or an admin in a practice of two or more
 * clinicians. Each edit is written to every clinician who offers the service.
 */
export function PracticeServiceList({
  practice,
  ownTypeIds,
  openId,
  setOpenId,
  onDelete,
  onError,
  showSelfBook,
  defaultNoticeHours,
}: {
  practice: PracticeServicesResponse
  /** The caller's own services, whose limits are theirs to see. */
  ownTypeIds: ReadonlySet<string>
  openId: string | null
  setOpenId: (id: string | null) => void
  onDelete: (service: PracticeService) => void
  onError: (err: unknown) => void
  showSelfBook: boolean
  defaultNoticeHours: number
}) {
  const write = usePracticeServiceWrite()
  // A fee or code edit the server held back because the copies differ.
  const [sameFee, setSameFee] = useState<{ service: PracticeService; patch: UpdateAppointmentTypeRequest } | null>(null)
  const question = sameFee && sameValueQuestion(sameFee.service.name, sameFee.patch)

  function change(service: PracticeService, patch: UpdateAppointmentTypeRequest, confirm = false): Promise<boolean> {
    return write.mutateAsync(() => updatePracticeService(serviceKey(service), { ...patch, confirm })).then(
      (saved) => {
        // A rename or a new length is a new key: keep the row open.
        if (openId === serviceId(service)) setOpenId(serviceId(saved as PracticeService))
        return true
      },
      (err: unknown) => {
        if (err instanceof ApiError && err.code === "FEE_VARIES") setSameFee({ service, patch })
        else onError(err)
        return false
      }
    )
  }

  return (
    <>
      <ul className="m-0 list-none p-0">
        {practice.data.map((s) => {
          const id = serviceId(s)
          const ownId = Object.values(s.type_ids).find((typeId) => ownTypeIds.has(typeId))
          return (
            <AppointmentTypeRow
              key={id}
              appointmentType={asRowType(s)}
              varies={s.varies}
              open={openId === id}
              onToggle={() => setOpenId(openId === id ? null : id)}
              onChange={(patch) => change(s, patch)}
              onDelete={() => onDelete(s)}
              showSelfBook={showSelfBook}
              showOffering
              defaultNoticeHours={defaultNoticeHours}
            >
              <ServiceWho service={s} clinicians={practice.clinicians} onError={onError} />
              <PracticeWhen service={s} />
              {ownId && <ServiceOwnLimits appointmentTypeId={ownId} />}
            </AppointmentTypeRow>
          )
        })}
      </ul>

      <Dialog open={sameFee != null} onOpenChange={(open) => !open && setSameFee(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{question?.title}</DialogTitle>
            <DialogDescription>{question?.body}</DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => setSameFee(null)} disabled={write.isPending}>
              Cancel
            </Button>
            <Button
              type="button"
              onClick={() => {
                if (!sameFee) return
                void change(sameFee.service, sameFee.patch, true).then(() => setSameFee(null))
              }}
              disabled={write.isPending}
            >
              {question?.action}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  )
}
