// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import Link from "next/link"
import { usePathname } from "next/navigation"
import { usePeopleTerm } from "@/hooks/usePeopleTerm"
import { useShowsClaimsWork } from "@/hooks/useShowsClaimsWork"
import { sayPeople } from "@/lib/peopleTerm"
import { BILLING_HREF, billingSectionHref, isBillingRoute } from "@/components/billing/billingSections"
import { chartPatientId } from "@/components/patients/chartSections"
import { AdminNav } from "./AdminNav"
import { BillingMenu } from "./BillingMenu"
import { ChartMenu } from "./ChartMenu"
import { HelpNavItem } from "./HelpNavItem"
import { NavBadge } from "./NavBadge"
import { PabloNote } from "./PabloNote"
import { SidebarCard } from "./SidebarCard"
import { SidebarFooter } from "./SidebarFooter"
import type { MenuUser } from "./UserMenu"
import { clinicianNavigation, settingsItem, type NavItem } from "./sidebarExtensions"
import { useNavVisibility } from "./sidebarVisibility"
import { useIsStaff, useIsStaffBiller } from "./useIsStaff"

interface SidebarProps {
  isAdmin?: boolean
  /**
   * Hide the clinician nav items, leaving only Settings. For deployments where
   * an admin without a practice can't use the tenant-scoped clinician routes.
   * Honoured here; consumed by the SaaS overlay via `sidebarExtensions.ts`.
   */
  hideClinicianMenus?: boolean
  /** The signed-in account; its menu sits in the footer. */
  user?: MenuUser
}

export function Sidebar({ isAdmin = false, hideClinicianMenus: hideProp = false, user }: SidebarProps) {
  const pathname = usePathname()
  const isVisible = useNavVisibility()
  const isStaff = useIsStaff()
  // A staff member sees no clinical items. A biller has Billing, opening on
  // Claims, or on balances when the practice files no claims here.
  const isBiller = useIsStaffBiller()
  const showsClaims = useShowsClaimsWork()
  const staffBills = isBiller && showsClaims !== undefined && !hideProp
  const hideClinicianMenus = hideProp || isStaff

  // Inside a client's chart, or in Billing, the sidebar is that area's menu, with a way back.
  const chartId = hideClinicianMenus ? null : chartPatientId(pathname)
  const inBilling = (!hideClinicianMenus || staffBills) && isBillingRoute(pathname)
  const inArea = chartId !== null || inBilling
  const staffItems = staffBills
    ? clinicianNavigation
        .filter((item) => item.href === BILLING_HREF)
        .map((item) => ({ ...item, href: billingSectionHref(showsClaims ? "claims" : "balances") }))
    : []
  const items = (
    hideClinicianMenus ? [...staffItems, settingsItem] : [...clinicianNavigation, settingsItem]
  ).filter(isVisible)

  return (
    <div className="flex h-full w-64 flex-col bg-card border-r border-neutral-200">
      <div className="flex h-16 items-center px-6 border-b border-neutral-200">
        <h1 className="text-xl font-display font-bold text-primary-600">
          Pablo
        </h1>
      </div>

      {chartId ? (
        <ChartMenu patientId={chartId} />
      ) : inBilling ? (
        <BillingMenu />
      ) : (
        <MainMenu items={items} isAdmin={isAdmin} />
      )}

      {/* An area's menu needs the room; the tip and card belong to the main menu. */}
      {!inArea && <SidebarCard />}
      {!inArea && <PabloNote />}
      <SidebarFooter user={user} />
    </div>
  )
}

function MainMenu({ items, isAdmin }: { items: NavItem[]; isAdmin: boolean }) {
  const pathname = usePathname()
  const people = usePeopleTerm()
  return (
    <nav aria-label="Main navigation" className="min-h-0 flex-1 space-y-1 overflow-y-auto px-3 py-4">
      {items.map((item) => {
        const isActive = pathname === item.href
        return (
          <Link
            key={item.name}
            href={item.href}
            aria-current={isActive ? "page" : undefined}
            className={`
              group flex items-center gap-3 rounded-lg px-3 py-2.5 text-sm font-medium
              transition-all duration-200
              ${isActive
                ? "bg-primary-50 text-primary-700 shadow-sm"
                : "text-neutral-700 hover:bg-neutral-100 hover:text-neutral-900"
              }
            `}
          >
            <item.icon className={`h-5 w-5 transition-transform duration-200 ${isActive ? "" : "group-hover:scale-110"}`} />
            {sayPeople(item.name, people)}
            {item.badge && <NavBadge kind={item.badge} />}
          </Link>
        )
      })}

      <HelpNavItem />

      {isAdmin && <AdminNav />}
    </nav>
  )
}
