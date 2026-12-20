// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import {
  createAppointmentType,
  deleteAppointmentType,
  getServiceWhen,
  listAppointmentTypes,
  saveServiceWhen,
  updateAppointmentType,
} from "@/lib/api/appointmentTypes"
import { queryKeys } from "@/lib/api/queryKeys"
import type {
  AppointmentTypeListResponse,
  CreateAppointmentTypeRequest,
  UpdateAppointmentTypeRequest,
  WhenDay,
} from "@/types/scheduling"
import { useAuthMutation, useAuthQuery } from "./useAuthQuery"

export function useAppointmentTypes(token?: string) {
  return useAuthQuery({
    queryKey: queryKeys.appointmentTypes.list(),
    queryFn: (): Promise<AppointmentTypeListResponse> => listAppointmentTypes(token),
    staleTime: 60 * 1000,
  })
}

export function useCreateAppointmentType(token?: string) {
  return useAuthMutation({
    mutationFn: (data: CreateAppointmentTypeRequest) => createAppointmentType(data, token),
    invalidateKeys: [queryKeys.appointmentTypes.all],
  })
}

export function useUpdateAppointmentType(token?: string) {
  return useAuthMutation({
    mutationFn: ({ id, data }: { id: string; data: UpdateAppointmentTypeRequest }) =>
      updateAppointmentType(id, data, token),
    invalidateKeys: [queryKeys.appointmentTypes.all],
  })
}

export function useDeleteAppointmentType(token?: string) {
  return useAuthMutation({
    mutationFn: (id: string) => deleteAppointmentType(id, token),
    invalidateKeys: [queryKeys.appointmentTypes.all],
  })
}

/** When one of the caller's services is offered, as seven days. */
export function useServiceWhen(appointmentTypeId: string) {
  return useAuthQuery({
    queryKey: queryKeys.availability.serviceWhen(appointmentTypeId),
    queryFn: () => getServiceWhen(appointmentTypeId),
    staleTime: 60 * 1000,
  })
}

/** Saves the whole week. Its answer carries the warnings, which a reread does not. */
export function useSaveServiceWhen(appointmentTypeId: string) {
  return useAuthMutation({
    mutationFn: (days: WhenDay[]) => saveServiceWhen(appointmentTypeId, days),
    onSuccess: (data, _days, queryClient) =>
      queryClient.setQueryData(queryKeys.availability.serviceWhen(appointmentTypeId), data),
    invalidateKeys: [queryKeys.availability.all],
  })
}
