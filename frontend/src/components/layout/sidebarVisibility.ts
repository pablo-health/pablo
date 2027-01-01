// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import type { NavItem } from "./sidebarExtensions"
import { useFeaturePredicate } from "@/lib/featureGates"
import { useAccountFeatures } from "@/lib/featureGates.extensions"

/**
 * Nav-item visibility slot.
 *
 * Returns a predicate `Sidebar.tsx` uses to filter nav items: true to show,
 * false to hide, undefined while the answer is still loading (hidden for now).
 * A staff member's landing waits on undefined, so an implementation that
 * answers false while loading sends them past an item they do have.
 *
 * The base build answers `requiresFlag` from the deployment's own feature list
 * (`FEATURES_ENABLED`, via `useFeature`) — the same source the settings nav
 * reads, so there is one idea of "is this feature on" rather than two. It
 * ignores `requiresCapability`, having no notion of plans; a downstream build
 * overwrites *this file only* to add that, and may call its own hooks here
 * since this runs inside the client `Sidebar` render.
 */
export function useNavVisibility(): (item: NavItem) => boolean | undefined {
  const isOn = useFeaturePredicate()
  const { resolved } = useAccountFeatures()
  return (item: NavItem) => (resolved || !item.requiresFlag ? isOn(item.requiresFlag) : undefined)
}
