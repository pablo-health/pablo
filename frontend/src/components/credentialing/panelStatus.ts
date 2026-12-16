// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import type { PanelApplicationStatus } from "@/types/credentialing"

//: Written for her rather than for us. "in_review" is the payer's word and
//: says nothing; "With the payer" says who has it. The order is the order the
//: form offers them in.
export const STATUS_LABELS: Record<PanelApplicationStatus, string> = {
  researching: "Working out what they need",
  caqh_ready: "Ready to file",
  submitted: "Filed",
  in_review: "With the payer",
  info_requested: "They’ve asked for something",
  contract_received: "Contract received",
  effective: "In network",
  closed_panel_appeal: "Panel closed — appealing",
  denied: "Declined",
  recredentialing: "Recredentialing",
}

const SETTLED: ReadonlySet<PanelApplicationStatus> = new Set(["effective", "denied"])

/** Finished one way or another: mirrors the API's `SETTLED_STATUSES`. */
export function isSettled(status: PanelApplicationStatus): boolean {
  return SETTLED.has(status)
}
