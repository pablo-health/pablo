// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { useState } from "react"
import Link from "next/link"
import { useQueryClient } from "@tanstack/react-query"
import { hardSignOut } from "@/lib/auth/hardSignOut"
import Image from "next/image"
import { UserCircle, LogOut } from "lucide-react"
import { ThemeMenu } from "@/components/theme/ThemeMenu"
import { userMenuItems } from "./userMenuExtensions"

export interface MenuUser {
  name?: string | null
  email?: string | null
  image?: string | null
}

interface UserMenuProps {
  user: MenuUser
  /** The sidebar footer opens it upward; a bar at the top of the screen opens it downward. */
  opens?: "up" | "down"
}

/** The account menu: who is signed in, the theme, slot items, and Sign out. */
export function UserMenu({ user, opens = "up" }: UserMenuProps) {
  const queryClient = useQueryClient()
  const [isMenuOpen, setIsMenuOpen] = useState(false)

  // The navigation reloads the page, but the cache is cleared first anyway:
  // Back can restore this page from the browser's cache with its heap intact.
  const handleSignOut = async () => {
    queryClient.clear()
    await hardSignOut()
  }

  const placement =
    opens === "up"
      ? "bottom-full left-0 mb-2 slide-in-from-bottom-2"
      : "right-0 top-full mt-2 slide-in-from-top-2"

  return (
    <div className="relative">
      <button
        onClick={() => setIsMenuOpen(!isMenuOpen)}
        aria-label="Open user menu"
        aria-haspopup="menu"
        aria-expanded={isMenuOpen}
        className="flex w-full items-center gap-3 hover:bg-neutral-50 rounded-lg px-3 py-2 transition-all duration-200 hover:shadow-sm"
      >
        {user.image ? (
          <Image
            src={user.image}
            alt={user.name || "User"}
            width={32}
            height={32}
            className="rounded-full ring-2 ring-neutral-200"
          />
        ) : (
          <UserCircle className="h-8 w-8 shrink-0 text-neutral-400" />
        )}
        {/* Name only: clinicians share this window, and the work address is
            the identifier worth keeping off screen. It is in the menu. */}
        <div className="min-w-0 text-left">
          <div className="truncate text-sm font-medium text-neutral-900">
            {user.name || "User"}
          </div>
        </div>
      </button>

      {isMenuOpen && (
        <>
          <div
            className="fixed inset-0 z-10"
            onClick={() => setIsMenuOpen(false)}
          />
          <div
            className={`absolute ${placement} w-52 bg-card rounded-lg shadow-lg border border-neutral-200 py-1 z-20 animate-in fade-in duration-200`}
          >
            {user.email ? (
              <div className="border-b border-neutral-200 px-4 pb-2 pt-1.5">
                <div className="truncate text-xs text-neutral-500" title={user.email}>
                  {user.email}
                </div>
              </div>
            ) : null}
            <ThemeMenu />
            {/* Slot items sit between the theme control and Sign out, so
                Sign out stays the last thing in the menu. */}
            {userMenuItems.map((item) => (
              <Link
                key={item.href}
                href={item.href}
                onClick={() => setIsMenuOpen(false)}
                className="flex w-full items-center gap-2 px-4 py-2.5 text-sm text-neutral-700 hover:bg-neutral-50 transition-colors duration-150"
              >
                <item.icon className="h-4 w-4" />
                {item.name}
              </Link>
            ))}
            <button
              onClick={handleSignOut}
              className="flex w-full items-center gap-2 px-4 py-2.5 text-sm text-neutral-700 hover:bg-neutral-50 transition-colors duration-150"
            >
              <LogOut className="h-4 w-4" />
              Sign out
            </button>
          </div>
        </>
      )}
    </div>
  )
}
