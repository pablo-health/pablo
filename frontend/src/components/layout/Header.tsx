// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { UserMenu, type MenuUser } from "./UserMenu"

/**
 * The old top bar. This layout no longer renders it (the account menu is in
 * the sidebar footer); it stays only while a downstream layout still does.
 */
export function Header({ user }: { user: MenuUser }) {
  return (
    <header className="h-16 bg-card border-b border-neutral-200">
      <div className="h-full px-6 flex items-center justify-end">
        <UserMenu user={user} opens="down" />
      </div>
    </header>
  )
}
