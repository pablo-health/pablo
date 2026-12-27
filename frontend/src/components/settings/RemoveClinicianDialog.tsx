// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * RemoveClinicianDialog
 *
 * The owner or an admin removing a clinician from the practice. Every client
 * the clinician is primary for goes to one colleague chosen for all, or to
 * another chosen for that client, and each group they lead alone gets a new
 * leader. The server refuses a removal that would leave a client or a group
 * with nobody, so Remove stays off until each has someone.
 */

"use client"

import { useState } from "react"
import { Loader2 } from "lucide-react"

import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { usePeopleTerm } from "@/hooks/usePeopleTerm"
import { useLeaverClients, useRemovePracticeMember } from "@/hooks/usePracticeMembers"
import { ApiError } from "@/lib/api/client"

const SELECT = "h-9 w-full rounded-md border border-neutral-300 px-2 text-sm"

function removeErrorMessage(error: unknown): string {
  if (error instanceof ApiError && error.code === "NOT_PRACTICE_OWNER") {
    return "Only the practice owner can remove a practice admin."
  }
  if (error instanceof ApiError && error.code === "NOT_REMOVABLE") {
    return "This clinician's sign-in isn't managed by the practice, so it can't be removed here."
  }
  if (error instanceof ApiError && (error.code === "LEADER_BOOKED" || error.code === "CLIENTS_CHANGED")) {
    return error.message
  }
  return "That didn't go through. Try again."
}

export function RemoveClinicianDialog({
  clinician,
  onClose,
}: {
  clinician: { user_id: string; name: string }
  onClose: () => void
}) {
  const people = usePeopleTerm()
  const { data, error: loadError, refetch } = useLeaverClients(clinician.user_id)
  const remove = useRemovePracticeMember()
  const [receiver, setReceiver] = useState("")
  const [overrides, setOverrides] = useState<Record<string, string>>({})
  const [groupLeaders, setGroupLeaders] = useState<Record<string, string>>({})

  const clients = data?.clients ?? []
  const groups = data?.groups ?? []
  const receivers = data?.receivers ?? []
  const everyClientHasSomeone = clients.every((c) => overrides[c.patient_id] || receiver)
  const everyGroupHasALeader = groups.every((g) => groupLeaders[g.group_id])
  const handOver = [
    ...(clients.length > 0 ? [`their ${people.many}`] : []),
    ...(groups.length > 0 ? ["the groups only they lead"] : []),
  ]

  const submit = () => {
    const picked = (choices: Record<string, string>) =>
      Object.fromEntries(Object.entries(choices).filter(([, to]) => to))
    remove.mutate(
      {
        userId: clinician.user_id,
        body: {
          default_receiver_id: receiver || null,
          overrides: picked(overrides),
          group_leaders: picked(groupLeaders),
        },
      },
      {
        onSuccess: onClose,
        // A client added since the list loaded: show it, so the owner picks who takes it.
        onError: (error) => {
          if (error instanceof ApiError && error.code === "CLIENTS_CHANGED") void refetch()
        },
      },
    )
  }

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Remove {clinician.name} from the practice?</DialogTitle>
          <DialogDescription>
            {handOver.length > 0
              ? `They won't be able to sign in here. Choose who takes over ${handOver.join(" and ")}.`
              : "They won't be able to sign in here."}
          </DialogDescription>
        </DialogHeader>

        {!data && !loadError && <Loader2 className="h-4 w-4 animate-spin" aria-label="Loading" />}
        {loadError && (
          <p role="alert" className="text-sm text-destructive">
            {removeErrorMessage(loadError)}
          </p>
        )}

        {clients.length > 0 && (
          <div className="space-y-3">
            <div>
              <label htmlFor="remove-clinician-receiver" className="mb-1.5 block text-sm font-medium">
                Hand their {people.many} to
              </label>
              <select
                id="remove-clinician-receiver"
                value={receiver}
                onChange={(e) => setReceiver(e.target.value)}
                className={SELECT}
              >
                <option value="">Choose…</option>
                {receivers.map((r) => (
                  <option key={r.user_id} value={r.user_id}>
                    {r.name}
                  </option>
                ))}
              </select>
            </div>
            <ul aria-label={`Their ${people.many}`} className="max-h-64 space-y-2 overflow-y-auto">
              {clients.map((client) => {
                const name = `${client.first_name} ${client.last_name}`.trim()
                return (
                  <li key={client.patient_id} className="flex items-center gap-3">
                    <span className="flex-1 text-sm">{name}</span>
                    <select
                      aria-label={`Who takes over ${name}`}
                      value={overrides[client.patient_id] ?? ""}
                      onChange={(e) =>
                        setOverrides({ ...overrides, [client.patient_id]: e.target.value })
                      }
                      className={`${SELECT} max-w-[14rem]`}
                    >
                      <option value="">
                        {receiver
                          ? `Same: ${receivers.find((r) => r.user_id === receiver)?.name ?? ""}`
                          : "Choose…"}
                      </option>
                      {receivers.map((r) => (
                        <option key={r.user_id} value={r.user_id}>
                          {r.name}
                        </option>
                      ))}
                    </select>
                  </li>
                )
              })}
            </ul>
          </div>
        )}

        {groups.length > 0 && (
          <ul aria-label="Groups they lead alone" className="space-y-2">
            {groups.map((group) => (
              <li key={group.group_id} className="flex items-center gap-3">
                <span className="flex-1 text-sm">{group.name}</span>
                <select
                  aria-label={`Who leads ${group.name}`}
                  value={groupLeaders[group.group_id] ?? ""}
                  onChange={(e) =>
                    setGroupLeaders({ ...groupLeaders, [group.group_id]: e.target.value })
                  }
                  className={`${SELECT} max-w-[14rem]`}
                >
                  <option value="">Choose…</option>
                  {receivers.map((r) => (
                    <option key={r.user_id} value={r.user_id}>
                      {r.name}
                    </option>
                  ))}
                </select>
              </li>
            ))}
          </ul>
        )}

        {(data?.upcoming_appointments ?? 0) > 0 && (
          <p className="text-sm text-muted-foreground">
            {data?.upcoming_appointments === 1
              ? "1 upcoming appointment stays on the calendar. You can move or cancel it after."
              : `${data?.upcoming_appointments} upcoming appointments stay on the calendar. You can move or cancel them after.`}
          </p>
        )}

        {remove.isError && (
          <p role="alert" className="text-sm text-destructive">
            {removeErrorMessage(remove.error)}
          </p>
        )}

        <DialogFooter>
          <Button type="button" variant="outline" onClick={onClose} disabled={remove.isPending}>
            Cancel
          </Button>
          <Button
            type="button"
            variant="destructive"
            onClick={submit}
            disabled={!data || !everyClientHasSomeone || !everyGroupHasALeader || remove.isPending}
          >
            {remove.isPending && <Loader2 className="h-4 w-4 animate-spin" />}
            Remove {clinician.name}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
