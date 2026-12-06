// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import type { ChartSectionKey } from "@/components/patients/chartSections"

interface PatientChartExtrasProps {
  patientId: string
  /** The open chart section; render only what belongs to it. */
  section: ChartSectionKey
}

/**
 * Extension slot rendered at the end of the open chart section.
 * Returns null by default; downstream callers may provide an alternate
 * implementation to render additional content.
 */
export function PatientChartExtras(_props: PatientChartExtrasProps) {
  return null
}
