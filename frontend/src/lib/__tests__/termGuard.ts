// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Finds a hard-coded word a clinician would read, for the term guards.
 *
 * Parses each file and flags the word in JSX text and in string literals that
 * read as prose (a space, or a leading capital). Identifiers, URLs, type
 * literals, object keys and comparisons are not text and are left alone.
 * A line opts out with the guard's marker in a comment on it or the line above.
 */

import fs from "node:fs"
import path from "node:path"
import ts from "typescript"

function sourceFiles(dir: string): string[] {
  const out: string[] = []
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name)
    if (entry.isDirectory()) {
      if (!["node_modules", "__tests__", "test", "e2e"].includes(entry.name)) out.push(...sourceFiles(full))
    } else if (/\.tsx?$/.test(entry.name) && !/\.(test|spec)\.tsx?$/.test(entry.name) && !entry.name.endsWith(".d.ts")) {
      out.push(full)
    }
  }
  return out
}

/** Positions where a string is code rather than words on a screen. */
function isCode(node: ts.Node): boolean {
  const parent = node.parent
  if (!parent) return false
  return (
    ts.isImportDeclaration(parent) ||
    ts.isExportDeclaration(parent) ||
    ts.isLiteralTypeNode(parent) ||
    (ts.isPropertyAssignment(parent) && parent.name === node) ||
    ts.isBinaryExpression(parent) ||
    ts.isCaseClause(parent) ||
    ts.isElementAccessExpression(parent) ||
    ts.isExpressionStatement(parent) || // "use client"
    // An Error's message is for the developer reading the log.
    (ts.isNewExpression(parent) && /Error$/.test(parent.expression.getText())) ||
    (ts.isCallExpression(parent) && parent.expression.kind === ts.SyntaxKind.SuperKeyword)
  )
}

const readsAsProse = (text: string) => /\s/.test(text.trim()) || /^[A-Z]/.test(text.trim())

/** A word a clinician reads that must come from a helper, and how a line opts out. */
export interface GuardedWord {
  word: RegExp
  /** A URL path holding the word, which is an address rather than copy. */
  path: RegExp
  allow: string
}

export function findHardCodedWords(file: string, source: string, guarded: GuardedWord): string[] {
  const sf = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX)
  const lines = source.split("\n")
  const hits: string[] = []

  const visit = (node: ts.Node) => {
    let text: string | null = null
    if (ts.isJsxText(node)) {
      text = node.getText()
    } else if ((ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) && !isCode(node)) {
      if (readsAsProse(node.text)) text = node.text
    } else if (ts.isTemplateHead(node) || ts.isTemplateMiddle(node) || ts.isTemplateTail(node)) {
      const template = ts.isTemplateHead(node) ? node.parent : node.parent.parent
      if (readsAsProse(node.text) && !isCode(template)) text = node.text
    }
    // A `{session}`-style placeholder is filled by the helper, so it is not the word.
    if (text) text = text.replace(/\{\w+\}/g, "")
    if (text && guarded.word.test(text) && !guarded.path.test(text)) {
      const line = sf.getLineAndCharacterOfPosition(node.getStart()).line
      const allowed = lines[line]?.includes(guarded.allow) || lines[line - 1]?.includes(guarded.allow)
      if (!allowed) hits.push(`${file}:${line + 1}: ${text.trim().replace(/\s+/g, " ").slice(0, 80)}`)
    }
    ts.forEachChild(node, visit)
  }
  visit(sf)
  return hits
}

/** Every hit under `dirs` of `root`, skipping files whose path starts with a `skipped` prefix. */
export function findInTree(root: string, dirs: string[], skipped: string[], guarded: GuardedWord): string[] {
  return dirs
    .flatMap((dir) => sourceFiles(path.join(root, dir)))
    .map((full) => path.relative(root, full).split(path.sep).join("/"))
    .filter((rel) => !skipped.some((prefix) => rel.startsWith(prefix)))
    .flatMap((rel) => findHardCodedWords(rel, fs.readFileSync(path.join(root, rel), "utf8"), guarded))
}
