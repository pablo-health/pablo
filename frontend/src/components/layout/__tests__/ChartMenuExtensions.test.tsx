// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/** A section a deployment adds joins the end of its group, with the marker its hook gives. */

import { describe, expect, it, vi } from "vitest"
import { render, screen, within } from "@testing-library/react"
import { ChartMenu } from "../ChartMenu"

const marker = vi.hoisted(() => ({ text: null as string | null, askedFor: [] as string[] }))

vi.mock("next/navigation", () => ({
  usePathname: () => "/dashboard/patients/p1",
  useSearchParams: () => new URLSearchParams("tab=contact"),
}))
vi.mock("@/components/patients/chartSections.extensions", async () => {
  const { Bell } = await import("lucide-react")
  return {
    chartSectionExtensions: [
      {
        key: "contact",
        label: "Contact",
        icon: Bell,
        group: "Intake & documents",
        useMarker: (patientId: string) => {
          marker.askedFor.push(patientId)
          return marker.text
        },
      },
      // A deployment cannot replace a base section.
      { key: "notes", label: "Not notes", icon: Bell, group: "Billing" },
    ],
  }
})
vi.mock("@/hooks/usePeopleTerm", () => ({
  usePeopleTerm: () => ({ one: "client", many: "clients", One: "Client", Many: "Clients" }),
}))
vi.mock("@/hooks/usePatients", () => ({ usePatient: () => ({ data: undefined }) }))
vi.mock("@/hooks/useNotes", () => ({ usePatientNotes: () => ({ data: undefined }) }))
vi.mock("@/hooks/usePatientDocuments", () => ({ usePatientDocuments: () => ({ data: undefined }) }))
vi.mock("@/hooks/useOutcomeMeasures", () => ({
  usePatientOutcomeMeasures: () => ({ data: undefined }),
}))
vi.mock("@/hooks/useDiagnoses", () => ({ usePatientDiagnoses: () => ({ data: undefined }) }))
vi.mock("@/hooks/useProblems", () => ({ usePatientProblems: () => ({ data: undefined }) }))
vi.mock("@/hooks/useMedications", () => ({ usePatientMedications: () => ({ data: undefined }) }))
vi.mock("@/hooks/usePayments", () => ({ usePatientCharges: () => ({ data: undefined }) }))

const groupLinks = (name: string) =>
  within(screen.getByRole("heading", { name }).parentElement as HTMLElement)
    .getAllByRole("link")
    .map((link) => link.getAttribute("href"))

describe("a section a deployment adds", () => {
  it("joins the end of its group and opens from ?tab=", () => {
    render(<ChartMenu patientId="p1" />)
    expect(groupLinks("Intake & documents")).toEqual([
      "/dashboard/patients/p1?tab=intake",
      "/dashboard/patients/p1?tab=documents",
      "/dashboard/patients/p1?tab=contact",
    ])
    const contact = screen.getByRole("link", { name: "Contact" })
    expect(contact).toHaveAttribute("aria-current", "page")
  })

  it("leaves the base sections as they were", () => {
    render(<ChartMenu patientId="p1" />)
    expect(groupLinks("Billing")).toEqual(["/dashboard/patients/p1?tab=billing"])
    expect(screen.getByRole("link", { name: "Notes" })).toBeInTheDocument()
    expect(screen.queryByText("Not notes")).toBeNull()
  })

  it("shows no marker while its hook has nothing to say", () => {
    marker.text = null
    render(<ChartMenu patientId="p1" />)
    expect(screen.queryByTestId("chart-menu-marker")).toBeNull()
    expect(marker.askedFor).toContain("p1")
  })

  it("shows its hook's note as a marker on the item", () => {
    marker.text = "Reminder emails off"
    render(<ChartMenu patientId="p1" />)
    const contact = screen.getByRole("link", { name: "Contact Reminder emails off" })
    expect(within(contact).getByRole("img", { name: "Reminder emails off" })).toHaveAttribute(
      "title",
      "Reminder emails off",
    )
  })
})
