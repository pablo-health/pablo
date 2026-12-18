// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { AppointmentTypesCard } from "../AppointmentTypesCard"
import { BookingLinkSettings } from "../BookingLinkSettings"
import { SchedulingEmailReplies, SchedulingExtras } from "../settingsSlots.extensions"
import { SettingsCard } from "../ui"
import { useConfig } from "@/lib/config"
import { usePeopleTerm } from "@/hooks/usePeopleTerm"

/**
 * Practice > Services: the services a practice offers, then the public
 * booking pages until the one booking flow replaces them.
 */
export function ServicesPage() {
  const { publicBookingEnabled } = useConfig()
  const people = usePeopleTerm()

  return (
    <>
      <AppointmentTypesCard />

      <SchedulingExtras />

      {publicBookingEnabled && (
        <SettingsCard
          title="Public booking pages"
          description={`Pages where ${people.many} pick a time. Each page books at a fixed length.`}
        >
          <BookingLinkSettings />
        </SettingsCard>
      )}

      <SchedulingEmailReplies />
    </>
  )
}
