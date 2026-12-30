// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Pablo's own lint rules, loaded by Oxlint as a JS plugin (`.oxlintrc.json`).
 *
 * Each rule reports one pattern, written as an ESLint AST selector, which
 * Oxlint's plugin API supports. Which files a rule covers is set in
 * `.oxlintrc.json`, not here.
 */

/** A rule that reports every node matching `selector` with `message`. */
function selectorRule(description, selector, message) {
  return {
    meta: { type: "problem", docs: { description } },
    create(context) {
      return {
        [selector](node) {
          context.report({ node, message })
        },
      }
    },
  }
}

const MOCK_DATA = "@/lib/mockData"
const mockDataMessage =
  "mockData pulls sample sessions and notes into the bundle. Load it with a dynamic import behind the relevant runtime check instead of a static import."

/**
 * A static import (or re-export) of mockData. A dynamic `import()` is the
 * sanctioned way in, so unlike the built-in no-restricted-imports this rule
 * leaves `import("@/lib/mockData")` alone.
 */
const noStaticMockData = {
  meta: { type: "problem", docs: { description: "Disallow static imports of mockData." } },
  create(context) {
    const check = (node) => {
      if (node.source?.value === MOCK_DATA) context.report({ node, message: mockDataMessage })
    }
    return {
      ImportDeclaration: check,
      ExportNamedDeclaration: check,
      ExportAllDeclaration: check,
    }
  },
}

const houseRules = {
  meta: { name: "house" },
  rules: {
    "raw-error-to-console": selectorRule(
      "Pass console.error() a derived value, not the raw error object.",
      "CallExpression[callee.object.name='console'][callee.property.name='error'] > Identifier.arguments",
      "Pass console.error() a derived value (e.g. errorCode(err)) instead of the raw error object.",
    ),
    "inline-browser-time-zone": selectorRule(
      "Read the browser time zone through browserTimeZone().",
      "MemberExpression[property.name='timeZone'] > CallExpression.object[callee.property.name='resolvedOptions']",
      "Use browserTimeZone() from @/lib/dates.",
    ),
    // A poll that counts as activity keeps an unattended screen signed in past
    // the idle sign-out. pollingOptions marks its requests so the API does not.
    "bare-refetch-interval": selectorRule(
      "Poll through pollingOptions().",
      "Property:matches([key.name='refetchInterval'], [key.value='refetchInterval'])",
      "Poll with pollingOptions() from @/lib/query/polling, so polled requests do not count as activity and keep an idle session signed in.",
    ),
    "no-static-mock-data": noStaticMockData,
  },
}

export default houseRules
