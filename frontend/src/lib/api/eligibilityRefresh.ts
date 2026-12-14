// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Eligibility refresh API client: wraps `app.routes.eligibility_refresh`.
 * The report's rows carry fields, not sentences; the page writes the copy.
 */

import { get, post } from "./client"

const RUNS = "/api/eligibility/refresh-runs"

export type RefreshPassKind = "primary" | "carveout" | "service_type" | "recheck"

export type RefreshReportGroup =
  | "coverage_ended"
  | "plan_changed"
  | "check_failed"
  | "carveout"
  | "authorization"
  | "active"

export interface RefreshPass {
  pass_kind: RefreshPassKind
  service_type: string
  ordinal: number
  status: string
  check_count: number
  completed: number
  failed: number
  pending: number
  started_at: string
  finished_at: string | null
}

export interface RefreshRun {
  id: string
  status: string
  total: number
  check_count: number
  started_at: string
  finished_at: string | null
  passes: RefreshPass[]
}

export interface RefreshReportRow {
  patient_id: string
  first_name: string
  last_name: string
  group: RefreshReportGroup
  also: RefreshReportGroup[]
  answered_by: RefreshPassKind | null
  answered_service_type: string | null
  checked_at: string | null
  plan_name: string | null
  plan_on_file: string | null
  copay_cents: number | null
  coinsurance_pct: number | null
  deductible_remaining_cents: number | null
  carveout_name: string | null
  error_code: string | null
  error_detail: string | null
}

/** Payer-level counts from every refresh that has checked this payer; no client field. */
export interface PayerProfile {
  payer_id: string
  answered: number
  service_types: Record<string, { checks: number; answered: number }>
  carveouts: { administrator: string; administrator_payer_id: string | null; count: number }[]
  pass_checks: Partial<Record<RefreshPassKind, number>>
  reject_codes: Record<string, number>
  follow_ups: Record<string, boolean[]>
  response_seconds: number[]
  median_response_seconds: number | null
}

export interface RefreshReportPayer {
  payer_id: string
  name: string
  profile: PayerProfile | null
}

export interface RefreshReport {
  run_id: string
  started_at: string
  finished_at: string | null
  clients_checked: number
  check_count: number
  needs_action: number
  rows: RefreshReportRow[]
  payers: RefreshReportPayer[]
}

const OPEN_STATUSES = new Set(["queued", "running"])

export function isRunOpen(run: RefreshRun | null | undefined): boolean {
  return !!run && OPEN_STATUSES.has(run.status)
}

export async function getLatestRefreshRun(): Promise<RefreshRun | null> {
  return get<RefreshRun | null>(`${RUNS}/latest`)
}

export async function startRefreshRun(): Promise<RefreshRun> {
  return post<RefreshRun>(RUNS, {})
}

export async function getRefreshReport(runId: string): Promise<RefreshReport> {
  return get<RefreshReport>(`${RUNS}/${runId}/report`)
}
