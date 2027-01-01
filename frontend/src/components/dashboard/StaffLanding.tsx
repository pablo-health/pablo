// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { useEffect } from "react"
import { useRouter } from "next/navigation"
import { settingsItem, type NavItem } from "@/components/layout/sidebarExtensions"
import { useNavVisibility } from "@/components/layout/sidebarVisibility"
import { useStaffNavItems } from "@/components/layout/useIsStaff"

/**
 * A staff member's home: the first item their nav shows, else Settings. It
 * waits until that item's visibility is known, so nobody lands on a page the
 * nav would hide from them.
 */
export function StaffLanding() {
  const router = useRouter()
  const items = useStaffNavItems()
  const isVisible = useNavVisibility()
  const target = items && firstVisible(items, isVisible)

  useEffect(() => {
    if (target) router.replace(target)
  }, [router, target])

  return null
}

function firstVisible(items: NavItem[], isVisible: (item: NavItem) => boolean | undefined): string | null {
  for (const item of items) {
    const visible = isVisible(item)
    if (visible === undefined) return null
    if (visible) return item.href
  }
  return settingsItem.href
}
