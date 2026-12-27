// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import {
  cancelRemovedAppointment,
  fetchLeaverClients,
  fetchRemovedAppointments,
  reassignRemovedAppointment,
  removePracticeMember,
  rescheduleRemovedAppointment,
  type LeaverClientsResponse,
  type RemovedAppointmentChange,
  type RemovedAppointmentsResponse,
  type RemovePracticeMemberRequest,
} from "@/lib/api/practiceMembers"
import { queryKeys } from "@/lib/api/queryKeys"
import { useAuthMutation, useAuthQuery } from "./useAuthQuery"

/** The clients a clinician is primary for, and who may take them; null fetches nothing. */
export function useLeaverClients(userId: string | null) {
  return useAuthQuery<LeaverClientsResponse>({
    queryKey: queryKeys.practiceMembers.clients(userId ?? ""),
    queryFn: () => fetchLeaverClients(userId ?? ""),
    enabled: userId !== null,
  })
}

/** Hand a clinician's clients over and remove them from the practice. */
export function useRemovePracticeMember() {
  return useAuthMutation<
    { clients_handed_over: number },
    { userId: string; body: RemovePracticeMemberRequest }
  >({
    mutationFn: ({ userId, body }) => removePracticeMember(userId, body),
    invalidateKeys: [queryKeys.practiceAdmins.all, queryKeys.practiceMembers.all, queryKeys.patients.all],
  })
}

/** Upcoming appointments of clinicians who have left the practice. */
export function useRemovedAppointments() {
  return useAuthQuery<RemovedAppointmentsResponse>({
    queryKey: queryKeys.practiceMembers.removedAppointments,
    queryFn: () => fetchRemovedAppointments(),
  })
}

/** Reassign, reschedule or cancel one of them. */
export function useRearrangeRemovedAppointment() {
  return useAuthMutation<RemovedAppointmentChange, RemovedAppointmentAction>({
    mutationFn: (action) => {
      if (action.kind === "reassign") return reassignRemovedAppointment(action.id, action.clinicianId)
      if (action.kind === "reschedule") return rescheduleRemovedAppointment(action.id, action.startAt)
      return cancelRemovedAppointment(action.id)
    },
    invalidateKeys: [queryKeys.practiceMembers.removedAppointments, queryKeys.appointments.all],
  })
}

export type RemovedAppointmentAction =
  | { kind: "reassign"; id: string; clinicianId: string }
  | { kind: "reschedule"; id: string; startAt: string }
  | { kind: "cancel"; id: string }
