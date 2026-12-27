// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * ClinicianCard
 *
 * The practice owner or an admin inviting clinicians and staff members,
 * withdrawing open invitations and setting how much of colleagues' calendars
 * each one sees. Who has joined is the Members card.
 */

"use client"

import { useState, type FormEvent } from "react"
import { Loader2, Mail } from "lucide-react"

import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import {
  useCreatePracticeInvite,
  usePracticeInvites,
  useRevokePracticeInvite,
} from "@/hooks/usePracticeInvites"
import { usePeopleTerm } from "@/hooks/usePeopleTerm"
import { usePracticeRoles } from "@/hooks/usePracticeRoles"
import { ApiError } from "@/lib/api/client"
import { formatDate } from "@/lib/dates"
import { CalendarVisibilitySection } from "./CalendarVisibilitySection"
import type { MemberKind } from "@/lib/api/practiceRoles"
import { ClinicianCardExtras, InviteRoleNote, InviteStaffNote } from "./settingsSlots.extensions"
import { ListRow, SettingsCard } from "./ui"

/** Plain words for a refused invite or revoke. */
export function inviteErrorMessage(error: unknown): string {
  if (error instanceof ApiError && error.status === 422) {
    return "That doesn't look like an email address. Check it and try again."
  }
  if (error instanceof ApiError && error.code === "INVITE_REDEEMED") {
    return "That invitation has already been accepted."
  }
  return "That didn't go through. Try again."
}

export function ClinicianCard() {
  const { data: members } = usePracticeRoles()
  const people = usePeopleTerm()
  const { data: invites } = usePracticeInvites(true)
  const create = useCreatePracticeInvite()
  const revoke = useRevokePracticeInvite()
  const [email, setEmail] = useState("")
  const [kind, setKind] = useState<MemberKind>("clinician")
  const [roles, setRoles] = useState<string[]>([])
  const [notice, setNotice] = useState<string | null>(null)
  const roleOptions = members?.roles ?? []

  const submit = (event: FormEvent) => {
    event.preventDefault()
    const address = email.trim()
    if (!address) return
    setNotice(null)
    revoke.reset()
    create.mutate({ email: address, kind, roles: kind === "staff" ? roles : [] }, {
      onSuccess: (invite) => {
        setEmail("")
        setKind("clinician")
        setRoles([])
        setNotice(
          invite.email_sent
            ? `Invitation sent to ${invite.email}.`
            : `The invitation to ${invite.email} is saved, but the email didn't send.`,
        )
      },
    })
  }

  const error = create.error ?? revoke.error
  const explainedElsewhere = error instanceof ApiError && error.handledExternally === true

  return (
    <SettingsCard
      title="Invite"
      description="Invite a clinician or a staff member to your practice by email."
    >
      <div className="space-y-4">
        {invites && invites.invites.length > 0 && (
          <section aria-label="Pending invitations">
            <h3 className="mb-1 text-[12.5px] font-medium text-muted-foreground">Invited</h3>
            <ul>
              {invites.invites.map((invite) => (
                <ListRow
                  key={invite.id}
                  icon={Mail}
                  title={invite.email}
                  subtitle={`${invite.kind === "staff" ? "Staff" : "Clinician"} · Sent ${formatDate(invite.created_at)}`}
                >
                  <Button
                    variant="ghost"
                    size="sm"
                    disabled={revoke.isPending && revoke.variables === invite.id}
                    onClick={() => {
                      setNotice(null)
                      create.reset()
                      revoke.mutate(invite.id)
                    }}
                    aria-label={`Revoke the invitation to ${invite.email}`}
                  >
                    Revoke
                  </Button>
                </ListRow>
              ))}
            </ul>
          </section>
        )}

        <CalendarVisibilitySection />

        <ClinicianCardExtras />

        <form onSubmit={submit} className="space-y-3 border-t border-border pt-4">
          <fieldset className="text-sm">
            <legend className="mb-1.5 font-medium text-foreground">Inviting a</legend>
            <div className="flex gap-4">
              {([["clinician", "Clinician"], ["staff", "Staff member"]] as const).map(([value, label]) => (
                <label key={value} className="flex items-center gap-1.5">
                  <input
                    type="radio"
                    name="invite-kind"
                    checked={kind === value}
                    onChange={() => setKind(value)}
                    disabled={create.isPending}
                  />
                  {label}
                </label>
              ))}
            </div>
          </fieldset>
          {kind === "staff" && (
            <div className="space-y-2 text-sm">
              <p className="text-[12.5px] text-muted-foreground">{`Staff members don't see ${people.one} charts.`}</p>
              <InviteStaffNote />
              {roleOptions.map((option) => (
                <div key={option.key}>
                  <label className="flex items-center gap-1.5">
                    <input
                      type="checkbox"
                      checked={roles.includes(option.key)}
                      disabled={create.isPending}
                      onChange={(e) =>
                        setRoles(
                          e.target.checked
                            ? [...roles, option.key]
                            : roles.filter((r) => r !== option.key),
                        )
                      }
                    />
                    {option.label}
                  </label>
                  <InviteRoleNote role={option.key} />
                </div>
              ))}
            </div>
          )}
          <div className="flex flex-col gap-3 sm:flex-row sm:items-end">
          <div className="flex-1">
            <label htmlFor="clinician-invite-email" className="mb-1.5 block text-sm font-medium text-foreground">
              Email
            </label>
            <Input
              id="clinician-invite-email"
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="colleague@example.com"
              maxLength={255}
              disabled={create.isPending}
            />
          </div>
          <Button type="submit" disabled={create.isPending || !email.trim()} className="gap-2">
            {create.isPending && <Loader2 className="h-4 w-4 animate-spin" />}
            Invite
          </Button>
          </div>
        </form>

        {notice && (
          <p className="text-[12.5px] text-muted-foreground" role="status">
            {notice}
          </p>
        )}
        {error && !explainedElsewhere && (
          <p className="text-sm text-destructive" role="alert">
            {inviteErrorMessage(error)}
          </p>
        )}
      </div>
    </SettingsCard>
  )
}
