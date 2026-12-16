// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import type {
  AppointmentListResponse,
  AppointmentResponse,
  CreateAppointmentRequest,
  CreateRecurringAppointmentRequest,
  EditSeriesRequest,
  UpdateAppointmentRequest,
} from "@/types/scheduling"
import {
  cancelAppointment,
  cancelAppointmentSeries,
  createAppointment,
  createRecurringAppointment,
  editAppointmentSeries,
  getAppointment,
  listAppointments,
  updateAppointment,
} from "@/lib/api/scheduling"
import { queryKeys } from "@/lib/api/queryKeys"
import { withCalendarFreshness } from "./calendarFreshness"
import { withDashboard } from "./dashboardFreshness"
import { useAuthQuery, useAuthMutation } from "./useAuthQuery"

/**
 * What an appointment write leaves stale besides appointments: the dashboard,
 * and where each floating block sits, since a booking can push one along the
 * day or leave it no room.
 */
function afterAppointmentWrite(keys: readonly (readonly unknown[])[]) {
  return withDashboard([...keys, queryKeys.availability.floatingBlocksAll()])
}

export function useAppointmentList(start: string, end: string, token?: string) {
  return useAuthQuery(
    withCalendarFreshness({
      queryKey: queryKeys.appointments.list({ start, end }),
      queryFn: () => listAppointments(start, end, token),
      staleTime: 60 * 1000,
      enabled: !!start && !!end,
    }),
  )
}

export function useAppointment(appointmentId: string | undefined) {
  return useAuthQuery<AppointmentResponse>({
    queryKey: queryKeys.appointments.detail(appointmentId ?? ""),
    queryFn: () => getAppointment(appointmentId!),
    enabled: !!appointmentId,
  })
}

/** Range params a list query was created with, read back off its query key. */
function listRangeOf(queryKey: readonly unknown[]): { start: string; end: string } | undefined {
  const params = queryKey[2]
  if (!params || typeof params !== "object") return undefined
  const { start, end } = params as { start?: unknown; end?: unknown }
  return typeof start === "string" && typeof end === "string" ? { start, end } : undefined
}

export function useCreateAppointment(token?: string) {
  return useAuthMutation<AppointmentResponse, CreateAppointmentRequest>({
    mutationFn: (data) => createAppointment(data, token),
    onSuccess: (appointment, _variables, queryClient) => {
      const startAt = new Date(appointment.start_at).getTime()
      const cachedLists = queryClient.getQueriesData<AppointmentListResponse>({
        queryKey: queryKeys.appointments.lists(),
      })
      for (const [queryKey, cached] of cachedLists) {
        const range = listRangeOf(queryKey)
        if (!cached || !range) continue
        const rangeStart = new Date(range.start).getTime()
        const rangeEnd = new Date(range.end).getTime()
        if (startAt < rangeStart || startAt >= rangeEnd) continue
        queryClient.setQueryData<AppointmentListResponse>(queryKey, {
          ...cached,
          data: [...cached.data, appointment],
          total: cached.total + 1,
        })
      }
    },
    // The append above is an OPTIMISATION, not the consistency mechanism: it
    // puts the appointment on the grid without a round-trip. This is what makes
    // the grid eventually agree with the server — ordering, any field the
    // server computed, and every cached range the walk above did not visit
    // (a range whose entry had not loaded yet is skipped, and `total` is the
    // list's own count rather than a recomputation).
    //
    // Restored after being dropped in #742. A booked appointment failing to
    // appear is the bug this hook exists to prevent, so it should not hinge on
    // a single mechanism: if the append misses, the refetch still corrects it.
    // Scoped to lists() rather than all() so unrelated detail queries survive.
    invalidateKeys: afterAppointmentWrite([queryKeys.appointments.lists()]),
  })
}

export function useCreateRecurringAppointment(token?: string) {
  return useAuthMutation<AppointmentListResponse, CreateRecurringAppointmentRequest>({
    mutationFn: (data) => createRecurringAppointment(data, token),
    invalidateKeys: afterAppointmentWrite([queryKeys.appointments.lists()]),
  })
}

export function useUpdateAppointment(token?: string) {
  return useAuthMutation<
    AppointmentResponse,
    { appointmentId: string; data: UpdateAppointmentRequest },
    AppointmentResponse
  >({
    mutationFn: ({ appointmentId, data }) =>
      updateAppointment(appointmentId, data, token),
    invalidateKeys: afterAppointmentWrite([queryKeys.appointments.all]),
    optimistic: {
      queryKey: ({ appointmentId }) =>
        queryKeys.appointments.detail(appointmentId),
      updater: (previous, { data }) => ({ ...previous, ...data }),
    },
  })
}

export function useCancelAppointment(token?: string) {
  return useAuthMutation({
    mutationFn: (appointmentId: string) => cancelAppointment(appointmentId, token),
    invalidateKeys: afterAppointmentWrite([queryKeys.appointments.all]),
  })
}

export function useEditAppointmentSeries(token?: string) {
  return useAuthMutation<
    AppointmentListResponse,
    { appointmentId: string; data: EditSeriesRequest }
  >({
    mutationFn: ({ appointmentId, data }) =>
      editAppointmentSeries(appointmentId, data, token),
    invalidateKeys: afterAppointmentWrite([queryKeys.appointments.all]),
  })
}

export function useCancelAppointmentSeries(token?: string) {
  return useAuthMutation<AppointmentListResponse, string>({
    mutationFn: (appointmentId) => cancelAppointmentSeries(appointmentId, token),
    invalidateKeys: afterAppointmentWrite([queryKeys.appointments.all]),
  })
}
