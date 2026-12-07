// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import { sidebarFooterConfig as cfg } from "./sidebarFooterConfig"
import { UserMenu, type MenuUser } from "./UserMenu"

export function SidebarFooter({ user }: { user?: MenuUser }) {
  return (
    <div className="space-y-2 p-4 border-t border-neutral-200" data-testid="sidebar-footer">
      {user && <UserMenu user={user} />}
      <div className="text-xs text-neutral-500">
        {cfg.label}{" "}
        <a
          href={cfg.href}
          target="_blank"
          rel="noopener noreferrer"
          className={cfg.linkClassName}
        >
          {cfg.linkText}
        </a>
      </div>
    </div>
  )
}
