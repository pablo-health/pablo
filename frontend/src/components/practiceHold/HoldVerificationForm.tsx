// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"use client"

import { useState, type FormEvent } from "react"
import { useRouter } from "next/navigation"
import { Button } from "@/components/ui/button"
import { ApiError } from "@/lib/api/client"
import { verifyPracticeHold, type HoldVerificationField } from "@/lib/api/practiceHold"

/**
 * The hold's self-service step: fields the deployment names, checked by its
 * verifier. A yes releases the hold, so the member goes straight to the app.
 */
export function HoldVerificationForm({ fields }: { fields: HoldVerificationField[] }) {
  const router = useRouter()
  const [values, setValues] = useState<Record<string, string>>(() =>
    Object.fromEntries(fields.map((field) => [field.name, ""])),
  )
  const [answer, setAnswer] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)

  async function submit(event: FormEvent) {
    event.preventDefault()
    setSubmitting(true)
    setAnswer(null)
    try {
      const result = await verifyPracticeHold(values)
      if (result.released) {
        router.replace("/dashboard")
        router.refresh()
        return
      }
      setAnswer(result.message)
    } catch (error) {
      setAnswer(error instanceof ApiError ? error.message : "Something went wrong. Try again.")
    }
    setSubmitting(false)
  }

  return (
    <form onSubmit={(event) => void submit(event)} className="space-y-4 text-left">
      {fields.map((field) => {
        const id = `hold-field-${field.name}`
        const set = (value: string) => setValues((prev) => ({ ...prev, [field.name]: value }))
        return (
          <div key={field.name} className="space-y-1">
            <label htmlFor={id} className="block text-sm font-medium text-neutral-700">
              {field.label}
            </label>
            {field.options ? (
              <select
                id={id}
                required
                value={values[field.name]}
                onChange={(event) => set(event.target.value)}
                className="input"
              >
                <option value="" disabled>
                  Choose…
                </option>
                {field.options.map((option) => (
                  <option key={option} value={option}>
                    {option}
                  </option>
                ))}
              </select>
            ) : (
              <input
                id={id}
                required
                maxLength={field.max_length}
                value={values[field.name]}
                onChange={(event) => set(event.target.value)}
                className="input"
              />
            )}
          </div>
        )
      })}
      {answer && (
        <p role="alert" className="text-sm text-red-700">
          {answer}
        </p>
      )}
      <Button type="submit" disabled={submitting} className="w-full">
        {submitting ? "Checking…" : "Continue"}
      </Button>
    </form>
  )
}
