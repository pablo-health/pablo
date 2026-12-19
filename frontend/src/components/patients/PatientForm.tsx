// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { useEffect, useState } from "react"
import { useForm } from "react-hook-form"
import { zodResolver } from "@hookform/resolvers/zod"
import { z } from "zod"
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
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { usePracticeAdminAccess } from "@/components/settings/practiceAdminAccess"
import { useCreatePatient, useUpdatePatient } from "@/hooks/usePatients"
import { usePortalSettings } from "@/hooks/usePortalSettings"
import { useFeature } from "@/lib/featureGates"
import { usePeopleTerm } from "@/hooks/usePeopleTerm"
import { NewClientNextStep } from "./intakeSend/NewClientNextStep"
import { PortalOfferPrompt, type PortalAnswer } from "./intakeSend/PortalOfferPrompt"
import type { PatientResponse } from "@/types/patients"

const patientFormSchema = z.object({
  first_name: z.string().min(1, "First name is required").max(255),
  last_name: z.string().min(1, "Last name is required").max(255),
  email: z.string().email("Invalid email").optional().or(z.literal("")),
  phone: z.string().min(10, "Phone must be at least 10 digits").optional().or(z.literal("")),
  status: z.enum(["active", "inactive", "on_hold"]),
  date_of_birth: z.string().optional().or(z.literal("")),
  address_line1: z.string().max(255).optional().or(z.literal("")),
  address_line2: z.string().max(255).optional().or(z.literal("")),
  city: z.string().max(100).optional().or(z.literal("")),
  state: z.string().max(2).optional().or(z.literal("")),
  postal_code: z.string().max(10).optional().or(z.literal("")),
})

type PatientFormData = z.infer<typeof patientFormSchema>

interface PatientFormProps {
  mode: "create" | "edit"
  patient?: PatientResponse
  open: boolean
  onOpenChange: (open: boolean) => void
  /** Shown in edit mode only when given: the chart passes it, the client list does not. */
  onArchive?: () => void
  /** As onArchive; the chart passes it only when the viewer may merge this record. */
  onMerge?: () => void
}

export function PatientForm({
  mode,
  patient,
  open,
  onOpenChange,
  onArchive,
  onMerge,
}: PatientFormProps) {
  const people = usePeopleTerm()
  const createPatient = useCreatePatient()
  const updatePatient = useUpdatePatient()

  const {
    register,
    handleSubmit,
    reset,
    setValue,
    watch,
    formState: { errors, isSubmitting },
  } = useForm<PatientFormData>({
    resolver: zodResolver(patientFormSchema),
    defaultValues: {
      first_name: "",
      last_name: "",
      email: "",
      phone: "",
      status: "active",
      date_of_birth: "",
      address_line1: "",
      address_line2: "",
      city: "",
      state: "",
      postal_code: "",
    },
  })

  const status = watch("status")
  const portalOn = useFeature("patient_portal")
  const [created, setCreated] = useState<PatientResponse | null>(null)
  // The practice's own answer to "offer a portal?"; asked once, on the first
  // client added after the deployment serves one (see PortalOfferPrompt).
  const { data: portalSettings, isLoading: portalSettingsLoading } = usePortalSettings({
    enabled: portalOn,
  })
  const [portalAnswer, setPortalAnswer] = useState<PortalAnswer | null>(null)
  // Only someone who may change the portal is asked; anyone else's answer
  // would be refused. No answer and no note yet means the status is loading.
  const { canEdit: mayChangePortal, note: portalAccessNote } = usePracticeAdminAccess()
  const portalAccessLoading = !mayChangePortal && portalAccessNote === null

  // Reset form when dialog opens/closes or patient changes
  useEffect(() => {
    if (open && mode === "edit" && patient) {
      reset({
        first_name: patient.first_name,
        last_name: patient.last_name,
        email: patient.email || "",
        phone: patient.phone || "",
        status: (patient.status as "active" | "inactive" | "on_hold") || "active",
        date_of_birth: patient.date_of_birth || "",
        address_line1: patient.address_line1 || "",
        address_line2: patient.address_line2 || "",
        city: patient.city || "",
        state: patient.state || "",
        postal_code: patient.postal_code || "",
      })
    } else if (open && mode === "create") {
      reset({
        first_name: "",
        last_name: "",
        email: "",
        phone: "",
        status: "active",
        date_of_birth: "",
        address_line1: "",
        address_line2: "",
        city: "",
        state: "",
        postal_code: "",
      })
    }
  }, [open, mode, patient, reset])

  const onSubmit = async (data: PatientFormData) => {
    try {
      // Convert empty strings to undefined
      const payload = {
        first_name: data.first_name,
        last_name: data.last_name,
        email: data.email || undefined,
        phone: data.phone || undefined,
        status: data.status,
        date_of_birth: data.date_of_birth || undefined,
        address_line1: data.address_line1 || undefined,
        address_line2: data.address_line2 || undefined,
        city: data.city || undefined,
        state: data.state || undefined,
        postal_code: data.postal_code || undefined,
      }

      if (mode === "create") {
        const created = await createPatient.mutateAsync(payload)
        // Where there is a portal, adding a client runs straight on to what
        // they should do; the dialog stays open on that step.
        if (portalOn) {
          setCreated(created)
          reset()
          return
        }
      } else if (patient) {
        await updatePatient.mutateAsync({ patientId: patient.id, data: payload })
      }

      // Close dialog on success
      onOpenChange(false)
      reset()
    } catch {
      // Error handling is done by the mutation hooks
      console.error("PatientForm submission failed")
    }
  }

  if (created) {
    const finish = () => {
      setCreated(null)
      setPortalAnswer(null)
      onOpenChange(false)
    }
    // Nothing to offer when the deployment serves no part a practice chooses.
    const undecided =
      portalSettings !== undefined &&
      !portalSettings.decided &&
      Object.keys(portalSettings.modules ?? {}).length > 0 &&
      portalAnswer === null
    const ask = undecided && mayChangePortal
    return (
      <Dialog open={open} onOpenChange={(next) => !next && finish()}>
        <DialogContent className="sm:max-w-[520px]">
          {portalSettingsLoading || (undecided && portalAccessLoading) ? (
            // Not yet known whether to ask: showing the next step and then
            // swapping it for the question would move the screen under a click.
            <DialogTitle className="sr-only">Loading</DialogTitle>
          ) : ask ? (
            <PortalOfferPrompt
              modules={Object.keys(portalSettings.modules ?? {})}
              onAnswered={setPortalAnswer}
            />
          ) : (
            <NewClientNextStep
              patient={created}
              onDone={finish}
              portalNote={
                portalAnswer === "not_now"
                  ? `You can turn on the ${people.one} portal any time in Settings.`
                  : undefined
              }
            />
          )}
        </DialogContent>
      </Dialog>
    )
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-[500px]">
        <DialogHeader>
          <DialogTitle>
            {mode === "create" ? `Add ${people.One}` : `Edit ${people.One}`}
          </DialogTitle>
          <DialogDescription>
            {mode === "create"
              ? `Enter ${people.one} information to create a new record.`
              : `Update ${people.one} information.`}
          </DialogDescription>
        </DialogHeader>

        <form onSubmit={handleSubmit(onSubmit)} className="space-y-4">
          {/* First Name */}
          <div className="form-group">
            <Label htmlFor="first_name">
              First Name <span className="text-red-500">*</span>
            </Label>
            <Input
              id="first_name"
              {...register("first_name")}
              className={errors.first_name ? "border-red-500" : ""}
            />
            {errors.first_name && (
              <p className="text-sm text-red-500 mt-1">{errors.first_name.message}</p>
            )}
          </div>

          {/* Last Name */}
          <div className="form-group">
            <Label htmlFor="last_name">
              Last Name <span className="text-red-500">*</span>
            </Label>
            <Input
              id="last_name"
              {...register("last_name")}
              className={errors.last_name ? "border-red-500" : ""}
            />
            {errors.last_name && (
              <p className="text-sm text-red-500 mt-1">{errors.last_name.message}</p>
            )}
          </div>

          {/* Email */}
          <div className="form-group">
            <Label htmlFor="email">Email</Label>
            <Input
              id="email"
              type="email"
              {...register("email")}
              className={errors.email ? "border-red-500" : ""}
            />
            {errors.email && (
              <p className="text-sm text-red-500 mt-1">{errors.email.message}</p>
            )}
          </div>

          {/* Phone */}
          <div className="form-group">
            <Label htmlFor="phone">Phone</Label>
            <Input
              id="phone"
              type="tel"
              {...register("phone")}
              className={errors.phone ? "border-red-500" : ""}
              placeholder="(555) 123-4567"
            />
            {errors.phone && (
              <p className="text-sm text-red-500 mt-1">{errors.phone.message}</p>
            )}
          </div>

          {/* Status */}
          <div className="form-group">
            <Label htmlFor="status">Status</Label>
            <Select
              value={status}
              onValueChange={(value) =>
                setValue("status", value as "active" | "inactive" | "on_hold")
              }
            >
              <SelectTrigger id="status">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="active">Active</SelectItem>
                <SelectItem value="inactive">Inactive</SelectItem>
                <SelectItem value="on_hold">On Hold</SelectItem>
              </SelectContent>
            </Select>
          </div>

          {/* Date of Birth */}
          <div className="form-group">
            <Label htmlFor="date_of_birth">Date of Birth</Label>
            <Input
              id="date_of_birth"
              type="date"
              {...register("date_of_birth")}
              className={errors.date_of_birth ? "border-red-500" : ""}
            />
            {errors.date_of_birth && (
              <p className="text-sm text-red-500 mt-1">{errors.date_of_birth.message}</p>
            )}
          </div>

          {/* Address */}
          <div className="form-group">
            <Label htmlFor="address_line1">Address Line 1</Label>
            <Input id="address_line1" {...register("address_line1")} />
          </div>

          <div className="form-group">
            <Label htmlFor="address_line2">Address Line 2</Label>
            <Input id="address_line2" {...register("address_line2")} />
          </div>

          <div className="grid grid-cols-3 gap-4">
            <div className="form-group">
              <Label htmlFor="city">City</Label>
              <Input id="city" {...register("city")} />
            </div>
            <div className="form-group">
              <Label htmlFor="state">State</Label>
              <Input id="state" maxLength={2} {...register("state")} />
            </div>
            <div className="form-group">
              <Label htmlFor="postal_code">ZIP</Label>
              <Input id="postal_code" {...register("postal_code")} />
            </div>
          </div>

          <DialogFooter>
            {mode === "edit" && (onArchive || onMerge) && (
              <div className="flex flex-col gap-2 sm:mr-auto sm:flex-row">
                {onArchive && (
                  <Button
                    type="button"
                    variant="ghost"
                    className="text-red-600"
                    onClick={onArchive}
                    disabled={isSubmitting}
                  >
                    Archive {people.one}
                  </Button>
                )}
                {onMerge && (
                  <Button type="button" variant="ghost" onClick={onMerge} disabled={isSubmitting}>
                    Merge with another record
                  </Button>
                )}
              </div>
            )}
            <Button
              type="button"
              variant="outline"
              onClick={() => {
                onOpenChange(false)
                reset()
              }}
              disabled={isSubmitting}
            >
              Cancel
            </Button>
            <Button type="submit" disabled={isSubmitting}>
              {isSubmitting
                ? mode === "create"
                  ? "Creating..."
                  : "Updating..."
                : mode === "create"
                  ? `Create ${people.One}`
                  : `Update ${people.One}`}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
