// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import {
  fetchBalanceAdjustments,
  fetchBalances,
  fetchBillingReport,
  fetchUnbilledQueue,
} from "@/lib/api/billing"
import { ApiError } from "@/lib/api/client"
import { queryKeys } from "@/lib/api/queryKeys"
import type { BalanceAdjustmentsResponse, BillingReportResponse } from "@/types/billingReport"
import type { UnbilledQueueResponse } from "@/types/billing"
import type { BalancesResponse } from "@/types/payments"
import { useAuthQuery } from "./useAuthQuery"

export function useUnbilledQueue(token?: string) {
  return useAuthQuery<UnbilledQueueResponse>({
    queryKey: queryKeys.billing.unbilledQueue(),
    queryFn: () => fetchUnbilledQueue(token),
  })
}

/** Clients carrying a balance, oldest first. */
export function useBalances(token?: string) {
  return useAuthQuery<BalancesResponse>({
    queryKey: queryKeys.billing.balances(),
    queryFn: () => fetchBalances(token),
  })
}

/** Aging, payer mix, collections rate and claim-to-payment lag for a window. */
export function useBillingReport(from: string, to: string, token?: string) {
  return useAuthQuery<BillingReportResponse>({
    queryKey: queryKeys.billing.report({ from, to }),
    queryFn: () => fetchBillingReport(from, to, token),
  })
}

/**
 * Write-offs of a balance an insurance claim produced. A 403 means the caller
 * is neither a practice admin nor a biller, so it is not retried.
 */
export function useBalanceAdjustments(from: string, to: string, token?: string) {
  return useAuthQuery<BalanceAdjustmentsResponse>({
    queryKey: queryKeys.billing.balanceAdjustments({ from, to }),
    queryFn: () => fetchBalanceAdjustments(from, to, token),
    retry: (count, error) => !(error instanceof ApiError && error.status === 403) && count < 3,
  })
}
