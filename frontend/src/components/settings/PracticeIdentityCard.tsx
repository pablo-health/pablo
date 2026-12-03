// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { useState } from "react"
import { SegmentedControl, SettingsCard } from "@/components/settings/ui"
import { useRegisterStepSave } from "@/components/setup"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { useUpdateBillingProfile } from "@/hooks/useBillingProfile"
import { usePreferences } from "@/hooks/usePreferences"
import type {
  BillingProfileResponse,
  TaxIdType,
  UpdateBillingProfileRequest,
} from "@/types/practiceBilling"
import { Field, type PracticeDetails, textPatch } from "./billingProfileShared"
import { PracticeAdminAccessNote, usePracticeAdminAccess } from "./practiceAdminAccess"
import { useSettingsSaved } from "./SettingsSavedContext"
import { useSettingsUserStatus } from "./useSettingsPreferences"

const NPI_KINDS =
  "For a group or organization, this is usually its Type 2 NPI. A sole proprietor may use their individual NPI."
export const BILLING_NPI_HELP = `The NPI used when you bill insurance. ${NPI_KINDS}`
export const SELF_PAY_BILLING_NPI_HELP = `Your practice's NPI. ${NPI_KINDS}`

const OWNED = ["legal_name", "billing_npi"] as const

/**
 * How insurers identify the practice: legal name, tax ID, billing NPI.
 *
 * Its own card with its own Save, separate from the billing contact details.
 * Filling in a practice's paperwork is a lot to ask in one sitting, and these
 * are the parts a therapist is most likely to need to go and look up — so they
 * save on their own and she can come back for the rest.
 *
 * The tax ID is the one field that never round-trips. The entry box is never
 * pre-filled; once an ID is on file the card shows "ends in 9714" with a
 * Change action that opens an empty field. Only the last four digits ever
 * reach the browser, and saving is an explicit act rather than something that
 * happens on the way past.
 *
 * Read-only unless she owns the practice or is its admin: the server refuses
 * anyone else's save (`require_practice_admin`).
 */
export function PracticeIdentityCard({
  profile,
  practiceDetails,
  selfPayOnly = false,
}: {
  profile: BillingProfileResponse
  practiceDetails?: PracticeDetails
  /** The practice bills no insurance: describe the fields in superbill terms. */
  selfPayOnly?: boolean
}) {
  const update = useUpdateBillingProfile()
  const { flashSaved } = useSettingsSaved()
  const { canEdit, note } = usePracticeAdminAccess()
  const { data: user } = useSettingsUserStatus()
  const { data: preferences } = usePreferences()
  const [legalName, setLegalName] = useState(profile.legal_name ?? "")
  const [billingNpi, setBillingNpi] = useState(profile.billing_npi ?? "")
  const [taxIdType, setTaxIdType] = useState<TaxIdType | "">(profile.tax_id_type ?? "")
  const [taxId, setTaxId] = useState("")
  const [changingTaxId, setChangingTaxId] = useState(false)
  const [problem, setProblem] = useState<string | null>(null)

  const taxIdOnFile = Boolean(profile.tax_id_last4)
  const showTaxIdEntry = !taxIdOnFile || changingTaxId

  const patch: UpdateBillingProfileRequest = {
    ...textPatch(profile, { legal_name: legalName, billing_npi: billingNpi }, OWNED),
    ...(taxIdType && taxIdType !== profile.tax_id_type ? { tax_id_type: taxIdType } : {}),
    ...(taxId.trim() ? { tax_id: taxId.trim() } : {}),
  }
  const isDirty = Object.keys(patch).length > 0

  // Always shown. This box used to be hidden from a sole proprietor filing
  // under an SSN, on the reasoning that an ORGANISATION NPI is meaningless to
  // her — which is true, and was the wrong field to be asking about. The
  // clearinghouse wants the NPI a claim is billed under, and for a sole
  // proprietor that is her own. Hiding it left her unable to fill a field she
  // was then told she was missing, with no way out of it in the product.
  const clinicianNpi = user?.npi_number?.trim() ?? ""
  // Offered only when she files under an SSN, which is the unambiguous signal
  // that she bills as herself. Under an EIN the practice is the biller and her
  // own NPI would be the wrong answer, so we say nothing rather than guess.
  const canPrefillNpi = Boolean(clinicianNpi) && !billingNpi.trim() && taxIdType === "ssn"

  // Whether she works through a platform, which decides only whether the
  // billing-structure note below has anything to say to her.
  const onPlatform = (preferences?.billing_setup_state ?? []).includes("platform")

  const profileName = practiceDetails?.name?.trim() ?? ""
  const canPrefill = Boolean(profileName) && !legalName.trim()

  function validate(): string | null {
    if (billingNpi.trim() && !/^\d{10}$/.test(billingNpi.trim())) {
      return "Enter a 10-digit NPI."
    }
    const digits = taxId.replace(/\D/g, "")
    if (taxId.trim() && digits.length !== 9) return "A tax ID is nine digits."
    if (taxId.trim() && !taxIdType) return "Say whether the tax ID is an EIN or an SSN."
    return null
  }

  // Awaitable, so a wizard step's Continue can wait for it rather than
  // advancing over a save that has not landed — see `useRegisterStepSave`.
  // Rejects on failure for the same reason: the caller must be able to stay
  // put. On a settings page nothing awaits it and the behavior is unchanged.
  async function handleSave(): Promise<void> {
    const invalid = validate()
    setProblem(invalid)
    if (invalid) throw new Error(invalid)
    if (!isDirty) return
    try {
      await update.mutateAsync(patch)
      setTaxId("")
      setChangingTaxId(false)
      flashSaved()
    } catch (error) {
      setProblem(
        error instanceof Error && error.message
          ? error.message
          : "The practice identity could not be saved.",
      )
      throw error
    }
  }

  useRegisterStepSave("practice-identity", handleSave, isDirty)

  return (
    <SettingsCard
      title="Practice identity"
      description={
        selfPayOnly
          ? "Your practice's legal name and tax ID, as they appear on superbills and statements."
          : "The details insurers use to identify your practice. They match these against what they hold for your tax ID."
      }
    >
      {/* A disabled fieldset turns off every control inside it at once:
          inputs, the tax ID's Change, the prefill links and Save. */}
      <fieldset disabled={!canEdit} className="m-0 min-w-0 space-y-4 border-0 p-0">
        {note && <PracticeAdminAccessNote note={note} />}
        {canEdit && canPrefill && (
          <p className="text-[12.5px] text-muted-foreground">
            <Button
              type="button"
              variant="link"
              size="sm"
              className="h-auto p-0 text-[12.5px] underline underline-offset-4"
              onClick={() => setLegalName(profileName)}
            >
              Use my practice name
            </Button>{" "}
            — from the details you have already given. Nothing is saved until you press Save.
          </p>
        )}

        <Field id="legal-name" label="Legal business name">
          <Input
            id="legal-name"
            value={legalName}
            onChange={(e) => setLegalName(e.target.value)}
            placeholder="As registered with the IRS"
            autoComplete="organization"
          />
        </Field>

        <div className="grid gap-3 sm:grid-cols-[1fr_auto] sm:items-end">
          <Field id="tax-id" label="Tax ID">
            {showTaxIdEntry ? (
              <Input
                id="tax-id"
                value={taxId}
                onChange={(e) => setTaxId(e.target.value)}
                placeholder={taxIdOnFile ? "New tax ID" : "EIN or SSN"}
                inputMode="numeric"
                autoComplete="off"
                data-testid="tax-id-input"
              />
            ) : (
              <div className="flex items-center gap-2 text-sm">
                <span className="text-neutral-700">Ends in {profile.tax_id_last4}</span>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => setChangingTaxId(true)}
                >
                  Change
                </Button>
              </div>
            )}
          </Field>
          <Field id="tax-id-type" label="Tax ID type">
            <SegmentedControl
              label="Tax ID type"
              value={taxIdType}
              onChange={(value) => setTaxIdType(value as TaxIdType)}
              options={[
                { value: "ein", label: "EIN" },
                { value: "ssn", label: "SSN" },
              ]}
            />
          </Field>
        </div>
        <p className="text-[12.5px] text-muted-foreground">
          Your tax ID is encrypted. After you save it, only the last four digits will be shown.
        </p>

        {/* Shown to a clinician working through a platform, because that is
            who the sentence is about — "separated from platform billing" means
            nothing to anyone else, and a recommendation nobody can act on
            reads as a requirement.

            It RECOMMENDS and does not require. Nothing here refuses to
            continue without an EIN or a Type 2 NPI: a sole proprietor billing
            under her own NPI and SSN is a supported structure, and the field
            above takes it. */}
        {onPlatform && (
          <p className="text-[12.5px] text-muted-foreground" data-testid="billing-structure-note">
            An EIN and Type 2 NPI can help keep your independent billing separate from billing
            handled by a service. They aren&rsquo;t required for every practice. Pablo will ask for
            them only if your billing setup needs them.
          </p>
        )}

        <Field id="billing-npi" label="Billing NPI" help={selfPayOnly ? SELF_PAY_BILLING_NPI_HELP : BILLING_NPI_HELP}>
          <Input
            id="billing-npi"
            value={billingNpi}
            onChange={(e) => setBillingNpi(e.target.value)}
            inputMode="numeric"
            placeholder="10 digits"
          />
        </Field>

        {canEdit && canPrefillNpi && (
          <p className="text-[12.5px] text-muted-foreground">
            <Button
              type="button"
              variant="link"
              size="sm"
              className="h-auto p-0 text-[12.5px] underline underline-offset-4"
              onClick={() => setBillingNpi(clinicianNpi)}
            >
              Use my individual NPI
            </Button>{" "}
            — use this if you bill as yourself rather than through an organization. Nothing is
            saved until you press Save.
          </p>
        )}

        {problem && (
          <p role="alert" className="text-[12.5px] text-destructive">
            {problem}
          </p>
        )}

        {/* The rejection is how a wizard's Continue knows to stay put. This
            button has already shown the problem, so it swallows it. */}
        {isDirty && (
          <Button
            size="sm"
            onClick={() => void handleSave().catch(() => {})}
            disabled={update.isPending}
          >
            {update.isPending ? "Saving..." : "Save"}
          </Button>
        )}
      </fieldset>
    </SettingsCard>
  )
}
