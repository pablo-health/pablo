// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * A practice previews a draft packet the way a client would walk it.
 *
 * The draft carries a follow-up that only a "yes" opens. Preview opens on a
 * phone frame, answering "yes" brings the follow-up in, the frame switches
 * to desktop, and nothing the reviewer does reaches the portal's routes.
 */

import { expect, test } from "../fixtures/auth"

interface IntakeTemplate {
  id: string
  versions: { id: string }[]
}

const FOLLOW_UP = "What, and roughly how often?"

test("a draft packet previews with its rules live, on phone and desktop @portal", async ({
  api,
  page,
}) => {
  const stamp = Date.now().toString(36)
  const template = await api.post<IntakeTemplate>("/api/intake/templates", {
    name: `Preview check ${stamp}`,
  })
  const draftId = template.versions[0].id
  await api.put(`/api/intake/templates/${template.id}/versions/${draftId}/items`, {
    items: [
      {
        key: "substances",
        item_type: "yes_no",
        label: "Do you drink alcohol or use any other substances?",
        config: {},
      },
      {
        key: "which",
        item_type: "free_text",
        label: FOLLOW_UP,
        config: { visible_when: { item_key: "substances", op: "eq", value: true } },
      },
    ],
  })

  const portalCalls: string[] = []
  page.on("request", (request) => {
    if (request.url().includes("/api/patient/")) portalCalls.push(`${request.method()} ${request.url()}`)
  })

  await page.goto(`/dashboard/settings/portal?packet=${template.id}`)
  const packets = page.getByRole("region", { name: "Packets", exact: true })
  await packets.getByTestId("intake-preview-open").click()

  const preview = page.getByTestId("intake-preview")
  await expect(preview.getByTestId("intake-preview-frame")).toHaveAttribute("data-frame", "phone")

  await preview.getByTestId("forms-yes-no").getByText("Yes").click()
  await preview.getByTestId("forms-continue").click()
  await expect(preview.getByRole("heading", { name: FOLLOW_UP })).toBeVisible()

  await preview.getByTestId("intake-preview-desktop").click()
  await expect(preview.getByTestId("intake-preview-frame")).toHaveAttribute("data-frame", "desktop")
  // Switching the frame keeps the reviewer where they were.
  await expect(preview.getByRole("heading", { name: FOLLOW_UP })).toBeVisible()

  await preview.getByTestId("forms-continue").click()
  await expect(preview.getByTestId("forms-submit")).toBeDisabled()

  await page.keyboard.press("Escape")
  await expect(preview).toHaveCount(0)
  expect(portalCalls).toEqual([])
})
