// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { useRef } from "react"
import type { ReactNode } from "react"
import Link from "next/link"
import { ArrowLeft } from "lucide-react"
import type { LucideIcon } from "lucide-react"
import { useScrollEdges } from "@/hooks/useScrollEdges"

export interface SectionMenuItem {
  key: string
  label: string
  href: string
  icon?: LucideIcon
  /** Shown as a badge when above zero. */
  count?: number
  /** Rendered after the label: a marker, say. */
  extra?: ReactNode
}

export interface SectionMenuGroup {
  name: string
  items: SectionMenuItem[]
}

interface SectionMenuProps {
  /** The nav's accessible name. */
  label: string
  /** Prefix for the fades' test ids. */
  testId: string
  /** The way back. With no href yet, its place is held and nothing can be clicked. */
  back: { href: string | undefined; label: string }
  /** What sits between the way back and the groups: whose chart, or the area's name. */
  header: ReactNode
  groups: SectionMenuGroup[]
  /** The item marked current. */
  open: string | null
}

const BACK_CLASS = "flex items-center gap-2 rounded-lg px-3 py-2 text-sm font-medium text-neutral-700"

/**
 * The sidebar of an area with sections of its own (a client's chart, Billing):
 * a way back to the main menu, the header, and the sections in groups.
 */
export function SectionMenu({ label, testId, back, header, groups, open }: SectionMenuProps) {
  const navRef = useRef<HTMLElement>(null)
  const edges = useScrollEdges(navRef)

  return (
    <div className="relative min-h-0 flex-1">
      <nav ref={navRef} aria-label={label} className="h-full scroll-py-8 overflow-y-auto px-3 py-4">
        {back.href === undefined ? (
          <span
            aria-hidden="true"
            data-testid={`${testId}-back-pending`}
            className={`invisible ${BACK_CLASS}`}
          >
            <ArrowLeft className="h-4 w-4" />
            {back.label}
          </span>
        ) : (
          <Link href={back.href} className={`${BACK_CLASS} hover:bg-neutral-100 hover:text-neutral-900`}>
            <ArrowLeft className="h-4 w-4" />
            {back.label}
          </Link>
        )}

        <div className="mt-3 border-b border-neutral-200 px-3 pb-3">{header}</div>

        {groups.map((group) => (
          <div key={group.name} className="mt-4">
            <h2 className="px-3 text-xs font-semibold uppercase tracking-wide text-neutral-500">
              {group.name}
            </h2>
            <ul className="mt-1 space-y-0.5">
              {group.items.map(({ key, label: itemLabel, href, icon: Icon, count = 0, extra }) => {
                const isOpen = key === open
                return (
                  <li key={key}>
                    <Link
                      href={href}
                      aria-current={isOpen ? "page" : undefined}
                      className={`flex items-center gap-3 rounded-lg px-3 py-2 text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary-500 ${
                        isOpen
                          ? "bg-primary-50 text-primary-700 shadow-sm"
                          : "text-neutral-700 hover:bg-neutral-100 hover:text-neutral-900"
                      }`}
                    >
                      {Icon && <Icon className="h-4 w-4" />}
                      {itemLabel}
                      {extra}
                      {count > 0 && (
                        <span className="ml-auto rounded-full bg-neutral-200 px-1.5 py-0.5 text-xs font-medium text-neutral-700">
                          {count}
                        </span>
                      )}
                    </Link>
                  </li>
                )
              })}
            </ul>
          </div>
        ))}
      </nav>
      {/* Overlay scrollbars hide that the menu scrolls; a fade at the cut edge shows it. */}
      {edges.above && <ScrollFade testId={`${testId}-fade-top`} edge="top" />}
      {edges.below && <ScrollFade testId={`${testId}-fade-bottom`} edge="bottom" />}
    </div>
  )
}

function ScrollFade({ edge, testId }: { edge: "top" | "bottom"; testId: string }) {
  const placement = edge === "top" ? "top-0 bg-gradient-to-b" : "bottom-0 bg-gradient-to-t"
  return (
    <div
      aria-hidden="true"
      data-testid={testId}
      className={`pointer-events-none absolute inset-x-0 h-8 from-card to-transparent ${placement}`}
    />
  )
}
