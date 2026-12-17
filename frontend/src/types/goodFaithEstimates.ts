// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/** Good Faith Estimates, as `app.models.good_faith_estimate` sends them. */

export type EstimateStatus = "draft" | "issued" | "superseded" | "void"

export type EstimateDelivery = "packet_signature" | "portal" | "clinician"

export type ReissueReason =
  | "services_changed"
  | "frequency_changed"
  | "fee_changed"
  | "period_ending"
  | "client_request"

export interface EstimateLine {
  description: string
  service_code: string | null
  unit_cents: number | null
  quantity: number
  total_cents?: number | null
}

export interface GoodFaithEstimate {
  id: string
  patient_id: string
  status: EstimateStatus
  trigger: string
  delivered_via: EstimateDelivery | null
  /** A civil date, "YYYY-MM-DD". */
  due_by: string | null
  overdue: boolean
  period_start: string
  period_end: string
  line_items: EstimateLine[]
  diagnosis_codes: string[]
  total_cents: number | null
  issued_at: string | null
  supersedes_id: string | null
  created_at: string
  reissue_reason: ReissueReason | null
  acknowledged_at: string | null
  /** On an issued estimate read by the clinician: charges posted inside its period. */
  billed_cents: number | null
  over_by_300: boolean
  /** On the practice's drafts list only. */
  patient_name?: string | null
}

export interface GoodFaithEstimateList {
  data: GoodFaithEstimate[]
}

export interface EstimateDraftChange {
  period_start?: string
  period_end?: string
  line_items?: EstimateLine[]
  diagnosis_codes?: string[]
}
