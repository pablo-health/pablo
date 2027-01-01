// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { Calendar, ChevronDown, ChevronUp, UserPlus } from "lucide-react"
import Link from "next/link"
import type { ReactNode } from "react"
import { Button } from "@/components/ui/button"
import { SegmentedControl, SettingsBadge, Toggle } from "@/components/settings/ui"
import { BookingWindowAmount, formatAmount, HORIZON_UNITS, NOTICE_UNITS } from "@/components/settings/BookingWindowAmount"
import { SchedulingTypeExtras } from "@/components/settings/settingsSlots.extensions"
import { ServiceBasics } from "@/components/settings/services/ServiceBasics"
import { ServiceWhere } from "@/components/settings/services/ServiceWhere"
import { Varies } from "@/components/settings/services/Varies"
import { usePeopleTerm } from "@/hooks/usePeopleTerm"
import { type PeopleWords } from "@/lib/peopleTerm"
import { cn } from "@/lib/utils"
import type {
  AppointmentAudience,
  AppointmentTypeResponse,
  UpdateAppointmentTypeRequest,
} from "@/types/scheduling"

// Only the labels follow the clinician's word; the stored audience values don't.
function audienceLabels(people: PeopleWords): Record<AppointmentAudience, string> {
  return {
    new: `New ${people.many}`,
    existing: `Existing ${people.many}`,
    both: "Anyone",
  }
}

function audienceOptions(people: PeopleWords): { value: AppointmentAudience; label: string }[] {
  const labels = audienceLabels(people)
  return [
    { value: "new", label: labels.new },
    { value: "existing", label: labels.existing },
    { value: "both", label: labels.both },
  ]
}


export function AppointmentTypeRow({
  appointmentType,
  open,
  onToggle,
  onChange,
  onDelete,
  showSelfBook,
  showOffering,
  defaultNoticeHours,
  varies = [],
  children,
}: {
  appointmentType: AppointmentTypeResponse
  open: boolean
  onToggle: () => void
  /** Resolves false when the save failed. */
  onChange: (patch: UpdateAppointmentTypeRequest) => Promise<boolean>
  onDelete: () => void
  /** The per-type self-book switch. Only where the practice lets clients book at all. */
  showSelfBook: boolean
  /** When Pablo may offer this type, and how much warning it needs. */
  showOffering: boolean
  defaultNoticeHours: number
  /** Fields whose copies differ across the clinicians who offer it: none is shown as chosen. */
  varies?: readonly string[]
  /** More of the service, shown under where it happens. */
  children?: ReactNode
}) {
  const people = usePeopleTerm()
  const isNewPatientType = appointmentType.audience === "new"
  const notice = appointmentType.min_notice_hours ?? defaultNoticeHours
  const fee = appointmentType.default_fee_cents
  const v = (field: keyof AppointmentTypeResponse) => varies.includes(field)
  const windowVaries = v("min_notice_hours") || v("horizon") || v("horizon_unit")

  return (
    <li className="block p-0">
      <div className="flex items-center gap-3.5 py-3">
        <button
          type="button"
          onClick={onToggle}
          aria-expanded={open}
          className="flex min-w-0 flex-1 items-center gap-3 border-0 bg-transparent p-0 text-left [font:inherit]"
        >
          <div
            className={cn(
              "grid h-8 w-8 shrink-0 place-items-center rounded-[9px]",
              isNewPatientType ? "bg-accent-300/25 text-accent-500" : "bg-primary-500/20 text-primary-700"
            )}
          >
            {isNewPatientType ? <UserPlus className="h-4 w-4" aria-hidden="true" /> : <Calendar className="h-4 w-4" aria-hidden="true" />}
          </div>
          <div className="min-w-0">
            <div className="flex items-center gap-2 text-sm font-semibold text-foreground">
              <span>{appointmentType.name}</span>
              <span className="font-medium text-muted-foreground">
                {appointmentType.duration_minutes} min
                {v("default_fee_cents") ? (
                  <> &middot; Fee varies by clinician</>
                ) : (
                  fee != null && <> &middot; {fee === 0 ? "Free" : `$${fee / 100}`}</>
                )}
              </span>
              {!v("audience") && (
              <SettingsBadge tone={appointmentType.audience === "new" ? "sky" : appointmentType.audience === "both" ? "mute" : "honey"}>
                {audienceLabels(people)[appointmentType.audience]}
              </SettingsBadge>
              )}
            </div>
            {showOffering && windowVaries && (
              <small className="mt-0.5 block text-[12.5px] text-muted-foreground" data-testid="appointment-type-offering">
                How far ahead it can be booked varies by clinician
              </small>
            )}
            {showOffering && !windowVaries && (
              <small className="mt-0.5 block text-[12.5px] text-muted-foreground" data-testid="appointment-type-offering">
                Bookable from {formatAmount(notice, NOTICE_UNITS)}
                {appointmentType.min_notice_hours == null ? " (default)" : ""} to{" "}
                {formatAmount(appointmentType.horizon, HORIZON_UNITS)} ahead
              </small>
            )}
          </div>
        </button>
        <div className="flex shrink-0 items-center gap-[18px]">
          <SchedulingTypeExtras appointmentType={appointmentType} onChange={onChange} />
          {showSelfBook && (
            <label className="grid justify-items-center gap-1 text-[10.5px] font-bold uppercase tracking-[0.08em] text-muted-foreground">
              Self-book
              <Toggle
                checked={appointmentType.self_bookable && !v("self_bookable")}
                onChange={(v) => onChange({ self_bookable: v })}
                label={`${appointmentType.name} self-book`}
              />
              {v("self_bookable") && <span className="font-normal normal-case tracking-normal">Varies</span>}
            </label>
          )}
          <Button type="button" variant="ghost" size="icon-sm" onClick={onToggle} aria-label={open ? "Collapse" : "Expand"}>
            {open ? <ChevronUp className="h-4 w-4" /> : <ChevronDown className="h-4 w-4" />}
          </Button>
        </div>
      </div>

      {open && (
        <div className="ml-11 mb-3 grid gap-3.5 rounded-xl border border-border bg-foreground/[0.04] p-[18px]">
          <ServiceBasics appointmentType={appointmentType} onChange={onChange} varies={varies} />

          <div className="grid gap-1">
            <span className="text-[12.5px] font-semibold text-foreground">
              Who is this for?{v("audience") && <Varies />}
            </span>
            <SegmentedControl
              label="Who is this for?"
              value={v("audience") ? null : appointmentType.audience}
              onChange={(value) => onChange({ audience: value })}
              options={audienceOptions(people)}
            />
          </div>

          <ServiceWhere saved={v("where_offered") ? null : appointmentType.where_offered} onChange={onChange} />
          {children}

          {showOffering && (
          <div className="grid gap-2 text-[12.5px] font-semibold text-foreground" data-testid="appointment-type-offering-fields">
            <div className="flex flex-wrap items-center gap-2">
              {people.Many} can book as soon as
              <BookingWindowAmount
                label="As soon as"
                value={appointmentType.min_notice_hours}
                units={NOTICE_UNITS}
                min={0}
                defaultTotal={defaultNoticeHours}
                varies={v("min_notice_hours")}
                onChange={(hours) => onChange({ min_notice_hours: hours })}
              />
              {appointmentType.min_notice_hours != null && !v("min_notice_hours") && "from now"}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              and as far ahead as
              <BookingWindowAmount
                label="As far ahead as"
                value={appointmentType.horizon}
                units={HORIZON_UNITS}
                min={1}
                varies={v("horizon") || v("horizon_unit")}
                onChange={(days) => onChange({ horizon: days ?? appointmentType.horizon, horizon_unit: "days" })}
              />
            </div>
          </div>
          )}

          <div className="flex items-center justify-between gap-3">
            <span className="text-[12.5px] text-muted-foreground">
              {showOffering && (
                <>
                  Times also depend on your week in{" "}
                  <Link href="/dashboard/settings/availability" className="underline">
                    Availability
                  </Link>
                  .
                </>
              )}
            </span>
            <Button type="button" variant="destructive" size="sm" onClick={onDelete}>
              Delete service
            </Button>
          </div>
        </div>
      )}
    </li>
  )
}
