// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import type { NavItem } from "./sidebarExtensions"

/**
 * Nav-badge visibility slot.
 *
 * Returns the predicate `NavBadge` asks whether a badge of a kind shows. The
 * base build shows every kind; a downstream build overwrites *this file only*
 * to hide one, the same way it does `sidebarVisibility.ts`. A hidden badge
 * never fetches its count.
 */
export function useNavBadgeVisibility(): (kind: NonNullable<NavItem["badge"]>) => boolean {
  return () => true
}
