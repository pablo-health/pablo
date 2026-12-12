// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { useQuery } from "@tanstack/react-query"
import { queryKeys } from "@/lib/api/queryKeys"
import { getUserProfile } from "@/lib/api/users"

/** The signed-in user's own profile; its `id` is the one rows carry as `user_id`. */
export function useUserProfile() {
  return useQuery({
    queryKey: queryKeys.user.profile(),
    queryFn: () => getUserProfile(),
    staleTime: 5 * 60 * 1000,
  })
}
