// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * TeamMembersCard
 *
 * Everyone in the practice with their kind and a chip for Owner, Admin and each
 * role. The owner and admins change a member's type and roles here; only the
 * owner makes admins and removes members. Everyone else reads the list. The
 * server decides every change; this only hides what it would refuse. A removed
 * clinician's upcoming appointments are listed under the members, where the
 * removal happened, for the owner and admins.
 */

"use client"

import { Fragment, useState } from "react"
import { User } from "lucide-react"

import { Button } from "@/components/ui/button"
import { useSetPracticeAdmin } from "@/hooks/usePracticeAdmins"
import { usePracticeRoles, useSetMemberKind, useSetMemberRole } from "@/hooks/usePracticeRoles"
import { ApiError } from "@/lib/api/client"
import type { MemberKind, PracticeMember, PracticeRoleOption } from "@/lib/api/practiceRoles"
import { RemoveClinicianDialog } from "./RemoveClinicianDialog"
import { RemovedAppointmentsSection } from "./RemovedAppointmentsSection"
import { ListRow, SettingsCard } from "./ui"

const KIND_LABEL: Record<MemberKind, string> = { clinician: "Clinician", staff: "Staff" }

const displayName = (m: PracticeMember) => m.name?.trim() || m.email

/** A role's label, or its key when this deployment does not register it. */
function roleLabel(key: string, options: PracticeRoleOption[]): string {
  return options.find((o) => o.key === key)?.label ?? key
}

function Chip({ children }: { children: string }) {
  return (
    <span className="rounded-full bg-foreground/[0.08] px-2 py-0.5 text-[11.5px] font-medium text-foreground">
      {children}
    </span>
  )
}

/** Plain words for a refused change; HOLDS_CLIENTS carries its own. */
function changeErrorMessage(error: unknown): string {
  if (error instanceof ApiError && error.code === "HOLDS_CLIENTS") return error.message
  return "That didn't save. Try again."
}

export function TeamMembersCard({ canManage, isOwner }: { canManage: boolean; isOwner: boolean }) {
  const { data } = usePracticeRoles()
  const [open, setOpen] = useState<string | null>(null)
  const [removing, setRemoving] = useState<{ user_id: string; name: string } | null>(null)
  if (!data) return null

  return (
    <SettingsCard title="Members" description="Everyone in your practice and their roles.">
      <ul aria-label="Members of your practice">
        {data.members.map((member) => {
          const name = displayName(member)
          const chips = [
            ...(member.is_owner ? ["Owner"] : member.is_admin ? ["Admin"] : []),
            ...member.roles.map((r) => roleLabel(r, data.roles)),
          ]
          return (
            <Fragment key={member.user_id}>
              <ListRow
                icon={User}
                title={name}
                subtitle={
                  <span className="flex flex-wrap items-center gap-1.5">
                    <span>{name === member.email ? KIND_LABEL[member.kind] : `${member.email} · ${KIND_LABEL[member.kind]}`}</span>
                    {chips.map((chip) => (
                      <Chip key={chip}>{chip}</Chip>
                    ))}
                  </span>
                }
              >
                {canManage && !member.is_owner && (
                  <Button
                    variant="ghost"
                    size="sm"
                    aria-expanded={open === member.user_id}
                    aria-label={`Change ${name}'s type and roles`}
                    onClick={() => setOpen(open === member.user_id ? null : member.user_id)}
                  >
                    Change
                  </Button>
                )}
                {isOwner && !member.is_owner && (
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={() => setRemoving({ user_id: member.user_id, name })}
                    aria-label={`Remove ${name} from the practice`}
                  >
                    Remove
                  </Button>
                )}
              </ListRow>
              {open === member.user_id && (
                <MemberEditor member={member} roles={data.roles} isOwner={isOwner} />
              )}
            </Fragment>
          )
        })}
      </ul>
      {canManage && <RemovedAppointmentsSection />}
      {removing && <RemoveClinicianDialog clinician={removing} onClose={() => setRemoving(null)} />}
    </SettingsCard>
  )
}

function MemberEditor({
  member,
  roles,
  isOwner,
}: {
  member: PracticeMember
  roles: PracticeRoleOption[]
  isOwner: boolean
}) {
  const kind = useSetMemberKind()
  const role = useSetMemberRole()
  const admin = useSetPracticeAdmin()
  const busy = kind.isPending || role.isPending || admin.isPending
  const error = kind.error ?? role.error ?? admin.error
  const name = displayName(member)
  const resetAll = () => {
    kind.reset()
    role.reset()
    admin.reset()
  }

  return (
    <li className="mb-3 ml-11 space-y-3 rounded-lg border border-border p-3 text-sm">
      <fieldset>
        <legend className="mb-1 font-medium">Type</legend>
        <div className="flex gap-4">
          {(["clinician", "staff"] as const).map((k) => (
            <label key={k} className="flex items-center gap-1.5">
              <input
                type="radio"
                name={`kind-${member.user_id}`}
                checked={member.kind === k}
                disabled={busy}
                onChange={() => {
                  resetAll()
                  kind.mutate({ userId: member.user_id, kind: k })
                }}
              />
              {KIND_LABEL[k]}
            </label>
          ))}
        </div>
      </fieldset>
      <fieldset>
        <legend className="mb-1 font-medium">Roles</legend>
        <div className="flex flex-wrap gap-4">
          {isOwner && (
            <label className="flex items-center gap-1.5">
              <input
                type="checkbox"
                aria-label={`${name} is an admin`}
                checked={member.is_admin}
                disabled={busy}
                onChange={(e) => {
                  resetAll()
                  admin.mutate({ userId: member.user_id, isAdmin: e.target.checked })
                }}
              />
              Admin
            </label>
          )}
          {roles.map((option) => (
            <label key={option.key} className="flex items-center gap-1.5">
              <input
                type="checkbox"
                aria-label={`${name} has the ${option.label} role`}
                checked={member.roles.includes(option.key)}
                disabled={busy}
                onChange={(e) => {
                  resetAll()
                  role.mutate({ userId: member.user_id, role: option.key, held: e.target.checked })
                }}
              />
              {option.label}
            </label>
          ))}
        </div>
      </fieldset>
      {error && !(error instanceof ApiError && error.handledExternally) && (
        <p role="alert" className="text-sm text-destructive">
          {changeErrorMessage(error)}
        </p>
      )}
    </li>
  )
}
