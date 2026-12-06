// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import {
  Building2,
  Mail,
  Calendar,
  CalendarClock,
  ClipboardCheck,
  Clock,
  FileArchive,
  FileInput,
  FileText,
  Globe,
  Inbox,
  LayoutTemplate,
  ListOrdered,
  Mic,
  Palette,
  Plane,
  ListChecks,
  Receipt,
  RefreshCw,
  ScrollText,
  ShieldCheck,
  ShieldPlus,
  User,
  Users,
} from "lucide-react"
import type { LucideIcon } from "lucide-react"
import type { ComponentType } from "react"
import { ActivityPage } from "./pages/ActivityPage"
import { AppearancePage } from "./pages/AppearancePage"
import { AvailabilityPage } from "./pages/AvailabilityPage"
import { AwayPage } from "./pages/AwayPage"
import { BillingContactPage } from "./pages/BillingContactPage"
import { BillingProfilePage } from "./pages/BillingProfilePage"
import { CalendarsPage } from "./pages/CalendarsPage"
import { CredentialingPage } from "./pages/CredentialingPage"
import { CredentialingStartPage } from "./pages/CredentialingStartPage"
import { DomainsPage } from "./pages/DomainsPage"
import { ImportPage } from "./pages/ImportPage"
import { InboxPage } from "./pages/InboxPage"
import { InsurancePage } from "./pages/InsurancePage"
import { NoteTypesPage } from "./pages/NoteTypesPage"
import { PatientPortalPage } from "./pages/PatientPortalPage"
import { PracticeExportPage } from "./pages/PracticeExportPage"
import { ProfilePage } from "./pages/ProfilePage"
import { RefreshEligibilityPage } from "./pages/RefreshEligibilityPage"
import { SchedulingPage } from "./pages/SchedulingPage"
import { SecurityPage } from "./pages/SecurityPage"
import { SessionsPage } from "./pages/SessionsPage"
import { SuperbillsPage } from "./pages/SuperbillsPage"
import { TasksPage } from "./pages/TasksPage"
import { TeamPage } from "./pages/TeamPage"
import { WaitlistPage } from "./pages/WaitlistPage"
import { WebsitePage } from "./pages/WebsitePage"
import {
  BILLING_CONTACT_SETTINGS_ID,
  BILLING_PROFILE_SETTINGS_ID,
  CREDENTIALING_FEATURE,
  CREDENTIALING_LEGACY_FEATURE,
  CREDENTIALING_LEGACY_SETTINGS_ID,
  CREDENTIALING_SETTINGS_ID,
  DOMAINS_SETTINGS_ID,
  INSURANCE_PAYERS_SETTINGS_ID,
  PATIENT_PORTAL_SETTINGS_ID,
  WAITLIST_SETTINGS_ID,
} from "./paths"
import { settingsExtensions } from "./registry.extensions"

/**
 * The settings information architecture — the extension point for the settings
 * shell.
 *
 * The base groups live here; a downstream build customises them through the
 * `registry.extensions.ts` *merge slot* (relabel an item by id, or append items
 * and whole groups) rather than overwriting this file or forking the settings
 * page. That way an item added here is never silently shadowed by a stale
 * downstream copy — the failure this replaced, where a forked settings page
 * quietly dropped four sections and nobody noticed for months.
 *
 * Content that differs *inside* a shared page goes through the separate render
 * slot in `settingsSlots.extensions.tsx`, not through a second page.
 */
export interface SettingsItem {
  /** URL segment and stable identity across builds. */
  id: string
  /** May hold `{people}`-style placeholders; render it through `sayPeople`. */
  label: string
  icon: LucideIcon
  /**
   * One line, shown under the page title and searched by the nav filter. Like
   * `label`, it may hold `{people}`-style placeholders (see `sayPeople`).
   */
  desc: string
  /** Extra words the nav filter matches, for what people call the page but its desc does not say. */
  keywords?: string
  /** What renders at `/dashboard/settings/<id>`. */
  page: ComponentType
  /**
   * Names an optional feature (see `useFeature`). While it is off the item is
   * absent from the nav *and* its route 404s — a hidden nav link is not a gate.
   */
  feature?: string
  /**
   * Only for a practice that files claims here (`useShowsClaimsWork`). Like
   * `feature`, a false answer hides the nav item and 404s the route.
   */
  claimsOnly?: boolean
  /**
   * False for a page reached from another page rather than from the nav: a
   * step that belongs to one card should be found on that card. Its route
   * still resolves. Defaults to true.
   */
  inNav?: boolean
}

export interface SettingsGroup {
  id: string
  label: string
  items: SettingsItem[]
}

/**
 * An appended item, optionally placed relative to an existing item instead of
 * at the end of its group. `insertAfter` / `insertBefore` name an item id in
 * the target group; an unset or unmatched hint falls back to appending.
 */
export interface AppendSettingsItem extends SettingsItem {
  /** Id of the group to append into. An unknown group is ignored. */
  group: string
  insertAfter?: string
  insertBefore?: string
}

/** An appended group, optionally placed after a named base group. */
export interface AppendSettingsGroup extends SettingsGroup {
  insertAfter?: string
}

/**
 * Shape of the merge slot. Declared here in the stable file so the downstream
 * build's replacement slot can import the type (it cannot import it from the
 * file it is replacing).
 */
export interface SettingsExtensions {
  /** Per-item-id patches applied to base items (relabel / re-icon / re-gate). */
  overrides: Record<string, Partial<Omit<SettingsItem, "id">>>
  appendItems: AppendSettingsItem[]
  appendGroups: AppendSettingsGroup[]
}

const baseGroups: SettingsGroup[] = [
  {
    id: "you",
    label: "You",
    items: [
      { id: "profile", label: "Profile", icon: User, page: ProfilePage, desc: "Your name and clinician type." },
      { id: "appearance", label: "Appearance", icon: Palette, page: AppearancePage, desc: "How your workspace looks." },
      { id: "inbox", label: "Inbox", icon: Inbox, page: InboxPage, desc: "What happens to earlier messages when you reply." },
      { id: "away", label: "Away", icon: Plane, page: AwayPage, desc: "Dates you're away and the reply {people} get meanwhile." },
      { id: "security", label: "Sign-in & security", icon: ShieldCheck, page: SecurityPage, desc: "Passkeys and second factors." },
      {
        id: "activity",
        label: "Your activity",
        icon: ScrollText,
        page: ActivityPage,
        desc: "Every action recorded against your account, and where it came from.",
      },
    ],
  },
  {
    id: "practice",
    label: "Practice",
    items: [
      {
        id: "team",
        label: "Team",
        icon: Users,
        page: TeamPage,
        desc: "Your practice's name, the clinicians in it, and who can change settings. Invite a colleague here.",
        keywords: "staff admin",
      },
      {
        id: "availability",
        label: "Availability",
        icon: Clock,
        page: AvailabilityPage,
        desc: "When you see {people}. Drives booking, reminders and your calendar view.",
        keywords: "timezone time zone",
      },
      {
        id: "scheduling",
        label: "Scheduling",
        icon: CalendarClock,
        page: SchedulingPage,
        desc: "Which appointments exist, how new {people} start, and what Pablo may offer versus what {people} may book. Session fees are set here too.",
        keywords: "rates prices",
      },
      {
        id: WAITLIST_SETTINGS_ID,
        label: "Waitlist",
        icon: ListOrdered,
        page: WaitlistPage,
        desc: "{People} waiting for a better or more regular time.",
      },
      {
        id: "calendars",
        label: "Calendars",
        icon: Calendar,
        page: CalendarsPage,
        desc: "Google Calendar and EHR calendars synced into Pablo.",
      },
      {
        id: "sessions",
        label: "Sessions & recording",
        icon: Mic,
        page: SessionsPage,
        desc: "Defaults for new appointments and how recordings are handled.",
      },
      {
        id: "note-types",
        label: "Note types",
        icon: FileText,
        page: NoteTypesPage,
        desc: "Note types of your own: the sections and fields a draft fills in.",
      },
      {
        id: PATIENT_PORTAL_SETTINGS_ID,
        label: "{Person} portal",
        icon: Users,
        page: PatientPortalPage,
        feature: "patient_portal",
        desc: "Intake packets, self-report measures and {person} sign-in.",
      },
      {
        id: DOMAINS_SETTINGS_ID,
        label: "Domains",
        icon: Globe,
        page: DomainsPage,
        desc: "Your own addresses for the {person} portal and your website.",
      },
      {
        id: "website",
        label: "Website",
        icon: LayoutTemplate,
        page: WebsitePage,
        desc: "Publish your practice's website from a folder of files.",
      },
      {
        id: "import",
        label: "Import",
        icon: FileInput,
        page: ImportPage,
        desc: "Bring {people} and notes across from another EHR.",
      },
      {
        id: "export",
        label: "Export",
        icon: FileArchive,
        page: PracticeExportPage,
        desc: "Everything in this practice, as one file.",
      },
      {
        id: "tasks",
        label: "Tasks",
        icon: ListChecks,
        page: TasksPage,
        desc: "Licenses, renewals and anything else with a date.",
      },
    ],
  },
  {
    id: "billing",
    label: "Billing",
    items: [
      {
        id: "superbills",
        label: "Superbills",
        icon: Receipt,
        page: SuperbillsPage,
        desc: "Itemized receipts of visits and payments.",
      },
      {
        id: BILLING_PROFILE_SETTINGS_ID,
        label: "Practice identity",
        icon: Building2,
        page: BillingProfilePage,
        desc: "Your practice's legal name and tax ID, for superbills and claims.",
      },
      {
        id: BILLING_CONTACT_SETTINGS_ID,
        label: "Billing contact",
        icon: Mail,
        page: BillingContactPage,
        desc: "Where insurers and your clearinghouse reach you about enrollments and claims.",
        claimsOnly: true,
      },
      {
        id: INSURANCE_PAYERS_SETTINGS_ID,
        label: "Insurance payers",
        icon: ShieldPlus,
        page: InsurancePage,
        desc: "Who you file claims with, and the filing deadlines each payer holds you to.",
        claimsOnly: true,
      },
      {
        id: "refresh-eligibility",
        label: "Refresh eligibility",
        icon: RefreshCw,
        page: RefreshEligibilityPage,
        desc: "Check every active {person}'s plan at once and see who to contact.",
        claimsOnly: true,
      },
      {
        id: CREDENTIALING_SETTINGS_ID,
        label: "Credentialing",
        icon: ClipboardCheck,
        page: CredentialingStartPage,
        desc: "Start with your NPI. We look up what the registry already knows, so an application asks you for less.",
        feature: CREDENTIALING_FEATURE,
        claimsOnly: true,
      },
      {
        // Hidden behind a feature no deployment turns on (see
        // CREDENTIALING_LEGACY_FEATURE): still the only surface that reaches
        // Tier 1 and Tier 2, so the code stays until the new flow covers them.
        id: CREDENTIALING_LEGACY_SETTINGS_ID,
        label: "Credentialing (deprecated)",
        icon: ClipboardCheck,
        page: CredentialingPage,
        desc: "The older full checklist. Being replaced by the screens above; still here because nothing else reaches the later tiers yet.",
        feature: CREDENTIALING_LEGACY_FEATURE,
        claimsOnly: true,
      },
    ],
  },
]

/** Apply the slot's per-id patches to the base items. */
function applyOverrides(groups: SettingsGroup[]): SettingsGroup[] {
  const { overrides } = settingsExtensions
  return groups.map((group) => ({
    ...group,
    items: group.items.map((item) => (overrides[item.id] ? { ...item, ...overrides[item.id] } : item)),
  }))
}

/** Splice one appended item into its group at the requested position. */
function insertItem(items: SettingsItem[], entry: AppendSettingsItem): SettingsItem[] {
  const { group: _group, insertAfter, insertBefore, ...item } = entry
  const next = [...items]
  const afterIdx = insertAfter ? next.findIndex((existing) => existing.id === insertAfter) : -1
  if (afterIdx !== -1) {
    next.splice(afterIdx + 1, 0, item)
    return next
  }
  const beforeIdx = insertBefore ? next.findIndex((existing) => existing.id === insertBefore) : -1
  if (beforeIdx !== -1) {
    next.splice(beforeIdx, 0, item)
    return next
  }
  next.push(item)
  return next
}

/** Merge the slot's appended groups and items into the base IA. */
function mergeAppended(groups: SettingsGroup[]): SettingsGroup[] {
  const merged = [...groups]

  for (const { insertAfter, ...group } of settingsExtensions.appendGroups) {
    const idx = insertAfter ? merged.findIndex((existing) => existing.id === insertAfter) : -1
    if (idx === -1) {
      merged.push(group)
    } else {
      merged.splice(idx + 1, 0, group)
    }
  }

  return merged.map((group) => {
    const additions = settingsExtensions.appendItems.filter((entry) => entry.group === group.id)
    if (additions.length === 0) return group
    return { ...group, items: additions.reduce(insertItem, group.items) }
  })
}

/** Every group and item this build knows about, before gating. */
export const settingsGroups: SettingsGroup[] = mergeAppended(applyOverrides(baseGroups))

/** Flat item list with each item's group label attached, for lookup and search. */
export interface ResolvedSettingsItem extends SettingsItem {
  groupId: string
  groupLabel: string
}

export const settingsItems: ResolvedSettingsItem[] = settingsGroups.flatMap((group) =>
  group.items.map((item) => ({ ...item, groupId: group.id, groupLabel: group.label }))
)

/** The item a URL segment addresses, regardless of whether its gate allows it. */
export function findSettingsItem(id: string): ResolvedSettingsItem | undefined {
  return settingsItems.find((item) => item.id === id)
}

/** Where `/dashboard/settings` sends you. */
export const DEFAULT_SETTINGS_ITEM = "profile"

/**
 * Sections that moved, by their old id: where each lives now, and the query
 * the old address implied. People bookmark these URLs and other screens
 * linked them, so an old one lands on the right page instead of a 404.
 */
const MOVED_SECTIONS: Record<string, { to: string; query: Record<string, string> }> = {
  // Compliance items became tasks; the old page showed only compliance.
  compliance: { to: "tasks", query: { category: "compliance" } },
}

/**
 * Where an old section URL now points, keeping any query it carried (an
 * `?item=` deep link, say). Null for a section that has not moved.
 */
export function movedSettingsHref(
  section: string,
  search: URLSearchParams | null | undefined,
): string | null {
  const moved = MOVED_SECTIONS[section]
  if (!moved) return null
  const query = new URLSearchParams(search ?? undefined)
  for (const [key, value] of Object.entries(moved.query)) {
    if (!query.has(key)) query.set(key, value)
  }
  const qs = query.toString()
  return `/dashboard/settings/${moved.to}${qs ? `?${qs}` : ""}`
}
