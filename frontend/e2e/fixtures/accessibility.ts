// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

import AxeBuilder from "@axe-core/playwright"
import type { Page } from "@playwright/test"
import { expect } from "@playwright/test"

type Violation = {
  id: string
  impact: string | null | undefined
  targets: unknown[]
}

/** Fail with a compact, actionable list instead of Axe's full result payload. */
export async function expectNoAccessibilityViolations(page: Page): Promise<void> {
  const { violations } = await new AxeBuilder({ page }).analyze()
  const summary: Violation[] = violations.map(({ id, impact, nodes }) => ({
    id,
    impact,
    targets: nodes.map(({ target }) => target),
  }))

  expect(summary).toEqual([])
}

/** Fail on any text below AA contrast, listing the elements that fall short; `within` narrows to one selector. */
export async function expectReadableContrast(page: Page, within?: string): Promise<void> {
  // Axe reads colours through opacity, so a dialog still fading in fails on correct colours.
  // Infinite ones (spinners) never finish; a cancelled one rejects, which is also done.
  await page.evaluate(() =>
    Promise.all(
      document
        .getAnimations()
        .filter((a) => a.effect?.getComputedTiming().endTime !== Infinity)
        .map((a) => a.finished.catch(() => undefined)),
    ),
  )
  const builder = new AxeBuilder({ page }).withRules(["color-contrast"])
  const { violations } = await (within === undefined ? builder : builder.include(within)).analyze()
  expect(violations.flatMap(({ nodes }) => nodes.map(({ target }) => target))).toEqual([])
}
