// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { useInboxCount } from "@/hooks/useInbox"
import { useNavBadgeVisibility } from "./navBadgeVisibility"
import type { NavItem } from "./sidebarExtensions"

type NavBadgeKind = NonNullable<NavItem["badge"]>

/**
 * The count beside a nav label. Renders nothing at zero, while loading, where
 * the count cannot be read, or where the deployment hides the kind
 * (`navBadgeVisibility.ts`). There is one: the Inbox's open items.
 */
export function NavBadge({ kind }: { kind: NavBadgeKind }) {
  const shown = useNavBadgeVisibility()
  return shown(kind) ? <NavCount kind={kind} /> : null
}

// Its own component so a hidden badge never mounts the count query.
function NavCount({ kind }: { kind: NavBadgeKind }) {
  const { data } = useInboxCount()
  const count = kind === "inbox" ? (data?.count ?? 0) : 0
  if (count === 0) return null
  return (
    <span
      className="ml-auto rounded-full bg-primary-600 px-2 py-0.5 text-xs font-semibold text-on-honey"
      aria-label={`${count} open`}
      data-testid="nav-badge-inbox"
    >
      {count}
    </span>
  )
}
