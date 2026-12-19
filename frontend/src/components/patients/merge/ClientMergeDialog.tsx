// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

/**
 * Merge two records of one client: pick the other record, choose field by
 * field on one compare screen, then two confirmations ("Are these the same
 * person?", then the typed last name). The older record keeps its id.
 */

import { useEffect, useRef, useState } from "react"
import { useRouter } from "next/navigation"
import { useMutation, useQueryClient } from "@tanstack/react-query"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { useAuthQuery } from "@/hooks/useAuthQuery"
import { usePeopleTerm } from "@/hooks/usePeopleTerm"
import { fetchMergePreview, mergeClients, type MergeSide } from "@/lib/api/clientMerge"
import { listPatients } from "@/lib/api/patients"
import { formatCivilDate, NUMERIC_DATE } from "@/lib/dates"
import { queryKeys } from "@/lib/api/queryKeys"
import { ClientMergeCompare } from "./ClientMergeCompare"
import { isLastNameRefusal, mergeErrorText } from "./mergeErrors"
import { choicesFrom, chosenLastName, defaultPicks, foldedName, identity } from "./mergeRows"

type Step = "pick" | "compare" | "same" | "type"

const NO_LAST_NAME = "The record you're keeping the name from has no last name. Add one, then merge."

interface ClientMergeDialogProps {
  patientId: string
  open: boolean
  onOpenChange: (open: boolean) => void
  /** Whether the viewer may see this client's rate. */
  canViewRates: boolean
  /** The other record, when the merge starts with both known. */
  otherId?: string
}

export function ClientMergeDialog(props: ClientMergeDialogProps) {
  // Remounting on each open starts every merge from a clean slate.
  return props.open ? <MergeFlow {...props} /> : null
}

function MergeFlow({ patientId, onOpenChange, canViewRates, otherId: given }: ClientMergeDialogProps) {
  const people = usePeopleTerm()
  const router = useRouter()
  const queryClient = useQueryClient()
  const [otherId, setOtherId] = useState<string | null>(given ?? null)
  const [step, setStep] = useState<Step>(given ? "compare" : "pick")
  const [picked, setPicked] = useState<Record<string, MergeSide>>({})
  const [typed, setTyped] = useState("")
  const [problem, setProblem] = useState<string | null>(null)
  // Bumped on each refused click so the same line takes focus again.
  const [refusals, setRefusals] = useState(0)
  const problemRef = useRef<HTMLParagraphElement>(null)
  useEffect(() => {
    if (refusals > 0) problemRef.current?.focus()
  }, [refusals])

  const preview = useAuthQuery({
    queryKey: queryKeys.clientMergePreview(patientId, otherId ?? ""),
    queryFn: () => fetchMergePreview(patientId, otherId ?? ""),
    enabled: otherId !== null,
    staleTime: Infinity,
    retry: false,
  })
  const picks = preview.data ? { ...defaultPicks(preview.data), ...picked } : picked
  const keptLastName = preview.data ? chosenLastName(preview.data, picks) : ""

  const merge = useMutation({
    mutationFn: () => {
      const data = preview.data!
      return mergeClients(data.survivor_id, data.merged_id, choicesFrom(picks), typed)
    },
  })

  const close = () => onOpenChange(false)

  const submit = async () => {
    const data = preview.data
    if (!data || merge.isPending) return
    if (!keptLastName) {
      setProblem(NO_LAST_NAME)
      setRefusals((n) => n + 1)
      return
    }
    if (foldedName(typed) !== foldedName(keptLastName) || !typed.trim()) {
      setProblem(typed.trim() ? `That doesn't match. Type ${keptLastName}.` : `Type ${keptLastName} to merge.`)
      return
    }
    setProblem(null)
    try {
      const result = await merge.mutateAsync()
      close()
      router.push(`/dashboard/patients/${result.survivor_id}`)
      void queryClient.invalidateQueries({ queryKey: queryKeys.patients.all })
      void queryClient.invalidateQueries({ queryKey: queryKeys.clientMerges(result.survivor_id) })
    } catch (error) {
      setProblem(
        isLastNameRefusal(error) ? `That doesn't match. Type ${keptLastName}.` : mergeErrorText(error),
      )
    }
  }

  const older = preview.data ? identity(preview.data.survivor) : null
  const newer = preview.data ? identity(preview.data.merged) : null

  return (
    <Dialog open onOpenChange={(next) => !next && close()}>
      <DialogContent className="sm:max-w-3xl" data-testid="client-merge-dialog">
        {step === "pick" && (
          <PickRecord
            patientId={patientId}
            onPick={(id) => {
              setOtherId(id)
              setStep("compare")
            }}
            onCancel={close}
          />
        )}

        {step === "compare" && (
          <>
            <DialogHeader>
              <DialogTitle>Merge two records</DialogTitle>
              <DialogDescription>
                Where the two differ, choose which to keep.
              </DialogDescription>
            </DialogHeader>
            {preview.isLoading && <p className="text-sm text-neutral-500">Loading both records...</p>}
            {preview.error && (
              <p role="alert" className="rounded-md bg-red-50 px-3 py-2 text-sm text-red-700">
                {mergeErrorText(preview.error)}
              </p>
            )}
            {preview.data && (
              <ClientMergeCompare
                preview={preview.data}
                picks={picks}
                onPick={(key, side) => setPicked((prev) => ({ ...prev, [key]: side }))}
                canViewRates={canViewRates}
              />
            )}
            <DialogFooter>
              <Button variant="outline" onClick={close}>
                Cancel
              </Button>
              {preview.data && <Button onClick={() => setStep("same")}>Continue</Button>}
            </DialogFooter>
          </>
        )}

        {step === "same" && older && newer && (
          <>
            <DialogHeader>
              <DialogTitle>Are these the same person?</DialogTitle>
              <DialogDescription>Check the names and dates of birth.</DialogDescription>
            </DialogHeader>
            <div className="grid grid-cols-2 gap-4" data-testid="merge-same-person">
              {[older, newer].map((who, i) => (
                <div key={i} className="rounded-md border border-neutral-200 p-3">
                  <p className="font-medium">{who.name || `Unnamed ${people.one}`}</p>
                  <p className="text-sm text-neutral-600">{who.dob}</p>
                </div>
              ))}
            </div>
            <DialogFooter>
              <Button variant="outline" onClick={() => setStep("compare")}>
                Go back
              </Button>
              <Button onClick={() => setStep("type")}>Yes, same person</Button>
            </DialogFooter>
          </>
        )}

        {step === "type" && preview.data && (
          <>
            <DialogHeader>
              <DialogTitle>Type the last name to merge</DialogTitle>
              <DialogDescription>
                {keptLastName ? (
                  <>
                    The last name will be <strong>{keptLastName}</strong>.
                  </>
                ) : (
                  !problem && NO_LAST_NAME
                )}
              </DialogDescription>
            </DialogHeader>
            <div className="space-y-2">
              <Label htmlFor="merge-confirm-last-name">Last name</Label>
              <Input
                id="merge-confirm-last-name"
                autoComplete="off"
                value={typed}
                onChange={(e) => setTyped(e.target.value)}
                aria-describedby={problem ? "merge-confirm-problem" : undefined}
              />
              {problem && (
                <p
                  id="merge-confirm-problem"
                  ref={problemRef}
                  tabIndex={-1}
                  role="alert"
                  className="rounded-md bg-red-50 px-3 py-2 text-sm text-red-700"
                >
                  {problem}
                </p>
              )}
            </div>
            <DialogFooter>
              <Button variant="outline" onClick={() => setStep("same")}>
                Go back
              </Button>
              <Button onClick={submit} disabled={merge.isPending}>
                {merge.isPending ? "Merging..." : "Merge records"}
              </Button>
            </DialogFooter>
          </>
        )}
      </DialogContent>
    </Dialog>
  )
}

function PickRecord({
  patientId,
  onPick,
  onCancel,
}: {
  patientId: string
  onPick: (id: string) => void
  onCancel: () => void
}) {
  const people = usePeopleTerm()
  const [search, setSearch] = useState("")
  const term = search.trim()
  const found = useAuthQuery({
    queryKey: queryKeys.patients.list({ search: term, page_size: 20, include_archived: true }),
    queryFn: () => listPatients({ search: term, page_size: 20, include_archived: true }),
    enabled: term.length >= 2,
  })
  const others = (found.data?.data ?? []).filter((p) => p.id !== patientId)

  return (
    <>
      <DialogHeader>
        <DialogTitle>Merge with another record</DialogTitle>
        <DialogDescription>Find this {people.one}&apos;s other record.</DialogDescription>
      </DialogHeader>
      <div className="space-y-2">
        <Label htmlFor="merge-search">Search by name</Label>
        <Input
          id="merge-search"
          autoComplete="off"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
      </div>
      {term.length >= 2 && found.data && (
        <ul className="max-h-64 divide-y overflow-y-auto rounded-md border border-neutral-200">
          {others.length === 0 && (
            <li className="p-3 text-sm text-neutral-500">No other records match.</li>
          )}
          {others.map((p) => (
            <li key={p.id}>
              <button
                type="button"
                className="w-full p-3 text-left hover:bg-neutral-50"
                onClick={() => onPick(p.id)}
              >
                <span className="font-medium">
                  {p.first_name} {p.last_name}
                </span>
                {p.date_of_birth && (
                  <span className="ml-2 text-sm text-neutral-500">
                    {formatCivilDate(p.date_of_birth, NUMERIC_DATE)}
                  </span>
                )}
                {p.archived && <span className="ml-2 text-sm text-neutral-500">Archived</span>}
              </button>
            </li>
          ))}
        </ul>
      )}
      <DialogFooter>
        <Button variant="outline" onClick={onCancel}>
          Cancel
        </Button>
      </DialogFooter>
    </>
  )
}
