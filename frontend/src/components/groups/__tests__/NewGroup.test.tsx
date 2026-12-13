// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/** Setting up sends the group, then each chosen client in the order picked, then opens it. */

import { describe, expect, it, vi } from "vitest"
import { act, fireEvent, screen, waitFor } from "@testing-library/react"
import { renderWithProviders } from "@/test/renderWithProviders"
import { NewGroup } from "../NewGroup"

const push = vi.fn()
const createGroup = vi.fn()
const addGroupMember = vi.fn()

vi.mock("next/navigation", () => ({ useRouter: () => ({ push }) }))

vi.mock("@/lib/api/groups", () => ({
  createGroup: (data: unknown) => createGroup(data),
  addGroupMember: (id: string, patientId: string) => addGroupMember(id, patientId),
}))

vi.mock("../GroupForm", () => ({
  GroupForm: ({ onSubmit }: { onSubmit: (f: unknown, m: unknown) => void }) => (
    <button
      onClick={() =>
        onSubmit({ name: "Tuesday group" }, [
          { id: "c1", name: "Ana Reyes" },
          { id: "c2", name: "Ben Okafor" },
        ])
      }
    >
      Set up group
    </button>
  ),
}))

describe("NewGroup", () => {
  it("adds the members in order to the new group and opens its home", async () => {
    createGroup.mockResolvedValue({ id: "g9" })
    addGroupMember.mockResolvedValue({ id: "g9" })
    renderWithProviders(<NewGroup />)

    fireEvent.click(screen.getByRole("button", { name: "Set up group" }))

    await waitFor(() => expect(push).toHaveBeenCalledWith("/dashboard/groups/g9"))
    expect(createGroup).toHaveBeenCalledWith({ name: "Tuesday group" })
    expect(addGroupMember.mock.calls).toEqual([
      ["g9", "c1"],
      ["g9", "c2"],
    ])
  })

  it("adds no failure message of its own when the group is refused", async () => {
    push.mockReset()
    createGroup.mockRejectedValue(new Error("A leader has an appointment then"))
    renderWithProviders(<NewGroup />)

    fireEvent.click(screen.getByRole("button", { name: "Set up group" }))

    await waitFor(() => expect(createGroup).toHaveBeenCalled())
    await act(() => new Promise((resolve) => setTimeout(resolve, 0)))
    expect(screen.queryByRole("alert")).not.toBeInTheDocument()
    expect(push).not.toHaveBeenCalled()
  })
})
