// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import type { QueryClient } from "@tanstack/react-query"
import {
  addGroupMember,
  createGroup,
  endGroup,
  getClientGroups,
  getGroup,
  listGroupSessions,
  listGroups,
  removeGroupMember,
  updateGroup,
} from "@/lib/api/groups"
import { queryKeys } from "@/lib/api/queryKeys"
import type {
  ClientGroups,
  CreateGroupRequest,
  GroupDetail,
  GroupList,
  UpdateGroupRequest,
} from "@/types/groups"
import { withCalendarFreshness } from "./calendarFreshness"
import { withDashboard } from "./dashboardFreshness"
import { useAuthMutation, useAuthQuery } from "./useAuthQuery"

// The list, every range of meetings on the calendar, the clients' charts, and Today.
const afterWrite = withDashboard([
  queryKeys.groups.list(),
  queryKeys.groups.allSessions(),
  queryKeys.groups.clients(),
])

// Every write answers with the whole group, so the home page shows it at once.
function keep(data: GroupDetail, _vars: unknown, queryClient: QueryClient) {
  queryClient.setQueryData(queryKeys.groups.detail(data.id), data)
}

export function useGroups() {
  return useAuthQuery<GroupList>({
    queryKey: queryKeys.groups.list(),
    queryFn: () => listGroups(),
  })
}

/** One client's groups, for the Groups card on their chart. */
export function useClientGroups(patientId: string) {
  return useAuthQuery<ClientGroups>({
    queryKey: queryKeys.groups.client(patientId),
    queryFn: () => getClientGroups(patientId),
  })
}

/** The meetings of groups the clinician leads in a range, for the calendar. */
export function useGroupSessions(start: string, end: string) {
  return useAuthQuery(
    withCalendarFreshness({
      queryKey: queryKeys.groups.sessions({ start, end }),
      queryFn: () => listGroupSessions(start, end),
      staleTime: 60 * 1000,
    }),
  )
}

export function useGroup(groupId: string) {
  return useAuthQuery<GroupDetail>({
    queryKey: queryKeys.groups.detail(groupId),
    queryFn: () => getGroup(groupId),
  })
}

export function useCreateGroup() {
  return useAuthMutation<GroupDetail, CreateGroupRequest>({
    mutationFn: (data) => createGroup(data),
    invalidateKeys: afterWrite,
    onSuccess: keep,
  })
}

export function useUpdateGroup(groupId: string) {
  return useAuthMutation<GroupDetail, UpdateGroupRequest>({
    mutationFn: (data) => updateGroup(groupId, data),
    invalidateKeys: afterWrite,
    onSuccess: keep,
  })
}

export function useEndGroup(groupId: string) {
  return useAuthMutation<GroupDetail, void>({
    mutationFn: () => endGroup(groupId),
    invalidateKeys: afterWrite,
    onSuccess: keep,
  })
}

/** Takes the group id with the client, so setting up a group can add members to it. */
export function useAddGroupMember() {
  return useAuthMutation<GroupDetail, { groupId: string; patientId: string }>({
    mutationFn: ({ groupId, patientId }) => addGroupMember(groupId, patientId),
    invalidateKeys: afterWrite,
    onSuccess: keep,
  })
}

export function useRemoveGroupMember(groupId: string) {
  return useAuthMutation<GroupDetail, string>({
    mutationFn: (patientId) => removeGroupMember(groupId, patientId),
    invalidateKeys: afterWrite,
    onSuccess: keep,
  })
}
