// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * ClinicianCard
 *
 * The practice owner or an admin inviting colleagues, withdrawing open
 * invitations and setting how much of colleagues' calendars each one sees.
 * Only the owner sees who has already joined, and removes them from there,
 * because the clinicians list (`/api/practice/admins`) is the owner's alone.
 */

"use client"

import { useState, type FormEvent } from "react"
import { Loader2, Mail, User } from "lucide-react"

import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { usePracticeAdmins } from "@/hooks/usePracticeAdmins"
import {
  useCreatePracticeInvite,
  usePracticeInvites,
  useRevokePracticeInvite,
} from "@/hooks/usePracticeInvites"
import { ApiError } from "@/lib/api/client"
import { formatDate } from "@/lib/dates"
import { CalendarVisibilitySection } from "./CalendarVisibilitySection"
import { RemoveClinicianDialog } from "./RemoveClinicianDialog"
import { RemovedAppointmentsSection } from "./RemovedAppointmentsSection"
import { ClinicianCardExtras } from "./settingsSlots.extensions"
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

export function ClinicianCard({ isOwner }: { isOwner: boolean }) {
  const { data: admins } = usePracticeAdmins(isOwner)
  const { data: invites } = usePracticeInvites(true)
  const create = useCreatePracticeInvite()
  const revoke = useRevokePracticeInvite()
  const [email, setEmail] = useState("")
  const [notice, setNotice] = useState<string | null>(null)
  const [removing, setRemoving] = useState<{ user_id: string; name: string } | null>(null)

  const submit = (event: FormEvent) => {
    event.preventDefault()
    const address = email.trim()
    if (!address) return
    setNotice(null)
    revoke.reset()
    create.mutate(address, {
      onSuccess: (invite) => {
        setEmail("")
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
      title="Clinicians"
      description="Invite colleagues to your practice by email."
    >
      <div className="space-y-4">
        {isOwner && admins && (
          <section aria-label="Clinicians in your practice">
            <ul>
              {admins.clinicians.map((clinician) => (
                <ListRow
                  key={clinician.user_id}
                  icon={User}
                  title={clinician.name?.trim() || clinician.email}
                  subtitle={clinician.is_owner ? "Owner" : clinician.email}
                >
                  {!clinician.is_owner && (
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() =>
                        setRemoving({
                          user_id: clinician.user_id,
                          name: clinician.name?.trim() || clinician.email,
                        })
                      }
                      aria-label={`Remove ${clinician.name?.trim() || clinician.email} from the practice`}
                    >
                      Remove
                    </Button>
                  )}
                </ListRow>
              ))}
            </ul>
          </section>
        )}

        {invites && invites.invites.length > 0 && (
          <section aria-label="Pending invitations">
            <h3 className="mb-1 text-[12.5px] font-medium text-muted-foreground">Invited</h3>
            <ul>
              {invites.invites.map((invite) => (
                <ListRow
                  key={invite.id}
                  icon={Mail}
                  title={invite.email}
                  subtitle={`Sent ${formatDate(invite.created_at)}`}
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

        <RemovedAppointmentsSection />

        {removing && (
          <RemoveClinicianDialog clinician={removing} onClose={() => setRemoving(null)} />
        )}

        <CalendarVisibilitySection />

        <ClinicianCardExtras />

        <form onSubmit={submit} className="flex flex-col gap-3 border-t border-border pt-4 sm:flex-row sm:items-end">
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
