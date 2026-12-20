// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import {
  useMakePracticeDomainPrimary,
  usePracticeDomainCheckRun,
  usePracticeDomains,
  useRemovePracticeDomain,
} from "@/hooks/usePracticeDomains"
import { useDomainConnect } from "@/hooks/useDomainConnect"
import { usePeopleTerm } from "@/hooks/usePeopleTerm"
import { useFeature } from "@/lib/featureGates"
import { type PeopleWords } from "@/lib/peopleTerm"
import { ApiError } from "@/lib/api/client"
import type { DomainPurpose, PracticeDomain } from "@/lib/api/practiceDomains"
import { AddDomainForm } from "../domains/AddDomainForm"
import { canManageDomains } from "../domains/canManageDomains"
import { CheckNow } from "../domains/CheckNow"
import { DomainConnectOffers } from "../domains/DomainConnectOffers"
import { DomainConnectReturn } from "../domains/DomainConnectReturn"
import { DomainRow } from "../domains/DomainRow"
import { HostedAddresses } from "../domains/HostedAddresses"
import { PortalOffNote } from "../domains/PortalOffNote"
import { withLastCheck } from "../domains/records"
import { SettingsCard } from "../ui"
import { useSettingsUserStatus } from "../useSettingsPreferences"

function sections(people: PeopleWords): { purpose: DomainPurpose; title: string; description: string }[] {
  return [
    {
      purpose: "portal",
      title: `${people.One} portal`,
      description: `Addresses your ${people.many} can use to reach your portal.`,
    },
    { purpose: "site", title: "Website", description: "Addresses for your practice's website." },
  ]
}

/** Practice > Domains. The practice's own addresses for its portal and website. */
export function DomainsPage() {
  const { data: userStatus } = useSettingsUserStatus()
  const people = usePeopleTerm()
  const run = usePracticeDomainCheckRun()
  const { check } = run
  const { data: listed, isLoading, isError } = usePracticeDomains(run.pollUntil)
  const makePrimary = useMakePracticeDomainPrimary()
  const remove = useRemovePracticeDomain()

  const canManage = canManageDomains(userStatus)
  // Adding stays hidden on a deployment whose domains cannot activate yet.
  const canAdd = useFeature("custom_domains")
  const connect = useDomainConnect(canManage && canAdd)
  const busy = makePrimary.isPending || remove.isPending || check.isPending
  const failure = makePrimary.error ?? remove.error ?? check.error
  const failureMessage =
    failure instanceof ApiError && failure.message
      ? failure.message
      : failure === check.error && failure
        ? "Your records couldn't be checked. Try again."
        : failure
          ? "That change couldn't be saved. Try again."
          : null

  if (isLoading) return null
  if (isError || !listed) {
    return (
      <SettingsCard>
        <p role="alert" className="text-sm text-muted-foreground">
          Your domains couldn&apos;t be loaded. Try again.
        </p>
      </SettingsCard>
    )
  }

  const data = withLastCheck(listed, check.data)
  const byPurpose = (purpose: DomainPurpose): PracticeDomain[] =>
    data.domains.filter((d) => d.purpose === purpose)

  return (
    <>
      <DomainConnectReturn />
      {userStatus && !canManage && (
        <p className="mb-3 text-[12.5px] text-muted-foreground">Only the practice owner or a practice admin can change domains.</p>
      )}
      {failureMessage && (
        <p role="alert" className="mb-3 text-[12.5px] text-red-700">
          {failureMessage}
        </p>
      )}
      {canManage && data.domains.length > 0 && (
        <CheckNow
          checking={check.isPending}
          resting={run.resting}
          checkedAt={run.checkedAt}
          disabled={busy}
          onCheck={run.run}
        />
      )}
      {data.hosted && <HostedAddresses hosted={data.hosted} domains={data.domains} />}
      {sections(people).map(({ purpose, title, description }) => {
        const domains = byPurpose(purpose)
        if (domains.length === 0 && !canAdd) return null
        return (
          <SettingsCard key={purpose} title={title} description={description}>
            {purpose === "portal" && <PortalOffNote hasPortalHosts={domains.length > 0} />}
            {canManage && canAdd && <DomainConnectOffers purpose={purpose} domains={connect.data?.domains} />}
            {domains.length === 0 ? (
              <p className="text-sm text-muted-foreground">No domains yet.</p>
            ) : (
              <ul aria-label={`${title} domains`}>
                {domains.map((domain) => (
                  <DomainRow
                    key={domain.domain}
                    domain={domain}
                    canManage={canManage}
                    busy={busy}
                    onMakePrimary={(host) => makePrimary.mutate(host)}
                    onRemove={(host) => remove.mutate(host)}
                  />
                ))}
              </ul>
            )}
          </SettingsCard>
        )
      })}
      {canManage && canAdd && (
        <SettingsCard title="Add a domain" description="Use a domain your practice owns.">
          <AddDomainForm />
        </SettingsCard>
      )}
    </>
  )
}
