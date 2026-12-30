// Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

/**
 * Finds a hard-coded word a clinician would read, for the term guards.
 *
 * Parses each file and flags the word in JSX text and in string literals that
 * read as prose (a space, or a leading capital). Identifiers, URLs, type
 * literals, object keys and comparisons are not text and are left alone.
 * A line opts out with the guard's marker in a comment on it or the line above.
 *
 * Parsing is Babel's (already here for the React Compiler): TypeScript 7 no
 * longer ships a JavaScript parser API.
 */

import fs from "node:fs"
import path from "node:path"
import { parseSync } from "@babel/core"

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

/** The parts of a Babel AST node this scan reads. */
interface Node {
  type: string
  start: number
  end: number
  [key: string]: unknown
}

const isNode = (value: unknown): value is Node =>
  typeof value === "object" && value !== null && typeof (value as Node).type === "string"

/** Positions where a string is code rather than words on a screen. */
function isCode(node: Node, parent: Node | undefined, source: string): boolean {
  if (!parent) return false
  switch (parent.type) {
    case "ImportDeclaration":
    case "ExportNamedDeclaration":
    case "ExportAllDeclaration":
    case "TSLiteralType":
    // A comparison, an assignment or a `??` fallback: TypeScript calls all of
    // these binary expressions.
    case "BinaryExpression":
    case "LogicalExpression":
    case "AssignmentExpression":
    case "SequenceExpression":
    case "SwitchCase":
    case "ExpressionStatement":
      return true
    case "ObjectProperty":
      return parent.key === node && !parent.computed
    case "MemberExpression":
    case "OptionalMemberExpression":
      return Boolean(parent.computed)
    case "NewExpression": {
      // An Error's message is for the developer reading the log.
      const callee = parent.callee as Node
      return /Error$/.test(source.slice(callee.start, callee.end))
    }
    case "CallExpression":
      return (parent.callee as Node).type === "Super"
    default:
      return false
  }
}

const readsAsProse = (text: string) => /\s/.test(text.trim()) || /^[A-Z]/.test(text.trim())

/** A word a clinician reads that must come from a helper, and how a line opts out. */
export interface GuardedWord {
  word: RegExp
  /** A URL path holding the word, which is an address rather than copy. */
  path: RegExp
  allow: string
}

/** Calls `visit` on every node under `node`, with its parent. */
function walk(node: Node, parent: Node | undefined, visit: (node: Node, parent: Node | undefined) => void) {
  visit(node, parent)
  for (const [key, value] of Object.entries(node)) {
    if (key === "loc" || key === "extra" || key.endsWith("Comments")) continue
    for (const child of Array.isArray(value) ? value : [value]) {
      if (isNode(child)) walk(child, node, visit)
    }
  }
}

export function findHardCodedWords(file: string, source: string, guarded: GuardedWord): string[] {
  const ast = parseSync(source, {
    filename: file,
    babelrc: false,
    configFile: false,
    sourceType: "module",
    parserOpts: { plugins: ["jsx", "typescript"], errorRecovery: true },
  })
  if (!ast) throw new Error(`${file}: Babel returned no AST`)
  const lines = source.split("\n")
  const lineOf = (offset: number) => source.slice(0, offset).split("\n").length - 1
  const hits: string[] = []

  walk(ast.program as unknown as Node, undefined, (node, parent) => {
    let text: string | null = null
    let at = node.start
    if (node.type === "JSXText") {
      text = source.slice(node.start, node.end)
      // Count the line from the first word, not the whitespace before it.
      at = node.start + (text.length - text.trimStart().length)
    } else if (node.type === "StringLiteral" && !isCode(node, parent, source)) {
      const value = node.value as string
      if (readsAsProse(value)) text = value
    } else if (node.type === "TemplateLiteral") {
      const quasis = node.quasis as Node[]
      const code = isCode(node, parent, source)
      // Without placeholders it is a plain string; with them, each piece is
      // read on its own, as TypeScript's head, middle and tail were.
      const pieces = (node.expressions as Node[]).length === 0 ? quasis.slice(0, 1) : quasis
      for (const quasi of pieces) {
        const value = (quasi.value as { cooked: string | null }).cooked ?? ""
        if (!code && readsAsProse(value)) report(value, quasi.start)
      }
      return
    }
    if (text) report(text, at)
  })

  function report(raw: string, at: number) {
    // A `{session}`-style placeholder is filled by the helper, so it is not the word.
    const text = raw.replace(/\{\w+\}/g, "")
    if (!guarded.word.test(text) || guarded.path.test(text)) return
    const line = lineOf(at)
    const allowed = lines[line]?.includes(guarded.allow) || lines[line - 1]?.includes(guarded.allow)
    if (!allowed) hits.push(`${file}:${line + 1}: ${text.trim().replace(/\s+/g, " ").slice(0, 80)}`)
  }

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
