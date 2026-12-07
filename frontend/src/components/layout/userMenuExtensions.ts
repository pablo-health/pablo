// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import type { LucideIcon } from "lucide-react"
import { userMenuExtensions } from "./userMenuExtensions.extensions"

/**
 * User-menu config: the extension point for the account menu in `UserMenu.tsx`,
 * which sits in the sidebar footer. The menu holds what belongs to the person
 * rather than the practice. A deployment adds items through the
 * `userMenuExtensions.extensions.ts` merge slot; `UserMenu.tsx` is never forked.
 */
export interface UserMenuItem {
  name: string
  href: string
  icon: LucideIcon
}

/** Shape of the merge slot (`userMenuExtensions.extensions.ts`). */
export interface UserMenuExtensions {
  /**
   * Items rendered between the theme control and Sign out, in slot order.
   * Sign out stays last: it is the destructive one, and it should not move
   * under a pointer that is aiming for something above it.
   */
  append: UserMenuItem[]
}

export const userMenuItems: UserMenuItem[] = userMenuExtensions.append
