// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import type { ChartSectionExtension } from "./chartSections"

/**
 * Chart section merge slot. The base build ships it empty; a deployment
 * overlay overwrites this file only, to add sections to the chart menu.
 * Fill a section through `PatientChartExtras`, which is told the open one.
 */
export const chartSectionExtensions: readonly ChartSectionExtension[] = []
